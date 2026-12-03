import json
from pathlib import Path
from unicare_terminology.hl7_import import import_resources, iter_resources

def test_hl7_json_resource_and_bundle(tmp_path: Path):
    root = tmp_path / 'site'; root.mkdir()
    (root / 'one.json').write_text(json.dumps({'resourceType':'CodeSystem','url':'urn:test','concept':[{'code':'a'}]}))
    (root / 'bundle.json').write_text(json.dumps({'resourceType':'Bundle','entry':[{'resource':{'resourceType':'ValueSet','url':'urn:v'}}]}))
    out = tmp_path / 'out.jsonl'
    assert import_resources(root, out) == 2
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert {r['resourceType'] for r in rows} == {'CodeSystem','ValueSet'}

def test_hl7_skips_rendered_html(tmp_path: Path):
    (tmp_path / 'page.json.html').write_text('<html></html>')
    assert list(iter_resources(tmp_path)) == []
