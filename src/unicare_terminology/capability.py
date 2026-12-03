"""Kernel-facing terminology capability boundary.

The domain imports only :class:`TerminologyPort`.  Provider transports are
adapters below :class:`GovernedTerminology`, and candidate selection is made
from the compiled tenant view supplied at worker bootstrap.
"""
from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, runtime_checkable
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class CapabilityError(RuntimeError):
    """A governed capability invocation was rejected or failed closed."""

class TerminologyError(CapabilityError): pass
class TerminologyTransportError(TerminologyError): pass
class TerminologyTimeoutError(TerminologyTransportError): pass
class TerminologyResponseError(TerminologyError): pass
class TerminologyValidationError(TerminologyError): pass


class TerminologyProviderResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    resource_type: str | None = Field(default=None, alias="resourceType")
    system: str | None = None
    code: str
    display: str | None = None
    version: str | None = None

    @classmethod
    def validate_payload(cls, payload: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return cls.model_validate(payload).model_dump(by_alias=True, exclude_none=True)
        except ValidationError as exc:
            raise TerminologyResponseError("malformed terminology response") from exc


@dataclass(frozen=True)
class TerminologyRequest:
    tenant_id: str
    system: str
    code: str
    version: str | None = None


@dataclass(frozen=True)
class CapabilityExecution:
    tenant_id: str
    trace_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))


@dataclass(frozen=True)
class ProviderReceipt:
    capability: str
    tenant_id: str
    candidate_id: str
    provider: str
    trace_id: str
    request_id: str
    audit_ref: str
    elapsed_ms: float
    provider_version: str | None = None
    contract_version: str | None = None
    terminology_version: str | None = None
    idempotency_key: str | None = None


@dataclass(frozen=True)
class TerminologyResult:
    value: Mapping[str, Any]
    receipt: ProviderReceipt


@runtime_checkable
class TerminologyPort(Protocol):
    async def resolve_concept(
        self, request: TerminologyRequest, execution: CapabilityExecution
    ) -> TerminologyResult: ...


class TerminologyAdapter(Protocol):
    async def resolve_concept(self, request: TerminologyRequest, *, timeout: float, idempotency_key: str) -> Mapping[str, Any]: ...


def _field(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


class GovernedTerminology:
    """Kernel implementation of ``terminology.concept.resolve``."""

    capability = "terminology.concept.resolve"

    def __init__(self, view_store: Any, adapters: Mapping[str, TerminologyAdapter], *, timeout: float = 5.0):
        self.view_store, self.adapters, self.timeout = view_store, dict(adapters), timeout

    async def resolve_concept(self, request: TerminologyRequest, execution: CapabilityExecution) -> TerminologyResult:
        if not request.tenant_id or request.tenant_id != execution.tenant_id:
            raise CapabilityError("tenant identity mismatch")
        started = time.monotonic()
        view = self.view_store.current_view(request.tenant_id)
        candidate = self._candidate(view)
        candidate_id = str(_field(candidate, "candidate_id", _field(candidate, "id", "")))
        provider = str(_field(candidate, "provider", _field(candidate, "provider_id", "")))
        status = str(_field(candidate, "status", "active")).lower()
        if not candidate_id or not provider or status not in {"active", "enabled", "ready"}:
            raise CapabilityError("candidate is missing, revoked, or inactive")
        adapter = self.adapters.get(provider)
        if adapter is None:
            raise CapabilityError("provider adapter is not configured")
        timeout = float(_field(candidate, "timeout", self.timeout))
        idem = f"{request.tenant_id}:{execution.request_id}"
        try:
            value = await asyncio.wait_for(adapter.resolve_concept(request, timeout=timeout, idempotency_key=idem), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TerminologyTimeoutError("terminology provider timed out") from exc
        except TerminologyError:
            raise
        except Exception as exc:
            raise TerminologyTransportError("terminology provider failed") from exc
        if not isinstance(value, Mapping) or not value:
            raise TerminologyResponseError("malformed terminology response")
        value = TerminologyProviderResponse.validate_payload(value)
        metadata = _field(candidate, "metadata", {}) or {}
        receipt = ProviderReceipt(self.capability, request.tenant_id, candidate_id, provider,
                                 execution.trace_id, execution.request_id,
                                 f"audit:{execution.trace_id}", (time.monotonic() - started) * 1000,
                                 _field(metadata, "provider_version", _field(candidate, "provider_version")),
                                 _field(metadata, "contract_version", _field(candidate, "contract_version")),
                                 _field(metadata, "terminology_version", request.version or _field(candidate, "terminology_version")), idem)
        return TerminologyResult(value=value, receipt=receipt)

    @staticmethod
    def _candidate(view: Any) -> Any:
        candidates = _field(view, "candidates", {})
        if isinstance(candidates, Mapping):
            candidate = candidates.get("terminology.concept.resolve")
            if candidate is None:
                candidate = candidates.get("terminology")
        else:
            candidate = next((x for x in candidates if _field(x, "capability") == "terminology.concept.resolve"), None)
        if candidate is None:
            raise CapabilityError("capability is not compiled for tenant")
        return candidate


class HttpTerminologyAdapter:
    """Provider adapter; transport details stay below the capability boundary."""

    def __init__(self, client: Any, *, retries: int = 1, provider_version: str | None = None):
        if retries < 0:
            raise ValueError("retries must be non-negative")
        self.client, self.retries, self.provider_version = client, retries, provider_version

    async def resolve_concept(self, request: TerminologyRequest, *, timeout: float, idempotency_key: str | None = None) -> Mapping[str, Any]:
        fn = getattr(self.client, "lookup")
        if not idempotency_key:
            raise TerminologyValidationError("idempotency_key is required")
        for attempt in range(self.retries + 1):
            try:
                result = fn(
                    request.system,
                    request.code,
                    request.version,
                    tenant_id=request.tenant_id,
                    idempotency_key=idempotency_key,
                    timeout=timeout,
                )
                response = await result if inspect.isawaitable(result) else result
                if not isinstance(response, Mapping):
                    raise TerminologyResponseError("terminology provider returned a non-object response")
                return response
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500 or attempt >= self.retries:
                    raise TerminologyTransportError("terminology provider returned an HTTP error") from exc
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                if attempt >= self.retries:
                    error = TerminologyTimeoutError if isinstance(exc, httpx.TimeoutException) else TerminologyTransportError
                    raise error("terminology provider transport failed") from exc
            except TerminologyError:
                raise
            except Exception as exc:
                # Programming and client-contract errors are not made safer by retrying.
                raise TerminologyTransportError("terminology adapter contract failed") from exc
        raise TerminologyTransportError("terminology provider retries exhausted")


def require_candidate_binding(value: str | None, *, variable: str = "TERMINOLOGY_CAPABILITY_CANDIDATE_ID") -> str:
    if not value or not value.strip():
        raise RuntimeError(f"{variable} must be configured before worker startup")
    return value.strip()
