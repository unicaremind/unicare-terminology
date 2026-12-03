import asyncio
import json
import pytest
from unicare_terminology.pg_fhir import DatabaseFHIR, TerminologyError

class Store(DatabaseFHIR):
    def __init__(self, resources): self.resources = resources
    async def resource(self, kind, url, version=None): return self.resources[url]

def test_explicit_exclusion_and_reference():
    a = {'url':'a','compose':{'include':[{'system':'s','concept':[{'code':'1'},{'code':'2'}]}], 'exclude':[{'system':'s','concept':[{'code':'2'}]}]}}
    b = {'url':'b','compose':{'include':[{'valueSet':['a']}]}}
    result = asyncio.run(Store({'a':a}).members(b))
    assert list(result) == [('s','1')]

def test_cycle_fails():
    a={'url':'a','compose':{'include':[{'valueSet':['a']}]}}
    with pytest.raises(TerminologyError, match='Circular'):
        asyncio.run(Store({'a':a}).members(a))

@pytest.mark.parametrize('reverse', [False, True])
def test_union_unversioned_duplicate_keeps_versioned_witness(reverse):
    parts = [
        {'system': 's', 'concept': [{'code': 'a', 'display': 'Unversioned'}]},
        {'system': 's'},
    ]
    if reverse:
        parts.reverse()
    cs = {'url': 's', 'version': 'v1', 'content': 'complete',
          'concept': [{'code': 'a', 'display': 'Versioned'}, {'code': 'b'}]}
    result = asyncio.run(Store({'s': cs}).members({'url': 'a', 'compose': {'include': parts}}))
    assert result[('s', 'a')] == {'system': 's', 'code': 'a', 'display': 'Versioned', 'version': 'v1'}
    assert set(result) == {('s', 'a'), ('s', 'b')}

def test_union_referenced_unversioned_member_can_overlap_complete_system():
    nested = {'url': 'nested', 'compose': {'include': [{'system': 's', 'concept': [{'code': 'a'}]}]}}
    cs = {'url': 's', 'version': 'v1', 'content': 'complete', 'concept': [{'code': 'a'}]}
    outer = {'url': 'outer', 'compose': {'include': [{'valueSet': ['nested']}, {'system': 's'}]}}
    result = asyncio.run(Store({'s': cs, 'nested': nested}).members(outer))
    assert result[('s', 'a')]['version'] == 'v1'

@pytest.mark.parametrize('versions', [('v1', 'v2'), ('v1', None, 'v2'), (None, 'v1', 'v2')])
def test_union_distinct_explicit_versions_still_fail(versions):
    parts = [{'system': 's', 'concept': [{'code': 'a'}],
              **({'version': v} if v else {})} for v in versions]
    with pytest.raises(TerminologyError, match='Conflicting system versions'):
        asyncio.run(Store({}).members({'url': 'a', 'compose': {'include': parts}}))

def test_filter_does_not_return_partial_result():
    a={'url':'a','compose':{'include':[{'system':'s','concept':[{'code':'1'}]}, {'system':'s','filter':[{'op':'is-a','value':'2'}]}]}}
    with pytest.raises(TerminologyError, match='requires property'):
        asyncio.run(Store({}).members(a))

def test_filter_equals_uses_code_system_properties():
    a={'url':'a','compose':{'include':[{'system':'s','filter':[{'property':'status','op':'=','value':'active'}]}]}}
    service=Store({'a':a, 's': {'resourceType':'CodeSystem','url':'s','content':'complete','version':'1',
        'concept':[{'code':'1','property':[{'code':'status','valueCode':'active'}]},
                   {'code':'2','property':[{'code':'status','valueCode':'retired'}]}]}})
    assert list(asyncio.run(service.members(a))) == [('s','1')]

