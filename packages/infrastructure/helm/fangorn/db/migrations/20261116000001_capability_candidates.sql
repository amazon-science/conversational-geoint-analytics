-- migrate:up
SET ROLE capabilities_user;
SET search_path TO capabilities;

-- PREREQUISITE: 20261110000001_capability_versions and the roots-capabilities
-- image that writes versions are deployed. That image always sets
-- active_version_id, and from here on a row without one holds only candidate
-- versions, which the server hides.
--
-- A row an older image wrote after 20261110000001 ran has no versions. It
-- gets its v1 here, as that migration gave every row it found, so it stays
-- published.
INSERT INTO capability_versions (
    capability_id, version, state, endpoint_name, model_name, model_ref,
    description, instructions, input_schema, output_schema, dataset_ids,
    kind, sample_input, eval_metrics, backfilled, created_at
)
SELECT
    c.id, 1, 'active', c.endpoint_name, c.model_name, c.model_ref,
    c.description, c.instructions, c.input_schema, c.output_schema,
    c.dataset_ids, c.kind, c.sample_input, c.eval_metrics, TRUE, c.updated_at
FROM capabilities c
WHERE c.active_version_id IS NULL
  AND NOT EXISTS (
      SELECT 1 FROM capability_versions v WHERE v.capability_id = c.id
  );

DO $$
DECLARE
    has_stamp BOOLEAN := EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgrelid = 'capabilities.capabilities'::regclass
          AND tgname = 'capabilities_updated_at'
    );
BEGIN
    IF has_stamp THEN
        ALTER TABLE capabilities DISABLE TRIGGER capabilities_updated_at;
    END IF;
    UPDATE capabilities c SET active_version_id = v.id
    FROM capability_versions v
    WHERE v.capability_id = c.id
      AND v.state = 'active'
      AND c.active_version_id IS NULL;
    IF has_stamp THEN
        ALTER TABLE capabilities ENABLE TRIGGER capabilities_updated_at;
    END IF;
END $$;

-- The SHA-256 of a version's interface (kind, input and output schema), as
-- roots_mlops.capabilities.schema_diff computes it. Like the rest of a version it is
-- written once. NULL on versions recorded before it was.
ALTER TABLE capability_versions ADD COLUMN IF NOT EXISTS schema_hash VARCHAR(64);

-- The endpoint reaper and endpoint retirement ask which endpoints candidates
-- are on.
CREATE INDEX IF NOT EXISTS idx_capability_versions_candidate_endpoints
    ON capability_versions(endpoint_name) WHERE state = 'candidate';

-- ROLLBACK: an older image would serve a row that holds only candidates as a
-- capability. The down deletes those rows; a helm rollback runs no down, so
-- roll this migration back before an older roots-capabilities image starts.

RESET ROLE;

-- migrate:down
SET ROLE capabilities_user;
SET search_path TO capabilities;

-- Capabilities that were never published, with their candidates (by cascade).
-- The versions this backfilled stay: they are copies of their rows.
DELETE FROM capabilities c
WHERE c.active_version_id IS NULL
  AND EXISTS (SELECT 1 FROM capability_versions v WHERE v.capability_id = c.id);
DROP INDEX IF EXISTS idx_capability_versions_candidate_endpoints;
ALTER TABLE capability_versions DROP COLUMN IF EXISTS schema_hash;

RESET ROLE;
