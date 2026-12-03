"""NATS/JetStream publication adapter (optional dependency)."""
from __future__ import annotations
import asyncio, json, os
class NATSPublisher:
    def __init__(self, servers: str|None=None, subject_prefix: str='terminology', jetstream: bool=True):
        self.servers=servers or os.getenv('NATS_URL','nats://localhost:4222'); self.prefix=subject_prefix.rstrip('.'); self.use_jetstream=jetstream; self._nc=None; self._js=None
    def _subject(self,event):
        kind=event.get('resourceType','resource').lower(); action=event.get('eventType','updated').split('.')[-1].lower()
        return f'{self.prefix}.{kind}.{action}'
    async def connect(self):
        from nats.aio.client import Client
        self._nc=Client(); await self._nc.connect(self.servers)
        if self.use_jetstream:
            self._js=self._nc.jetstream()
            try: await self._js.add_stream(name='TERMINOLOGY',subjects=[f'{self.prefix}.>'])
            except Exception: pass
    async def publish_async(self,event):
        if self._nc is None: await self.connect()
        payload=json.dumps(event,ensure_ascii=False).encode()
        if self._js: await self._js.publish(self._subject(event),payload)
        else: await self._nc.publish(self._subject(event),payload)
    def publish(self,event):
        try: asyncio.get_running_loop()
        except RuntimeError: asyncio.run(self.publish_async(event))
        else: raise RuntimeError('NATSPublisher.publish called inside an event loop; use publish_async')
