"""Import SNOMED CT / RxNorm / UMLS releases into the knowledge base (§19).

    python -m cli.terminology_import_cli list
    python -m cli.terminology_import_cli import --source gene \
        --path data/gene_alias_table.csv --db-url <url> --apply
    python -m cli.terminology_import_cli import --source snomed --path <release-dir>
    python -m cli.terminology_import_cli import --source rxnorm --path <rrf-dir> \
        --db-url <url> --apply
    python -m cli.terminology_import_cli import --source umls --path <release-dir> \
        --db-url <url> --apply
    python -m cli.terminology_import_cli crosswalk --path <owl-file> --out <yaml>
    python -m cli.terminology_import_cli atc-crosswalk --path <umls-release> \
        --out <yaml>
    python -m cli.terminology_import_cli project --source snomed --path <release-dir> \
        --db-url <url>

Explicit and offline by design, matching ``cli/cn_terminology_import_cli.py``:
these imports write hundreds of thousands of ACTIVE terms, which changes retrieval
behaviour for every query, so it is an operator action rather than something a
service does at startup. Default is dry-run — ``--apply`` is required to write.

The subcommands write to different places, which is why they are separate steps
rather than one "import everything":

* ``import``        → Postgres ``entity_registry`` (the §19 term table)
* ``project``       → Neo4j ``Concept`` nodes with IS_A / PART_OF edges. Not
  offered for ``gene``: that export is a flat symbol/alias table with no
  hierarchy, so projecting it would write 193k isolated nodes.
* ``crosswalk``     → a YAML file for ``UCV_CROSSWALK_PATH`` (RxNorm↔SNOMED, OWL)
* ``atc-crosswalk`` → a YAML file mapping RXCUI → ATC, from a UMLS release

Import order matters for ``umls``
---------------------------------
UMLS should be imported LAST, after SNOMED and RxNorm. All three write with
``upsert_authoritative_entities``, which keys on ``canonical_name``, so the last
importer to mention a name owns its row. 314,042 of UMLS's 942,641 concepts share
a canonical name with a row SNOMED or RxNorm already wrote, and UMLS's version of
that row is the better one: it carries the concept's aliases from every in-scope
vocabulary rather than from one release. Importing UMLS first and SNOMED second
would overwrite those merged alias sets with single-source ones.

``gene`` needs no ordering, because it does not play last-writer-wins at all.
44 gene symbols are already canonical names of clinical concepts — ``Coma``,
``Rest``, ``Ache``, ``air``, ``mica``, ``Furin`` and the ``SP1``-``SP9`` /
``ST2``-``ST20`` families — and rewriting those rows to ``entity_type='gene'``
would drop the disorder's aliases and make "patient in a coma" expand to a gene.
Ordering gene first would fix it only for a deployment that has not already run
SNOMED and UMLS, so instead the source is marked ``yield_to_existing``: it skips
any name another source already owns and keeps its 193,775 uncontested rows.
Verify after an import with::

    SELECT canonical_name, entity_type, attributes->>'source'
      FROM entity_registry WHERE canonical_name IN ('Coma', 'Rest', 'Ache');

Re-importing after an admission rule change
-------------------------------------------
``import`` skips a release whose checksum is already in ``ontology_import_log``.
That guard is about the FILES, so it does not notice a change in
``packages.external.snomed``'s admission rules: the release is byte-identical but
yields a different set of terms. ``--force`` re-runs it.

What ``--force`` does not do is remove rows admitted under the OLD rules. The
upsert is keyed on ``canonical_name``, so a term the new rules reject is simply
never mentioned again and stays ACTIVE — still matching queries. Tightening
admission therefore takes two steps, and the deletion is deliberately manual
because it is the only destructive one:

    DELETE FROM entity_registry
     WHERE attributes->>'source' = 'snomed_us_20260301'
       AND status = 'active'
       AND <the new rule's rejection predicate>;
"""
from __future__ import annotations

import argparse
import asyncio
import json as json_mod
import logging
import sys
import uuid
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

# Same batch size, and the same reason, as cli/cn_terminology_import_cli.py: each
# batch is committed, so an interrupted run leaves a prefix imported rather than
# nothing, and re-running is idempotent.
_BATCH = 500

# Imported from the parser rather than restated, so the CLI's advertised
# provenance and the value actually written to attributes.source cannot drift —
# the prefix check in packages.db.repositories keys on that value.
from packages.external.gene_terminology import PROVENANCE as _GENE_PROVENANCE

