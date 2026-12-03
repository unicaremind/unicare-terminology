"""Lightweight adapter exposing ``unicare-terminology`` as ``unicare_align.ports.TerminologyPort``.

Requires no hard dependency on ``unicare-align`` — satisfies
``unicare_align.ports.TerminologyPort`` structurally via::

    resolve(self, value: str, *, system: str, version: str) -> dict[str, Any]

Fail-closed guarantees:
- Empty ``value``, ``system``, or ``version`` raises ``ValueError``.
- Floating versions (``"active"``, ``"latest"``) are rejected to preserve
  deterministic replay across clinical AI pipelines.
- Missing ``display`` in the FHIR ``$lookup`` response raises ``ValueError``.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from unicare_terminology.client import TerminologyClient

FORBIDDEN_FLOATING_VERSIONS = frozenset({"active", "latest"})


def _parse_fhir_parameters(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a FHIR ``Parameters`` resource or flat lookup dict."""
    if payload.get("resourceType") != "Parameters":
        return dict(payload)
    out: dict[str, Any] = {}
    for param in payload.get("parameter") or ():
        if not isinstance(param, Mapping):
            continue
        name = str(param.get("name") or "").strip()
        if not name:
            continue
        for key in (
            "valueString",
            "valueCode",
            "valueUri",
            "valueInteger",
            "valueBoolean",
            "valueDecimal",
        ):
            if key in param:
                out[name] = param[key]
                break
    return out


class AlignTerminologyAdapter:
    """Adapts :class:`TerminologyClient` to ``unicare_align.ports.TerminologyPort``."""

    def __init__(self, client: TerminologyClient | Any) -> None:
        if client is None:
            raise ValueError("client is required")
        self._client = client

    @classmethod
    def from_base_url(cls, base_url: str, *, timeout: float = 10.0) -> "AlignTerminologyAdapter":
        return cls(TerminologyClient(base_url, timeout=timeout))

    def resolve(self, value: str, *, system: str, version: str) -> dict[str, Any]:
        """Resolve an exact ``(system, code, version)`` tuple via ``/CodeSystem/$lookup``."""
        code = str(value or "").strip()
        sys_uri = str(system or "").strip()
        ver = str(version or "").strip()
        if not code:
            raise ValueError("value (code) is required")
        if not sys_uri:
            raise ValueError("system is required")
        if not ver or ver.lower() in FORBIDDEN_FLOATING_VERSIONS:
            raise ValueError(
                f"explicit terminology version is required; got {version!r}"
            )

        raw = self._client.lookup(sys_uri, code, version=ver)
        if not isinstance(raw, Mapping):
            raise ValueError("terminology lookup response must be a mapping")
        parsed = _parse_fhir_parameters(raw)
        display = str(parsed.get("display") or "").strip()
        if not display:
            raise ValueError(f"terminology lookup returned no display for {sys_uri}|{code}@{ver}")

        resolved_version = str(parsed.get("version") or ver).strip()
        if resolved_version != ver:
            raise ValueError(
                f"terminology version mismatch for {sys_uri}|{code}: "
                f"expected {ver!r}, got {resolved_version!r}"
            )

        result: dict[str, Any] = {
            "system": sys_uri,
            "code": code,
            "version": resolved_version,
            "display": display,
        }
        for id_key in ("omop_concept_id", "concept_id"):
            val = parsed.get(id_key)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                result["concept_id"] = val
                break
        return result


def build_omop_concept_map(
    codings: Sequence[tuple[str, str]],
    *,
    adapter: AlignTerminologyAdapter,
    default_version: str,
    system_versions: Mapping[str, str] | None = None,
) -> dict[str, int]:
    """Resolve ``(system, code)`` pairs into a ``concept_map`` for ``unicare_align.fhir_to_omop``."""
    cmap: dict[str, int] = {}
    for system, code in codings:
        ver = (system_versions or {}).get(system, default_version)
        resolved = adapter.resolve(code, system=system, version=ver)
        cid = resolved.get("concept_id")
        if isinstance(cid, int) and cid > 0:
            cmap[f"{system}|{code}"] = cid
    return cmap


__all__ = [
    "AlignTerminologyAdapter",
    "FORBIDDEN_FLOATING_VERSIONS",
    "build_omop_concept_map",
]
