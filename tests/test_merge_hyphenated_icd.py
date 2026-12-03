"""The ICD merge must not lose a code or a name, and must not delete a referenced system.

Production held two spellings of two Chinese ICD vocabularies, and the hyphenated copy
was the one with the complete code list (33,304 vs 32,726) while the underscored copy
was the one with designations. So this is not a de-duplication where either side can be
dropped: the 578 and 394 hyphen-only codes are real national residual categories, and
deleting them to resolve the duplication would silently shrink a billing code system.

These tests hold the SQL to that shape. They are static, like
test_empty_designation_keys.py — the suite has no live-postgres fixture, and the
behaviour against real data is checked by the script's own --dry-run.
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "ops/merge_hyphenated_icd_systems.py"


@pytest.fixture(scope="module")
def module():
    spec = importlib.util.spec_from_file_location("merge_hyphenated_icd_systems", ROOT / SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_both_pairs_are_covered(module):
    assert module.PAIRS == [("ICD-10-CN", "ICD_10_CN"), ("ICD-9-CM-3", "ICD_9_CM3_CN")]


def test_copy_precedes_delete_in_run_order(module):
    """Deleting before copying would drop the hyphen-only codes outright."""
    body = (ROOT / SCRIPT).read_text()
    assert body.index("COPY_MISSING") < body.index("DELETE_HYPHENATED = ")
    run = body[body.index("async def run("):]
    assert run.index("COPY_MISSING") < run.index("DELETE_HYPHENATED")
    assert run.index("PREFER_RELEASE_DISPLAY") < run.index("DELETE_HYPHENATED")


def test_copy_only_touches_codes_the_target_lacks(module):
    """A code already in the target keeps its designations; the release row must not win."""
    assert "NOT EXISTS" in module.COPY_MISSING
    assert "ON CONFLICT (system, code, version) DO NOTHING" in module.COPY_MISSING


def test_copied_rows_do_not_seed_the_display_as_a_designation(module):
    """The release row has no synonym, and a designation equal to the display is one
    pg_fhir.lookup drops on the way out -- storing it only inflates the designated
    count. The first run of this script did seed it for 972 rows; see
    ops/drop_redundant_designations.py."""
    assert "jsonb_build_array(h.display)" not in module.COPY_MISSING
    assert "'designation'" not in module.COPY_MISSING
    assert "'merged_from'" in module.COPY_MISSING


def test_display_replacement_requires_the_old_name_to_survive(module):
    """The derived display must already be a designation, or replacing it loses it."""
    assert "d.properties->'designation' @> to_jsonb(h.display)" in module.PREFER_RELEASE_DISPLAY


def test_an_unsafe_display_is_detected_before_any_write(module):
    """The gate looks for exactly the inverse of what PREFER_RELEASE_DISPLAY requires."""
    assert "NOT (d.properties->'designation' @> to_jsonb(h.display))" in module.UNSAFE_DISPLAYS
    body = (ROOT / SCRIPT).read_text()
    run = body[body.index("async def run("):]
    assert run.index("UNSAFE_DISPLAYS") < run.index("COPY_MISSING")


def test_delete_is_gated_on_nothing_referencing_the_system(module):
    body = (ROOT / SCRIPT).read_text()
    run = body[body.index("async def run("):]
    assert run.index("REFERENCES") < run.index("DELETE_HYPHENATED")
    assert "terminology_mapping" in module.REFERENCES
    assert "terminology_valueset_member" in module.REFERENCES
    assert "would orphan those rows" in body


def test_delete_is_scoped_to_the_hyphenated_system_only(module):
    """An unparameterised or broader delete here empties a live code system."""
    assert module.DELETE_HYPHENATED == (
        "DELETE FROM terminology_concept WHERE system=$1")
    for hyphen, under in module.PAIRS:
        assert under not in module.DELETE_HYPHENATED


def test_dry_run_rolls_back(module):
    body = (ROOT / SCRIPT).read_text()
    assert 'raise asyncpg.exceptions.PostgresError("dry-run rollback")' in body
    assert 'if not (args.dry_run and "dry-run rollback" in str(exc))' in body


def test_the_change_is_recorded(module):
    assert "duplicate-icd-system-merged" in (ROOT / SCRIPT).read_text()
