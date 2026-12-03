import asyncio
import importlib.util
from pathlib import Path

import pytest
from unicare_terminology.pg_fhir import TerminologyError

spec = importlib.util.spec_from_file_location(
    'materialize_valuesets', Path(__file__).parents[1] / 'ops/materialize_valuesets.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.parametrize('version,releases,category', [
    (None, [], 'missing_resource'),
    (None, [{'version': '1', 'status': 'draft', 'content': 'complete'}], 'no_active_release'),
    (None, [{'version': '1', 'status': 'retired', 'content': 'complete'}], 'no_active_release'),
    ('old', [{'version': 'new', 'status': 'active', 'content': 'complete'}], 'requested_version_missing'),
])
def test_missing_resource_reports_available_release_metadata(version, releases, category):
    class Conn:
        async def fetch(self, sql, *args):
            return [] if sql.startswith('SELECT resource ') else releases
    with pytest.raises(TerminologyError) as error:
        asyncio.run(module.ReportingFHIR(Conn()).resource('CodeSystem', 's', version))
    assert error.value.status == 404
    assert error.value.resource_context == {
        'category': category, 'resource_type': 'CodeSystem', 'url': 's',
        'requested_version': version, 'available_releases': releases}
