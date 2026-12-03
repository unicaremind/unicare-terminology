"""Remove ``properties.designation`` entries equal to the concept's own display.

``pg_fhir.lookup`` skips a designation value equal to the display when building the
response (``if value and value != row['display']``), which is correct -- the display is
already its own parameter. But the value is still stored, so
``properties ? 'designation'`` reads true for a concept that surfaces no synonym at
all. That is the same misleading count an empty array produced (6a22abb), one step
further in: the array is non-empty, the key is present, and ``$lookup`` still emits
nothing.

33,911 concepts across four systems, of which 13,296 -- every "designated" ICD_11
concept -- have *only* the display:

=================  ==========  =================  ==============================
system             designated  only the display   also has a real synonym
=================  ==========  =================  ==============================
``ICD_11``             13,296            13,296   0
``DRUG_CODE_CN``       14,956            10,037   4,919
``ICD_10_CN``          33,304             7,052   26,252
``ICD_9_CM3_CN``       13,686             3,524   10,162
=================  ==========  =================  ==============================

So "13,296 ICD_11 concepts have designations" was true of the table and false of the
service: no ICD_11 name lookup has ever resolved through a designation.

Source: ``build_cn_codesystems.py`` sets ``display = names[0]`` then adds every name in
``names`` to the designation array, so a code with one alias gets a designation
identical to its display. That writer is fixed; this clears what it already wrote,
plus 972 rows from ``merge_hyphenated_icd_systems.py``'s first run.

Only exact matches against that row's display are removed, and the key is dropped
entirely when nothing else remains -- matching ``drop_empty_designation_keys.py``,
since an empty array is what the earlier pass exists to prevent. Values that differ
from the display are untouched, including case and whitespace variants: those resolve
a lookup and are real synonyms.
"""
import argparse
import asyncio
import json
import sys

sys.path.insert(0, "src")
import asyncpg  # noqa: E402

from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402

COUNT = """
SELECT system, count(*) AS n,
       count(*) FILTER (WHERE jsonb_array_length(properties->'designation') = 1) AS only_display
FROM terminology_concept
WHERE properties ? 'designation'
  AND properties->'designation' @> to_jsonb(display)
GROUP BY 1 ORDER BY 2 DESC
"""

# Rebuild the array without the display, then drop the key if that empties it. The
# jsonb_agg subquery preserves the order of the remaining values.
STRIP = """
UPDATE terminology_concept SET properties =
  CASE WHEN kept.values IS NULL THEN properties - 'designation'
       ELSE jsonb_set(properties, '{designation}', kept.values) END
FROM (SELECT c.id, (SELECT jsonb_agg(v ORDER BY ord)
                    FROM jsonb_array_elements(c.properties->'designation')
                         WITH ORDINALITY AS t(v, ord)
                    WHERE v <> to_jsonb(c.display)) AS values
      FROM terminology_concept c
      WHERE c.properties ? 'designation'
        AND c.properties->'designation' @> to_jsonb(c.display)) AS kept
WHERE terminology_concept.id = kept.id
"""

# The assertions that matter: a synonym that differs from the display must survive, and
# no empty array may be left behind.
REAL_SYNONYMS = """
SELECT count(*) FROM terminology_concept c
WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(
                COALESCE(c.properties->'designation','[]'::jsonb)) AS t(v)
              WHERE t.v <> to_jsonb(c.display))
"""
SYNONYM_VALUES = """
SELECT COALESCE(sum((SELECT count(*) FROM jsonb_array_elements(
         COALESCE(c.properties->'designation','[]'::jsonb)) AS t(v)
         WHERE t.v <> to_jsonb(c.display))), 0) FROM terminology_concept c
"""
EMPTY_ARRAYS = ("SELECT count(*) FROM terminology_concept WHERE properties ? 'designation' "
                "AND jsonb_array_length(properties->'designation') = 0")


async def run(args):
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=1800)
    report = {"dry_run": args.dry_run}
    try:
        report["redundant_before"] = [dict(r) for r in await conn.fetch(COUNT)]
        report["concepts_with_a_real_synonym_before"] = await conn.fetchval(REAL_SYNONYMS)
        report["synonym_values_before"] = int(await conn.fetchval(SYNONYM_VALUES))
        report["empty_arrays_before"] = await conn.fetchval(EMPTY_ARRAYS)
        async with conn.transaction():
            report["rows_stripped"] = int((await conn.execute(STRIP)).split()[-1])
            await conn.execute(
                "INSERT INTO terminology_change(event_type,resource_type,canonical_url,"
                "version,status,actor,payload) VALUES($1,'CodeSystem',$2,$3,$4,$5,$6::jsonb)",
                "display-equal-designations-removed", "n/a", "n/a", "n/a",
                "ops/drop_redundant_designations.py",
                json.dumps({"rows_stripped": report["rows_stripped"],
                            "by_system": report["redundant_before"]}, ensure_ascii=False))
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        report["redundant_after"] = [dict(r) for r in await conn.fetch(COUNT)]
        report["concepts_with_a_real_synonym_after"] = await conn.fetchval(REAL_SYNONYMS)
        report["synonym_values_after"] = int(await conn.fetchval(SYNONYM_VALUES))
        report["empty_arrays_after"] = await conn.fetchval(EMPTY_ARRAYS)
        await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(run(dsn_mod.require(parser, parser.parse_args())))
