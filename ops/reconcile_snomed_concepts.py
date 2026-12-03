"""Reconcile terminology_concept against the SNOMED release's admissible set.

``import_terms`` writes whatever ``parse_snomed_concepts`` yields, so the database
holds the admissible set *as the rules stood at import time*. The rules in
``importers/snomed.py`` are measured against the release and have been tightened
since, which leaves drift in both directions. Measured on this release: 383,874
concepts are admissible today and 383,855 are stored, so 19 are missing -- a
contiguous block of spinal range-of-motion findings (298430001 ...) that pass every
rule and carry no term collision.

19 rows is small, but the gap matters out of proportion to its size: a relation whose
endpoint is absent cannot move to ``terminology_relationship`` at all, because that
table's foreign key needs both concept ids. So these show up as permanently pending
ontology relations, indistinguishable from ones blocked by genuinely absent data.

Reconciling rather than re-importing: a full import rewrites 383,855 rows to change
19. This applies the current predicate to the current release and writes only the
difference, in both directions -- rows the rules now reject are reported, not deleted,
since a stored concept may be referenced by a mapping or a relation.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, "src")
import asyncpg  # noqa: E402

from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402
from unicare_terminology.importers.snomed import (  # noqa: E402
    is_admissible_alias, is_admissible_concept, load_active_concept_ids,
    strip_semantic_tag, terminology_dir,
)

SYSTEM = "SNOMED_CT"
FSN = "900000000000003001"
SYNONYM = "900000000000013009"
INSERT = ("INSERT INTO terminology_concept(system,code,version,display,status,properties) "
          "VALUES($1,$2,$3,$4,'active',$5::jsonb) ON CONFLICT(system,code,version) "
          "DO UPDATE SET display=EXCLUDED.display, properties=EXCLUDED.properties")


def description_file(release):
    directory = terminology_dir(Path(release))
    matches = sorted(directory.glob("sct2_Description_Snapshot-en_*.txt"))
    if not matches:
        raise FileNotFoundError(f"no English description snapshot under {directory}")
    return matches[0]


def admissible_concepts(release):
    """code -> (display, semantic_tag, fsn, aliases) for everything admissible now."""
    active = load_active_concept_ids(release)
    names, synonyms = {}, {}
    with open(description_file(release), encoding="utf-8") as handle:
        next(handle)
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 8 or parts[2] != "1":
                continue
            concept, type_id, term = parts[4], parts[6], parts[7].strip()
            if not term or concept not in active:
                continue
            if type_id == FSN:
                names[concept] = term
            elif type_id == SYNONYM and is_admissible_alias(term):
                synonyms.setdefault(concept, []).append(term)
    out = {}
    for concept, fsn in names.items():
        term, tag = strip_semantic_tag(fsn)
        if not is_admissible_concept(term, tag):
            continue
        seen = {term.lower()}
        aliases = []
        for synonym in synonyms.get(concept, ()):
            if synonym.lower() not in seen:
                seen.add(synonym.lower())
                aliases.append(synonym)
        out[concept] = (term, tag, fsn, aliases)
    return out


async def run(args):
    admissible = admissible_concepts(args.release)
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=900)
    report = {"dry_run": args.dry_run, "admissible_now": len(admissible)}
    try:
        versions = [r["version"] for r in await conn.fetch(
            "SELECT DISTINCT version FROM terminology_concept WHERE system=$1", SYSTEM)]
        if len(versions) != 1:
            raise SystemExit(f"expected one stored {SYSTEM} version, found {versions}")
        version = versions[0]
        stored = {r["code"] for r in await conn.fetch(
            "SELECT code FROM terminology_concept WHERE system=$1 AND version=$2",
            SYSTEM, version)}
        missing = sorted(set(admissible) - stored)
        # Not deleted: a stored concept may be the endpoint of a relation or mapping,
        # and dropping it would break that reference to satisfy a retrieval rule.
        no_longer = sorted(stored - set(admissible))
        report.update({"version": version, "stored_before": len(stored),
                       "missing": len(missing),
                       "stored_but_no_longer_admissible": len(no_longer),
                       "no_longer_admissible_sample": no_longer[:10],
                       "inserted": []})
        async with conn.transaction():
            for code in missing:
                term, tag, fsn, aliases = admissible[code]
                await conn.execute(INSERT, SYSTEM, code, version, term, json.dumps(
                    {"aliases": aliases, "semantic_tag": tag, "fsn": fsn, "label": term,
                     "code_system": SYSTEM, "snomed_ct": code,
                     "source": "ops/reconcile_snomed_concepts.py"}, ensure_ascii=False))
                report["inserted"].append({"code": code, "display": term, "tag": tag})
            if missing:
                await conn.execute(
                    "INSERT INTO terminology_change(event_type,resource_type,canonical_url,"
                    "version,status,actor,payload) VALUES($1,'CodeSystem',$2,$3,'active',"
                    "$4,$5::jsonb)",
                    "snomed-concepts-reconciled", "http://snomed.info/sct", version,
                    "ops/reconcile_snomed_concepts.py",
                    json.dumps({k: report[k] for k in
                                ("admissible_now", "stored_before", "missing",
                                 "stored_but_no_longer_admissible")}, ensure_ascii=False))
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        report["stored_after"] = await conn.fetchval(
            "SELECT count(*) FROM terminology_concept WHERE system=$1", SYSTEM)
        await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


DEFAULT = (Path.home() / "git" / "data"
           / "SnomedCT_ManagedServiceUS_PRODUCTION_US1000124_20260301T120000Z")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", default=str(DEFAULT))
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(run(dsn_mod.require(parser, parser.parse_args())))
