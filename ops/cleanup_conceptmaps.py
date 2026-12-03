"""Remove duplicate ConceptMaps, the retired code, and stale ICD attribution.

Defects from the 2026-09-24 relationship review:

* ``nhsa-drug-code-crosswalk`` and ``nhsa-icd10cn-crosswalk`` were each migrated
  twice, from ``data/releases/`` and ``src/unicare_terminology/data/nhsa/``. Only
  ``src/`` ships in the image, and for icd10cn only ``src/`` attributes the 13,292
  ICD-9-CM-3 procedure codes correctly, so the ``data:releases:`` resources go.
* ``crosswalk_seed_public`` mapped bevacizumab to ``L01XC07``, retired in the 2021
  ATC restructure that moved VEGF/VEGFR inhibitors to ``L01FG``.
* The ICD files declare national codes as plain ``ICD_10``. Now that
  ``resolve_icd_system`` attributes them to ``ICD_10_CN``, any resource still holding
  the old grouping is re-imported (``--reimport-icd``).

Resources are ``draft`` and never served by ``$translate``, so deletion is the honest
disposition — ``retired`` would imply a published resource was withdrawn. Every
change is recorded in ``terminology_change``.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, "src")
from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402
from unicare_terminology.cli.import_crosswalks import convert  # noqa: E402

SRC = "urn:unicare:conceptmap:legacy:src:unicare_terminology:data:nhsa:"
REL = "urn:unicare:conceptmap:legacy:data:releases:"
# (redundant URL, the copy to keep, why). nhsa-drug-code is byte-identical. The two
# nhsa-icd10cn exports carry the SAME 45,931 codes and differ only in attribution:
# data/releases/ labels all of them ICD_10, hiding 13,292 ICD-9-CM-3 procedure codes
# (00.0100 and the like) in a diagnosis system, which src/ splits out correctly.
DUPLICATES = [
    (REL + "nhsa-drug-code-crosswalk", SRC + "nhsa-drug-code-crosswalk",
     "byte-identical file (sha256 d961381a…)"),
    (REL + "nhsa-icd10cn-crosswalk", SRC + "nhsa-icd10cn-crosswalk",
     "same 45,931 codes; this copy mislabels 13,292 ICD-9-CM-3 codes as ICD_10"),
]
SEED = "urn:unicare:conceptmap:legacy:src:unicare_terminology:data:crosswalk_seed_public"
SEED_FILE = "src/unicare_terminology/data/crosswalk_seed_public.yaml"
RETIRED_CODE = "L01XC07"
# Files whose ICD groups change once national codes are attributed to ICD_10_CN.
ICD_FILES = [
    "src/unicare_terminology/data/nhsa/nhsa-icd10cn-crosswalk.yaml",
    "src/unicare_terminology/data/nhsa/icd10-clinical-alias-crosswalk.yaml",
    "src/unicare_terminology/data/curated/high-risk-class-crosswalk.yaml",
    # Re-attributes 2 retired ATC groups and 11 NHSA-invented classes.
    "src/unicare_terminology/data/nhsa/nhsa-drug-code-crosswalk.yaml",
]


async def record(conn, event, url, version, status, payload):
    await conn.execute(
        "INSERT INTO terminology_change(event_type,resource_type,canonical_url,version,"
        "status,actor,payload) VALUES($1,'ConceptMap',$2,$3,$4,$5,$6::jsonb)",
        event, url, version, status, "ops/cleanup_conceptmaps.py",
        json.dumps(payload, ensure_ascii=False),
    )


async def run(args):
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=60)
    actions = []
    try:
        async with conn.transaction():
            # -- the duplicates -----------------------------------------------
            for duplicate, keep, why in DUPLICATES:
                dup = await conn.fetch(
                    "SELECT version,status FROM terminology_resource "
                    "WHERE resource_type='ConceptMap' AND canonical_url=$1", duplicate)
                kept = await conn.fetch(
                    "SELECT version,status FROM terminology_resource "
                    "WHERE resource_type='ConceptMap' AND canonical_url=$1", keep)
                if dup and not kept:
                    raise SystemExit(f"refusing to delete {duplicate}: canonical copy absent")
                for row in dup:
                    if row["status"] != "draft":
                        raise SystemExit(f"refusing to delete non-draft {row['status']}")
                    actions.append({"action": "delete-duplicate", "canonical_url": duplicate,
                                    "version": row["version"], "reason": why,
                                    "kept": keep})
                    if not args.dry_run:
                        await record(conn, "conceptmap-duplicate-removed", duplicate,
                                     row["version"], row["status"],
                                     {"reason": why, "kept": keep})
                        await conn.execute(
                            "DELETE FROM terminology_resource WHERE resource_type='ConceptMap' "
                            "AND canonical_url=$1 AND version=$2", duplicate, row["version"])

            # -- the retired code --------------------------------------------
            fresh = convert(Path(args.root) / SEED_FILE, SEED_FILE)
            stale = await conn.fetch(
                "SELECT version,status FROM terminology_resource "
                "WHERE resource_type='ConceptMap' AND canonical_url=$1 AND version<>$2",
                SEED, fresh["version"])
            for row in stale:
                if row["status"] != "draft":
                    raise SystemExit(f"refusing to delete non-draft {row['status']}")
                actions.append({"action": "delete-stale-seed", "canonical_url": SEED,
                                "version": row["version"]})
                if not args.dry_run:
                    await record(conn, "conceptmap-retired-code-removed", SEED,
                                 row["version"], row["status"],
                                 {"reason": f"{RETIRED_CODE} retired in the 2021 ATC "
                                            "restructure; replaced by L01FG01",
                                  "replaced_by_version": fresh["version"]})
                    await conn.execute(
                        "DELETE FROM terminology_resource WHERE resource_type='ConceptMap' "
                        "AND canonical_url=$1 AND version=$2", SEED, row["version"])
            actions.append({"action": "import-corrected-seed", "canonical_url": SEED,
                            "version": fresh["version"]})
            if not args.dry_run:
                fresh["status"] = "draft"
                await conn.execute(
                    "INSERT INTO terminology_resource(resource_type,canonical_url,version,"
                    "status,resource) VALUES('ConceptMap',$1,$2,'draft',$3::jsonb) "
                    "ON CONFLICT(resource_type,canonical_url,version) DO NOTHING",
                    SEED, fresh["version"], json.dumps(fresh, ensure_ascii=False))
                await record(conn, "conceptmap-reimported", SEED, fresh["version"],
                             "draft", {"reason": "bevacizumab corrected to L01FG01"})

            # -- stale ICD attribution ----------------------------------------
            if args.reimport_icd:
                for relative in ICD_FILES:
                    rebuilt = convert(Path(args.root) / relative, relative)
                    existing = await conn.fetch(
                        "SELECT version,status FROM terminology_resource WHERE "
                        "resource_type='ConceptMap' AND canonical_url=$1", rebuilt["url"])
                    groups = {g["target"] for g in rebuilt["group"]}
                    for row in existing:
                        if row["status"] != "draft":
                            raise SystemExit(f"refusing to replace non-draft {rebuilt['url']}")
                        actions.append({"action": "reattribute-icd",
                                        "canonical_url": rebuilt["url"],
                                        "version": row["version"],
                                        "target_systems": sorted(groups)})
                        if not args.dry_run:
                            await conn.execute(
                                "DELETE FROM terminology_resource WHERE resource_type="
                                "'ConceptMap' AND canonical_url=$1 AND version=$2",
                                rebuilt["url"], row["version"])
                    if not args.dry_run:
                        rebuilt["status"] = "draft"
                        await conn.execute(
                            "INSERT INTO terminology_resource(resource_type,canonical_url,"
                            "version,status,resource) VALUES('ConceptMap',$1,$2,'draft',$3::jsonb) "
                            "ON CONFLICT(resource_type,canonical_url,version) DO UPDATE "
                            "SET resource=EXCLUDED.resource",
                            rebuilt["url"], rebuilt["version"],
                            json.dumps(rebuilt, ensure_ascii=False))
                        await record(conn, "conceptmap-icd-reattributed", rebuilt["url"],
                                     rebuilt["version"], "draft",
                                     {"reason": "ICD-10-CN codes moved off the WHO ICD-10 "
                                                "system by resolve_icd_system",
                                      "target_systems": sorted(groups)})
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        await conn.close()
    print(json.dumps({"dry_run": args.dry_run, "actions": actions},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    parser.add_argument("--root", default=".")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--reimport-icd", action="store_true",
                        help="re-import the ICD crosswalks so national codes land in ICD_10_CN")
    asyncio.run(run(dsn_mod.require(parser, parser.parse_args())))