SOURCES: dict[str, dict] = {
    "snomed": {
        "provenance": "snomed_us_20260301",
        "code_key": "snomed_ct",
        "描述": "SNOMED CT US edition — 疾病 / 操作 / 临床发现 / 物质",
        "path_help": "release root (the directory containing Snapshot/)",
    },
    "rxnorm": {
        "provenance": "rxnorm_full_20260601",
        "code_key": "rxcui",
        "描述": "RxNorm 完整发布 — 成分 / 品牌 / 临床药品",
        "path_help": "the rrf/ directory containing RXNCONSO.RRF",
    },
    "umls": {
        "provenance": "umls_2026AA",
        "code_key": "cui",
        "描述": "UMLS Metathesaurus 2026AA — 19 个来源词表的跨词表别名",
        "path_help": "the release root or META/ directory containing MRCONSO.RRF",
    },
    "gene": {
        "provenance": _GENE_PROVENANCE,
        "code_key": "hgnc_id",
        "描述": "HGNC + NCBI Gene — 基因符号 / 长名 / 别名 / 曾用符号",
        "path_help": "the gene_alias_table.csv export (a file, not a directory)",
        # The only source here whose input is a single FILE. `project` is not
        # offered for it: the export carries no IS_A/PART_OF relationships, so
        # there is nothing to project (see packages.external.gene_terminology).
        "single_file": True,
        # Gene symbols overlap clinical vocabulary by coincidence, not by naming
        # the same thing, so this source never takes a row another one wrote.
        # See upsert_authoritative_entities' `yield_to_existing`.
        "yield_to_existing": True,
    },
}

#: Sources ``project`` can handle — those whose parser yields relationships.
PROJECTABLE = tuple(sid for sid, spec in SOURCES.items() if not spec.get("single_file"))


def _parse_terms(source: str, path: Path):
    """Return an iterator of TerminologyTerm for ``source``."""
    if source == "snomed":
        from unicare_terminology.importers.snomed import parse_snomed_release

        return parse_snomed_release(path)
    if source == "umls":
        from packages.external.umls import parse_umls_release

        return parse_umls_release(path)
    if source == "gene":
        from packages.external.gene_terminology import parse_gene_alias_table

        return parse_gene_alias_table(path)
    from unicare_terminology.importers.rxnorm import parse_rxnorm_release

    return parse_rxnorm_release(path)


def _parse_relationships(source: str, path: Path):
    """Return ``(edges, is_a_name, composition_rels)`` for ``source``."""
    if SOURCES[source].get("single_file"):
        raise ValueError(
            f"{source} carries no relationships to project — it is a flat "
            "symbol/alias export, so there is no hierarchy to build. Projecting "
            "it would write isolated Concept nodes."
        )
    if source == "snomed":
        from unicare_terminology.importers.snomed import COMPOSITION_RELS, parse_snomed_relationships

        return parse_snomed_relationships(path), "is_a", COMPOSITION_RELS
    if source == "umls":
        from packages.external.umls import COMPOSITION_RELS, parse_umls_relationships

        return parse_umls_relationships(path), "is_a", COMPOSITION_RELS
    from unicare_terminology.importers.rxnorm import COMPOSITION_RELS, parse_rxnorm_relations

    return parse_rxnorm_relations(path), "is_a", COMPOSITION_RELS


def _release_checksum(source: str, path: Path) -> str:
    """Checksum identifying the release, for the ``ontology_import_log`` entry.

    A release is a directory here, not a single file, so the checksum combines the
    per-file checksums of the files actually parsed. Hashing the whole tree would
    include the Refsets this importer does not read, making the checksum change
    (and the import look new) for a release whose parsed content is identical.
    """
    import hashlib

    from packages.external.ontology_import import compute_file_checksum

    if SOURCES[source].get("single_file"):
        # A single-file source needs no combining, but goes through the same
        # per-file helper so the log entry's checksum is comparable with the
        # directory sources'.
        return compute_file_checksum(path)
    if source == "snomed":
        from unicare_terminology.importers.snomed import release_files

        files = list(release_files(path))
    elif source == "umls":
        # MRCONSO + MRSTY are the two files the term import reads. MRREL is
        # excluded on purpose: it is 4.6GB, only the `project` subcommand reads it,
        # and hashing it would add ~40s to every `import` run — including the
        # dry-run — to detect a change that cannot affect the terms produced.
        from packages.external.umls import release_files as umls_release_files

        files = list(umls_release_files(path))
    else:
        files = [path / "RXNCONSO.RRF", path / "RXNREL.RRF", path / "RXNSAT.RRF"]

    combined = hashlib.sha256()
    for file_path in files:
        combined.update(compute_file_checksum(file_path).encode("ascii"))
    return combined.hexdigest()