@pytest.mark.parametrize('op,value,expected', [
    ('exists','true', {'1','2'}), ('exists','false', {'3'}),
    ('=','false', {'1'}), ('not-in','true', {'1'}),
])
def test_filter_preserves_boolean_and_repeated_properties(op, value, expected):
    a = {'url':'a','compose':{'include':[{'system':'s','filter':[
        {'property':'flag','op':op,'value':value}]}]}}
    cs = {'url':'s','content':'complete','concept':[
        {'code':'1','property':[{'code':'flag','valueBoolean':False}]},
        {'code':'2','property':[{'code':'flag','valueBoolean':False},
                              {'code':'flag','valueBoolean':True}]}, {'code':'3'}]}
    result = asyncio.run(Store({'s':cs}).members(a))
    if op == '=':
        expected = {'1','2'}
    assert {code for _, code in result} == expected

def test_filter_is_a_uses_relationships():
    class Conn:
        async def fetch(self, sql, *args):
            return [{'code': 'child'}]
    a={'url':'a','compose':{'include':[{'system':'s','filter':[{'property':'concept','op':'is-a','value':'root'}]}]}}
    service=Store({'a':a, 's': {'resourceType':'CodeSystem','url':'s','content':'complete','version':'1',
        'concept':[{'code':'root'},{'code':'child'}]}})
    service.connection=Conn()
    assert set(asyncio.run(service.members(a))) == {('s','root'), ('s','child')}

def test_filter_descendent_of_excludes_root():
    class Conn:
        async def fetch(self, sql, *args):
            return [{'code': 'root'}, {'code': 'child'}]
    a = {'url': 'a', 'compose': {'include': [{'system': 's', 'filter': [
        {'property': 'concept', 'op': 'descendent-of', 'value': 'root'}]}]}}
    service = Store({'s': {'url': 's', 'content': 'complete', 'version': '1',
                            'concept': [{'code': 'root'}, {'code': 'child'}]}})
    service.connection = Conn()
    assert set(asyncio.run(service.members(a))) == {('s', 'child')}

class ImportedConnection:
    async def fetchval(self, sql, *args):
        return 1

    def __init__(self, versions=('v1',), resource_rows=()):
        self.versions = versions
        self.resource_rows = resource_rows
        self.calls = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        if 'terminology_resource' in sql:
            return self.resource_rows
        if 'SELECT DISTINCT version' in sql:
            return [{'version': v} for v in self.versions if args[1] is None or args[1] == v]
        if 'WITH RECURSIVE' in sql:
            assert args[:2] == ('SNOMED_CT', 'v1')
            return [{'code': 'child'}]
        return [{'code': code, 'display': code.title(), 'version': args[1],
                 'status': 'active', 'properties': json.dumps({'class': klass})}
                for code, klass in [('child', 'B'), ('root', 'A')]
                if (code in args[2] if 'unnest' in sql else args[2] is None or code > args[2])]

def imported_valueset(system='http://loinc.org', **clause):
    return {'url': 'a', 'status': 'active', 'compose': {'include': [{'system': system, **clause}]}}

def test_imported_whole_system_preserves_version_display_and_uri():
    result = asyncio.run(DatabaseFHIR(ImportedConnection()).members(imported_valueset()))
    assert result[('http://loinc.org', 'root')] == {
        'system': 'http://loinc.org', 'code': 'root', 'display': 'Root', 'version': 'v1'}

def test_imported_filter_is_applied_before_returning_members():
    result = asyncio.run(DatabaseFHIR(ImportedConnection()).members(imported_valueset(
        filter=[{'property': 'CLASS', 'op': '=', 'value': 'A'}])))
    assert set(result) == {('http://loinc.org', 'root')}

@pytest.mark.parametrize('op,expected', [('is-a', {'root', 'child'}), ('descendent-of', {'child'})])
def test_imported_hierarchy_uses_stored_system(op, expected):
    result = asyncio.run(DatabaseFHIR(ImportedConnection()).members(imported_valueset(
        'http://snomed.info/sct', filter=[{'property': 'concept', 'op': op, 'value': 'root'}])))
    assert {code for _, code in result} == expected

def test_imported_ambiguous_and_missing_versions_fail():
    service = DatabaseFHIR(ImportedConnection(('v1', 'v2')))
    with pytest.raises(TerminologyError, match='Multiple concept versions'):
        asyncio.run(service.members(imported_valueset()))
    with pytest.raises(TerminologyError, match='not found'):
        asyncio.run(service.members(imported_valueset(version='missing')))
    assert len(asyncio.run(service.members(imported_valueset(version='v2')))) == 2

