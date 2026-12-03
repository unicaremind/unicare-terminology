import csv
import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    'import_snomed_hierarchy', Path(__file__).parents[1] / 'ops/import_snomed_hierarchy.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def descriptions(tmp_path, rows):
    path = tmp_path / 'descriptions.txt'
    with path.open('w', newline='') as handle:
        writer = csv.writer(handle, delimiter='	')
        writer.writerow(['active', 'typeId', 'conceptId', 'term'])
        writer.writerows(rows)
    return path


def test_only_active_fsns_fill_missing_endpoints(tmp_path):
    path = descriptions(tmp_path, [
        ['0', module.FSN, '1', 'Retired name'],
        ['1', '900000000000013009', '1', 'Synonym'],
        ['1', module.FSN, '1', 'Official name (qualifier value)'],
        ['1', module.FSN, '2', 'Existing concept'],
    ])
    assert module.missing_names(path, {'1'}) == {'1': 'Official name (qualifier value)'}


def test_absent_fsn_is_not_fabricated(tmp_path):
    path = descriptions(tmp_path, [['0', module.FSN, '1', 'Retired name']])
    with pytest.raises(ValueError, match='Missing active FSNs'):
        module.missing_names(path, {'1'})


def test_conflicting_active_fsns_fail(tmp_path):
    path = descriptions(tmp_path, [
        ['1', module.FSN, '1', 'First'], ['1', module.FSN, '1', 'Second']])
    with pytest.raises(ValueError, match='Ambiguous active FSN'):
        module.missing_names(path, {'1'})