async def _import(
    source: str, path: Path, session_factory, *, apply: bool, force: bool = False
) -> dict:
    spec = SOURCES[source]
    provenance = spec["provenance"]

    # Counted while streaming rather than materialized: SNOMED yields 385k terms and
    # holding them all to take a len() would cost more memory than the parse itself.
    parsed = 0
    aliases = 0
    batch: list[dict] = []
    totals = {"inserted": 0, "updated": 0, "skipped": 0}

    if not apply or session_factory is None:
        for term in _parse_terms(source, path):
            parsed += 1
            aliases += len(term.aliases)
        logger.info(
            "[DRY RUN] parsed %d terms (%d aliases) from %s. "
            "Pass --db-url and --apply to import.",
            parsed, aliases, source,
        )
        return {
            "source": source, "provenance": provenance,
            "terms_parsed": parsed, "aliases_parsed": aliases, "applied": False,
        }

    from packages.db.repositories import upsert_authoritative_entities
    from packages.external.ontology_import import OntologyRelease

    checksum = _release_checksum(source, path)
    release = OntologyRelease(
        source_id=source,
        release_version=provenance,
        file_path=path,
        checksum=checksum,
    )
    import_id = str(uuid.uuid4())
    logger.info("release checksum %s", checksum[:16])

    # The import log is written through the shared helpers so this importer's audit
    # trail matches the OBO ones (and the checksum idempotency check keeps working).
    logger_helper = _LogWriter()
    if not force and await logger_helper.already_imported(session_factory, release):
        logger.info(
            "%s %s already imported (checksum match) — nothing to do",
            source, provenance,
        )
        return {
            "source": source, "provenance": provenance,
            "already_imported": True, "applied": False,
        }
    await logger_helper.create(session_factory, import_id, release)

    async def flush() -> None:
        nonlocal batch
        if not batch:
            return
        async with session_factory() as session:
            counts = await upsert_authoritative_entities(
                session,
                terms=batch,
                source=provenance,
                yield_to_existing=spec.get("yield_to_existing", False),
            )
            await session.commit()
        for key, value in counts.items():
            totals[key] += value
        batch = []

    try:
        for term in _parse_terms(source, path):
            parsed += 1
            aliases += len(term.aliases)
            batch.append({
                "canonical_name": term.canonical_name,
                "entity_type": term.entity_type,
                "aliases": list(term.aliases),
                "attributes": term.attributes,
            })
            if len(batch) >= _BATCH:
                await flush()
                if parsed % (_BATCH * 20) == 0:
                    logger.info(
                        "  %d terms: inserted=%d updated=%d skipped=%d",
                        parsed, totals["inserted"], totals["updated"],
                        totals["skipped"],
                    )
        await flush()
    except Exception as exc:
        await logger_helper.finalize(
            session_factory, import_id, "failed", parsed, aliases, error=str(exc)
        )
        raise
    await logger_helper.finalize(session_factory, import_id, "ok", parsed, aliases)

    logger.info("import complete: %d terms parsed, %s", parsed, totals)
    return {
        "source": source, "provenance": provenance, "terms_parsed": parsed,
        "aliases_parsed": aliases, "applied": True, **totals,
    }


class _LogWriter:
    """Adapter onto ``OntologyImporter``'s import-log helpers.

    Those helpers are instance methods on the ABC, and this CLI does not go through
    an importer instance (the release parsers are plain functions, and
    ``import_to_db``'s per-row write path is far too slow for 385k terms — see the
    plan's note on ``upsert_authoritative_entities``). Subclassing just to reach
    them keeps the log format and the checksum idempotency identical instead of
    reimplementing both.
    """

    def __init__(self) -> None:
        from packages.external.ontology_import import OntologyImporter

        class _Adapter(OntologyImporter):
            source_id = "cli"

            async def fetch_release(self, target_dir):  # pragma: no cover - unused
                raise NotImplementedError

            def parse(self, release):  # pragma: no cover - unused
                raise NotImplementedError

        self._impl = _Adapter()

    async def already_imported(self, session_factory, release) -> bool:
        return await self._impl._already_imported(session_factory, release)

    async def create(self, session_factory, import_id: str, release) -> None:
        await self._impl._create_log_entry(session_factory, import_id, release)

    async def finalize(
        self, session_factory, import_id: str, status: str,
        terms: int, relations: int, error: str | None = None,
    ) -> None:
        await self._impl._finalize_log(
            session_factory, import_id, status, terms, relations, error=error
        )


