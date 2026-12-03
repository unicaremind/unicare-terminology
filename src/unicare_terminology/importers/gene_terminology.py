"""HGNC + NCBI Gene alias table → §19 ``entity_registry`` terms.

The term table had no gene coverage. That is a real retrieval gap rather than a
completeness itch: pharmacogenomics and oncology questions name genes, and a
query saying ``CYP2C19 慢代谢`` or ``EGFR 突变`` reaches the term table with
nothing to match, so it falls through to the LLM planner and pays its 21-27s
round trip (see ``services.retrieval.term_table_planner``). Gene *names* are also
exactly the kind of vocabulary the term table is for — reference data with a
closed alias set, not reasoning.

Input is ``data/gene_alias_table.csv``, a flat ``label,concept_key,source``
export merging two authorities:

* HGNC — 45,044 approved symbols, each with its long name, current aliases, and
  previously-approved symbols. ``concept_key`` is the stable ``HGNC:nnn`` id.
* NCBI Gene — 193,732 symbols with synonyms, covering the non-coding and
  provisional loci HGNC has not named. ``concept_key`` is the symbol itself.

``source`` values, and what each contributes:

===================  ==========================================  ============
source               example                                     role
===================  ==========================================  ============
``hgnc_symbol``      ``A1BG``                                    canonical
``hgnc_name``        ``alpha-1-B glycoprotein``                  alias
``hgnc_alias``       ``ACF`` (for ``A1CF``)                      alias
``hgnc_prev``        ``A1BGAS`` (renamed to ``A1BG-AS1``)        alias
``hgnc_alias_name``  ``iGb3 synthase``                           alias
``ncbi_symbol``      ``A1BG``                                    canonical
``ncbi_synonym``     ``A1B`` (for ``A1BG``)                      alias
===================  ==========================================  ============

Three things about this file make a naive read produce data that is silently
wrong rather than obviously broken.

1. **The two authorities are separate concepts in the CSV, and mostly the same
   genes.** 44,917 of HGNC's 45,044 symbols also appear as an NCBI
   ``concept_key``, so grouping by ``concept_key`` yields 238,776 concepts for
   193,859 genes — every well-known gene twice. Two registry rows for ``EGFR``
   is not a cosmetic duplicate: ``canonical_name`` is what the planner matches
   and it caps expansion at 8 entities, so the duplicate spends a slot to add
   nothing. :func:`parse_gene_alias_table` therefore keys on the SYMBOL and
   merges, carrying the ``HGNC:nnn`` id in ``attributes`` when there is one.

2. **An alias can name many genes, and the worst ones name dozens.** 642 aliases
   point at more than two genes — ``VH`` at 36, ``MT1`` at 23, ``HOX1`` at 20.
   These are legacy family-level labels, and admitting one puts 36 unrelated
   genes into ``expanded_terms`` and seeds the graph walk at all of them. They
   are dropped (:data:`_MAX_GENES_PER_ALIAS`); the 138,361 aliases naming one or
   two genes are kept.

3. **Symbols collide with ordinary clinical vocabulary, and the planner's
   matching regime decides whether that hurts.** ``REST``, ``MAX``, ``COMA``,
   ``ACHE``, ``CAD``, ``COPD`` and ``AIR`` are all real gene symbols. The
   planner matches ASCII terms on token boundaries and additionally requires a
   CASE-SENSITIVE match for all-caps terms of ≤5 characters, which is what makes
   them tolerable: ``COMA`` matches "COMA mutation" but not "patient in a coma".
   Longer symbols get no such protection — ``SELENOS`` and ``TIMELESS`` match
   case-insensitively — but those are not words a clinical query uses in another
   sense. So this module does NOT add a word denylist; it relies on the
   planner's existing regime, which is already tuned for exactly this hazard.

Admission is otherwise the narrow one the other importers use
(``is_admissible_cjk_term``): over-admission is worse than a miss, because
``expanded_terms`` feeds the sparse leg's OR-set and ``graph_seed_entities`` are
traversal roots.
"""
from __future__ import annotations

import csv
import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Iterator

from unicare_terminology.importers.cn_terminology import TerminologyTerm

logger = logging.getLogger(__name__)

#: Columns the export carries. Checked rather than assumed: the file is generated,
#: and a column rename would otherwise surface as "0 terms parsed" on a run that
#: reports success.
_COLUMNS = ("label", "concept_key", "source")

#: ``source`` values whose label is the gene's canonical symbol.
_SYMBOL_SOURCES = frozenset({"hgnc_symbol", "ncbi_symbol"})

