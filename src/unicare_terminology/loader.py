"""Pluggable loaders for cross-terminology mappings (item 1②).

A :class:`CrosswalkLoader` yields :class:`CrosswalkEntry` records that a
:class:`~packages.medical.terminology.crosswalk_registry.CrosswalkRegistry`
indexes. The split exists so a deployment can inject its *licensed* crosswalk
tables (UMLS / SNOMED CT / MeSH — none of which may be vendored here) by
implementing this interface, while the repo ships only a public-domain YAML seed.

Design notes
------------
* Loaders never raise on a single malformed row; they collect the row's problem
  and skip it, returning the problems alongside the good entries so a caller can
  surface them to the quality channel. A structurally unreadable *source*
  (missing file, non-mapping top level) raises :class:`CrosswalkLoadError` —
  that is a deployment misconfiguration, not data drift.
* Every loaded coding's system is checked against the admitted set; a non-admitted
  system is a skipped-row problem, not a crash.
"""

from __future__ import annotations

import abc
from pathlib import Path
from typing import Iterable

import yaml

from unicare_terminology.models import (
    Coding,
    is_admitted_system,
    resolve_atc_code,
    resolve_icd_system,
)
from unicare_terminology.crosswalk_registry import CrosswalkEntry


class CrosswalkLoadError(RuntimeError):
    """Raised when a crosswalk source is structurally unreadable (misconfig).

    Fail-closed for deployment errors (missing file, wrong top-level shape) so a
    silently-empty registry cannot masquerade as "no mappings".
    """

    def __init__(self, reason: str, *, reason_code: str = "crosswalk_source_unreadable") -> None:
        self.reason_code = reason_code
        super().__init__(reason)


class CrosswalkLoader(abc.ABC):
    """Source of cross-terminology mapping entries."""

    @abc.abstractmethod
    def load(self) -> tuple[list[CrosswalkEntry], list[str]]:
        """Return ``(entries, problems)``.

        ``problems`` lists per-row issues (skipped rows); an empty list means a
        clean load. Implementations raise :class:`CrosswalkLoadError` only when
        the *source itself* cannot be read.
        """
        raise NotImplementedError


def _entries_from_mapping_rows(rows: object) -> tuple[list[CrosswalkEntry], list[str]]:
    """Parse a list of mapping rows (shared by file/string YAML loaders)."""
    entries: list[CrosswalkEntry] = []
    problems: list[str] = []
    if not isinstance(rows, list):
        raise CrosswalkLoadError(
            f"'mappings' must be a list, got {type(rows).__name__}"
        )
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            problems.append(f"row {i}: not a mapping, skipped")
            continue
        from_system = row.get("from_system")
        from_code = row.get("from_code")
        targets_raw = row.get("to")
        mapping_source = row.get("mapping_source")
        if not (from_system and from_code and targets_raw and mapping_source):
            problems.append(
                f"row {i}: missing from_system/from_code/to/mapping_source, skipped"
            )
            continue
        # ICD-10-CN rows declare plain ICD_10; attribute them by code shape so a
        # national code is never presented as a validatable WHO ICD-10 coding.
        norm_from = resolve_icd_system(str(from_system), str(from_code))
        if norm_from == "ATC":
            norm_from, from_code = resolve_atc_code(str(from_code))
        if not is_admitted_system(norm_from):
            problems.append(
                f"row {i}: from_system {from_system!r} not admitted, skipped"
            )
            continue
        confidence = float(row.get("confidence", 1.0))
        targets: list[Coding] = []
        bad_target = False
        for t in targets_raw if isinstance(targets_raw, list) else []:
            if not isinstance(t, dict) or not t.get("system") or t.get("code") is None:
                problems.append(f"row {i}: malformed target {t!r}, row skipped")
                bad_target = True
                break
            norm_to = resolve_icd_system(str(t["system"]), str(t["code"]))
            target_code = str(t["code"])
            if norm_to == "ATC":
                norm_to, target_code = resolve_atc_code(target_code)
            if not is_admitted_system(norm_to):
                problems.append(
                    f"row {i}: target system {t['system']!r} not admitted, row skipped"
                )
                bad_target = True
                break
            targets.append(
                Coding(system=norm_to, code=target_code, display=t.get("display"))
            )
        if bad_target or not targets:
            continue
        # Extract aliases (optional) for name lookup
        aliases_raw = row.get("aliases", [])
        aliases = tuple(str(a) for a in aliases_raw if a) if isinstance(aliases_raw, list) else ()
        entries.append(
            CrosswalkEntry(
                from_system=norm_from,
                from_code=str(from_code),
                targets=tuple(targets),
                mapping_source=str(mapping_source),
                confidence=confidence,
                aliases=aliases,
            )
        )
    return entries, problems


class YamlCrosswalkLoader(CrosswalkLoader):
    """Load crosswalk entries from a YAML file with a ``mappings:`` list.

    See ``data/crosswalk_seed_public.yaml`` for the expected shape.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def load(self) -> tuple[list[CrosswalkEntry], list[str]]:
        if not self._path.is_file():
            raise CrosswalkLoadError(f"crosswalk file not found: {self._path}")
        try:
            data = yaml.safe_load(self._path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:  # pragma: no cover - defensive
            raise CrosswalkLoadError(f"invalid YAML in {self._path}: {exc}") from exc
        if not isinstance(data, dict):
            raise CrosswalkLoadError(
                f"crosswalk file top level must be a mapping: {self._path}"
            )
        return _entries_from_mapping_rows(data.get("mappings", []))


def seed_loader() -> YamlCrosswalkLoader:
    """Loader for the shipped public-domain seed (the always-available fallback)."""
    seed = Path(__file__).parent / "data" / "crosswalk_seed_public.yaml"
    return YamlCrosswalkLoader(seed)


__all__ = [
    "CrosswalkLoader",
    "YamlCrosswalkLoader",
    "CrosswalkLoadError",
    "seed_loader",
]
