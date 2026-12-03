"""Authoritative Chinese terminology sources → §19 entity_registry terms.

The term table had no Chinese coverage: `entity_registry` held only imported
English ontologies (Orphanet et al.), so every Chinese query fell back to the LLM
planner and paid its 21-27s round trip. The ingest-time candidate path
(`register_candidate_entities`) covers terms that *appear in ingested documents*,
but not terms a user asks about that the corpus happens not to contain — for that
an authoritative source is needed.

Two sources, both national-level and both already in ``data/``:

* ``ICD医保2.0版提取.xlsx`` — the NHSA ICD release (ICD-10 diagnoses 33,304 codes;
  ICD-9-CM-3 procedures 13,686), extracted from the two official PDFs.
* ``国家基本药物目录（2026年版）...xlsx`` — the National Essential Medicines List,
  816 rows, which is the only drug source available and the only one carrying
  English names alongside the Chinese.

Parsing is the substance of this module, not I/O. Both files were produced by
extracting from PDFs, and each carries traps where a naive read yields data that
is silently wrong rather than obviously broken:

1. **Ligatures.** The drug list's English leg uses Unicode presentation forms —
   ``Levoﬂoxacin`` is U+FB02, not ``f``+``l``. A user typing "Levofloxacin" would
   never match, and the defect is invisible on screen. NFKC normalization fixes
   it (see `_normalize_latin`).
2. **Line-wrapped English names.** 48 rows kept the PDF's line breaks, so
   ``阿莫西林克拉维酸钾`` is followed by ``Amoxicillin and`` *and*
   ``Clavulanate Potassium``. Taking the second line yields the fragment
   "Amoxicillin and".
3. **Parentheses mean opposite things by 分类.** In 化学药 they hold an alias
   (``坦洛新（坦索罗辛）``); in 中成药 they hold dosage forms
   (``银翘解毒丸（颗粒、胶囊、片）``). Applying one rule to both would register
   ``颗粒``/``胶囊``/``片`` as terms, which match nearly every drug query.

Admission is deliberately narrow (see `is_admissible_cjk_term`). Over-admission
is worse than a miss here: `expanded_terms` feeds the sparse leg's OR-set and
`graph_seed_entities` are graph-traversal roots, so a junk term actively degrades
retrieval rather than merely failing to help.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# admission rules
# ---------------------------------------------------------------------------

# CJK terms are matched by substring (Chinese has no word boundaries), so
# specificity has to come from length. The release's five single-character terms
# — 瘤 疣 痔 痣 痱 — are the ones that genuinely over-match: an active 瘤 would
# expand "脑膜瘤能手术吗" to 瘤 and make it a graph-traversal root.
#
# Two characters is where the line sits, and it was measured, not guessed. Raising
# the floor to three looks safer but discards 367 terms that are the *most* useful
# ones in the file — 霍乱 麻疹 肺炎 骨折 癫痫 痛风 贫血 疟疾 — while the
# over-matching it would prevent does not show up: across a set of realistic
# clinical queries the worst case matched 3 terms against the planner's cap of 8
# ("患者主诉下腹痛伴发热" → 下腹痛/腹痛/发热, all correct). Vague two-character
# entries do exist (不适 乏力 烦渴), but they are symptom terms that legitimately
# appear in symptom queries, and they are bounded by that same cap.
_MIN_CJK_LEN = 2
# Latin terms match on token boundaries, so short ones are safe by comparison,
# but a 2-character token is still noise as a standalone term.
_MIN_LATIN_LEN = 3

# ICD leaf names are classification labels, not clinical vocabulary, when they
# carry these markers. "其他..." / "未特指的..." name a residual bucket, so they
# are useless as query terms and their prefix matches broadly.
_RESIDUAL_MARKERS = ("未特指", "其他特指", "NOS", "NEC")
_RESIDUAL_PREFIXES = ("其他", "未特指")

_CJK_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def has_cjk(value: str) -> bool:
    return bool(_CJK_RE.search(value))


def _normalize_latin(value: str) -> str:
    """NFKC-normalize so PDF ligatures become plain ASCII letters.

    ``Levoﬂoxacin`` (U+FB02 ﬂ) → ``Levofloxacin``. Without this the English leg of
    the drug list is unmatchable for 15 rows while looking perfectly correct, and
    the failure mode is a silent zero-recall rather than an error.
    """
    normalized = unicodedata.normalize("NFKC", value)
    # The same PDF extraction also emitted fullwidth punctuation inside English
    # names ("Budesonide，Glycopyrronium"); NFKC leaves those alone.
    normalized = normalized.replace("，", ", ").replace("、", ", ")
    return re.sub(r"\s+", " ", normalized).strip()


def is_admissible_cjk_term(name: str) -> bool:
    """Whether a Chinese term is specific enough to drive retrieval."""
    name = name.strip()
    if not name:
        return False
    if any(marker in name for marker in _RESIDUAL_MARKERS):
        return False
    if name.startswith(_RESIDUAL_PREFIXES):
        return False
    if has_cjk(name):
        return len(name) >= _MIN_CJK_LEN
    return len(name) >= _MIN_LATIN_LEN


@dataclass(frozen=True)
class TerminologyTerm:
    """One term destined for ``entity_registry``."""

    canonical_name: str
    entity_type: str
    aliases: tuple[str, ...] = ()
    attributes: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# NHSA ICD release
# ---------------------------------------------------------------------------

# (sheet, code column, name column, entity_type, code system)
_ICD_SHEETS = (
    ("ICD-10诊断", "诊断代码", "诊断名称", "disease", "ICD-10-CN"),
    ("ICD-9-CM3手术操作", "手术操作代码", "手术操作名称", "procedure", "ICD-9-CM-3"),
)
# Hierarchy columns, most specific first. The nearest admissible ancestor becomes
# an alias so a query using the broader clinical word ("霍乱") still reaches the
# specific rows, which is the recall the leaf names alone do not provide.
_ICD_PARENTS = {
    "ICD-10诊断": ("亚目名称", "类目名称", "节名称"),
    "ICD-9-CM3手术操作": ("细目名称", "亚目名称", "类目名称"),
}


def parse_icd_release(path: Path | str) -> Iterator[TerminologyTerm]:
    """Yield diagnosis and procedure terms from the NHSA ICD xlsx.

    ``canonical_name`` is the Chinese term, not the code: the term table matches
    natural-language queries, and a code is already handled as structured
    reference data on the os side (``nhsa_code_mapping``). The code travels in
    ``attributes`` so a matched term is still traceable to its release row.
    """
    from packages.external.xlsx import read_rows

    for sheet, code_col, name_col, entity_type, system in _ICD_SHEETS:
        rows = read_rows(path, sheet)
        try:
            header = next(iter(rows))
        except StopIteration:
            logger.warning("ICD sheet %s is empty", sheet)
            continue
        index = {name: i for i, name in enumerate(header)}
        if code_col not in index or name_col not in index:
            raise ValueError(
                f"sheet {sheet!r} missing {code_col!r}/{name_col!r}; got {header}"
            )
        parents = [index[c] for c in _ICD_PARENTS[sheet] if c in index]

        # One registry row per distinct name. The release repeats a name across
        # code variants (A00.900 and A00.900x002 are both 霍乱-family rows), and
        # canonical_name is what retrieval matches, so collapsing here avoids
        # storing the same term many times over.
        seen: set[str] = set()
        for row in rows:
            code = _cell(row, index[code_col])
            name = _cell(row, index[name_col])
            # Chapter/section header rows carry no code — the release uses them
            # for structure, and they are not codeable terms.
            if not code or not name:
                continue
            if not is_admissible_cjk_term(name) or name in seen:
                continue
            seen.add(name)
            aliases = tuple(
                p for p in (
                    _first_admissible(_cell(row, i) for i in parents),
                ) if p and p != name
            )
            yield TerminologyTerm(
                canonical_name=name,
                entity_type=entity_type,
                aliases=aliases,
                attributes={
                    "source": "nhsa_icd_2_0",
                    "code_system": system,
                    "code": code,
                },
            )


def _first_admissible(values) -> str:
    for value in values:
        value = (value or "").strip()
        if value and is_admissible_cjk_term(value):
            return value
    return ""


# ---------------------------------------------------------------------------
# National Essential Medicines List
# ---------------------------------------------------------------------------

_EDL_HEADER = ("序号", "分类", "科目", "品种", "功能", "药品名称")
# Dosage forms, which is what 中成药 parentheses contain. Listed so the split is
# by meaning rather than by position: 中成药 parentheses hold forms, 化学药
# parentheses hold aliases, and the same shape means opposite things.
_DOSAGE_FORMS = frozenset({
    "片", "片剂", "颗粒", "颗粒剂", "胶囊", "软胶囊", "硬胶囊", "胶丸", "胶囊剂",
    "丸", "散", "散剂", "膏", "软膏", "乳膏", "凝胶", "栓", "酊", "露", "液",
    "口服液", "合剂", "糖浆", "注射液", "滴丸", "滴眼液", "气雾剂", "喷雾剂",
    "涂剂", "贴膏", "膜", "洗剂", "粉", "冻干", "蜜炼", "肠溶片", "缓释片",
    "分散片", "泡腾片", "咀嚼片", "口崩片", "干混悬剂", "混悬液", "乳剂",
})


def parse_essential_medicines(path: Path | str) -> Iterator[TerminologyTerm]:
    """Yield drug and drug-class terms from the National Essential Medicines List.

    The Chinese name is canonical; the English name (when present) is an alias, so
    ``左氧氟沙星`` and ``Levofloxacin`` reach the same rows — the dense leg
    benefits from the Latin form and users type both.

    ``科目``/``品种`` (二级分类, e.g. 一、抗微生物药 → （一）青霉素类) are emitted
    as ``drug_class`` terms, which gives class-level queries ("青霉素类有哪些")
    something to match.
    """
    from packages.external.xlsx import read_rows

    rows = list(read_rows(path))
    header_at = _find_header(rows)
    if header_at is None:
        raise ValueError(f"{path}: no header row matching {_EDL_HEADER}")
    index = {name: i for i, name in enumerate(rows[header_at])}

    classes: set[str] = set()
    seen: set[str] = set()
    for row in rows[header_at + 1:]:
        raw_name = _cell(row, index["药品名称"])
        if not raw_name:
            continue
        category = _cell(row, index.get("分类", -1))
        subject = _strip_ordinal(_cell(row, index.get("科目", -1)))
        variety = _strip_ordinal(_cell(row, index.get("品种", -1)))

        for cls in (subject, variety):
            if cls and cls not in classes and is_admissible_cjk_term(cls):
                classes.add(cls)
                yield TerminologyTerm(
                    canonical_name=cls,
                    entity_type="drug_class",
                    attributes={"source": "nhsa_edl_2026", "category": category},
                )

        zh, english = _split_drug_name(raw_name)
        names = _expand_chinese_name(zh, category)
        if not names:
            continue
        canonical, extra_aliases = names[0], names[1:]
        if canonical in seen or not is_admissible_cjk_term(canonical):
            continue
        seen.add(canonical)
        aliases = tuple(
            dict.fromkeys(
                [a for a in extra_aliases if a] + ([english] if english else [])
            )
        )
        yield TerminologyTerm(
            canonical_name=canonical,
            entity_type="drug",
            aliases=aliases,
            attributes={
                "source": "nhsa_edl_2026",
                "category": category,
                "subject": subject,
                "variety": variety,
            },
        )


def _find_header(rows: list[list[str]]) -> int | None:
    """Locate the header row; the file's first row is a merged title banner."""
    for i, row in enumerate(rows[:10]):
        if all(col in row for col in _EDL_HEADER):
            return i
    return None


