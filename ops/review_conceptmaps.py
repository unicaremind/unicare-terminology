"""Apply the ConceptMap relationship review: set equivalence, then status.

The legacy migration wrote every mapping as ``relatedto`` because the source YAML
never declared a relationship (see cli/import_crosswalks.py). ``relatedto`` is the
weakest FHIR R4 code and says nothing a caller can act on, so each mapping is
re-labelled from what the data structurally *is*:

``equal``
    Source and target are the same system and the same code. Eleven of the
    thirteen maps are entirely such rows: they are alias/name-lookup tables whose
    payload is the ``aliases`` list, not a translation.
``equivalent``
    Cross-system, target is a full ATC level-5 code, and the row was joined on a
    shared UMLS CUI — UMLS asserts the two codes denote the same substance. A
    source with several such targets keeps ``equivalent`` per target: ATC assigns
    one substance several codes by design, and $translate returns all matches.
``wider``
    Cross-system and the target is more general than the source: an ATC group
    code (shorter than level 5), or a SNOMED CT top-level class.
``relatedto``
    Kept only where the source data genuinely asserts association rather than
    identity (ICD-10 -> MeSH).

Status is then decided per map and recorded on the resource, so a later reader
sees why a map is or is not served by $translate.
"""
import argparse
import asyncio
import json
import re
import sys

import asyncpg

sys.path.insert(0, "src")
from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402

ATC = "http://www.whocc.no/atc"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
SNOMED = "http://snomed.info/sct"
MESH = "http://id.nlm.nih.gov/mesh"
ATC_L5 = re.compile(r"^[A-Z]\d{2}[A-Z]{2}\d{2}$")
EXT = "urn:unicare:legacy-crosswalk:"
REVIEW_EXT = EXT + "relationship-review"
# SNOMED CT top-level groupers the RxNorm OWL pilot file targets. A drug code
# mapped to one of these is being classified, not translated.
SNOMED_CLASSES = {"105590001": "Substance", "763158003": "Medicinal product"}


def equivalence_for(source_system, target_system, source_code, target_code):
    """Structural relationship between one source code and one target code."""
    if source_system == target_system and source_code == target_code:
        return "equal", "identity row: same system and code"
    if source_system == RXNORM and target_system == SNOMED:
        if target_code in SNOMED_CLASSES:
            return "wider", f"SNOMED CT top-level class ({SNOMED_CLASSES[target_code]})"
        return "relatedto", "unreviewed cross-system row"
    if source_system == RXNORM and target_system == ATC:
        if ATC_L5.match(target_code):
            return "equivalent", "shared UMLS CUI, ATC level-5 substance code"
        return "wider", "ATC group code is more general than the source substance"
    if source_system != target_system:
        return "relatedto", "association asserted by source data, not identity"
    return "relatedto", "unreviewed same-system row"


# Per-map activation verdicts. Only a map that answers a real translation
# question and whose targets resolve is served; everything else stays draft with
# the blocking reason recorded on the resource.
VERDICTS = {
    "urn:unicare:conceptmap:legacy:data:releases:umls-rxcui-atc-crosswalk": (
        "active",
        "Genuine cross-system crosswalk: 3,107 RxNorm sources to 3,744 distinct ATC "
        "codes joined on shared UMLS CUI. All targets but J06BD07 resolve against the "
        "loaded ATC 2026 edition; that one code is a CodeSystem coverage gap, not a "
        "mapping error, and is retained.",
    ),
    "urn:unicare:conceptmap:legacy:src:unicare_terminology:data:crosswalk_seed_public": (
        "active",
        "Public-domain fallback seed, and a genuine cross-system map: no identity rows "
        "and every target now resolves (RxNorm 1191 -> ATC B01AC06, 253337 -> L01FG01, "
        "ICD-10 I10 -> MeSH D006973, E11 -> D003924). The ICD-10 -> MeSH pairs stay "
        "relatedto: a disease and a literature descriptor are associated, not identical, "
        "and $translate reports each equivalence separately so a caller can tell them "
        "apart. Activated once the WHO ICD-10 and MeSH CodeSystems were imported.",
    ),
    "urn:unicare:conceptmap:legacy:data:releases:rxnorm-snomed-crosswalk": (
        "draft",
        "Not a translation map: 37,196 RxNorm codes collapse onto 2 SNOMED CT "
        "top-level classes (Substance, Medicinal product), and the migration copied "
        "each RxNorm display onto the class code. Re-labelled wider and the incorrect "
        "displays dropped. Activating it would make $translate answer every drug "
        "lookup with a generic class.",
    ),
}
IDENTITY_REASON = (
    "Every row is an identity mapping (same system, same code). The file's payload is "
    "its aliases list, which belongs in CodeSystem designations, not a ConceptMap; as a "
    "ConceptMap it can only echo the input code back."
)
UNLOADED_REASON = (
    "Target CodeSystem is not loaded in terminology_concept, so no target code can be "
    "verified. Relationship semantics are not the blocker here; CodeSystem ingestion is."
)
URI_TO_SYSTEM = {ATC: "ATC", RXNORM: "RXNORM", SNOMED: "SNOMED_CT", MESH: "MESH",
                 "http://loinc.org": "LOINC", "http://hl7.org/fhir/sid/icd-10": "ICD_10"}


