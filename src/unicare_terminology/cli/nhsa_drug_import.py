"""Build the NHSA western-drug CodeSystem and its product -> ATC ConceptMap.

``nhsa-drug-code-crosswalk.yaml`` was generated for a different consumer: the
high-risk gate needed an ATC *class*, so the builder emitted ``from_code[1:6]`` and
discarded the rest of the 医保编码. That left 16,608 product, brand and ingredient
names attached to ATC level-1-to-4 codes, which is why they could not become
designations -- ``J01MA`` is "fluoroquinolones" and 万夫洛 is a product *in* it, so
recording the name on the class would assert that a class and a product are one
concept. The names were never the problem. The identifier was dropped.

This reads the mounted release workbooks directly, the way
``umls_codesystem_import.py`` reads ``MRCONSO.RRF``, and recovers all three parts:

* ``DRUG_CODE_CN`` concepts for the X-prefixed (西药) products, keyed on the
  11-character prefix. That granularity is not a guess: ``build-nhsa-tcm-code-
  crosswalk.py`` measured it for the Z-prefixed rows, and the same measurement on X
  rows agrees -- 23 characters is a SKU (5,888 names span more than one), 13 splits a
  single product across codes (526 do), and the level-11 collisions are dose-form
  variants of one product (``XA02ADL183A`` -> 铝碳酸镁咀嚼片 / 铝碳酸镁片) which belong
  on one concept as designations anyway. The existing 9,030 Z concepts use the same key.
* Every name column as a designation on that concept.
* A product -> ATC ConceptMap with equivalence ``wider``. R4 states equivalence from
  the target's perspective, so a product mapped to its class is ``wider`` (the target
  is broader), not ``narrower``.

Names the workbooks do not contain are NOT coded. 4,926 of the crosswalk's names were
derived by the old builder (stripping dose forms, salt prefixes, ester suffixes) and
exist in no source column; ``--crosswalk`` attaches the 2,158 that are an unambiguous
prefix of exactly one product's name and reports the 762 ambiguous and 2,006 hostless
ones rather than guessing a host for them.
"""
import argparse
import asyncio
import hashlib
import json
import sys
from collections import OrderedDict, defaultdict
from pathlib import Path

import yaml

sys.path.insert(0, "src")
import asyncpg  # noqa: E402

from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402
from unicare_terminology.models import resolve_atc_code  # noqa: E402

SYSTEM = "DRUG_CODE_CN"
CODESYSTEM_URL = "urn:unicare:codesystem:" + SYSTEM
MAP_URL = "urn:unicare:conceptmap:nhsa-drug-code-to-atc"
# Where a resolved class lives. Retired ATC groups resolve to their successor and the
# 医保 inventions to DRUG_CLASS_CN, so the target system is per-row, not fixed.
SYSTEM_URL = {"ATC": "http://www.whocc.no/atc"}
CN_PREFIX = "urn:unicare:codesystem:"


def system_url(system):
    return SYSTEM_URL.get(system, CN_PREFIX + system)


def url_system(url):
    return CN_PREFIX in url and url.rsplit(":", 1)[-1] or {
        v: k for k, v in SYSTEM_URL.items()}.get(url, url)
DESIGNATION_USE = {"system": "http://terminology.hl7.org/CodeSystem/designation-usage",
                   "code": "display"}
SOURCE_EXT = "urn:unicare:designation:source"
# 分包装企业名称 is a company, not a name for the drug. 商品名称 is a marketing string
# rather than a pharmacopoeial name, so it is kept but its source axis is recorded.
REGISTRY_NAME_COLUMNS = ("注册名称", "商品名称", "医保药品名称", "2025医保药品名称")
CODE_COLUMN = "药品代码"
CATALOG_CODE_COLUMN, CATALOG_NAME_COLUMNS = "医保编码", ("医保中文名称", "招标药品通用名")
PRODUCT_KEY_LENGTH = 11
EMPTY = {"", "None", "无", "-", "/"}
# 注册名称 is the product form and the best display; the rest are alternates.
DISPLAY_PREFERENCE = ("注册名称", "医保中文名称", "医保药品名称", "2025医保药品名称",
                      "招标药品通用名", "商品名称")


