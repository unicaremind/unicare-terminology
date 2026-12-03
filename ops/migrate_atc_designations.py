"""Attach the ATC alias tables to ATC concepts as CodeSystem designations.

The five CN systems got their designations from ``build_cn_codesystems.py``, which
*builds* a CodeSystem because those systems had no concepts at all. ATC is the opposite
case: 9,148 concepts at version ``2026`` and 7,000 from UMLS are already loaded, so
there is nothing to build. The Chinese and English drug names in the crosswalks'
``aliases`` were reachable only through ConceptMap extensions and the runtime YAML,
which means a name that the governed files already resolve did not resolve through
``terminology_concept``. This moves them onto the concepts they name.

**Only ATC level 5 is eligible.** Level 5 is a chemical substance, so an alias there is
a synonym of the concept. Levels 1-4 are therapeutic *classes*, and the alias tables
hang product and brand names off them: ``nhsa-drug-code-crosswalk.yaml`` lists 367
names under ``J01MA``, which is "fluoroquinolones" -- 万夫洛 is a product *in* that
class, not another word for it. Recording those as designations would assert that the
class and the product are the same concept, which is exactly the fusion
``drug-atc-l5-crosswalk.yaml`` was written to prevent (keying on L01CD fused 紫杉醇
with 多西他赛). So 16,220 level-1-to-4 aliases are counted and skipped, not migrated.

Designations are written for every loaded ATC version that defines the code, since a
name resolves against whichever version the caller asks for. ``display`` is never
overwritten: the release's own term stays the display and the aliases sit beside it.
"""
import argparse
import asyncio
import hashlib
import json
import sys
from collections import OrderedDict
from pathlib import Path

import yaml

sys.path.insert(0, "src")
import asyncpg  # noqa: E402

from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402
from unicare_terminology.models import resolve_atc_code  # noqa: E402

SOURCES = [
    "data/releases/drug-atc-l5-crosswalk.yaml",
    "data/releases/nhsa-drug-atc-crosswalk.yaml",
    "src/unicare_terminology/data/curated/high-risk-class-crosswalk.yaml",
    "src/unicare_terminology/data/nhsa/nhsa-drug-code-crosswalk.yaml",
]
# ATC code lengths per level: A / A02 / A02B / A02BC / A02BC01.
LEVEL_BY_LENGTH = {1: 1, 3: 2, 4: 3, 5: 4, 7: 5}
DESIGNATION_USE = {"system": "http://terminology.hl7.org/CodeSystem/designation-usage",
                   "code": "display"}


def is_han(text):
    return any("一" <= ch <= "鿿" for ch in text)


def collect(root):
    """(code -> [designation]) for ATC level 5 only, plus what was skipped and why."""
    designations = OrderedDict()
    skipped = {"non_level_5_aliases": 0, "non_level_5_codes": set(),
               "reattributed_to_other_system": 0, "unknown_code_shape": set()}
    files = []
    for relative in SOURCES:
        path = Path(root) / relative
        raw = path.read_bytes()
        data = yaml.load(raw, Loader=yaml.CSafeLoader)
        used = 0
        for row in data.get("mappings", []) or []:
            if str(row.get("from_system")) != "ATC":
                continue
            system, code = resolve_atc_code(str(row["from_code"]))
            names = [str(a).strip() for a in (row.get("aliases") or []) if str(a).strip()]
            if system != "ATC":
                # A pseudo-ATC class WHO never defined; DRUG_CLASS_CN owns it and
                # build_cn_codesystems.py already carries its designations.
                skipped["reattributed_to_other_system"] += len(names)
                continue
            level = LEVEL_BY_LENGTH.get(len(code))
            if level is None:
                skipped["unknown_code_shape"].add(code)
                continue
            if level != 5:
                skipped["non_level_5_aliases"] += len(names)
                skipped["non_level_5_codes"].add(code)
                continue
            entry = designations.setdefault(code, OrderedDict())
            for name in names:
                entry.setdefault(name, {
                    "language": "zh-CN" if is_han(name) else "en",
                    "value": name, "use": DESIGNATION_USE,
                    "extension": [{"url": "urn:unicare:designation:source",
                                   "valueString": str(row.get("mapping_source") or relative)}],
                })
                used += 1
        files.append({"file": relative, "sha256": hashlib.sha256(raw).hexdigest(),
                      "level_5_aliases": used})
    skipped["non_level_5_codes"] = sorted(skipped["non_level_5_codes"])
    skipped["unknown_code_shape"] = sorted(skipped["unknown_code_shape"])
    return designations, skipped, files


