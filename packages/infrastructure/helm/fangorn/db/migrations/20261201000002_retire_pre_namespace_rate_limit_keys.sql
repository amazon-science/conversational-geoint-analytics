-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Per-server and per-tool rate limits are keyed by server id and qualified tool
-- name (server-id_ToolName). Roots server ids changed (see the xylem migration
-- of the same date), so limits keyed by an old id match no call. Drop them as a
-- revision of their own, recorded in the history like any other write, so the
-- admin view shows no limit that is not in force.
WITH old_ids AS (
    SELECT ARRAY[
        'roots-analytics','roots-artifacts','roots-openapi','roots-opensearch','roots-text-analysis','roots-geospatial','roots-spatial-analytics','roots-location','roots-stac','roots-ogc','roots-esri','roots-mlops','roots-kserve','roots-capabilities','roots-predictor','esri-server-1','esri-server-2','ogc-server-usgs','ogc-server-noaa'
    ]::text[] AS ids
),
cleaned AS (
    SELECT
        s.id,
        s.server_rate_limits - o.ids AS server_rate_limits,
        COALESCE(
            (
                SELECT jsonb_object_agg(e.key, e.value)
                FROM jsonb_each(s.tool_rate_limits) AS e
                WHERE split_part(e.key, '_', 1) <> ALL (o.ids)
            ),
            '{}'::jsonb
        ) AS tool_rate_limits
    FROM tool_settings AS s, old_ids AS o
    WHERE s.server_rate_limits ?| o.ids
       OR EXISTS (
            SELECT 1
            FROM jsonb_object_keys(s.tool_rate_limits) AS k
            WHERE split_part(k, '_', 1) = ANY (o.ids)
       )
),
updated AS (
    UPDATE tool_settings AS s
    SET server_rate_limits = c.server_rate_limits,
        tool_rate_limits = c.tool_rate_limits,
        revision = s.revision + 1,
        updated_at = NOW(),
        updated_by = 'migration:retire-pre-namespace-server-ids'
    FROM cleaned AS c
    WHERE s.id = c.id
    RETURNING s.revision, s.calls_per_minute, s.server_rate_limits,
              s.tool_rate_limits, s.updated_by
)
INSERT INTO tool_settings_history
    (revision, calls_per_minute, server_rate_limits, tool_rate_limits,
     action, changed_by)
SELECT revision, calls_per_minute, server_rate_limits, tool_rate_limits,
       'update', updated_by
FROM updated;

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Restore the revision before this migration's, only while this migration's is
-- still the current one: after a later admin write there is nothing to undo.
WITH current_revision AS (
    SELECT revision
    FROM tool_settings
    WHERE id = 1 AND updated_by = 'migration:retire-pre-namespace-server-ids'
),
previous AS (
    SELECT h.revision, h.server_rate_limits, h.tool_rate_limits, h.changed_by,
           h.changed_at
    FROM tool_settings_history AS h, current_revision AS c
    WHERE h.revision = c.revision - 1
    ORDER BY h.id DESC
    LIMIT 1
),
restored AS (
    UPDATE tool_settings AS s
    SET server_rate_limits = p.server_rate_limits,
        tool_rate_limits = p.tool_rate_limits,
        revision = p.revision,
        updated_by = p.changed_by,
        updated_at = p.changed_at
    FROM previous AS p
    WHERE s.id = 1
    RETURNING s.id
)
DELETE FROM tool_settings_history AS h
USING current_revision AS c
WHERE h.revision = c.revision
  AND h.changed_by = 'migration:retire-pre-namespace-server-ids'
  AND EXISTS (SELECT 1 FROM restored);

RESET ROLE;
