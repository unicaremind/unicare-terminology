"""Unit tests for AlignTerminologyAdapter (unicare_align.ports.TerminologyPort bridge)."""

from __future__ import annotations

import pytest

from unicare_terminology.align_adapter import (
    AlignTerminologyAdapter,
    build_omop_concept_map,
)


class _FakeClient:
    def __init__(self, responses: dict[tuple[str, str, str], dict]) -> None:
        self._responses = responses

    def lookup(self, system: str, code: str, version: str | None = None) -> dict:
        key = (system, code, version or "")
        if key not in self._responses:
            raise KeyError(f"not found: {key}")
        return self._responses[key]


def test_align_adapter_resolves_fhir_parameters_and_builds_omop_map():
    client = _FakeClient({
        ("http://hl7.org/fhir/sid/icd-10-cm", "E11.9", "2026.1"): {
            "resourceType": "Parameters",
            "parameter": [
                {"name": "display", "valueString": "Type 2 diabetes mellitus without complications"},
                {"name": "version", "valueString": "2026.1"},
                {"name": "omop_concept_id", "valueInteger": 201826},
            ],
        },
        ("http://loinc.org", "4548-4", "2.82"): {
            "display": "Hemoglobin A1c/Hemoglobin.total in Blood",
            "version": "2.82",
            "concept_id": 3004410,
        },
    })
    adapter = AlignTerminologyAdapter(client)

    res = adapter.resolve("E11.9", system="http://hl7.org/fhir/sid/icd-10-cm", version="2026.1")
    assert res == {
        "system": "http://hl7.org/fhir/sid/icd-10-cm",
        "code": "E11.9",
        "version": "2026.1",
        "display": "Type 2 diabetes mellitus without complications",
        "concept_id": 201826,
    }

    cmap = build_omop_concept_map(
        [
            ("http://hl7.org/fhir/sid/icd-10-cm", "E11.9"),
            ("http://loinc.org", "4548-4"),
        ],
        adapter=adapter,
        default_version="2026.1",
        system_versions={"http://loinc.org": "2.82"},
    )
    assert cmap == {
        "http://hl7.org/fhir/sid/icd-10-cm|E11.9": 201826,
        "http://loinc.org|4548-4": 3004410,
    }


def test_align_adapter_rejects_floating_or_mismatched_version_and_missing_display():
    client = _FakeClient({
        ("http://loinc.org", "4548-4", "2.82"): {
            "display": "HbA1c",
            "version": "2.81",  # mismatch!
        },
        ("http://loinc.org", "0000-0", "2.82"): {
            "version": "2.82",  # missing display!
        },
    })
    adapter = AlignTerminologyAdapter(client)

    for bad_ver in ("", "active", "latest", "LATEST"):
        with pytest.raises(ValueError, match="explicit terminology version"):
            adapter.resolve("4548-4", system="http://loinc.org", version=bad_ver)

    with pytest.raises(ValueError, match="version mismatch"):
        adapter.resolve("4548-4", system="http://loinc.org", version="2.82")

    with pytest.raises(ValueError, match="no display"):
        adapter.resolve("0000-0", system="http://loinc.org", version="2.82")
