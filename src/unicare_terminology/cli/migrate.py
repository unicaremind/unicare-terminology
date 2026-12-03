"""Apply terminology-only PostgreSQL migrations."""
from __future__ import annotations
import argparse, os
from pathlib import Path

def main():
    p=argparse.ArgumentParser(); p.add_argument('--dsn',default=os.getenv('DATABASE_URL')); a=p.parse_args()
    if not a.dsn: p.error('--dsn or DATABASE_URL is required')
    try: import psycopg
    except ImportError as e: raise SystemExit('Install unicare-terminology[postgres]') from e
    root=Path(__file__).resolve().parents[3] / 'db' / 'migrations'
    with psycopg.connect(a.dsn) as c:
        for path in sorted(root.glob('*.sql')):
            c.execute(path.read_text(encoding='utf-8'))
            print(f'applied {path.name}')
        c.commit()
if __name__=='__main__': main()
