"""Import a directory of FHIR terminology JSON resources into PostgreSQL."""
from __future__ import annotations
import argparse, asyncio, json
from pathlib import Path

from . import dsn as dsn_mod

# Kept as an alias: load_env moved to cli.dsn, next to the resolution rules that
# are the only reason an env file is read at all.
load_env = dsn_mod.load_env

def flatten_concepts(items, parent=None):
 for c in items or []:
  code=c.get('code'); display=c.get('display') or c.get('designation',[{}])[0].get('value') if c.get('designation') else c.get('display')
  if code: yield code, display, c, parent
  yield from flatten_concepts(c.get('concept'), code)

async def main(a):
 conn=await dsn_mod.connect(dsn=a.dsn,env_path=a.env,database=a.database)
 root=Path(a.path); counts={'resources':0,'codesystems':0,'valuesets':0,'namingsystems':0,'conceptmaps':0,'concepts':0,'relations':0,'skipped':0}
 for p in root.rglob('*.json'):
  try: r=json.loads(p.read_text())
  except Exception: counts['skipped']+=1; continue
  if not isinstance(r, dict): counts['skipped']+=1; continue
  typ=r.get('resourceType'); url=r.get('url')
  if typ not in {'CodeSystem','ValueSet','NamingSystem','ConceptMap'} or not url: continue
  version=str(r.get('version') or 'unversioned'); status=r.get('status') or 'active'
  await conn.execute("""insert into terminology_resource(resource_type,canonical_url,version,status,resource,published_at) values($1,$2,$3,$4,$5::jsonb,case when $4='active' then now() else null end) on conflict(resource_type,canonical_url,version) do update set status=excluded.status,resource=excluded.resource,published_at=excluded.published_at""",typ,url,version,status,json.dumps(r,ensure_ascii=False))
  counts['resources']+=1; counts[typ.lower()+'s']+=1
  if typ=='ValueSet':
   for inc in (r.get('compose') or {}).get('include', []):
    system=inc.get('system') or ''
    for c in inc.get('concept', []):
     await conn.execute("""insert into terminology_valueset_member(valueset_url,valueset_version,system,code,concept_display,inactive,excluded,filter,properties) values($1,$2,$3,$4,$5,$6,false,$7::jsonb,$8::jsonb) on conflict (valueset_url,valueset_version,system,code,excluded) do update set concept_display=excluded.concept_display,inactive=excluded.inactive,filter=excluded.filter,properties=excluded.properties""",url,version,system,c.get('code'),c.get('display'),bool(c.get('inactive',False)),json.dumps(inc.get('filter',[])),json.dumps(c,ensure_ascii=False))
     counts.setdefault('valueset_members',0); counts['valueset_members']+=1
   for ex in (r.get('compose') or {}).get('exclude', []):
    system=ex.get('system') or ''
    for c in ex.get('concept', []):
     await conn.execute("""insert into terminology_valueset_member(valueset_url,valueset_version,system,code,concept_display,inactive,excluded,filter,properties) values($1,$2,$3,$4,$5,$6,true,$7::jsonb,$8::jsonb) on conflict (valueset_url,valueset_version,system,code,excluded) do update set concept_display=excluded.concept_display,inactive=excluded.inactive,filter=excluded.filter,properties=excluded.properties""",url,version,system,c.get('code'),c.get('display'),bool(c.get('inactive',False)),json.dumps(ex.get('filter',[])),json.dumps(c,ensure_ascii=False))
     counts.setdefault('valueset_members',0); counts['valueset_members']+=1
  if typ=='CodeSystem':
   system=r.get('content') and url or r.get('url')
   rows=list(flatten_concepts(r.get('concept')))
   for code,display,c,parent in rows:
    await conn.execute("""insert into terminology_concept(system,code,version,display,status,properties) values($1,$2,$3,$4,$5,$6::jsonb) on conflict(system,code,version) do update set display=excluded.display,status=excluded.status,properties=excluded.properties""",system,code,version,display,status,json.dumps({'url':url,'resource_type':typ,'concept':c},ensure_ascii=False))
    counts['concepts']+=1
    if parent:
     await conn.execute("""insert into terminology_relationship(source_id,target_id,relationship,properties) select c.id,p.id,'is_a',$5::jsonb from terminology_concept c join terminology_concept p on p.system=$1 and p.code=$3 and p.version=$2 where c.system=$1 and c.code=$4 and c.version=$2 on conflict do nothing""",system,version,parent,code,json.dumps({'source':'fhir-concept-hierarchy'}))
     counts['relations']+=1
 await conn.close(); print(json.dumps(counts,ensure_ascii=False))

if __name__=='__main__':
 # The old default pointed --env at ops/deploy/.env, which is Vault's node2
 # credentials. A default that silently writes to the wrong instance is worse than
 # no default, so the target must now be named.
 p=argparse.ArgumentParser(); p.add_argument('path'); dsn_mod.add_arguments(p); p.add_argument('--database'); asyncio.run(main(dsn_mod.require(p,p.parse_args())))
