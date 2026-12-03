"""JetStream consumer helpers for terminology cache subscribers."""
from __future__ import annotations
import json, os
from dataclasses import dataclass
import httpx
@dataclass(frozen=True)
class TerminologyEvent:
    event_type:str; resource_type:str; url:str|None; version:str|None; status:str|None; occurred_at:str|None
    @classmethod
    def from_dict(cls,d): return cls(d.get('eventType',''),d.get('resourceType',''),d.get('url'),d.get('version'),d.get('status'),d.get('occurredAt'))
class TerminologySync:
    def __init__(self,service_url:str): self.service_url=service_url.rstrip('/')
    def fetch_release(self,version:str|None=None):
        with httpx.Client(timeout=30) as c:
            r=c.get(f'{self.service_url}/packages/{version or "active"}'); r.raise_for_status(); return r.json()
    def apply_event(self,event:TerminologyEvent): return self.fetch_release(event.version)
async def consume(subject_prefix='terminology',durable='terminology-cache',stream='TERMINOLOGY',servers=None,service_url=None,handler=None):
    from nats.aio.client import Client
    nc=Client(); await nc.connect(servers or os.getenv('NATS_URL','nats://localhost:4222')); js=nc.jetstream()
    try: await js.add_stream(name=stream,subjects=[f'{subject_prefix}.>'])
    except Exception: pass
    sub=await js.pull_subscribe(f'{subject_prefix}.>',durable=durable,stream=stream)
    while True:
        msgs=await sub.fetch(10,timeout=1)
        for msg in msgs:
            event=TerminologyEvent.from_dict(json.loads(msg.data))
            if handler: await handler(event)
            await msg.ack()
