import os
from fastapi import Query
from .pg_fhir import database_operation, database_enabled, DatabaseFHIR, connection_options
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from .auth import require_admin, require_tenant_write
from . import default_registry, default_lookup, default_version_map
from .fhir import code_system, lookup as fhir_lookup, validate as fhir_validate, expand as fhir_expand, translate as fhir_translate, operation_outcome
app=FastAPI(title='UniCare FHIR Terminology Service', version='0.1.0')

async def _db_connection():
    import asyncpg
    return await asyncpg.connect(**connection_options())

async def _db_list(kind, url=None, version=None, status=None):
    conn = await _db_connection()
    try:
        async with conn.transaction(isolation='repeatable_read', readonly=True):
            return await DatabaseFHIR(conn).list_resources(kind, url, version, status)
    finally:
        await conn.close()

async def _db_events(since=None, resource_type=None, version=None):
    conn = await _db_connection()
    try:
        return await conn.fetch('''SELECT event_type,"resource_type",canonical_url,version,status,actor,occurred_at
          FROM terminology_publication_event WHERE ($1::timestamptz IS NULL OR occurred_at>$1)
          AND ($2::text IS NULL OR "resource_type"=$2) AND ($3::text IS NULL OR version=$3)
          ORDER BY occurred_at,id''', since, resource_type, version)
    finally: await conn.close()
@app.get('/health')
async def health():
    payload={'status':'ok','crosswalks':default_registry().size,'names':default_lookup().size,'retirements':default_version_map().size}
    if database_enabled():
        try:
            c=await _tenant_backend._conn(); await c.fetchval('select 1');
            tables=await c.fetchval("select count(*) from information_schema.tables where table_name='tenant_terminology_code'")
            # Global partition size doubles as a seed check: an empty __global__
            # means seed_globals never ran, so every tenant lookup misses even
            # though the schema itself is fine.
            globals_=await c.fetchval("select count(*) from tenant_terminology_code where tenant_id='__global__'") if tables else 0
            await c.close(); payload.update({'database':'ok','tenant_table':'ok' if tables else 'missing','globalCodes':int(globals_ or 0)})
            if not tables: payload['status']='degraded'
        except Exception as e:
            payload.update({'status':'degraded','database':'unavailable','error':type(e).__name__})
    else:
        payload['database']='disabled'
    return payload
@app.get('/metadata')
def metadata(): return {'resourceType':'CapabilityStatement','status':'active','kind':'instance','fhirVersion':'4.0.1','format':['json'],'rest':[{'mode':'server','resource':[{'type':'CodeSystem','operation':[{'name':'lookup'}]},{'type':'ValueSet','operation':[{'name':'validate-code'},{'name':'expand'}]},{'type':'ConceptMap','operation':[{'name':'translate'}]}]}]}
@app.get('/CodeSystem')
def codesystems(system: str|None=None, version: str|None=None):
    if system: return code_system(system,version)
    systems=sorted({s for s,_ in default_registry().source_keys})
    return {'resourceType':'Bundle','type':'searchset','total':len(systems),'entry':[{'resource':code_system(s,version)} for s in systems]}
@app.get('/CodeSystem/$lookup')
async def cs_lookup(system:str, code:str, version:str|None=None):
    if database_enabled():
        return await database_operation('lookup', system, code, version)
    return fhir_lookup(system,code,version)
@app.get('/ValueSet/$validate-code')
async def validate_code(system:str, code:str, valueSet:str|None=None, version:str|None=None,
                        url:str|None=None, valueSetVersion:str|None=None,
                        systemVersion:str|None=None, display:str|None=None):
    if database_enabled():
        return await database_operation('validate', system, code, url or valueSet,
                                        valueSetVersion or version, systemVersion, display)
    return fhir_validate(system,code,url or valueSet,version)
@app.get('/ValueSet/$expand')
async def expand(url:str|None=None, valueSet:str|None=None, system:str|None=None, version:str|None=None,
                 valueSetVersion:str|None=None, offset:int=Query(0, ge=0), count:int=Query(100, ge=0, le=10000)):
    if database_enabled():
        return await database_operation('expand', url or valueSet, valueSetVersion or version, offset, count)
    return fhir_expand(system,url or valueSet,version)
@app.get('/ConceptMap/$translate')
async def conceptmap_translate(system:str, code:str, targetSystem:str|None=None, version:str|None=None,
                               url:str|None=None, conceptMapVersion:str|None=None,
                               targetsystem:str|None=None, reverse:bool=False,
                               source:str|None=None, target:str|None=None):
    if database_enabled():
        return await database_operation('translate', system, code, url, conceptMapVersion,
                                        version, targetsystem or targetSystem, reverse, source, target)
    return fhir_translate(system,code,targetsystem or targetSystem)
