import json
from pathlib import Path
from unicare_terminology.fhir_release import iter_resources, release_checksum

def test_xml_and_json_deduplicate(tmp_path):
    (tmp_path/'x.json').write_text(json.dumps({'resourceType':'CodeSystem','url':'urn:x','version':'1','concept':[{'code':'a'}]}))
    (tmp_path/'x.xml').write_text('<CodeSystem xmlns="http://hl7.org/fhir"><url value="urn:x"/><version value="1"/><status value="active"/><concept><code value="a"/></concept></CodeSystem>')
    rows=list(iter_resources(tmp_path)); assert len(rows)==1; assert rows[0]['url']=='urn:x'

def test_release_checksum_changes_on_content(tmp_path):
    p=tmp_path/'x.json'; p.write_text('{"resourceType":"CodeSystem","url":"urn:x"}')
    a=release_checksum(tmp_path); p.write_text('{"resourceType":"CodeSystem","url":"urn:y"}')
    assert a != release_checksum(tmp_path)
