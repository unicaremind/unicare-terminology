"""Prometheus endpoint and instrumentation tests."""
from __future__ import annotations

from fastapi.testclient import TestClient

from unicare_terminology.api import app


def test_metrics_endpoint_is_plain_get_not_mount():
    """A mounted sub-app 307-redirects and then trips auth; a plain route does not."""
    r = TestClient(app).get("/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers["content-type"]


def test_metrics_stays_anonymous(monkeypatch):
    """Prometheus scrapes without credentials, so /metrics must not need a token."""
    monkeypatch.setenv("TERMINOLOGY_AUTH_MODE", "zitadel")
    monkeypatch.setenv("ZITADEL_ISSUER", "https://auth.test.local")
    assert TestClient(app).get("/metrics").status_code == 200


def test_request_is_counted():
    c = TestClient(app)
    c.get("/health")
    body = c.get("/metrics").text
    assert "terminology_http_requests_total" in body
    assert 'route="/health"' in body


def test_rejected_requests_are_counted(monkeypatch):
    """Auth failures are the traffic worth alerting on; they must not be invisible."""
    monkeypatch.setenv("TERMINOLOGY_AUTH_MODE", "zitadel")
    monkeypatch.setenv("ZITADEL_ISSUER", "https://auth.test.local")
    c = TestClient(app)
    assert c.post("/tenants/t1/register", json={"system": "ICD-10", "codes": []}).status_code == 401
    body = c.get("/metrics").text
    assert 'status="401"' in body


def test_labels_use_route_template_not_raw_path():
    """Tenant ids in labels would make cardinality unbounded."""
    c = TestClient(app)
    c.get("/tenants/tenant-aaa/validate?system=ICD-10&code=E11.9")
    c.get("/tenants/tenant-bbb/validate?system=ICD-10&code=E11.9")
    body = c.get("/metrics").text
    assert "tenant-aaa" not in body and "tenant-bbb" not in body
    assert 'route="/tenants/{tenant_id}/validate"' in body


def test_backend_ready_gauge_exported():
    body = TestClient(app).get("/metrics").text
    assert "terminology_backend_ready" in body
    assert "terminology_global_codes" in body