def test_imported_alias_preserves_resource_conflicts():
    conn = ImportedConnection(resource_rows=[{}, {}])
    with pytest.raises(TerminologyError, match='Multiple active versions'):
        asyncio.run(DatabaseFHIR(conn).members(imported_valueset()))
    assert len(conn.calls) == 1

def test_imported_missing_hierarchy_cannot_publish_root_only():
    class NoHierarchy(ImportedConnection):
        async def fetchval(self, sql, *args):
            return None
    with pytest.raises(TerminologyError, match='hierarchy is unavailable'):
        asyncio.run(DatabaseFHIR(NoHierarchy()).members(imported_valueset(
            'http://snomed.info/sct', filter=[{'property': 'concept', 'op': 'is-a', 'value': 'root'}])))

def test_imported_hierarchy_restricts_database_reads_to_subtree():
    conn = ImportedConnection()
    asyncio.run(DatabaseFHIR(conn).members(imported_valueset(
        'http://snomed.info/sct', filter=[{'property': 'concept', 'op': 'descendent-of', 'value': 'root'}])))
    reads = [(sql, args) for sql, args in conn.calls if 'unnest' in sql]
    assert reads and all(set(args[2]) == {'child'} for _, args in reads)
    assert sum('WITH RECURSIVE' in sql for sql, _ in conn.calls) == 1

def test_imported_leaf_descendants_are_empty_not_missing_system():
    class LeafConnection(ImportedConnection):
        async def fetch(self, sql, *args):
            if 'WITH RECURSIVE' in sql:
                return [{'code': 'root'}]
            return await super().fetch(sql, *args)
    assert asyncio.run(DatabaseFHIR(LeafConnection()).members(imported_valueset(
        'http://snomed.info/sct', filter=[{'property': 'concept', 'op': 'descendent-of', 'value': 'root'}]))) == {}

@pytest.mark.parametrize('prop,op', [('CLASS', 'unsupported'), ('unknown', '=')])
def test_imported_unsupported_filter_fails(prop, op):
    with pytest.raises(TerminologyError, match='Unsupported'):
        asyncio.run(DatabaseFHIR(ImportedConnection()).members(imported_valueset(
            filter=[{'property': prop, 'op': op, 'value': 'A'}])))

def test_pagination_total():
    a={'url':'a','status':'active','version':'1','compose':{'include':[{'system':'s','concept':[{'code':'2'},{'code':'1'}]}]}}
    result=asyncio.run(Store({'a':a}).expand('a',offset=1,count=1))
    assert result['expansion']['total']==2
    assert result['expansion']['contains']==[{'system':'s','code':'2'}]

def test_validate_excluded_and_version():
    a={'url':'a','compose':{'include':[{'system':'s','version':'v1','concept':[{'code':'1'},{'code':'2'}]}], 'exclude':[{'system':'s','concept':[{'code':'2'}]}]}}
    service=Store({'a':a})
    for code, version, expected in [('1','v1',True),('1','v2',False),('2',None,False),('missing',None,False)]:
        result=asyncio.run(service.validate('s',code,'a',system_version=version))
        assert result['parameter'][0]['valueBoolean'] is expected

def test_pg_environment_routes(monkeypatch):
    from fastapi.testclient import TestClient
    from unicare_terminology import api
    from unicare_terminology.pg_fhir import connection_options
    monkeypatch.delenv('DATABASE_URL',raising=False)
    monkeypatch.setenv('POSTGRES_HOST','${NODE2_IP}')
    monkeypatch.setenv('NODE2_IP','localhost')
    monkeypatch.setenv('POSTGRES_PASSWORD','p@:/?#')
    monkeypatch.setenv('POSTGRES_DB_MAIN','unicare_main')
    monkeypatch.delenv('POSTGRES_DB_TERMINOLOGY',raising=False)
    options=connection_options()
    assert options['database']=='unicare_terminology'
    assert options['host']=='localhost'
    assert options['password']=='p@:/?#'
    calls=[]
    async def operation(name,*args):
        calls.append((name,args))
        return {'resourceType':'Parameters'}
    monkeypatch.setattr(api,'database_operation',operation)
    client=TestClient(api.app)
    for path, params in [('/CodeSystem/$lookup',{'system':'s','code':'c'}),
                         ('/ValueSet/$expand',{'url':'v'}),
                         ('/ValueSet/$validate-code',{'system':'s','code':'c','url':'v','valueSetVersion':'1','systemVersion':'2'})]:
        assert client.get(path,params=params).status_code==200
    assert [c[0] for c in calls]==['lookup','expand','validate']
    assert calls[-1][1]==('s','c','v','1','2',None)

