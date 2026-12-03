"""Import HL7 FHIR JSON/XML/Turtle releases into terminology PostgreSQL."""
from __future__ import annotations
import hashlib, json
from pathlib import Path
from typing import Iterator
from lxml import etree

TYPES = {"CodeSystem", "ValueSet", "ConceptMap", "NamingSystem"}
FHIR = "http://hl7.org/fhir"

def _xml(path: Path):
    try: root = etree.parse(str(path)).getroot()
    except (OSError, etree.XMLSyntaxError): return None
    typ = etree.QName(root).localname
    if typ not in TYPES: return None
    def val(tag):
        n = root.find(f"{{{FHIR}}}{tag}"); return n.get("value") if n is not None else None
    out={"resourceType":typ}
    for k in ("id","url","version","status","name","title","publisher","date","description"):
        v=val(k)
        if v is not None: out[k]=v
    if typ == "CodeSystem":
        def concepts(parent):
            result=[]
            for n in parent.findall(f"{{{FHIR}}}concept"):
                c={}
                for k in ("code","display","definition"):
                    v=n.find(f"{{{FHIR}}}{k}")
                    if v is not None and v.get("value") is not None: c[k]=v.get("value")
                children=concepts(n)
                if children: c["concept"]=children
                if c.get("code"): result.append(c)
            return result
        out["concept"] = concepts(root)
    return out

def _ttl(path: Path):
    try:
        from rdflib import Graph, Namespace
        g=Graph(); g.parse(path, format="turtle")
    except (ImportError, Exception): return None
    F=Namespace(FHIR); RDF=Namespace("http://www.w3.org/1999/02/22-rdf-syntax-ns#")
    roots=[]
    for t in TYPES: roots += list(g.subjects(RDF.type,F[t]))
    if not roots: return None
    root=roots[0]; typ=str(next(g.objects(root,RDF.type))).rsplit("/",1)[-1]
    out={"resourceType":typ}
    for k in ("url","version","status","name","title","publisher","date","description"):
        vals=list(g.objects(root,F[k]))
        if vals: out[k]=str(vals[0])
    return out

def iter_resources(root: str | Path) -> Iterator[dict]:
    root=Path(root); seen=set()
    def emit(r):
        key=(r.get("resourceType"),r.get("url") or r.get("id"),r.get("version") or "unversioned")
        if key not in seen: seen.add(key); return r
    for p in sorted(root.rglob("*")):
        r=None
        if p.suffix == ".json":
            try: payload=json.loads(p.read_text(encoding="utf-8"))
            except Exception: continue
            items=payload if isinstance(payload,list) else payload.get("entry",[]) if isinstance(payload,dict) and payload.get("resourceType")=="Bundle" else [payload]
            for item in items:
                x=item.get("resource",item) if isinstance(item,dict) else None
                if isinstance(x,dict) and x.get("resourceType") in TYPES:
                    y=emit(x)
                    if y: yield y
        elif p.suffix == ".xml": r=_xml(p)
        elif p.suffix == ".ttl": r=_ttl(p)
        if r:
            y=emit(r)
            if y: yield y

def release_checksum(root: str | Path) -> str:
    root=Path(root); h=hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in {".json",".xml",".ttl"}:
            h.update(str(p.relative_to(root)).encode()); h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()

async def import_release(root: str | Path, dsn: str, *, actor="hl7-release") -> dict:
    import asyncpg
    conn=await asyncpg.connect(dsn); counts={"resources":0,"concepts":0,"relationships":0,"mappings":0}
    try:
        checksum=release_checksum(root)
        for r in iter_resources(root):
            typ=r["resourceType"]; url=r.get("url") or f"urn:hl7:{r.get('id','unknown')}"; ver=str(r.get("version") or "unversioned"); status=r.get("status") or "active"
            await conn.execute("""insert into terminology_resource(resource_type,canonical_url,version,status,resource,published_at) values($1,$2,$3,$4,$5::jsonb,case when $4='active' then now() else null end) on conflict(resource_type,canonical_url,version) do update set status=excluded.status,resource=excluded.resource,published_at=excluded.published_at""",typ,url,ver,status,json.dumps(r,ensure_ascii=False))
            counts["resources"]+=1
            if typ=="CodeSystem":
                async def visit(items,parent=None):
                    for c in items or []:
                        code=c.get("code")
                        if not code: continue
                        row=await conn.fetchrow("""insert into terminology_concept(system,code,version,display,status,properties) values($1,$2,$3,$4,$5,$6::jsonb) on conflict(system,code,version) do update set display=excluded.display,status=excluded.status,properties=excluded.properties returning id""",url,code,ver,c.get("display"),status,json.dumps({"resource_url":url,"concept":c},ensure_ascii=False))
                        counts["concepts"]+=1
                        if parent:
                            p=await conn.fetchrow("select id from terminology_concept where system=$1 and code=$2 and version=$3",url,parent,ver)
                            if p:
                                await conn.execute("insert into terminology_relationship(source_id,target_id,relationship,properties) values($1,$2,'is_a',$3::jsonb) on conflict do nothing",row["id"],p["id"],json.dumps({"source":"fhir-concept-hierarchy"})); counts["relationships"]+=1
                        await visit(c.get("concept"),code)
                await visit(r.get("concept"))
            if typ=="ConceptMap":
                for group in r.get("group",[]):
                    for el in group.get("element",[]):
                        for target in el.get("target",[]):
                            await conn.execute("""insert into terminology_mapping(map_url,version,source_system,source_code,target_system,target_code,equivalence,properties) values($1,$2,$3,$4,$5,$6,$7,$8::jsonb) on conflict do nothing""",url,ver,group.get("source",""),el.get("code",""),group.get("target",""),target.get("code",""),target.get("equivalence","equivalent"),json.dumps(target,ensure_ascii=False)); counts["mappings"]+=1
        await conn.execute("insert into terminology_release(release_id,source,checksum,metadata) values($1,$2,$3,$4::jsonb) on conflict(release_id) do update set checksum=excluded.checksum,metadata=excluded.metadata",checksum,"hl7.terminology",checksum,json.dumps(counts))
        await conn.close(); return {**counts,"checksum":checksum}
    except Exception:
        await conn.close(); raise
