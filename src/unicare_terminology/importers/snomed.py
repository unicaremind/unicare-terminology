"""SNOMED CT release → §19 ``entity_registry`` terms + concept relationships.

The term table had no English clinical coverage: `entity_registry` was empty, so
every query fell through to the LLM planner. `packages.external.cn_terminology`
closed that for Chinese national releases; this module is the same job for SNOMED
CT, the authoritative source for disorders, procedures, findings, and substances.

What is read, and what is deliberately not
------------------------------------------
* **Snapshot, not Full.** Snapshot is the current view of each component; Full
  holds every historical revision and would resurrect retired concepts. Only rows
  with ``active=1`` are read. Same choice, same reason, as
  ``ops/deploy/build-snomed-drug-graph.py``.
* **Concept file gates membership.** ``active=1`` on a *description* is not
  enough. This release has 537,781 concepts carrying an active FSN but only
  386,110 active concepts: 151,671 concepts were retired without their
  description rows being deactivated in step. Reading descriptions alone admits
  ``Sprain`` (retired 2003) and ``BIZOLIN GEL`` (retired 2009) as live clinical
  terms. ``sct2_Concept_Snapshot`` is therefore read first and used as the
  membership gate.
* **Descriptions and Relationships otherwise.** The Language refset (390MB)
  decides *which synonym is preferred* for a dialect; we take the FSN as
  canonical and admit the rest as equal aliases, so it buys nothing here. Map and
  Content refsets are separate imports.
* **FSN as canonical, semantic tag stripped.** The release writes
  ``Asthma (disorder)``. That parenthesized tag is metadata, and a query for
  "asthma" never contains it — leaving it on would produce a term that matches
  nothing. The tag is stripped for the term and kept in ``attributes``.

Admission
---------
The release carries 1.41M active English descriptions, and a large share of them
cannot serve as retrieval terms. Measured against this release: 380 active
synonyms are ≤2 characters, and the ≤3 band holds ``Age``, ``Gas``, ``Cut``,
``Dog``, ``Cup``, ``Bag``. An active term goes straight into the sparse leg's
OR-set and becomes a graph-traversal seed, so admitting those actively degrades
retrieval instead of merely failing to help — the judgement
``cn_terminology`` records as "over-admission is worse than a miss".

Admission therefore reuses ``cn_terminology.is_admissible_cjk_term`` (the ≥3-char
Latin floor and the NOS/NEC residual-marker rule, which SNOMED uses for exactly
the same purpose ICD does) plus two release-specific rules in
:func:`is_admissible_concept`.
"""
from __future__ import annotations

import csv
import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Iterator

from unicare_terminology.importers.cn_terminology import TerminologyTerm, is_admissible_cjk_term

logger = logging.getLogger(__name__)

# A single Description row can be very long; the module-level default (128KB) is
# ample, but Relationship rows in some editions exceed it.
csv.field_size_limit(10_000_000)

# Description typeIds. Verified against this release's own rows.
_FSN = "900000000000003001"
_SYNONYM = "900000000000013009"

# Relationship typeIds worth projecting into the graph. Lifted verbatim from
# ``ops/deploy/build-snomed-drug-graph.py``, where they were checked against the
# release's Description rows rather than recalled from memory.
REL_TYPES: dict[str, str] = {
    "116680003": "is_a",
    "127489000": "has_active_ingredient",
    "411116001": "has_manufactured_dose_form",
    "762949000": "has_precise_active_ingredient",
    "732943007": "has_basis_of_strength_substance",
    "732945000": "has_presentation_strength_numerator_unit",
    "1142139005": "count_of_base_of_active_ingredient",
}

#: Relationship names that mean "X is a component of Y" rather than "X is a kind
#: of Y". The graph projection maps these to PART_OF and ``is_a`` to IS_A.
COMPOSITION_RELS: frozenset[str] = frozenset({
    "has_active_ingredient",
    "has_precise_active_ingredient",
    "has_basis_of_strength_substance",
    "has_manufactured_dose_form",
})

# Trailing "(semantic tag)" on a fully specified name — the release's own
# statement of what kind of thing the concept is.
_TAG = re.compile(r"\s*\(([^)]+)\)\s*$")

