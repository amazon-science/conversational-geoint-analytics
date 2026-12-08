"""Static and rendered contracts for the flat-script database cutover."""

from __future__ import annotations

import re
from pathlib import Path

from helm_test_helpers import CHART_PATH, find_manifest, helm_template_with_values


def _table_definition(sql: str, table: str) -> str:
    """Extract a simple CREATE TABLE block from a schema file."""
    pattern = (
        rf"CREATE TABLE IF NOT EXISTS {re.escape(table)} \("
        r"(?P<body>.*?)\n\s*\);"
    )
    match = re.search(pattern, sql, flags=re.DOTALL)
    assert match is not None, f"CREATE TABLE block not found for {table}"
    return match.group("body")


def test_warden_binding_migration_targets_grants_only() -> None:
    """The resource binding belongs on grants, never memberships."""
    baseline = _migration("20250526000001_baseline_warden.sql")
    memberships = _table_definition(baseline, "user_workspace_memberships")
    binding = _section(
        _migration("20260804000001_bind_delegation_grants_to_resources.sql"), "up"
    )

    assert "resource_type" not in memberships
    assert "resource_id" not in memberships
    assert "user_workspace_memberships" not in binding
    assert "ALTER TABLE delegation_grants" in binding
    assert "ADD COLUMN IF NOT EXISTS resource_type VARCHAR(100)" in binding
    assert "ADD COLUMN IF NOT EXISTS resource_id VARCHAR(255)" in binding
    assert "delegation_grants_resource_binding_complete" in binding


def test_grant_migration_revokes_unbound_authority() -> None:
    """The cutover cannot preserve broad legacy scheduler grants."""
    migration = (
        CHART_PATH
        / "db/migrations/20260804000001_bind_delegation_grants_to_resources.sql"
    ).read_text()

    assert migration.startswith("-- migrate:up")
    assert "SET revoked_at = NOW()" in migration
    assert "resource_type IS NULL" in migration
    assert "resource_id IS NULL" in migration
    assert "delegation_grants_resource_binding_complete" in migration


def test_migrations_render_into_dbmate_configmap() -> None:
    """Helm packages the cutover migrations under their exact filenames."""
    manifests = helm_template_with_values({
        "global": {"imagePullPolicy": "Never"},
        "database": {
            "host": "postgres",
            "name": "fangorn",
            "superuserSecretName": "db",  # pragma: allowlist secret
        },
        "objectStorage": {"bucket": "bucket"},
        "externalAuth": {
            "provider": "keycloak",
            "keycloak": {
                "url": "http://keycloak",
                "issuerUrl": "http://keycloak",
                "realm": "fangorn",
            },
        },
        "dbInit": {"enabled": True},
        "mlops": {"enabled": False, "namespace": "fangorn-mlops"},
    })
    configmap = find_manifest(manifests, "ConfigMap", "db-migrations")
    assert configmap is not None
    data = configmap["data"]

    grant_sql = data["20260804000001_bind_delegation_grants_to_resources.sql"]
    alert_sql = data["20260804000002_rename_alert_binding_to_script_id.sql"]
    script_grants_sql = data["20260804000003_seed_script_resource_grants.sql"]
    assert "SET revoked_at = NOW()" in grant_sql
    assert "ALTER TABLE alert_rules RENAME COLUMN dataset_id TO script_id" in alert_sql
    assert "ALTER TABLE alert_events RENAME COLUMN dataset_id TO script_id" in alert_sql
    assert "CREATE INDEX IF NOT EXISTS idx_alert_rules_script" in alert_sql
    assert "'script'" in script_grants_sql


