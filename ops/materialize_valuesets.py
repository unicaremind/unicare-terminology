"""Materialize only ValueSets fully evaluated by the service's shared evaluator.

Unsupported compositions are reported, never published as partial membership.
"""
import argparse
import asyncio
import json
from collections import Counter

from unicare_terminology.cli import dsn
from unicare_terminology.pg_fhir import DatabaseFHIR, TerminologyError, document


class ReportingFHIR(DatabaseFHIR):
    async def resource(self, kind, url, version=None):
        try:
            return await super().resource(kind, url, version)
        except TerminologyError as exc:
            releases = await self.connection.fetch(
                "SELECT version,status,resource->>'content' AS content "
                'FROM terminology_resource WHERE resource_type=$1 AND canonical_url=$2 '
                'ORDER BY version', kind, url)
            category = ('ambiguous_release' if exc.status == 409 else
                        'missing_resource' if not releases else
                        'requested_version_missing' if version is not None else
                        'no_active_release')
            exc.resource_context = {'category': category, 'resource_type': kind,
                                    'url': url, 'requested_version': version,
                                    'available_releases': [dict(r) for r in releases]}
            raise


async def run(args):
    conn = await dsn.connect(dsn=args.dsn, env_path=args.env)
    report = {"materialized": 0, "members": 0, "unsupported": []}
    try:
        async with conn.transaction(isolation="repeatable_read"):
            service = ReportingFHIR(conn)
            rows = await conn.fetch("SELECT canonical_url,version,resource FROM terminology_resource WHERE resource_type='ValueSet'")
            for row in rows:
                resource = document(row['resource'])
                try:
                    members = await service.members(resource)
                except TerminologyError as exc:
                    report['unsupported'].append({'url': row['canonical_url'], 'version': row['version'], 'reason': str(exc),
                        **({'dependency': exc.resource_context} if hasattr(exc, 'resource_context') else {})})
                    continue
                await conn.execute('DELETE FROM terminology_valueset_member WHERE valueset_url=$1 AND valueset_version=$2', row['canonical_url'], row['version'])
                records = [(row['canonical_url'], row['version'], m['system'], m['code'], m.get('display'), json.dumps({'source': 'shared-compose-evaluator', 'version': m.get('version')})) for m in members.values()]
                await conn.executemany('INSERT INTO terminology_valueset_member(valueset_url,valueset_version,system,code,concept_display,properties) VALUES($1,$2,$3,$4,$5,$6::jsonb)', records)
                report['materialized'] += 1
                report['members'] += len(records)
        reasons = Counter(item['reason'] for item in report['unsupported'])
        comparison = sum('/comparison/' in item['url'] for item in report['unsupported'])
        formal = len(report['unsupported']) - comparison
        external = Counter()
        blockers = Counter()
        for item in report['unsupported']:
            if '/comparison/' in item['url']:
                continue
            reason = item['reason']
            dependency = item.get('dependency')
            category = dependency['category'] if dependency else reason
            blockers[category] += 1
            if dependency and category != 'missing_resource':
                continue
            if reason.startswith('CodeSystem not found: '):
                external[reason.removeprefix('CodeSystem not found: ')] += 1
            elif reason.startswith('ValueSet not found: '):
                external[reason.removeprefix('ValueSet not found: ')] += 1
        report['summary'] = {
            'total_valuesets': len(rows),
            'formal_valuesets': len(rows) - sum('/comparison/' in row['canonical_url'] for row in rows),
            'formal_materialized': (len(rows) - sum('/comparison/' in row['canonical_url'] for row in rows)) - formal,
            'unsupported_total': len(report['unsupported']),
            'unsupported_comparison': comparison,
            'unsupported_formal': formal,
            'unsupported_by_reason': dict(reasons.most_common()),
            'formal_external_dependencies': dict(external.most_common()),
            'formal_blockers_by_type': dict(blockers.most_common()),
        }
        print(json.dumps(report, ensure_ascii=False))
    finally:
        await conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    dsn.add_arguments(parser)
    asyncio.run(run(dsn.require(parser, parser.parse_args())))
