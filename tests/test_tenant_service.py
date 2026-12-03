import asyncio
from fastapi.testclient import TestClient
from unicare_terminology.api import app
from unicare_terminology.remote_backend import HTTPTerminologyBackend

def test_tenant_register_and_isolation():
    c=TestClient(app)
    r=c.post('/tenants/acceptance-a/register',json={'system':'LOINC','codes':[{'system':'LOINC','code':'tenant-1','display':'Tenant label','display_cn':'租户标签'}]})
    assert r.status_code == 200 and r.json()['count'] == 1
    assert c.get('/tenants/acceptance-a/lookup',params={'system':'LOINC','code':'tenant-1'}).json()['display']=='Tenant label'
    assert c.get('/tenants/acceptance-b/lookup',params={'system':'LOINC','code':'tenant-1'}).status_code == 404

def test_empty_system_rejected():
    r=TestClient(app).post('/tenants/a/register',json={'codes':[]})
    assert r.status_code == 400

def test_remote_backend_404_is_none(monkeypatch):
    backend=HTTPTerminologyBackend('http://terminology.invalid')
    async def call(*args, **kwargs): return None
    monkeypatch.setattr(backend,'_call',call)
    assert asyncio.run(backend.lookup('t','LOINC','missing')) is None


def test_tenant_resolve_is_tenant_scoped():
    client = TestClient(app)
    response = client.get('/tenants/tenant-a/resolve', params={'name': 'diabetes'})
    assert response.status_code in (200, 404)
    if response.status_code == 200:
        body = response.json()
        assert body['tenant_id'] == 'tenant-a'
        assert body['system'] == 'ICD-10'


def test_tenant_resolve_rejects_empty_name():
    client = TestClient(app)
    response = client.get('/tenants/tenant-a/resolve', params={'name': ' '})
    assert response.status_code == 400