def test_local_dev_bootstrap_defines_no_delegation_grants() -> None:
    """The dev seed must not define delegation_grants — the table is dropped.

    Scheduled runs derive authority from the schedule owner's live membership
    (Warden POST /executions/scheduled); the delegation_grants table was dropped
    by 20261015000001_drop_delegation_grants.sql. The local-dev postgres-init
    ConfigMap must not resurrect it, or local dev would drift from every other
    environment — and it only stays in step because local dev runs the migrations.
    """
    local_config = (
        Path(__file__).resolve().parent.parent
        / "fangorn-data/templates/configmaps.yaml"
    ).read_text()

    # The workspace-membership table stays; it never carried grant columns.
    memberships = _table_definition(local_config, "user_workspace_memberships")
    assert "resource_type" not in memberships
    assert "resource_id" not in memberships

    # The seed neither creates delegation_grants nor references it via FK.
    assert "CREATE TABLE IF NOT EXISTS delegation_grants" not in local_config
    assert "REFERENCES delegation_grants" not in local_config

    # Load-bearing precondition: local dev applies the migrations (including the
    # drop). If dbInit were disabled, the drop would never run locally.
    local_values = (
        Path(__file__).resolve().parents[2] / "clusters/local/values.yaml"
    ).read_text()
    assert re.search(r"dbInit:\s*\n\s*enabled:\s*true", local_values), (
        "local dev no longer runs dbmate migrations, so the delegation_grants "
        "drop would never apply locally"
    )


def test_drop_delegation_grants_migration_drops_and_restores() -> None:
    """The drop migration removes the table; its down restores the full shape."""
    sql = _migration("20261015000001_drop_delegation_grants.sql")
    up = _section(sql, "up")
    down = _section(sql, "down")
    assert "DROP TABLE IF EXISTS delegation_grants" in up
    # The down recreates the table with the resource-binding columns + CHECK so a
    # rollback lands on the pre-drop shape rather than a bare baseline table.
    assert "CREATE TABLE IF NOT EXISTS delegation_grants" in down
    assert "resource_type" in down
    assert "resource_id" in down
    assert "delegation_grants_resource_binding_complete" in down


def _migration(name: str) -> str:
    return (CHART_PATH / "db/migrations" / name).read_text()


def _section(sql: str, direction: str) -> str:
    """The body of one dbmate direction block."""
    start = sql.index(f"-- migrate:{direction}")
    end = sql.find("-- migrate:", start + 1)
    return sql[start:] if end == -1 else sql[start:end]


def test_alert_rename_rollback_is_guarded_like_the_forward_migration() -> None:
    """A rollback must be conditional and re-runnable, not just the reverse.

    The forward rename tolerates partially migrated schemas. The rollback needs
    the mirrored guards so it is equally safe after a partial run and when
    invoked more than once.
    """
    down = _section(
        _migration("20260804000002_rename_alert_binding_to_script_id.sql"), "down"
    )

    for table in ("alert_rules", "alert_events"):
        rename = f"ALTER TABLE {table} RENAME COLUMN script_id TO dataset_id"
        assert rename in down, f"rollback does not restore {table}"
        # Every reverse rename sits inside a conditional block.
        before = down[: down.index(rename)]
        assert before.count("DO $$ BEGIN") > before.count("END $$;"), (
            f"{table}'s reverse rename is unguarded — the rollback is neither "
            "conditional nor safe to run twice"
        )

    # And the guard is the mirror of the forward one: act only when the new
    # column is present and the old one is absent.
    assert down.count("column_name = 'script_id'") >= 2
    assert down.count("column_name = 'dataset_id'") >= 2


def test_grant_binding_rollback_removes_its_schema_changes() -> None:
    """The rollback removes only schema objects introduced by the migration."""
    down = _section(
        _migration("20260804000001_bind_delegation_grants_to_resources.sql"), "down"
    )

    assert "DROP INDEX IF EXISTS idx_delegation_grants_resource" in down
    assert (
        "DROP CONSTRAINT IF EXISTS delegation_grants_resource_binding_complete" in down
    )
    assert "DROP COLUMN IF EXISTS resource_type" in down
    assert "DROP COLUMN IF EXISTS resource_id" in down
    assert "SET revoked_at = NULL" not in down


