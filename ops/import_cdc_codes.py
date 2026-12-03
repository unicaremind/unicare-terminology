"""Import a hash-pinned full CDC CVX/MVX XML snapshot; audit unless --apply.

Versions identify downloaded bytes, not an invented CDC release. All historical
codes and original CDC status labels are retained. Existing systems are refused.
"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from unicare_terminology.cli import dsn


def parse_snapshot(path, kind, digest, expected_count):
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('Snapshot SHA-256 mismatch')
    if kind not in {'cvx', 'mvx'}:
        raise ValueError('Unsupported CDC code list')
    root = ET.fromstring(data)
    if root.tag != kind.upper() + 'Codes' or any(x.tag != kind.upper() + 'Info' for x in root):
        raise ValueError('Unexpected XML schema')
    if expected_count <= 0 or len(root) != expected_count:
        raise ValueError('Snapshot record count mismatch')
    code_field, display_field = ('CVXCode', 'ShortDescription') if kind == 'cvx' else ('MVX_CODE', 'ManufacturerName')
    statuses = {'Active', 'Inactive', 'Non-US', 'Never Active'} if kind == 'cvx' else {'Active', 'Inactive'}
    concepts, seen, dates, counts = [], set(), [], Counter()
    for row in root:
        fields = {child.tag: (child.text or '').strip() for child in row}
        if len(fields) != len(row):
            raise ValueError('Duplicate XML field')
        code, display = fields.get(code_field), fields.get(display_field)
        status = fields.get('Status')
        if not code or not display or code in seen or status not in statuses:
            raise ValueError('Missing, duplicate or invalid CDC record')
        updated = datetime.strptime(fields['LastUpdated'], '%m/%d/%Y').date().isoformat()
        seen.add(code); dates.append(updated); counts[status] += 1
        concept = {'code': code, 'display': display, 'property': [
            {'code': 'cdc-status', 'valueString': status},
            {'code': 'last-updated', 'valueString': updated},
            {'code': 'cdc-notes', 'valueString': fields.get('Notes', '')}]}
        if fields.get('FullVaccinename'):
            concept['definition'] = fields['FullVaccinename']
        # Non-US describes market availability; do not infer inactive from it.
        if status in {'Active', 'Inactive', 'Never Active'}:
            concept['property'].append({'code': 'inactive', 'valueBoolean': status != 'Active'})
        concepts.append(concept)
    source = 'https://www2a.cdc.gov/vaccines/iis/iisstandards/XML2.asp?rpt=' + kind
    version = 'sha256-' + digest
    resource = {'resourceType': 'CodeSystem', 'url': 'http://hl7.org/fhir/sid/' + kind,
                'version': version, 'name': 'CDC_' + kind.upper(), 'status': 'active',
                'content': 'complete', 'count': len(concepts), 'caseSensitive': True,
                'description': 'Local FHIR representation of the complete CDC XML snapshot, including historical codes. Version identifies source bytes, not a CDC release.',
                'property': [{'code': 'cdc-status', 'type': 'string'},
                             {'code': 'last-updated', 'type': 'string'},
                             {'code': 'cdc-notes', 'type': 'string'},
                             {'code': 'inactive', 'type': 'boolean', 'uri': 'http://hl7.org/fhir/concept-properties#inactive'}],
                'concept': concepts}
    report = {'source': source, 'sha256': digest, 'url': resource['url'], 'version': version,
              'records': len(concepts), 'source_status_counts': dict(counts),
              'max_record_updated': max(dates)}
    return resource, report


async def run(args):
    resource, report = parse_snapshot(args.xml, args.kind, args.sha256, args.expected_count)
    report['apply'] = args.apply
    conn = await dsn.connect(dsn=args.dsn, env_path=args.env)
    try:
        async with conn.transaction(isolation='serializable'):
            url, version = resource['url'], resource['version']
            if await conn.fetchval("SELECT 1 FROM terminology_resource WHERE resource_type='CodeSystem' AND canonical_url=$1 LIMIT 1", url):
                raise ValueError('CodeSystem already exists; refusing replacement')
            if await conn.fetchval('SELECT 1 FROM terminology_concept WHERE system=$1 LIMIT 1', url):
                raise ValueError('Concepts already exist; refusing mixed source data')
            if args.apply:
                await conn.execute("INSERT INTO terminology_resource(resource_type,canonical_url,version,status,resource,published_at) VALUES('CodeSystem',$1,$2,'active',$3::jsonb,now())", url, version, json.dumps(resource))
                rows = []
                for c in resource['concept']:
                    status = next(p['valueString'] for p in c['property'] if p['code'] == 'cdc-status')
                    rows.append((url, c['code'], version, c['display'], status.lower().replace(' ', '-'), json.dumps({'concept': c, 'source': report['source'], 'sha256': args.sha256})))
                await conn.executemany('INSERT INTO terminology_concept(system,code,version,display,status,properties) VALUES($1,$2,$3,$4,$5,$6::jsonb)', rows)
                count = await conn.fetchval('SELECT count(*) FROM terminology_concept WHERE system=$1 AND version=$2', url, version)
                if count != report['records']:
                    raise ValueError('Stored coverage mismatch')
                await conn.execute("INSERT INTO terminology_change(event_type,resource_type,canonical_url,version,status,actor,payload) VALUES('cdc-snapshot-imported','CodeSystem',$1,$2,'active','ops/import_cdc_codes.py',$3::jsonb)", url, version, json.dumps(report))
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        await conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--xml', required=True)
    parser.add_argument('--kind', choices=['cvx', 'mvx'], required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--expected-count', type=int, required=True)
    parser.add_argument('--apply', action='store_true')
    dsn.add_arguments(parser)
    asyncio.run(run(dsn.require(parser, parser.parse_args())))
