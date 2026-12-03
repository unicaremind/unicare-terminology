"""UMLS Metathesaurus release → §19 ``entity_registry`` terms + concept relations.

Third member of the family that starts with :mod:`packages.external.cn_terminology`
(Chinese national releases) and continues in :mod:`packages.external.snomed` /
:mod:`packages.external.rxnorm` (one release each). UMLS is a different shape: it
is not a vocabulary but 197 of them, cross-linked by CUI, so the interesting work
here is deciding *what not to import* rather than how to parse RRF.

That distinction drives everything below. The 2026AA English subset is 10,755,691
atoms over 3,530,466 CUIs. Admitting it whole would put 20x the current term table
into the sparse leg's OR-set and into ``graph_seed_entities`` — the thing
``cn_terminology`` records as "over-admission is worse than a miss", at a scale
where it stops being a judgement call. Every filter is therefore measured against
the release, and the counts are quoted so a later reader can re-derive them.

Scope, measured
---------------
Starting at 3,530,466 CUIs, three gates bring it to 942,641 (2,585,238 atoms):

1. **Semantic type** (:data:`CLINICAL_SEMANTIC_TYPES`, from ``MRSTY.RRF``). The
   full type inventory is 127 entries and most of the mass is not clinical
   vocabulary: 337,780 Eukaryote, 237,999 Plant, 167,663 protein, 89,657 gene,
   151,024 Gene Ontology molecular-function CUIs. A query about a drug interaction
   does not name a fungus species, and 45,351 fungus names in the OR-set is 45,351
   chances to match a fragment of one.
2. **Source** (:data:`SOURCE_SCOPE`, ``MRCONSO.SAB``). Nineteen vocabularies of
   the 197. The exclusions are where the judgement is; see that constant.
3. **Name shape**. ``snomed.is_admissible_alias`` — reused rather than
   reimplemented, so the ≥3-char Latin floor and the function-word rule stay in
   one place — plus :data:`_RESIDUAL_RE` and :data:`_CATEGORY_NAMES`, both new here.

What is deliberately not read
-----------------------------
* **MRHIER.RRF** (44.8M rows, 7.0GB). The computable hierarchy, one row per
  path-to-root per atom. ``MRREL`` states the same parent links once per pair,
  which is what a graph projection needs; MRHIER's value is ancestor *paths*, and
  materializing 44.8M of them to recover edges already in MRREL is not a trade.
* **MRSAT.RRF** (105.8M rows, 9.9GB). Source attributes. The drug attributes worth
  keeping are already imported by ``rxnorm.parse_rxnorm_attributes`` from the
  RxNorm release proper, where the same values cost 3.3M rows instead of 105.8M.
* **Non-English atoms** (1,911,000 across 30 languages). Not out of preference:
  the Chinese leg of the term table comes from national releases via
  ``cn_terminology``, and UMLS's only Chinese source is ``LNC-ZH-CN`` (95,399
  atoms, all LOINC lab-panel strings in the machine format described at
  :data:`_LNC_DISPLAY_TTYS`). Spanish is the largest non-English at 2,031,002 and
  has no consumer in this system. Turning any of them on is a one-line change to
  :data:`_LANGUAGE`, deliberately left off rather than absent.
* **Definitions** (``MRDEF.RRF``, 487,338 rows). ``entity_registry`` has no
  definition column; a definition belongs to the document corpus, not the term
  table, and putting one in ``attributes`` would ship 140MB of prose that nothing
  reads.

The ATC crosswalk this release does carry
-----------------------------------------
``ops/deploy/build-atc-crosswalk.py`` states that the ATC index "is UMLS-licensed
and ships separately", and ``rxnorm._KEPT_ATTRIBUTES`` records that the RxNorm
Prescribable release has zero ``ATN='ATC'`` rows. This is that separate ship:
SAB=ATC is present with 7,660 atoms over 6,198 CUIs and 7,000 distinct ATC codes,
and 3,107 of those CUIs also carry an RxNorm ingredient atom — so the RXCUI→ATC
mapping neither script could build is derivable by CUI join here. See
:func:`parse_atc_crosswalk`.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Iterator

from unicare_terminology.importers.cn_terminology import TerminologyTerm
from unicare_terminology.importers.snomed import is_admissible_alias

logger = logging.getLogger(__name__)

# Column indices, 0-based, from the release's own MRFILES.RRF / MRCOLS.RRF rather
# than from memory. MRFILES declares MRCONSO with 18 columns and MRREL with 16;
# every RRF line ends with a trailing "|", so a split yields one more.
_CONSO_CUI, _CONSO_LAT, _CONSO_TS, _CONSO_STT = 0, 1, 2, 4
_CONSO_SAB, _CONSO_TTY = 11, 12
_CONSO_CODE, _CONSO_STR, _CONSO_SUPPRESS = 13, 14, 16
_CONSO_COLUMNS = 19

# ISPREF (column 6) is deliberately absent from the constants above, because
# reading it is the natural mistake here and it is a silent one.
#
# "Preferred" is stated twice in MRCONSO at two different scopes. TS=P marks the
# CUI's preferred term (LUI) and STT=PF marks that term's preferred string form,
# so TS=P + STT=PF identifies the concept's own preferred name — what a canonical
# name should be. ISPREF=Y marks the preferred atom *within one source*, which is
# a different question and answers it once per source.
#
# Requiring all three reads as "the most preferred name available" and is instead
# an accidental source filter. Measured on C0004096 (Asthma): 28 atoms satisfy all
# three, and of those the only English one is SAB=MTH — a source excluded from
# SOURCE_SCOPE for its synthetic names. The other 27 are Arabic, Czech, Japanese,
# Korean, Spanish. So the three-way test drops asthma from the import entirely
# while every log line still reads as success. TS=P + STT=PF alone yields 942,404
# concepts against 838,674, and asthma is among the ~104,000 recovered.

_REL_CUI1, _REL_STYPE1, _REL_REL = 0, 2, 3
_REL_CUI2, _REL_STYPE2, _REL_RELA = 4, 6, 7
_REL_SAB = 10
_REL_COLUMNS = 17

_STY_CUI, _STY_TUI, _STY_STN, _STY_STY = 0, 1, 2, 3
_STY_COLUMNS = 7

#: Only English atoms are admitted — see the module docstring for the measured
#: reason each other language is off rather than absent.
_LANGUAGE = "ENG"

#: ``SUPPRESS`` values that keep an atom out. ``N`` is not suppressed; the release
#: also uses an empty string in places. Measured over the English subset:
#: 9,112,359 ``N``, 1,285,567 ``O`` (obsolete), 348,274 ``Y`` (suppressed by the
#: source), 9,491 ``E`` (suppressed by an editor). ``O`` is the large one and the
#: reason this is a set rather than a ``!= "Y"`` check: an obsolete atom is a name
#: the source has withdrawn, and 1.29M withdrawn names in the OR-set is the same
#: defect ``snomed.load_active_concept_ids`` exists to prevent.
_SUPPRESSED = frozenset({"Y", "O", "E"})

#: Semantic types (``MRSTY.TUI``) whose CUIs can become retrieval terms.
#:
#: Chosen against the release's own type census, not from the Semantic Network's
#: shape. The rule applied: would a clinical, pharmacovigilance, or regulatory
#: query plausibly *name* this kind of thing? Everything admitted below is
#: something a clinician writes down; the large exclusions are laboratory-bench
#: and taxonomic vocabulary that shares the Metathesaurus but not the use case.
#:
#: Excluded, with the CUI count each would have added:
#:   T204 Eukaryote 337,780 / T002 Plant 237,999 / T013 Fish 31,357 / T012 Bird
#:     28,982 / T015 Mammal 14,702 — species taxonomy from NCBI. "Trichophyton
#:     mentagrophytes var. mentagrophytes" is not a query term, and the pathogen
#:     genera that *are* clinical arrive via T007/T005/T004 below.
#:   T116 protein 167,663 / T126 Enzyme 27,073 / T028 gene 89,657 / T114 nucleic
#:     acid 14,888 / T044 Molecular Function 32,699 — molecular biology. These
#:     also carry the worst name shapes in the release
#:     ("1-Alkyl-2-Acylphosphatidates").
#:   T109 Organic Chemical 259,981 — the single largest admissible-looking type,
#:     and the most tempting. Excluded because it is bench chemistry rather than
#:     pharmacology: the drugs a clinical query names are T121 Pharmacologic
#:     Substance (196,919) and T200 Clinical Drug (259,104), both admitted, and
#:     any CUI that is both keeps its term through them.
#:   T170 Intellectual Product 54,452 — document and value-set titles.
#:   T081/T079/T169/T080 quantitative/temporal/functional/qualitative concepts,
#:     ~46,000 — the type that holds "Type", "Value", "Present": exactly what
#:     ``snomed._FUNCTION_WORDS`` was written to catch, excluded here at the type
#:     level instead of one term at a time.
CLINICAL_SEMANTIC_TYPES: frozenset[str] = frozenset({
    # --- disorders -------------------------------------------------------
    "T047",   # Disease or Syndrome
    "T191",   # Neoplastic Process
    "T048",   # Mental or Behavioral Dysfunction
    "T046",   # Pathologic Function
    "T019",   # Congenital Abnormality
    "T020",   # Acquired Abnormality
    "T190",   # Anatomical Abnormality
    "T037",   # Injury or Poisoning
    "T049",   # Cell or Molecular Dysfunction
    # --- findings --------------------------------------------------------
    "T033",   # Finding
    "T184",   # Sign or Symptom
    "T034",   # Laboratory or Test Result
    "T201",   # Clinical Attribute
    # --- drugs and substances a prescription names -----------------------
    "T121",   # Pharmacologic Substance
    "T195",   # Antibiotic
    "T200",   # Clinical Drug
    "T131",   # Hazardous or Poisonous Substance
    "T125",   # Hormone
    "T127",   # Vitamin
    "T122",   # Biomedical or Dental Material
    "T130",   # Indicator, Reagent, or Diagnostic Aid
    # --- procedures ------------------------------------------------------
    "T061",   # Therapeutic or Preventive Procedure
    "T060",   # Diagnostic Procedure
    "T059",   # Laboratory Procedure
    "T058",   # Health Care Activity
    # --- gross anatomy only ----------------------------------------------
    # T023/T024/T029/T030 are the anatomy a clinical note names. T025 Cell,
    # T026 Cell Component and T018 Embryonic Structure are excluded: they are
    # the FMA/UWDA microanatomy layer ("Precentral cerebellar vein").
    "T023",   # Body Part, Organ, or Organ Component
    "T024",   # Tissue
    "T029",   # Body Location or Region
    "T030",   # Body Space or Junction
    # --- devices ---------------------------------------------------------
    "T074",   # Medical Device
    "T203",   # Drug Delivery Device
    # --- pathogens, not taxonomy -----------------------------------------
    "T007",   # Bacterium
    "T005",   # Virus
    "T004",   # Fungus
})

#: Source vocabularies (``MRCONSO.SAB``) admitted, of the 197 the release carries.
#:
#: Each is an authoritative clinical vocabulary with a consumer in this system.
#: The exclusions are the substance of this constant, because several of them look
#: obviously includable and are not. The count after each is the number of CUIs
#: for which that source states an otherwise-admissible preferred name — i.e. what
#: including it would add — measured after the semantic-type gate:
#:
#: * ``MEDCIN`` (353,662) — the largest excluded source. Proprietary EHR content,
#:   licensed separately from the Metathesaurus (``MRSAB`` SRL=3). Excluded on
#:   licensing, not on quality.
#: * ``ICD10PCS`` (192,037) — its preferred atoms are the axis-concatenated machine
#:   form: "Medical and Surgical @ Lower Veins @ Dilation @ Femoral Vein, Right @
#:   Percutaneous @ No Device". No query contains that string, and the readable
#:   sibling ("Dilation of Right Femoral Vein, Percutaneous Approach") is a
#:   non-preferred atom on the same CUI, so including the source to reach it also
#:   admits every "@" form.
#: * ``MTH`` (140,233) — the Metathesaurus's own synthetic atoms. Assembled for
#:   browsing, and they carry the residual markers wholesale ("Arthroscopy NEC in
#:   SNOMED CT", "Cataract NEC in MedDRA"). Every CUI it names is named by a real
#:   source too, so excluding it costs nothing but the synthetic phrasing.
#: * ``NCBI`` (127,222) — species taxonomy; see T204 above.
#: * ``FMA`` (89,831) / ``UWDA`` (48,879) — microanatomy at a resolution no
#:   clinical query reaches ("Eponychium", "Zeugmatin").
#: * ``RCD`` (74,500) / ``SNMI`` (44,816) / ``SNM`` (10,803) — Read Codes and
#:   SNOMED's pre-2002 ancestors. Superseded by ``SNOMEDCT_US``, which is already
#:   imported at 382,673 rows; these would add retired spellings of live concepts.
#: * ``OMIM`` (43,632) — gene-phenotype entries whose atoms are clinical *prose*
#:   fragments ("Poor dentition", "Ovarian abnormalities"), not named concepts.
#: * ``NIC`` (13,719) / ``NOC`` (10,062) — nursing intervention and outcome
#:   classifications, phrased as sentences about a patient ("Reports feeling
#:   empowered", "Reinforces dressing as needed"). As OR-set members these match
#:   narrative text rather than concepts.
#: * ``CHV`` (6,052) — consumer health vocabulary, and the one exclusion that is a
#:   judgement call rather than a clear defect: lay phrasing is exactly what a
#:   patient-facing query uses. It stays out for now because its atoms are unranked
#:   lay paraphrases, and folding them in is a retrieval change worth measuring on
#:   its own rather than shipping inside a 943k-row import. The count is small
#:   because most CHV atoms are non-preferred, so this is a cheap tier to add.
#: * ``GO`` (138) — Gene Ontology. Listed because it is a large source (52,824
#:   English concepts) that looks like a real exclusion and is not: the
#:   semantic-type gate already removes nearly all of it, and the 138 residual CUIs
#:   are the reason this is decided at the source level too rather than left to
#:   chance.
SOURCE_SCOPE: frozenset[str] = frozenset({
    "SNOMEDCT_US",   # US Edition of SNOMED CT — already imported standalone, but
                     # UMLS adds its cross-vocabulary aliases on the same CUI
    "RXNORM",        # RxNorm — likewise
    "ICD10CM",       # ICD-10-CM 2026
    "ICD9CM",        # ICD-9-CM, still the procedure axis in the NHSA release
    "ICD10AM",       # ICD-10 Australian Modification
    "MSH",           # Medical Subject Headings — the PubMed indexing vocabulary,
                     # which matters because the corpus holds PubMed documents
    "MDR",           # MedDRA — the pharmacovigilance adverse-event vocabulary
    "CPT",           # Current Procedural Terminology
    "LNC",           # LOINC, restricted by TTY — see _LNC_DISPLAY_TTYS
    "HPO",           # Human Phenotype Ontology
    "ORPHANET",      # rare disease — already imported at 11,645 rows
    "NCI",           # NCI Thesaurus (oncology)
    "ATC",           # the ATC crosswalk this release carries; see module docstring
    "DRUGBANK",      # DrugBank
    "MTHSPL",        # FDA SPL substance names
    "VANDF",         # VA National Drug File
    "NDDF",          # FDB MedKnowledge (First DataBank)
    "MMSL",          # Multum MediSource Lexicon
    "GS",            # Gold Standard Drug Database
})

#: LOINC term types admitted. LOINC is the one source in :data:`SOURCE_SCOPE` that
#: is half in and half out: it holds both analyte *names* and lab-panel
#: *encodings*, and TTY is the only thing separating them. Measured over 314,054
#: unsuppressed preferred English LOINC atoms — 107,274 of all LOINC atoms contain
#: a colon, which is the tell for the encoded forms.
#:
#: Admitted — plain analyte and part names, what a lab query actually says:
#:   ``LPDN`` (89,745) "Phosphatidate" · ``LPN`` (53,351) "17-Ketosteroids" ·
#:   ``CN`` (40,486) "Arylamidase"
#:
#: Rejected, with what each looks like:
#:   ``LN`` (103,902) the colon-delimited machine form,
#:     "Almecillin:Susc:Pt:Isolate:OrdQn:MIC" — the single largest LOINC TTY.
#:   ``LA`` (17,622) survey *answers*, "Eyes open wide" / "Animal exposure":
#:     free-text-shaped strings that match narrative rather than concepts.
#:   ``LG`` (7,496) group syntax with escaped entities,
#:     "Chem_DrugTox_Chal_Sero_Allergy<SAME:Comp&#x7C;Prop...".
#:   ``LS`` (758) and ``HC`` (176) bare navigational headings, "Abdomen", "Eye",
#:     "Miscellaneous" — the class ``snomed._EXCLUDED_TAGS`` exists to catch.
#:   ``HS`` (51) dotted panel paths, "PANEL.SURVEY.NMMDS".
#:   ``OSN`` (62) abbreviated observation names, "A-Tumor Necrosis Fact
#:     SerPl-mCnc": correct LOINC shorthand, unusable as a query term.
#:   ``LC`` (117) fully-qualified observation names, "Aldosterone [Mass/volume] in
#:     Serum or Plasma". Readable, and still rejected: the bracketed property and
#:     specimen make it a lab *order*, not the analyte, and the analyte itself is
#:     already admitted via ``LPN``.
_LNC_DISPLAY_TTYS: frozenset[str] = frozenset({"CN", "LPDN", "LPN"})

#: Per-source codes copied onto the term, keyed as the existing importers key them.
#:
#: These are not extra provenance for a reader — they are load-bearing, and leaving
#: them out silently breaks two graph projections that already work.
#:
#: ``upsert_authoritative_entities`` keys on ``canonical_name`` and replaces the
#: whole ``attributes`` object, so the last importer to mention a name owns the row.
#: 314,042 of this import's 942,641 canonical names are already held by SNOMED
#: (244,092) or RxNorm (69,906). ``taxonomy_projection.read_terms_by_code`` finds a
#: projection's nodes with ``attributes->>'source' LIKE 'snomed_us_%' AND
#: attributes->>'snomed_ct' IS NOT NULL``, so a UMLS row that dropped ``snomed_ct``
#: would take those concepts out of the SNOMED projection's reach: measured,
#: resolvable SNOMED rows fall 382,673 → 138,581 and RxNorm 72,056 → 2,150. The
#: projection would still report success, on a third of the graph.
#:
#: Carrying the codes fixes it because UMLS states them itself, for more concepts
#: than it takes over: 309,079 admitted CUIs carry a ``SNOMEDCT_US`` code and
#: 119,703 an RXCUI. A taken-over row keeps its key, and ~65,000 concepts that
#: SNOMED never admitted gain one.
_CARRIED_CODE_KEYS: dict[str, str] = {
    "SNOMEDCT_US": "snomed_ct",
    "RXNORM": "rxcui",
    "ICD10CM": "icd10cm",
    "ICD9CM": "icd9cm",
    "MSH": "mesh",
    "MDR": "meddra",
    "LNC": "loinc",
    "HPO": "hpo",
    "ATC": "atc_code",
    "CPT": "cpt",
    "ORPHANET": "orphanet",
    "DRUGBANK": "drugbank",
}

#: Names that state a *category* rather than a member of one, rejected.
#:
#: The gap left by the two rules this module inherits. ``snomed._FUNCTION_WORDS``
#: catches words with no clinical content at all ("Present", "Type", "With"), and
#: the ≥3-character floor catches short ones. Neither catches "Syndrome": it is
#: long, it is clinical, and it is the name of a whole semantic type.
#:
#: Found by running the finished import against real queries rather than by
#: reading the release. 'carpal tunnel syndrome surgery' put ``Syndrome`` in the
#: seed set, spending one of the planner's 8 entity slots on the category of the
#: thing being asked about — the same defect ``snomed._EXCLUDED_TAGS`` records for
#: the concept-model ``attribute`` hierarchy, arriving by a different route.
#:
#: Only 11 canonical names match across the whole 942,641-concept import, and they
#: are listed rather than derived because that is verifiable:
#:
#:   Abnormal (SNOMEDCT_US) · Abnormality (NCI) · Bacteria (MSH) ·
#:   Complication (NCI) · Disease (MSH) · Finding (NCI) · Fungi (MSH) ·
#:   Medications (LNC) · Symptoms (LNC) · Syndrome (MSH) · Virus (MSH)
#:
#: Applied to whole names only, never to words inside one — the same discipline as
#: ``snomed._is_all_function_words``. "Syndrome" goes; "Carpal tunnel syndrome",
#: "Down syndrome" and "Disease of liver" all stay. The plural and singular are
#: both listed because the release uses whichever the source prefers, and a
#: stemmer here would start rejecting real vocabulary.
#:
#: Deliberately NOT included, though they are the same shape: "Pain", "Fever",
#: "Cyst", "Ulcer", "Lesion", "Inflammation". Each names a category too, but each
#: is also what a patient actually reports — 'chest pain' and 'persistent fever'
#: are real queries whose head is that word. The line is whether a clinician would
#: ever write the word alone as a finding; "Fever" yes, "Finding" no.
_CATEGORY_NAMES: frozenset[str] = frozenset({
    "abnormal", "abnormality", "abnormalities",
    "bacteria", "bacterium",
    "complication", "complications",
    "disease", "diseases",
    "disorder", "disorders",
    "finding", "findings",
    "fungi", "fungus",
    "medication", "medications",
    "symptom", "symptoms",
    "sign", "signs",
    "syndrome", "syndromes",
    "virus", "viruses",
})

#: Residual-bucket names, rejected. ``cn_terminology._RESIDUAL_MARKERS`` already
#: drops the Chinese equivalents plus bare "NOS"/"NEC", and this is the same rule
#: for the English classification phrasing that ICD uses at volume.
#:
#: 58,072 atoms in scope match, most of them ICD-10-CM and ICD-9-CM names. They are
#: rejected for the reason ``cn_terminology`` gives: "Other chronic allergic
#: conjunctivitis" is a classification residue, so as a query term it is both
#: useless (nobody asks for it) and over-broad (its head matches every
#: conjunctivitis question).
#:
#: Anchored ``^(other|unspecified)`` rather than a bare word match, so
#: "Mother"-type substrings and legitimate mid-name uses are untouched.
_RESIDUAL_RE = re.compile(
    r"^(?:other|unspecified)\b"
    r"|\b(?:unspecified|not otherwise specified|not elsewhere classified)\b",
    re.IGNORECASE,
)

#: ``MRREL.REL`` values projected as hierarchy. RRF states relations from CUI2's
#: side: a ``CHD`` row means "CUI2 is a child of CUI1". Both are kept because
#: sources are inconsistent about which direction they assert, and both collapse
#: to the same edge after :func:`parse_umls_relationships` normalizes direction.
_PARENT_RELS: frozenset[str] = frozenset({"PAR", "CHD"})

#: ``RELA`` values that also state subsumption, on rows whose ``REL`` is not
#: ``CHD``/``PAR``. Measured in scope: 16,308 ``isa`` and 65,605 ``inverse_isa``
#: rows carry a ``REL`` of ``RN``/``RB``/``RO`` instead. Reading only ``REL``
#: would drop them, and they are the same edge — so both are read, and both are
#: deduplicated by the caller's MERGE.
_IS_A_RELAS: dict[str, bool] = {
    # value is True when CUI1 is the child
    "isa": True,
    "inverse_isa": False,
}

#: ``MRREL.RELA`` values projected as composition (→ PART_OF), matching the
#: ``COMPOSITION_RELS`` contract in :mod:`packages.external.snomed`.
COMPOSITION_RELS: frozenset[str] = frozenset({
    "part_of",
    "has_part",
    "constitutional_part_of",
    "has_constitutional_part",
    "has_active_ingredient",
    "active_ingredient_of",
    "has_ingredient",
    "ingredient_of",
    "has_component",
    "component_of",
    "has_tradename",
    "tradename_of",
})

#: ``STYPE1``/``STYPE2`` values whose rows carry a resolvable concept hierarchy.
#: See :func:`parse_umls_relationships` for the measured reason ``CUI`` is absent
#: from this set despite being the value one would expect.
_HIERARCHY_STYPES: frozenset[str] = frozenset({"SCUI", "SDUI", "CODE"})

# MRREL.SUPPRESS is deliberately NOT filtered, unlike MRCONSO.SUPPRESS, which is
# why no _REL_SUPPRESS index appears in the column constants above.
#
# The two columns mean different things despite sharing a name and a value set,
# and treating them alike silently discards most of the SNOMED hierarchy. On an
# atom, `O` means the source withdrew that *name* — the reason `_SUPPRESSED`
# exists. On a relationship, `O` marks a link the UMLS has flagged obsolete for
# its own release-tracking purposes, and SNOMED carries it at volume on edges that
# are perfectly live: 192,393 of SNOMED's 498,204 in-scope CHD/PAR rows are `O`,
# and 160,919 concept pairs are reachable ONLY through an `O` row. Among them is
# C0004096 (Asthma) isa C0001883 (Airway Obstruction), stated once by SNOMEDCT_US
# and once by SCTSPA, both `O`. Filtering on it drops asthma's parent link.
#
# The endpoint gates do the work instead: both CUIs must be in the clinical set,
# and the graph projection additionally requires both to have been admitted as
# terms. An edge between two admitted concepts is worth having regardless of a
# flag that means "obsolete" in a sense unrelated to clinical validity.

#: Sources whose ``MRREL`` rows are read. The relation file is 66.2M rows over
#: every vocabulary, most of it lexical siblings (``RQ``/``RO``) that no
#: hierarchy needs. Restricting to the sources that assert a real subsumption
#: hierarchy keeps the pass bounded and the edges meaningful.
_REL_SOURCE_SCOPE: frozenset[str] = frozenset({
    "SNOMEDCT_US", "RXNORM", "MSH", "MDR", "ICD10CM", "HPO", "NCI", "ATC",
})


def _iter_rrf(path: Path, expected_columns: int) -> Iterator[list[str]]:
    """Stream a pipe-delimited RRF file as field lists.

    Layout is verified per row rather than once, the same choice and the same
    reason as ``rxnorm._check_layout``: RRF has no header, so a column shift is
    otherwise undetectable and would map SAB onto TTY while still producing
    plausible output.
    """
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            line = line.rstrip("\n")
            if not line:
                continue
            fields = line.split("|")
            if len(fields) < expected_columns:
                raise ValueError(
                    f"{path.name}:{line_no}: expected >= {expected_columns} "
                    f"pipe-delimited columns, got {len(fields)} — release layout "
                    f"differs from the MRFILES.RRF declaration"
                )
            yield fields


def meta_dir(release: Path | str) -> Path:
    """Locate the ``META`` directory holding MRCONSO.RRF.

    Accepts either the release root (which contains ``META/``) or the ``META``
    directory itself, because the extracted layout depends on how the operator
    unpacked the ``.nlm`` archives.
    """
    release = Path(release)
    for candidate in (release, release / "META", release / "2026AA" / "META"):
        if (candidate / "MRCONSO.RRF").is_file():
            return candidate
    raise FileNotFoundError(f"no MRCONSO.RRF under {release}")


#: MRSTY filename candidates, in preference order.
#:
#: The release ships MRSTY twice, and the two copies differ in a way that is easy
#: to miss because both parse cleanly and have identical row counts (3,876,927).
#: The copy inside ``2026aa-1-meta.nlm`` has ``STN`` and ``STY`` blank:
#:
#:     C0000005|T116|||||
#:
#: while the copy inside ``mmsys.zip`` (``config/2026AA/MRSTY.RRF.gz``) is
#: populated:
#:
#:     C0000005|T116|A1.4.1.2.1.7|Amino Acid, Peptide, or Protein|AT17648347||
#:
#: Only the type NAME is affected, never membership — the gate reads ``TUI``, which
#: both copies carry — so an operator who unpacked only the meta archive gets a
#: correct import whose ``attributes.semantic_type`` reads "T047" instead of
#: "Disease or Syndrome". :func:`load_clinical_cuis` falls back to the TUI for
#: exactly that case, and this list means an operator who has both copies gets the
#: readable one without having to know why.
_MRSTY_NAMES: tuple[str, ...] = ("MRSTY_full.RRF", "MRSTY.RRF")


def release_files(release: Path | str) -> tuple[Path, Path]:
    """Return ``(mrconso_path, mrsty_path)``.

    Both are required: MRSTY is the semantic-type gate, and without it the import
    would admit all 3.5M CUIs. A release missing it fails here rather than
    silently importing 4x what was intended.
    """
    directory = meta_dir(release)
    for name in _MRSTY_NAMES:
        candidate = directory / name
        if candidate.is_file():
            return directory / "MRCONSO.RRF", candidate
    raise FileNotFoundError(
        f"no {' or '.join(_MRSTY_NAMES)} under {directory}"
    )


def load_clinical_cuis(
    release: Path | str,
    *,
    semantic_types: frozenset[str] = CLINICAL_SEMANTIC_TYPES,
) -> tuple[set[str], dict[str, str]]:
    """Read MRSTY and return ``(clinical_cuis, primary_semantic_type_by_cui)``.

    The membership gate for the whole import, and the analogue of
    ``snomed.load_active_concept_ids``: SNOMED's gate is "does this concept still
    exist", UMLS's is "is this concept clinical vocabulary at all".

    A CUI averages 1.1 semantic types and can carry several; the *first* admitted
    one in file order is recorded for ``attributes.semantic_type``. That is
    provenance, not a decision — membership is settled by any admitted type
    matching, so which one is recorded cannot change what is imported.

    The recorded value is the type NAME where the release states one and the bare
    ``TUI`` otherwise; see :data:`_MRSTY_NAMES` for why the same release can give
    either.
    """
    _, mrsty_path = release_files(release)
    cuis: set[str] = set()
    primary: dict[str, str] = {}
    rows = 0

    for fields in _iter_rrf(mrsty_path, _STY_COLUMNS):
        rows += 1
        if fields[_STY_TUI] not in semantic_types:
            continue
        cui = fields[_STY_CUI]
        cuis.add(cui)
        if cui not in primary:
            # The name is preferred over the TUI for the stored attribute because
            # it is what a reader of the row can act on. It is blank in the
            # META-archive copy of MRSTY and populated in the mmsys copy, so fall
            # back to the TUI rather than storing an empty string.
            primary[cui] = fields[_STY_STY].strip() or fields[_STY_TUI]

    logger.info(
        "UMLS MRSTY: %d rows read, %d clinical CUIs across %d admitted types",
        rows, len(cuis), len(semantic_types),
    )
    return cuis, primary


def is_admissible_umls_term(name: str) -> bool:
    """Whether a UMLS atom string can serve as a retrieval term.

    Layered on ``snomed.is_admissible_alias`` (itself layered on
    ``cn_terminology.is_admissible_cjk_term``) so the ≥3-character Latin floor and
    the function-word rule are defined once. The addition is :data:`_RESIDUAL_RE`.

    Public so a future prune script can apply the identical rule to stored rows,
    the way ``ops/deploy/prune-snomed-inadmissible.py`` uses
    ``snomed.is_admissible_alias``.
    """
    name = name.strip()
    if not name:
        return False
    if name.lower() in _CATEGORY_NAMES:
        return False
    if _RESIDUAL_RE.search(name):
        return False
    return is_admissible_alias(name)


def parse_umls_release(
    release: Path | str,
    *,
    semantic_types: frozenset[str] = CLINICAL_SEMANTIC_TYPES,
    sources: frozenset[str] = SOURCE_SCOPE,
) -> Iterator[TerminologyTerm]:
    """Yield one :class:`TerminologyTerm` per admissible clinical CUI.

    ``canonical_name`` is the CUI's preferred name (``TS=P`` + ``STT=PF``, see the
    ISPREF note at the top of this module) as stated by the highest-priority
    in-scope source, never the CUI itself —
    ``services/retrieval/term_table_planner._is_term_id`` drops id-shaped canonical
    names from expansion, so ``C0004096`` as a canonical name would make the row
    unusable. The CUI travels in ``attributes``.

    Aliases are the CUI's other admitted atoms across *all* in-scope sources, and
    they are the reason importing UMLS is worth doing at all when SNOMED and
    RxNorm are already imported separately. Those two land 382,673 and 72,056
    isolated rows; here the same concept arrives carrying its MeSH, MedDRA,
    ICD-10-CM and DrugBank spellings on one row (2,585,238 atoms over 942,641
    concepts, 2.7 names each). A query using MedDRA's phrasing reaches the SNOMED
    concept, which is exactly what the OR-set is for.

    Not streaming: an atom for a given CUI can appear anywhere in the 18.1M-row
    file, so atoms are grouped in memory before any term can be emitted. Peak
    footprint is the admitted set only (~840k concepts, ~2.4M strings) — the
    filters run inside the scan for that reason, not after it.
    """
    mrconso_path, _ = release_files(release)
    clinical, semantic_type = load_clinical_cuis(
        release, semantic_types=semantic_types
    )

    # Source priority for the canonical pick. A CUI carries a preferred atom from
    # every source that names it, so "the preferred name" is ambiguous without a
    # tie-break; without one the winner would be whichever row the file happened
    # to reach first, and canonical_name would shift between releases for no
    # reason. Ordered by how close the source sits to clinical usage.
    priority = {
        sab: rank for rank, sab in enumerate((
            "SNOMEDCT_US", "RXNORM", "ICD10CM", "MDR", "HPO", "ORPHANET",
            "MSH", "NCI", "CPT", "ICD9CM", "ICD10AM", "ATC", "DRUGBANK",
            "VANDF", "NDDF", "MMSL", "GS", "MTHSPL", "LNC",
        ))
    }
    fallback = len(priority)

    best: dict[str, tuple[int, str, str, str]] = {}   # cui -> (rank, str, sab, code)
    atoms: dict[str, list[str]] = defaultdict(list)
    # Per-source codes carried onto the term alongside the CUI. Not decoration:
    # see _CARRIED_CODE_KEYS for why omitting them breaks two existing graph
    # projections.
    carried: dict[str, dict[str, str]] = defaultdict(dict)

    rows = kept = suppressed = 0
    for fields in _iter_rrf(mrconso_path, _CONSO_COLUMNS):
        rows += 1
        if fields[_CONSO_LAT] != _LANGUAGE:
            continue
        cui = fields[_CONSO_CUI]
        if cui not in clinical:
            continue
        sab = fields[_CONSO_SAB]
        if sab not in sources:
            continue
        if fields[_CONSO_SUPPRESS] in _SUPPRESSED:
            suppressed += 1
            continue
        # LOINC is in scope for analyte names and out of scope for panel
        # encodings; TTY is the only thing that separates them.
        if sab == "LNC" and fields[_CONSO_TTY] not in _LNC_DISPLAY_TTYS:
            continue
        name = fields[_CONSO_STR].strip()
        if not name or not is_admissible_umls_term(name):
            continue

        kept += 1
        atoms[cui].append(name)

        code_key = _CARRIED_CODE_KEYS.get(sab)
        if code_key is not None:
            code = fields[_CONSO_CODE].strip()
            # First writer wins, matching read_terms_by_code's own tie-break: a
            # source can state several codes for one CUI, and the projection needs
            # one resolvable code per row, not all of them.
            if code and code_key not in carried[cui]:
                carried[cui][code_key] = code

        # The CUI's own preferred name; see the note on ISPREF above for why this
        # is a two-column test and not a three-column one.
        if fields[_CONSO_TS] != "P" or fields[_CONSO_STT] != "PF":
            continue
        rank = priority.get(sab, fallback)
        current = best.get(cui)
        if current is None or rank < current[0]:
            best[cui] = (rank, name, sab, fields[_CONSO_CODE])

    logger.info(
        "UMLS MRCONSO: %d rows read, %d atoms admitted over %d concepts "
        "(%d suppressed/obsolete skipped)",
        rows, kept, len(best), suppressed,
    )

    emitted = no_preferred = 0
    for cui, (_, canonical, sab, code) in best.items():
        # The preferred atom already cleared admission (it was admitted above),
        # so no re-check is needed here — unlike rxnorm, where the canonical pick
        # runs over an unfiltered ranking.
        seen = {canonical.lower()}
        aliases: list[str] = []
        for name in atoms.get(cui, ()):
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            aliases.append(name)

        emitted += 1
        attributes: dict = {
            "cui": cui,
            "semantic_type": semantic_type.get(cui, ""),
            "primary_source": sab,
            "source_code": code,
            "label": canonical,
            "code_system": "UMLS",
        }
        attributes.update(carried.get(cui, {}))
        yield TerminologyTerm(
            canonical_name=canonical,
            entity_type="ontology_term",
            aliases=tuple(aliases),
            attributes=attributes,
        )

    # A CUI with admitted atoms but no admitted *preferred* atom is dropped: its
    # names are all non-preferred, so there is no stable canonical to key the
    # upsert on. Counted rather than silent, because a large number here would
    # mean the priority list is missing a source that owns preferred atoms.
    no_preferred = len(atoms) - len(best)
    logger.info(
        "UMLS concepts: %d admitted, %d dropped (no admissible preferred atom)",
        emitted, no_preferred,
    )


def parse_umls_relationships(
    release: Path | str,
    *,
    semantic_types: frozenset[str] = CLINICAL_SEMANTIC_TYPES,
    sources: frozenset[str] = _REL_SOURCE_SCOPE,
) -> Iterator[dict[str, str]]:
    """Yield ``{source, type, target}`` CUI-level triples from ``MRREL.RRF``.

    Direction is normalized here, which is the one place this parser can be
    silently wrong. RRF states relations from CUI2's perspective: a row with
    ``REL=CHD`` reads "CUI2 is a child of CUI1", and ``REL=PAR`` reads "CUI2 is a
    parent of CUI1". The emitted edge is always child → parent, so ``CHD`` maps to
    ``CUI2 -> CUI1`` and ``PAR`` maps to ``CUI1 -> CUI2``.

    Verified against the release rather than recalled, the way
    ``rxnorm.parse_rxnorm_relations`` documents its own check. C0004096 (Asthma)
    appears as CUI2 on ``SNOMEDCT_US`` ``CHD`` rows whose CUI1 is C0001883 (Airway
    Obstruction) and C0006261 (Bronchial Diseases), and as CUI2 on ``PAR`` rows
    whose CUI1 is C0264411 (Hay fever with asthma) and C0581123 (Occasional
    asthma). Asthma is a kind of airway obstruction, and hay-fever-with-asthma is
    a kind of asthma — so on a ``CHD`` row CUI2 is the child, and on a ``PAR`` row
    CUI2 is the parent. Getting this backwards inverts the whole hierarchy while
    still producing a plausible-looking graph.

    ``MRREL`` is 66.2M rows / 4.6GB and is streamed, never materialized.

    Two row classes are excluded, both measured because both look includable:

    * **Rows with an empty ``STYPE1``** — 9,345,351 of them, and every one has an
      empty ``CUI1`` and an empty ``SAB`` as well. They are the file's own inverse
      index, not source assertions, and they carry no resolvable endpoint.
    * **``STYPE=AUI`` rows** (7,001 in scope). Atom-to-atom links, which restate a
      concept-level link once per source-atom pair.

    ``SCUI`` and ``SDUI`` are the real hierarchy (699,042 and 148,682 rows in
    scope) — the source asserts the link between its own concept or descriptor
    identifiers, and ``CUI1``/``CUI2`` carry the UMLS concepts those resolve to.

    Filtering on ``STYPE == "CUI"`` instead reads as the obvious choice and is the
    trap. Such rows do exist — 464,785 of them — so the filter looks like it works;
    but not one is ``CHD``/``PAR``. They are all ``RB``/``RN``/``RO``/``RQ``
    (241,531 ``RO``, 173,056 ``RB``, 45,247 ``RN``), almost entirely stated by
    ``MTH``. The result is an empty hierarchy from a filter that matched rows.
    """
    directory = meta_dir(release)
    path = directory / "MRREL.RRF"
    if not path.is_file():
        raise FileNotFoundError(f"no MRREL.RRF under {directory}")
    clinical, _ = load_clinical_cuis(release, semantic_types=semantic_types)

    rows = is_a = part_of = 0
    for fields in _iter_rrf(path, _REL_COLUMNS):
        rows += 1
        if fields[_REL_SAB] not in sources:
            continue
        # Source-asserted concept/descriptor links only — see the docstring for
        # why "STYPE == CUI" is the wrong test and what the empty-STYPE rows are.
        if fields[_REL_STYPE1] not in _HIERARCHY_STYPES:
            continue
        if fields[_REL_STYPE2] not in _HIERARCHY_STYPES:
            continue
        cui1, cui2 = fields[_REL_CUI1], fields[_REL_CUI2]
        if not cui1 or not cui2 or cui1 == cui2:
            continue
        if cui1 not in clinical or cui2 not in clinical:
            continue

        rel, rela = fields[_REL_REL], fields[_REL_RELA]
        if rel in _PARENT_RELS:
            child, parent = (cui2, cui1) if rel == "CHD" else (cui1, cui2)
            is_a += 1
            yield {"source": child, "type": "is_a", "target": parent}
            continue
        cui1_is_child = _IS_A_RELAS.get(rela)
        if cui1_is_child is not None:
            child, parent = (cui1, cui2) if cui1_is_child else (cui2, cui1)
            is_a += 1
            yield {"source": child, "type": "is_a", "target": parent}
            continue
        if rela in COMPOSITION_RELS:
            # "has_X" names the whole first, "X_of" names the part first; the
            # emitted edge is always part → whole, so the "has_" forms invert.
            if rela.startswith("has_"):
                child, parent = cui2, cui1
            else:
                child, parent = cui1, cui2
            part_of += 1
            yield {"source": child, "type": rela, "target": parent}

    logger.info(
        "UMLS MRREL: %d rows read, %d IS_A, %d composition edges kept",
        rows, is_a, part_of,
    )


def parse_atc_crosswalk(
    release: Path | str,
) -> dict[str, dict[str, list[str] | str]]:
    """Map RXCUI → ATC codes by CUI join, for ``UCV_CROSSWALK_PATH`` consumers.

    The gap this fills is stated in two places in the repo and closed in neither.
    ``ops/deploy/build-atc-crosswalk.py`` extracts ATC codes from the WHO
    *guidelines* PDF and says the real index "is UMLS-licensed and ships
    separately"; ``rxnorm._KEPT_ATTRIBUTES`` records that a scan of all 3.3M
    RXNSAT rows in the Prescribable release finds zero ``ATN='ATC'``. This release
    is that separate ship, and the join needs nothing but MRCONSO: SAB=ATC and
    SAB=RXNORM atoms that describe the same substance share a CUI.

    Measured on 2026AA: 6,198 CUIs carry an ATC code (7,000 distinct codes), 3,107
    of them also carry an RxNorm ingredient atom, giving 3,748 RXCUI→ATC pairs.
    That is far short of the ~6,500 substances in the full ATC index, and the
    shortfall is structural rather than a parser limit — ATC classifies substances
    at a coarser grain than RxNorm's ingredient concepts, so many codes have no
    single RXCUI to attach to. Stated because the count reads like a bug otherwise.

    Only ingredient-level RxNorm TTYs (``IN``/``PIN``/``MIN``/``BN``) are joined.
    A packaged drug ("mesna 100 MG/ML") inherits its ingredient's ATC code
    conceptually, but attaching one to the product concept would assert a coding
    the release does not state.

    Why ``aliases`` is part of the return value
    -------------------------------------------
    A crosswalk row of codes alone is half a crosswalk. ``TerminologyLookup.load_from``
    builds its whole index from each entry's ``aliases`` and ``continue``\\s past an
    entry that has none, so a file of 3,107 rows with no aliases loads without error,
    reports 3,107 entries, and resolves nothing — measured: index size 22 (the seed's
    own entries) before and after loading it.

    That is the layer this crosswalk exists to feed. ``name_lookup``'s module
    docstring states the chain: an LLM extracts ``Drug{name: "贝伐珠单抗"}``, the node
    has no coding, and ``assert_high_risk_coding_admitted`` rejects it. The names are
    what enter that chain, and UMLS has them on the same CUI as the codes, so
    collecting them costs nothing beyond keeping the strings already being scanned.

    Aliases are the substance's names across ATC and the ingredient-level RxNorm
    TTYs, admitted through :func:`is_admissible_umls_term` so the crosswalk cannot
    register a name the term table itself would reject.
    """
    mrconso_path, _ = release_files(release)
    ingredient_ttys = frozenset({"IN", "PIN", "MIN", "BN"})

    atc_by_cui: dict[str, list[str]] = defaultdict(list)
    rxcui_by_cui: dict[str, list[str]] = defaultdict(list)
    name_by_cui: dict[str, str] = {}
    aliases_by_cui: dict[str, list[str]] = defaultdict(list)
    seen_alias: dict[str, set[str]] = defaultdict(set)

    def remember(cui: str, name: str) -> None:
        name = name.strip()
        if not name or not is_admissible_umls_term(name):
            return
        name_by_cui.setdefault(cui, name)
        key = name.lower()
        if key not in seen_alias[cui]:
            seen_alias[cui].add(key)
            aliases_by_cui[cui].append(name)

    for fields in _iter_rrf(mrconso_path, _CONSO_COLUMNS):
        if fields[_CONSO_LAT] != _LANGUAGE:
            continue
        if fields[_CONSO_SUPPRESS] in _SUPPRESSED:
            continue
        sab, cui = fields[_CONSO_SAB], fields[_CONSO_CUI]
        if sab == "ATC":
            code = fields[_CONSO_CODE].strip()
            if code and code not in atc_by_cui[cui]:
                atc_by_cui[cui].append(code)
            remember(cui, fields[_CONSO_STR])
        elif sab == "RXNORM" and fields[_CONSO_TTY] in ingredient_ttys:
            code = fields[_CONSO_CODE].strip()
            if code and code not in rxcui_by_cui[cui]:
                rxcui_by_cui[cui].append(code)
            remember(cui, fields[_CONSO_STR])

    crosswalk: dict[str, dict[str, list[str] | str]] = {}
    for cui, atc_codes in atc_by_cui.items():
        for rxcui in rxcui_by_cui.get(cui, ()):
            entry = crosswalk.setdefault(
                rxcui,
                {
                    "atc": [],
                    "cui": cui,
                    "name": name_by_cui.get(cui, ""),
                    "aliases": list(aliases_by_cui.get(cui, ())),
                },
            )
            for code in atc_codes:
                if code not in entry["atc"]:
                    entry["atc"].append(code)

    pairs = sum(len(e["atc"]) for e in crosswalk.values())
    alias_count = sum(len(e["aliases"]) for e in crosswalk.values())
    logger.info(
        "UMLS ATC crosswalk: %d CUIs with an ATC code, %d RXCUIs mapped, "
        "%d RXCUI->ATC pairs, %d resolvable names",
        len(atc_by_cui), len(crosswalk), pairs, alias_count,
    )
    return crosswalk


__all__ = [
    "CLINICAL_SEMANTIC_TYPES",
    "COMPOSITION_RELS",
    "SOURCE_SCOPE",
    "is_admissible_umls_term",
    "load_clinical_cuis",
    "meta_dir",
    "parse_atc_crosswalk",
    "parse_umls_relationships",
    "parse_umls_release",
    "release_files",
]
