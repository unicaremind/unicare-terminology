"""Verify that a Vault checkout has no direct terminology implementation imports."""
from __future__ import annotations
import argparse, json, re
from pathlib import Path
PATTERNS=(
    r"packages\.external\.(snomed|rxnorm|rxnorm_owl|cn_terminology|gene_terminology|umls)",
    r"packages\.medical\.terminology\.(loader|name_lookup|crosswalk_registry|version_policy)",
)
def main():
    p=argparse.ArgumentParser(); p.add_argument('vault_root',type=Path); a=p.parse_args()
    hits=[]
    for f in a.vault_root.rglob('*.py'):
        if any(x in str(f) for x in ('/.git/','/__pycache__/')): continue
        text=f.read_text(errors='ignore')
        for n,line in enumerate(text.splitlines(),1):
            if any(re.search(pat,line) for pat in PATTERNS): hits.append({'file':str(f),'line':n,'text':line.strip()})
    print(json.dumps({'ok':not hits,'direct_legacy_imports':hits},ensure_ascii=False,indent=2))
    raise SystemExit(1 if hits else 0)
if __name__=='__main__': main()
