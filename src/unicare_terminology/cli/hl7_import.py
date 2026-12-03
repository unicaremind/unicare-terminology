from __future__ import annotations
import argparse, asyncio, json, os
from unicare_terminology.fhir_release import import_release

def main():
    p=argparse.ArgumentParser(description='Import HL7 FHIR terminology release')
    p.add_argument('path'); p.add_argument('--dsn',default=os.getenv('DATABASE_URL')); p.add_argument('--actor',default='hl7-release')
    a=p.parse_args()
    if not a.dsn: p.error('--dsn or DATABASE_URL is required')
    print(json.dumps(asyncio.run(import_release(a.path,a.dsn,actor=a.actor)),ensure_ascii=False,indent=2))
if __name__=='__main__': main()