def test_script_resource_grants_are_migrated_for_every_role() -> None:
    """Scripts authorize as resource_type='script', so roles need script grants.

    The flat-script cutover moved script authorization off 'dataset' (scripts are
    no longer catalogue entries) but the seeded role grants covered only 'tool'
    and 'dataset'. The role-level permission check then found nothing for
    'script' and every write failed closed — a 403 "No write grant for script
    <id>" on the happy path for an ordinary workspace member, which took out the
    whole templates/components integration surface.
    """
    migration = _migration("20260804000003_seed_script_resource_grants.sql")

    assert "'script'" in migration
    # A member must be able to write and execute, not merely read: authoring
    # is a write and running a saved script is an execute.
    for subject, action in (
        ("owner", "write"),
        ("owner", "read"),
        ("owner", "execute"),
        ("member", "write"),
        ("member", "read"),
        ("member", "execute"),
        ("viewer", "read"),
    ):
        row = f"seed-role-{subject}-{action}-script"
        assert row in migration, f"migration is missing {row}"

    # Re-running a deploy must not error on the existing rows.
    assert "ON CONFLICT DO NOTHING" in _section(migration, "up")
    # And the rollback removes only what it added.
    assert "DELETE FROM resource_permissions" in _section(migration, "down")


# ---------------------------------------------------------------------------
# Scripts + alerts move to entmoot (20260810000001 / 20260810000002)
# ---------------------------------------------------------------------------


def test_script_copy_preserves_ids_so_grants_are_not_orphaned() -> None:
    """The copy must carry ids over verbatim, not mint new ones.

    A scheduled script's delegation grant is bound to ``resource_id`` = the script
    id (20260804000001). Re-keying on copy would leave every existing grant
    pointing at an id that no longer exists, so the scheduler would validate the
    grant, find no matching script, and silently stop firing — with no error
    anywhere, because nothing is technically broken.
    """
    up = _section(_migration("20260810000001_create_entmoot_scripts.sql"), "up")

    assert "INSERT INTO entmoot.scripts" in up
    assert "FROM xylem.scripts" in up
    # `id` is in BOTH the column list and the SELECT, i.e. carried, not generated.
    insert_block = up[up.index("INSERT INTO entmoot.scripts") :]
    assert insert_block.count("workspace_id, id, name") >= 2, (
        "id must be copied, not regenerated"
    )
    # Schedule state has to survive too, or a live cron is silently dropped.
    for column in ("cron_schedule", "schedule_enabled", "schedule_context"):
        assert insert_block.count(column) >= 2, f"{column} is not carried over"
    # Re-running a deploy must not fail on rows already copied.
    assert "ON CONFLICT (workspace_id, id) DO NOTHING" in up


def test_script_copy_runs_as_the_login_role_not_entmoot_user() -> None:
    """Reading xylem.scripts as entmoot_user is a permission error.

    bootstrap grants entmoot_user USAGE on schema ``entmoot`` only, so the copy
    must happen after RESET ROLE (as the migration's superuser connection).
    Widening entmoot_user to reach into xylem would leave a standing cross-schema
    privilege behind to serve a one-time copy.
    """
    up = _section(_migration("20260810000001_create_entmoot_scripts.sql"), "up")

    reset_at = up.index("RESET ROLE")
    copy_at = up.index("FROM xylem.scripts")
    assert reset_at < copy_at, (
        "the cross-schema copy must come AFTER RESET ROLE, or it fails with "
        "'permission denied for schema xylem'"
    )
    # bootstrap must NOT have been widened to compensate.
    bootstrap = (CHART_PATH / "sql/init/00-bootstrap.sql").read_text()
    assert "ON SCHEMA xylem TO entmoot_user" not in bootstrap


def test_the_source_table_survives_the_copy() -> None:
    """The UP must not drop xylem.scripts — that is a separate, later migration.

    Copy-then-drop in one migration leaves a rollback with nowhere to fall back
    to, and the rollout is deliberately two deploys.
    """
    sql = _migration("20260810000001_create_entmoot_scripts.sql")
    up, down = _section(sql, "up"), _section(sql, "down")

    assert "DROP TABLE" not in up.replace("DROP TABLE IF EXISTS scripts", "")
    # Strip comments before asserting: the DOWN *explains* that it leaves
    # xylem.scripts alone, so a raw substring check would match its own comment.
    down_code = "\n".join(
        line for line in down.split("\n") if not line.strip().startswith("--")
    )
    assert "xylem." not in down_code, (
        "the DOWN must only remove what the UP created; it must not touch the "
        f"source schema: {down_code}"
    )
    # The DOWN still cleans up the new table + its indexes.
    assert "DROP TABLE IF EXISTS scripts" in down
    assert "idx_scripts_schedule_enabled" in down
    assert "idx_scripts_workspace_name" in down


