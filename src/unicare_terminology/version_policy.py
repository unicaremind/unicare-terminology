"""Terminology version governance (item 1③).

Code systems retire and supersede codes across versions (the canonical example:
the ICD-10 -> ICD-11 migration). The shared ``Coding`` model already carries the
per-code ``status``/``valid_from``/``valid_to`` primitives; what was missing is a
*governed map* of which codes are retired and what replaces them, plus an
ingestion-time check that uses it.

:class:`TerminologyVersionMap` is that map. It answers:

* :meth:`is_retired` — is ``(system, code)`` known-retired?
* :meth:`successor_for` — the replacement coding, if one is registered.
* :meth:`check` — produce a :class:`VersionFinding` for a coding (clean,
  retired-no-successor, or retired-with-successor).

Enforcement is soft by default (a finding feeds the quality channel). The
high-risk admission gate (item 1④) escalates a retired-code finding to a block;
that policy lives in the normalizer, not here, so this module stays a pure map.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

from unicare_terminology.models import Coding, CodingStatus


@dataclass(frozen=True)
class VersionFinding:
    """Outcome of checking one coding against the version map."""

    system: str
    code: str
    retired: bool
    successor: Optional[Coding] = None
    reason_code: str = ""
    detail: str = ""

    @property
    def clean(self) -> bool:
        return not self.retired


class TerminologyVersionMap:
    """Governed retired-code -> successor map across terminology versions."""

    def __init__(self) -> None:
        # (norm_system, code) -> (successor Coding | None, migration_source, detail)
        self._retired: dict[
            tuple[str, str], tuple[Optional[Coding], str, str]
        ] = {}

    def add_retirement(
        self,
        system: str,
        code: str,
        *,
        successor: Optional[Coding] = None,
        migration_source: str = "",
        detail: str = "",
    ) -> None:
        self._retired[(Coding.normalize_system(system), code)] = (
            successor,
            migration_source,
            detail,
        )

    def load_from_file(self, path: str | Path) -> list[str]:
        """Load retirements from a YAML file; return per-row problems.

        Expected shape::

            retirements:
              - system: ICD_10
                code: "I10"
                successor: {system: ICD_11, code: "BA00", display: "..."}
                migration_source: "WHO-ICD10-ICD11-2024"

        Note ``ICD_11`` is illustrative; only admitted systems are accepted for
        the successor, and an unknown successor system is reported and dropped
        (the retirement is still recorded, just without a successor).
        """
        from unicare_terminology.models import is_admitted_system

        p = Path(path)
        problems: list[str] = []
        data = yaml.safe_load(p.read_text(encoding="utf-8")) if p.is_file() else None
        if not isinstance(data, dict):
            return [f"version map file unreadable or empty: {p}"]
        for i, row in enumerate(data.get("retirements", []) or []):
            if not isinstance(row, dict) or not row.get("system") or not row.get("code"):
                problems.append(f"row {i}: missing system/code, skipped")
                continue
            succ = None
            sr = row.get("successor")
            if isinstance(sr, dict) and sr.get("system") and sr.get("code") is not None:
                norm = Coding.normalize_system(str(sr["system"]))
                if is_admitted_system(norm):
                    succ = Coding(system=norm, code=str(sr["code"]), display=sr.get("display"))
                else:
                    problems.append(
                        f"row {i}: successor system {sr['system']!r} not admitted, "
                        "retirement kept without successor"
                    )
            self.add_retirement(
                str(row["system"]),
                str(row["code"]),
                successor=succ,
                migration_source=str(row.get("migration_source", "")),
                detail=str(row.get("detail", "")),
            )
        return problems

    def is_retired(self, system: str, code: str) -> bool:
        return (Coding.normalize_system(system), code) in self._retired

    def successor_for(self, system: str, code: str) -> Optional[Coding]:
        entry = self._retired.get((Coding.normalize_system(system), code))
        return entry[0] if entry else None

    def check(self, coding: Coding) -> VersionFinding:
        """Check one coding for retirement (by map membership or its own status)."""
        norm = Coding.normalize_system(coding.system)
        entry = self._retired.get((norm, coding.code))
        if entry is not None:
            successor, source, detail = entry
            return VersionFinding(
                system=norm,
                code=coding.code,
                retired=True,
                successor=successor,
                reason_code="coding_retired_code_used",
                detail=(
                    f"{norm}:{coding.code} retired"
                    + (f" -> successor {successor.system}:{successor.code}" if successor else " (no successor registered)")
                    + (f" [{source}]" if source else "")
                    + (f" {detail}" if detail else "")
                ),
            )
        # No map entry: fall back to the coding's self-asserted lifecycle status.
        if coding.status is CodingStatus.RETIRED:
            return VersionFinding(
                system=norm,
                code=coding.code,
                retired=True,
                successor=None,
                reason_code="coding_retired_code_used",
                detail=f"{norm}:{coding.code} carries status=retired",
            )
        return VersionFinding(system=norm, code=coding.code, retired=False)

    @property
    def size(self) -> int:
        return len(self._retired)


_DEFAULT: TerminologyVersionMap | None = None


def default_version_map() -> TerminologyVersionMap:
    """Process-wide version map seeded from the shipped migration file (lazy)."""
    global _DEFAULT
    if _DEFAULT is None:
        vm = TerminologyVersionMap()
        seed = Path(__file__).parent / "data" / "version_migrations.yaml"
        if seed.is_file():
            vm.load_from_file(seed)
        _DEFAULT = vm
    return _DEFAULT


__all__ = [
    "TerminologyVersionMap",
    "VersionFinding",
    "default_version_map",
]
