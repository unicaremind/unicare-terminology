from __future__ import annotations

import argparse
import json
import os

from unicare_terminology.importers.loinc import parse_loinc_release
from unicare_terminology.pg_store import PostgresTerminologyStore


def main() -> None:
    p = argparse.ArgumentParser(description="Import a LOINC release directory into PostgreSQL.")
    p.add_argument(
        "--path",
        default=os.environ.get("TERMINOLOGY_LOINC_PATH", ""),
        help="Path to LOINC LoincTableCore directory (or set TERMINOLOGY_LOINC_PATH).",
    )
    p.add_argument("--version", default="2.82")
    p.add_argument("--dsn")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    if not a.path:
        p.error("--path or TERMINOLOGY_LOINC_PATH is required")
    terms = parse_loinc_release(a.path)
    if a.dry_run:
        print(json.dumps({"terms": sum(1 for _ in terms), "source": "LOINC", "version": a.version}))
        return
    s = PostgresTerminologyStore(a.dsn)
    s.migrate()
    n = s.import_loinc_terms(terms, a.version)
    print(json.dumps({"terms": n, "source": "LOINC", "version": a.version}))


if __name__ == "__main__":
    main()
