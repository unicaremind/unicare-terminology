from __future__ import annotations
import httpx
class TerminologyClient:
    def __init__(self,base_url:str,timeout:float=10): self.base_url=base_url.rstrip('/'); self.timeout=timeout
    def _get(self,path,params=None):
        with httpx.Client(timeout=self.timeout) as c:
            r=c.get(self.base_url+path,params=params); r.raise_for_status(); return r.json()
    def lookup(self,system,code,version=None): return self._get('/CodeSystem/$lookup',{'system':system,'code':code,'version':version})
    def validate_code(self,system,code,value_set=None,version=None): return self._get('/ValueSet/$validate-code',{'system':system,'code':code,'valueSet':value_set,'version':version})
    def expand(self,system=None,url=None,version=None): return self._get('/ValueSet/$expand',{'system':system,'url':url,'version':version})
    def translate(self,system,code,target_system=None,version=None): return self._get('/ConceptMap/$translate',{'system':system,'code':code,'targetSystem':target_system,'version':version})
    def changes(self,since=None,resource_type=None,version=None): return self._get('/changes',{'since':since,'resourceType':resource_type,'version':version})

    def codesystem_reference(self, system, version):
        """Retrieve an explicit global resource identity for caller-controlled pinning."""
        return self._get('/v1/terminology/codesystem-reference', {'system': system, 'version': version})

    def resolve_codes(self, request):
        """Resolve against a caller-pinned ref; never discover a replacement snapshot."""
        with httpx.Client(timeout=self.timeout) as client:
            response = client.post(self.base_url + '/v1/terminology/resolve-codes', json=request)
            response.raise_for_status()
            return response.json()

    def resolve_signed_codes(self, request):
        with httpx.Client(timeout=self.timeout) as client:
            response = client.post(self.base_url + '/v1/terminology/resolve-signed-codes', json=request)
            response.raise_for_status()
            return response.json()
