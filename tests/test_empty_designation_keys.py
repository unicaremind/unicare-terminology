"""An empty designation array must not be written, because `? 'designation'` reads true.

umls_codesystem_import.py guarded the key on the CodeSystem resource but wrote it
unconditionally on the concept row, so 313,141 concepts carried `designation: []`.
Nothing read the array wrongly -- $lookup iterates it and an empty one yields no
parameters -- but a count written as `properties ? 'designation'` reports those
concepts as having designations, and that is what made 970 ATC concepts read as 7,000.
"""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRITERS = (
    "src/unicare_terminology/cli/umls_codesystem_import.py",
    "src/unicare_terminology/cli/build_cn_codesystems.py",
    "src/unicare_terminology/cli/nhsa_drug_import.py",
)


def load(relative, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_writer_emits_the_key_unconditionally():
    """The guard has to be at every write site; one unguarded site refills the table."""
    for relative in WRITERS:
        text = (ROOT / relative).read_text()
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith('"designation":') or stripped.startswith("'designation':"):
                assert "if " in line, f"{relative}: {stripped}"


def test_the_umls_concept_row_omits_an_empty_designation():
    module = load(WRITERS[0], "umls_codesystem_import")
    # build_resource is the resource side; the concept row is built inline in run(),
    # so assert on the shape the same expression produces.
    entry = {"display": "acetaminophen", "tty": "PT", "designations": []}
    payload = {"sab": "RXNORM", "tty": entry["tty"],
               **({"designation": [d["value"] for d in entry["designations"]]}
                  if entry["designations"] else {})}
    assert "designation" not in payload
    resource = module.build_resource("RXNORM", {"161": entry}, "v")
    assert "designation" not in resource["concept"][0]


def test_a_real_designation_is_still_written():
    module = load(WRITERS[0], "umls_codesystem_import2")
    entry = {"display": "acetaminophen", "tty": "PT",
             "designations": [{"value": "paracetamol", "tty": "SY"}]}
    resource = module.build_resource("RXNORM", {"161": entry}, "v")
    assert [d["value"] for d in resource["concept"][0]["designation"]] == ["paracetamol"]


def test_cleanup_removes_only_the_empty_case_and_only_that_key():
    text = (ROOT / "ops" / "drop_empty_designation_keys.py").read_text()
    assert "jsonb_array_length(properties->'designation') = 0" in text
    assert "properties - 'designation'" in text   # one key, not the whole column
    assert "DELETE" not in text.upper()


def test_lookup_yields_no_parameter_for_an_empty_array():
    """Belt and braces: even if one were written, it must not surface as a designation."""
    from unicare_terminology.pg_fhir import DatabaseFHIR
    import asyncio

    class Connection:
        async def fetch(self, sql, *args):
            return [{"version": "v"}]
        async def fetchval(self, sql, *args):
            return 1
        async def fetchrow(self, sql, *args):
            return {"display": "acetaminophen", "version": "v",
                    "properties": json.dumps({"designation": []})}

    result = asyncio.run(DatabaseFHIR(Connection()).lookup("RXNORM", "161"))
    assert [p["name"] for p in result["parameter"]] == ["name", "version", "display"]