#: ``source`` values whose label is a synonym. Ordered, because the order is the
#: order aliases are stored in and therefore the order the planner reports them:
#: the approved long name first (it is the most informative expansion), then
#: current aliases, then withdrawn symbols, then NCBI's synonyms.
_ALIAS_SOURCES = (
    "hgnc_name",
    "hgnc_alias",
    "hgnc_alias_name",
    "hgnc_prev",
    "ncbi_synonym",
)

#: An alias naming more than this many genes is dropped as a family-level label
#: rather than a synonym. Two is the line, and it is measured: the distribution
#: is bimodal — 136,118 aliases name exactly one gene and 2,885 name two
#: (paralogue pairs and pre/post-split symbols, where expanding to both is
#: right), then it falls off a cliff into legacy family labels. Allowing three
#: would recover 418 aliases and admit ``ASP``/``PAP`` (15 genes each); allowing
#: one would discard the 2,885 genuine pairs. Dropped aliases are counted and
#: logged, not silently discarded.
_MAX_GENES_PER_ALIAS = 2

#: A label with no letter at all — the export carries 27, from ``14-3-3`` to
#: ``464.2``. They are locus fragments, and as retrieval terms they match version
#: numbers, dosages and dates.
_HAS_LETTER = re.compile(r"[A-Za-z]")

#: Clinical abbreviations that must never become a gene ALIAS, because a clinician
#: writing them means the clinical thing essentially always.
#:
#: This list is the one piece of hand-curated judgement in the module, and it is
#: needed because the planner's usual protection does not apply here. Short
#: all-caps terms match case-SENSITIVELY, which is what makes ``COMA`` safe
#: against "patient in a coma" — but clinicians write these abbreviations in
#: caps, so "after PCI" and "CRP 升高" match the case-sensitive leg exactly.
#:
#: Measured against the live registry before this list existed: 21 of these were
#: reachable as a gene alias, and the damage is not theoretical. ``expanded_terms``
#: feeds the sparse leg's OR-set and the seeds are graph-traversal roots, so
#: ``PCI 术后抗血小板治疗`` seeded at ``SERPINA5`` and ``CRP 升高提示什么``
#: returned ONLY genes (``PPIAP10``, ``CSRP1``) — the C-reactive protein concept
#: was displaced out of the planner's 8-entity budget entirely.
#:
#: Only ALIASES are suppressed, not the gene rows. ``CRP``, ``CAD``, ``COPD`` and
#: ``BID`` are also approved gene symbols, and dropping those rows would make the
#: genes unreachable; a query naming the gene still finds it by symbol. What is
#: removed is the reverse path — the ordinary clinical abbreviation quietly
#: resolving to an unrelated gene.
#:
#: Deliberately static and hand-verified rather than derived by querying the
#: registry for "terms a clinical row already holds". That query is circular once
#: the gene rows are imported: ``AST``, ``CRP`` and ``GFR`` then look like gene
#: vocabulary and drop out of the very list meant to protect them.
_CLINICAL_ABBREVIATIONS: frozenset[str] = frozenset({
    # imaging and diagnostics
    "CT", "MRI", "PET", "CXR", "KUB", "ECG", "EKG", "EEG", "US",
    # labs
    "ALT", "AST", "ALP", "CRP", "ESR", "GFR", "HDL", "LDL", "LDH", "BUN",
    "PSA", "TSH", "INR", "PTT", "APTT", "MCV", "MCH", "LFT", "CBC",
    "WBC", "RBC", "HGB", "PLT", "CSF",
    # conditions and events
    "COPD", "CAD", "CHF", "CKD", "AKI", "UTI", "DVT", "TIA", "MI", "PE",
    "CVA", "DM", "HTN", "SOB",
    # procedures, care settings and orders
    "PCI", "CABG", "ICU", "CCU", "ER", "OR", "PCA", "NPO", "DNR", "PRN",
    "BID", "TID", "QID", "QD", "IV", "IM", "PO",
    # measures and assessments
    "BMI", "BP", "HR", "RR", "PT", "OT", "ROM", "ADL", "LOC",
    # body systems, written as abbreviations in clinical prose
    "GI", "GU", "CNS", "ENT",
})

#: Length floor, matching ``cn_terminology._MIN_LATIN_LEN``: Latin terms match on
#: token boundaries, so short ones are safer than CJK ones, but a 2-character
#: token is noise as a standalone term. It costs 40 real symbols — ``F8``
#: (haemophilia A), ``AR`` (androgen receptor), ``C3``, ``FH`` — which is a
#: genuine loss accepted for the same reason the other importers accept it: at
#: two characters the term matches far more queries than it informs.
_MIN_SYMBOL_LEN = 3


