"""Structural audit of the migrated draft ConceptMaps.

Reads the ConceptMap resources out of ``terminology_resource`` (the rows
``$translate`` actually serves) and, for every group, reports what the mapping
shape says about its semantics: how many distinct targets the sources collapse
onto, how many sources fan out to several targets, and which targets do not
resolve against ``terminology_concept``.

Target-concept resolution is deliberately system-scoped and version-agnostic:
an activation decision must not hinge on which CodeSystem edition happened to be
loaded, only on whether the target code exists at all.
"""
import argparse
import asyncio
import collections
import json
import sys


sys.path.insert(0, "src")
from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402
from unicare_terminology.cli.import_crosswalks import SYSTEMS  # noqa: E402

# ConceptMap groups carry system *URIs*; terminology_concept is keyed by the
# short system name the importers use. Invert the migrator's own table so the
# audit resolves target codes against the rows that actually exist.
URI_TO_SYSTEM = {uri: name for name, uri in SYSTEMS.items()}


def concept_system(uri):
    if uri in URI_TO_SYSTEM:
        return URI_TO_SYSTEM[uri]
    if uri and uri.startswith("urn:unicare:codesystem:"):
        return uri.removeprefix("urn:unicare:codesystem:")
    return uri


async def connect(args):
    return await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=30)


async def known_codes(conn, system, codes):
    """Codes of ``system`` present in terminology_concept, any version."""
    if not codes:
        return set()
    rows = await conn.fetch(
        "SELECT DISTINCT code FROM terminology_concept WHERE system=$1 AND code=ANY($2::text[])",
        system,
        sorted(codes),
    )
    return {r["code"] for r in rows}


async def audit_one(conn, row):
    resource = json.loads(row["resource"])
    report = {
        "canonical_url": row["canonical_url"],
        "version": row["version"],
        "status": row["status"],
        "groups": [],
        "targets": 0,
        "sources": 0,
        "missing_targets": 0,
        "multi_target_sources": 0,
    }
    for group in resource.get("group", []):
        source_system = group.get("source")
        target_system = group.get("target")
        pairs = [
            (element["code"], target["code"])
            for element in group.get("element", [])
            for target in element.get("target", [])
            if target.get("code") is not None
        ]
        per_source = collections.Counter(s for s, _ in pairs)
        target_codes = {t for _, t in pairs}
        present = await known_codes(conn, concept_system(target_system), target_codes)
        missing = target_codes - present
        source_codes = set(per_source)
        source_present = await known_codes(
            conn, concept_system(source_system), source_codes
        )
        entry = {
            "source_system": source_system,
            "target_system": target_system,
            "target_concept_system": concept_system(target_system),
            "source_version": group.get("sourceVersion"),
            "target_version": group.get("targetVersion"),
            "targets": len(pairs),
            "distinct_sources": len(source_codes),
            "distinct_targets": len(target_codes),
            "missing_target_codes": len(missing),
            "missing_target_rows": sum(1 for _, t in pairs if t in missing),
            "missing_source_codes": len(source_codes - source_present),
            "multi_target_sources": sum(1 for n in per_source.values() if n > 1),
            "max_targets_per_source": max(per_source.values(), default=0),
            "identity_rows": sum(
                1 for s, t in pairs if source_system == target_system and s == t
            ),
            "equivalences": dict(
                collections.Counter(
                    target.get("equivalence")
                    for element in group.get("element", [])
                    for target in element.get("target", [])
                )
            ),
            "top_targets": collections.Counter(t for _, t in pairs).most_common(5),
            "sample_missing": sorted(missing)[:10],
        }
        # A map whose whole source set collapses onto a handful of targets is a
        # classification, not an identity crosswalk; surface the ratio directly.
        entry["collapse_ratio"] = (
            round(len(target_codes) / len(source_codes), 6) if source_codes else None
        )
        report["groups"].append(entry)
        report["targets"] += entry["targets"]
        report["sources"] += entry["distinct_sources"]
        report["missing_targets"] += entry["missing_target_rows"]
        report["multi_target_sources"] += entry["multi_target_sources"]
    return report


async def run(args):
    conn = await connect(args)
    try:
        rows = await conn.fetch(
            "SELECT canonical_url,version,status,resource::text AS resource "
            "FROM terminology_resource WHERE resource_type='ConceptMap' ORDER BY canonical_url"
        )
        reports = [await audit_one(conn, row) for row in rows]
    finally:
        await conn.close()
    print(json.dumps(reports, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    asyncio.run(run(dsn_mod.require(parser, parser.parse_args())))
