"""Build the Chinese CodeSystems from the crosswalk files that already carry them.

Seven ConceptMaps could not be activated because their target CodeSystems held zero
concepts: a target code cannot be verified against a system that was never loaded.
The licensed NHSA/WHO release workbooks are not in this repository, but the crosswalk
files are not merely mappings — each row carries a code plus its Chinese display
names in ``aliases``, which is exactly a CodeSystem concept with designations.

So the concepts are derived from the same governed files the mappings came from,
rather than waiting on a release mount. Provenance is explicit: every concept records
the file and the ``mapping_source`` it came from, and the CodeSystem version embeds
the source file's sha256, so a regenerated file cannot silently overwrite it.

Systems built here: ICD_10_CN, ICD_9_CM3_CN, ICD_11, DRUG_CODE_CN. WHO ICD-10 and
MeSH are NOT built — the files contain only 19 international ICD-10 codes and 2 MeSH
codes, far too few to present as a CodeSystem; both need a real release.
"""
import argparse
import asyncio
import hashlib
import json
import sys
from collections import OrderedDict
from pathlib import Path

import yaml

sys.path.insert(0, "src")
from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402
from unicare_terminology.models import resolve_atc_code, resolve_icd_system  # noqa: E402

# Only systems whose concepts these files genuinely define. ICD_10 and MESH are
# excluded on purpose: see the module docstring.
BUILD = {"ICD_10_CN", "ICD_9_CM3_CN", "ICD_11", "DRUG_CODE_CN", "DRUG_CLASS_CN"}
SOURCES = [
    "src/unicare_terminology/data/nhsa/nhsa-icd10cn-crosswalk.yaml",
    "src/unicare_terminology/data/nhsa/icd10-clinical-alias-crosswalk.yaml",
    "src/unicare_terminology/data/nhsa/nhsa-tcm-code-crosswalk.yaml",
    "src/unicare_terminology/data/nhsa/nhsa-drug-code-crosswalk.yaml",
    "src/unicare_terminology/data/who/icd11-mms-crosswalk.yaml",
    "src/unicare_terminology/data/curated/high-risk-class-crosswalk.yaml",
]
TITLES = {
    "ICD_10_CN": "ICD-10 国家临床版 (national clinical extension of ICD-10)",
    "ICD_9_CM3_CN": "ICD-9-CM-3 手术操作分类 国家临床版",
    "ICD_11": "WHO ICD-11 MMS (stem diagnosis codes, Chinese names)",
    "DRUG_CODE_CN": "国家医保药品代码 (11-character product prefix)",
    "DRUG_CLASS_CN": "国家医保药品分类 (NHSA drug classes WHO ATC does not define)",
}


def collect(root):
    """(system -> {code: concept}) plus per-system provenance, from the YAML files."""
    concepts = {name: OrderedDict() for name in BUILD}
    provenance = {name: {"files": [], "mapping_sources": set()} for name in BUILD}
    for relative in SOURCES:
        path = Path(root) / relative
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        data = yaml.load(raw, Loader=yaml.CSafeLoader)
        touched = set()
        for row in data.get("mappings", []):
            code = str(row["from_code"])
            system = resolve_icd_system(str(row["from_system"]), code)
            if system == "ATC":
                system, code = resolve_atc_code(code)
            if system not in BUILD:
                continue
            touched.add(system)
            provenance[system]["mapping_sources"].add(str(row.get("mapping_source", "")))
            names = [str(a) for a in (row.get("aliases") or []) if a]
            concept = concepts[system].get(code)
            if concept is None:
                # The first alias is the release's own term for the code; later
                # aliases are clinical synonyms. Both become designations so a
                # lookup by any of them resolves, and display stays the release term.
                concept = {"code": code, "designation": []}
                if names:
                    concept["display"] = names[0]
                concepts[system][code] = concept
            seen = {d["value"] for d in concept["designation"]}
            for name in names:
                # A designation equal to the display is one pg_fhir.lookup drops on
                # the way out (it skips values equal to the display), so storing it
                # makes `properties ? 'designation'` true for a concept no caller can
                # resolve by a synonym -- the same misleading count an empty array
                # produced. names[0] becomes the display, so it is skipped here.
                if name not in seen and name != concept.get("display"):
                    seen.add(name)
                    concept["designation"].append(
                        {"language": "zh-CN", "value": name,
                         "use": {"system": "http://terminology.hl7.org/CodeSystem/designation-usage",
                                 "code": "display"}}
                    )
            if "display" not in concept and names:
                concept["display"] = names[0]
        for system in touched:
            provenance[system]["files"].append({"file": relative, "sha256": digest})
    return concepts, provenance