def map_store(targets, **group_options):
    return Store({'map': {'resourceType':'ConceptMap','url':'map','version':'1','group':[
        {'source':'s','target':'t','element':[{'code':'a','target':targets}], **group_options}]}})

def test_translate_preserves_equivalence_and_versions():
    service=map_store([{'code':'b','equivalence':'narrower'}],sourceVersion='src1',targetVersion='dst1')
    result=asyncio.run(service.translate('s','a','map',source_version='src1'))
    assert result['parameter'][0]['valueBoolean'] is True
    assert result['parameter'][1]['part'][0]['valueCode']=='narrower'
    assert result['parameter'][1]['part'][2]['valueCoding']['version']=='dst1'
    with pytest.raises(TerminologyError,match='Source version'):
        asyncio.run(service.translate('s','a','map'))

def test_translate_negative_and_conditional():
    for equivalence in ['unmatched','disjoint']:
        service=map_store([{'code':'b','equivalence':equivalence}])
        assert asyncio.run(service.translate('s','a','map'))['parameter'][0]['valueBoolean'] is False
    service=map_store([{'code':'b','equivalence':'equal','dependsOn':[{'property':'context'}]}])
    with pytest.raises(TerminologyError,match='Conditional'):
        asyncio.run(service.translate('s','a','map'))
    with pytest.raises(TerminologyError,match='explicit ConceptMap'):
        asyncio.run(service.translate('s','a'))
    assert asyncio.run(service.translate('s','missing','map'))['parameter'][0]['valueBoolean'] is False


class LookupConnection:
    """Minimal asyncpg stand-in: concept rows keyed by (system, code, version)."""
    def __init__(self, rows): self.rows = rows
    async def fetch(self, sql, *args):
        system, code, version = args[0], args[1], args[2] if len(args) > 2 else None
        return [{'version': v} for v in sorted(
            {r['version'] for r in self.rows if r['system'] == system
             and r['code'] == code and (version is None or r['version'] == version)})]
    async def fetchval(self, sql, *args):
        version = args[1] if len(args) > 1 else None
        return next((1 for r in self.rows if r['system'] == args[0]
                     and (version is None or r['version'] == version)), None)
    async def fetchrow(self, sql, *args):
        for r in self.rows:
            if (r['system'], r['code'], r['version']) == tuple(args): return r
        return None


def concept(system, code, display, designation=None, version='1'):
    return {'system': system, 'code': code, 'display': display, 'version': version,
            'properties': json.dumps({'designation': designation or []})}


def lookup_service(*rows):
    return DatabaseFHIR(LookupConnection(list(rows)))


def designations(result):
    return [p['part'][0]['valueString'] for p in result['parameter']
            if p['name'] == 'designation']


def test_lookup_returns_stored_designations():
    """110,000+ designations were in the database and none were reachable."""
    service = lookup_service(concept('ATC', 'A02BC01', 'Omeprazol',
                                     ['Omeprazole', 'omeprazole', '奥美拉唑']))
    result = asyncio.run(service.lookup('http://www.whocc.no/atc', 'A02BC01'))
    assert designations(result) == ['Omeprazole', 'omeprazole', '奥美拉唑']
    assert result['parameter'][2]['valueString'] == 'Omeprazol'


def test_lookup_does_not_repeat_the_display_as_a_designation():
    service = lookup_service(concept('ATC', 'X', 'paclitaxel', ['paclitaxel', '紫杉醇']))
    assert designations(asyncio.run(
        service.lookup('http://www.whocc.no/atc', 'X'))) == ['紫杉醇']


