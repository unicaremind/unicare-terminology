import hashlib
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('cdc_codes', Path(__file__).parents[1] / 'ops/import_cdc_codes.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def snapshot(tmp_path, status='Inactive', code='01', extra='', date='9/4/2020'):
    path = tmp_path / 'cdc.xml'
    path.write_text(f'<CVXCodes><CVXInfo><CVXCode>{code}  </CVXCode><ShortDescription>Vaccine</ShortDescription><FullVaccinename>Full vaccine name</FullVaccinename><Status>{status}</Status><LastUpdated>{date}</LastUpdated><Notes>Source note</Notes>{extra}</CVXInfo></CVXCodes>')
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize('status,inactive', [('Active', False), ('Inactive', True), ('Never Active', True), ('Non-US', None)])
def test_preserves_codes_dates_and_source_status(tmp_path, status, inactive):
    path, digest = snapshot(tmp_path, status=status)
    resource, report = module.parse_snapshot(path, 'cvx', digest, 1)
    concept = resource['concept'][0]
    assert concept['code'] == '01'
    assert concept['definition'] == 'Full vaccine name'
    props = {p['code']: next(v for k, v in p.items() if k.startswith('value')) for p in concept['property']}
    assert props['cdc-status'] == status
    assert props['last-updated'] == '2020-09-04'
    assert props.get('inactive') is inactive
    assert report['version'] == 'sha256-' + digest
    assert resource['count'] == report['records'] == 1


@pytest.mark.parametrize('changes', [{'status': 'Unknown'}, {'code': ''}, {'date': 'unknown'}, {'extra': '<Status>Active</Status>'}])
def test_rejects_bad_records(tmp_path, changes):
    path, digest = snapshot(tmp_path, **changes)
    with pytest.raises(ValueError):
        module.parse_snapshot(path, 'cvx', digest, 1)


def test_rejects_digest_count_and_wrong_schema(tmp_path):
    path, digest = snapshot(tmp_path)
    for kind, sha, count in [('cvx', 'bad', 1), ('cvx', digest, 2), ('mvx', digest, 1)]:
        with pytest.raises(ValueError):
            module.parse_snapshot(path, kind, sha, count)


def test_rejects_duplicate_codes(tmp_path):
    path, _ = snapshot(tmp_path)
    text = path.read_text()
    row = text[len('<CVXCodes>'):-len('</CVXCodes>')]
    path.write_text('<CVXCodes>' + row + row + '</CVXCodes>')
    with pytest.raises(ValueError, match='duplicate'):
        module.parse_snapshot(path, 'cvx', hashlib.sha256(path.read_bytes()).hexdigest(), 2)


def test_parses_mvx_manufacturer(tmp_path):
    path = tmp_path / 'mvx.xml'
    path.write_text('<MVXCodes><MVXInfo><MVX_CODE>AB</MVX_CODE><ManufacturerName>Abbott Laboratories</ManufacturerName><Status>Inactive</Status><LastUpdated>11/16/2017</LastUpdated></MVXInfo></MVXCodes>')
    resource, report = module.parse_snapshot(path, 'mvx', hashlib.sha256(path.read_bytes()).hexdigest(), 1)
    assert resource['concept'][0]['display'] == 'Abbott Laboratories'
    assert report['source_status_counts'] == {'Inactive': 1}
