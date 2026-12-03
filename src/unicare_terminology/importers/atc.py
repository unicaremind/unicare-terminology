"""ATC GKV-AI 2026 Excel release parser."""
from __future__ import annotations
from pathlib import Path
from dataclasses import dataclass
@dataclass(frozen=True)
class ATCTerm:
 code:str; display:str; level:int; parent:str|None; attributes:dict

def parse_atc_release(path:str|Path, sheet='WIdO-Index 2026 ATC-Sortiert'):
    from openpyxl import load_workbook
    wb=load_workbook(path,read_only=True,data_only=True); ws=wb[sheet]
    rows=[]
    for row in ws.iter_rows(min_row=2,values_only=True):
        code=str(row[0] or '').strip(); display=str(row[2] or '').strip()
        if not code or not display: continue
        # ATC levels are 1,3,4,5,7 characters in this release, so a parent is not
        # code[:-1] -- it is the previous level's width.
        level={1:1,3:2,4:3,5:4,7:5}.get(len(code),5)
        parent={1:None,2:code[:1],3:code[:3],4:code[:4],5:code[:5]}[level]
        rows.append(ATCTerm(code,display,level,parent,{'code_system':'ATC','source':'ATC_GKV_AI_2026'}))
    return rows
