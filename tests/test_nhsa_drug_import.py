"""NHSA western-drug products are concepts; their names are designations.

``nhsa-drug-code-crosswalk.yaml`` emitted only ``from_code[1:6]`` -- the ATC level-4
class -- and dropped the rest of the 医保编码, which left 16,608 product, brand and
ingredient names hanging off ATC *classes*. A name cannot be a designation of a class
it is merely a member of: ``J01MA`` is "fluoroquinolones" and 万夫洛 is a product in it.
The identifier was never missing from the source, only from the crosswalk.
"""
import importlib
import json

import pytest

module = importlib.import_module("unicare_terminology.cli.nhsa_drug_import")


def registry_rows():
    """Two dose forms of one product, a second product, and a brand name."""
    return {
        "XA02ADL183A": {"注册名称": ["铝碳酸镁咀嚼片", "铝碳酸镁片"],
                        "商品名称": ["达喜"]},
        "XJ01MAN076B": {"注册名称": ["乳酸诺氟沙星注射液"],
                        "医保中文名称": ["诺氟沙星"]},
        "XL01XCZ001A": {"注册名称": ["注射用曲妥珠单抗"], "商品名称": ["汉曲优"]},
    }


def test_product_names_become_designations_of_the_product():
    concepts = module.build_concepts(registry_rows())
    values = [d["value"] for d in concepts["XA02ADL183A"]["designation"]]
    assert values == ["铝碳酸镁咀嚼片", "铝碳酸镁片", "达喜"]


def test_dose_form_variants_share_one_concept():
    """Level-11 collisions are dose forms of one product, not distinct products."""
    concepts = module.build_concepts(registry_rows())
    assert len(concepts) == 3
    assert concepts["XA02ADL183A"]["display"] == "铝碳酸镁咀嚼片"


def test_the_registered_name_wins_the_display_over_a_brand():
    concepts = module.build_concepts(registry_rows())
    assert concepts["XL01XCZ001A"]["display"] == "注射用曲妥珠单抗"
    assert "汉曲优" in [d["value"] for d in concepts["XL01XCZ001A"]["designation"]]


def test_the_source_column_is_recorded_per_designation():
    """商品名称 is a marketing string; which axis a name came from must survive."""
    concepts = module.build_concepts(registry_rows())
    brand = [d for d in concepts["XA02ADL183A"]["designation"] if d["value"] == "达喜"]
    assert brand[0]["extension"][0]["valueString"] == "商品名称"


@pytest.mark.parametrize("code,system,expected", [
    ("XJ04ACY155A001", "ATC", "J04AC"),
    ("XL01XCZ001A001", "ATC", "L01F"),      # L01XC retired -> successor
    ("XR05XXZ001A001", module.SYSTEM, "R05XX"),  # 医保 invention -> DRUG_CLASS_CN
])
def test_the_class_is_resolved_not_taken_verbatim(code, system, expected):
    from unicare_terminology.models import DRUG_CLASS_CN
    resolved_system, target = module.atc_class(code)
    assert target == expected
    assert resolved_system == (DRUG_CLASS_CN if system == module.SYSTEM else "ATC")


def test_product_to_class_is_wider_not_narrower():
    """R4 states equivalence from the target's side: the class is the broader end."""
    _, concept_map, _, _ = module.build_resources(
        module.build_concepts(registry_rows()), [])
    targets = [t for g in concept_map["group"] for e in g["element"] for t in e["target"]]
    assert targets
    assert {t["equivalence"] for t in targets} == {"wider"}


def test_invented_classes_get_their_own_group_not_an_atc_url():
    from unicare_terminology.models import DRUG_CLASS_CN
    _, concept_map, _, _ = module.build_resources(
        module.build_concepts({"XR05XXZ001A": {"注册名称": ["复方甘草口服溶液"]}}), [])
    assert [g["target"] for g in concept_map["group"]] == [module.system_url(DRUG_CLASS_CN)]
    assert "whocc.no/atc" not in json.dumps(concept_map)


def test_url_and_system_round_trip():
    for system in ("ATC", "DRUG_CLASS_CN"):
        assert module.url_system(module.system_url(system)) == system


def test_derived_names_are_attached_only_when_unambiguous():
    """Stripped-dose-form names have no code of their own; guessing a host is invention."""
    concepts = module.build_concepts(registry_rows())
    hosts = {d["value"]: code for code, c in concepts.items() for d in c["designation"]}
    assert "铝碳酸镁" not in hosts          # the derived name is not a source row
    prefixed = [v for v in hosts if v.startswith("铝碳酸镁")]
    assert len(prefixed) == 2               # 咀嚼片 and 片 -> same product, unambiguous
    assert len({hosts[v] for v in prefixed}) == 1


def test_empty_and_placeholder_cells_are_not_names():
    concepts = module.build_concepts(
        {"XA01ABX001A": {"注册名称": ["西吡氯铵含片"], "商品名称": []}})
    assert [d["value"] for d in concepts["XA01ABX001A"]["designation"]] == ["西吡氯铵含片"]
    for placeholder in ("无", "None", "", "-"):
        assert module.clean(placeholder) == ""