def clean(value):
    text = str(value or "").strip()
    return "" if text in EMPTY else text


def sheet_rows(path):
    """(sheet_name, header, row) for every sheet, without loading a workbook twice."""
    import openpyxl
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for name in book.sheetnames:
            rows = book[name].iter_rows(values_only=True)
            header = [clean(c) for c in (next(rows, None) or [])]
            if not header:
                continue
            yield name, header, rows
    finally:
        book.close()


def harvest(paths, catalog):
    """(code11 -> {column: [names]}) for X-prefixed rows, plus per-file provenance."""
    products = defaultdict(lambda: defaultdict(list))
    files = []
    for path, code_column, name_columns in (
            [(p, CODE_COLUMN, REGISTRY_NAME_COLUMNS) for p in paths]
            + [(catalog, CATALOG_CODE_COLUMN, CATALOG_NAME_COLUMNS)]):
        path = Path(path)
        rows_read, sheets = 0, []
        for sheet, header, rows in sheet_rows(path):
            if code_column not in header:
                continue
            code_at = header.index(code_column)
            name_at = [(i, h) for i, h in enumerate(header) if h in name_columns]
            if not name_at:
                continue
            sheets.append(sheet)
            for row in rows:
                code = clean(row[code_at] if code_at < len(row) else "")
                if not code.startswith("X") or len(code) < PRODUCT_KEY_LENGTH:
                    continue
                key = code[:PRODUCT_KEY_LENGTH]
                for index, column in name_at:
                    name = clean(row[index] if index < len(row) else "")
                    if name and name not in products[key][column]:
                        products[key][column].append(name)
                rows_read += 1
        files.append({"file": path.name, "sha256": digest(path),
                      "sheets_read": sheets, "x_rows": rows_read})
    return products, files


def digest(path):
    sha = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def atc_class(code):
    """Characters 1:6 of the 医保编码 are the ATC level-4 class: X J04AC ... -> J04AC.

    The string is run through ``resolve_atc_code`` for the same reason every other
    importer does: L01XC and L01XE were retired in the 2021 restructure and resolve to
    their successors, and 11 of these classes are 医保 inventions WHO never defined,
    which DRUG_CLASS_CN owns. Emitting them as ATC would assert a code WHO does not have.
    """
    candidate = code[1:6]
    if len(candidate) != 5 or not candidate[0].isalpha():
        return None, None
    return resolve_atc_code(candidate)


def build_concepts(products):
    """One concept per 11-character product code; every harvested name a designation."""
    concepts = OrderedDict()
    for code in sorted(products):
        columns = products[code]
        display = next((columns[c][0] for c in DISPLAY_PREFERENCE if columns.get(c)), None)
        designation, seen = [], set()
        for column in DISPLAY_PREFERENCE:
            for name in columns.get(column, []):
                if name in seen:
                    continue
                seen.add(name)
                designation.append({
                    "language": "zh-CN", "value": name, "use": DESIGNATION_USE,
                    "extension": [{"url": SOURCE_EXT, "valueString": column}]})
        concept = {"code": code, "designation": designation}
        if display:
            concept["display"] = display
        concepts[code] = concept
    return concepts


