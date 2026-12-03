"""Fold the hyphenated ICD systems into the underscored ones, then retire them.

Production carries two spellings of two Chinese ICD vocabularies, and neither copy
is complete:

===================  =======  ============  ===========================================
system               concepts designations  provenance
===================  =======  ============  ===========================================
``ICD-10-CN``         33,304             0  NHSA release 2.0, via the pg-local migration
``ICD_10_CN``         32,726        32,726  derived from the crosswalk files
``ICD-9-CM-3``        13,686             0  NHSA release 2.0, via the pg-local migration
``ICD_9_CM3_CN``      13,292        13,292  derived from the crosswalk files
===================  =======  ============  ===========================================

The release copy has the full code list; the derived copy has the designations that
make a name lookup resolve. So the hyphenated copy is not simply redundant — it holds
578 ICD-10-CN and 394 ICD-9-CM-3 codes the derived copy never saw, all of them the
"其他特指的" / "未特指的" residual categories that no crosswalk row happens to
mention (A02.800, A04.800, A05.800 …). Dropping it would lose real national codes.

The displays disagree on 13,215 shared ICD-10-CN codes, and there the release copy is
often the more specific one — ``J18.900`` is ``肺炎`` in the release against
``流行性感冒和肺炎`` in the derived copy, which took the block heading. Every one of
those release displays is already present in the derived copy's designation array
(13,215 of 13,215 verified), so merging adds no designation the derived copy lacks;
the release display is preserved as the concept's own display instead.

What this does, per pair:

1. Copy the codes only the hyphenated system has into the underscored system, under
   the underscored system's version. These rows get a display and no designation --
   the release copy has no synonym for them, and seeding the display as a designation
   only inflates ``properties ? 'designation'`` (the first run of this script did
   that for 972 rows; ``drop_redundant_designations.py`` cleared them).
2. Take the release display where the two disagree, keeping the derived display in
   ``designation`` (it is already there) so neither name is lost.
3. Delete the hyphenated rows.

Why deleting is safe: nothing references either hyphenated system — 0 rows in
``terminology_mapping`` on either side, 0 in ``terminology_valueset_member``, and no
``terminology_resource`` declares them. ``Coding.normalize_system`` has no alias for
them either, so they are not reachable through the underscored name; a client had to
spell the hyphen to get them, and doing so returned 33,304 concepts with no
designations at all. ``$lookup`` never 409s across this pair (the 409 is per
system+code across *versions*, and these are distinct systems), so the duplication
was silent rather than breaking.

A dump taken before the run is the rollback path; the deletes are not reversible from
inside the database.
"""
import argparse
import asyncio
import json
import sys

sys.path.insert(0, "src")
import asyncpg  # noqa: E402

from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402

# (hyphenated system, underscored system). The underscored version is read from the
# database rather than hardcoded: it is a content hash of the crosswalk files.
PAIRS = [("ICD-10-CN", "ICD_10_CN"), ("ICD-9-CM-3", "ICD_9_CM3_CN")]

INVENTORY = """
SELECT system, version, count(*) AS concepts,
       count(*) FILTER (WHERE properties ? 'designation') AS designated
FROM terminology_concept WHERE system = ANY($1::text[]) GROUP BY 1,2 ORDER BY 1,2
"""

TARGET_VERSION = "SELECT DISTINCT version FROM terminology_concept WHERE system=$1"

# Codes present under the hyphenated spelling and absent under the underscored one.
# No designation is seeded: the release row has only its display, and a designation
# equal to the display is one pg_fhir.lookup drops on the way out, so writing it would
# make `properties ? 'designation'` true for a concept with no resolvable synonym.
# Provenance is recorded so the origin stays legible.
COPY_MISSING = """
INSERT INTO terminology_concept(system, code, version, display, status, properties)
SELECT $2, h.code, $3, h.display, h.status,
       COALESCE(h.properties, '{}'::jsonb) || jsonb_build_object('merged_from', $1::text)
FROM terminology_concept h
WHERE h.system = $1
  AND NOT EXISTS (SELECT 1 FROM terminology_concept d
                  WHERE d.system = $2 AND d.code = h.code)
  AND h.display IS NOT NULL AND h.display <> ''
ON CONFLICT (system, code, version) DO NOTHING
"""

