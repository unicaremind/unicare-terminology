import asyncio
from collections import Counter
from types import SimpleNamespace
import httpx
import pytest
from unicare_terminology.capability import (
    CapabilityExecution,
    CapabilityError,
    GovernedTerminology,
    HttpTerminologyAdapter,
    TerminologyRequest,
    TerminologyResponseError,
    TerminologyTimeoutError,
    TerminologyTransportError,
)

class Views:
    def current_view(self, tenant):
        return {"candidates": {"terminology.concept.resolve": {
            "candidate_id": "c1", "provider": "p", "status": "active",
            "metadata": {"provider_version": "v1", "contract_version": "c1"}}}}

class Adapter:
    async def resolve_concept(self, request, *, timeout, idempotency_key=None):
        return {"code": request.code, "system": request.system}

@pytest.mark.asyncio
async def test_port_result_and_receipt_metadata():
    execution = CapabilityExecution("t", trace_id="trace-1", request_id="request-1")
    result = await GovernedTerminology(Views(), {"p": Adapter()}).resolve_concept(
        TerminologyRequest("t", "ICD-10", "A01", version="2026"), execution)
    assert result.value["code"] == "A01"
    assert result.receipt.capability == "terminology.concept.resolve"
    assert result.receipt.tenant_id == "t"
    assert result.receipt.candidate_id == "c1"
    assert result.receipt.provider == "p"
    assert result.receipt.trace_id == "trace-1"
    assert result.receipt.request_id == "request-1"
    assert result.receipt.audit_ref == "audit:trace-1"
    assert result.receipt.elapsed_ms >= 0
    assert result.receipt.provider_version == "v1"
    assert result.receipt.contract_version == "c1"
    assert result.receipt.terminology_version == "2026"
    assert result.receipt.idempotency_key

@pytest.mark.asyncio
async def test_tenant_mismatch_fails_closed():
    with pytest.raises(CapabilityError, match="tenant identity"):
        await GovernedTerminology(Views(), {"p": Adapter()}).resolve_concept(
            TerminologyRequest("a", "ICD-10", "A01"), CapabilityExecution("b"))

@pytest.mark.asyncio
async def test_malformed_response_fails_closed():
    class Bad(Adapter):
        async def resolve_concept(self, request, *, timeout, idempotency_key=None): return {"display": "missing code"}
    with pytest.raises(TerminologyResponseError):
        await GovernedTerminology(Views(), {"p": Bad()}).resolve_concept(
            TerminologyRequest("t", "ICD-10", "A01"), CapabilityExecution("t"))

@pytest.mark.asyncio
async def test_timeout_is_typed():
    class Slow(Adapter):
        async def resolve_concept(self, request, *, timeout, idempotency_key=None): await asyncio.sleep(1)
    with pytest.raises(TerminologyTimeoutError):
        await GovernedTerminology(Views(), {"p": Slow()}, timeout=.01).resolve_concept(
            TerminologyRequest("t", "ICD-10", "A01"), CapabilityExecution("t"))


@pytest.mark.asyncio
async def test_http_adapter_propagates_tenant_timeout_and_idempotency():
    calls = []

    class Client:
        async def lookup(self, system, code, version=None, *, tenant_id, idempotency_key, timeout):
            calls.append((system, code, version, tenant_id, idempotency_key, timeout))
            return {"code": code}

    adapter = HttpTerminologyAdapter(Client())
    await adapter.resolve_concept(
        TerminologyRequest("tenant-a", "ICD-10", "A01"), timeout=2.5, idempotency_key="tenant-a:req-1")
    assert calls == [("ICD-10", "A01", None, "tenant-a", "tenant-a:req-1", 2.5)]


@pytest.mark.asyncio
async def test_http_adapter_retries_only_transient_transport_errors():
    calls = Counter()

    class FlakyClient:
        async def lookup(self, system, code, version=None, *, tenant_id, idempotency_key, timeout):
            calls["lookup"] += 1
            if calls["lookup"] == 1:
                request = httpx.Request("GET", "https://provider.example")
                raise httpx.ConnectError("connection reset", request=request)
            return {"code": code}

    result = await HttpTerminologyAdapter(FlakyClient(), retries=1).resolve_concept(
        TerminologyRequest("t", "ICD-10", "A01"), timeout=1, idempotency_key="t:req")
    assert result["code"] == "A01"
    assert calls["lookup"] == 2

    class InvalidClient:
        def __init__(self):
            self.calls = 0

        async def lookup(self, system, code, version=None, *, tenant_id, idempotency_key, timeout):
            self.calls += 1
            raise TypeError("client contract bug")

    invalid = InvalidClient()
    with pytest.raises(TerminologyTransportError, match="contract"):
        await HttpTerminologyAdapter(invalid, retries=3).resolve_concept(
            TerminologyRequest("t", "ICD-10", "A01"), timeout=1, idempotency_key="t:req")
    assert invalid.calls == 1


@pytest.mark.asyncio
async def test_http_adapter_does_not_retry_client_errors():
    class Client:
        def __init__(self):
            self.calls = 0

        async def lookup(self, system, code, version=None, *, tenant_id, idempotency_key, timeout):
            self.calls += 1
            request = httpx.Request("GET", "https://provider.example")
            response = httpx.Response(400, request=request)
            raise httpx.HTTPStatusError("bad request", request=request, response=response)

    client = Client()
    with pytest.raises(TerminologyTransportError):
        await HttpTerminologyAdapter(client, retries=3).resolve_concept(
            TerminologyRequest("t", "ICD-10", "A01"), timeout=1, idempotency_key="t:req")
    assert client.calls == 1


@pytest.mark.asyncio
async def test_http_adapter_requires_client_to_accept_governance_metadata():
    class LegacyClient:
        async def lookup(self, system, code, version=None):
            return {"code": code}

    with pytest.raises(TerminologyTransportError, match="contract"):
        await HttpTerminologyAdapter(LegacyClient()).resolve_concept(
            TerminologyRequest("t", "ICD-10", "A01"), timeout=1, idempotency_key="t:req")
