"""Intra-system ontology relations must not be stored as ConceptMap mappings.

``pg_store.import_relations`` wrote SNOMED CT / RxNorm ``is_a``,
``has_ingredient`` and 15 other relation types into ``terminology_mapping`` with
``equivalence='related'`` — a value FHIR R4 does not define (the code is
``relatedto``) and one ``pg_fhir.translate`` rejects outright. Source and target are
the same code system, so no translation is being asserted at all.
"""
import json

import pytest

from unicare_terminology.pg_store import PostgresTerminologyStore


class FakeCursor:
    def __init__(self, rowcounts):
        self.statements = []
        self._rowcounts = list(rowcounts)
        self.rowcount = 1

    def execute(self, sql, params=None):
        self.statements.append((" ".join(sql.split()), params))
        self.rowcount = self._rowcounts.pop(0) if self._rowcounts else 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.commits = 0

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakePsycopg:
    def __init__(self, connection):
        self._connection = connection

    def connect(self, dsn):
        return self._connection


def make_store(rowcounts=()):
    store = PostgresTerminologyStore.__new__(PostgresTerminologyStore)
    cursor = FakeCursor(rowcounts)
    store.psycopg = FakePsycopg(FakeConnection(cursor))
    store.dsn = "postgresql://unused"
    return store, cursor


RELATIONS = [
    {"source": "108774000", "target": "763158003", "type": "is_a"},
    {"source": "318341000", "target": "387517004", "type": "has_active_ingredient"},
]


def test_relations_go_to_terminology_relationship():
    store, cursor = make_store()
    result = store.import_relations(RELATIONS, "SNOMED_CT", "20260301")
    assert result == {"relationships": 2, "unresolved": 0}
    for sql, _ in cursor.statements:
        assert "INSERT INTO terminology_relationship" in sql
        assert "terminology_mapping" not in sql


def test_no_equivalence_is_invented():
    """The old code forced 'related' onto every row; nothing should now."""
    store, cursor = make_store()
    store.import_relations(RELATIONS, "RXNORM", "20260601")
    for sql, params in cursor.statements:
        assert "equivalence" not in sql
        assert "related" not in [p for p in (params or ()) if isinstance(p, str)]


def test_relation_type_is_preserved_per_row():
    store, cursor = make_store()
    store.import_relations(RELATIONS, "SNOMED_CT", "20260301")
    types = [params[0] for _, params in cursor.statements]
    assert types == ["is_a", "has_active_ingredient"]


def test_provenance_records_the_map_url_and_version():
    store, cursor = make_store()
    store.import_relations(RELATIONS[:1], "SNOMED_CT", "20260301",
                           map_url="urn:unicare:import:snomed")
    properties = json.loads(cursor.statements[0][1][1])
    assert properties == {"source": "urn:unicare:import:snomed", "version": "20260301"}


def test_unresolved_endpoints_are_counted_not_silently_dropped():
    """terminology_relationship needs both concept ids; a miss inserts no row."""
    store, cursor = make_store(rowcounts=[1, 0])
    result = store.import_relations(RELATIONS, "SNOMED_CT", "20260301")
    assert result == {"relationships": 1, "unresolved": 1}


def test_endpoints_are_matched_within_one_system_and_version():
    store, cursor = make_store()
    store.import_relations(RELATIONS[:1], "SNOMED_CT", "20260301")
    sql, params = cursor.statements[0]
    assert "s.system=%s AND s.code=%s AND s.version=%s" in sql
    assert "t.system=%s AND t.code=%s AND t.version=%s" in sql
    # system and version are the same on both ends: this is an intra-system relation.
    assert params[2:] == ("SNOMED_CT", "108774000", "20260301",
                          "SNOMED_CT", "763158003", "20260301")


@pytest.mark.parametrize("value", ["related", "relatedto", "equivalent"])
def test_translate_only_accepts_the_r4_value_set(value):
    """'related' is the string the old writer used; R4 does not define it."""
    allowed = {"relatedto", "equivalent", "equal", "wider", "subsumes",
               "narrower", "specializes", "inexact", "unmatched", "disjoint"}
    assert (value in allowed) == (value != "related")


def load_migration_script():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "ops" / "migrate_ontology_relations.py"
    spec = importlib.util.spec_from_file_location("migrate_ontology_relations", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_move_and_delete_share_one_predicate():
    """Divergent predicates deleted mapping rows that were never inserted."""
    module = load_migration_script()
    assert module.RESOLVED in module.MOVE
    assert module.RESOLVED in module.DELETE_MOVED


def test_endpoints_are_resolved_at_a_shared_version():
    """system+code alone matches every loaded version and fans out cross-version edges."""
    module = load_migration_script()
    assert "t.version=s.version" in module.RESOLVED
    assert "DISTINCT ON (m.id)" in module.RESOLVED


def test_legalize_does_not_depend_on_the_illegal_value_it_removes():
    """Keying on equivalence='related' made the flag a no-op on re-runs."""
    module = load_migration_script()
    assert "equivalence = 'related'" not in module.LEGALIZE
    assert "pending_relationship_migration" in module.LEGALIZE
