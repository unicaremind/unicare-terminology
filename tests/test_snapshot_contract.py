import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest
from unicare_terminology import api
from unicare_terminology.snapshot_contract import reference, resolve, SnapshotError


def resource():
    return {"resourceType": "CodeSystem", "url": "urn:test:diagnosis", "version": "2026.1",
            "content": "complete", "status": "active", "concept": [
                {"code": "A", "concept": [{"code": "B"}]},
                {"code": "R", "property": [{"code": "inactive", "valueBoolean": True}]},
                {"code": "N", "property": [{"code": "abstract", "valueBoolean": True}]}]}


def request(value):
    return {"contract_version": "1.0", "tenant_id": "t1", "request_id": "r1",
            "terminology_ref": reference(value), "codes": ["A", "B", "R", "N", "X"]}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "database_enabled", lambda: False)
    monkeypatch.setattr(api.catalog, "data", {"resources": [resource()], "releases": [], "changes": []})
    return TestClient(api.app)


def test_real_api_reference_and_resolution(client):
    ref = client.get("/v1/terminology/codesystem-reference", params={"system": "urn:test:diagnosis", "version": "2026.1"})
    assert ref.status_code == 200
    payload = request(resource())
    assert payload['terminology_ref'] == ref.json()
    response = client.post("/v1/terminology/resolve-codes", json=payload)
    assert response.status_code == 200
    assert response.json()['tenant_id'] == 't1'
    assert [row['status'] for row in response.json()['results']] == ['active','active','retired','not_selectable','unknown']


@pytest.mark.parametrize('version', ['latest', 'active', 'CURRENT', 'missing'])
def test_no_latest_or_seed_fallback(client, version):
    response = client.get('/v1/terminology/codesystem-reference', params={'system':'urn:test:diagnosis','version':version})
    assert response.status_code in (404,422)


def test_same_version_content_tampering_rejected(client, monkeypatch):
    payload = request(resource())
    changed = resource(); changed['concept'][0]['display'] = 'changed'
    monkeypatch.setattr(api.catalog, 'data', {'resources':[changed]})
    response = client.post('/v1/terminology/resolve-codes', json=payload)
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'terminology_digest_mismatch'


@pytest.mark.parametrize('field,value', [('tenant_id',''),('tenant_id','t1\n'),('request_id',' '),('codes',['A','A']),('codes',['A']*257)])
def test_invalid_context_and_bounds_fail(client, field, value):
    payload=request(resource()); payload[field]=value
    assert client.post('/v1/terminology/resolve-codes',json=payload).status_code == 422


def test_partial_or_unpublished_resource_rejected():
    for field, value in [('content','fragment'),('status','draft')]:
        item=resource(); item[field]=value
        with pytest.raises(SnapshotError): reference(item)


def test_duplicate_or_unsupported_concept_semantics_rejected():
    item=resource(); item['concept'].append({'code':'A'})
    with pytest.raises(SnapshotError): resolve(item, request(item))
    item=resource(); item['concept'][0]['property']=[{'code':'status','valueCode':'uncertain'}]
    with pytest.raises(SnapshotError): resolve(item, request(item))


def test_database_path_pins_all_identity_fields(client, monkeypatch):
    monkeypatch.setattr(api, 'database_enabled', lambda: True)
    fetch=AsyncMock(return_value=[resource()]); monkeypatch.setattr(api, '_db_list',fetch)
    response=client.post('/v1/terminology/resolve-codes',json=request(resource()))
    assert response.status_code == 200
    fetch.assert_awaited_once_with('CodeSystem','urn:test:diagnosis','2026.1','active')
    wrong=resource(); wrong['version']='other'; fetch.return_value=[wrong]
    assert client.post('/v1/terminology/resolve-codes',json=request(resource())).status_code == 409


def test_vendor_contract_is_locked():
    root=Path(__file__).resolve().parents[1]
    raw=(root/'src/unicare_terminology/contracts/terminology-1.0.schema.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == json.loads((root/'contracts.lock.json').read_text())['sha256']


def test_backend_outage_does_not_fall_back_to_seed(client, monkeypatch):
    monkeypatch.setattr(api, 'database_enabled', lambda: True)
    monkeypatch.setattr(api, '_db_list', AsyncMock(side_effect=RuntimeError('private detail')))
    response=client.post('/v1/terminology/resolve-codes',json=request(resource()))
    assert response.status_code == 503
    assert response.json()['detail']['code'] == 'terminology_provider_unavailable'
    assert 'private detail' not in response.text