def parse_gene_alias_table(path: Path | str) -> Iterator[TerminologyTerm]:
    """Yield one ``gene`` term per gene from the HGNC/NCBI alias export.

    ``canonical_name`` is the symbol, not the long name: the symbol is what a
    clinical query types (``KRAS 突变``, not ``KRAS proto-oncogene 突变``), and
    the long name is kept as the first alias so both reach the row.

    Terms are materialized rather than streamed — the merge needs every row for a
    gene before it can emit it, and 430k rows of two short strings is ~90MB, well
    inside what the other importers already hold.
    """
    rows = _read_rows(path)

    # Symbol -> HGNC id, built first because HGNC's non-symbol rows are keyed by
    # `HGNC:nnn` and have to be attributed to a symbol before they can be merged.
    hgnc_symbol_of: dict[str, str] = {}
    for label, concept_key, source in rows:
        if source == "hgnc_symbol":
            hgnc_symbol_of[concept_key] = label
    hgnc_id_of = {symbol: hid for hid, symbol in hgnc_symbol_of.items()}

    # Gene -> {source: [labels]}, keyed case-sensitively on the symbol. The
    # registry's own matching is case-insensitive, and the export holds 18
    # case-variant pairs (`TRNA`/`trnA` — a nuclear gene and a mitochondrial
    # tRNA). Merging them here would be wrong (they are different genes) and
    # splitting them is futile (the upsert collapses them on `lower()` anyway),
    # so they are left as they are and the upsert's last-writer-wins applies.
    by_gene: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    unattributed = 0
    for label, concept_key, source in rows:
        if concept_key.startswith("HGNC:"):
            symbol = hgnc_symbol_of.get(concept_key)
            if symbol is None:
                # An HGNC id with no approved symbol row. None in this export,
                # but a regenerated one could carry a withdrawn record, and
                # silently attributing its aliases to nothing would lose them
                # without saying so.
                unattributed += 1
                continue
        else:
            symbol = concept_key
        by_gene[symbol][source].append(label)

    if unattributed:
        logger.warning(
            "%d rows carried an HGNC id with no hgnc_symbol row and were dropped",
            unattributed,
        )

    alias_owners = _alias_gene_counts(by_gene)
    ambiguous = {a for a, owners in alias_owners.items() if owners > _MAX_GENES_PER_ALIAS}

    emitted = 0
    rejected_symbols: list[str] = []
    dropped_aliases = 0
    dropped_clinical: set[str] = set()
    for symbol, sources in by_gene.items():
        if not _is_admissible_gene_label(symbol):
            rejected_symbols.append(symbol)
            continue

        aliases: list[str] = []
        seen = {symbol.lower()}
        for source in _ALIAS_SOURCES:
            for label in sources.get(source, ()):
                key = label.lower()
                if key in seen:
                    continue
                if not _is_admissible_gene_label(label):
                    seen.add(key)
                    continue
                if label in ambiguous:
                    seen.add(key)
                    dropped_aliases += 1
                    continue
                # An ordinary clinical abbreviation must not resolve to a gene.
                # Applied to aliases only — the gene keeps its own symbol row.
                if label in _CLINICAL_ABBREVIATIONS:
                    seen.add(key)
                    dropped_clinical.add(label)
                    continue
                seen.add(key)
                aliases.append(label)

        attributes: dict[str, object] = {
            "source": PROVENANCE,
            # Which authority named this gene, so a row can be traced back and a
            # future NCBI-only refresh can be scoped.
            "authorities": sorted(
                {"hgnc" if s.startswith("hgnc_") else "ncbi" for s in sources}
            ),
        }
        hgnc_id = hgnc_id_of.get(symbol, "")
        if hgnc_id:
            # The code travels in attributes rather than as a term, for the same
            # reason ICD codes do: the term table matches natural language, and
            # `HGNC:1097` is not something a query says.
            attributes["hgnc_id"] = hgnc_id

        emitted += 1
        yield TerminologyTerm(
            canonical_name=symbol,
            entity_type=ENTITY_TYPE,
            aliases=tuple(aliases),
            attributes=attributes,
        )

    logger.info(
        "gene table: %d genes admitted, %d symbols rejected, "
        "%d ambiguous aliases dropped (>%d genes each)",
        emitted, len(rejected_symbols), dropped_aliases, _MAX_GENES_PER_ALIAS,
    )
    if dropped_clinical:
        # Named rather than counted: this is the rule most likely to be wrong in
        # either direction, so an operator needs to see exactly what it caught.
        logger.info(
            "clinical abbreviations suppressed as aliases (the gene keeps its "
            "own symbol row): %s",
            ", ".join(sorted(dropped_clinical)),
        )
    if rejected_symbols:
        logger.info(
            "rejected symbols (below the 3-character Latin floor or letterless): %s",
            ", ".join(sorted(rejected_symbols)[:20]),
        )


