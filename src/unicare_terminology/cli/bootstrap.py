"""Initialize the isolated terminology PostgreSQL database."""
from __future__ import annotations
import argparse, asyncio, json, os, subprocess, sys
from pathlib import Path

def main() -> None:
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dsn', default=os.getenv('TERMINOLOGY_DATABASE_URL') or os.getenv('DATABASE_URL'))
    p.add_argument('--hl7-path', type=Path)
    p.add_argument('--skip-seed', action='store_true')
    p.add_argument('--actor', default='terminology-bootstrap')
    a=p.parse_args()
    if not a.dsn: p.error('--dsn or TERMINOLOGY_DATABASE_URL is required')
    # Deliberately invoke only terminology-owned migration and seed commands.
    from .migrate import main as migrate_main
    old=os.environ.get('DATABASE_URL'); old_argv=list(sys.argv); os.environ['DATABASE_URL']=a.dsn; sys.argv=['migrate']
    try: migrate_main()
    finally:
        sys.argv=old_argv
        if old is None: os.environ.pop('DATABASE_URL',None)
        else: os.environ['DATABASE_URL']=old
    if not a.skip_seed:
        from .seed_globals import main as seed_main
        old=os.environ.get('DATABASE_URL'); old_argv=list(sys.argv); os.environ['DATABASE_URL']=a.dsn; sys.argv=['seed_globals']
        try: asyncio.run(seed_main())
        finally:
            sys.argv=old_argv
            if old is None: os.environ.pop('DATABASE_URL',None)
            else: os.environ['DATABASE_URL']=old
    if a.hl7_path:
        from ..fhir_release import import_release
        print(json.dumps(asyncio.run(import_release(a.hl7_path,a.dsn,actor=a.actor)),ensure_ascii=False,indent=2))

if __name__=='__main__': main()
