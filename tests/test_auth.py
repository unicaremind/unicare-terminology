"""Write-endpoint authorization tests.

Signs tokens with a locally generated RSA key and stubs the JWKS cache, so no
Zitadel instance is needed. The point of these tests is the tenant-binding rule:
a valid token must not be able to write another tenant's terminology.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from jose import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from unicare_terminology import auth

ISSUER = "https://auth.test.local"
AUDIENCE = "test-project"
KID = "test-key-1"


@pytest.fixture
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def client(monkeypatch, signing_key):
    from jose import jwk

    monkeypatch.setenv("ZITADEL_ISSUER", ISSUER)
    monkeypatch.setenv("ZITADEL_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("TERMINOLOGY_AUTH_MODE", "zitadel")

    from cryptography.hazmat.primitives import serialization
    pub_pem = signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pub_jwk = jwk.construct(pub_pem, algorithm="RS256").to_dict()
    pub_jwk["kid"] = KID

    # Stub discovery/JWKS so the tests never touch the network.
    async def fake_jwks():
        return {"keys": [pub_jwk]}

    monkeypatch.setattr(auth, "_jwks", fake_jwks)

    from unicare_terminology.api import app
    return TestClient(app)


def _token(signing_key, *, tenant="tenant-a", roles=None, aud=AUDIENCE, iss=ISSUER):
    from cryptography.hazmat.primitives import serialization
    pem = signing_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    import time
    claims = {
        "iss": iss, "sub": "user-1", "aud": aud,
        "iat": int(time.time()), "exp": int(time.time()) + 300,
    }
    if tenant:
        claims["urn:zitadel:iam:org:id"] = tenant
    if roles:
        claims["urn:zitadel:iam:org:project:roles"] = {r: {} for r in roles}
    return jwt.encode(claims, pem, algorithm="RS256", headers={"kid": KID})


_PAYLOAD = {"system": "ICD-10", "codes": [{"system": "ICD-10", "code": "A00.0", "display": "Cholera"}]}


def test_write_without_token_is_401(client):
    r = client.post("/tenants/tenant-a/register", json=_PAYLOAD)
    assert r.status_code == 401


def test_write_with_malformed_header_is_401(client):
    r = client.post("/tenants/tenant-a/register", json=_PAYLOAD,
                    headers={"Authorization": "Basic abc"})
    assert r.status_code == 401


def test_write_with_own_tenant_token_succeeds(client, signing_key):
    r = client.post("/tenants/tenant-a/register", json=_PAYLOAD,
                    headers={"Authorization": f"Bearer {_token(signing_key, tenant='tenant-a')}"})
    assert r.status_code == 200, r.text


def test_cross_tenant_write_is_403(client, signing_key):
    """The core privilege-escalation guard: valid token, wrong tenant."""
    r = client.post("/tenants/tenant-b/register", json=_PAYLOAD,
                    headers={"Authorization": f"Bearer {_token(signing_key, tenant='tenant-a')}"})
    assert r.status_code == 403
    assert "tenant" in r.json()["detail"].lower()


def test_token_without_org_claim_is_403(client, signing_key):
    r = client.post("/tenants/tenant-a/register", json=_PAYLOAD,
                    headers={"Authorization": f"Bearer {_token(signing_key, tenant=None)}"})
    assert r.status_code == 403


def test_global_write_requires_admin_role(client, signing_key):
    plain = _token(signing_key, tenant="tenant-a")
    r = client.post("/tenants/__global__/register", json=_PAYLOAD,
                    headers={"Authorization": f"Bearer {plain}"})
    assert r.status_code == 403

    admin = _token(signing_key, tenant="tenant-a", roles=["system_admin"])
    r = client.post("/tenants/__global__/register", json=_PAYLOAD,
                    headers={"Authorization": f"Bearer {admin}"})
    assert r.status_code == 200, r.text


def test_wrong_issuer_is_401(client, signing_key):
    r = client.post("/tenants/tenant-a/register", json=_PAYLOAD,
                    headers={"Authorization": f"Bearer {_token(signing_key, iss='https://evil.local')}"})
    assert r.status_code == 401


def test_wrong_audience_is_401(client, signing_key):
    r = client.post("/tenants/tenant-a/register", json=_PAYLOAD,
                    headers={"Authorization": f"Bearer {_token(signing_key, aud='other-project')}"})
    assert r.status_code == 401


def test_admin_endpoint_requires_admin_role(client, signing_key):
    body = {"resource": {"resourceType": "CodeSystem", "url": "http://x/cs", "version": "1", "status": "draft"}}
    r = client.post("/admin/resources", json=body,
                    headers={"Authorization": f"Bearer {_token(signing_key, tenant='tenant-a')}"})
    assert r.status_code == 403

    r = client.post("/admin/resources", json=body,
                    headers={"Authorization": f"Bearer {_token(signing_key, tenant='tenant-a', roles=['admin'])}"})
    assert r.status_code in (200, 201), r.text


def test_admin_auth_runs_before_body_validation(client):
    """An unauthenticated caller must get 401, not a 422 that leaks the schema."""
    r = client.post("/admin/resources", json={"wrong": "shape"})
    assert r.status_code == 401, r.text


def test_reads_stay_anonymous(client):
    """Scope decision: read endpoints must not regress into requiring a token."""
    assert client.get("/health").status_code == 200
    assert client.get("/tenants/tenant-a/validate?system=ICD-10&code=E11.9").status_code == 200


def test_auth_mode_none_disables_enforcement(client, monkeypatch):
    monkeypatch.setenv("TERMINOLOGY_AUTH_MODE", "none")
    assert client.post("/tenants/tenant-a/register", json=_PAYLOAD).status_code == 200