@app.get('/lookup/{system}/{code}')
async def lookup(system:str,code:str): return await cs_lookup(system,code)
@app.get('/conceptmaps/{system}/{code}')
async def translate(system:str,code:str,target_system:str|None=None,url:str|None=None,conceptMapVersion:str|None=None):
    return await conceptmap_translate(system,code,targetSystem=target_system,url=url,conceptMapVersion=conceptMapVersion)
@app.get('/resolve')
def resolve(name:str,concept_key:str|None=None):
    c=default_lookup().resolve_name(name,concept_key=concept_key)
    if c is None: raise HTTPException(404,detail=operation_outcome('not-found','Terminology name not found'))
    return c.model_dump()

from pydantic import BaseModel
from .catalog import catalog
class ResourcePayload(BaseModel):
    resource: dict
class PublishPayload(BaseModel):
    resourceType: str
    url: str
    version: str
    actor: str = 'system'
@app.get('/fhir/CodeSystem')
async def fhir_codesystem_registry(version:str|None=None,status:str|None=None, url:str|None=None):
    if database_enabled():
        rows = await _db_list('CodeSystem', url, version, status)
        return {'resourceType':'Bundle','type':'searchset','total':len(rows),'entry':[{'resource':r} for r in rows]}
    return {'resourceType':'Bundle','type':'searchset','total':len(catalog.list('CodeSystem',status)),'entry':[{'resource':r} for r in catalog.list('CodeSystem',status) if not version or r.get('version')==version]}
@app.get('/fhir/ValueSet')
async def fhir_valueset_registry(version:str|None=None,status:str|None=None, url:str|None=None):
    if database_enabled():
        rows = await _db_list('ValueSet', url, version, status)
        return {'resourceType':'Bundle','type':'searchset','total':len(rows),'entry':[{'resource':r} for r in rows]}
    rs=catalog.list('ValueSet',status); rs=[r for r in rs if not version or r.get('version')==version]
    return {'resourceType':'Bundle','type':'searchset','total':len(rs),'entry':[{'resource':r} for r in rs]}
@app.get('/fhir/ConceptMap')
async def fhir_conceptmap_registry(version:str|None=None,status:str|None=None, url:str|None=None):
    if database_enabled():
        rows = await _db_list('ConceptMap', url, version, status)
        return {'resourceType':'Bundle','type':'searchset','total':len(rows),'entry':[{'resource':r} for r in rows]}
    rs=catalog.list('ConceptMap',status); rs=[r for r in rs if not version or r.get('version')==version]
    return {'resourceType':'Bundle','type':'searchset','total':len(rs),'entry':[{'resource':r} for r in rs]}
@app.post('/admin/resources', dependencies=[Depends(require_admin)])
async def register_resource(payload:ResourcePayload):
    if database_enabled():
        r = payload.resource
        typ, url, ver = r.get('resourceType'), r.get('url'), r.get('version')
        if typ not in {'CodeSystem','ValueSet','ConceptMap','NamingSystem'} or not url or not ver:
            raise HTTPException(400, detail=operation_outcome('invalid','resourceType, url and version are required'))
        import asyncpg, json
        conn = await asyncpg.connect(**connection_options())
        try:
            status = r.get('status','draft')
            await conn.execute('''INSERT INTO terminology_resource(resource_type,canonical_url,version,status,resource,published_at)
                VALUES($1,$2,$3,$4,$5::jsonb,CASE WHEN $4='active' THEN now() ELSE NULL END)
                ON CONFLICT(resource_type,canonical_url,version) DO UPDATE SET status=EXCLUDED.status,resource=EXCLUDED.resource,
                published_at=EXCLUDED.published_at''', typ,url,str(ver),status,json.dumps(r,ensure_ascii=False))
            await conn.execute("INSERT INTO terminology_publication_event(event_type,resource_type,canonical_url,version,status) VALUES('resource.registered',$1,$2,$3,$4)",typ,url,str(ver),status)
            return r
        finally: await conn.close()
    try: return catalog.put(payload.resource)
    except ValueError as e: raise HTTPException(400,detail=operation_outcome('invalid',str(e)))
