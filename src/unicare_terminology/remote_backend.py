"""HTTP client implementing the tenant terminology backend contract."""
from __future__ import annotations
import json, urllib.parse, urllib.request, urllib.error
from .tenant_backend import TerminologyServiceBackend, TerminologyCode, ValidationResult

class HTTPTerminologyBackend(TerminologyServiceBackend):
    def __init__(self, base_url: str, timeout: float = 5.0): self.base_url=base_url.rstrip('/'); self.timeout=timeout
    async def _call(self, method, path, payload=None):
        data=json.dumps(payload).encode() if payload is not None else None
        req=urllib.request.Request(self.base_url+path,data=data,method=method,headers={'content-type':'application/json'})
        import asyncio
        def run():
            try:
                with urllib.request.urlopen(req,timeout=self.timeout) as r: return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 404: return None
                raise
        return await asyncio.to_thread(run)
    async def lookup(self, tenant_id, system, code):
        q=urllib.parse.urlencode({'system':system,'code':code}); r=await self._call('GET',f'/tenants/{urllib.parse.quote(tenant_id,safe="")}/lookup?{q}')
        return TerminologyCode(**r) if r else None
    async def validate(self, tenant_id, system, code):
        q=urllib.parse.urlencode({'system':system,'code':code}); r=await self._call('GET',f'/tenants/{urllib.parse.quote(tenant_id,safe="")}/validate?{q}')
        return ValidationResult(**r)
    async def search_by_text(self, tenant_id, system, text, limit=5):
        q=urllib.parse.urlencode({'system':system,'text':text,'limit':limit}); rows=await self._call('GET',f'/tenants/{urllib.parse.quote(tenant_id,safe="")}/search?{q}')
        return [TerminologyCode(**x) for x in rows]
    async def bulk_register(self, tenant_id, system, codes):
        r=await self._call('POST',f'/tenants/{urllib.parse.quote(tenant_id,safe="")}/register',{'system':system,'codes':[x.__dict__ for x in codes]}); return int(r['count'])
    async def is_healthy(self):
        try: return (await self._call('GET','/health')).get('status') == 'ok'
        except Exception: return False
