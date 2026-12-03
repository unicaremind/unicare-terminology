-- ValueSet is-a expansion walks from each parent to its children.
-- The existing primary key supports only the opposite direction.
CREATE INDEX IF NOT EXISTS terminology_relationship_parent_idx
    ON terminology_relationship(target_id, relationship, source_id);
