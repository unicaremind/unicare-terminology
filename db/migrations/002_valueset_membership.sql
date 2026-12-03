CREATE TABLE IF NOT EXISTS terminology_valueset_member (
  valueset_url text not null,
  valueset_version text not null,
  system text not null,
  code text,
  concept_display text,
  inactive boolean not null default false,
  excluded boolean not null default false,
  filter jsonb not null default '{}',
  properties jsonb not null default '{}',
  primary key(valueset_url, valueset_version, system, code, excluded)
);
CREATE INDEX IF NOT EXISTS terminology_valueset_member_lookup_idx ON terminology_valueset_member(valueset_url, valueset_version, system, excluded);
CREATE TABLE IF NOT EXISTS terminology_release (release_id text primary key, source text not null, checksum text not null, imported_at timestamptz not null default now(), metadata jsonb not null default '{}');
CREATE UNIQUE INDEX IF NOT EXISTS terminology_release_source_checksum_idx ON terminology_release(source, checksum);

CREATE TABLE IF NOT EXISTS tenant_terminology_code (
  tenant_id text NOT NULL,
  system text NOT NULL,
  code text NOT NULL,
  display text NOT NULL DEFAULT '',
  display_cn text NOT NULL DEFAULT '',
  is_deprecated boolean NOT NULL DEFAULT false,
  parent_code text,
  properties jsonb NOT NULL DEFAULT '{}',
  PRIMARY KEY (tenant_id, system, code)
);
CREATE INDEX IF NOT EXISTS tenant_terminology_code_text_idx
  ON tenant_terminology_code (tenant_id, system, display, display_cn);
