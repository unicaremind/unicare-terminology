"""Add LOINC designations from the release's own accessory files.

DATABASE.md recorded that no standalone official LOINC release directory was found.
That is wrong: ``~/git/data/Loinc_2.82`` is a complete release, and it is where the
109,325 stored concepts came from. What was never read is ``AccessoryFiles/``, so the
concepts have a ``LONG_COMMON_NAME`` display and **zero** designations -- no LOINC
concept can be resolved by any name other than its full common name.

Three sources are used, and the rest of the release is deliberately left out:

* ``SHORTNAME`` from the core table. Already stored inside ``properties.shortName``,
  where ``$lookup`` cannot reach it; 93,680 differ from the display and are the form
  lab systems actually print ("Cerebral a Middle Vmax sys DOP").
* ``ConsumerName.csv`` -- 67,170 patient-facing names.
* ``COMPONENT`` from ``zhCN5LinguisticVariant.csv``, marked as a component-axis term
  rather than a name of the concept, because that is what it is.

The Chinese variant is the only major language in this release carrying no full
translation: measured across all 21 variant files, zhCN fills ``COMPONENT`` and
``RELATEDNAMES2`` for all 95,399 of its rows and ``LONG_COMMON_NAME`` /
``SHORTNAME`` / ``LinguisticVariantDisplayName`` for none. So there is no Chinese
concept name to import, and 血流速度.收缩期.最大值 is the *component* of
"Cerebral artery middle Peak systolic flow velocity US.doppler", not a synonym for it
-- promoting it to a plain designation would let a query for the component resolve to
a specific measurement. It is stored with ``use=COMPONENT`` so a caller can tell the
difference, and ``RELATEDNAMES2`` is skipped entirely: it is a retrieval-term dump
that in places contains a whole sentence of definition.

The other 20 languages are not imported. They are correct data, but this deployment
serves Chinese and English clinical text; 945,285 rows of Greek, Estonian and
Portuguese would be weight with no reader.
"""
import argparse
import asyncio
import csv
import json
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, "src")
import asyncpg  # noqa: E402

from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402

USE_SYSTEM = "http://terminology.hl7.org/CodeSystem/designation-usage"
# LOINC's own axis name, not a FHIR designation use. Recorded verbatim so the
# distinction between "another name for this concept" and "one axis of it" survives.
COMPONENT_USE = {"system": "urn:unicare:loinc:linguistic-variant", "code": "COMPONENT"}
DISPLAY_USE = {"system": USE_SYSTEM, "code": "display"}
CORE = "LoincTableCore/LoincTableCore.csv"
CONSUMER = "AccessoryFiles/ConsumerName/ConsumerName.csv"
CHINESE = "AccessoryFiles/LinguisticVariants/zhCN5LinguisticVariant.csv"


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as handle:
        yield from csv.DictReader(handle)


def collect(release):
    """code -> [designation], from the three sources named in the module docstring."""
    release = Path(release)
    designations, display = OrderedDict(), {}
    counts = {"shortname": 0, "consumer": 0, "chinese_component": 0,
              "skipped_same_as_display": 0}

    def add(code, value, language, use, source):
        value = (value or "").strip()
        if not value or value == display.get(code):
            if value:
                counts["skipped_same_as_display"] += 1
            return False
        entry = designations.setdefault(code, OrderedDict())
        if value in entry:
            return False
        entry[value] = {"language": language, "value": value, "use": use,
                        "extension": [{"url": "urn:unicare:designation:source",
                                       "valueString": source}]}
        return True

    for row in read_csv(release / CORE):
        code = (row.get("LOINC_NUM") or "").strip()
        if code:
            display[code] = (row.get("LONG_COMMON_NAME") or "").strip()
    for row in read_csv(release / CORE):
        code = (row.get("LOINC_NUM") or "").strip()
        if code and add(code, row.get("SHORTNAME"), "en", DISPLAY_USE, "SHORTNAME"):
            counts["shortname"] += 1
    for row in read_csv(release / CONSUMER):
        code = (row.get("LoincNumber") or "").strip()
        if code and add(code, row.get("ConsumerName"), "en", DISPLAY_USE, "ConsumerName"):
            counts["consumer"] += 1
    for row in read_csv(release / CHINESE):
        code = (row.get("LOINC_NUM") or "").strip()
        if code and add(code, row.get("COMPONENT"), "zh-CN", COMPONENT_USE,
                        "zhCN5LinguisticVariant:COMPONENT"):
            counts["chinese_component"] += 1
    return designations, counts


# Merge rather than replace: properties already carries component/class/shortName and
# the display must not move. Stored as a flat value array, the shape every other
# importer uses, so nothing reading designations needs to learn a second form.
MERGE = """
UPDATE terminology_concept c
SET properties = c.properties || jsonb_build_object('designation', merged.values)
FROM (
  SELECT c2.id, (SELECT jsonb_agg(DISTINCT v) FROM (
            SELECT jsonb_array_elements_text(
                     COALESCE(c2.properties->'designation','[]'::jsonb)) AS v
            UNION SELECT unnest($3::text[])
          ) u WHERE v <> COALESCE(c2.display,'')) AS values
  FROM terminology_concept c2
  WHERE c2.system='LOINC' AND c2.code=$1 AND c2.version=$2
) merged
WHERE c.id = merged.id AND merged.values IS NOT NULL
"""


async def run(args):
    designations, counts = collect(args.release)
    report = {"dry_run": args.dry_run, "codes_with_designations": len(designations),
              "designations": sum(len(v) for v in designations.values()),
              "by_source": counts}
    if not (args.env or args.dsn):
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=1800)
    try:
        versions = [r["version"] for r in await conn.fetch(
            "SELECT DISTINCT version FROM terminology_concept WHERE system='LOINC'")]
        report["loinc_versions"] = versions
        async with conn.transaction():
            updated = 0
            for version in versions:
                for code, entry in designations.items():
                    status = await conn.execute(MERGE, code, version, list(entry))
                    updated += int(status.split()[-1])
            report["concepts_updated"] = updated
            report["codes_not_in_database"] = len(designations) - updated if versions else 0
            await conn.execute(
                "INSERT INTO terminology_change(event_type,resource_type,canonical_url,"
                "version,status,actor,payload) VALUES($1,'CodeSystem','http://loinc.org',"
                "$2,'active',$3,$4::jsonb)",
                "loinc-designations-imported", ",".join(versions),
                "cli/loinc_designation_import.py", json.dumps(report, ensure_ascii=False))
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        report["designations_in_db_after"] = await conn.fetchval(
            "SELECT COALESCE(sum(jsonb_array_length(COALESCE(properties->'designation',"
            "'[]'::jsonb))),0) FROM terminology_concept WHERE system='LOINC'")
        await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", default=str(Path.home() / "git" / "data" / "Loinc_2.82"))
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(run(parser.parse_args()))
