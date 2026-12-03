"""Database FHIR reads. Unsupported compositions fail without partial results."""
import json
import os
import re
from datetime import datetime, timezone
from .fhir import operation_outcome

class TerminologyError(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def document(value):
    return json.loads(value) if isinstance(value, str) else value


def database_enabled():
    return bool(os.environ.get('DATABASE_URL') or os.environ.get('POSTGRES_HOST') or os.environ.get('NODE2_IP'))


def connection_options():
    if os.environ.get('DATABASE_URL'):
        return {'dsn': os.environ['DATABASE_URL']}
    host = os.environ.get('TERMINOLOGY_POSTGRES_HOST') or os.environ.get('POSTGRES_HOST') or os.environ.get('NODE2_IP', 'localhost')
    if host == '${NODE2_IP}':
        host = os.environ.get('NODE2_IP', 'localhost')
    return {'host': host, 'port': int(os.environ.get('TERMINOLOGY_POSTGRES_PORT') or os.environ.get('POSTGRES_PORT', '5432')),
            'user': os.environ.get('TERMINOLOGY_POSTGRES_USER') or os.environ.get('POSTGRES_USER', 'unicare'),
            'password': os.environ.get('TERMINOLOGY_POSTGRES_PASSWORD') or os.environ.get('POSTGRES_PASSWORD', ''),
            'database': os.environ.get('TERMINOLOGY_POSTGRES_DB') or os.environ.get('POSTGRES_DB_TERMINOLOGY', 'unicare_terminology')}


class DatabaseFHIR:
    def __init__(self, connection):
        self.connection = connection

    async def list_resources(self, kind, url=None, version=None, status=None):
        """List canonical resources from the authoritative resource table."""
        rows = await self.connection.fetch(
            '''SELECT resource FROM terminology_resource
               WHERE resource_type=$1
                 AND ($2::text IS NULL OR canonical_url=$2)
                 AND ($3::text IS NULL OR version=$3)
                 AND ($4::text IS NULL OR status=$4)
               ORDER BY canonical_url, version''', kind, url, version, status)
        return [document(row['resource']) for row in rows]

    async def resource(self, kind, url, version=None):
        rows = await self.connection.fetch(
            '''SELECT resource FROM terminology_resource WHERE resource_type=$1
               AND canonical_url=$2 AND ($3::text IS NULL OR version=$3)
               AND ($3::text IS NOT NULL OR status='active')''', kind, url, version)
        if not rows:
            raise TerminologyError(f'{kind} not found: {url}', 404)
        if len(rows) != 1:
            raise TerminologyError('Multiple active versions; specify a version', 409)
        return document(rows[0]['resource'])

    CN_CODESYSTEM_PREFIX = 'urn:unicare:codesystem:'

    async def lookup(self, system, code, version=None):
        # Keyed by the URL a client reads off the published CodeSystem; the concept rows
        # are keyed by system name. umls_codesystem_import.SYSTEMS and
        # import_crosswalks.SYSTEMS are the canonical URL list -- these must agree with
        # it, or a code that is in the database answers 404 under the only URL it is
        # published at. MESH was keyed here as .../research/umls/mesh, which no importer
        # ever writes, and ICD_10 had no entry at all: all 355,278 MeSH and 12,318 WHO
        # ICD-10 concepts were unreachable by URL.
        aliases = {'http://snomed.info/sct': 'SNOMED_CT', 'http://loinc.org': 'LOINC',
                   'http://www.nlm.nih.gov/research/umls/rxnorm': 'RXNORM',
                   'http://www.whocc.no/atc': 'ATC',
                   'http://id.nlm.nih.gov/mesh': 'MESH',
                   'http://hl7.org/fhir/sid/icd-10': 'ICD_10',
                   # Accepted on read only: earlier builds keyed MeSH this way, so a
                   # client that copied it keeps working.
                   'http://www.nlm.nih.gov/research/umls/mesh': 'MESH'}
        stored = aliases.get(system, system)
        # build_cn_codesystems.py publishes the derived systems under this URL, so it is
        # what a client reads off the CodeSystem; terminology_concept keys them by name.
        if stored.startswith(self.CN_CODESYSTEM_PREFIX):
            stored = stored[len(self.CN_CODESYSTEM_PREFIX):]
        # Ambiguity is a property of the code, not of the system. DRUG_CODE_CN holds two
        # disjoint code axes -- Z (中成药, from the crosswalks) and X (西药, from the NHSA
        # registry) -- and a code exists in exactly one of them, so refusing every lookup
        # because the system has two versions rejects requests that are not ambiguous.
        # A code that really is in several versions still gets the 409.
        versions = await self.connection.fetch(
            'SELECT DISTINCT version FROM terminology_concept WHERE system=$1 AND code=$2 AND ($3::text IS NULL OR version=$3)', stored, code, version)
        if len(versions) > 1:
            raise TerminologyError('Multiple concept versions; specify a version', 409)
        if not versions:
            # Distinguish an unknown system from a known system that lacks the code.
            known = await self.connection.fetchval(
                'SELECT 1 FROM terminology_concept WHERE system=$1 AND ($2::text IS NULL OR version=$2) LIMIT 1', stored, version)
            raise TerminologyError('Code not found' if known else 'CodeSystem version not found', 404)
        row = await self.connection.fetchrow(
            'SELECT display,version,properties FROM terminology_concept WHERE system=$1 AND code=$2 AND version=$3',
            stored, code, versions[0]['version'])
        if not row:
            raise TerminologyError('Code not found', 404)
        parameter = [
            {'name': 'name', 'valueString': system},
            {'name': 'version', 'valueString': row['version']},
            {'name': 'display', 'valueString': row['display'] or code}]
        # The importers store designations as a flat array of values; a synonym that is
        # in the database but absent from $lookup is a synonym no caller can resolve by.
        properties = row['properties']
        if isinstance(properties, str):
            properties = json.loads(properties or '{}')
        for value in (properties or {}).get('designation') or []:
            if value and value != row['display']:
                parameter.append({'name': 'designation', 'part': [
                    {'name': 'value', 'valueString': value}]})
        return {'resourceType': 'Parameters', 'parameter': parameter}

    async def members(self, resource, seen=()):
        identity = (resource['url'], resource.get('version'))
        if identity in seen:
            raise TerminologyError('Circular ValueSet reference')
        compose = resource.get('compose')
        if not compose or not compose.get('include'):
            raise TerminologyError('ValueSet has no supported compose definition')
        if compose.get('lockedDate'):
            raise TerminologyError('lockedDate composition is not yet supported')
        async def clause(part):
            if part.get('filter') and ('concept' in part or part.get('valueSet')):
                raise TerminologyError('Filters combined with concepts or references are not supported')
            for filt in part.get('filter', []):
                if not filt.get('property') or not filt.get('op') or filt.get('value') is None:
                    raise TerminologyError('ValueSet filter requires property, op and value')
            refs = part.get('valueSet', [])
            if refs and (part.get('system') or len(refs) != 1):
                raise TerminologyError('Intersecting ValueSet clauses are not yet supported')
            if refs:
                url, sep, ver = refs[0].partition('|')
                return await self.members(await self.resource('ValueSet', url, ver if sep else None), seen + (identity,))
            system = part.get('system')
            if not system:
                raise TerminologyError('Missing system in ValueSet clause')
            if 'concept' in part:
                return {(system, c['code']): {'system': system, 'code': c['code'],
                        **({'display': c['display']} if c.get('display') else {}),
                        **({'version': part['version']} if part.get('version') else {}),
                        **({'properties': {'status': 'inactive'}} if c.get('inactive') else {})}
                        for c in part['concept']}
            stored = system
            result = {}
            hierarchies = {}
            try:
                cs = await self.resource('CodeSystem', system, part.get('version'))
            except TerminologyError as missing:
                aliases = {'http://snomed.info/sct': 'SNOMED_CT', 'http://loinc.org': 'LOINC'}
                stored = aliases.get(system)
                if not stored or missing.status != 404:
                    raise missing
                versions = await self.connection.fetch(
                    'SELECT DISTINCT version FROM terminology_concept WHERE system=$1 '
                    'AND ($2::text IS NULL OR version=$2)', stored, part.get('version'))
                if not versions:
                    raise missing
                if len(versions) != 1:
                    raise TerminologyError('Multiple concept versions; specify a version', 409)
                version = versions[0]['version']
                hierarchy_codes = None
                if any(f['op'] in {'is-a', 'descendent-of'} for f in part.get('filter', [])):
                    available = await self.connection.fetchval(
                        'SELECT 1 FROM terminology_relationship r '
                        'JOIN terminology_concept c ON c.id=r.source_id '
                        'JOIN terminology_concept p ON p.id=r.target_id '
                        "WHERE r.relationship='is_a' AND c.system=$1 AND c.version=$2 "
                        'AND p.system=$1 AND p.version=$2 LIMIT 1', stored, version)
                    if not available:
                        raise TerminologyError('Imported CodeSystem hierarchy is unavailable')
                    for filt in part['filter']:
                        if filt['op'] not in {'is-a', 'descendent-of'}:
                            continue
                        if filt['property'] != 'concept':
                            raise TerminologyError(f"{filt['op']} requires the concept property")
                        rows = await self.connection.fetch(
                            'WITH RECURSIVE descendants(code) AS ('
                            ' SELECT $3 UNION SELECT c.code FROM terminology_concept c '
                            ' JOIN terminology_relationship r ON r.source_id=c.id '
                            ' JOIN terminology_concept p ON p.id=r.target_id '
                            ' JOIN descendants d ON p.code=d.code '
                            " WHERE r.relationship='is_a' AND p.system=$1 AND p.version=$2 AND c.system=$1 AND c.version=$2) "
                            ' SELECT code FROM descendants', stored, version, filt['value'])
                        codes = {filt['value']} | {r['code'] for r in rows}
                        if filt['op'] == 'descendent-of':
                            codes.discard(filt['value'])
                        hierarchies[(filt['op'], filt['value'])] = codes
                        hierarchy_codes = codes if hierarchy_codes is None else hierarchy_codes & codes
                after = None
                hierarchy_page = 0
                ordered_codes = sorted(hierarchy_codes) if hierarchy_codes is not None else None
                while True:
                    if ordered_codes is not None:
                        page = ordered_codes[hierarchy_page:hierarchy_page + 2000]
                        if not page:
                            break
                        hierarchy_page += len(page)
                        rows = await self.connection.fetch(
                            'SELECT c.code,c.display,c.version,c.status,c.properties '
                            'FROM unnest($3::text[]) AS selected(code) '
                            'JOIN terminology_concept c ON c.code=selected.code '
                            'WHERE c.system=$1 AND c.version=$2', stored, version, page)
                    else:
                        rows = await self.connection.fetch(
                            'SELECT code,display,version,status,properties FROM terminology_concept '
                            'WHERE system=$1 AND version=$2 AND ($3::text IS NULL OR code>$3) '
                            'ORDER BY code LIMIT 2000', stored, version, after)
                    if not rows:
                        if ordered_codes is None:
                            break
                        continue
                    for row in rows:
                        result[(system, row['code'])] = {
                            'system': system, 'code': row['code'],
                            **({'display': row['display']} if row['display'] else {}),
                            'version': row['version'],
                            'properties': {**(document(row['properties']) or {}), 'status': row['status']}}
                    after = rows[-1]['code']
                if not result and hierarchy_codes is None:
                    raise missing
                cs = {'content': 'complete', 'version': version}
            if cs.get('content') != 'complete':
                raise TerminologyError('Cannot expand an incomplete CodeSystem')
            def walk(concepts):
                for c in concepts:
                    properties = {}
                    for p in c.get('property', []):
                        if p.get('code'):
                            values = [v for k, v in p.items() if k.startswith('value')]
                            properties.setdefault(p['code'], []).extend(values)
                    result[(system, c['code'])] = {'system': system, 'code': c['code'],
                        **({'display': c['display']} if c.get('display') else {}),
                        **({'version': cs['version']} if cs.get('version') else {}),
                        **({'properties': properties} if properties else {})}
                    walk(c.get('concept', []))
            walk(cs.get('concept', []))
            for filt in part.get('filter', []):
                prop, op, value = filt.get('property'), filt.get('op'), filt.get('value')
                if not prop or not op or value is None:
                    raise TerminologyError('ValueSet filter requires property, op and value')
                if op not in {'=', 'in', 'regex', 'is-a', 'descendent-of', 'exists', 'not-in'}:
                    raise TerminologyError(f'Unsupported ValueSet filter operation: {op}')
                if op in {'is-a', 'descendent-of'}:
                    if prop != 'concept':
                        raise TerminologyError(f'{op} requires the concept property')
                    if (op, value) in hierarchies:
                        result = {k: v for k, v in result.items() if k[1] in hierarchies[(op, value)]}
                        continue
                    roots = {value}
                    rows = await self.connection.fetch(
                        'WITH RECURSIVE descendants(code) AS ('
                        ' SELECT $3 UNION SELECT c.code FROM terminology_concept c '
                        ' JOIN terminology_relationship r ON r.source_id=c.id '
                        ' JOIN terminology_concept p ON p.id=r.target_id '
                        ' JOIN descendants d ON p.code=d.code '
                        " WHERE r.relationship='is_a' AND p.system=$1 AND p.version=$2 AND c.system=$1 AND c.version=$2) "
                        ' SELECT code FROM descendants', stored, cs.get('version'), value)
                    roots.update(r['code'] for r in rows)
                    if op == 'descendent-of':
                        roots.discard(value)
                    result = {k: v for k, v in result.items() if k[1] in roots}
                    continue
                if stored != system:
                    names = {'COMPONENT': 'component', 'PROPERTY': 'property',
                             'TIME_ASPCT': 'timeAspect', 'SYSTEM': 'system',
                             'SCALE_TYP': 'scale', 'METHOD_TYP': 'method',
                             'CLASS': 'class', 'STATUS': 'status'} if stored == 'LOINC' else {}
                    prop = names.get(prop, prop)
                    if prop not in {'code', 'display', 'status'} | set(names.values()):
                        raise TerminologyError(f'Unsupported imported CodeSystem filter property: {prop}')
                if op == 'exists':
                    if str(value).lower() not in {'true', 'false'}:
                        raise TerminologyError('exists requires true or false')
                    wants_value = str(value).lower() == 'true'
                    result = {k: v for k, v in result.items()
                              if (prop in (v.get('properties') or {}) or prop in v) == wants_value}
                    continue
                allowed = set(str(value).split(',')) if op == 'in' else None
                excluded = set(str(value).split(',')) if op == 'not-in' else None
                try:
                    pattern = re.compile(str(value)) if op == 'regex' else None
                except re.error as exc:
                    raise TerminologyError('Invalid ValueSet filter regex') from exc
                def property_values(item):
                    props = item.get('properties') or {}
                    raw = props.get(prop, item.get(prop)) if isinstance(props, dict) else item.get(prop)
                    values = raw if isinstance(raw, list) else ([] if raw is None else [raw])
                    return [str(x).lower() if isinstance(x, bool) else str(x) for x in values]
                result = {k: v for k, v in result.items()
                          if (bool(property_values(v)) and all(x not in excluded for x in property_values(v))
                              if op == 'not-in' else any((x in allowed if op == 'in' else
                                  x == str(value) if op == '=' else bool(pattern.search(x)))
                                 for x in property_values(v)))}
            return result
        members = {}
        for part in compose['include']:
            incoming = await clause(part)
            for key, value in incoming.items():
                if key in members:
                    previous = members[key]
                    previous_version, incoming_version = previous.get('version'), value.get('version')
                    if previous_version and incoming_version and previous_version != incoming_version:
                        raise TerminologyError('Conflicting system versions in composition')
                    # An omitted version is not evidence of a different release.
                    # Keep the versioned witness when the same member is also
                    # included explicitly without version metadata.
                    if previous_version and not incoming_version:
                        continue
                members[key] = value
        for part in compose.get('exclude', []):
            for key, value in (await clause(part)).items():
                if key in members and value.get('version') and value.get('version') != members[key].get('version'):
                    raise TerminologyError('Version-specific exclusion requires evaluation')
                members.pop(key, None)
        # FHIR lifecycle composition excludes inactive concepts unless the
        # compose.inactive flag explicitly opts them in. Imported concepts carry
        # their lifecycle status in properties.status.
        if not compose.get('inactive', False):
            members = {key: value for key, value in members.items()
                       if str((value.get('properties') or {}).get('status', '')).lower()
                       not in {'inactive', 'retired'}}
        for item in members.values():
            item.pop('properties', None)
        return members

    async def translate(self, system, code, url=None, map_version=None,
                        source_version=None, target_system=None, reverse=False,
                        source=None, target=None):
        if reverse or source or target:
            raise TerminologyError('Reverse and ValueSet-scoped translation are not yet supported')
        if not url:
            raise TerminologyError('An explicit ConceptMap URL is required', 400)
        resource = await self.resource('ConceptMap', url, map_version)
        allowed = {'relatedto', 'equivalent', 'equal', 'wider', 'subsumes',
                   'narrower', 'specializes', 'inexact', 'unmatched', 'disjoint'}
        matches = []
        success = False
        for group in resource.get('group', []):
            if group.get('source') != system:
                continue
            if target_system and group.get('target') != target_system:
                continue
            if source_version and not group.get('sourceVersion'):
                raise TerminologyError('ConceptMap does not specify the requested source version')
            if source_version and group['sourceVersion'] != source_version:
                continue
            if not source_version and group.get('sourceVersion'):
                raise TerminologyError('Source version is required for this ConceptMap')
            if group.get('unmapped'):
                raise TerminologyError('ConceptMap unmapped rules are not yet supported')
            for element in group.get('element', []):
                if element.get('code') != code:
                    continue
                for mapping in element.get('target', []):
                    if mapping.get('dependsOn') or mapping.get('product'):
                        raise TerminologyError('Conditional mappings are not yet supported')
                    equivalence = mapping.get('equivalence')
                    if equivalence not in allowed:
                        raise TerminologyError('Unsupported ConceptMap equivalence')
                    parts = [{'name': 'equivalence', 'valueCode': equivalence},
                             {'name': 'source', 'valueUri': resource['url']}]
                    if mapping.get('code'):
                        if not group.get('target'):
                            raise TerminologyError('Mapping target system is missing')
                        coding = {'system': group['target'], 'code': mapping['code']}
                        if group.get('targetVersion'):
                            coding['version'] = group['targetVersion']
                        if mapping.get('display'):
                            coding['display'] = mapping['display']
                        parts.append({'name': 'concept', 'valueCoding': coding})
                    elif equivalence not in {'unmatched', 'disjoint'}:
                        raise TerminologyError('Mapping target code is missing')
                    matches.append({'name': 'match', 'part': parts})
                    success = success or equivalence not in {'unmatched', 'disjoint'}
        return {'resourceType': 'Parameters', 'parameter': [
            {'name': 'result', 'valueBoolean': success}, *matches]}

    async def validate(self, system, code, url, valueset_version=None, system_version=None, display=None):
        if not url:
            raise TerminologyError('ValueSet URL is required', 400)
        resource = await self.resource('ValueSet', url, valueset_version)
        members = await self.members(resource)
        member = members.get((system, code))
        valid = member is not None
        message = None if valid else 'Code is not in the ValueSet'
        if valid and system_version:
            if member.get('version'):
                valid = member['version'] == system_version
                if not valid:
                    message = 'CodeSystem version does not match ValueSet membership'
            else:
                # An unversioned explicit member does not prove membership in a supplied version.
                raise TerminologyError('Cannot verify systemVersion for an unversioned member')
        if display is not None:
            raise TerminologyError('Display validation is not yet supported')
        parameters = [{'name': 'result', 'valueBoolean': valid}]
        if message:
            parameters.append({'name': 'message', 'valueString': message})
        if member and member.get('display'):
            parameters.append({'name': 'display', 'valueString': member['display']})
        return {'resourceType': 'Parameters', 'parameter': parameters}

    async def expand(self, url, version=None, offset=0, count=100):
        if not url:
            raise TerminologyError('ValueSet URL is required', 400)
        resource = await self.resource('ValueSet', url, version)
        members = await self.members(resource)
        values = [members[key] for key in sorted(members)]
        return {'resourceType': 'ValueSet', 'url': url, 'status': resource['status'],
                **({'version': resource['version']} if resource.get('version') else {}),
                'expansion': {'timestamp': datetime.now(timezone.utc).isoformat(),
                              'total': len(values), 'offset': offset,
                              'contains': values[offset:offset + count]}}

async def database_operation(operation, *args):
    import os
    import asyncpg
    from fastapi.responses import JSONResponse
    conn = await asyncpg.connect(**connection_options())
    try:
        async with conn.transaction(isolation='repeatable_read', readonly=True):
            return await getattr(DatabaseFHIR(conn), operation)(*args)
    except TerminologyError as exc:
        return JSONResponse(operation_outcome({400: 'invalid', 404: 'not-found', 409: 'conflict'}.get(exc.status, 'not-supported'), str(exc)), status_code=exc.status)
    finally:
        await conn.close()