@app.post('/admin/publish', dependencies=[Depends(require_admin)])
async def publish_resource(payload:PublishPayload):
    if database_enabled():
        import asyncpg
        conn = await asyncpg.connect(**connection_options())
        try:
            async with conn.transaction():
                row = await conn.fetchrow('SELECT resource FROM terminology_resource WHERE resource_type=$1 AND canonical_url=$2 AND version=$3', payload.resourceType,payload.url,payload.version)
                if not row: raise HTTPException(404, detail=operation_outcome('not-found','resource version not found'))
                await conn.execute("UPDATE terminology_resource SET status='retired' WHERE resource_type=$1 AND canonical_url=$2 AND status='active' AND version<>$3",payload.resourceType,payload.url,payload.version)
                await conn.execute("UPDATE terminology_resource SET status='active',published_at=now() WHERE resource_type=$1 AND canonical_url=$2 AND version=$3",payload.resourceType,payload.url,payload.version)
                await conn.execute("INSERT INTO terminology_publication_event(event_type,resource_type,canonical_url,version,status,actor) VALUES('resource.published',$1,$2,$3,'active',$4)",payload.resourceType,payload.url,payload.version,payload.actor)
                return await conn.fetchval('SELECT resource FROM terminology_resource WHERE resource_type=$1 AND canonical_url=$2 AND version=$3',payload.resourceType,payload.url,payload.version)
        finally: await conn.close()
    try: return catalog.publish(payload.resourceType,payload.url,payload.version,payload.actor)
    except KeyError as e: raise HTTPException(404,detail=operation_outcome('not-found',str(e)))
@app.get('/releases')
async def releases():
    if database_enabled():
        conn=await _db_connection()
        try:
            rows=await conn.fetch("SELECT resource_type,canonical_url,version,actor,occurred_at FROM terminology_publication_event WHERE event_type='resource.published' ORDER BY occurred_at,id")
            return {'releases':[{'resourceType':r['resource_type'],'url':r['canonical_url'],'version':r['version'],'actor':r['actor'],'publishedAt':r['occurred_at'].isoformat()} for r in rows]}
        finally: await conn.close()
    return {'releases':catalog.data['releases']}
@app.get('/packages/{version}')
def offline_package(version:str): return catalog.release_bundle(version)

@app.get('/changes')
async def changes(since: str|None=None, resourceType: str|None=None, version: str|None=None):
    """Incremental publication feed; events are stable for broker adapters."""
    rows=await _db_events(since,resourceType,version) if database_enabled() else catalog.changes(since,resourceType,version)
    rows=[dict(r) for r in rows]
    rows=[{'eventType':r.get('event_type',r.get('eventType')),'resourceType':r.get('resource_type',r.get('resourceType')),'url':r.get('canonical_url',r.get('url')),'version':r.get('version'),'status':r.get('status'),'occurredAt':r.get('occurred_at',r.get('occurredAt')).isoformat() if hasattr(r.get('occurred_at',r.get('occurredAt')),'isoformat') else r.get('occurred_at',r.get('occurredAt'))} for r in rows]
    return {'resourceType':'Bundle','type':'history','total':len(rows),'entry':[{'fullUrl':f"urn:unicare:change:{i}",'resource':{'resourceType':'Parameters','parameter':[{'name':'eventType','valueCode':x['eventType']},{'name':'resourceType','valueCode':x['resourceType']},{'name':'url','valueUri':x['url'] or ''},{'name':'version','valueString':x['version'] or ''},{'name':'status','valueCode':x['status'] or ''},{'name':'occurredAt','valueDateTime':x['occurredAt']} ]}} for i,x in enumerate(rows)]}
@app.get('/events')
async def events(since: str|None=None, resourceType: str|None=None):
    rows=await _db_events(since,resourceType) if database_enabled() else catalog.changes(since,resourceType)
    return {'events':[dict(r) for r in rows]}


# Explicit, pinned global snapshots for portable grouping integrations.
from .snapshot_contract import reference as snapshot_reference, resolve as resolve_snapshot, validate as validate_snapshot, SnapshotError


async def _exact_snapshot(system, version):
    if not system.strip() or not version.strip() or version.lower() in {"active", "latest", "current"}:
        raise SnapshotError("terminology_version_required", 422)
    try:
        rows = (await _db_list("CodeSystem", system, version, "active") if database_enabled()
                else [r for r in catalog.list("CodeSystem", "active")
                      if r.get("url") == system and r.get("version") == version])
    except Exception:
        raise SnapshotError("terminology_provider_unavailable", 503) from None
    # Check returned identity even if a backend accidentally ignores its filter.
    if not rows:
        raise SnapshotError("terminology_version_unavailable", 404)
    if len(rows) != 1 or rows[0].get("url") != system or rows[0].get("version") != version:
        raise SnapshotError("terminology_version_mismatch")
    return rows[0]


