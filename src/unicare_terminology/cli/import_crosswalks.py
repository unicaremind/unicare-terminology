"""Lossless migration of legacy YAML crosswalks to draft FHIR ConceptMaps."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import yaml
from . import dsn as dsn_mod
from ..models import Coding, resolve_atc_code, resolve_icd_system

SYSTEMS = {'RXNORM':'http://www.nlm.nih.gov/research/umls/rxnorm',
           'SNOMED_CT':'http://snomed.info/sct','ATC':'http://www.whocc.no/atc',
           'LOINC':'http://loinc.org','ICD_10':'http://hl7.org/fhir/sid/icd-10',
           'MESH':'http://id.nlm.nih.gov/mesh'}
EXT='urn:unicare:legacy-crosswalk:'

def system_uri(name):
    return SYSTEMS.get(name, name if ':' in name else 'urn:unicare:codesystem:'+name)

def coded_system_uri(name, code):
    """URI for ``name``, re-attributing ICD-10-CN codes declared as plain ICD_10.

    The NHSA files emit national codes under ICD_10 (their own header says so), which
    would present 45,931 unvalidatable codes as WHO ICD-10. resolve_icd_system tells
    the two apart by code shape.
    """
    return system_uri(resolve_icd_system(name, code))

def coded_target(name, code):
    """(system_uri, code) after both ICD and ATC re-attribution.

    An NHSA-embedded ATC string may name a group the 2021 restructure retired, or a
    class WHO ATC never defined; resolve_atc_code sends each to the system that
    actually defines it.
    """
    if resolve_icd_system(name, code) != 'ATC' and Coding.normalize_system(name) != 'ATC':
        return coded_system_uri(name, code), code
    system, resolved = resolve_atc_code(code)
    return system_uri(system), resolved

def convert(path, label):
    raw=path.read_bytes()
    data=yaml.load(raw, Loader=yaml.CSafeLoader)
    if not isinstance(data,dict) or 'mappings' not in data:
        return None
    digest=hashlib.sha256(raw).hexdigest()
    # Content identity is part of the migration version; changed files cannot silently overwrite it.
    version=str(data.get('version') or 'unversioned')+'-sha256-'+digest
    url='urn:unicare:conceptmap:legacy:'+label.replace('/',':').removesuffix('.yaml')
    groups={}
    rows=data['mappings']
    if not isinstance(rows,list): raise ValueError(f'{path}: mappings must be a list')
    for row in rows:
        if not row.get('from_system') or row.get('from_code') is None or not row.get('mapping_source'):
            raise ValueError(f'{path}: missing source fields')
        if not row.get('to'): raise ValueError(f'{path}: missing targets')
        for target in row['to']:
            if not target.get('system') or target.get('code') is None:
                raise ValueError(f'{path}: missing target fields')
            source,source_code=coded_target(row['from_system'],str(row['from_code'])); dest,dest_code=coded_target(target['system'],str(target['code']))
            key=(source,dest,row.get('from_version'),target.get('version'))
            group=groups.setdefault(key,{'source':source,'target':dest,'element':[]})
            if key[2]:group['sourceVersion']=str(key[2])
            if key[3]:group['targetVersion']=str(key[3])
            equivalence=target.get('equivalence',row.get('equivalence','relatedto'))
            if equivalence not in {'relatedto','equivalent','equal','wider','subsumes','narrower','specializes','inexact','unmatched','disjoint'}:
                raise ValueError(f'{path}: invalid equivalence {equivalence}')
            mapped={'code':dest_code,'equivalence':equivalence,
                    'extension':[{'url':EXT+'source-row','valueString':json.dumps(row,ensure_ascii=False)}]}
            if dest_code!=str(target['code']):
                # Record the retired code so the substitution stays auditable.
                mapped['extension'].append({'url':EXT+'retired-code','valueString':str(target['code'])})
            if target.get('display'):mapped['display']=target['display']
            group['element'].append({'code':source_code,'target':[mapped]})
    return {'resourceType':'ConceptMap','url':url,'version':version,'status':'draft',
            'description':'Migrated legacy crosswalk. Unspecified equivalence is relatedto; requires review before activation.',
            'extension':[{'url':EXT+'file','valueString':label},{'url':EXT+'sha256','valueString':digest}],
            'group':list(groups.values())}

async def run(args):
    root=Path(args.root)
    resources=[]
    for folder in ('src/unicare_terminology/data','data/releases'):
        for path in sorted((root/folder).rglob('*.yaml')):
            result=convert(path,path.relative_to(root).as_posix())
            if result:resources.append(result)
    count=sum(len(e['target']) for r in resources for g in r['group'] for e in g['element'])
    if args.dry_run:
        print(json.dumps({'resources':len(resources),'mapping_targets':count}));return
    c=await dsn_mod.connect(dsn=args.dsn, env_path=args.env)
    inserted=0
    try:
        async with c.transaction():
            for r in resources:
                result=await c.execute('''INSERT INTO terminology_resource(resource_type,canonical_url,version,status,resource)
                    VALUES('ConceptMap',$1,$2,'draft',$3::jsonb)
                    ON CONFLICT(resource_type,canonical_url,version) DO NOTHING''',r['url'],r['version'],json.dumps(r,ensure_ascii=False))
                inserted+=int(result.endswith('1'))
    finally: await c.close()
    print(json.dumps({'resources':len(resources),'inserted':inserted,'mapping_targets':count,'status':'draft'}))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',default='.');dsn_mod.add_arguments(p);p.add_argument('--dry-run',action='store_true')
    asyncio.run(run(dsn_mod.require(p, p.parse_args())))