def attach_derived(concepts, crosswalk, root):
    """Old-builder names absent from every source column, attached only when unambiguous.

    They have no identifier of their own because they are not catalog entries: the
    previous builder produced them by stripping a dose form, salt prefix or ester
    suffix off a name it had already resolved. Coding them would fabricate precision,
    so each is attached as a designation of the one product whose name it prefixes, or
    counted and left alone.
    """
    report = {"crosswalk_names": 0, "already_present": 0, "attached": 0,
              "ambiguous": 0, "no_host": 0}
    if not crosswalk:
        return report
    data = yaml.load((Path(root) / crosswalk).read_bytes(), Loader=yaml.CSafeLoader)
    names = set()
    for row in data.get("mappings") or []:
        if len(str(row["from_code"])) != 7:  # level 5 is a substance, handled elsewhere
            names.update(clean(a) for a in (row.get("aliases") or []) if clean(a))
    report["crosswalk_names"] = len(names)
    known = {d["value"]: code for code, c in concepts.items() for d in c["designation"]}
    by_prefix = defaultdict(set)
    for value, code in known.items():
        by_prefix[value].add(code)
    for name in sorted(names):
        if name in known:
            report["already_present"] += 1
            continue
        hosts = {code for value, codes in by_prefix.items() if value.startswith(name)
                 for code in codes}
        if len(hosts) == 1:
            code = hosts.pop()
            concepts[code]["designation"].append({
                "language": "zh-CN", "value": name, "use": DESIGNATION_USE,
                "extension": [{"url": SOURCE_EXT,
                               "valueString": "derived-by-prior-builder:" + crosswalk}]})
            report["attached"] += 1
        elif hosts:
            report["ambiguous"] += 1
        else:
            report["no_host"] += 1
    return report


def build_resources(concepts, files):
    combined = hashlib.sha256(
        "".join(sorted(f["sha256"] for f in files)).encode()).hexdigest()
    version = f"nhsa-drug-registry-sha256-{combined}"
    code_system = {
        "resourceType": "CodeSystem", "url": CODESYSTEM_URL, "version": version,
        "name": SYSTEM, "title": "国家医保药品代码 西药 (11-character product prefix)",
        "status": "active", "content": "fragment", "caseSensitive": True,
        "count": len(concepts),
        "description": (
            "X-prefixed (西药) products from the 国家医保药品目录 and the 医保药品代码 "
            "registry releases, keyed on the 11-character product prefix. content="
            "fragment: only the X axis is built here, and the licensed workbooks are "
            "not vendored. 23 characters is a SKU and 13 splits one product across "
            "codes; level 11 is the product granularity, the same key the Z (中成药) "
            "concepts already use."),
        "extension": [{"url": "urn:unicare:codesystem:derived-from",
                       "valueString": json.dumps(files, ensure_ascii=False)}],
        "concept": list(concepts.values()),
    }
    elements, skipped = defaultdict(list), 0
    for code, concept in concepts.items():
        system, target = atc_class(code)
        if not target:
            skipped += 1
            continue
        elements[system].append({
            "code": code, "display": concept.get("display"),
            # R4 equivalence is stated from the target's side: the class is broader
            # than the product, so this is 'wider', not 'narrower'.
            "target": [{"code": target, "equivalence": "wider",
                        "comment": "ATC level-4 class embedded in characters 1:6 of "
                                   "the 医保编码; the product is a member of it."}]})
    total = sum(len(v) for v in elements.values())
    concept_map = {
        "resourceType": "ConceptMap", "url": MAP_URL, "version": version,
        "name": "NHSADrugCodeToATC", "status": "active",
        "description": (
            f"{total} NHSA western-drug products to their drug class. The class is "
            "embedded in the 医保编码 itself, so source and target cannot contradict "
            "each other. equivalence=wider throughout: the target class is broader "
            "than the source product. Retired ATC groups resolve to their successor "
            "and the 医保-invented classes to DRUG_CLASS_CN, so the map has one group "
            "per target system."),
        "sourceUri": CODESYSTEM_URL,
        "group": [{"source": CODESYSTEM_URL,
                   "target": system_url(system),
                   "element": items}
                  for system, items in sorted(elements.items())],
    }
    return code_system, concept_map, version, skipped


CONCEPT_SQL = ("INSERT INTO terminology_concept(system,code,version,display,properties) "
               "VALUES($1,$2,$3,$4,$5::jsonb) ON CONFLICT(system,code,version) DO UPDATE "
               "SET display=EXCLUDED.display, properties=EXCLUDED.properties")
RESOURCE_SQL = ("INSERT INTO terminology_resource(resource_type,canonical_url,version,"
                "status,resource,published_at) VALUES($1,$2,$3,'active',$4::jsonb,now()) "
                "ON CONFLICT(resource_type,canonical_url,version) DO UPDATE "
                "SET resource=EXCLUDED.resource, status='active'")
