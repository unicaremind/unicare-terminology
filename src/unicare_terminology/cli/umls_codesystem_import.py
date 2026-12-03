"""Import WHO ICD-10 and MeSH CodeSystems from a UMLS Metathesaurus release.

These are the last two systems holding ConceptMaps in draft: 19 curated WHO ICD-10
codes in high-risk-class-crosswalk and 2 MeSH descriptors in crosswalk_seed_public
could not be verified because neither system had any concepts loaded.

Both ship inside UMLS. ``MRCONSO.RRF`` names the source vocabulary per row in SAB:

* ``ICD10`` is the WHO release (``ICD10_2016`` per MRSAB) — deliberately NOT
  ``ICD10CM``, the US clinical modification, whose codes differ, nor ``ICD10AM``.
* ``MSH`` is MeSH (``MSH2026_2026_01_09``).

One code carries many atoms. The preferred display is picked by term type in MRRANK
order — PT (preferred term) over ET/SY and the rest — so the stored display is the
release's own preferred name rather than whichever atom appeared first; the remaining
atoms become designations, which is what makes a name lookup resolve.

Licensed content is not vendored: this reads a mounted release and writes to the
database, like the other release importers.
"""
import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path


sys.path.insert(0, "src")
from unicare_terminology.cli import dsn as dsn_mod  # noqa: E402

# SAB -> (our system name, canonical URL, title). Only the two systems this fills.
SYSTEMS = {
    "ICD10": ("ICD_10", "http://hl7.org/fhir/sid/icd-10",
              "WHO International Classification of Diseases, 10th Revision"),
    "MSH": ("MESH", "http://id.nlm.nih.gov/mesh", "Medical Subject Headings"),
    # The loaded ATC edition is the German GKV release, which omits codes the WHO
    # index carries (J06BD07 casirivimab/imdevimab among them). Importing UMLS's ATC
    # under a separate version fills those gaps without overwriting the GKV displays.
    "ATC": ("ATC", "http://www.whocc.no/atc", "WHO ATC (UMLS projection)"),
    # The RxNorm monthly release only carries current concepts, so the RXCUIs the
    # UMLS-built crosswalks reference — many retired, plus some newer than the
    # mounted 06/2026 release — do not all resolve against it. UMLS 2026AA is the
    # edition those crosswalks were built from, so it is the consistent source.
    "RXNORM": ("RXNORM", "http://www.nlm.nih.gov/research/umls/rxnorm",
               "RxNorm (UMLS projection, includes retired concepts)"),
}
# Term types worth preferring for display, best first. Anything unlisted still
# becomes a designation; it just never wins the display slot over a listed one.
TTY_RANK = ["PT", "PEP", "MH", "ET", "SY", "PEN", "HT", "AB", "IS", "LLT"]
TTY_ORDER = {tty: i for i, tty in enumerate(TTY_RANK)}


def parse(mrconso, wanted):
    """SAB -> {code: {'display':…, 'designations':[…], 'tty':…}} from MRCONSO.RRF."""
    out = {sab: {} for sab in wanted}
    with open(mrconso, encoding="utf-8") as handle:
        for line in handle:
            parts = line.split("|")
            sab = parts[11]
            if sab not in out:
                continue
            code, tty, name, language = parts[13], parts[12], parts[14], parts[1]
            if not code or not name:
                continue
            entry = out[sab].get(code)
            if entry is None:
                entry = {"display": name, "tty": tty, "designations": [],
                         "seen": {name}, "language": language}
                out[sab][code] = entry
                continue
            rank = TTY_ORDER.get(tty, len(TTY_RANK))
            if name == entry["display"]:
                # The same string under a second term type. Only the term type can
                # improve; appending it as a synonym would store a designation equal to
                # the display, which pg_fhir.lookup drops on the way out -- 152 MeSH
                # concepts (Agar, Acetaldehyde …) landed that way, reading as
                # "has designations" while surfacing none. MRCONSO carries a name under
                # several TTYs routinely, so this is the common case, not an edge one.
                if rank < TTY_ORDER.get(entry["tty"], len(TTY_RANK)):
                    entry["tty"] = tty
            elif rank < TTY_ORDER.get(entry["tty"], len(TTY_RANK)):
                # A better term type wins the display; the old one stays as a synonym.
                entry["designations"].append(
                    {"value": entry["display"], "tty": entry["tty"]})
                entry["display"], entry["tty"] = name, tty
                # The promoted name may already be a designation from an earlier atom.
                entry["designations"] = [
                    d for d in entry["designations"] if d["value"] != name]
            elif name not in entry["seen"]:
                entry["designations"].append({"value": name, "tty": tty})
            entry["seen"].add(name)
    return out