@app.get("/v1/terminology/codesystem-reference")
async def codesystem_reference(system: str, version: str):
    try:
        return snapshot_reference(await _exact_snapshot(system, version))
    except SnapshotError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None


@app.post("/v1/terminology/resolve-codes")
async def resolve_codes(payload: dict):
    try:
        validate_snapshot(payload, "TerminologyResolutionRequest")
        ref = payload["terminology_ref"]
        return resolve_snapshot(await _exact_snapshot(ref["system"], ref["version"]), payload)
    except SnapshotError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None


@app.post("/v1/terminology/resolve-signed-codes")
async def resolve_signed_codes(payload: dict):
    from .signed_resolution import signing_config, attest
    try:
        config = signing_config()
    except Exception:
        raise HTTPException(503, detail={"code": "terminology_signing_unavailable"}) from None
    # Sign only what this provider actually resolved; never accept a caller's response.
    resolution = await resolve_codes(payload)
    try:
        return attest(resolution, config)
    except Exception:
        raise HTTPException(503, detail={"code": "terminology_signing_unavailable"}) from None


# Tenant terminology is authoritative here; Vault consumes these endpoints.
from .tenant_backend import InMemoryTerminologyBackend, PostgresTerminologyBackend
from .pg_fhir import database_enabled, connection_options
_db_options = connection_options()
if database_enabled():
    _db_dsn = _db_options.get("dsn") or "postgresql://{user}:{password}@{host}:{port}/{database}".format(**_db_options)
    _tenant_backend = PostgresTerminologyBackend(_db_dsn)
else:
    if os.getenv("TERMINOLOGY_ALLOW_INMEMORY_FALLBACK", "true").lower() not in {"1", "true", "yes"}:
        raise RuntimeError("PostgreSQL terminology backend is required; set DATABASE_URL or explicitly allow in-memory fallback")
    _tenant_backend = InMemoryTerminologyBackend(preload_defaults=True)

def _tenant_path(tenant_id: str):
    if not tenant_id.strip(): raise HTTPException(400, detail="tenant_id is required")
    return tenant_id

@app.get('/tenants/{tenant_id}/lookup')
async def tenant_lookup(tenant_id: str, system: str, code: str):
    return (await _tenant_backend.lookup(_tenant_path(tenant_id), system, code)) or Response(status_code=404)

@app.get('/tenants/{tenant_id}/validate')
async def tenant_validate(tenant_id: str, system: str, code: str):
    return (await _tenant_backend.validate(_tenant_path(tenant_id), system, code)).__dict__

@app.get('/tenants/{tenant_id}/search')
async def tenant_search(tenant_id: str, system: str, text: str, limit: int = 5):
    return [x.__dict__ for x in await _tenant_backend.search_by_text(_tenant_path(tenant_id), system, text, limit)]

@app.get('/tenants/{tenant_id}/resolve')
async def tenant_resolve(tenant_id: str, name: str, concept_key: str | None = None, system: str = 'ICD-10'):
    """Resolve tenant-scoped free text to one deterministic terminology code."""
    tenant_id = _tenant_path(tenant_id)
    name = name.strip()
    if not name:
        raise HTTPException(400, detail='name is required')
    system = system.strip()
    if not system:
        raise HTTPException(400, detail='system is required')
    rows = await _tenant_backend.search_by_text(tenant_id, system, name, 5)
    if not rows:
        raise HTTPException(404, detail='Terminology name not found')
    result = rows[0].__dict__.copy()
    result.update({'tenant_id': tenant_id, 'concept_key': concept_key or '', 'resolution': 'exact_or_ranked'})
    return result

@app.post('/tenants/{tenant_id}/register')
async def tenant_register(tenant_id: str, payload: dict, request: Request):
    await require_tenant_write(request, tenant_id)
    from .tenant_backend import TerminologyCode
    system = str(payload.get('system', '')).strip()
    if not system: raise HTTPException(400, detail='system is required')
    try: codes=[TerminologyCode(**x) for x in payload.get('codes', [])]
    except TypeError as e: raise HTTPException(400, detail=str(e))
    return {'count': await _tenant_backend.bulk_register(_tenant_path(tenant_id), system, codes)}


# Installed last so the recording middleware ends up outermost: requests rejected
# by auth must still be counted (a 401 storm is the signal worth alerting on).
from . import metrics as _metrics  # noqa: E402
_metrics.install(app, health_probe=health)