#: ``attributes.source`` every row carries, and the value
#: ``_AUTHORITATIVE_SOURCE_PREFIXES`` in ``packages.db.repositories`` must
#: recognise by its ``hgnc_`` prefix — without that a re-import inserts on the
#: first run and then reports ``skipped=193819`` on every later one, which reads
#: like ordinary dedup.
#:
#: The date is the export's build date, not a release version, because the CSV
#: carries neither authority's release id. That is a real limitation: two exports
#: built the same day are indistinguishable in ``attributes``. The import log's
#: file checksum is what actually distinguishes them.
PROVENANCE = "hgnc_ncbi_gene_20260825"

#: Not ``ontology_term``, which the other international importers use, and the
#: difference is load-bearing rather than taxonomic. ``TaxonomyProjector`` selects
#: ``WHERE entity_type = 'ontology_term'`` to find rows to project into Neo4j as
#: ``Concept`` nodes; this export carries no IS_A or PART_OF relationships, so
#: genes typed that way would be projected as 193,819 isolated nodes. A distinct
#: type also lets the review UI and ``list_entities_by_status`` filter genes out
#: of a clinical-terminology queue.
ENTITY_TYPE = "gene"


def _read_rows(path: Path | str) -> list[tuple[str, str, str]]:
    """Read the export, validating its header.

    Returns ``(label, concept_key, source)`` triples with whitespace stripped.
    Blank labels and blank concept keys are dropped here rather than deeper in,
    so the merge does not have to carry the case.
    """
    path = Path(path)
    rows: list[tuple[str, str, str]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in _COLUMNS if c not in (reader.fieldnames or ())]
        if missing:
            raise ValueError(
                f"{path}: missing column(s) {missing}; got {reader.fieldnames}"
            )
        for record in reader:
            label = (record.get("label") or "").strip()
            concept_key = (record.get("concept_key") or "").strip()
            source = (record.get("source") or "").strip()
            if not label or not concept_key:
                continue
            if source not in _SYMBOL_SOURCES and source not in _ALIAS_SOURCES:
                # An unrecognised source is skipped rather than treated as an
                # alias: a regenerated export adding, say, `ensembl_symbol` should
                # be a deliberate decision here, not silently admitted.
                logger.warning("unrecognised source %r — row skipped", source)
                continue
            rows.append((label, concept_key, source))
    return rows


def _alias_gene_counts(
    by_gene: dict[str, dict[str, list[str]]],
) -> dict[str, int]:
    """How many distinct genes each alias names.

    Counted over admissible aliases only, so a label rejected on shape does not
    inflate another alias's count and push it over the ambiguity cap.
    """
    owners: dict[str, set[str]] = defaultdict(set)
    for symbol, sources in by_gene.items():
        for source in _ALIAS_SOURCES:
            for label in sources.get(source, ()):
                if label.lower() == symbol.lower():
                    continue
                if not _is_admissible_gene_label(label):
                    continue
                owners[label].add(symbol)
    return {alias: len(genes) for alias, genes in owners.items()}


def _is_admissible_gene_label(label: str) -> bool:
    """Whether a symbol or alias should become a term or an alias.

    Deliberately NOT ``cn_terminology.is_admissible_cjk_term``, which is the
    obvious reuse and is wrong here. That function rejects any term containing
    ``NOS`` or ``NEC`` — ICD residual markers, where "gastritis NOS" names a
    leftover bucket — and applied to gene symbols it silently drops ``NOS1``,
    ``NOS2`` and ``NOS3`` (the nitric oxide synthases), ``NOSTRIN``, ``NECAP1``
    and 74 others. Those are exactly the genes a cardiovascular or
    pharmacogenomic query names, and the loss reports as a slightly smaller
    term count on a run that otherwise looks correct.

    What remains is the part that does transfer: the ≥3-character Latin floor,
    plus the letterless rule this module adds (a length test alone admits
    ``464.2`` and ``14.1``, which would match version numbers and dosages).
    """
    label = label.strip()
    if len(label) < _MIN_SYMBOL_LEN:
        return False
    return _HAS_LETTER.search(label) is not None