def _split_drug_name(raw: str) -> tuple[str, str]:
    """Split ``药品名称`` into (Chinese name, English name).

    The cell holds the two on separate lines, but the English name may itself be
    wrapped over several lines by the source PDF's layout — so everything after
    the first line is *joined*, not indexed. Taking ``lines[1]`` yields fragments
    like "Amoxicillin and" for 48 of the 816 rows.
    """
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return "", ""
    zh = lines[0]
    if len(lines) == 1:
        return zh, ""
    english = _normalize_latin(" ".join(lines[1:]))
    # A trailing parenthetical on the English leg is a synonym of the English name
    # ("Arsenic Trioxide （Arsenious Acid）"), not part of it.
    english = re.sub(r"\s*[（(][^）)]*[）)]\s*$", "", english).strip()
    return zh, english


def _expand_chinese_name(zh: str, category: str) -> list[str]:
    """Chinese name → [canonical, *aliases], resolving parentheses by 分类.

    化学药 parentheses hold an alternative name (``坦洛新（坦索罗辛）`` →
    坦洛新 + 坦索罗辛). 中成药 parentheses hold dosage forms
    (``银翘解毒丸（颗粒、胶囊、片）`` → 银翘解毒丸 only) which must never become
    terms: ``片`` and ``胶囊`` occur in almost every drug query.

    The distinction is checked against `_DOSAGE_FORMS` rather than trusted from
    分类 alone, so a 化学药 row that happens to list forms is still handled.
    """
    zh = zh.strip()
    if not zh:
        return []

    # Top-level "、" separates two distinct products
    # ("强力枇杷膏（蜜炼）、强力枇杷露"). Split before touching parentheses so a
    # form list inside them is not mistaken for a product separator.
    products = [p.strip() for p in _split_top_level(zh) if p.strip()]

    out: list[str] = []
    for product in products:
        match = re.match(r"^(.*?)\s*[（(]([^）)]*)[）)]\s*(.*)$", product)
        if match is None:
            out.append(product)
            continue
        stem, inner, tail = match.group(1).strip(), match.group(2).strip(), match.group(3).strip()
        base = f"{stem}{tail}".strip() or stem
        out.append(base)
        parts = [p.strip() for p in re.split(r"[、,，/]", inner) if p.strip()]
        # Forms → drop. Anything else is an alias, but only for 化学药: a 中成药
        # parenthetical that is not a recognized form is far more likely to be an
        # unlisted dosage form than a drug synonym.
        if all(p in _DOSAGE_FORMS for p in parts):
            continue
        if category == "化学药":
            for part in parts:
                if part in _DOSAGE_FORMS:
                    continue
                # A single-character parenthetical is a character variant
                # ("美沙拉秦（嗪）" = 美沙拉嗪), i.e. the stem's last character
                # swapped — not a term on its own.
                if len(part) == 1 and stem:
                    out.append(stem[:-1] + part)
                else:
                    out.append(part)
    return list(dict.fromkeys(n for n in out if n))


def _split_top_level(value: str) -> list[str]:
    """Split on ``、`` that is outside parentheses."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in value:
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth = max(0, depth - 1)
        if ch == "、" and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(ch)
    parts.append("".join(current))
    return parts


def _strip_ordinal(value: str) -> str:
    """Drop the enumeration prefix from a classification label.

    ``一、抗微生物药`` → ``抗微生物药``; ``（一）青霉素类`` → ``青霉素类``. The
    ordinal is layout, and leaving it in makes the class name unmatchable.
    """
    value = (value or "").strip()
    value = re.sub(r"^[（(][一二三四五六七八九十百]+[）)]\s*", "", value)
    value = re.sub(r"^[一二三四五六七八九十百]+、\s*", "", value)
    # The source has spaced-out headings ("十五、抗 肿 瘤 药").
    return re.sub(r"(?<=[一-鿿])\s+(?=[一-鿿])", "", value).strip()


def _cell(row: list[str], index: int) -> str:
    if index is None or index < 0 or index >= len(row):
        return ""
    return (row[index] or "").strip()