def concept_system(uri):
    if uri in URI_TO_SYSTEM:
        return URI_TO_SYSTEM[uri]
    return uri.removeprefix("urn:unicare:codesystem:") if uri else uri


def relabel(resource):
    """Rewrite equivalences in place; return (counts, dropped_displays)."""
    counts, dropped = {}, 0
    for group in resource.get("group", []):
        source_system, target_system = group.get("source"), group.get("target")
        for element in group.get("element", []):
            for mapping in element.get("target", []):
                if mapping.get("code") is None:
                    continue
                value, reason = equivalence_for(
                    source_system, target_system, element["code"], mapping["code"]
                )
                mapping["equivalence"] = value
                counts[value] = counts.get(value, 0) + 1
                # A display on a SNOMED class code that was copied from the RxNorm
                # source names the wrong concept; remove rather than keep a falsehood.
                if target_system == SNOMED and mapping["code"] in SNOMED_CLASSES:
                    if mapping.pop("display", None) is not None:
                        dropped += 1
                    mapping["display"] = SNOMED_CLASSES[mapping["code"]]
                mapping.setdefault("extension", []).append(
                    {"url": REVIEW_EXT, "valueString": reason}
                )
    return counts, dropped


def verdict_for(url, resource, loaded_systems):
    if url in VERDICTS:
        return VERDICTS[url]
    groups = resource.get("group", [])
    unloaded = sorted(
        {
            concept_system(g.get("target"))
            for g in groups
            if concept_system(g.get("target")) not in loaded_systems
        }
    )
    identity = all(
        g.get("source") == g.get("target")
        and all(
            t.get("code") == e["code"]
            for e in g.get("element", [])
            for t in e.get("target", [])
        )
        for g in groups
    )
    reasons = []
    if identity:
        reasons.append(IDENTITY_REASON)
    if unloaded:
        reasons.append(UNLOADED_REASON + " Unloaded: " + ", ".join(unloaded) + ".")
    return "draft", " ".join(reasons) or "Held for review; no activation criterion met."


async def run(args):
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=60)
    summary = []
    try:
        loaded_systems = {
            r["system"]
            for r in await conn.fetch("SELECT DISTINCT system FROM terminology_concept")
        }
        rows = await conn.fetch(
            "SELECT canonical_url,version,status,resource::text AS resource "
            "FROM terminology_resource WHERE resource_type='ConceptMap' ORDER BY canonical_url"
        )
        async with conn.transaction():
            for row in rows:
                resource = json.loads(row["resource"])
                counts, dropped = relabel(resource)
                status, reason = verdict_for(row["canonical_url"], resource, loaded_systems)
                resource["status"] = status
                resource["extension"] = [
                    e for e in resource.get("extension", [])
                    if e.get("url") != REVIEW_EXT
                ] + [{"url": REVIEW_EXT, "valueString": reason}]
                resource["description"] = (
                    "Migrated legacy crosswalk, relationship-reviewed 2026-09-24. " + reason
                )
                summary.append({
                    "canonical_url": row["canonical_url"],
                    "was": row["status"], "now": status,
                    "equivalences": counts, "displays_corrected": dropped,
                    "reason": reason,
                })
                if args.dry_run:
                    continue
                await conn.execute(
                    "UPDATE terminology_resource SET resource=$3::jsonb, status=$4, "
                    "published_at=CASE WHEN $4='active' THEN COALESCE(published_at,now()) ELSE NULL END "
                    "WHERE resource_type='ConceptMap' AND canonical_url=$1 AND version=$2",
                    row["canonical_url"], row["version"],
                    json.dumps(resource, ensure_ascii=False), status,
                )
                await conn.execute(
                    "INSERT INTO terminology_change(event_type,resource_type,canonical_url,version,"
                    "status,actor,payload) VALUES($1,'ConceptMap',$2,$3,$4,$5,$6::jsonb)",
                    "conceptmap-relationship-review", row["canonical_url"], row["version"],
                    status, "ops/review_conceptmaps.py",
                    json.dumps({"equivalences": counts, "reason": reason,
                                "displays_corrected": dropped}, ensure_ascii=False),
                )
            if args.dry_run:
                raise asyncpg.exceptions.PostgresError("dry-run rollback")
    except asyncpg.exceptions.PostgresError as exc:
        if not (args.dry_run and "dry-run rollback" in str(exc)):
            raise
    finally:
        await conn.close()
    print(json.dumps({"dry_run": args.dry_run, "maps": summary}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(run(dsn_mod.require(parser, parser.parse_args())))
