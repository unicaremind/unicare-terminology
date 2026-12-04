"""Zero-database quickstart for unicare-terminology + AlignTerminologyAdapter.

Demonstrates pinned-version FHIR terminology lookup and deterministic OMOP
concept_map construction with zero external database or network setup.

Run from the repository root:
    PYTHONPATH=src python examples/quickstart.py
"""

from __future__ import annotations

import json

from unicare_terminology.align_adapter import (
    AlignTerminologyAdapter,
    build_omop_concept_map,
)


class _InMemoryFhirTerminologyClient:
    """Minimal in-memory stand-in for TerminologyClient (no Postgres required)."""

    _CATALOG = {
        ("http://hl7.org/fhir/sid/icd-10-cm", "E11.9", "2026.1"): {
            "resourceType": "Parameters",
            "parameter": [
                {"name": "display", "valueString": "Type 2 diabetes mellitus without complications"},
                {"name": "version", "valueString": "2026.1"},
                {"name": "omop_concept_id", "valueInteger": 201826},
            ],
        },
        ("http://loinc.org", "4548-4", "2.82"): {
            "resourceType": "Parameters",
            "parameter": [
                {"name": "display", "valueString": "Hemoglobin A1c/Hemoglobin.total in Blood"},
                {"name": "version", "valueString": "2.82"},
                {"name": "omop_concept_id", "valueInteger": 3004410},
            ],
        },
    }

    def lookup(self, system: str, code: str, version: str | None = None) -> dict:
        key = (system, code, version or "")
        if key not in self._CATALOG:
            raise KeyError(f"code not found in seed catalog: {key}")
        return self._CATALOG[key]


def main() -> None:
    adapter = AlignTerminologyAdapter(_InMemoryFhirTerminologyClient())
    resolved = adapter.resolve(
        "E11.9",
        system="http://hl7.org/fhir/sid/icd-10-cm",
        version="2026.1",
    )
    concept_map = build_omop_concept_map(
        [
            ("http://hl7.org/fhir/sid/icd-10-cm", "E11.9"),
            ("http://loinc.org", "4548-4"),
        ],
        adapter=adapter,
        default_version="2026.1",
        system_versions={"http://loinc.org": "2.82"},
    )
    print(json.dumps({"resolved": resolved, "omop_concept_map": concept_map}, indent=2))


if __name__ == "__main__":
    main()