# Merge, never replace: UMLS already wrote designations for 7,000 codes and the release
# display term must survive. jsonb_agg over the union preserves both and de-duplicates.
MERGE = """
UPDATE terminology_concept c
SET properties = c.properties || jsonb_build_object('designation', merged.values)
FROM (
  SELECT (SELECT jsonb_agg(DISTINCT v) FROM (
            SELECT jsonb_array_elements_text(
                     COALESCE(c2.properties->'designation','[]'::jsonb)) AS v
            UNION SELECT unnest($3::text[])
          ) u WHERE v <> COALESCE(c2.display,'')) AS values,
         c2.id
  FROM terminology_concept c2 WHERE c2.system='ATC' AND c2.code=$1 AND c2.version=$2
) merged
WHERE c.id = merged.id AND merged.values IS NOT NULL
"""


async def apply(conn, designations, files, report):
    versions = [r["version"] for r in await conn.fetch(
        "SELECT DISTINCT version FROM terminology_concept WHERE system='ATC' ORDER BY 1")]
    report["atc_versions"] = versions
    per_version = {}
    for version in versions:
        touched = 0
        for code, entry in designations.items():
            status = await conn.execute(MERGE, code, version, list(entry))
            touched += int(status.split()[-1])
        per_version[version] = touched
    report["concepts_updated"] = per_version
    await conn.execute(
        "INSERT INTO terminology_change(event_type,resource_type,canonical_url,version,"
        "status,actor,payload) VALUES($1,'CodeSystem','http://www.whocc.no/atc',$2,"
        "'active',$3,$4::jsonb)",
        "atc-designations-migrated-from-aliases", ",".join(versions),
        "ops/migrate_atc_designations.py",
        json.dumps({"codes": len(designations),
                    "designations": sum(len(v) for v in designations.values()),
                    "concepts_updated": per_version, "files": files}, ensure_ascii=False))


# The UMLS CodeSystem resource carries a concept array; the aliases belong in it too, or
# the resource and terminology_concept would disagree. The '2026' version has no
# CodeSystem resource of its own, so there is nothing to update there -- reported, not
# invented, since fabricating a resource would misrepresent an unmounted release.
RESOURCE = ("SELECT canonical_url,version,resource FROM terminology_resource "
            "WHERE resource_type='CodeSystem' AND canonical_url='http://www.whocc.no/atc' "
            "AND jsonb_array_length(COALESCE(resource->'concept','[]'::jsonb)) > 0")


async def sync_resource(conn, designations, report):
    updated = []
    for row in await conn.fetch(RESOURCE):
        resource = json.loads(row["resource"])
        added = 0
        for concept in resource.get("concept", []):
            entry = designations.get(concept.get("code"))
            if not entry:
                continue
            existing = {d.get("value") for d in concept.get("designation", [])}
            fresh = [d for value, d in entry.items()
                     if value not in existing and value != concept.get("display")]
            if fresh:
                concept.setdefault("designation", []).extend(fresh)
                added += len(fresh)
        if added:
            await conn.execute(
                "UPDATE terminology_resource SET resource=$3::jsonb WHERE resource_type="
                "'CodeSystem' AND canonical_url=$1 AND version=$2",
                row["canonical_url"], row["version"],
                json.dumps(resource, ensure_ascii=False))
        updated.append({"version": row["version"], "designations_added": added})
    report["codesystem_resources"] = updated
    report["versions_without_a_concept_bearing_resource"] = [
        v for v in report["atc_versions"] if v not in {u["version"] for u in updated}]


async def run(args):
    designations, skipped, files = collect(args.root)
    report = {"dry_run": args.dry_run, "files": files, "skipped": skipped,
              "level_5_codes": len(designations),
              "level_5_designations": sum(len(v) for v in designations.values())}
    if args.dry_run and not args.env:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=300)
    try:
        async with conn.transaction():
            await apply(conn, designations, files, report)
            await sync_resource(conn, designations, report)
            report["codes_missing_from_terminology_concept"] = [
                code for code in designations
                if not await conn.fetchval(
                    "SELECT count(*) FROM terminology_concept WHERE system='ATC' AND code=$1",
                    code)]
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    parser.add_argument("--root", default=".")
    parser.add_argument("--dry-run", action="store_true")
    parsed = parser.parse_args()
    if not parsed.dry_run and not (parsed.env or parsed.dsn):
        parser.error("--dsn or --env is required unless --dry-run")
    asyncio.run(run(parsed))
