import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest

from unicare_terminology import api
from unicare_terminology._terminology_attestation import verify_resolution, AttestationError, PURPOSE
from unicare_terminology.snapshot_contract import reference


@pytest.fixture
def signed(monkeypatch,tmp_path):
    resource={'resourceType':'CodeSystem','url':'urn:test:codes','version':'test-1',
              'content':'complete','status':'active','concept':[{'code':'A'}]}
    monkeypatch.setattr(api,'database_enabled',lambda:False)
    monkeypatch.setattr(api.catalog,'data',{'resources':[resource]})
    key=Ed25519PrivateKey.generate(); path=tmp_path/'ephemeral.pem'
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    path.chmod(0o600)
    for name,value in {'KEY_FILE':str(path),'KEY_ID':'ephemeral','ENVIRONMENT':'production','TTL_SECONDS':'300'}.items():
        monkeypatch.setenv('TERMINOLOGY_SIGNING_'+name,value)
    now=datetime.now(timezone.utc)
    trust={'schema_version':'1','revision':'test','environment':'production','audience':'unicare-openchs','max_lifetime_seconds':3600,
           'keys':[{'key_id':'ephemeral','issuer':'unicare-terminology','scheme':'Ed25519','status':'active','purposes':[PURPOSE],
                    'public_key_pem':key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode(),
                    'not_before':(now-timedelta(days=1)).isoformat(),'not_after':(now+timedelta(days=1)).isoformat()}]}
    request={'contract_version':'1.0','tenant_id':'t1','request_id':'r1','terminology_ref':reference(resource),'codes':['A']}
    return TestClient(api.app),request,trust,path


def test_real_endpoint_returns_verifiable_detached_response(signed):
    client,request,trust,_=signed
    response=client.post('/v1/terminology/resolve-signed-codes',json=request)
    assert response.status_code==200
    envelope=response.json()
    assert envelope['resolution']==client.post('/v1/terminology/resolve-codes',json=request).json()
    assert verify_resolution(envelope['resolution'],envelope['attestation'],trust)['verified']
    assert 'public_key_pem' not in envelope['attestation']
    from jsonschema import Draft202012Validator, FormatChecker
    schema=json.loads((Path(__file__).resolve().parents[1]/'src/unicare_terminology/contracts/terminology-attestation-1.schema.json').read_text())
    Draft202012Validator(schema,format_checker=FormatChecker()).validate(envelope)


@pytest.mark.parametrize('field,value',[('tenant_id','other'),('request_id','other'),('provider_version','other')])
def test_response_context_tampering_fails(signed,field,value):
    client,request,trust,_=signed; envelope=client.post('/v1/terminology/resolve-signed-codes',json=request).json()
    envelope['resolution'][field]=value
    with pytest.raises(AttestationError): verify_resolution(envelope['resolution'],envelope['attestation'],trust)


def test_cannot_sign_a_caller_supplied_resolution(signed):
    client,request,_,_=signed
    request['resolution']={'invented':'approved'}
    assert client.post('/v1/terminology/resolve-signed-codes',json=request).status_code==422


@pytest.mark.parametrize('setting,value',[('KEY_FILE','/missing/key'),('KEY_ID',''),('ENVIRONMENT',''),('TTL_SECONDS','0'),('TTL_SECONDS','3601')])
def test_missing_or_invalid_configuration_fails_closed(signed,monkeypatch,setting,value):
    client,request,_,_=signed
    monkeypatch.setenv('TERMINOLOGY_SIGNING_'+setting,value)
    response=client.post('/v1/terminology/resolve-signed-codes',json=request)
    assert response.status_code==503
    assert response.json()['detail']['code']=='terminology_signing_unavailable'
    assert '/missing/key' not in response.text


def test_symlink_signing_key_rejected(signed,monkeypatch,tmp_path):
    client,request,_,path=signed
    link=tmp_path/'link.pem'; link.symlink_to(path)
    monkeypatch.setenv('TERMINOLOGY_SIGNING_KEY_FILE',str(link))
    assert client.post('/v1/terminology/resolve-signed-codes',json=request).status_code==503


def test_revocation_expiry_test_scope_and_role_separation(signed,monkeypatch):
    client,request,trust,_=signed; envelope=client.post('/v1/terminology/resolve-signed-codes',json=request).json()
    revoked=copy.deepcopy(trust); revoked['keys'][0]['status']='revoked'
    with pytest.raises(AttestationError): verify_resolution(envelope['resolution'],envelope['attestation'],revoked)
    with pytest.raises(AttestationError): verify_resolution(envelope['resolution'],envelope['attestation'],trust,now=datetime.now(timezone.utc)+timedelta(hours=1))
    release=copy.deepcopy(trust); release['keys'][0]['purposes']=['openchs-release-approval']
    with pytest.raises(AttestationError): verify_resolution(envelope['resolution'],envelope['attestation'],release)
    monkeypatch.setenv('TERMINOLOGY_SIGNING_ENVIRONMENT','test')
    envelope=client.post('/v1/terminology/resolve-signed-codes',json=request).json()
    with pytest.raises(AttestationError): verify_resolution(envelope['resolution'],envelope['attestation'],trust)


def test_vendored_implementation_and_schema_are_locked():
    root=Path(__file__).resolve().parents[1]
    lock=json.loads((root/'contracts.lock.json').read_text())['attestation']
    for path,key in [('src/unicare_terminology/_terminology_attestation.py','module_sha256'),('src/unicare_terminology/contracts/terminology-attestation-1.schema.json','schema_sha256')]:
        assert hashlib.sha256((root/path).read_bytes()).hexdigest()==lock[key]


def test_key_id_alias_cannot_bypass_revocation(signed):
    client,request,trust,_=signed
    envelope=client.post('/v1/terminology/resolve-signed-codes',json=request).json()
    alias=copy.deepcopy(trust['keys'][0]); alias['key_id']='active-alias'
    trust['keys'][0]['status']='revoked'; trust['keys'].append(alias)
    envelope['attestation']['signature']['key_id']='active-alias'
    with pytest.raises(AttestationError): verify_resolution(envelope['resolution'],envelope['attestation'],trust)
