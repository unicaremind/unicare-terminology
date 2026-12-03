"""Import active SNOMED snapshot is-a edges, completing missing endpoints.

Defaults to a read-only audit. --apply inserts missing concepts and edges in one
transaction; existing concept names/properties and other releases are preserved.
"""
import argparse
import asyncio
import csv
import hashlib
import json
from pathlib import Path

from unicare_terminology.cli import dsn
from unicare_terminology.importers.snomed import (
    load_active_concept_ids, parse_snomed_relationships, release_files,
)

SYSTEM = 'SNOMED_CT'
FSN = '900000000000003001'


def missing_names(description_path, missing):
    names = {}
    with description_path.open(encoding='utf-8', newline='') as handle:
        for row in csv.DictReader(handle, delimiter='	'):
            if (row['active'] == '1' and row['typeId'] == FSN
                    and row['conceptId'] in missing):
                code, term = row['conceptId'], row['term'].strip()
                if code in names and names[code] != term:
                    raise ValueError(f'Ambiguous active FSN for {code}')
                if term:
                    names[code] = term
    if missing - names.keys():
        raise ValueError(f'Missing active FSNs: {len(missing - names.keys())}')
    return names


async def run(args):
    release = Path(args.release)
    files = release_files(release)
    if any(not p.stem.endswith('_' + args.version) for p in files):
        raise ValueError('Version must match the snapshot filenames')
    active = load_active_concept_ids(release)
    if not active:
        raise ValueError('Empty active concept snapshot')
    hashes = {}
    for path in files:
        with path.open('rb') as handle:
            hashes[path.name] = hashlib.file_digest(handle, 'sha256').hexdigest()
    conn = await dsn.connect(dsn=args.dsn, env_path=args.env)
    report = {'version': args.version, 'apply': args.apply,
              'release': release.name, 'sha256': hashes, 'active_concepts': len(active)}
    try:
        async with conn.transaction(isolation='repeatable_read'):
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('snomed-hierarchy-import'))")
            stored = {r['code'] for r in await conn.fetch(
                'SELECT code FROM terminology_concept WHERE system=$1 AND version=$2',
                SYSTEM, args.version)}
            if not stored:
                raise ValueError('Import the concept release before its hierarchy')
            missing = active - stored
            names = missing_names(files[1], missing)
            report.update(stored_concepts=len(stored), missing_active_concepts=len(missing),
                          stored_outside_active_snapshot=len(stored - active))
            provenance = json.dumps({'source': 'ops/import_snomed_hierarchy.py',
                                     'release': release.name, 'version': args.version,
                                     'sha256': hashes})
            await conn.execute('CREATE TEMP TABLE snomed_edges(source text, target text) ON COMMIT DROP')
            await conn.copy_records_to_table(
                'snomed_edges', columns=['source', 'target'],
                records=((r['source'], r['target']) for r in parse_snomed_relationships(
                    release, rel_types={'116680003': 'is_a'}, concept_ids=active)))
            report['snapshot_edges'] = await conn.fetchval('SELECT count(*) FROM snomed_edges')
            if not report['snapshot_edges']:
                raise ValueError('Empty active hierarchy snapshot')
            if args.apply:
                await conn.executemany(
                    'INSERT INTO terminology_concept(system,code,version,display,status,properties) '
                    "VALUES($1,$2,$3,$4,'active',$5::jsonb) ON CONFLICT(system,code,version) DO NOTHING",
                    [(SYSTEM, code, args.version, term, json.dumps({
                        'fsn': term, 'snomed_ct': code, 'code_system': SYSTEM,
                        'source': 'ops/import_snomed_hierarchy.py', 'release': release.name,
                        'purpose': 'complete-active-terminology-hierarchy'}))
                     for code, term in names.items()])
            unresolved = await conn.fetchval(
                'SELECT count(*) FROM snomed_edges e WHERE NOT EXISTS('
                'SELECT 1 FROM terminology_concept c WHERE c.system=$1 AND c.version=$2 AND c.code=e.source) '
                'OR NOT EXISTS(SELECT 1 FROM terminology_concept c '
                'WHERE c.system=$1 AND c.version=$2 AND c.code=e.target)', SYSTEM, args.version)
            report['unresolved_edges'] = unresolved
            if args.apply:
                if unresolved:
                    raise ValueError(f'Unresolved hierarchy endpoints: {unresolved}')
                inserted = await conn.execute(
                    'INSERT INTO terminology_relationship(source_id,target_id,relationship,properties) '
                    "SELECT DISTINCT c.id,p.id,'is_a',$3::jsonb FROM snomed_edges e "
                    'JOIN terminology_concept c ON c.code=e.source AND c.system=$1 AND c.version=$2 '
                    'JOIN terminology_concept p ON p.code=e.target AND p.system=$1 AND p.version=$2 '
                    'ON CONFLICT DO NOTHING', SYSTEM, args.version, provenance)
                report['inserted_edges'] = int(inserted.split()[-1])
                absent = await conn.fetchval(
                    'SELECT count(*) FROM snomed_edges e '
                    'JOIN terminology_concept c ON c.code=e.source AND c.system=$1 AND c.version=$2 '
                    'JOIN terminology_concept p ON p.code=e.target AND p.system=$1 AND p.version=$2 '
                    'WHERE NOT EXISTS(SELECT 1 FROM terminology_relationship r '
                    "WHERE r.source_id=c.id AND r.target_id=p.id AND r.relationship='is_a')",
                    SYSTEM, args.version)
                if absent:
                    raise ValueError(f'Hierarchy verification failed: {absent} absent edges')
                report['verified_missing_edges'] = absent
                await conn.execute(
                    'INSERT INTO terminology_change(event_type,resource_type,canonical_url,'
                    'version,status,actor,payload) VALUES($1,$2,$3,$4,$5,$6,$7::jsonb)',
                    'snomed-hierarchy-imported', 'CodeSystem', 'http://snomed.info/sct',
                    args.version, 'active', 'ops/import_snomed_hierarchy.py', json.dumps(report))
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        await conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--apply', action='store_true')
    dsn.add_arguments(parser)
    asyncio.run(run(dsn.require(parser, parser.parse_args())))
