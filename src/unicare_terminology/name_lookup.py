"""Terminology name lookup — resolve drug/disease names to preferred codes.

Bridges the gap between LLM-extracted entity names (e.g. "贝伐珠单抗") and the
coding normalizer, which requires nodes to carry a ``*_code`` property. Without
this layer, an LLM that extracts ``Drug{name: "贝伐珠单抗"}`` produces a node
with no coding, and the high-risk admission gate rejects it.

The lookup is populated from the ``aliases`` field in crosswalk entries — each
alias maps to the entry's ``(from_system, from_code)``, which becomes the node's
preferred coding. Case-insensitive, whitespace-normalized.

Usage:
    lookup = TerminologyLookup()
    lookup.load_from(crosswalk_loader)
    coding = lookup.resolve_name("贝伐珠单抗", concept_key="drug")
    # -> Coding(system="RXNORM", code="253337", display="Bevacizumab")
"""

from __future__ import annotations

from dataclasses import dataclass

from unicare_terminology.models import Coding
from unicare_terminology.models import MEDICAL_CONCEPT_REGISTRY


@dataclass(frozen=True)
class NameEntry:
    """One name -> preferred coding mapping."""

    name: str  # normalized (lowercased, stripped)
    system: str
    code: str
    display: str | None = None


class TerminologyLookup:
    """Name-to-code lookup index for LLM-extracted entity names."""

    def __init__(self) -> None:
        # normalized_name -> list of (system, code, display)
        self._index: dict[str, list[NameEntry]] = {}

    def add_entry(self, entry: NameEntry) -> None:
        """Add a name alias mapping."""
        key = self._normalize_name(entry.name)
        self._index.setdefault(key, []).append(entry)

    def load_from(self, loader) -> None:
        """Populate from a CrosswalkLoader that yields entries with `aliases`.

        Registers BOTH ends of the crosswalk under each alias: the source coding
        and every target. That matters because a concept's Vault-stored property
        set is narrower than its coding set — ``medication`` persists only
        ``{ATC: atc_code}``, so a RxNorm-only registration is invisible to
        ``graph_node_to_codeable_concept`` and the high-risk gate still sees an
        uncoded node. Registering targets too lets ``resolve_name`` return the
        coding the concept can actually store (see ``vault_code_properties``).
        """
        entries, _ = loader.load()
        for entry in entries:
            aliases = getattr(entry, "aliases", ())
            if not aliases:
                continue
            for alias in aliases:
                self.add_entry(
                    NameEntry(
                        name=alias,
                        system=entry.from_system,
                        code=entry.from_code,
                        display=None,
                    )
                )
                for target in entry.targets:
                    self.add_entry(
                        NameEntry(
                            name=alias,
                            system=target.system,
                            code=target.code,
                            display=target.display,
                        )
                    )

    @staticmethod
    def _normalize_name(name: str) -> str:
        """Normalize name for case-insensitive, whitespace-agnostic lookup."""
        return name.strip().lower()

    def resolve_name(
        self, name: str, *, concept_key: str | None = None
    ) -> Coding | None:
        """Resolve a name to a Coding the concept can actually persist.

        With ``concept_key``, candidates are restricted to systems the concept
        declares, and a system listed in ``vault_code_properties`` is preferred
        over one that is merely admitted. That preference is the whole point: an
        enrichment writing a system Vault has no column for is dropped by
        ``graph_node_to_codeable_concept``, leaving the node uncoded and the
        high-risk gate still refusing it. For ``medication`` (primary RxNorm,
        stored ATC) this returns the ATC coding.

        Returns None when the name is unknown or no candidate is storable.
        """
        key = self._normalize_name(name)
        candidates = self._index.get(key, [])
        if not candidates:
            return None

        if concept_key:
            cdef = MEDICAL_CONCEPT_REGISTRY.get(concept_key)
            if cdef:
                allowed = {
                    Coding.normalize_system(s)
                    for s in [cdef.primary_system] + list(cdef.secondary_systems)
                    if s
                }
                if allowed:
                    candidates = [
                        c
                        for c in candidates
                        if Coding.normalize_system(c.system) in allowed
                    ]
                # Prefer a system Vault has a column for; fall back to the rest so
                # a concept with no bindings still resolves.
                storable = {
                    Coding.normalize_system(s)
                    for s in (cdef.vault_code_properties or {})
                }
                if storable:
                    preferred = [
                        c
                        for c in candidates
                        if Coding.normalize_system(c.system) in storable
                    ]
                    if preferred:
                        candidates = preferred

        if not candidates:
            return None

        entry = candidates[0]
        return Coding(
            system=Coding.normalize_system(entry.system),
            code=entry.code,
            display=entry.display,
            is_primary=True,  # This is the preferred code we're injecting
        )

    @property
    def size(self) -> int:
        return sum(len(v) for v in self._index.values())


_DEFAULT: TerminologyLookup | None = None


def default_lookup() -> TerminologyLookup:
    """Process-wide lookup, seeded from the public-domain crosswalk (lazy).

    ``UCV_CROSSWALK_PATH`` (colon-separated) layers deployment vocabularies on
    top of the seed — the vendored file only covers a handful of concepts, and a
    real corpus needs RxNorm/ATC at full scale, which is licensed data that must
    not live in this repo.

    EARLIER files win on name collisions, which is the opposite of what "layers
    on top" suggests: :meth:`TerminologyLookup.add_entry` appends and
    :meth:`resolve_name` returns ``candidates[0]``, so within one code system the
    FIRST registration of an alias is the one that resolves. A later file can add
    new names but cannot override an existing alias. Order the paths most
    authoritative first.

    An unreadable path is logged and skipped rather than raised: losing an
    enrichment hint degrades a high-risk node to "uncoded" (which the gate still
    catches), whereas crashing the worker would take down all ingestion.
    """
    global _DEFAULT
    if _DEFAULT is None:
        import logging
        import os

        from unicare_terminology.loader import (
            CrosswalkLoadError,
            YamlCrosswalkLoader,
            seed_loader,
        )

        lookup = TerminologyLookup()
        lookup.load_from(seed_loader())

        extra = os.environ.get("TERMINOLOGY_CROSSWALK_PATH") or os.environ.get("UCV_CROSSWALK_PATH", "")
        for raw in extra.split(":"):
            path = raw.strip()
            if not path:
                continue
            try:
                lookup.load_from(YamlCrosswalkLoader(path))
            except CrosswalkLoadError as exc:
                logging.getLogger(__name__).warning(
                    "terminology: skipping crosswalk %s (%s)", path, exc
                )
        _DEFAULT = lookup
    return _DEFAULT


__all__ = ["TerminologyLookup", "NameEntry", "default_lookup"]
