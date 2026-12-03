"""Remove ``properties.designation`` where it is an empty array.

``umls_codesystem_import.py`` wrote the key unconditionally on the concept row while
guarding it on the CodeSystem resource, so 313,141 concepts carry ``designation: []``:
RXNORM 162,030, MESH 133,950, ICD_10 11,131, ATC 6,030. Nothing reads the key wrongly --
``pg_fhir.lookup`` iterates the array and an empty one yields no parameters -- but any
count written as ``properties ? 'designation'`` reports those concepts as having
designations. That is not hypothetical: it read as "7,000 of 7,000 ATC concepts have
designations" during the ATC alias migration when the real number was 970.

The importers are fixed to omit the key; this clears what they already wrote. Only the
empty case is touched, and only the one key is removed -- ``properties`` also holds
``sab``, ``tty`` and the other importer attributes.
"""
import argparse
import asyncio
import json
import sys

sys.path.insert(0, "src")
import asyncpg  # noqa: E402

from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402

COUNT = ("SELECT system, version, count(*) n FROM terminology_concept "
         "WHERE properties ? 'designation' "
         "AND jsonb_array_length(properties->'designation') = 0 GROUP BY 1,2 ORDER BY 3 DESC")
CLEAR = ("UPDATE terminology_concept SET properties = properties - 'designation' "
         "WHERE properties ? 'designation' "
         "AND jsonb_array_length(properties->'designation') = 0")
# A designation that exists must survive untouched; this is the assertion that matters.
NON_EMPTY = ("SELECT count(*) FROM terminology_concept "
             "WHERE jsonb_array_length(COALESCE(properties->'designation','[]'::jsonb)) > 0")
TOTAL_VALUES = ("SELECT COALESCE(sum(jsonb_array_length(COALESCE(properties->'designation',"
                "'[]'::jsonb))),0) FROM terminology_concept")


async def run(args):
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=1800)
    report = {"dry_run": args.dry_run}
    try:
        report["empty_before"] = [dict(r) for r in await conn.fetch(COUNT)]
        report["concepts_with_a_designation_before"] = await conn.fetchval(NON_EMPTY)
        report["designation_values_before"] = await conn.fetchval(TOTAL_VALUES)
        async with conn.transaction():
            status = await conn.execute(CLEAR)
            report["keys_removed"] = int(status.split()[-1])
            await conn.execute(
                "INSERT INTO terminology_change(event_type,resource_type,canonical_url,"
                "version,status,actor,payload) VALUES($1,'CodeSystem',$2,$3,$4,$5,$6::jsonb)",
                "empty-designation-keys-removed", "n/a", "n/a", "n/a",
                "ops/drop_empty_designation_keys.py",
                json.dumps({"keys_removed": report["keys_removed"],
                            "by_system": report["empty_before"]}, ensure_ascii=False))
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        report["empty_after"] = await conn.fetchval(
            "SELECT count(*) FROM terminology_concept WHERE properties ? 'designation' "
            "AND jsonb_array_length(properties->'designation') = 0")
        report["concepts_with_a_designation_after"] = await conn.fetchval(NON_EMPTY)
        report["designation_values_after"] = await conn.fetchval(TOTAL_VALUES)
        await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(run(dsn_mod.require(parser, parser.parse_args())))
