"""A legacy crosswalk is only retired once every alias in it has landed elsewhere.

Eight of nine drafts were blocked by one finding: every row is an identity mapping, so
the ConceptMap can only echo the input code back and the real payload is the aliases
list. Once those aliases are designations the map has no content -- but retiring one
whose aliases did NOT all land would destroy the only record that those names exist.
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load():
    path = ROOT / "ops" / "retire_migrated_crosswalks.py"
    spec = importlib.util.spec_from_file_location("retire_migrated_crosswalks", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


module = load()


def test_every_candidate_file_exists():
    for relative in module.CANDIDATES.values():
        assert (ROOT / relative).exists(), relative


def test_the_two_incomplete_files_are_not_candidates():
    """nhsa-drug-code keeps 2,643 unattached names; high-risk-class is hand-written."""
    joined = " ".join(module.CANDIDATES)
    assert "nhsa-drug-code-crosswalk" not in joined
    assert "high-risk-class-crosswalk" not in joined


def test_coverage_counts_every_alias_and_reports_misses(tmp_path):
    source = tmp_path / "m.yaml"
    source.write_text(
        "mappings:\n"
        "- from_system: ATC\n  from_code: A02BC01\n  aliases: [omeprazole, 奥美拉唑]\n"
        "- from_system: ATC\n  from_code: L01CD01\n  aliases: [nowhere]\n",
        encoding="utf-8")
    by_code = {("ATC", "A02BC01"): {"omeprazole", "奥美拉唑"}}
    total, uncovered = module.coverage(source, by_code, {}, set())
    assert (total, uncovered) == (3, 1)


def test_an_alias_on_the_right_code_counts_as_covered(tmp_path):
    source = tmp_path / "m.yaml"
    source.write_text("mappings:\n- from_system: ATC\n  from_code: L01CD01\n"
                      "  aliases: [紫杉醇]\n", encoding="utf-8")
    assert module.coverage(source, {("ATC", "L01CD01"): {"紫杉醇"}}, {}, set()) == (1, 0)


def test_retired_not_deleted():
    """FHIR's lifecycle keeps the resource readable; resource() already refuses non-active."""
    text = (ROOT / "ops" / "retire_migrated_crosswalks.py").read_text()
    assert "status='retired'" in text
    assert "DELETE" not in text.upper().replace("DELETED", "")


def test_icd_codes_are_reattributed_by_shape_before_lookup(tmp_path):
    """A 7-character code declared ICD_10 is really ICD_10_CN; the index is keyed by system."""
    from unicare_terminology.models import resolve_icd_system
    assert resolve_icd_system("ICD_10", "I50.900") == "ICD_10_CN"
    source = tmp_path / "m.yaml"
    source.write_text("mappings:\n- from_system: ICD_10\n  from_code: I50.900\n"
                      "  aliases: [心功能衰竭]\n", encoding="utf-8")
    assert module.coverage(source, {("ICD_10_CN", "I50.900"): {"心功能衰竭"}},
                           {}, set()) == (1, 0)
    assert module.coverage(source, {("ICD_10", "I50.900"): {"心功能衰竭"}},
                           {}, set()) == (1, 1)
