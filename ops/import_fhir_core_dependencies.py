"""Import explicitly selected, missing, active/complete CodeSystems from a pinned package.

Existing resources are never replaced. The default is a read-only audit; --apply
inserts resources, concepts, hierarchy and provenance in one transaction.
"""
import argparse
import asyncio
import hashlib
import json
import tarfile
from pathlib import Path

from unicare_terminology.cli import dsn
from unicare_terminology.cli.import_fhir import flatten_concepts

PACKAGE_SOURCES = {
    ('hl7.fhir.r4.core', '4.0.1'): 'https://packages.fhir.org/hl7.fhir.r4.core/4.0.1',
    ('hl7.fhir.r5.core', '5.0.0'): 'https://packages.fhir.org/hl7.fhir.r5.core/5.0.0',
    ('ihe.formatcode.fhir.r4', '1.6.0'): 'https://profiles.ihe.net/fhir/ihe.formatcode.fhir/package.r4.tgz',
}

def selected_resources(path, digest, urls):
    with Path(path).open('rb') as handle:
        actual = hashlib.file_digest(handle, 'sha256').hexdigest()
    if actual != digest:
        raise ValueError('Package SHA-256 mismatch')
    selected = {}
    with tarfile.open(path) as archive:
        package = json.load(archive.extractfile('package/package.json'))
        if (package.get('name'), package.get('version')) not in PACKAGE_SOURCES:
            raise ValueError('Expected supported FHIR package identity')
        for member in archive:
            if not member.isfile() or not member.name.startswith('package/CodeSystem-') or not member.name.endswith('.json'):
                continue
            resource = json.load(archive.extractfile(member))
            url = resource.get('url')
            if url not in urls:
                continue
            if (resource.get('resourceType') != 'CodeSystem' or resource.get('status') != 'active'
                    or resource.get('content') != 'complete' or not resource.get('version')):
                raise ValueError(f'Not an active complete versioned CodeSystem: {url}')
            if url in selected:
                raise ValueError(f'Ambiguous package resource: {url}')
            concepts = list(flatten_concepts(resource.get('concept')))
            codes = {row[0] for row in concepts}
            if not codes or len(codes) != len(concepts):
                raise ValueError(f'Empty or duplicate concept codes: {url}')
            if resource.get('count') is not None and resource['count'] != len(codes):
                raise ValueError(f'CodeSystem count mismatch: {url}')
            selected[url] = (resource, member.name, concepts)
    if set(urls) != selected.keys():
        raise ValueError(f'Requested canonical URLs absent: {sorted(set(urls) - selected.keys())}')
    return package, selected


async def run(args):
    package, selected = selected_resources(args.package, args.sha256, args.url)
    report = {'package': package['name'], 'package_version': package['version'],
              'license': package.get('license'), 'sha256': args.sha256,
              'source': PACKAGE_SOURCES[(package['name'], package['version'])],
              'apply': args.apply, 'resources': []}
    conn = await dsn.connect(dsn=args.dsn, env_path=args.env)
    try:
        async with conn.transaction(isolation='serializable'):
            for url, (resource, member, concepts) in selected.items():
                existing = await conn.fetch(
                    "SELECT version,resource FROM terminology_resource WHERE resource_type='CodeSystem' AND canonical_url=$1", url)
                if existing:
                    raise ValueError(f'Resource already exists; refusing replacement or another active version: {url}')
                version = resource['version']
                entry = {'url': url, 'version': version, 'member': member, 'concepts': len(concepts)}
                report['resources'].append(entry)
                if not args.apply:
                    continue
                await conn.execute(
                    'INSERT INTO terminology_resource(resource_type,canonical_url,version,status,resource,published_at) '
                    "VALUES('CodeSystem',$1,$2,'active',$3::jsonb,now())", url, version, json.dumps(resource))
                await conn.executemany(
                    'INSERT INTO terminology_concept(system,code,version,display,status,properties) '
                    "VALUES($1,$2,$3,$4,'active',$5::jsonb) ON CONFLICT(system,code,version) DO NOTHING",
                    [(url, code, version, display, json.dumps({'url': url, 'resource_type': 'CodeSystem', 'concept': concept}))
                     for code, display, concept, parent in concepts])
                for code, display, concept, parent in concepts:
                    if parent:
                        await conn.execute(
                            'INSERT INTO terminology_relationship(source_id,target_id,relationship,properties) '
                            "SELECT c.id,p.id,'is_a',$5::jsonb FROM terminology_concept c "
                            'JOIN terminology_concept p ON p.system=$1 AND p.version=$2 AND p.code=$3 '
                            'WHERE c.system=$1 AND c.version=$2 AND c.code=$4 ON CONFLICT DO NOTHING',
                            url, version, parent, code, json.dumps({'source': report['source'], 'sha256': args.sha256}))
                stored = {r['code'] for r in await conn.fetch(
                    'SELECT code FROM terminology_concept WHERE system=$1 AND version=$2', url, version)}
                if stored != {row[0] for row in concepts}:
                    raise ValueError(f'Imported concept coverage mismatch: {url}')
                await conn.execute(
                    'INSERT INTO terminology_change(event_type,resource_type,canonical_url,version,status,actor,payload) '
                    "VALUES('fhir-core-dependency-imported','CodeSystem',$1,$2,'active',$3,$4::jsonb)",
                    url, version, 'ops/import_fhir_core_dependencies.py',
                    json.dumps({**entry, 'package': report['package'], 'package_version': report['package_version'],
                                'source': report['source'], 'sha256': args.sha256}))
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        await conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--url', action='append', required=True)
    parser.add_argument('--apply', action='store_true')
    dsn.add_arguments(parser)
    asyncio.run(run(dsn.require(parser, parser.parse_args())))
