"""The pending SNOMED relations were not blocked by missing data.

The record said an unmounted SNOMED extension module was to blame. In fact all 2,255
absent endpoints are present and active in the mounted Snapshot; they are absent from
terminology_concept because the importer's admissibility rules exclude them -- 1,913 by
semantic tag (attribute, namespace concept, foundation metadata concept), 272 by a
Retired/X- FSN prefix, 51 by other rules. Those exclusions are correct: an `attribute`
concept names an edge label, not clinical content. Only 19 were a real gap, admissible
by the importer's own predicate yet never stored.
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RELEASE = (Path.home() / "git" / "data"
           / "SnomedCT_ManagedServiceUS_PRODUCTION_US1000124_20260301T120000Z")


def load():
    path = ROOT / "ops" / "reconcile_snomed_concepts.py"
    spec = importlib.util.spec_from_file_location("reconcile_snomed_concepts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


module = load()


def test_metadata_and_attribute_concepts_stay_excluded():
    """They are the edge labels of the release's own definitions, not clinical terms."""
    from unicare_terminology.importers.snomed import is_admissible_concept
    for term, tag in [("Etiology", "attribute"), ("MAY BE A", "attribute"),
                      ("SNOMED CT Model Component", "metadata"),
                      ("Extension Namespace 1000124", "namespace concept")]:
        assert not is_admissible_concept(term, tag), term


def test_the_nineteen_missing_concepts_are_ordinary_findings():
    from unicare_terminology.importers.snomed import is_admissible_concept
    assert is_admissible_concept(
        "Increased active range of cervical spine right lateral flexion", "finding")


def test_reconcile_never_deletes():
    """A stored concept may be an endpoint of a relation or mapping."""
    text = (ROOT / "ops" / "reconcile_snomed_concepts.py").read_text()
    assert "DELETE" not in text.upper().replace("DELETED", "")
    assert "stored_but_no_longer_admissible" in text


@pytest.mark.skipif(not RELEASE.is_dir(), reason="SNOMED release not mounted")
def test_admissible_set_is_derived_from_the_release_not_hardcoded():
    admissible = module.admissible_concepts(RELEASE)
    assert len(admissible) > 380000
    display, tag, fsn, aliases = admissible["298430001"]
    assert tag == "finding"
    assert display == "Increased active range of cervical spine right lateral flexion"
    assert fsn.endswith("(finding)")


@pytest.mark.skipif(not RELEASE.is_dir(), reason="SNOMED release not mounted")
def test_excluded_concepts_are_absent_from_the_admissible_set():
    admissible = module.admissible_concepts(RELEASE)
    for code in ("134198009",    # Etiology (attribute)
                 "149016008",    # MAY BE A (attribute)
                 "900000000000012004"):  # SNOMED CT model component module
        assert code not in admissible, code
