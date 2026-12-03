from __future__ import annotations
import csv
from pathlib import Path
from dataclasses import dataclass
@dataclass(frozen=True)
class LoincTerm:
 code:str; display:str; status:str; properties:dict
def parse_loinc_release(path:str|Path):
 p=Path(path); p=p/'LoincTableCore.csv' if p.is_dir() else p
 with p.open(encoding='utf-8-sig',newline='') as f:
  for row in csv.DictReader(f):
   code=(row.get('LOINC_NUM') or '').strip(); display=(row.get('LONG_COMMON_NAME') or '').strip()
   if code and display: yield LoincTerm(code,display,(row.get('STATUS') or 'ACTIVE').lower(),{'component':row.get('COMPONENT'),'property':row.get('PROPERTY'),'timeAspect':row.get('TIME_ASPCT'),'system':row.get('SYSTEM'),'scale':row.get('SCALE_TYP'),'method':row.get('METHOD_TYP'),'class':row.get('CLASS'),'shortName':row.get('SHORTNAME'),'versionFirstReleased':row.get('VersionFirstReleased'),'versionLastChanged':row.get('VersionLastChanged'),'code_system':'LOINC'})
