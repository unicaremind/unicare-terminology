import json
import yaml
from unicare_terminology.cli.import_crosswalks import convert

def test_crosswalk_migration_retains_evidence(tmp_path):
    p=tmp_path/'map.yaml'
    row={'from_system':'RXNORM','from_code':'44','to':[{'system':'ATC','code':'V03AF01'}],
         'mapping_source':'test-source','confidence':0.6,'aliases':['mesna'],'cui':'C0000294'}
    p.write_text(yaml.safe_dump({'version':'1','mappings':[row]}))
    r=convert(p,'map.yaml')
    assert r['status']=='draft'
    assert r['group'][0]['source']=='http://www.nlm.nih.gov/research/umls/rxnorm'
    target=r['group'][0]['element'][0]['target'][0]
    assert target['equivalence']=='relatedto'
    assert json.loads(target['extension'][0]['valueString'])==row
    assert convert(p,'map.yaml')==r
    p.write_text(yaml.safe_dump({'version':'1','mappings':[dict(row,confidence=0.8)]}))
    assert convert(p,'map.yaml')['version']!=r['version']