#: Semantic tags that name release metadata rather than clinical vocabulary.
#: 1,365 concepts in this release; as active terms they would match navigational
#: and namespace strings that no clinical query means.
_EXCLUDED_TAGS: frozenset[str] = frozenset({
    "namespace concept",
    "foundation metadata concept",
    "navigational concept",
    "linkage concept",
    "link assertion",
    "core metadata concept",
    "OWL metadata concept",
    # The "SNOMED CT Model Component" root itself. One concept, but it is the
    # parent of the whole metadata subtree and useless as a clinical term.
    "metadata",
    # SNOMED's concept-model ATTRIBUTE hierarchy: 1,150 concepts that name the
    # RELATIONS between clinical concepts, not clinical concepts themselves —
    # "Finding site", "Has active ingredient", "Causative agent", and the bare
    # connectives "With" / "Without" / "Is a" / "Part". They are the edge labels
    # of the release's own logical definitions, which is why `REL_TYPES` above
    # refers to them by SCTID. As retrieval terms they are actively harmful:
    # "With" matched the clinical query 'patient with asthma taking aspirin' and
    # took one of the planner's 8 entity slots away from "asthma".
    "attribute",
})

#: FSN prefixes marking withdrawn or classification-scaffold concepts. Measured in
#: this release: 4,051 concepts whose FSN begins "Retired", 7,550 beginning "X-".
_EXCLUDED_FSN_PREFIXES = ("Retired", "X-")

#: Words carrying no clinical discrimination on their own. Only ever applied to a
#: term made up ENTIRELY of them (see :func:`_is_all_function_words`) — "Patient"
#: is rejected, "Patient transfer" is not — so this is a floor on specificity, not
#: a stopword list applied inside terms.
#:
#: Needed because the ≥3-character Latin floor `cn_terminology` supplies is a
#: length test, and these clear it while matching almost every clinical query.
#: Measured against the imported release: 67 names caught across canonical names
#: and aliases, every one of them `qualifier value` or `attribute` scaffolding
#: ("Present", "Absent", "Not done", "Other", "Unknown", "For", "Person",
#: "Unspecified"). The one non-obvious catch is "PER (body structure)" — a genuine
#: concept, but its only name is a 3-letter string that would match the word "per"
#: in any dosage phrase, so losing it is right.
#:
#: The list is deliberately short and hand-verified rather than borrowed from an
#: NLP stopword corpus. A general English stopword list contains "no", "not",
#: "against", "may" — words that carry clinical meaning inside a term — and the
#: cost of a wrong entry here is silent zero-recall for a real concept.
_FUNCTION_WORDS: frozenset[str] = frozenset({
    "a", "an", "and", "as", "at", "be", "below", "both", "but", "by", "for",
    "from", "if", "in", "into", "is", "it", "its", "no", "none", "not", "of",
    "off", "on", "onto", "or", "other", "over", "per", "plus", "some", "such",
    "than", "that", "the", "then", "this", "to", "under", "unless", "until",
    "up", "upon", "was", "were", "when", "where", "which", "while", "with",
    "within", "without", "yes", "addition", "present", "absent", "known",
    "unknown", "done", "patient", "person", "people", "subject", "use", "used",
    "take", "taken", "give", "given", "entire", "part", "all", "any", "each",
    "more", "less", "most", "least", "same", "only",
    # Metalanguage: words the release uses to talk about concepts rather than to
    # name them. "Type (property)" carries the bare alias "Type", which matched
    # 'metformin for type 2 diabetes mellitus' and displaced a real expansion.
    # Kept narrow on purpose — "observation" and "finding" were candidates and are
    # excluded, because they cost "Patient observation (procedure)" and "General
    # observation (regime/therapy)", both of which are real vocabulary.
    "type", "types", "property", "properties", "value", "values", "kind",
    "general", "specific", "unspecified",
})

_WORD_SPLIT = re.compile(r"[^A-Za-z0-9]+")


def _is_all_function_words(term: str) -> bool:
    """Whether every token of ``term`` is a function word.

    A term with no alphanumeric token at all returns False and is left to the
    other rules — this answers "is it entirely function words", and an empty
    token list is not evidence of that.
    """
    tokens = [token for token in _WORD_SPLIT.split(term.lower()) if token]
    return bool(tokens) and all(token in _FUNCTION_WORDS for token in tokens)


def strip_semantic_tag(fsn: str) -> tuple[str, str]:
    """Split an FSN into ``(term, semantic_tag)``.

    ``"Asthma (disorder)"`` → ``("Asthma", "disorder")``. An FSN with no tag
    returns an empty tag rather than raising — the release does contain a handful.
    """
    match = _TAG.search(fsn)
    if match is None:
        return fsn.strip(), ""
    return fsn[: match.start()].strip(), match.group(1).strip()


