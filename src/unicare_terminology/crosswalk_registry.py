"""Governed cross-terminology mapping registry (item 1②).

Holds ``(from_system, from_code) -> [target Coding]`` mappings and answers two
questions the coding normalizer needs:

* :meth:`CrosswalkRegistry.map_code` — direct targets for one coding.
* :meth:`CrosswalkRegistry.resolve` — transitive closure (A->B->C) bounded by
  ``MAX_TRANSITIVE_DEPTH`` and ``MIN_CHAIN_CONFIDENCE`` from the §14
  ``ontology_alignment`` constants, so a chained mapping cannot silently drift
  arbitrarily far or below the agreed confidence floor.

The registry does not vendor any licensed vocabulary; it is populated from a
:class:`~packages.medical.terminology.loader.CrosswalkLoader` (see module
docstring there). ``default_registry()`` returns one seeded from the shipped
public-domain file — the always-available fallback.
"""

from __future__ import annotations

from dataclasses import dataclass

from unicare_terminology.models import Coding, CodingCrosswalk
from unicare_terminology.constants import (
    MAX_TRANSITIVE_DEPTH,
    MIN_CHAIN_CONFIDENCE,
)


@dataclass(frozen=True)
class CrosswalkEntry:
    """One governed mapping: a source code -> one or more target codings.

    ``aliases`` (optional): list of name strings (e.g. ["Bevacizumab", "贝伐珠单抗"])
    that resolve to this entry's (from_system, from_code). Used by the terminology
    name lookup to map LLM-extracted entity names to preferred codes.
    """

    from_system: str
    from_code: str
    targets: tuple[Coding, ...]
    mapping_source: str
    confidence: float = 1.0
    aliases: tuple[str, ...] = ()


class CrosswalkRegistry:
    """Indexed, transitively-resolvable cross-terminology mappings."""

    def __init__(self) -> None:
        # (norm_system, code) -> list of (target Coding, mapping_source, confidence)
        self._index: dict[tuple[str, str], list[tuple[Coding, str, float]]] = {}

    # -- population -------------------------------------------------------

    def add_entry(self, entry: CrosswalkEntry) -> None:
        key = (Coding.normalize_system(entry.from_system), entry.from_code)
        bucket = self._index.setdefault(key, [])
        for target in entry.targets:
            bucket.append((target, entry.mapping_source, entry.confidence))

    def load_from(self, loader) -> list[str]:
        """Populate from a :class:`CrosswalkLoader`; return load problems."""
        entries, problems = loader.load()
        for entry in entries:
            self.add_entry(entry)
        return problems

    @property
    def size(self) -> int:
        return sum(len(v) for v in self._index.values())

    # -- query ------------------------------------------------------------

    def map_code(self, system: str, code: str) -> list[tuple[Coding, str, float]]:
        """Direct (depth-1) targets for ``(system, code)``; empty if unmapped."""
        return list(self._index.get((Coding.normalize_system(system), code), []))

    def resolve(
        self,
        system: str,
        code: str,
        *,
        target_system: str | None = None,
    ) -> list[CodingCrosswalk]:
        """Resolve crosswalks from ``(system, code)`` as :class:`CodingCrosswalk`s.

        Performs a bounded transitive walk (BFS) up to ``MAX_TRANSITIVE_DEPTH``
        hops; a chain is kept only while its *product* confidence stays at or above
        ``MIN_CHAIN_CONFIDENCE``. Each emitted crosswalk anchors on the original
        ``(system, code)`` so the audit record names the real origin, with the
        chain's combined confidence. Cycles are pruned via a visited set.

        ``target_system`` (optional) filters the result to crosswalks landing in
        that code system.
        """
        origin = Coding(
            system=Coding.normalize_system(system), code=code, is_primary=True
        )
        want = Coding.normalize_system(target_system) if target_system else None

        out: list[CodingCrosswalk] = []
        seen_targets: set[tuple[str, str]] = set()
        # queue of (current_system, current_code, accumulated_confidence, depth, source)
        queue: list[tuple[str, str, float, int, str]] = [
            (origin.system, code, 1.0, 0, "")
        ]
        visited: set[tuple[str, str]] = {(origin.system, code)}

        while queue:
            cur_sys, cur_code, acc_conf, depth, _src = queue.pop(0)
            if depth >= MAX_TRANSITIVE_DEPTH:
                continue
            for target, mapping_source, conf in self.map_code(cur_sys, cur_code):
                chain_conf = acc_conf * conf
                if chain_conf < MIN_CHAIN_CONFIDENCE:
                    continue
                tkey = (Coding.normalize_system(target.system), target.code)
                if tkey in visited:
                    continue
                visited.add(tkey)
                if want is None or tkey[0] == want:
                    if tkey not in seen_targets:
                        seen_targets.add(tkey)
                        out.append(
                            CodingCrosswalk(
                                from_coding=origin,
                                to_coding=target,
                                mapping_source=mapping_source
                                if depth == 0
                                else f"{mapping_source}(transitive,d{depth + 1})",
                                confidence=round(chain_conf, 6),
                            )
                        )
                queue.append((tkey[0], target.code, chain_conf, depth + 1, mapping_source))
        return out


_DEFAULT: CrosswalkRegistry | None = None


def default_registry() -> CrosswalkRegistry:
    """Process-wide registry seeded from the public-domain fallback (lazy).

    A deployment that injects licensed tables should build its own
    :class:`CrosswalkRegistry` and ``load_from`` its loader rather than mutating
    this fallback.
    """
    global _DEFAULT
    if _DEFAULT is None:
        from unicare_terminology.loader import seed_loader

        reg = CrosswalkRegistry()
        reg.load_from(seed_loader())
        _DEFAULT = reg
    return _DEFAULT


__all__ = [
    "CrosswalkRegistry",
    "CrosswalkEntry",
    "default_registry",
]

# Resource-directory helpers used by the FHIR facade.
def _all_source_keys(self):
    return tuple(self._index.keys())
CrosswalkRegistry.source_keys = property(_all_source_keys)
