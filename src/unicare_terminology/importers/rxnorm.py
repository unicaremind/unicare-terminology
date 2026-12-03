"""RxNorm RRF release → §19 ``entity_registry`` terms + concept relationships.

Companion to :mod:`packages.external.snomed`. SNOMED covers disorders, procedures
and substances; RxNorm is the authoritative US drug vocabulary and the
``primary_system`` the medication concept declares in
``shared.contracts.constants.medical_concept_sids`` — so a Drug node's coding is
an RXCUI, and without RxNorm in the term table a query naming a brand or
ingredient has nothing to match.

RRF format
----------
Pipe-delimited, no header row, one trailing empty field per line. Column order is
read from the release's own ``scripts/mysql/Table_scripts_mysql_rxn.sql`` rather
than from memory — the indices below are that file's column order, and
:func:`_check_layout` re-verifies the shape of every row it parses so a release
whose layout shifts fails loudly instead of silently mapping TTY onto CODE.

What is read, and what is deliberately not
------------------------------------------
* **``SAB='RXNORM'`` only.** Of 244,862 RXNCONSO rows, 140,813 are RXNORM and
  104,038 are MTHSPL — the latter is FDA Structured Product Label data (labeler
  names, SPL set ids), not vocabulary. Admitting it would put packaging strings
  into the term table.
* **``STYPE='CUI'`` relations only.** RXNREL holds 1,997,418 AUI/AUI rows (atom
  to atom) and 553,890 CUI/CUI rows (concept to concept). The graph projects
  concepts, so atom-level relations are noise here.
* **Forward RELA only.** RxNorm states every relation twice — ``has_ingredient``
  and ``ingredient_of`` are the same edge from both ends. Keeping both would
  double every edge in the graph, so :data:`FORWARD_RELS` lists one direction.
* **``SUPPRESS='N'``.** Every SAB=RXNORM row in this release is already ``N``, but
  the check is explicit: a future release marking a concept suppressed must not
  quietly enter the term table as active vocabulary.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path
from typing import Iterator

from unicare_terminology.importers.cn_terminology import is_admissible_cjk_term
from unicare_terminology.importers.cn_terminology import TerminologyTerm

logger = logging.getLogger(__name__)

# Column indices, 0-based, from scripts/mysql/Table_scripts_mysql_rxn.sql.
#
# The ``_COLUMNS`` counts are one MORE than that file declares: every RRF line
# ends with a trailing ``|``, so splitting yields a final empty field. Measured
# per file rather than derived — RXNCONSO declares 18 columns and splits to 19,
# RXNREL 16 to 17, RXNSAT 13 to 14.
_CONSO_RXCUI, _CONSO_SAB, _CONSO_TTY, _CONSO_STR, _CONSO_SUPPRESS = 0, 11, 12, 14, 16
_CONSO_COLUMNS = 19

_REL_RXCUI1, _REL_STYPE1, _REL_RXCUI2, _REL_STYPE2, _REL_RELA = 0, 2, 4, 6, 7
_REL_COLUMNS = 17

_SAT_RXCUI, _SAT_ATN, _SAT_SAB, _SAT_ATV = 0, 8, 9, 10
_SAT_COLUMNS = 14

_RXNORM_SAB = "RXNORM"

#: Term types worth carrying, in preference order for choosing the canonical name.
#: An ingredient name ("mesna") is the most useful term for retrieval, a brand
#: name next, then the clinical/branded drug forms. PSN (prescribable name) sits
#: last as a fallback: it is always present but is the most verbose form.
CANONICAL_TTY_ORDER: tuple[str, ...] = (
    "IN",      # ingredient
    "PIN",     # precise ingredient
    "MIN",     # multiple ingredients
    "BN",      # brand name
    "SCD",     # semantic clinical drug
    "SBD",     # semantic branded drug
    "SCDC",    # semantic clinical drug component
    "SBDC",    # semantic branded drug component
    "SCDF",    # semantic clinical drug form
    "SBDF",    # semantic branded drug form
    "SCDG",    # semantic clinical dose form group
    "SBDG",    # semantic branded dose form group
    "DF",      # dose form
    "DFG",     # dose form group
    "BPCK",    # branded pack
    "GPCK",    # generic pack
    "PSN",     # prescribable name
)
_TTY_RANK = {tty: i for i, tty in enumerate(CANONICAL_TTY_ORDER)}

#: Term types admitted as *aliases* but never as the canonical name. These are the
#: synonym types (28,314 SY + 9,824 TMSY rows in this release) — exactly what the
#: alias field is for, and the largest source of alternate spellings and
#: abbreviations a query might use. They are excluded from
#: :data:`CANONICAL_TTY_ORDER` because a synonym is by definition not the concept's
#: preferred name; restricting the canonical pick to the named forms keeps
#: ``canonical_name`` stable across releases.
ALIAS_ONLY_TTYS: frozenset[str] = frozenset({
    "SY",     # designated synonym
    "TMSY",   # tall man lettering synonym
})

#: RELA values kept, one per logical edge. The inverse of each (``ingredient_of``,
#: ``tradename_of``, ``constitutes``, ``dose_form_of``, ...) is dropped.
FORWARD_RELS: dict[str, str] = {
    "isa": "is_a",
    "has_ingredient": "has_ingredient",
    "has_ingredients": "has_ingredient",
    "has_precise_ingredient": "has_precise_ingredient",
    "has_tradename": "has_tradename",
    "consists_of": "consists_of",
    "has_dose_form": "has_dose_form",
    "has_doseformgroup": "has_dose_form_group",
    "has_form": "has_form",
    "has_boss": "has_basis_of_strength",
    "has_part": "has_part",
    "contains": "contains",
    "has_quantified_form": "has_quantified_form",
}

#: Relation names that mean "component of" rather than "kind of" — mapped to
#: PART_OF by the graph projection, while ``is_a`` maps to IS_A.
COMPOSITION_RELS: frozenset[str] = frozenset({
    "has_ingredient",
    "has_precise_ingredient",
    "consists_of",
    "has_dose_form",
    "has_dose_form_group",
    "has_basis_of_strength",
    "has_part",
    "contains",
})

#: RXNSAT attributes worth keeping on the term, mapped to the key they take in
#: ``attributes``. Names verified against this release's actual ATN distribution,
#: not assumed.
#:
#: **No ATC here, deliberately.** The medication concept carries ATC as a secondary
#: system, so an RXCUI→ATC attribute would be the natural way to reconcile a Vault
#: Drug node (which persists ``atc_code``) against an RxNorm coding — but this
#: release does not contain one. It is the *Prescribable* subset
#: (``Readme_Full_Prescribe_06012026.txt``), and a scan of all 3.3M RXNSAT rows
#: finds zero ``ATN='ATC'``: the ATC crosswalk is UMLS-licensed and ships
#: separately. ``ops/deploy/build-atc-crosswalk.py`` is the path for that; naming
#: the key here would produce a field that is silently always absent.
_KEPT_ATTRIBUTES: dict[str, str] = {
    "RXN_AVAILABLE_STRENGTH": "available_strength",
    "RXN_STRENGTH": "strength",
    "RXN_HUMAN_DRUG": "human_drug",
    "RXTERM_FORM": "dose_form",
    "SCHEDULE": "dea_schedule",
    "RXN_BOSS_FROM": "basis_of_strength_from",
    # Basis-of-strength substance and its numerator/denominator. These are what
    # make two products comparable by dose rather than only by name, which is the
    # difference between "same ingredient" and "same strength" for any downstream
    # substitution or interaction check.
    "RXN_BOSS_STRENGTH_NUM_VALUE": "strength_numerator_value",
    "RXN_BOSS_STRENGTH_NUM_UNIT": "strength_numerator_unit",
    "RXN_BOSS_STRENGTH_DENOM_VALUE": "strength_denominator_value",
    "RXN_BOSS_STRENGTH_DENOM_UNIT": "strength_denominator_unit",
}


def _check_layout(fields: list[str], expected: int, path: Path, line_no: int) -> None:
    """Fail loudly if a row does not have the column count the parser assumes.

    RRF has no header, so a layout change is otherwise undetectable: the parser
    would keep reading, mapping the wrong column onto TTY or STR, and produce a
    term table full of plausible-looking garbage.
    """
    if len(fields) < expected:
        raise ValueError(
            f"{path.name}:{line_no}: expected >= {expected} pipe-delimited columns, "
            f"got {len(fields)} — release layout differs from "
            f"scripts/mysql/Table_scripts_mysql_rxn.sql"
        )


def _iter_rrf(path: Path, expected_columns: int) -> Iterator[list[str]]:
    """Stream a pipe-delimited RRF file as field lists."""
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            line = line.rstrip("\n")
            if not line:
                continue
            fields = line.split("|")
            _check_layout(fields, expected_columns, path, line_no)
            yield fields


def _rrf_path(rrf_dir: Path, name: str) -> Path:
    path = rrf_dir / name
    if not path.is_file():
        raise FileNotFoundError(f"no {name} in {rrf_dir}")
    return path


def parse_rxnorm_attributes(rrf_dir: Path | str) -> dict[str, dict[str, list[str]]]:
    """Load the RXNSAT attributes listed in :data:`_KEPT_ATTRIBUTES`, by RXCUI.

    Read separately from RXNCONSO because it is the largest file (3.3M rows,
    279MB) and only a handful of its 100+ attribute names are wanted; filtering
    during the scan keeps the retained set to the drug-relevant attributes rather
    than all 3.3M rows. 1.68M of those rows are ``SPL_SET_ID`` alone.
    """
    rrf_dir = Path(rrf_dir)
    path = _rrf_path(rrf_dir, "RXNSAT.RRF")
    attributes: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))

    kept = 0
    for fields in _iter_rrf(path, _SAT_COLUMNS):
        if fields[_SAT_SAB] != _RXNORM_SAB:
            continue
        key = _KEPT_ATTRIBUTES.get(fields[_SAT_ATN])
        if key is None:
            continue
        value = fields[_SAT_ATV].strip()
        if not value:
            continue
        bucket = attributes[fields[_SAT_RXCUI]][key]
        if value not in bucket:
            bucket.append(value)
            kept += 1

    logger.info(
        "RxNorm attributes: %d values kept across %d concepts", kept, len(attributes)
    )
    return {cui: dict(attrs) for cui, attrs in attributes.items()}


def parse_rxnorm_release(
    rrf_dir: Path | str, *, with_attributes: bool = True
) -> Iterator[TerminologyTerm]:
    """Yield one :class:`TerminologyTerm` per RxNorm concept.

    ``canonical_name`` is the concept's name under the highest-ranked TTY it has
    (see :data:`CANONICAL_TTY_ORDER`), never the RXCUI — the same reason SNOMED
    stores the FSN: ``term_table_planner._is_term_id`` drops id-shaped canonical
    names from expansion, so an RXCUI as canonical name would make the row
    unusable. The RXCUI travels in ``attributes``.
    """
    rrf_dir = Path(rrf_dir)
    conso_path = _rrf_path(rrf_dir, "RXNCONSO.RRF")
    sat = parse_rxnorm_attributes(rrf_dir) if with_attributes else {}

    # (rank, tty, str) per concept for the canonical pick, plus admitted aliases.
    best: dict[str, tuple[int, str, str]] = {}
    names: dict[str, list[str]] = defaultdict(list)

    rows_read = suppressed = 0
    for fields in _iter_rrf(conso_path, _CONSO_COLUMNS):
        if fields[_CONSO_SAB] != _RXNORM_SAB:
            continue
        if fields[_CONSO_SUPPRESS] not in ("", "N"):
            suppressed += 1
            continue
        tty = fields[_CONSO_TTY]
        rank = _TTY_RANK.get(tty)
        if rank is None and tty not in ALIAS_ONLY_TTYS:
            continue
        term = fields[_CONSO_STR].strip()
        if not term:
            continue
        rows_read += 1
        rxcui = fields[_CONSO_RXCUI]

        if rank is not None:
            current = best.get(rxcui)
            if current is None or rank < current[0]:
                best[rxcui] = (rank, tty, term)
        if is_admissible_cjk_term(term):
            names[rxcui].append(term)

    logger.info(
        "RxNorm RXNCONSO: %d SAB=RXNORM rows kept, %d concepts, %d suppressed",
        rows_read, len(best), suppressed,
    )

    emitted = rejected = 0
    for rxcui, (_, tty, canonical) in best.items():
        # The canonical name still has to clear admission — a concept whose only
        # name is a 2-character code is not a usable retrieval term.
        if not is_admissible_cjk_term(canonical):
            rejected += 1
            continue
        seen = {canonical.lower()}
        aliases: list[str] = []
        for name in names.get(rxcui, ()):
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            aliases.append(name)

        attributes: dict = {
            "rxcui": rxcui,
            "tty": tty,
            "label": canonical,
            "code_system": "RXNORM",
        }
        attributes.update(sat.get(rxcui, {}))

        emitted += 1
        yield TerminologyTerm(
            canonical_name=canonical,
            entity_type="ontology_term",
            aliases=tuple(aliases),
            attributes=attributes,
        )

    logger.info("RxNorm concepts: %d admitted, %d rejected", emitted, rejected)


def parse_rxnorm_relations(rrf_dir: Path | str) -> Iterator[dict[str, str]]:
    """Yield ``{source, type, target}`` concept-level triples from RXNREL.

    Direction: RXNREL reads ``RXCUI2 <RELA> RXCUI1``, not the other way round, so
    for ``has_ingredient`` RXCUI1 is the *ingredient* and RXCUI2 the drug. This is
    worth stating because getting it backwards inverts every composition edge in
    the graph while still producing a plausible-looking result.

    Verified against the release rather than assumed: RXCUI 44 (``mesna``, TTY=IN,
    a pure ingredient) appears as RXCUI1 on its ``has_ingredient`` rows and never
    as RXCUI2. An ingredient cannot contain a drug, so RXCUI1 is the ingredient
    end. The emitted edge is therefore ``RXCUI2 -> RXCUI1`` — source is the drug,
    target its ingredient, which is what the graph projection needs for
    ``Drug -[PART_OF]-> ingredient`` to read correctly.
    """
    rrf_dir = Path(rrf_dir)
    path = _rrf_path(rrf_dir, "RXNREL.RRF")

    kept = 0
    for fields in _iter_rrf(path, _REL_COLUMNS):
        if fields[_REL_STYPE1] != "CUI" or fields[_REL_STYPE2] != "CUI":
            continue
        rel = FORWARD_RELS.get(fields[_REL_RELA])
        if rel is None:
            continue
        source, target = fields[_REL_RXCUI2], fields[_REL_RXCUI1]
        if not source or not target:
            continue
        kept += 1
        yield {"source": source, "type": rel, "target": target}

    logger.info("RxNorm relations: %d concept-level edges kept", kept)


__all__ = [
    "CANONICAL_TTY_ORDER",
    "COMPOSITION_RELS",
    "FORWARD_RELS",
    "parse_rxnorm_attributes",
    "parse_rxnorm_relations",
    "parse_rxnorm_release",
]