def is_admissible_alias(synonym: str) -> bool:
    """Whether a synonym should be stored as a retrieval alias.

    Separate from :func:`is_admissible_concept` and deliberately not derived from
    it: an alias has no semantic tag of its own and is not an FSN, so only the
    name-shape rules apply. It needs its own floor because an alias matches
    queries independently of the concept that owns it — "With - dosing instruction
    fragment" is an admissible ``qualifier value`` whose synonym is the bare word
    "With", and that alias is what reached a clinical query's seed set.

    Public so ``ops/deploy/prune-snomed-inadmissible.py`` can apply the same rule
    to already-stored rows rather than transcribing it into SQL.
    """
    return is_admissible_cjk_term(synonym) and not _is_all_function_words(synonym)


def is_admissible_concept(term: str, semantic_tag: str) -> bool:
    """Whether a SNOMED concept should become an ACTIVE retrieval term.

    Layered on ``cn_terminology.is_admissible_cjk_term``, which already supplies
    the ≥3-character Latin floor and rejects NOS/NEC residual buckets. The three
    additional rules are release-specific and measured (see module docstring).
    """
    if semantic_tag in _EXCLUDED_TAGS:
        return False
    if term.startswith(_EXCLUDED_FSN_PREFIXES):
        return False
    if _is_all_function_words(term):
        return False
    return is_admissible_cjk_term(term)


def terminology_dir(release: Path) -> Path:
    """Locate ``Snapshot/Terminology`` under a release root."""
    directory = release / "Snapshot" / "Terminology"
    if not directory.is_dir():
        raise FileNotFoundError(f"no Snapshot/Terminology under {release}")
    return directory


def find_release_file(directory: Path, prefix: str) -> Path:
    """The single release file in ``directory`` starting with ``prefix``."""
    hits = sorted(directory.glob(f"{prefix}*.txt"))
    if not hits:
        raise FileNotFoundError(f"no {prefix}*.txt in {directory}")
    return hits[0]


def release_files(release: Path) -> tuple[Path, Path, Path]:
    """Return ``(concept_path, description_path, relationship_path)``."""
    directory = terminology_dir(release)
    return (
        find_release_file(directory, "sct2_Concept_Snapshot"),
        find_release_file(directory, "sct2_Description_Snapshot-en"),
        find_release_file(directory, "sct2_Relationship_Snapshot"),
    )


def _iter_rows(path: Path) -> Iterator[dict[str, str]]:
    """Stream a tab-separated release file as dicts, active rows only."""
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle, delimiter="\t"):
            if row.get("active") == "1":
                yield row


def load_active_concept_ids(release: Path | str) -> set[str]:
    """Concept ids the release states are currently active.

    The membership gate for every other file. A description or relationship row
    can be active while its concept is not (151,671 such concepts in the
    2026-03-01 US edition), so trusting the description's own ``active`` flag
    admits long-retired concepts as live clinical terms.
    """
    concept_path, _, _ = release_files(Path(release))
    ids = {row["id"] for row in _iter_rows(concept_path)}
    logger.info("SNOMED concepts: %d active in %s", len(ids), concept_path.name)
    return ids