async def _project(source: str, path: Path, db_url: str, tenant_id: str) -> dict:
    from packages.config import Settings
    from packages.db.session import make_engine, make_session_factory
    from packages.external.taxonomy_projection import TaxonomyProjector
    from packages.neo4j_client.client import Neo4jClient

    spec = SOURCES[source]
    settings = Settings()
    session_factory = make_session_factory(make_engine(db_url))
    edges, is_a_name, composition = _parse_relationships(source, path)

    client = Neo4jClient.connect(
        settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password
    )
    try:
        await client.verify_connectivity()
        stats = await TaxonomyProjector(client, tenant_id).project_relationships(
            session_factory,
            edges,
            code_key=spec["code_key"],
            source_prefix=spec["provenance"],
            is_a_relation=is_a_name,
            composition_relations=composition,
        )
    finally:
        await client.close()

    return {
        "source": source, "tenant": tenant_id, "concepts": stats.concepts,
        "is_a_edges": stats.is_a_edges, "part_of_edges": stats.part_of_edges,
        "skipped_dangling": stats.skipped_dangling,
    }


def _crosswalk(owl_path: Path, out_path: Path, version: str) -> dict:
    from unicare_terminology.importers.rxnorm_owl import (
        MAPPING_SOURCE,
        parse_owl_mappings,
        write_crosswalk_yaml,
    )

    mappings = parse_owl_mappings(owl_path)
    rows = write_crosswalk_yaml(mappings, out_path, version=version)
    named = sum(1 for m in mappings.values() if m.display)
    logger.info(
        "crosswalk written: %d mappings (%d with a display name). "
        "Load it with UCV_CROSSWALK_PATH=%s",
        rows, named, out_path,
    )
    return {
        "mapping_source": MAPPING_SOURCE, "rows": rows,
        "with_display": named, "out": str(out_path),
    }


#: ``mapping_source`` recorded on every row this writer emits, and the version
#: string's default. Named after the derivation rather than the release, because
#: what a later reader needs to know is that these came from a CUI join and not
#: from an ``ATN='ATC'`` attribute (there are none — see
#: ``packages.external.umls.parse_atc_crosswalk``).
_ATC_MAPPING_SOURCE = "umls-atc-by-cui"


