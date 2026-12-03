"""LOINC designations come from the release's accessory files, with the axes kept apart.

The 109,325 stored concepts had a LONG_COMMON_NAME display and zero designations, so no
LOINC concept resolved by any other name -- SHORTNAME was already in
``properties.shortName`` where ``$lookup`` cannot reach it. The Chinese variant needs
separate handling: measured across all 21 variant files in this release, zhCN fills
COMPONENT and RELATEDNAMES2 for all 95,399 rows and fills no full-name column at all,
so 血流速度.收缩期.最大值 is one *axis* of the concept, not a synonym for it.
"""
import importlib
from pathlib import Path

import pytest

module = importlib.import_module("unicare_terminology.cli.loinc_designation_import")
RELEASE = Path.home() / "git" / "data" / "Loinc_2.82"
pytestmark = pytest.mark.skipif(not RELEASE.is_dir(), reason="LOINC release not mounted")


@pytest.fixture(scope="module")
def collected():
    return module.collect(RELEASE)


def test_the_release_directory_the_docs_said_was_absent_is_present():
    assert (RELEASE / module.CORE).is_file()
    assert (RELEASE / module.CONSUMER).is_file()
    assert (RELEASE / module.CHINESE).is_file()


def test_shortname_becomes_reachable(collected):
    """It was stored in properties.shortName, which $lookup does not read."""
    designations, counts = collected
    assert counts["shortname"] > 90000
    entry = designations["11702-8"]
    assert "Cerebral a Middle Vmax sys DOP" in entry


def test_chinese_component_is_not_labelled_a_plain_display_name(collected):
    """A component is one axis of the concept; calling it a synonym would over-claim."""
    designations, _ = collected
    component = designations["11702-8"]["血流速度.收缩期.最大值"]
    assert component["use"] == module.COMPONENT_USE
    assert component["use"]["code"] == "COMPONENT"
    assert component["language"] == "zh-CN"


def test_related_names_are_not_imported(collected):
    """RELATEDNAMES2 is a retrieval dump that in places holds a sentence of definition."""
    designations, counts = collected
    assert not any("relatednames" in key.lower() for key in counts)
    # 11702-8's RELATEDNAMES2 contains a whole sentence beginning 术语"cerebral".
    assert not any("术语" in value for value in designations["11702-8"])
    assert max(len(v) for v in designations["11702-8"]) < 120


def test_only_chinese_and_english_are_imported(collected):
    designations, _ = collected
    languages = {d["language"] for entry in designations.values() for d in entry.values()}
    assert languages == {"en", "zh-CN"}


def test_the_display_is_never_repeated_as_a_designation(collected):
    designations, counts = collected
    assert counts["skipped_same_as_display"] > 0
    assert "Cerebral artery middle Peak systolic flow velocity US.doppler" \
        not in designations["11702-8"]


def test_every_designation_records_which_file_it_came_from(collected):
    designations, _ = collected
    sources = {d["extension"][0]["valueString"]
               for entry in designations.values() for d in entry.values()}
    assert sources == {"SHORTNAME", "ConsumerName", "zhCN5LinguisticVariant:COMPONENT"}


def test_merge_does_not_move_the_display():
    assert "SET display" not in module.MERGE
    assert "c2.display" in module.MERGE
