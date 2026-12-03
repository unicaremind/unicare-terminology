from fastapi.testclient import TestClient
from unicare_terminology.api import app

def test_metadata_and_operations():
    c=TestClient(app)
    assert c.get('/metadata').json()['resourceType']=='CapabilityStatement'
    assert c.get('/CodeSystem').json()['resourceType']=='Bundle'
    assert c.get('/ValueSet/$expand?system=ATC').json()['resourceType']=='ValueSet'
    assert c.get('/ConceptMap/$translate?system=ATC&code=J01').json()['resourceType']=='Parameters'
