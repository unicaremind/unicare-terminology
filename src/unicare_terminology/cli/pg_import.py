from __future__ import annotations
import argparse
from pathlib import Path
from unicare_terminology.pg_store import PostgresTerminologyStore
from unicare_terminology.importers.snomed import parse_snomed_release, parse_snomed_relationships
from unicare_terminology.importers.rxnorm import parse_rxnorm_release, parse_rxnorm_relations
def main():
 p=argparse.ArgumentParser(); p.add_argument('source',choices=['snomed','rxnorm']); p.add_argument('--path',required=True); p.add_argument('--version',required=True); p.add_argument('--dsn'); p.add_argument('--dry-run',action='store_true'); a=p.parse_args(); path=Path(a.path)
 terms=parse_snomed_release(path) if a.source=='snomed' else parse_rxnorm_release(path)
 if a.dry_run:
  n=sum(1 for _ in terms); print({'terms':n,'source':a.source,'version':a.version}); return
 store=PostgresTerminologyStore(a.dsn); store.migrate(); n=store.import_terms(terms,'SNOMED_CT' if a.source=='snomed' else 'RXNORM',a.version)
 rels=parse_snomed_relationships(path) if a.source=='snomed' else parse_rxnorm_relations(path); m=store.import_relations(rels,'SNOMED_CT' if a.source=='snomed' else 'RXNORM',a.version)
 print({'terms':n,'relations':m,'source':a.source,'version':a.version})
if __name__=='__main__': main()
