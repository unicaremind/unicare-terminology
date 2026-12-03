"""RXNORM-in-OWL → RxNorm↔SNOMED CT crosswalk YAML.

Why this exists
---------------
``packages/medical/coding_normalizer.py`` produces ``CROSSWALK`` edges and
enforces the high-risk coding gate, but it can only resolve mappings a
:class:`~packages.medical.terminology.crosswalk_registry.CrosswalkRegistry`
actually holds. The registry ships one public-domain seed file
(``packages/medical/terminology/data/crosswalk_seed_public.yaml``) with a handful
of entries, and ``name_lookup.default_lookup`` leaves ``UCV_CROSSWALK_PATH`` as
the injection point for real data — its docstring says outright that "a real
corpus needs RxNorm/ATC at full scale, which is licensed data that must not live
in this repo".

NLM's RXNORM-in-OWL pilot is that data for the RxNorm↔SNOMED leg: it states
37,196 ``SubClassOf`` axioms from an RxNorm class to a SNOMED CT concept. Those
are the release's own assertions, not inferences of ours, which is why the emitted
``confidence`` is 1.0.

Parsing approach
----------------
Line-oriented regex, deliberately not an OWL library. The file is functional-syntax
OWL, 165MB, one axiom per line — every axiom this module wants is a single line
matched by a fixed pattern. Loading it through ``owlready2``/``rdflib`` would build
the full ontology graph in memory (several GB) to answer a question that needs one
pass and flat memory.

Scope
-----
* ``SubClassOf(<RXNORM/{id}> <snomed.info/id/{sctid}>)`` — the crosswalk itself.
* ``AnnotationAssertion(:{prop} <RXNORM/{id}> "value")`` — names and synonyms, to
  populate ``aliases`` so ``TerminologyLookup.resolve_name`` can reach the mapping
  from an LLM-extracted drug name.
* **``EquivalentClasses`` is NOT parsed.** Its 22,499 axioms encode the full logical
  definition of each drug (dose form, strength numerator/denominator, basis of
  strength) as deeply nested ``ObjectIntersectionOf``/``ObjectSomeValuesFrom``
  expressions — single lines running to several thousand characters. That is real
  content and worth having, but extracting it is a structural parse of OWL class
  expressions, not a line match, and it belongs in its own change rather than
  half-done here.
* **``-FS`` targets are excluded.** 450 ``SubClassOf`` axioms point at identifiers
  like ``snomed.info/id/1000000001-FS``, which are the pilot's own placeholder
  classes, not SNOMED concepts. Emitting them would put codes into the registry
  that resolve against nothing.
* **SNOMED-sourced axioms are excluded.** 29 ``SubClassOf`` axioms have a SNOMED
  class on the left; this module maps RxNorm→SNOMED only.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)

#: Authority string recorded on every emitted mapping. Names the release, so a
#: mapping in the registry is traceable to the file that asserted it.
MAPPING_SOURCE = "RxNorm-SNOMED-OWL-pilot-2026-07-07"

_FROM_SYSTEM = "RXNORM"
_TO_SYSTEM = "SNOMED_CT"

# SubClassOf(<http://mor.nlm.nih.gov/RXNORM/1000001> <http://snomed.info/id/763158003>)
# The SCTID group is [0-9]+ with a closing '>' immediately after, which is what
# excludes the pilot's "-FS" placeholder identifiers.
_SUBCLASS_RE = re.compile(
    r"^SubClassOf\("
    r"<http://mor\.nlm\.nih\.gov/RXNORM/(?P<rxcui>[0-9]+)>\s+"
    r"<http://snomed\.info/id/(?P<sctid>[0-9]+)>\)"
)

# AnnotationAssertion(:RxNorm_Name <http://mor.nlm.nih.gov/RXNORM/1000001> "text")
_ANNOTATION_RE = re.compile(
    r"^AnnotationAssertion\("
    r":(?P<prop>[A-Za-z_]+)\s+"
    r"<http://mor\.nlm\.nih\.gov/RXNORM/(?P<rxcui>[0-9]+)>\s+"
    r'"(?P<value>.*)"\s*\)\s*$'
)

#: Annotation properties whose values are usable drug names. ``RxNorm_Name`` is the
#: preferred name and becomes ``display``; the rest become aliases. RXNAV_STR is
#: included because it carries the tall-man-lettered form ("amLODIPine") that a
#: clinical system may well emit.
_NAME_PROPS: dict[str, str] = {
    "RxNorm_Name": "name",
    "RxNorm_Synonym": "alias",
    "Prescribable_Synonym": "alias",
    "Tallman_Synonym": "alias",
    "RXNAV_STR": "alias",
}

#: Annotation properties kept as metadata on the mapping rather than as names.
_METADATA_PROPS: frozenset[str] = frozenset({
    "TTY", "SCHEDULE", "AVAILABLE_STRENGTH", "HUMAN_DRUG", "PRESCRIBABLE",
})


@dataclass
class OwlMapping:
    """One RxNorm concept and the SNOMED concepts the release equates it to."""

    rxcui: str
    sctids: list[str] = field(default_factory=list)
    display: str = ""
    aliases: list[str] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)


def _unescape(value: str) -> str:
    """Undo OWL functional-syntax string escaping."""
    return value.replace('\\"', '"').replace("\\\\", "\\")


def parse_owl_mappings(owl_path: Path | str) -> dict[str, OwlMapping]:
    """Read the OWL file once, returning RxNorm→SNOMED mappings keyed by RXCUI.

    Only RXCUIs that actually carry a SubClassOf to a numeric SCTID end up in the
    result — an annotation-only class has no crosswalk to emit, so accumulating its
    names would be wasted memory over 1.1M annotation lines.
    """
    owl_path = Path(owl_path)
    if not owl_path.is_file():
        raise FileNotFoundError(f"OWL file not found: {owl_path}")

    subclass_targets: dict[str, list[str]] = defaultdict(list)
    names: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    metadata: dict[str, dict[str, str]] = defaultdict(dict)

    lines = subclass_axioms = annotation_axioms = 0
    with owl_path.open(encoding="utf-8") as handle:
        for line in handle:
            lines += 1
            if line.startswith("SubClassOf("):
                match = _SUBCLASS_RE.match(line)
                if match is None:
                    continue
                subclass_axioms += 1
                targets = subclass_targets[match["rxcui"]]
                if match["sctid"] not in targets:
                    targets.append(match["sctid"])
            elif line.startswith("AnnotationAssertion("):
                match = _ANNOTATION_RE.match(line)
                if match is None:
                    continue
                prop, rxcui, value = match["prop"], match["rxcui"], match["value"]
                value = _unescape(value).strip()
                if not value:
                    continue
                kind = _NAME_PROPS.get(prop)
                if kind is not None:
                    annotation_axioms += 1
                    bucket = names[rxcui][kind]
                    if value not in bucket:
                        bucket.append(value)
                elif prop in _METADATA_PROPS:
                    metadata[rxcui].setdefault(prop.lower(), value)

    logger.info(
        "OWL: %d lines, %d RxNorm->SNOMED SubClassOf axioms over %d concepts, "
        "%d name annotations",
        lines, subclass_axioms, len(subclass_targets), annotation_axioms,
    )

    mappings: dict[str, OwlMapping] = {}
    for rxcui, sctids in subclass_targets.items():
        concept_names = names.get(rxcui, {})
        preferred = concept_names.get("name", [])
        display = preferred[0] if preferred else ""
        # Any additional preferred name beyond the first is still a usable name for
        # lookup, so it is kept as an alias rather than dropped.
        aliases: list[str] = []
        seen = {display.lower()} if display else set()
        for value in preferred[1:] + concept_names.get("alias", []):
            key = value.lower()
            if key in seen:
                continue
            seen.add(key)
            aliases.append(value)
        mappings[rxcui] = OwlMapping(
            rxcui=rxcui,
            sctids=sctids,
            display=display,
            aliases=aliases,
            metadata=metadata.get(rxcui, {}),
        )
    return mappings


def iter_crosswalk_rows(mappings: dict[str, OwlMapping]) -> Iterator[dict]:
    """Yield mapping rows in the shape ``YamlCrosswalkLoader`` expects.

    Keys and nesting match ``crosswalk_seed_public.yaml`` and
    ``loader._entries_from_mapping_rows``: ``from_system`` / ``from_code`` / ``to``
    (list of ``{system, code, display}``) / ``mapping_source`` / ``confidence`` /
    ``aliases``.
    """
    for rxcui in sorted(mappings, key=int):
        mapping = mappings[rxcui]
        if not mapping.sctids:
            continue
        # 19,644 of the 37,196 mapped RXCUIs carry a SubClassOf but no name
        # annotation, so ``display`` is omitted rather than written as "" — the key
        # is optional to the loader, and an empty string would add ~200KB of noise
        # to the file while telling a reader nothing.
        target: dict = {"system": _TO_SYSTEM, "code": ""}
        row: dict = {
            "from_system": _FROM_SYSTEM,
            "from_code": rxcui,
            "to": [
                ({**target, "code": sctid, "display": mapping.display}
                 if mapping.display else {**target, "code": sctid})
                for sctid in mapping.sctids
            ],
            "mapping_source": MAPPING_SOURCE,
            # The release asserts these SubClassOf axioms itself; nothing here is
            # inferred or fuzzy-matched, so anything below 1.0 would be invented.
            "confidence": 1.0,
        }
        aliases = ([mapping.display] if mapping.display else []) + mapping.aliases
        if aliases:
            row["aliases"] = aliases
        yield row


def write_crosswalk_yaml(
    mappings: dict[str, OwlMapping], out_path: Path | str, *, version: str
) -> int:
    """Write mappings as a crosswalk YAML. Returns the number of rows written.

    Written with :mod:`yaml` rather than by hand so drug names containing colons,
    quotes, or leading ``%`` are escaped correctly — the file is consumed by
    ``yaml.safe_load``, and a name like ``"Alcohol 70%"`` hand-written unquoted
    would either fail to load or load as something else.
    """
    import yaml

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = list(iter_crosswalk_rows(mappings))
    document = {"version": version, "mappings": rows}
    with out_path.open("w", encoding="utf-8") as handle:
        handle.write(
            "# RxNorm <-> SNOMED CT crosswalk, generated from NLM's RXNORM-in-OWL\n"
            "# pilot release by packages.external.rxnorm_owl. Do not hand-edit:\n"
            "# regenerate with `python -m cli.terminology_import_cli crosswalk`.\n"
            f"# Load it by pointing UCV_CROSSWALK_PATH at this file.\n"
        )
        yaml.safe_dump(
            document, handle, allow_unicode=True, sort_keys=False, default_flow_style=False
        )
    logger.info("wrote %d crosswalk rows to %s", len(rows), out_path)
    return len(rows)


__all__ = [
    "MAPPING_SOURCE",
    "OwlMapping",
    "iter_crosswalk_rows",
    "parse_owl_mappings",
    "write_crosswalk_yaml",
]
