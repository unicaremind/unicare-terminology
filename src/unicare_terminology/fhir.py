"""FHIR R4 Terminology Service representations over the governed registry."""
from __future__ import annotations
from datetime import datetime, timezone
from . import default_registry
from .models import Coding

def coding_json(c: Coding) -> dict:
    d={"system": c.system, "code": c.code}
    if c.display is not None: d["display"]=c.display
    if c.version is not None: d["version"]=c.version
    return d

def operation_outcome(code:str, diagnostics:str, severity:str="error") -> dict:
    return {"resourceType":"OperationOutcome","issue":[{"severity":severity,"code":code,"diagnostics":diagnostics}]}

def code_system(system: str, version: str|None=None) -> dict:
    concepts=[{"code":code} for sys,code in default_registry().source_keys if sys==Coding.normalize_system(system)]
    return {"resourceType":"CodeSystem", "url":f"urn:unicare:codesystem:{system}", "name":system, "status":"active", "content":"fragment" if concepts else "not-present", "count":len(concepts), **({"version":version or "active"}), **({"concept":concepts} if concepts else {})}

def lookup(system: str, code: str, version: str|None=None) -> dict:
    targets=default_registry().map_code(system, code)
    result={"resourceType":"Parameters", "parameter":[{"name":"name","valueString":system},{"name":"code","valueCode":code},{"name":"system","valueUri":f"urn:unicare:codesystem:{system}"},{"name":"version","valueString":version or "active"},{"name":"display","valueString":code}]}
    if targets:
        result["parameter"].append({"name":"property","part":[{"name":"code","valueCode":"mapped-to"},{"name":"value","valueCoding":coding_json(targets[0][0])}]})
    return result

def validate(system:str, code:str, value_set:str|None=None, version:str|None=None) -> dict:
    known=any(sys==Coding.normalize_system(system) and c==code for sys,c in default_registry().source_keys)
    return {"resourceType":"Parameters","parameter":[{"name":"result","valueBoolean":known},{"name":"system","valueUri":f"urn:unicare:codesystem:{system}"},{"name":"code","valueCode":code},{"name":"display","valueString":code},{"name":"version","valueString":version or "active"}]}

def expand(system: str|None=None, url:str|None=None, version:str|None=None) -> dict:
    contains=[{"system":sys,"code":code} for sys,code in default_registry().source_keys if system is None or sys==Coding.normalize_system(system)]
    return {"resourceType":"ValueSet","url":url or f"urn:unicare:valueset:{system or 'all'}","status":"active","version":version or "active","expansion":{"timestamp":datetime.now(timezone.utc).isoformat(),"total":len(contains),"contains":contains}}

def translate(system:str, code:str, target_system:str|None=None) -> dict:
    matches=[]
    for cw in default_registry().resolve(system, code, target_system=target_system):
        matches.append({"name":"match","part":[{"name":"equivalence","valueCode":"equivalent"},{"name":"concept","valueCoding":coding_json(cw.to_coding)},{"name":"source","valueUri":f"urn:unicare:codesystem:{system}"},{"name":"confidence","valueDecimal":cw.confidence}]})
    return {"resourceType":"Parameters","parameter":[{"name":"result","valueBoolean":bool(matches)}] + [{"name":"match","part":m["part"]} for m in matches]}
