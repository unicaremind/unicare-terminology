from __future__ import annotations

import argparse
import json
import os

from unicare_terminology.importers.atc import parse_atc_release
from unicare_terminology.pg_store import PostgresTerminologyStore


def main() -> None:
    p = argparse.ArgumentParser(description="Import an ATC release workbook into PostgreSQL.")
    p.add_argument(
        "--path",
        default=os.environ.get("TERMINOLOGY_ATC_PATH", ""),
        help="Path to the ATC release workbook (or set TERMINOLOGY_ATC_PATH).",
    )
    p.add_argument("--version", default="2026")
    p.add_argument("--dsn")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    if not a.path:
        p.error("--path or TERMINOLOGY_ATC_PATH is required")
    terms = parse_atc_release(a.path)
    if a.dry_run:
        print(json.dumps({"terms": len(terms), "source": "ATC", "version": a.version}, ensure_ascii=False))
        return
    s = PostgresTerminologyStore(a.dsn)
    s.migrate()
    n = s.import_atc_terms(terms, a.version)
    print(json.dumps({"terms": n, "source": "ATC", "version": a.version}))


if __name__ == "__main__":
    main()
