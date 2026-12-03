"""PostgreSQL persistence for SNOMED CT and RxNorm imports."""
from __future__ import annotations
import json, os
from pathlib import Path
class PostgresTerminologyStore:
    def __init__(self, dsn:str|None=None):
        try: import psycopg
        except ImportError as e: raise RuntimeError('Install unicare-terminology[postgres]') from e
        self.psycopg=psycopg; self.dsn=dsn or os.environ['DATABASE_URL']
    def migrate(self, path='db/migrations/001_terminology.sql'):
        with self.psycopg.connect(self.dsn) as c: c.execute(Path(path).read_text()); c.commit()
    def import_terms(self, terms, system, version, batch_size=1000):
        count=0
        with self.psycopg.connect(self.dsn) as c:
            with c.cursor() as cur:
                for t in terms:
                    attrs=dict(t.attributes); code=attrs.get('snomed_ct') or attrs.get('rxcui')
                    if not code: continue
                    cur.execute('''INSERT INTO terminology_concept(system,code,version,display,properties) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(system,code,version) DO UPDATE SET display=excluded.display,properties=excluded.properties,status='active' ''',(system,code,version,t.canonical_name,json.dumps({'aliases':list(t.aliases),**attrs})))
                    count+=1
                    if count%batch_size==0: c.commit()
            c.commit()
        return count
    def import_loinc_terms(self, terms, version, batch_size=1000):
        count=0
        with self.psycopg.connect(self.dsn) as c:
            with c.cursor() as cur:
                for t in terms:
                    cur.execute("""INSERT INTO terminology_concept(system,code,version,display,status,properties) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(system,code,version) DO UPDATE SET display=excluded.display,status=excluded.status,properties=excluded.properties""", ('LOINC',t.code,version,t.display,t.status,json.dumps(t.properties)))
                    count+=1
                    if count%batch_size==0: c.commit()
            c.commit()
        return count

    def import_atc_terms(self, terms, version, batch_size=1000):
        count=0
        with self.psycopg.connect(self.dsn) as c:
            with c.cursor() as cur:
                for t in terms:
                    cur.execute("""INSERT INTO terminology_concept(system,code,version,display,properties) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(system,code,version) DO UPDATE SET display=excluded.display,properties=excluded.properties,status='active'""", ('ATC',t.code,version,t.display,json.dumps({'level':t.level,'parent':t.parent,**t.attributes})))
                    if t.parent:
                        cur.execute('''INSERT INTO terminology_relationship(source_id,target_id,relationship,properties) SELECT child.id,parent.id,'is_a',%s FROM terminology_concept child JOIN terminology_concept parent ON parent.system='ATC' AND parent.code=%s AND parent.version=%s WHERE child.system='ATC' AND child.code=%s AND child.version=%s ON CONFLICT DO NOTHING''', (json.dumps({'version':version}), t.parent, version, t.code, version))
                    count+=1
                    if count%batch_size==0: c.commit()
            c.commit()
        return count

    def import_relations(self, rows, system, version, map_url='urn:unicare:import', batch_size=1000):
        """Persist intra-system ontology relations (is_a, has_ingredient, ...).

        These belong in ``terminology_relationship``, not ``terminology_mapping``:
        source and target are the SAME code system, so nothing is being translated,
        and the row's meaning lives in ``row['type']``. Writing them as mappings also
        forced a FHIR ``equivalence`` onto them, which is why 973,056 rows carried
        ``related`` — a value ConceptMap equivalence does not define at all
        (``relatedto`` is the real code), and one $translate would reject.

        ``terminology_relationship`` references ``terminology_concept(id)``, so a
        relation whose endpoints were not imported cannot be stored; those are
        counted and returned rather than silently dropped.
        """
        count=unresolved=0
        with self.psycopg.connect(self.dsn) as c:
            with c.cursor() as cur:
                for row in rows:
                    cur.execute('''INSERT INTO terminology_relationship(source_id,target_id,relationship,properties)
                        SELECT s.id,t.id,%s,%s FROM terminology_concept s, terminology_concept t
                        WHERE s.system=%s AND s.code=%s AND s.version=%s
                          AND t.system=%s AND t.code=%s AND t.version=%s
                        ON CONFLICT DO NOTHING''',
                        (row['type'], json.dumps({'source':map_url,'version':version}),
                         system,row['source'],version,system,row['target'],version))
                    if cur.rowcount: count+=1
                    else: unresolved+=1
                    if (count+unresolved)%batch_size==0: c.commit()
            c.commit()
        return {'relationships':count,'unresolved':unresolved}