def build_resource(system, concepts, provenance):
    """A FHIR CodeSystem for ``system``; version embeds the source files' digests."""
    combined = hashlib.sha256(
        "".join(sorted(f["sha256"] for f in provenance["files"])).encode()
    ).hexdigest()
    return {
        "resourceType": "CodeSystem",
        "url": "urn:unicare:codesystem:" + system,
        "version": f"derived-from-crosswalks-sha256-{combined}",
        "name": system,
        "title": TITLES[system],
        "status": "active",
        "content": "fragment",  # Derived from crosswalk coverage, not a full release.
        "caseSensitive": True,
        "count": len(concepts),
        "description": (
            f"{TITLES[system]}. Concepts derived from the governed crosswalk files that "
            "carry this system's codes and Chinese names; the licensed release workbook "
            "is not vendored. content=fragment because coverage is whatever the "
            "crosswalks reference, not the complete classification."
        ),
        "extension": [
            {"url": "urn:unicare:codesystem:derived-from",
             "valueString": json.dumps(
                 {"files": provenance["files"],
                  "mapping_sources": sorted(x for x in provenance["mapping_sources"] if x)},
                 ensure_ascii=False)}
        ],
        "concept": list(concepts.values()),
    }


async def run(args):
    concepts, provenance = collect(args.root)
    resources = [
        build_resource(system, concepts[system], provenance[system])
        for system in sorted(BUILD) if concepts[system]
    ]
    summary = [
        {"system": r["name"], "url": r["url"], "version": r["version"],
         "concepts": r["count"],
         "designations": sum(len(c["designation"]) for c in r["concept"]),
         "without_display": sum(1 for c in r["concept"] if not c.get("display")),
         "files": [f["file"] for f in provenance[r["name"]]["files"]]}
        for r in resources
    ]
    if args.dry_run:
        print(json.dumps({"dry_run": True, "systems": summary}, ensure_ascii=False, indent=2))
        return
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=120)
    written = []
    try:
        async with conn.transaction():
            for resource in resources:
                system = resource["name"]
                await conn.execute(
                    "INSERT INTO terminology_resource(resource_type,canonical_url,version,"
                    "status,resource,published_at) VALUES('CodeSystem',$1,$2,'active',$3::jsonb,now()) "
                    "ON CONFLICT(resource_type,canonical_url,version) DO UPDATE "
                    "SET resource=EXCLUDED.resource, status='active'",
                    resource["url"], resource["version"],
                    json.dumps(resource, ensure_ascii=False))
                rows = [
                    (system, c["code"], resource["version"], c.get("display"),
                     # Omitted when empty, so `properties ? 'designation'` means the
                     # concept really has one. Every concept here has at least one
                     # name, but the guard keeps that from being load-bearing.
                     json.dumps({**({"designation": [d["value"] for d in c["designation"]]}
                                    if c["designation"] else {})},
                                ensure_ascii=False))
                    for c in resource["concept"]
                ]
                # terminology_concept is what the audit and $translate target checks
                # read; the CodeSystem resource alone would leave them unverifiable.
                await conn.executemany(
                    "INSERT INTO terminology_concept(system,code,version,display,properties) "
                    "VALUES($1,$2,$3,$4,$5::jsonb) ON CONFLICT(system,code,version) DO UPDATE "
                    "SET display=EXCLUDED.display, properties=EXCLUDED.properties", rows)
                await conn.execute(
                    "INSERT INTO terminology_change(event_type,resource_type,canonical_url,"
                    "version,status,actor,payload) VALUES($1,'CodeSystem',$2,$3,'active',$4,$5::jsonb)",
                    "codesystem-derived-from-crosswalks", resource["url"],
                    resource["version"], "cli/build_cn_codesystems.py",
                    json.dumps({"concepts": len(rows),
                                "files": [f["file"] for f in provenance[system]["files"]]},
                               ensure_ascii=False))
                written.append({"system": system, "concepts": len(rows)})
    finally:
        await conn.close()
    print(json.dumps({"dry_run": False, "systems": summary, "written": written},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    dsn_mod.add_arguments(parser)
    parser.add_argument("--root", default=".")
    parser.add_argument("--dry-run", action="store_true")
    parsed = parser.parse_args()
    if not parsed.dry_run and not (parsed.env or parsed.dsn):
        parser.error("--dsn or --env is required unless --dry-run")
    asyncio.run(run(parsed))