def test_lookup_accepts_the_url_the_cn_codesystems_declare():
    """build_cn_codesystems.py publishes urn:unicare:codesystem:<name>."""
    service = lookup_service(concept('ICD_10_CN', 'Q32.401', '先天性支气管畸形',
                                     ['支气管的其他先天性畸形']))
    for system in ('ICD_10_CN', 'urn:unicare:codesystem:ICD_10_CN'):
        result = asyncio.run(service.lookup(system, 'Q32.401'))
        assert designations(result) == ['支气管的其他先天性畸形']


def test_lookup_resolves_every_url_an_importer_publishes():
    """A concept must be reachable by the URL its own CodeSystem declares.

    MESH was keyed as .../research/umls/mesh, which no importer writes, and ICD_10 had
    no entry -- so 355,278 MeSH and 12,318 WHO ICD-10 concepts answered 404 under the
    only URL they are published at, while sitting in the table.
    """
    from unicare_terminology.cli import import_crosswalks, umls_codesystem_import
    published = {}
    for table in (umls_codesystem_import.SYSTEMS, import_crosswalks.SYSTEMS):
        for key, value in table.items():
            # umls SYSTEMS: sab -> (name, url, title); crosswalks SYSTEMS: name -> url
            name, url = (value[0], value[1]) if isinstance(value, tuple) else (key, value)
            if url.startswith("http"):
                published[url] = name
    assert 'http://id.nlm.nih.gov/mesh' in published, "expected the MeSH URL in the tables"
    for url, name in sorted(published.items()):
        service = lookup_service(concept(name, 'ZZZ', 'a display', ['a synonym']))
        result = asyncio.run(service.lookup(url, 'ZZZ'))
        assert designations(result) == ['a synonym'], f"{url} did not resolve to {name}"


def test_the_previous_mesh_url_is_still_accepted():
    """Clients that copied the old URL keep working; it is read-only compatibility."""
    service = lookup_service(concept('MESH', 'D000079', 'Acetaldehyde', ['Ethanal']))
    for url in ('http://id.nlm.nih.gov/mesh',
                'http://www.nlm.nih.gov/research/umls/mesh'):
        assert designations(asyncio.run(service.lookup(url, 'D000079'))) == ['Ethanal']


def test_lookup_without_designations_is_unchanged():
    service = lookup_service(concept('ATC', 'L01CD', 'Taxane'))
    result = asyncio.run(service.lookup('http://www.whocc.no/atc', 'L01CD'))
    assert [p['name'] for p in result['parameter']] == ['name', 'version', 'display']


def test_ambiguous_version_still_refuses_to_guess():
    service = lookup_service(concept('ATC', 'A', 'a', version='2026'),
                             concept('ATC', 'A', 'a', version='umls'))
    with pytest.raises(TerminologyError):
        asyncio.run(service.lookup('http://www.whocc.no/atc', 'A'))


def test_disjoint_code_axes_in_one_system_are_not_ambiguous():
    """DRUG_CODE_CN holds Z (中成药) and X (西药) under two versions; a code is in one."""
    service = lookup_service(
        concept('DRUG_CODE_CN', 'ZA01AAB0352', '表实感冒颗粒', version='crosswalks'),
        concept('DRUG_CODE_CN', 'XJ01MAA099A', '盐酸安妥沙星片', ['安妥沙星'], version='registry'))
    result = asyncio.run(service.lookup('DRUG_CODE_CN', 'XJ01MAA099A'))
    assert result['parameter'][1]['valueString'] == 'registry'
    assert designations(result) == ['安妥沙星']
    assert asyncio.run(service.lookup('DRUG_CODE_CN', 'ZA01AAB0352')
                       )['parameter'][1]['valueString'] == 'crosswalks'


def test_a_missing_code_is_404_not_a_missing_codesystem():
    service = lookup_service(concept('ATC', 'A', 'a'))
    with pytest.raises(TerminologyError) as caught:
        asyncio.run(service.lookup('http://www.whocc.no/atc', 'NOSUCH'))
    assert 'Code not found' in str(caught.value)
