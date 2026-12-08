"""Guards on the MLflow ``db-upgrade`` schema self-heal.

The init container drops this role's tables and rebuilds the MLflow store when a
newer MLflow left an Alembic head this image can't downgrade — but only in
ephemeral envs. That is a ``DROP TABLE`` loop behind a two-term conjunction plus
an allowlist enforced by which file a key lives in. Both are load-bearing and
otherwise unasserted, so a future edit that loosens either half would arm
unconditional data loss with unit CI green.

Three things are pinned here:

- The render gate: ``MLFLOW_RESET_ON_MIGRATION_CONFLICT`` is absent by default
  and only rendered when ``resetOnMigrationConflict`` is set.
- The allowlist: the flag is truthy only in the ``review`` overlay, and
  absent/false in the chart default, the durable ``integ`` overlay (it holds the
  scheduled eval sweep's history), and the ``template``/``local`` scaffolds.
- The behaviour: the rendered ``python -c`` body is executed against a stub
  ``_initialize_tables``/engine, asserting the reset fires only when BOTH the
  flag is set AND the failure is the downgrade conflict — every other exception
  propagates untouched — and that the drop is owner-scoped and lock-bounded.

- The lock timeout: ``resetLockTimeout`` is rendered into SQL, so the render
  fails unless it is a positive number followed by ``ms``, ``s`` or ``min``.

No cluster, no network: the SQL layer is faked, mirroring the fake-``kubectl``
approach in ``test_secret_render_guards.py``.

Known gaps — what only a real PostgreSQL decides, and no test here covers: that
the kubelet's ``$$``/``$(VAR)`` expansion of the container args leaves the
script intact, that psycopg accepts the SQL as rendered, that ``pg_tables``
returns exactly the tables the role owns in its schema, and that the drops
honour ``lock_timeout`` and roll back together. (Upstream covers these in
``packages/tests/migrations/test_mlflow_reset_on_conflict.py``; the fork drops
that test because it builds its own role, schema and tables outside
``dbmate_harness``.)
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest
import yaml
from helm_test_helpers import (
    AWS_ENV_VALUES_FILES,
    CHART_PATH,
    CLUSTERS_DIR,
)

LOCAL_VALUES = CLUSTERS_DIR / "local" / "values.yaml"
RESET_ENV = "MLFLOW_RESET_ON_MIGRATION_CONFLICT"
_LOCATE_ERROR = "Can't locate revision identified by 'abc123'"


def _render_mlflow(*sets: str) -> subprocess.CompletedProcess[str]:
    """Render templates/mlflow.yaml with the local values and MLOps on."""
    args = [
        "helm",
        "template",
        "fangorn",
        str(CHART_PATH),
        "-f",
        str(LOCAL_VALUES),
        "--set",
        "mlops.enabled=true",
        "--show-only",
        "templates/mlflow.yaml",
        *sets,
    ]
    return subprocess.run(args, capture_output=True, text=True, timeout=30)  # nosec B603 B607


def _db_upgrade_container(*sets: str) -> dict:
    """Render templates/mlflow.yaml and return the db-upgrade init container."""
    args = [
        "helm",
        "template",
        "fangorn",
        str(CHART_PATH),
        "-f",
        str(LOCAL_VALUES),
        "--set",
        "mlops.enabled=true",
        "--show-only",
        "templates/mlflow.yaml",
        *sets,
    ]
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)  # nosec B603 B607
    assert result.returncode == 0, f"mlflow render failed:\n{result.stderr}"
    deployment = next(
        d
        for d in yaml.safe_load_all(result.stdout)
        if d and d.get("kind") == "Deployment"
    )
    container = next(
        c
        for c in deployment["spec"]["template"]["spec"]["initContainers"]
        if c["name"] == "db-upgrade"
    )
    return container


def _reset_flag(values_path: Path):
    """mlops.mlflow.database.resetOnMigrationConflict from a values file, or None."""
    if not values_path.exists():
        return None
    data = yaml.safe_load(values_path.read_text()) or {}
    return (
        data
        .get("mlops", {})
        .get("mlflow", {})
        .get("database", {})
        .get("resetOnMigrationConflict")
    )


# ---------------------------------------------------------------------------
# Render gate
# ---------------------------------------------------------------------------


def test_reset_env_absent_by_default() -> None:
    """With no override the wipe switch must not reach the container at all."""
    container = _db_upgrade_container()
    names = [e["name"] for e in container["env"]]
    assert RESET_ENV not in names, (
        f"{RESET_ENV} rendered without resetOnMigrationConflict being set"
    )


def test_reset_env_present_only_when_flag_set() -> None:
    """Setting the flag renders the env var as the string the guard compares to."""
    container = _db_upgrade_container(
        "--set", "mlops.mlflow.database.resetOnMigrationConflict=true"
    )
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env.get(RESET_ENV) == "true", (
        "the guard compares against the literal 'true'; a different value "
        "silently disables the self-heal"
    )


def test_stringy_false_does_not_arm_the_wipe() -> None:
    """The gate matches "true" exactly, so a stringy value reads as it looks.

    A bare `if resetOnMigrationConflict` would treat every non-empty string as
    truthy, so `resetOnMigrationConflict: "false"` supplied from outside the repo
    overlays would arm an unconditional DROP while reading as disabled.
    """
    container = _db_upgrade_container(
        "--set-string", "mlops.mlflow.database.resetOnMigrationConflict=false"
    )
    names = [e["name"] for e in container["env"]]
    assert RESET_ENV not in names, "a stringy 'false' armed the schema wipe"


@pytest.mark.parametrize("value", ["500ms", "30s", "2min"])
def test_reset_lock_timeout_accepts_a_plain_interval(value: str) -> None:
    result = _render_mlflow(
        "--set-string", f"mlops.mlflow.database.resetLockTimeout={value}"
    )
    assert result.returncode == 0, result.stderr
    assert f"SET LOCAL lock_timeout = '{value}'" in result.stdout


@pytest.mark.parametrize("value", ["30 seconds", "30s' OR '1", "30", "1h", "0s"])
def test_reset_lock_timeout_rejects_anything_else(value: str) -> None:
    """The value is rendered into SQL, so only digits and a unit get through."""
    result = _render_mlflow(
        "--set-string", f"mlops.mlflow.database.resetLockTimeout={value}"
    )
    assert result.returncode != 0, f"rendered with resetLockTimeout={value!r}"
    assert "resetLockTimeout must be a positive number followed by" in result.stderr


# ---------------------------------------------------------------------------
# Allowlist — enforced here, not just by which file the key lives in
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Allowlist — enforced here, not just by which file the key lives in
# ---------------------------------------------------------------------------


def test_chart_default_never_enables_the_reset() -> None:
    """The shipped default is the safe one: no automatic data loss anywhere."""
    assert _reset_flag(CHART_PATH / "values.yaml") is False


def test_reset_enabled_only_in_ephemeral_overlays() -> None:
    """Exactly the review overlay opts in; every other cluster does not.

    The allowlist is otherwise a comment plus which file the key happens to live
    in. This walks every clusters/*/values.yaml and asserts the flag is truthy
    only for the ephemeral env — so a copy into template/ (what new-env
    scaffolds), local/, or integ/ (whose MLflow store holds the scheduled eval
    sweep's history) fails here instead of shipping a wipe into a real store.
    """
    # A local literal, not set(AWS_ENV_VALUES_FILES): that constant means "all AWS
    # env values files", and widening it for a new durable env would silently turn
    # the `flag is True` branch below into a requirement that the new env arm the
    # wipe. Keep the two concepts separate.
    ephemeral = {"review"}  # envs whose MLflow store is disposable
    assert ephemeral <= set(AWS_ENV_VALUES_FILES), (
        "an ephemeral env lost its values file"
    )

    for cluster_dir in sorted(p for p in CLUSTERS_DIR.iterdir() if p.is_dir()):
        flag = _reset_flag(cluster_dir / "values.yaml")
        if cluster_dir.name in ephemeral:
            assert flag is True, (
                f"{cluster_dir.name} is an ephemeral env but does not enable the "
                "migration-conflict reset"
            )
        else:
            assert not flag, (
                f"{cluster_dir.name} enables resetOnMigrationConflict — the "
                "MLflow schema wipe must never be armed outside review"
            )


# ---------------------------------------------------------------------------
# Behaviour — the rendered body against a stubbed SQL layer
# ---------------------------------------------------------------------------

_FAKE_SQLALCHEMY = """
import json, os
_LOG = os.environ["FAKE_SQL_LOG"]
def _rec(e):
    with open(_LOG, "a") as f:
        f.write(json.dumps(e) + "\\n")
# The tables the reset finds it owns in its schema (what pg_tables returns).
_OWNED = [("mlflow", "alembic_version"), ("mlflow", "runs")]
class _Rows:
    def __init__(self, rows):
        self._rows = rows
    def all(self):
        return self._rows
class _Preparer:
    def quote_identifier(self, name):
        return '"' + name.replace('"', '""') + '"'
class _Dialect:
    identifier_preparer = _Preparer()
class _Conn:
    dialect = _Dialect()
    def execute(self, sql):
        _rec({"exec": sql})
        return _Rows(_OWNED if "pg_tables" in sql else [])
class _Begin:
    def __enter__(self):
        return _Conn()
    def __exit__(self, *a):
        return False
class _Engine:
    def begin(self):
        return _Begin()
def text(sql):
    return sql
def create_engine(uri):
    _rec({"create_engine": uri})
    return _Engine()
"""

# The rebuild fails until a DROP has run (the schema stays broken until reset),
# then succeeds — unless FAKE_REBUILD_ERROR forces a post-drop crash.
_FAKE_MLFLOW_UTILS = """
import json, os
_LOG = os.environ["FAKE_SQL_LOG"]
_STATE = os.environ["FAKE_STATE_FILE"]
def _rec(e):
    with open(_LOG, "a") as f:
        f.write(json.dumps(e) + "\\n")
def _dropped():
    try:
        return any("DROP TABLE" in json.loads(x).get("exec", "")
                   for x in open(_LOG) if x.strip())
    except FileNotFoundError:
        return False
def _initialize_tables(engine):
    try:
        with open(_STATE) as f:
            n = int(f.read() or "0")
    except FileNotFoundError:
        n = 0
    with open(_STATE, "w") as f:
        f.write(str(n + 1))
    _rec({"init_call": n + 1})
    if _dropped():
        if os.environ.get("FAKE_REBUILD_ERROR"):
            raise Exception(os.environ["FAKE_REBUILD_ERROR"])
        return
    if os.environ.get("FAKE_INIT_ERROR"):
        raise Exception(os.environ["FAKE_INIT_ERROR"])
"""


class _Result:
    def __init__(self, returncode: int, calls: list[dict], stdout: str):
        self.returncode = returncode
        self.calls = calls
        self.stdout = stdout

    @property
    def init_calls(self) -> int:
        return sum(1 for c in self.calls if "init_call" in c)

    @property
    def dropped(self) -> bool:
        return any("DROP TABLE" in c.get("exec", "") for c in self.calls)

    @property
    def execs(self) -> list[str]:
        return [c["exec"] for c in self.calls if "exec" in c]


def _run_body(tmp_path: Path, *, reset_env, init_error, rebuild_error=None) -> _Result:
    """Execute the rendered db-upgrade python against faked mlflow/sqlalchemy."""
    body = _db_upgrade_container()["args"][-1]

    fakes = tmp_path / "fakes"
    (fakes / "mlflow" / "store" / "db").mkdir(parents=True)
    (fakes / "sqlalchemy.py").write_text(_FAKE_SQLALCHEMY)
    for pkg in (
        fakes / "mlflow",
        fakes / "mlflow" / "store",
        fakes / "mlflow" / "store" / "db",
    ):
        (pkg / "__init__.py").write_text("")
    (fakes / "mlflow" / "store" / "db" / "utils.py").write_text(_FAKE_MLFLOW_UTILS)

    body_file = tmp_path / "body.py"
    body_file.write_text(body)
    log = tmp_path / "sql.log"
    log.write_text("")

    # PYTHONPATH=fakes only, so our stub sqlalchemy/mlflow shadow any real ones
    # installed in the venv; everything else the body needs is stdlib.
    env = {
        **os.environ,
        "PYTHONPATH": str(fakes),
        "MLFLOW_BACKEND_STORE_URI": "postgresql://u:p@h/d",
        "FAKE_SQL_LOG": str(log),
        "FAKE_STATE_FILE": str(tmp_path / "state"),
    }
    for key in (RESET_ENV, "FAKE_INIT_ERROR", "FAKE_REBUILD_ERROR"):
        env.pop(key, None)
    if reset_env is not None:
        env[RESET_ENV] = reset_env
    if init_error is not None:
        env["FAKE_INIT_ERROR"] = init_error
    if rebuild_error is not None:
        env["FAKE_REBUILD_ERROR"] = rebuild_error

    proc = subprocess.run(  # nosec B603 B607
        [sys.executable, str(body_file)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines() if line]
    return _Result(proc.returncode, calls, proc.stdout)


def test_clean_boot_never_touches_the_schema(tmp_path) -> None:
    """No migration conflict ⇒ initialize once and stop, regardless of the flag."""
    for reset_env in (None, "true"):
        result = _run_body(
            tmp_path / f"clean-{reset_env}", reset_env=reset_env, init_error=None
        )
        assert result.returncode == 0
        assert result.init_calls == 1
        assert not result.dropped, "a clean boot dropped tables"
        assert "reset triggered by" not in result.stdout, (
            "a clean boot logged a schema reset"
        )


def test_conflict_without_flag_propagates(tmp_path) -> None:
    """The downgrade conflict alone must NOT wipe — the flag is the second term."""
    result = _run_body(tmp_path, reset_env=None, init_error=_LOCATE_ERROR)
    assert result.returncode != 0, "the conflict was swallowed without the flag set"
    assert result.init_calls == 1
    assert not result.dropped


def test_other_error_with_flag_propagates(tmp_path) -> None:
    """The flag alone must NOT wipe — a non-conflict failure is the first term.

    Guards against the broader-than-intended match: any exception whose text
    lacks 'Can't locate revision' must propagate even in an ephemeral env.
    """
    result = _run_body(
        tmp_path,
        reset_env="true",
        init_error="could not connect to server: Connection refused",
    )
    assert result.returncode != 0, "a connection failure took the wipe path"
    assert result.init_calls == 1
    assert not result.dropped


def test_conflict_with_flag_resets_then_rebuilds(tmp_path) -> None:
    """Both terms true ⇒ drop this role's tables, bounded, then rebuild."""
    result = _run_body(tmp_path, reset_env="true", init_error=_LOCATE_ERROR)
    assert result.returncode == 0, "the self-heal did not recover the conflict"
    # The initial failure, then the rebuild after the drop.
    assert result.init_calls == 2, "the store was not rebuilt after the reset"
    assert result.dropped, "the reset path ran without dropping tables"

    joined = "\n".join(result.execs)
    # Owner- AND schema-scoped: mlflow_user owns nothing outside the mlflow schema,
    # and the loop is confined to the current schema, so even a DSN that lost its
    # search_path cannot reach co-tenant tables.
    assert "tableowner = current_user" in joined
    assert "schemaname = current_schema()" in joined
    # Only the tables that lookup returned are dropped, each identifier quoted.
    drops = [e for e in result.execs if e.startswith("DROP TABLE")]
    assert drops == [
        'DROP TABLE IF EXISTS "mlflow"."alembic_version" CASCADE',
        'DROP TABLE IF EXISTS "mlflow"."runs" CASCADE',
    ]
    # The drop's table locks are bounded so a live writer fails fast and legibly
    # instead of hanging helm --wait; the rebuild keeps the server default.
    assert any("lock_timeout" in e for e in result.execs)

    # The prints are the whole diagnostic surface for an unrecoverable wipe, and
    # the completion line must come only after the rebuild actually ran.
    assert "reset triggered by" in result.stdout
    assert result.stdout.index("dropped; rebuilding") < result.stdout.index(
        "reset complete"
    )


def test_rebuild_failure_after_drop_does_not_log_success(tmp_path) -> None:
    """If the rebuild fails after the drop, the container must exit non-zero and
    never print the completion line.

    This is the worst outcome to misreport: the store is empty and the log is the
    only telemetry, so a completion line printed before the rebuild would assert a
    healthy store while the container crash-loops.
    """
    result = _run_body(
        tmp_path,
        reset_env="true",
        init_error=_LOCATE_ERROR,
        rebuild_error="disk full during CREATE TABLE",
    )
    assert result.returncode != 0, "a failed rebuild reported success"
    assert result.dropped
    assert "dropped; rebuilding" in result.stdout
    assert "reset complete" not in result.stdout, "logged a rebuild that never finished"
