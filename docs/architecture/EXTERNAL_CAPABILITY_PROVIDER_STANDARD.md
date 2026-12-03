# External Capability Provider Standard

Status: Active  
Date: 2026-09-23  
Applies to: terminology service, Kernel integrations, Worker activities, and terminology providers

## Purpose

This service is a **Provider** for the business capability
`terminology.concept.resolve`. It is not a second Domain capability layer and
must not be called directly by Domain code when a Kernel capability binding is
available.

## Required call path

```text
Domain Activity / Agent
  -> TerminologyPort (injected at Worker bootstrap)
  -> Kernel governed capability implementation
  -> CapabilityRuntimeGatewayFactory / compiled TenantCapabilityView
  -> terminology provider adapter
  -> HTTP, SDK, job, or MCP transport
```

Domain code MUST import only the narrow `TerminologyPort`. It MUST NOT import
`httpx`, `TerminologyClient`, provider URLs, candidate registries, or Kernel
runtime objects. Ports are Activity runtime dependencies and are never placed
in Temporal Workflow input.

The Kernel implementation MUST validate tenant identity, resolve the capability
from the current compiled tenant view, enforce policy/admission/revocation and
freshness evidence, apply bounded timeout/retry rules, validate the response,
and return a receipt containing trace and audit references. Provider adapters
own transport conversion and provider-specific errors; they MUST NOT discover
candidates or bypass the gateway.

## Port and result

```python
class TerminologyPort(Protocol):
    async def resolve_concept(
        self, request: TerminologyRequest, execution: CapabilityExecution
    ) -> TerminologyResult: ...
```

`TerminologyRequest` and workflow inputs are JSON-serializable DTOs. The result
contains the validated provider value and a `ProviderReceipt` with candidate,
provider, tenant, trace, request, and audit identity.

## Naming and registration

The stable capability name is `terminology.concept.resolve`. Names MUST express
business intent and MUST NOT encode `http`, `grpc`, or `mcp`. Candidate/view
artifacts must carry provider identity, transport, contract and terminology
version, timeout/retry policy, and audit requirements.

## Adapter requirements

Every adapter MUST define request/response mapping, tenant propagation, bounded
timeouts, deterministic retry/idempotency behavior, output/schema validation,
provider/version metadata, and error mapping. Malformed responses and provider
unavailability fail closed for terminology decisions.

MCP may be added as an Agent-facing adapter for discovery, explanation, or
review. MCP MUST NOT be the only execution path for deterministic terminology,
clinical, coding, or payment decisions.

## Worker bootstrap

1. Load the authoritative compiled `TenantCapabilityView` and gateway factory.
2. Bind the pinned candidate from `TERMINOLOGY_CAPABILITY_CANDIDATE_ID`.
3. Construct the Kernel implementation and inject only `TerminologyPort`.
4. Reject startup when the candidate, view, or production executor registry is absent.
5. Keep Kernel context, clients, pools, and Ports out of Workflow inputs.
6. Test tenant mismatch, stale/revoked candidate, timeout/error, malformed output,
   and receipt/trace identity.

The current standalone adapter implementation is suitable for local tests. A
production Worker must use the UniCareOS production gateway and authoritative
tenant view; it must not silently fall back to a process-local approximation.

## Provider boundary

The terminology HTTP/FHIR API, PostgreSQL backend, and future MCP/SDK adapters
remain provider implementations below the gateway. They may be replaced without
changing Domain code or the capability name. Candidate activation, revocation,
lease expiry, and zero-restart provider lifecycle remain Kernel/Control Plane
responsibilities.