def _atc_crosswalk(release: Path, out_path: Path, version: str) -> dict:
    """Write the RXCUI → ATC mapping a UMLS release carries, as a crosswalk YAML.

    Separate from ``crosswalk`` because it is a different mapping from a different
    input: ``crosswalk`` reads the RxNorm OWL pilot for RxNorm↔SNOMED, this reads
    MRCONSO for RXCUI→ATC. See ``packages.external.umls.parse_atc_crosswalk`` for
    why this release is the only place that mapping is derivable.

    The shape is ``packages.medical.terminology.loader.YamlCrosswalkLoader``'s, not
    one of this script's own choosing: a top-level ``mappings:`` LIST of
    ``{from_system, from_code, to: [{system, code, display}], mapping_source,
    confidence}``. That matters because the loader reads ``data.get("mappings", [])``
    and skips a file with any other top-level key **without raising** — the
    ``UCV_CROSSWALK_PATH`` docstring says an unreadable crosswalk is logged and
    skipped rather than crashing ingestion, so a wrongly-shaped file here loads
    zero entries and reports nothing. ``data/crosswalk_seed_public.yaml`` already
    carries RXCUI 1191 → B01AC06 by hand; this is that row at 3,107x scale.

    ``confidence`` is 1.0 and not a guess: an ATC code and an RxNorm ingredient
    sharing a CUI is the Metathesaurus's own assertion that they are the same
    substance, which is the strongest evidence a crosswalk row can have here.
    """
    import yaml

    from packages.external.umls import parse_atc_crosswalk

    mapping = parse_atc_crosswalk(release)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    rows = [
        {
            "from_system": "RXNORM",
            "from_code": rxcui,
            "to": [
                # display is the substance name shared by both sides of the join,
                # so it describes the ATC code as well as the RXCUI.
                {"system": "ATC", "code": code, "display": entry["name"]}
                for code in entry["atc"]
            ],
            # The field that makes the file useful rather than merely valid.
            # TerminologyLookup.load_from indexes ONLY aliases and skips an entry
            # without them, so codes alone give a crosswalk that loads cleanly,
            # reports its full row count, and resolves no name at all.
            "aliases": entry["aliases"],
            "mapping_source": _ATC_MAPPING_SOURCE,
            "confidence": 1.0,
            # Not read by the loader (it ignores unknown keys) but kept so a row
            # can be traced back to the concept it was derived from.
            "cui": entry["cui"],
        }
        for rxcui, entry in sorted(mapping.items(), key=lambda kv: int(kv[0]))
    ]
    payload = {"version": version, "mappings": rows}
    with out_path.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(payload, handle, allow_unicode=True, sort_keys=False)

    pairs = sum(len(row["to"]) for row in rows)
    names = sum(len(row["aliases"]) for row in rows)
    # A row with no aliases resolves nothing, so it is worth naming rather than
    # leaving for a reader to infer from a smaller-than-expected index.
    unresolvable = sum(1 for row in rows if not row["aliases"])
    logger.info(
        "ATC crosswalk written: %d RXCUIs, %d RXCUI->ATC pairs, %d resolvable "
        "names (%d rows carry no name and resolve nothing) -> %s. "
        "Load it with UCV_CROSSWALK_PATH=%s",
        len(rows), pairs, names, unresolvable, out_path, out_path,
    )
    return {
        "mapping_source": _ATC_MAPPING_SOURCE, "rxcuis": len(rows),
        "pairs": pairs, "names": names, "rows_without_names": unresolvable,
        "out": str(out_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command")

    list_cmd = sub.add_parser("list", help="List available sources")
    list_cmd.add_argument("--json", action="store_true", dest="json_out")

    import_cmd = sub.add_parser("import", help="Import a release into entity_registry")
    import_cmd.add_argument("--source", required=True, choices=sorted(SOURCES))
    import_cmd.add_argument("--path", required=True, type=Path, help="release location")
    import_cmd.add_argument("--db-url", default=None, help="Postgres URL")
    import_cmd.add_argument(
        "--apply", action="store_true",
        help="Actually write. Without it the run parses and reports only.",
    )
    import_cmd.add_argument(
        "--force", action="store_true",
        help=(
            "Re-import even though the release checksum already appears in "
            "ontology_import_log. The checksum answers 'have these FILES been "
            "imported', which is the wrong question after an admission rule "
            "changes: the release is byte-identical but the set of terms it "
            "yields is not. Safe because the write is an upsert keyed on "
            "canonical_name — rows this source owns are refreshed, hand-curated "
            "and reviewed rows are still skipped. It does NOT delete rows "
            "admitted under the old rules; see the note in the module docstring."
        ),
    )
    import_cmd.add_argument("--json", action="store_true", dest="json_out")

    project_cmd = sub.add_parser(
        "project", help="Project a release's relationships into the Neo4j graph"
    )
    # Restricted to sources that actually carry relationships, so `--source gene`
    # fails at parse time with the list of valid choices rather than after the
    # Neo4j connection is open.
    project_cmd.add_argument("--source", required=True, choices=sorted(PROJECTABLE))
    project_cmd.add_argument("--path", required=True, type=Path)
    project_cmd.add_argument("--db-url", required=True, help="Postgres URL (registry)")
    # Defaults to the deployment's configured tenant, NOT the literal "default".
    #
    # It used to be the literal, and the failure is silent in both directions:
    # every Neo4j Concept is tenant-scoped, so projecting into "default" while
    # retrieval resolves X-Tenant-ID to a real org id produces a complete,
    # correct-looking graph that no query can reach — and the run logs
    # "454,729 concepts, 700,968 IS_A" either way.
    #
    # This deployment still carries 456,056 such orphans under "default" from a
    # run that took the old default (383,894 snomed_ct + 72,058 rxcui nodes,
    # a full duplicate of the pre-UMLS projection). `packages.context` already
    # reads VAULT_DEFAULT_TENANT_ID for exactly this reason — "if the tenant ever
    # gets dropped upstream, retrieval then fails into a tenant that HAS corpus
    # instead of an empty one" — so the importer honours the same setting rather
    # than inventing a second notion of "default".
    from packages.context import DEFAULT_TENANT_ID as _CONFIGURED_TENANT

    project_cmd.add_argument(
        "--tenant",
        default=None,
        help=(
            "Tenant to project into. Defaults to VAULT_DEFAULT_TENANT_ID, which "
            f"currently resolves to {_CONFIGURED_TENANT!r} — the same fallback "
            "retrieval uses. Projecting into a tenant no query reads produces a "
            "complete-looking graph that is unreachable."
        ),
    )
    project_cmd.add_argument("--json", action="store_true", dest="json_out")

    cross_cmd = sub.add_parser(
        "crosswalk", help="Generate a RxNorm<->SNOMED crosswalk YAML from the OWL pilot"
    )
    cross_cmd.add_argument("--path", required=True, type=Path, help="the .owl file")
    cross_cmd.add_argument("--out", required=True, type=Path, help="YAML to write")
    cross_cmd.add_argument("--version", default="", help="version string (default: infer)")
    cross_cmd.add_argument("--json", action="store_true", dest="json_out")

    atc_cmd = sub.add_parser(
        "atc-crosswalk",
        help="Generate a RXCUI->ATC crosswalk YAML from a UMLS release",
    )
    atc_cmd.add_argument(
        "--path", required=True, type=Path,
        help="UMLS release root or META/ directory",
    )
    atc_cmd.add_argument("--out", required=True, type=Path, help="YAML to write")
    atc_cmd.add_argument("--version", default="umls_2026AA", help="version string")
    atc_cmd.add_argument("--json", action="store_true", dest="json_out")

    args = parser.parse_args()

    if args.command == "list":
        items = [
            {"id": sid, "provenance": spec["provenance"],
             "code_key": spec["code_key"], "description": spec["描述"],
             "path": spec["path_help"],
             # Which subcommands apply, so `project --source gene` is not
             # discovered to be unsupported by trying it.
             "projectable": sid in PROJECTABLE}
            for sid, spec in SOURCES.items()
        ]
        if args.json_out:
            print(json_mod.dumps(items, ensure_ascii=False, indent=2))
        else:
            for item in items:
                print(f"  {item['id']:8s} {item['description']}")
                print(f"           provenance={item['provenance']}")
                print(f"           --path {item['path']}")
                if not item["projectable"]:
                    print("           (import only — no relationships to project)")
        return

    if args.command == "import":
        if not args.path.exists():
            logger.error("path not found: %s", args.path)
            sys.exit(1)
        session_factory = None
        if args.db_url and args.apply:
            from packages.db.session import make_engine, make_session_factory

            session_factory = make_session_factory(make_engine(args.db_url))
        elif args.apply:
            logger.error("--apply requires --db-url")
            sys.exit(1)
        result = asyncio.run(
            _import(
                args.source, args.path, session_factory,
                apply=args.apply, force=args.force,
            )
        )
        if args.json_out:
            print(json_mod.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.command == "project":
        if not args.path.exists():
            logger.error("path not found: %s", args.path)
            sys.exit(1)
        # Resolved here rather than as an argparse default so the value is read at
        # run time and logged — an operator has to be able to see which tenant the
        # graph landed in without inferring it from the environment.
        from packages.context import DEFAULT_TENANT_ID

        tenant = args.tenant or DEFAULT_TENANT_ID
        logger.info("projecting into tenant %s", tenant)
        result = asyncio.run(
            _project(args.source, args.path, args.db_url, tenant)
        )
        if args.json_out:
            print(json_mod.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.command == "crosswalk":
        if not args.path.is_file():
            logger.error("OWL file not found: %s", args.path)
            sys.exit(1)
        # The pilot encodes its release date in the filename; use it rather than
        # stamping "now", so the same input always produces the same version.
        version = args.version or args.path.stem
        result = _crosswalk(args.path, args.out, version)
        if args.json_out:
            print(json_mod.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.command == "atc-crosswalk":
        if not args.path.exists():
            logger.error("path not found: %s", args.path)
            sys.exit(1)
        result = _atc_crosswalk(args.path, args.out, args.version)
        if args.json_out:
            print(json_mod.dumps(result, ensure_ascii=False, indent=2))
        return

    parser.print_help()


if __name__ == "__main__":
    main()
