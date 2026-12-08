"""Tests for db_password_scan.py, the in-cluster half of verify-db-passwordless.sh.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The scan's value is that it cannot report PASS by accident. So these pin the
classification: a refusal passes, an accepted password fails, and anything that
never reached the credential check (timeout, DNS) fails as inconclusive rather
than passing as a refusal. A fake ``connect`` stands in for psycopg2.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import psycopg2
import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "db_password_scan.py"

CLUSTER = "fangorn-review3-db.cluster-abc.us-west-1.rds.amazonaws.com"
PROXY = "fangorn-review3-db-proxy.proxy-abc.us-west-1.rds.amazonaws.com"
MASTER_PASSWORD = "old-master-password"
ADMIN_TOKEN = "iam-token-for-admin"
SERVICE_USERS = [
    "warden_user",
    "xylem_user",
    "entmoot_user",
    "capabilities_user",
    "mlflow_user",
]

PAM_REFUSAL = psycopg2.OperationalError(
    'connection to server failed: FATAL:  PAM authentication failed for user "x"'
)
PROXY_REFUSAL = psycopg2.OperationalError(
    "FATAL:  The IAM authentication failed for the role fangorn_admin. Check the"
    " IAM token for this role and try again."
)
TIMEOUT = psycopg2.OperationalError("connection to server timed out")


@pytest.fixture
def scan() -> ModuleType:
    spec = importlib.util.spec_from_file_location("db_password_scan", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["db_password_scan"] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop("db_password_scan", None)


def _document(**overrides) -> dict:
    document = {
        "cluster_host": CLUSTER,
        "proxy_host": PROXY,
        "port": 5432,
        "dbname": "fangorn",
        "admin_user": "fangorn_admin",
        "admin_token": ADMIN_TOKEN,
        "service_users": SERVICE_USERS,
        "candidates": [
            {
                "user": "fangorn_admin",
                "password": MASTER_PASSWORD,
                "source": "fangorn-review3-db-credentials-AbC",
            }
        ],
    }
    document.update(overrides)
    return document


def _admin_session(rows: list[tuple[str, bool]]) -> MagicMock:
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = rows
    return conn


ALL_IAM = (
    [("rdsadmin", False, None)]
    + [
        (user, True, [f"search_path={user.removesuffix('_user')}"])
        for user in SERVICE_USERS
    ]
    + [("fangorn_admin", True, None)]
)


def _connector(
    *, password_outcome: dict[str, Exception | None], rows=ALL_IAM
) -> MagicMock:
    """Fake connect: token logins open an admin session; passwords per host."""

    def connect(**kwargs):
        if kwargs["password"] == ADMIN_TOKEN:
            return _admin_session(rows)
        outcome = password_outcome[kwargs["host"]]
        if outcome is not None:
            raise outcome
        return MagicMock()

    return MagicMock(side_effect=connect)


class TestPasswordAttempts:
    def test_refused_everywhere_and_all_roles_iam_passes(self, scan):
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}
        )

        passed, lines = scan.run_scan(_document(), connect)

        assert passed is True
        assert any("fangorn_admin@cluster" in ln and "refused" in ln for ln in lines)
        assert any("fangorn_admin@proxy" in ln and "refused" in ln for ln in lines)

    def test_accepted_password_fails_the_scan(self, scan):
        connect = _connector(password_outcome={CLUSTER: None, PROXY: PROXY_REFUSAL})

        passed, lines = scan.run_scan(_document(), connect)

        assert passed is False
        assert (
            "FAIL password login fangorn_admin@cluster "
            "(fangorn-review3-db-credentials-AbC): ACCEPTED"
        ) in "\n".join(lines)

    def test_timeout_is_inconclusive_not_a_refusal(self, scan):
        connect = _connector(password_outcome={CLUSTER: TIMEOUT, PROXY: PROXY_REFUSAL})

        passed, lines = scan.run_scan(_document(), connect)

        assert passed is False
        assert any(
            ln.startswith("FAIL password login fangorn_admin@cluster")
            and "inconclusive" in ln
            for ln in lines
        )

    def test_no_candidates_is_the_iam_auth_norm(self, scan):
        # Under IAM auth nothing stores a database password the scan may read;
        # the catalogue check is what proves no password can log in.
        connect = _connector(password_outcome={})

        passed, lines = scan.run_scan(_document(candidates=[]), connect)

        assert lines[0] == "PASS no stored database passwords to try"
        assert not any(ln.startswith("FAIL") for ln in lines)
        assert passed is True

    def test_every_attempt_uses_tls_and_a_timeout(self, scan):
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}
        )

        scan.run_scan(_document(), connect)

        for call in connect.call_args_list:
            assert call.kwargs["sslmode"] == "require"
            assert call.kwargs["connect_timeout"] == 10

    def test_passwords_and_tokens_are_never_printed(self, scan):
        connect = _connector(password_outcome={CLUSTER: None, PROXY: TIMEOUT})

        _, lines = scan.run_scan(_document(), connect)

        report = "\n".join(lines)
        assert MASTER_PASSWORD not in report
        assert ADMIN_TOKEN not in report


class TestCatalogue:
    def test_password_capable_role_fails(self, scan):
        rows = ALL_IAM + [("legacy_user", False, None)]
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}, rows=rows
        )

        passed, lines = scan.run_scan(_document(), connect)

        assert passed is False
        assert (
            "FAIL login role legacy_user: NOT an rds_iam member (password-capable)"
            in lines
        )

    def test_aws_managed_roles_are_not_findings(self, scan):
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}
        )

        _, lines = scan.run_scan(_document(), connect)

        assert "PASS login role rdsadmin: AWS-managed, not checked" in lines

    def test_missing_service_user_fails(self, scan):
        rows = [row for row in ALL_IAM if row[0] != "mlflow_user"]
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}, rows=rows
        )

        passed, lines = scan.run_scan(_document(), connect)

        assert passed is False
        assert "FAIL service user mlflow_user: missing or cannot log in" in lines

    def test_admin_iam_login_failure_fails(self, scan):
        def connect(**kwargs):
            if kwargs["password"] == ADMIN_TOKEN:
                raise PROXY_REFUSAL
            raise PAM_REFUSAL

        passed, lines = scan.run_scan(_document(), MagicMock(side_effect=connect))

        assert passed is False
        assert lines[-1].startswith(f"FAIL admin IAM login to {CLUSTER} failed")

    def test_admin_login_goes_to_the_cluster_endpoint(self, scan):
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}
        )

        scan.run_scan(_document(), connect)

        token_calls = [
            c for c in connect.call_args_list if c.kwargs["password"] == ADMIN_TOKEN
        ]
        assert [c.kwargs["host"] for c in token_calls] == [CLUSTER]
        assert token_calls[0].kwargs["user"] == "fangorn_admin"


class TestServiceSearchPath:
    def test_missing_role_search_path_fails(self, scan):
        rows = [
            (name, iam, None if name == "xylem_user" else cfg)
            for name, iam, cfg in ALL_IAM
        ]
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}, rows=rows
        )

        passed, lines = scan.run_scan(_document(), connect)

        assert passed is False
        assert (
            "FAIL service user xylem_user: role default search_path=xylem missing "
            "(has none)"
        ) in lines

    def test_wrong_schema_fails(self, scan):
        rows = [
            (name, iam, ["search_path=public"] if name == "mlflow_user" else cfg)
            for name, iam, cfg in ALL_IAM
        ]
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}, rows=rows
        )

        passed, _ = scan.run_scan(_document(), connect)

        assert passed is False

    def test_every_service_user_reports_its_schema(self, scan):
        connect = _connector(
            password_outcome={CLUSTER: PAM_REFUSAL, PROXY: PROXY_REFUSAL}
        )

        passed, lines = scan.run_scan(_document(), connect)

        assert passed is True
        assert (
            "PASS service user capabilities_user: default search_path=capabilities"
            in lines
        )