def release_version(mrconso, sab):
    """Version string tying the import to the release file and the SAB."""
    stat = Path(mrconso).stat()
    digest = hashlib.sha256(
        f"{Path(mrconso).name}:{stat.st_size}:{sab}".encode()).hexdigest()[:32]
    return f"umls-{sab}-sha256-{digest}"


def build_resource(sab, concepts, version):
    system, url, title = SYSTEMS[sab]
    return {
        "resourceType": "CodeSystem",
        "url": url,
        "version": version,
        "name": system,
        "title": title,
        "status": "active",
        # The UMLS projection of a classification is not the classification's own
        # distribution, so this is not claimed to be complete.
        "content": "fragment",
        "caseSensitive": True,
        "count": len(concepts),
        "description": (
            f"{title}, imported from the UMLS Metathesaurus (SAB={sab}). Display is the "
            "release's preferred term by MRRANK term type; other atoms are designations."
        ),
        "concept": [
            {"code": code,
             **({"display": entry["display"]} if entry.get("display") else {}),
             **({"designation": [
                 {"language": "en", "value": d["value"],
                  "use": {"system": "http://terminology.hl7.org/CodeSystem/designation-usage",
                          "code": d["tty"]}}
                 for d in entry["designations"]]} if entry["designations"] else {})}
            for code, entry in sorted(concepts.items())
        ],
    }


async def run(args):
    wanted = set(args.systems.split(",")) if args.systems else set(SYSTEMS)
    unknown = wanted - set(SYSTEMS)
    if unknown:
        raise SystemExit(f"unknown SAB(s): {sorted(unknown)}; known: {sorted(SYSTEMS)}")
    parsed = parse(args.mrconso, wanted)
    summary = []
    for sab in sorted(wanted):
        concepts = parsed[sab]
        summary.append({
            "sab": sab, "system": SYSTEMS[sab][0], "codes": len(concepts),
            "designations": sum(len(c["designations"]) for c in concepts.values()),
            "version": release_version(args.mrconso, sab),
        })
    if args.dry_run:
        print(json.dumps({"dry_run": True, "systems": summary}, ensure_ascii=False, indent=2))
        return
    conn = await dsn_mod.connect(dsn=args.dsn, env_path=args.env, timeout=900)
    written = []
    try:
        for sab in sorted(wanted):
            concepts = parsed[sab]
            if not concepts:
                continue
            system, url, _ = SYSTEMS[sab]
            version = release_version(args.mrconso, sab)
            resource = build_resource(sab, concepts, version)
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO terminology_resource(resource_type,canonical_url,version,"
                    "status,resource,published_at) VALUES('CodeSystem',$1,$2,'active',$3::jsonb,now()) "
                    "ON CONFLICT(resource_type,canonical_url,version) DO UPDATE "
                    "SET resource=EXCLUDED.resource, status='active'",
                    url, version, json.dumps(resource, ensure_ascii=False))
                # The key is omitted when there are no designations, matching the
                # resource above. Writing an empty array instead makes
                # `properties ? 'designation'` true for a concept that has none, which
                # reads as "has designations" in any count that tests for the key.
                rows = [
                    (system, code, version, entry["display"],
                     json.dumps({"sab": sab, "tty": entry["tty"],
                                 **({"designation": [d["value"] for d in entry["designations"]]}
                                    if entry["designations"] else {})},
                                ensure_ascii=False))
                    for code, entry in concepts.items()
                ]
                await conn.executemany(
                    "INSERT INTO terminology_concept(system,code,version,display,properties) "
                    "VALUES($1,$2,$3,$4,$5::jsonb) ON CONFLICT(system,code,version) DO UPDATE "
                    "SET display=EXCLUDED.display, properties=EXCLUDED.properties", rows)
                await conn.execute(
                    "INSERT INTO terminology_change(event_type,resource_type,canonical_url,"
                    "version,status,actor,payload) VALUES($1,'CodeSystem',$2,$3,'active',$4,$5::jsonb)",
                    "codesystem-imported-from-umls", url, version,
                    "cli/umls_codesystem_import.py",
                    json.dumps({"sab": sab, "concepts": len(rows)}, ensure_ascii=False))
            written.append({"system": system, "concepts": len(rows)})
    finally:
        await conn.close()
    print(json.dumps({"dry_run": False, "systems": summary, "written": written},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mrconso", required=True, help="path to MRCONSO.RRF")
    parser.add_argument("--systems", help="comma-separated SABs (default: ICD10,MSH)")
    dsn_mod.add_arguments(parser)
    parser.add_argument("--dry-run", action="store_true")
    parsed_args = parser.parse_args()
    if not parsed_args.dry_run and not (parsed_args.env or parsed_args.dsn):
        parser.error("--dsn or --env is required unless --dry-run")
    asyncio.run(run(parsed_args))
