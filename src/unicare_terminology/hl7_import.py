"""Import HL7 published FHIR terminology artifacts into JSONL resources.

The HL7 package is a release tree (HTML/XML/JSON/Turtle), so this importer
only accepts machine-readable JSON resources and preserves the FHIR resource
as-is. It never treats rendered HTML as terminology data.
"""
from __future__ import annotations
import json
from pathlib import Path
from typing import Iterable

_RESOURCE_TYPES = {"CodeSystem", "ValueSet", "ConceptMap", "NamingSystem"}

def iter_resources(root: str | Path) -> Iterable[dict]:
    root = Path(root)
    for path in sorted(root.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(data, list):
            candidates = data
        elif data.get("resourceType") == "Bundle":
            candidates = data.get("entry", [])
        else:
            candidates = [data]
        for item in candidates:
            resource = item.get("resource", item) if isinstance(item, dict) else {}
            if isinstance(resource, dict) and resource.get("resourceType") in _RESOURCE_TYPES:
                yield resource

def import_resources(root: str | Path, output: str | Path) -> int:
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with out.open("w", encoding="utf-8") as stream:
        for resource in iter_resources(root):
            stream.write(json.dumps(resource, ensure_ascii=False, separators=(",", ":")) + "\n")
            count += 1
    return count

__all__ = ["iter_resources", "import_resources"]
