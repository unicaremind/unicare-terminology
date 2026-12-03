"""Static, data-driven ICD-10 → MDC terminology backend for the CHS-DRG grouper.

The DRGGrouper accepts an optional ``terminology_backend`` (P0-1.3): when present,
MDC assignment uses ``await backend.lookup(tenant_id, "ICD-10", code)`` and reads
the result's ``parent_code`` as the MDC chapter, instead of the grouper's built-in
regex chapter table. This module provides a duck-typed backend that actually
populates that mapping, so the hook stops being a no-op.

WHY THIS EXISTS (honest scope):
  The repo ships the TerminologyServiceBackend protocol + a PostgreSQL impl, but
  no authoritative ICD-10 国临版 MDC dataset is loaded (the in-memory backend
  registers ICD-10 codes with parent_code=None, so wiring it would be a no-op;
  the PG 26k-code import pipeline is unimplemented). This StaticTerminologyBackend
  is a structured, IO-free, data-driven mapping — strictly finer than the
  grouper's bare chapter table because it supports prefix-specific overrides —
  that makes the terminology hook genuinely take effect today.

  It is NOT the authoritative national terminology library. When a real source
  (PostgreSQLTerminologyBackend with the 国临版 import, or a NATS terminology
  service) is available, inject THAT instead — the grouper and the claim-service
  caller need no change, because this backend already matches the duck-typed
  ``lookup`` contract (returns an object with ``.parent_code``).

§4.1: pure SDK module, zero kernel import, injected by the service.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional, Tuple


@dataclass(frozen=True)
class _Term:
    """Minimal duck-typed terminology result. ``parent_code`` carries the MDC
    chapter the grouper reads (matches TerminologyCode.parent_code shape)."""
    system: str
    code: str
    parent_code: Optional[str] = None


# ICD-10 chapter letter → MDC code. Baseline mirrors the grouper's internal
# _ICD10_TO_MDC so behaviour is at least as correct as the bare chapter table.
_CHAPTER_TO_MDC: dict[str, str] = {
    "A": "S", "B": "S",   # Infectious & parasitic
    "C": "R",             # Malignant neoplasms
    "D": "Q",             # Blood / immune (D50–D89); D00–D48 neoplasms handled by prefix below
    "E": "K",             # Endocrine / metabolic
    "F": "T",             # Mental
    "G": "B",             # Nervous
    "H": "B",             # Eye / ear (simplified → nervous)
    "I": "F",             # Circulatory
    "J": "E",             # Respiratory
    "K": "G",             # Digestive
    "L": "J",             # Skin
    "M": "I",             # Musculoskeletal
    "N": "L",             # Genitourinary
    "O": "O",             # Pregnancy / childbirth
    "P": "P",             # Perinatal
    "Q": "B",             # Congenital (simplified → nervous)
    "R": "X",             # Symptoms / signs (simplified → factors)
    "S": "V",             # Injury
    "T": "V",             # Poisoning / external
    "Z": "X",             # Health-status factors
}

# Prefix-specific overrides (more specific than the chapter letter). Ordered most-
# specific first by the resolver. Illustrative, structured for override — a
# deployment replaces/extends this (or swaps in an authoritative backend).
# Examples encode known chapter-internal MDC splits:
#   D00–D48 in-situ/benign neoplasms route to the neoplasm MDC (R), unlike the
#   D50–D89 blood disorders (Q) the chapter letter would give.
_PREFIX_TO_MDC: List[Tuple[str, str]] = [
    ("D0", "R"), ("D1", "R"), ("D2", "R"), ("D3", "R"), ("D4", "R"),  # D00–D48 neoplasms → R
    ("O", "O"),   # obstetric (explicit, keeps O even as prefixes grow)
]

_ICD10_SYSTEMS = {"ICD-10", "ICD-10-CM", "ICD10"}


def _resolve_mdc(code: str) -> Optional[str]:
    """Resolve an ICD-10 code to an MDC chapter: most-specific prefix first,
    then the chapter letter, else None (grouper then falls back to its table)."""
    if not code:
        return None
    norm = code.strip().upper()
    if not norm:
        return None
    for prefix, mdc in _PREFIX_TO_MDC:
        if norm.startswith(prefix):
            return mdc
    return _CHAPTER_TO_MDC.get(norm[0])


class StaticTerminologyBackend:
    """Duck-typed terminology backend: ICD-10 → MDC via a structured static map.

    Matches the grouper's expected contract — ``await lookup(tenant_id, system,
    code)`` returning an object with ``.parent_code`` (the MDC), or None. Non
    ICD-10 systems return None (the backend does not interfere with them).
    """

    async def lookup(
        self, tenant_id: str, system: str, code: str
    ) -> Optional[_Term]:
        if not tenant_id:
            return None  # §8.1 — no tenant, no lookup
        if (system or "").strip() not in _ICD10_SYSTEMS:
            return None
        mdc = _resolve_mdc(code)
        if mdc is None:
            return None
        return _Term(system="ICD-10", code=code, parent_code=mdc)


__all__ = ["StaticTerminologyBackend"]