def parse_snomed_release(release: Path | str) -> Iterator[TerminologyTerm]:
    """Yield one :class:`TerminologyTerm` per admissible active SNOMED concept.

    ``canonical_name`` is the tag-stripped FSN — the term table matches
    natural-language queries, so the human name is the key and the SCTID travels
    in ``attributes`` for traceability. That split matters downstream:
    ``services/retrieval/term_table_planner._is_term_id`` drops id-shaped
    canonical names from the expansion set, so storing ``SCTID:195967001`` as the
    canonical name would make the row unusable for retrieval.

    Not streaming in the strict sense: a concept's FSN and synonyms are scattered
    across the 1.41M-row description file, so descriptions are accumulated per
    conceptId before any term can be emitted. Peak footprint is one dict per
    concept (386k concepts in this release), which is why only admitted synonyms
    are retained rather than all 1.41M strings.
    """
    release = Path(release)
    _, description_path, _ = release_files(release)
    active_concepts = load_active_concept_ids(release)

    fsn_by_concept: dict[str, str] = {}
    synonyms_by_concept: dict[str, list[str]] = defaultdict(list)

    rows_read = 0
    for row in _iter_rows(description_path):
        rows_read += 1
        type_id = row["typeId"]
        if type_id not in (_FSN, _SYNONYM):
            continue
        concept_id, term = row["conceptId"], row["term"].strip()
        # An active description on a retired concept is common in a Snapshot; the
        # Concept file is the authority on whether the concept still exists.
        if not term or concept_id not in active_concepts:
            continue
        if type_id == _FSN:
            fsn_by_concept[concept_id] = term
        # Synonyms are filtered on admission here rather than after grouping so
        # the rejected 500k+ short/residual strings never occupy memory.
        #
        # The function-word floor applies to synonyms too, and independently of
        # the concept's own admissibility: an alias matches queries on its own, so
        # an admissible concept can still carry an inadmissible name. "With -
        # dosing instruction fragment" is a legitimate `qualifier value` whose
        # synonym is the bare word "With", and that alias — not the canonical
        # name — is what surfaced as a graph seed for a clinical query.
        elif is_admissible_alias(term):
            synonyms_by_concept[concept_id].append(term)

    logger.info(
        "SNOMED descriptions: %d active rows read, %d concepts with an FSN",
        rows_read, len(fsn_by_concept),
    )

    emitted = rejected = 0
    for concept_id, fsn in fsn_by_concept.items():
        term, semantic_tag = strip_semantic_tag(fsn)
        if not is_admissible_concept(term, semantic_tag):
            rejected += 1
            continue
        # The FSN itself is excluded from aliases (it is the canonical name), but
        # a synonym equal to it after case folding would duplicate the term and
        # consume the planner's per-entity alias budget for nothing.
        seen = {term.lower()}
        aliases: list[str] = []
        for synonym in synonyms_by_concept.get(concept_id, ()):
            key = synonym.lower()
            if key in seen:
                continue
            seen.add(key)
            aliases.append(synonym)

        emitted += 1
        yield TerminologyTerm(
            canonical_name=term,
            entity_type="ontology_term",
            aliases=tuple(aliases),
            attributes={
                "snomed_ct": concept_id,
                "semantic_tag": semantic_tag,
                "fsn": fsn,
                "label": term,
                "code_system": "SNOMED_CT",
            },
        )

    logger.info(
        "SNOMED concepts: %d admitted, %d rejected by admission rules",
        emitted, rejected,
    )


def parse_snomed_relationships(
    release: Path | str,
    *,
    rel_types: dict[str, str] | None = None,
    concept_ids: Iterable[str] | None = None,
) -> Iterator[dict[str, str]]:
    """Yield ``{source, type, target}`` triples for in-vocabulary relationships.

    Streams the relationship file and emits directly — no adjacency index. The
    hierarchy walk in ``ops/deploy/build-snomed-drug-graph.py`` needs one because
    it expands outward from a small matched set; a full import already covers
    every concept, so a single pass suffices and peak memory stays flat over the
    404MB file.

    ``concept_ids``, when given, restricts output to edges whose *both* endpoints
    are in that set — pass the ids actually admitted as terms and the result
    contains no edge the graph projection would have to drop. Without it, both
    endpoints are still gated on the release's active-concept set, for the same
    reason descriptions are: an active relationship row can reference a retired
    concept.
    """
    release = Path(release)
    _, _, relationship_path = release_files(release)
    types = REL_TYPES if rel_types is None else rel_types
    allowed = (
        set(concept_ids) if concept_ids is not None
        else load_active_concept_ids(release)
    )

    kept = dropped = 0
    for row in _iter_rows(relationship_path):
        rel = types.get(row["typeId"])
        if rel is None:
            continue
        source, target = row["sourceId"], row["destinationId"]
        if source not in allowed or target not in allowed:
            dropped += 1
            continue
        kept += 1
        yield {"source": source, "type": rel, "target": target}

    logger.info(
        "SNOMED relationships: %d edges kept, %d dropped (endpoint not in scope)",
        kept, dropped,
    )


__all__ = [
    "COMPOSITION_RELS",
    "REL_TYPES",
    "find_release_file",
    "is_admissible_concept",
    "load_active_concept_ids",
    "parse_snomed_relationships",
    "parse_snomed_release",
    "release_files",
    "strip_semantic_tag",
    "terminology_dir",
]