MAPPING_SQL = ("INSERT INTO terminology_mapping(map_url,version,source_system,source_code,"
               "target_system,target_code,equivalence,properties) "
               "VALUES($1,$2,$3,$4,$5,$6,'wider',$7::jsonb) "
               "ON CONFLICT(map_url,version,source_system,source_code,target_system,"
               "target_code) DO UPDATE SET equivalence=EXCLUDED.equivalence")


async def write(conn, code_system, concept_map, version, report):
    for resource in (code_system, concept_map):
        await conn.execute(RESOURCE_SQL, resource["resourceType"], resource["url"],
                           version, json.dumps(resource, ensure_ascii=False))
    await conn.executemany(CONCEPT_SQL, [
        (SYSTEM, c["code"], version, c.get("display"),
         # Omitted when empty so `properties ? 'designation'` is not true for a
         # concept without one; every product here has a name, but not by accident.
         json.dumps({"source": "nhsa-drug-registry",
                     **({"designation": [d["value"] for d in c["designation"]]}
                        if c["designation"] else {})}, ensure_ascii=False))
        for c in code_system["concept"]])
    # An ATC target that is not a loaded concept cannot be verified, and unverifiable
    # target rows are what left nine maps in draft. Counted here, not discovered later.
    rows, unverifiable = [], defaultdict(int)
    for group in concept_map["group"]:
        target_system = url_system(group["target"])
        for item in group["element"]:
            target = item["target"][0]["code"]
            if not await conn.fetchval(
                    "SELECT 1 FROM terminology_concept WHERE system=$1 AND code=$2 LIMIT 1",
                    target_system, target):
                unverifiable[f"{target_system}:{target}"] += 1
            rows.append((MAP_URL, version, SYSTEM, item["code"], target_system, target,
                         json.dumps({"source": "nhsa-drug-registry"}, ensure_ascii=False)))
    await conn.executemany(MAPPING_SQL, rows)
    report["mapping_rows"] = len(rows)
    report["unverifiable_targets"] = dict(sorted(unverifiable.items()))
    report["unverifiable_target_rows"] = sum(unverifiable.values())
    for resource, kind in ((code_system, "CodeSystem"), (concept_map, "ConceptMap")):
        await conn.execute(
            "INSERT INTO terminology_change(event_type,resource_type,canonical_url,version,"
            "status,actor,payload) VALUES($1,$2,$3,$4,'active',$5,$6::jsonb)",
            "nhsa-drug-registry-imported", kind, resource["url"], version,
            "cli/nhsa_drug_import.py", json.dumps(report, ensure_ascii=False))


async def run(args):
    products, files = harvest(args.registry, args.catalog)
    concepts = build_concepts(products)
    derived = attach_derived(concepts, args.crosswalk, args.root)
    code_system, concept_map, version, skipped = build_resources(concepts, files)
    report = {"dry_run": args.dry_run, "files": files, "version": version,
              "products": len(concepts),
              "designations": sum(len(c["designation"]) for c in concepts.values()),
              "without_display": sum(1 for c in concepts.values() if not c.get("display")),
              "derived_names": derived, "without_a_well_formed_atc_class": skipped}
    if not (args.env or args.dsn):
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=900)
    try:
        async with conn.transaction():
            await write(conn, code_system, concept_map, version, report)
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


DATA = Path.home() / "git" / "data"

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", default=str(DATA / "国家医保药品目录2025年.xlsx"))
    parser.add_argument("--registry", nargs="*", default=[
        str(DATA / f"{stem}.xlsx") for stem in (
            "8f954401d9fd4a92b71e233373729a1e",
            "ff5f6088cd234e2bb4c0e8dd1a9ad67a",
            "3a81e7f6ed1f414bac45aec053e6df4f")])
    parser.add_argument(
        "--crosswalk",
        default="src/unicare_terminology/data/nhsa/nhsa-drug-code-crosswalk.yaml",
        help="attach the prior builder's derived names where unambiguous")
    parser.add_argument("--root", default=".")
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(run(parser.parse_args()))
