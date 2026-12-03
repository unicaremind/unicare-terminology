"""The UMLS import must take WHO ICD-10, not the US clinical modification.

MRCONSO carries ICD10 (WHO), ICD10CM (US) and ICD10AM (Australian) side by side
under different SABs, with codes that do not agree. The 19 curated codes in
high-risk-class-crosswalk are WHO codes, so only SAB=ICD10 may fill that system.
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "umls_codesystem_import",
    ROOT / "src" / "unicare_terminology" / "cli" / "umls_codesystem_import.py",
)
umls = importlib.util.module_from_spec(spec)
spec.loader.exec_module(umls)


def write_mrconso(tmp_path, rows):
    """Write rows as MRCONSO.RRF: CUI|LAT|TS|LUI|STT|SUI|ISPREF|AUI|SAUI|SCUI|SDUI|SAB|TTY|CODE|STR|…"""
    lines = []
    for sab, tty, code, name in rows:
        fields = [""] * 19
        fields[1] = "ENG"
        fields[11] = sab
        fields[12] = tty
        fields[13] = code
        fields[14] = name
        lines.append("|".join(fields) + "|")
    path = tmp_path / "MRCONSO.RRF"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_only_the_who_icd10_sab_is_mapped():
    assert umls.SYSTEMS["ICD10"][0] == "ICD_10"
    assert umls.SYSTEMS["ICD10"][1] == "http://hl7.org/fhir/sid/icd-10"
    # The clinical modifications must not be silently accepted as ICD-10.
    assert "ICD10CM" not in umls.SYSTEMS
    assert "ICD10AM" not in umls.SYSTEMS


def test_mesh_maps_to_the_mesh_system():
    assert umls.SYSTEMS["MSH"][0] == "MESH"
    assert umls.SYSTEMS["MSH"][1] == "http://id.nlm.nih.gov/mesh"


def test_other_sabs_are_ignored(tmp_path):
    path = write_mrconso(tmp_path, [
        ("ICD10", "PT", "D66", "Hereditary factor VIII deficiency"),
        ("ICD10CM", "PT", "D66", "Hereditary factor VIII deficiency"),
        ("SNOMEDCT_US", "PT", "28293008", "Allergy to penicillin"),
        ("MSH", "MH", "D006973", "Hypertension"),
    ])
    parsed = umls.parse(path, {"ICD10", "MSH"})
    assert set(parsed) == {"ICD10", "MSH"}
    assert set(parsed["ICD10"]) == {"D66"}
    assert set(parsed["MSH"]) == {"D006973"}


def test_preferred_term_type_wins_the_display(tmp_path):
    """PT outranks ET; the loser must survive as a designation, not vanish."""
    path = write_mrconso(tmp_path, [
        ("MSH", "ET", "D006973", "Blood Pressure, High"),
        ("MSH", "MH", "D006973", "Hypertension"),
        ("MSH", "SY", "D006973", "High Blood Pressure"),
    ])
    entry = umls.parse(path, {"MSH"})["MSH"]["D006973"]
    assert entry["display"] == "Hypertension"
    values = {d["value"] for d in entry["designations"]}
    assert values == {"Blood Pressure, High", "High Blood Pressure"}


def test_display_order_is_independent_of_row_order(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    forward = write_mrconso(tmp_path / "a", [
        ("ICD10", "PT", "N19", "Unspecified renal failure"),
        ("ICD10", "SY", "N19", "Renal failure NOS"),
    ])
    reverse = write_mrconso(tmp_path / "b", [
        ("ICD10", "SY", "N19", "Renal failure NOS"),
        ("ICD10", "PT", "N19", "Unspecified renal failure"),
    ])
    first = umls.parse(forward, {"ICD10"})["ICD10"]["N19"]
    second = umls.parse(reverse, {"ICD10"})["ICD10"]["N19"]
    assert first["display"] == second["display"] == "Unspecified renal failure"
    assert {d["value"] for d in first["designations"]} == {"Renal failure NOS"}
    assert {d["value"] for d in second["designations"]} == {"Renal failure NOS"}


def test_duplicate_atoms_are_not_repeated(tmp_path):
    path = write_mrconso(tmp_path, [
        ("ICD10", "PT", "D66", "Hereditary factor VIII deficiency"),
        ("ICD10", "SY", "D66", "Hereditary factor VIII deficiency"),
        ("ICD10", "SY", "D66", "Haemophilia A"),
    ])
    entry = umls.parse(path, {"ICD10"})["ICD10"]["D66"]
    assert entry["display"] == "Hereditary factor VIII deficiency"
    assert [d["value"] for d in entry["designations"]] == ["Haemophilia A"]


def test_the_same_name_under_a_better_tty_does_not_become_its_own_designation(tmp_path):
    """The Agar case: worse TTY first, then the identical name under a better one.

    The promotion path moved the old display into designations before overwriting it,
    so the name ended up as both display and designation. `pg_fhir.lookup` drops a
    designation equal to the display, so those 152 MeSH concepts read as having
    designations while surfacing none. Row order in MRCONSO is not guaranteed, hence
    both directions are pinned (the other is test_duplicate_atoms_are_not_repeated).
    """
    path = write_mrconso(tmp_path, [
        ("MSH", "N1", "D000362", "Agar"),
        ("MSH", "MH", "D000362", "Agar"),
    ])
    entry = umls.parse(path, {"MSH"})["MSH"]["D000362"]
    assert entry["display"] == "Agar"
    assert entry["designations"] == []
    # The better term type still wins, it just does not drag a duplicate along.
    assert entry["tty"] == "MH"


def test_a_promoted_name_already_seen_as_a_synonym_is_not_left_behind(tmp_path):
    """Synonym first, then the same string promoted to display by a better TTY."""
    path = write_mrconso(tmp_path, [
        ("MSH", "N1", "D000079", "Ethanal"),
        ("MSH", "SY", "D000079", "Acetaldehyde"),
        ("MSH", "MH", "D000079", "Acetaldehyde"),
    ])
    entry = umls.parse(path, {"MSH"})["MSH"]["D000079"]
    assert entry["display"] == "Acetaldehyde"
    assert [d["value"] for d in entry["designations"]] == ["Ethanal"]


def test_no_concept_in_a_parsed_release_designates_its_own_display(tmp_path):
    """The invariant, over a mix of orders and term types rather than one case."""
    path = write_mrconso(tmp_path, [
        ("MSH", "N1", "D1", "Alpha"), ("MSH", "MH", "D1", "Alpha"),
        ("MSH", "MH", "D2", "Beta"), ("MSH", "SY", "D2", "Beta"),
        ("MSH", "SY", "D3", "Gamma"), ("MSH", "PM", "D3", "Gamma Prime"),
        ("MSH", "AB", "D4", "Delta"), ("MSH", "MH", "D4", "Delta Full"),
        ("MSH", "ET", "D4", "Delta"),
    ])
    for code, entry in umls.parse(path, {"MSH"})["MSH"].items():
        values = [d["value"] for d in entry["designations"]]
        assert entry["display"] not in values, (code, entry["display"], values)
        assert len(values) == len(set(values)), (code, values)


def test_the_resource_carries_no_designation_equal_to_its_display(tmp_path):
    """build_resource reads the same parse output, so the defect reached the CodeSystem."""
    path = write_mrconso(tmp_path, [
        ("MSH", "N1", "D000362", "Agar"),
        ("MSH", "MH", "D000362", "Agar"),
        ("MSH", "MH", "D000363", "Agarose"),
        ("MSH", "SY", "D000363", "Sepharose"),
    ])
    concepts = umls.parse(path, {"MSH"})["MSH"]
    resource = umls.build_resource("MSH", concepts, "v-test")
    for concept in resource["concept"]:
        values = [d["value"] for d in concept.get("designation", [])]
        assert concept.get("display") not in values, concept


def test_rows_without_a_code_or_name_are_skipped(tmp_path):
    path = write_mrconso(tmp_path, [
        ("ICD10", "PT", "", "No code"),
        ("ICD10", "PT", "D66", ""),
        ("ICD10", "PT", "N19", "Unspecified renal failure"),
    ])
    assert set(umls.parse(path, {"ICD10"})["ICD10"]) == {"N19"}


def test_resource_is_a_fragment_with_a_release_bound_version(tmp_path):
    path = write_mrconso(tmp_path, [("ICD10", "PT", "N19", "Unspecified renal failure")])
    concepts = umls.parse(path, {"ICD10"})["ICD10"]
    version = umls.release_version(path, "ICD10")
    resource = umls.build_resource("ICD10", concepts, version)
    assert resource["url"] == "http://hl7.org/fhir/sid/icd-10"
    # UMLS's projection is not the WHO distribution; do not claim completeness.
    assert resource["content"] == "fragment"
    assert resource["count"] == 1
    assert version.startswith("umls-ICD10-sha256-")
    assert resource["concept"][0]["display"] == "Unspecified renal failure"


@pytest.mark.parametrize("sab", ["ICD10", "MSH"])
def test_version_differs_per_sab(tmp_path, sab):
    path = write_mrconso(tmp_path, [(sab, "PT", "X", "x")])
    assert sab in umls.release_version(path, sab)
    assert umls.release_version(path, "ICD10") != umls.release_version(path, "MSH")