def test_scheduler_discovery_and_name_lookup_stay_indexed() -> None:
    """Both indexed reads the move relies on must exist in the new table.

    The scheduler queries schedule-enabled rows every 60s and save-by-name
    resolves (workspace_id, name); without these, each becomes a full scan of a
    table that grows by design.
    """
    up = _section(_migration("20260810000001_create_entmoot_scripts.sql"), "up")

    assert "idx_scripts_schedule_enabled" in up
    assert "WHERE schedule_enabled" in up, "the schedule index must be partial"
    assert "idx_scripts_workspace_name" in up
    # NOT unique: existing workspaces already carry duplicate-named scripts, so a
    # unique constraint would fail to create.
    assert "CREATE UNIQUE INDEX" not in up.split("idx_scripts_workspace_name")[0][-120:]


def test_version_column_exists_so_the_model_can_round_trip() -> None:
    """``Script.version`` had no column, so it could never persist.

    The scheduler needs it to tell "this script predates a breaking SDK change"
    from "this script has a bug". Distinct from ``provenance.sdk_version``, which
    records the SDK surface rather than the content revision.
    """
    up = _section(_migration("20260810000001_create_entmoot_scripts.sql"), "up")
    assert "version" in _table_definition(up, "scripts")


def test_alerts_cascade_from_their_script() -> None:
    """A monitor must not outlive the script that declares it.

    While alerts lived in xylem, ``script_id`` was an unenforced string pointing
    at another service's table, so deleting a script left permanently-stale cards
    that nothing would ever update again. Co-location makes it a real FK.
    """
    up = _section(_migration("20260810000002_create_entmoot_alerts.sql"), "up")
    alerts = _table_definition(up, "alerts")

    assert "FOREIGN KEY (workspace_id, script_id)" in alerts
    assert "REFERENCES scripts (workspace_id, id)" in alerts
    assert "ON DELETE CASCADE" in alerts


def test_alert_copy_skips_monitors_whose_script_is_gone() -> None:
    """The copy must be filtered, or the FK rolls the whole migration back.

    ``xylem.alerts.script_id`` was an unenforced string, so live rows may point at
    a script that no longer exists. The FK added here cannot represent those, so an
    unfiltered ``INSERT ... SELECT`` would fail the constraint and abort the
    migration — taking the table creation with it.
    """
    up = _section(_migration("20260810000002_create_entmoot_alerts.sql"), "up")

    assert "FROM xylem.alerts" in up, "live monitors must be carried over"
    # The guard the FK depends on: only rows whose script resolves.
    assert "WHERE EXISTS (" in up
    assert "FROM entmoot.scripts s" in up
    assert "ON CONFLICT (workspace_id, id) DO NOTHING" in up


def test_alert_dismissals_are_carried_over() -> None:
    """Monitor state re-declares itself on the next run; a dismissal does not.

    Losing acknowledgements makes every previously-dismissed card re-notify at
    once, which is the one non-self-healing loss in this migration.
    """
    up = _section(_migration("20260810000002_create_entmoot_alerts.sql"), "up")

    assert "FROM xylem.alert_acknowledgements k" in up
    assert "ON CONFLICT (user_id, workspace_id, alert_id) DO NOTHING" in up


def test_alert_copy_runs_as_the_login_role() -> None:
    """entmoot_user has USAGE on schema entmoot only.

    Reading xylem.alerts as that role fails with "permission denied for schema
    xylem", so the RESET ROLE must come before the copy — not just at the end for
    dbmate's version record.
    """
    up = _section(_migration("20260810000002_create_entmoot_alerts.sql"), "up")

    assert up.index("RESET ROLE;") < up.index("FROM xylem.alerts"), (
        "RESET ROLE must precede the cross-schema read"
    )


