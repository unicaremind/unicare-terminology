"""Move intra-system ontology relations out of terminology_mapping.

``pg_store.import_relations`` wrote 973,056 SNOMED CT and RxNorm relations into
``terminology_mapping`` with ``equivalence='related'``. Two things were wrong:

* ``related`` is not a FHIR R4 ConceptMap equivalence at all — the code is
  ``relatedto``, and ``pg_fhir.translate`` rejects anything outside that value set.
* More fundamentally these are not mappings. Source and target are the SAME system
  (SNOMED_CT -> SNOMED_CT, RXNORM -> RXNORM) and the real content is the relation
  type in ``properties->>'relationship'``: ``is_a``, ``has_ingredient``,
  ``has_dose_form`` and 14 others. ``terminology_relationship`` is the table for
  that, and the three other importers already use it.

So the fix is not to rewrite the equivalence string but to move the rows to the
right table, where no equivalence has to be invented. ``terminology_relationship``
references ``terminology_concept(id)``, so rows whose endpoints were never imported
cannot move; they are reported and left in place rather than deleted, since dropping
them would destroy the only record that the relation exists.

Endpoints are resolved at a *shared* concept version. RXNORM holds two versions (the
native ``20260601`` release and the UMLS subset), so a join on system+code alone
matches both and fans one relation out into cross-version edges that exist nowhere
else in ``terminology_relationship``. The version on the mapping row is not the key
either: the rxnorm relations are tagged ``20260601`` but their endpoints only ever
co-exist in the UMLS subset, because they reference RXCUIs the native importer never
loaded. The resolved version is recorded on each edge so that divergence stays visible.
"""
import argparse
import asyncio
import json
import sys

import asyncpg

sys.path.insert(0, "src")
from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402

# Only the intra-system imports this script is about; a genuine cross-system
# ConceptMap row in this table must not be touched.
MAP_URLS = ["urn:unicare:import:snomed", "urn:unicare:import:rxnorm"]

# Endpoint pairs that resolve at a single shared concept version. DISTINCT ON keeps one
# candidate per mapping row, preferring the version the mapping itself declares.
RESOLVED = """
SELECT DISTINCT ON (m.id) m.id AS mapping_id, s.id AS source_id, t.id AS target_id,
       COALESCE(m.properties->>'relationship','related') AS relationship,
       m.map_url, m.version, s.version AS resolved_version
FROM terminology_mapping m
JOIN terminology_concept s ON s.system=m.source_system AND s.code=m.source_code
JOIN terminology_concept t ON t.system=m.target_system AND t.code=m.target_code
                          AND t.version=s.version
WHERE m.map_url = $1 AND m.source_system = m.target_system
ORDER BY m.id, (s.version = m.version) DESC, s.version DESC
"""

MOVE = f"""
WITH resolved AS ({RESOLVED})
INSERT INTO terminology_relationship(source_id,target_id,relationship,properties)
SELECT source_id, target_id, relationship,
       jsonb_build_object('source', map_url, 'version', version,
                          'resolved_concept_version', resolved_version,
                          'migrated_from','terminology_mapping')
FROM resolved
ON CONFLICT DO NOTHING
"""

# Must use the same predicate as MOVE, or rows that did not resolve would be deleted
# without ever being inserted. A conflicting insert still means the edge is present,
# so dropping the mapping row is correct in that case too.
DELETE_MOVED = f"""
WITH resolved AS ({RESOLVED})
DELETE FROM terminology_mapping m USING resolved r WHERE m.id = r.mapping_id
"""

# Rows left behind have no concept version where both endpoints are present, so the
# foreign key to terminology_concept cannot be satisfied. Deleting them would destroy
# the only record that the relation exists, so the illegal equivalence string is
# corrected to the real R4 code and the row is flagged; a re-run moves it once the
# concepts land. Keyed on map_url rather than the old equivalence value so that
# re-runs stay idempotent.
LEGALIZE = """
UPDATE terminology_mapping
SET equivalence='relatedto',
    properties = properties || jsonb_build_object(
        'pending_relationship_migration', true,
        'blocked_by', 'no concept version where both endpoints are present')
WHERE map_url = $1 AND source_system = target_system
"""


async def run(args):
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=600)
    report = {"dry_run": args.dry_run, "before": {}, "moved": [], "after": {}}
    try:
        report["before"] = {
            "terminology_mapping": await conn.fetchval("SELECT count(*) FROM terminology_mapping"),
            "terminology_relationship": await conn.fetchval(
                "SELECT count(*) FROM terminology_relationship"),
            "illegal_equivalence": await conn.fetchval(
                "SELECT count(*) FROM terminology_mapping WHERE equivalence NOT IN "
                "('relatedto','equivalent','equal','wider','subsumes','narrower',"
                "'specializes','inexact','unmatched','disjoint')"),
        }
        async with conn.transaction():
            for map_url in MAP_URLS:
                total = await conn.fetchval(
                    "SELECT count(*) FROM terminology_mapping WHERE map_url=$1 "
                    "AND source_system=target_system", map_url)
                movable = await conn.fetchval(
                    "SELECT count(*) FROM terminology_mapping m WHERE m.map_url=$1 "
                    "AND m.source_system=m.target_system "
                    "AND EXISTS(SELECT 1 FROM terminology_concept s "
                    "JOIN terminology_concept t ON t.system=m.target_system "
                    "AND t.code=m.target_code AND t.version=s.version "
                    "WHERE s.system=m.source_system AND s.code=m.source_code)", map_url)
                by_version = await conn.fetch(
                    f"SELECT resolved_version, count(*) n FROM ({RESOLVED}) r "
                    "GROUP BY 1 ORDER BY 2 DESC", map_url)
                entry = {"map_url": map_url, "rows": total, "movable": movable,
                         "unresolved_endpoints": total - movable,
                         "resolved_versions": {r["resolved_version"]: r["n"] for r in by_version}}
                if not args.dry_run:
                    await conn.execute(MOVE, map_url)
                    deleted = await conn.execute(DELETE_MOVED, map_url)
                    entry["deleted_from_mapping"] = int(deleted.split()[-1])
                    legalized = await conn.execute(LEGALIZE, map_url)
                    entry["legalized_equivalence"] = int(legalized.split()[-1])
                    await conn.execute(
                        "INSERT INTO terminology_change(event_type,resource_type,canonical_url,"
                        "version,status,actor,payload) VALUES($1,'ConceptMap',$2,$3,$4,$5,$6::jsonb)",
                        "ontology-relations-removed-from-mappings", map_url, "n/a", "n/a",
                        "ops/migrate_ontology_relations.py",
                        json.dumps(entry, ensure_ascii=False))
                report["moved"].append(entry)
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        if not conn.is_closed():
            report["after"] = {
                "terminology_mapping": await conn.fetchval("SELECT count(*) FROM terminology_mapping"),
                "terminology_relationship": await conn.fetchval(
                    "SELECT count(*) FROM terminology_relationship"),
                "illegal_equivalence": await conn.fetchval(
                    "SELECT count(*) FROM terminology_mapping WHERE equivalence NOT IN "
                    "('relatedto','equivalent','equal','wider','subsumes','narrower',"
                    "'specializes','inexact','unmatched','disjoint')"),
            }
            await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(run(dsn_mod.require(parser, parser.parse_args())))
