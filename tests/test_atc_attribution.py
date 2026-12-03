"""NHSA-embedded ATC strings must resolve to the system that actually defines them.

The 医保编码 embeds an ATC-looking class in chars 1:6, but 13 of the 703 strings in
nhsa-drug-code-crosswalk are not valid WHO ATC: L01XC and L01XE were retired in the
2021 restructure, and 11 others are 医保 inventions. Those 13 rows carry 575 Chinese
drug names that appear in no other file, so they are re-attributed, never dropped.
"""
import pytest

from unicare_terminology.cli.import_crosswalks import coded_target
from unicare_terminology.models import (
    DRUG_CLASS_CN,
    NHSA_DRUG_CLASSES,
    RETIRED_ATC_GROUPS,
    resolve_atc_code,
)


@pytest.mark.parametrize("retired,successor", [("L01XC", "L01F"), ("L01XE", "L01E")])
def test_retired_groups_resolve_to_their_successor(retired, successor):
    """L01X keeps XA/XB/XD/XF/XG/… and is missing exactly XC and XE."""
    assert resolve_atc_code(retired) == ("ATC", successor)
    assert RETIRED_ATC_GROUPS[retired] == successor


@pytest.mark.parametrize("code", sorted(NHSA_DRUG_CLASSES))
def test_nhsa_inventions_get_their_own_system(code):
    system, resolved = resolve_atc_code(code)
    assert system == DRUG_CLASS_CN
    assert resolved == code  # the code is kept; only the system changes


@pytest.mark.parametrize("code", ["A02BC01", "L01FG01", "B01AC06", "J06BD07", "L01XG01"])
def test_valid_atc_codes_are_untouched(code):
    assert resolve_atc_code(code) == ("ATC", code)


def test_no_invention_overlaps_a_retired_group():
    assert not (set(RETIRED_ATC_GROUPS) & NHSA_DRUG_CLASSES)


def test_migrator_routes_each_class_to_the_right_uri():
    assert coded_target("ATC", "L01XC") == ("http://www.whocc.no/atc", "L01F")
    assert coded_target("ATC", "V02DC") == (
        "urn:unicare:codesystem:DRUG_CLASS_CN", "V02DC")
    assert coded_target("ATC", "A02BC01") == ("http://www.whocc.no/atc", "A02BC01")


def test_icd_attribution_still_applies_alongside_atc():
    assert coded_target("ICD_10", "A00.000") == (
        "urn:unicare:codesystem:ICD_10_CN", "A00.000")
    assert coded_target("ICD_10", "D66") == ("http://hl7.org/fhir/sid/icd-10", "D66")
