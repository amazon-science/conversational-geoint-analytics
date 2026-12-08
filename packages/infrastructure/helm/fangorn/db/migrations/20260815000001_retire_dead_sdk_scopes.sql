-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Rewrite sdk_scopes so no row names an SDK namespace that no longer exists.
--
-- A script's sdk_scopes is the capability grant the sandbox builds its namespaces
-- from, and construction refuses a name the registry does not know — so a row
-- naming a dead namespace cannot run at all. The scope set is only valid for the
-- SDK surface it was authored against (provenance.sdk_version), and reconciling a
-- stale one at read time is not a thing the platform can do generally: it would
-- need a per-version map of every rename and removal. So the DATA is corrected
-- here, once, and the registry keeps failing loudly on anything it cannot build.
--
-- Two dead names, handled differently because they are different facts:
--
--   * ``reports`` was RENAMED to ``artifacts``. The grant survives under the new
--     name.
--   * ``catalog`` was REMOVED — its verbs became ``data.sources``, which the
--     ``data`` grant already covers. There is no successor grant, so it is
--     dropped.
--
-- Dropping ``catalog`` is what keeps the run alive: a row that kept it is refused at
-- construction, before its first line. So scripts merely carrying it as a boilerplate
-- grant run again, at the cost that a body actually calling ``catalog.*`` now fails
-- mid-run instead — accepted, since such a body is broken either way.
--
-- Idempotent by construction: the predicate is the PRESENCE of a dead name, and
-- the rewrite's output contains neither, so a second run matches no rows.
UPDATE scripts s
SET sdk_scopes = (
    -- Rebuild the array: map the renamed name, drop the removed one, keep every
    -- other grant. Ordinality carries the original position through so the
    -- rewritten list reads in the order it was authored in, and grouping on the
    -- name collapses the one collision this can produce — a row already holding
    -- ``artifacts`` alongside ``reports`` must end with one grant, not two.
    SELECT COALESCE(jsonb_agg(scope ORDER BY first_position), '[]'::jsonb)
    FROM (
        SELECT scope, MIN(ordinality) AS first_position
        FROM (
            SELECT
                CASE elem WHEN 'reports' THEN 'artifacts' ELSE elem END AS scope,
                ordinality
            FROM jsonb_array_elements_text(s.sdk_scopes)
                WITH ORDINALITY AS t(elem, ordinality)
            WHERE elem <> 'catalog'
        ) mapped
        GROUP BY scope
    ) deduped
)
-- jsonb_typeof pins the shape the rebuild above assumes. The column is written as
-- a JSON array of strings and nothing else, so this is belt-and-braces rather
-- than a real case — but jsonb_array_elements_text errors on a non-array, which
-- would abort the whole migration instead of skipping one malformed row.
WHERE jsonb_typeof(s.sdk_scopes) = 'array'
  AND (
    s.sdk_scopes @> '["reports"]'::jsonb
    OR s.sdk_scopes @> '["catalog"]'::jsonb
  );

-- Reset to the login role so dbmate's version-record INSERT into the
-- postgres-owned public.schema_migrations runs as the connection user, not
-- entmoot_user (which lacks the grant → the whole migration transaction rolls
-- back). Matches the convention in 20260810000001.
RESET ROLE;

-- migrate:down

-- Intentionally empty. Reversing this would write dead namespace names back into
-- rows that cannot run with them, and the pre-rewrite state is not recoverable
-- anyway: a row holding ``artifacts`` gives no way to tell whether it was
-- rewritten from ``reports`` or was authored that way.
SELECT 1;
