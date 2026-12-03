"""The relationship review must derive FHIR equivalence from mapping structure.

These lock the decisions made in ops/review_conceptmaps.py: an identity row is
``equal``, a CUI-joined ATC level-5 target is ``equivalent``, a broader target is
``wider``, and a SNOMED class target never keeps a display copied from its source.
"""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "review_conceptmaps", ROOT / "ops" / "review_conceptmaps.py"
)
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)

ATC, RXNORM, SNOMED, MESH = review.ATC, review.RXNORM, review.SNOMED, review.MESH
ICD10 = "http://hl7.org/fhir/sid/icd-10"


@pytest.mark.parametrize(
    "source_system,target_system,source_code,target_code,expected",
    [
        # Same system, same code: an alias table, not a translation.
        (ATC, ATC, "A02BC01", "A02BC01", "equal"),
        (ICD10, ICD10, "A02.100", "A02.100", "equal"),
        # RxNorm -> ATC level 5 joined on a shared UMLS CUI: same substance.
        (RXNORM, ATC, "74", "D02BA01", "equivalent"),
        # RxNorm -> an ATC group code: the target is more general.
        (RXNORM, ATC, "1234", "B03B", "wider"),
        (RXNORM, ATC, "1234", "H01CA", "wider"),
        # RxNorm -> a SNOMED CT top-level class: classification, not identity.
        (RXNORM, SNOMED, "44", "105590001", "wider"),
        (RXNORM, SNOMED, "61", "763158003", "wider"),
        # A disease -> descriptor link asserts association only.
        (ICD10, MESH, "C50", "D003924", "relatedto"),
    ],
)
def test_equivalence_for(source_system, target_system, source_code, target_code, expected):
    value, reason = review.equivalence_for(
        source_system, target_system, source_code, target_code
    )
    assert value == expected
    assert reason


def test_equivalence_never_leaves_an_unmapped_code():
    """Every returned code must be one $translate accepts (pg_fhir.translate)."""
    allowed = {"relatedto", "equivalent", "equal", "wider", "subsumes",
               "narrower", "specializes", "inexact", "unmatched", "disjoint"}
    cases = [(ATC, ATC, "X", "X"), (RXNORM, ATC, "1", "A01AA01"),
             (RXNORM, ATC, "1", "A01A"), (RXNORM, SNOMED, "1", "105590001"),
             (RXNORM, SNOMED, "1", "999"), (ICD10, MESH, "A", "B"),
             (ICD10, ICD10, "A", "B")]
    for case in cases:
        assert review.equivalence_for(*case)[0] in allowed


def test_relabel_replaces_relatedto_and_fixes_snomed_class_display():
    resource = {
        "resourceType": "ConceptMap",
        "group": [
            {
                "source": RXNORM,
                "target": SNOMED,
                "element": [
                    {
                        "code": "44",
                        "target": [
                            {
                                "code": "105590001",
                                "equivalence": "relatedto",
                                # The migration copied the RxNorm name onto the class.
                                "display": "mesna 100 MG/ML Injectable Solution",
                            }
                        ],
                    }
                ],
            }
        ],
    }
    counts, dropped = review.relabel(resource)
    mapping = resource["group"][0]["element"][0]["target"][0]
    assert counts == {"wider": 1}
    assert dropped == 1
    assert mapping["equivalence"] == "wider"
    # The display must name the target concept, not the source drug.
    assert mapping["display"] == "Substance"
    assert any(e["url"] == review.REVIEW_EXT for e in mapping["extension"])


def test_relabel_keeps_identity_rows_as_equal():
    resource = {
        "group": [
            {
                "source": ATC,
                "target": ATC,
                "element": [
                    {"code": "A02BC01",
                     "target": [{"code": "A02BC01", "equivalence": "relatedto"}]}
                ],
            }
        ]
    }
    counts, dropped = review.relabel(resource)
    assert counts == {"equal": 1}
    assert dropped == 0


def test_verdict_holds_identity_only_maps_in_draft():
    resource = {
        "group": [
            {"source": ATC, "target": ATC,
             "element": [{"code": "A", "target": [{"code": "A"}]}]}
        ]
    }
    status, reason = review.verdict_for("urn:x", resource, {"ATC"})
    assert status == "draft"
    assert "identity" in reason


def test_verdict_names_the_unloaded_code_system():
    resource = {
        "group": [
            {"source": ICD10, "target": "urn:unicare:codesystem:ICD_11",
             "element": [{"code": "A", "target": [{"code": "1A00"}]}]}
        ]
    }
    status, reason = review.verdict_for("urn:x", resource, {"ATC", "RXNORM"})
    assert status == "draft"
    assert "ICD_11" in reason


def test_activations_are_the_two_genuine_cross_system_maps():
    actives = sorted(url for url, (status, _) in review.VERDICTS.items()
                     if status == "active")
    assert actives == [
        "urn:unicare:conceptmap:legacy:data:releases:umls-rxcui-atc-crosswalk",
        "urn:unicare:conceptmap:legacy:src:unicare_terminology:data:crosswalk_seed_public",
    ]
    # The SNOMED class map must never be among them.
    assert review.VERDICTS[
        "urn:unicare:conceptmap:legacy:data:releases:rxnorm-snomed-crosswalk"][0] == "draft"


def test_seed_file_has_no_retired_atc_code():
    """L01XC07 was retired in the 2021 ATC restructure; L01FG01 replaced it."""
    seed = (ROOT / "src" / "unicare_terminology" / "data" /
            "crosswalk_seed_public.yaml").read_text(encoding="utf-8")
    assert "L01XC07" not in seed
    assert "L01FG01" in seed


def test_no_duplicate_crosswalk_files():
    """One crosswalk must not be vendored twice; duplicates migrate to two URLs."""
    import hashlib

    digests = {}
    for path in sorted(ROOT.glob("**/*crosswalk*.yaml")):
        if ".git" in path.parts:
            continue
        digests.setdefault(
            hashlib.sha256(path.read_bytes()).hexdigest(), []
        ).append(path.relative_to(ROOT).as_posix())
    duplicates = {d: p for d, p in digests.items() if len(p) > 1}
    assert not duplicates, f"byte-identical crosswalk files: {duplicates}"


def test_relabel_is_idempotent():
    resource = {
        "group": [
            {"source": RXNORM, "target": ATC,
             "element": [{"code": "74", "target": [{"code": "D02BA01",
                                                   "equivalence": "relatedto"}]}]}
        ]
    }
    first, _ = review.relabel(resource)
    snapshot = json.dumps(resource["group"][0]["element"][0]["target"][0]["equivalence"])
    second, _ = review.relabel(resource)
    assert first == second == {"equivalent": 1}
    assert snapshot == '"equivalent"'
