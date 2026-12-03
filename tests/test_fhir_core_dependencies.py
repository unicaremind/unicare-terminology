import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    'import_fhir_core_dependencies', Path(__file__).parents[1] / 'ops/import_fhir_core_dependencies.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def package_file(tmp_path, metadata=None, **changes):
    resource = {'resourceType': 'CodeSystem', 'url': 'urn:test:system', 'version': '1',
                'status': 'active', 'content': 'complete', 'concept': [{'code': 'a'}], **changes}
    path = tmp_path / 'package.tgz'
    with tarfile.open(path, 'w:gz') as archive:
        for name, data in [('package/package.json', metadata or {'name': 'hl7.fhir.r4.core', 'version': '4.0.1'}),
                           ('package/CodeSystem-test.json', resource)]:
            value = json.dumps(data).encode()
            member = tarfile.TarInfo(name)
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_selects_exact_canonical_from_pinned_package(tmp_path):
    path, digest = package_file(tmp_path)
    package, resources = module.selected_resources(path, digest, ['urn:test:system'])
    assert package['version'] == '4.0.1'
    assert list(resources) == ['urn:test:system']
    assert resources['urn:test:system'][2][0][0] == 'a'


@pytest.mark.parametrize('changes', [
    {'status': 'draft'}, {'status': 'retired'}, {'content': 'not-present'},
    {'version': None}, {'concept': []}, {'count': 2},
    {'concept': [{'code': 'a'}, {'code': 'a'}]},
])
def test_refuses_ineligible_or_incomplete_resources(tmp_path, changes):
    path, digest = package_file(tmp_path, **changes)
    with pytest.raises(ValueError):
        module.selected_resources(path, digest, ['urn:test:system'])


def test_refuses_wrong_digest_and_canonical(tmp_path):
    path, digest = package_file(tmp_path)
    with pytest.raises(ValueError, match='SHA-256'):
        module.selected_resources(path, 'wrong', ['urn:test:system'])
    with pytest.raises(ValueError, match='canonical URLs absent'):
        module.selected_resources(path, digest, ['urn:other:system'])


def test_accepts_pinned_r5_package(tmp_path):
    path, digest = package_file(tmp_path, metadata={'name': 'hl7.fhir.r5.core', 'version': '5.0.0'})
    package, resources = module.selected_resources(path, digest, ['urn:test:system'])
    assert package['name'] == 'hl7.fhir.r5.core'
    assert len(resources) == 1


@pytest.mark.parametrize('name,version', [('hl7.fhir.r5.core', '4.0.1'), ('hl7.fhir.r4.core', '5.0.0'), ('untrusted.core', '5.0.0')])
def test_rejects_unrecognized_package_identity(tmp_path, name, version):
    path, digest = package_file(tmp_path, metadata={'name': name, 'version': version})
    with pytest.raises(ValueError, match='supported FHIR package'):
        module.selected_resources(path, digest, ['urn:test:system'])


def test_ihe_package_preserves_nested_codes_and_source(tmp_path):
    metadata = {'name': 'ihe.formatcode.fhir.r4', 'version': '1.6.0'}
    path, digest = package_file(tmp_path, metadata=metadata, count=2,
                                concept=[{'code': 'parent', 'concept': [{'code': 'child'}]}])
    package, resources = module.selected_resources(path, digest, ['urn:test:system'])
    rows = resources['urn:test:system'][2]
    assert {r[0] for r in rows} == {'parent', 'child'}
    assert next(r[3] for r in rows if r[0] == 'child') == 'parent'
    assert module.PACKAGE_SOURCES[(package['name'], package['version'])] == 'https://profiles.ihe.net/fhir/ihe.formatcode.fhir/package.r4.tgz'


def test_rejects_unapproved_ihe_version(tmp_path):
    path, digest = package_file(tmp_path, metadata={'name': 'ihe.formatcode.fhir.r4', 'version': '1.5.0'})
    with pytest.raises(ValueError, match='package identity'):
        module.selected_resources(path, digest, ['urn:test:system'])