def test_both_new_migrations_are_packaged_for_dbmate() -> None:
    """Helm must ship them under their exact filenames or they never run."""
    manifests = helm_template_with_values({
        "global": {"imagePullPolicy": "Never"},
        "database": {
            "host": "postgres",
            "name": "fangorn",
            "superuserSecretName": "db",
        },
        "objectStorage": {"bucket": "bucket"},
        "externalAuth": {
            "provider": "keycloak",
            "keycloak": {
                "url": "http://keycloak",
                "issuerUrl": "http://keycloak",
                "realm": "fangorn",
            },
        },
        "dbInit": {"enabled": True},
        "mlops": {"enabled": False, "namespace": "fangorn-mlops"},
    })
    data = find_manifest(manifests, "ConfigMap", "db-migrations")["data"]

    assert "20260810000001_create_entmoot_scripts.sql" in data
    assert "20260810000002_create_entmoot_alerts.sql" in data


def test_the_alert_backfill_is_a_separate_migration() -> None:
    """The copy must not live ONLY in an already-applied migration.

    dbmate records a migration as applied and never re-runs it, so EDITING one is a
    silent no-op. ``20260810000002`` shipped mid-development without a copy block;
    every environment that deployed the branch before the copy existed has it
    recorded as applied and would never carry the rows over. Confirmed on the dev
    cluster: 33 monitors whose script resolved, plus all 3 acknowledgements, were
    still only in xylem while the migration sat recorded as applied.

    So the backfill is its own migration. On a fresh database 002 does the copy and
    this is a no-op; on an already-migrated one 002 is skipped and this does the
    work — the outcome cannot depend on which revision of the branch an environment
    deployed first.
    """
    up = _section(_migration("20260812000001_backfill_entmoot_alerts.sql"), "up")

    assert "FROM xylem.alerts" in up
    assert "FROM xylem.alert_acknowledgements" in up
    # Same FK-safe filter — an unfiltered copy aborts on the orphans.
    assert "FROM entmoot.scripts s" in up
    # Re-runnable, since it applies to databases that may already hold the rows.
    assert "ON CONFLICT (workspace_id, id) DO NOTHING" in up
    # And guarded on the NATURAL key, not just the id. A monitor is addressed by
    # (workspace, script, name) and there is a unique index on it, so a script that
    # has run since the table was created has already re-declared its monitors
    # under NEW ids — the stale row's id is free but its natural key is taken.
    # Without this the migration ABORTS with a duplicate-key error, which is what
    # happened on the dev cluster: "duplicate key value violates unique constraint
    # idx_alerts_script_name". Skipping is also the correct precedence: live
    # declared state is newer than a pre-move snapshot.
    assert "AND e.name = a.name" in up
    assert "ON CONFLICT (user_id, workspace_id, alert_id) DO NOTHING" in up
    # Cross-schema read needs the login role, as in the original.
    assert up.index("RESET ROLE;") < up.index("FROM xylem.alerts")


def test_the_backfill_is_packaged_for_dbmate() -> None:
    """It only runs if Helm ships it under its exact filename."""
    manifests = helm_template_with_values({
        "global": {"imagePullPolicy": "Never"},
        "database": {
            "host": "postgres",
            "name": "fangorn",
            "superuserSecretName": "db",
        },
        "objectStorage": {"bucket": "bucket"},
        "externalAuth": {
            "provider": "keycloak",
            "keycloak": {
                "url": "http://keycloak",
                "issuerUrl": "http://keycloak",
                "realm": "fangorn",
            },
        },
        "dbInit": {"enabled": True},
        "mlops": {"enabled": False, "namespace": "fangorn-mlops"},
    })
    configmap = find_manifest(manifests, "ConfigMap", "db-migrations")
    assert configmap is not None
    assert "20260812000001_backfill_entmoot_alerts.sql" in configmap["data"]
