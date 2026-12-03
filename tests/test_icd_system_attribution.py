"""ICD-10-CN codes must never be presented as validatable WHO ICD-10 codings.

The NHSA crosswalk files declare plain ``ICD_10`` for national codes (their own
header says so), which put 45,931 codes under a system where none of them exist.
Attribution is derived from code shape; these lock that shape contract, and that
both consumers of the files — the runtime loader and the ConceptMap migrator —
apply it.
"""
import importlib.util
from pathlib import Path

import pytest

from unicare_terminology.cli.import_crosswalks import coded_system_uri, convert
from unicare_terminology.loader import YamlCrosswalkLoader
from unicare_terminology.models import is_icd10_cn_code, resolve_icd_system

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "code",
    [
        "A00.000",        # three decimals: the NHSA subdivision
        "A00.000x001",    # clinical extension suffix
        "A33.x00",        # x placeholder in the subdivision
        "A55.x00x001",
        "A01.002+G01*",   # dagger/asterisk pair
        "A02.204+M90.2*",
        "I50.900",
        "N05.000x001",
    ],
)
def test_national_codes_are_icd10_cn(code):
    assert is_icd10_cn_code(code)
    assert resolve_icd_system("ICD_10", code) == "ICD_10_CN"


@pytest.mark.parametrize(
    "code",
    ["A00", "D66", "N19", "A00.0", "Z88.0", "Z88.9", "K74.6", "M14.6", "E87.2", "B16.9"],
)
def test_who_codes_stay_icd10(code):
    assert not is_icd10_cn_code(code)
    assert resolve_icd_system("ICD_10", code) == "ICD_10"


def test_other_systems_are_untouched():
    for system in ["ATC", "RXNORM", "SNOMED_CT", "ICD_11", "DRUG_CODE_CN", "MESH"]:
        assert resolve_icd_system(system, "anything") == system
    # Aliases still normalize as before.
    assert resolve_icd_system("ICD-10", "D66") == "ICD_10"
    assert resolve_icd_system("ICD-10", "A00.000") == "ICD_10_CN"


def test_migrator_uri_splits_the_two_systems():
    assert coded_system_uri("ICD_10", "D66") == "http://hl7.org/fhir/sid/icd-10"
    assert coded_system_uri("ICD_10", "A00.000") == "urn:unicare:codesystem:ICD_10_CN"


def test_curated_file_migrates_into_both_icd_groups():
    """high-risk-class is the real mixed case: 19 WHO codes and 8 national ones."""
    relative = "src/unicare_terminology/data/curated/high-risk-class-crosswalk.yaml"
    resource = convert(ROOT / relative, relative)
    targets = {g["target"]: len(g["element"]) for g in resource["group"]}
    assert targets["http://hl7.org/fhir/sid/icd-10"] == 19
    assert targets["urn:unicare:codesystem:ICD_10_CN"] == 8


def test_loader_attributes_national_codes():
    entries, problems = YamlCrosswalkLoader(
        ROOT / "src/unicare_terminology/data/curated/high-risk-class-crosswalk.yaml"
    ).load()
    systems = {e.from_system for e in entries}
    assert "ICD_10_CN" in systems
    assert "ICD_10" in systems
    assert not [p for p in problems if "not admitted" in p]
    # No entry may pair a national code with the WHO system.
    for entry in entries:
        if entry.from_system == "ICD_10":
            assert not is_icd10_cn_code(entry.from_code)
        for target in entry.targets:
            if target.system == "ICD_10":
                assert not is_icd10_cn_code(target.code)


def test_codesystem_builder_excludes_systems_it_cannot_define():
    """WHO ICD-10 and MeSH must not be faked from 19 and 2 incidental codes."""
    spec = importlib.util.spec_from_file_location(
        "build_cn_codesystems",
        ROOT / "src" / "unicare_terminology" / "cli" / "build_cn_codesystems.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "ICD_10" not in module.BUILD
    assert "MESH" not in module.BUILD


def test_codesystem_builder_covers_the_unloaded_systems():
    spec = importlib.util.spec_from_file_location(
        "build_cn_codesystems",
        ROOT / "src" / "unicare_terminology" / "cli" / "build_cn_codesystems.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    concepts, provenance = module.collect(ROOT)
    assert set(concepts) == {"ICD_10_CN", "ICD_9_CM3_CN", "ICD_11",
                             "DRUG_CODE_CN", "DRUG_CLASS_CN"}
    for system, entries in concepts.items():
        assert entries, f"{system} produced no concepts"
        # Every concept needs a display; an unnamed code is not usable for lookup.
        assert all(c.get("display") for c in entries.values())
        assert provenance[system]["files"]
    # A WHO-shaped code must not leak into the national system.
    assert not [c for c in concepts["ICD_10_CN"] if not is_icd10_cn_code(c)]
    resource = module.build_resource(
        "ICD_11", concepts["ICD_11"], provenance["ICD_11"]
    )
    assert resource["url"] == "urn:unicare:codesystem:ICD_11"
    assert resource["content"] == "fragment"
    assert resource["count"] == len(concepts["ICD_11"])
