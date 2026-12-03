"""ATC aliases become designations only where an alias is really a synonym.

ATC level 5 is a chemical substance, so a Chinese or English name recorded against it
names that substance. Levels 1-4 are therapeutic classes, and the alias tables hang
product and brand names off them -- ``nhsa-drug-code-crosswalk.yaml`` lists 367 names
under ``J01MA`` ("fluoroquinolones"). Promoting those to designations would assert the
class and the product are one concept, the same fusion that made
``drug-atc-l5-crosswalk.yaml`` necessary: keying on L01CD ("taxanes") fused 紫杉醇 with
多西他赛.
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_script():
    path = ROOT / "ops" / "migrate_atc_designations.py"
    spec = importlib.util.spec_from_file_location("migrate_atc_designations", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def collected():
    module = load_script()
    designations, skipped, files = module.collect(ROOT)
    return module, designations, skipped, files


def test_only_level_5_codes_receive_designations(collected):
    _, designations, _, _ = collected
    assert designations
    assert all(len(code) == 7 for code in designations), sorted(
        code for code in designations if len(code) != 7)[:5]


def test_class_level_aliases_are_skipped_not_dropped_silently(collected):
    """They stay in the crosswalk; the count is reported so the decision is auditable."""
    _, _, skipped, _ = collected
    assert skipped["non_level_5_aliases"] > 16000
    assert "J01MA" in skipped["non_level_5_codes"]
    assert "L01CD" in skipped["non_level_5_codes"]


def test_the_taxane_fusion_cannot_recur(collected):
    """紫杉醇 belongs to L01CD01, never to the L01CD class."""
    _, designations, _, _ = collected
    assert "紫杉醇" in designations["L01CD01"]
    assert "L01CD" not in designations


def test_product_names_never_become_class_synonyms(collected):
    _, designations, _, _ = collected
    for entry in designations.values():
        assert "万夫洛" not in entry


def test_pseudo_atc_classes_are_left_to_their_own_system(collected):
    """DRUG_CLASS_CN owns them; build_cn_codesystems.py already wrote those."""
    module, designations, skipped, _ = collected
    from unicare_terminology.models import NHSA_DRUG_CLASSES
    assert skipped["reattributed_to_other_system"] > 0
    assert not (set(designations) & NHSA_DRUG_CLASSES)


def test_language_is_detected_per_alias_not_assumed(collected):
    """The files mix Chinese and English names in one aliases list."""
    _, designations, _, _ = collected
    entry = designations["A02BC01"]
    assert entry["奥美拉唑"]["language"] == "zh-CN"
    assert entry["omeprazole"]["language"] == "en"


def test_every_code_shape_is_recognised(collected):
    """An unparsed shape would be dropped without any level decision being made."""
    _, _, skipped, _ = collected
    assert skipped["unknown_code_shape"] == []


def test_source_file_digests_are_recorded(collected):
    _, _, _, files = collected
    assert len(files) == 4
    assert all(len(f["sha256"]) == 64 for f in files)


def test_display_is_never_overwritten_by_an_alias(collected):
    """The release's own term stays the display; aliases sit beside it."""
    module, _, _, _ = collected
    assert "SET display" not in module.MERGE
    assert "c.display" in module.MERGE or "c2.display" in module.MERGE
