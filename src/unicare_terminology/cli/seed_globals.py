"""Seed the PostgreSQL global tenant partition from the curated defaults."""
from __future__ import annotations
import argparse, asyncio, os
from ..tenant_backend import InMemoryTerminologyBackend, PostgresTerminologyBackend
async def main():
 p=argparse.ArgumentParser(); p.add_argument('--dsn',default=os.getenv('DATABASE_URL')); a=p.parse_args()
 if not a.dsn: p.error('--dsn or DATABASE_URL is required')
 source=InMemoryTerminologyBackend(preload_defaults=True); target=PostgresTerminologyBackend(a.dsn); total=0
 for system, part in source._store.get('__global__',{}).items(): total += await target.bulk_register('__global__',system,list(part.values()))
 print({'registered':total})
if __name__=='__main__': asyncio.run(main())