# Where the two disagree, take the release display. The derived display is already in
# the designation array, so nothing is lost; this only changes which name is primary.
PREFER_RELEASE_DISPLAY = """
UPDATE terminology_concept d
SET display = h.display,
    properties = d.properties || jsonb_build_object('display_from', $1::text)
FROM terminology_concept h
WHERE h.system = $1 AND d.system = $2 AND d.code = h.code
  AND h.display IS NOT NULL AND h.display <> '' AND d.display <> h.display
  AND d.properties->'designation' @> to_jsonb(h.display)
"""

# Refuses to run if any release display is missing from the derived designations --
# that would mean this migration drops a name, which it must not do.
UNSAFE_DISPLAYS = """
SELECT count(*) FROM terminology_concept h JOIN terminology_concept d
  ON d.system = $2 AND d.code = h.code
WHERE h.system = $1 AND h.display IS NOT NULL AND h.display <> ''
  AND d.display <> h.display
  AND NOT (d.properties->'designation' @> to_jsonb(h.display))
"""

DELETE_HYPHENATED = "DELETE FROM terminology_concept WHERE system=$1"

REFERENCES = """
SELECT (SELECT count(*) FROM terminology_mapping
        WHERE source_system=$1 OR target_system=$1) AS mappings,
       (SELECT count(*) FROM terminology_valueset_member WHERE system=$1) AS members
"""


async def run(args):
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=900)
    systems = [s for pair in PAIRS for s in pair]
    report = {"dry_run": args.dry_run, "pairs": []}
    try:
        report["before"] = [dict(r) for r in await conn.fetch(INVENTORY, systems)]
        async with conn.transaction():
            for hyphen, under in PAIRS:
                entry = {"from": hyphen, "to": under}
                versions = [r["version"] for r in await conn.fetch(TARGET_VERSION, under)]
                if len(versions) != 1:
                    raise SystemExit(
                        f"{under} has {len(versions)} versions {versions}; this migration "
                        "copies into a single version and cannot pick one for you")
                entry["target_version"] = versions[0]

                # Gate before writing: a release display absent from the derived
                # designations would be lost by PREFER_RELEASE_DISPLAY.
                entry["displays_not_already_designations"] = await conn.fetchval(
                    UNSAFE_DISPLAYS, hyphen, under)
                if entry["displays_not_already_designations"]:
                    raise SystemExit(
                        f"{hyphen}: {entry['displays_not_already_designations']} displays are "
                        f"not present in {under} designations; merging would drop a name")

                refs = dict(await conn.fetchrow(REFERENCES, hyphen))
                entry["references"] = refs
                if refs["mappings"] or refs["members"]:
                    raise SystemExit(
                        f"{hyphen} is referenced ({refs}); retiring it would orphan those rows")

                entry["codes_copied"] = int(
                    (await conn.execute(COPY_MISSING, hyphen, under, versions[0])).split()[-1])
                entry["displays_replaced"] = int(
                    (await conn.execute(PREFER_RELEASE_DISPLAY, hyphen, under)).split()[-1])
                entry["rows_deleted"] = int(
                    (await conn.execute(DELETE_HYPHENATED, hyphen)).split()[-1])
                report["pairs"].append(entry)

                await conn.execute(
                    "INSERT INTO terminology_change(event_type,resource_type,canonical_url,"
                    "version,status,actor,payload) VALUES($1,'CodeSystem',$2,$3,'active',$4,$5::jsonb)",
                    "duplicate-icd-system-merged", under, versions[0],
                    "ops/merge_hyphenated_icd_systems.py",
                    json.dumps(entry, ensure_ascii=False))
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        report["after"] = [dict(r) for r in await conn.fetch(INVENTORY, systems)]
        await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(run(dsn_mod.require(parser, parser.parse_args())))
