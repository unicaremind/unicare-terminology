"""A designation equal to the display must not be stored, and real synonyms must survive.

`pg_fhir.lookup` drops a designation value equal to the display when serialising, so
storing it makes `properties ? 'designation'` true for a concept that surfaces no
synonym. Every "designated" ICD_11 concept (13,296) was in exactly that state.
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "ops/drop_redundant_designations.py"
WRITER = "src/unicare_terminology/cli/build_cn_codesystems.py"


def load(relative, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def module():
    return load(SCRIPT, "drop_redundant_designations")


def test_the_writer_no_longer_stores_the_display_as_a_designation():
    """It set display=names[0] then added names[0] as a designation: 13,296 ICD_11 rows.

    Run against the repo's own crosswalk files rather than asserting on the source
    text, so this fails if the behaviour regresses by any route.
    """
    module = load(WRITER, "build_cn_codesystems")
    concepts, _ = module.collect(ROOT)
    offenders = {
        system: [c["code"] for c in by_code.values()
                 if any(d["value"] == c.get("display") for d in c["designation"])]
        for system, by_code in concepts.items()
    }
    assert not any(offenders.values()), {k: v[:3] for k, v in offenders.items() if v}
    # The single-alias case is the one that produced every ICD_11 row: it must now
    # yield a display and no designation at all, not a display plus a copy of itself.
    single = [c for by_code in concepts.values() for c in by_code.values()
              if c.get("display") and not c["designation"]]
    assert single, "expected concepts whose only name is the display"


def test_strip_only_removes_values_equal_to_that_rows_display(module):
    """A cross-row or constant comparison would delete real synonyms."""
    assert "v <> to_jsonb(c.display)" in module.STRIP
    assert "c.properties->'designation' @> to_jsonb(c.display)" in module.STRIP


def test_strip_drops_the_key_rather_than_leaving_an_empty_array(module):
    """An empty array is what drop_empty_designation_keys.py exists to prevent."""
    assert "THEN properties - 'designation'" in module.STRIP
    assert "kept.values IS NULL" in module.STRIP


def test_strip_preserves_the_order_of_surviving_values(module):
    assert "WITH ORDINALITY" in module.STRIP and "ORDER BY ord" in module.STRIP


def test_the_count_is_scoped_to_rows_containing_the_display(module):
    assert "properties->'designation' @> to_jsonb(display)" in module.COUNT


def test_real_synonyms_are_measured_before_and_after(module):
    """The assertion that matters: a differing value must survive the strip."""
    body = (ROOT / SCRIPT).read_text()
    assert "concepts_with_a_real_synonym_before" in body
    assert "concepts_with_a_real_synonym_after" in body
    assert "synonym_values_before" in body and "synonym_values_after" in body
    assert "t.v <> to_jsonb(c.display)" in module.REAL_SYNONYMS


def test_empty_arrays_are_checked_on_both_sides(module):
    body = (ROOT / SCRIPT).read_text()
    assert "empty_arrays_before" in body and "empty_arrays_after" in body


def test_dry_run_rolls_back(module):
    body = (ROOT / SCRIPT).read_text()
    assert 'raise asyncpg.exceptions.PostgresError("dry-run rollback")' in body
    assert 'if not (args.dry_run and "dry-run rollback" in str(exc))' in body


def test_the_change_is_recorded(module):
    assert "display-equal-designations-removed" in (ROOT / SCRIPT).read_text()
