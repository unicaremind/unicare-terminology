CREATE TABLE IF NOT EXISTS terminology_publication_event (
  id bigserial PRIMARY KEY,
  event_type text NOT NULL,
  resource_type text NOT NULL,
  canonical_url text NOT NULL,
  version text NOT NULL,
  status text,
  actor text NOT NULL DEFAULT 'system',
  occurred_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS terminology_publication_event_time_idx
  ON terminology_publication_event(occurred_at, id);
