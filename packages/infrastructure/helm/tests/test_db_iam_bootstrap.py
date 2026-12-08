"""Drive db-init's IAM bootstrap script with a stubbed Postgres and AWS.

Under `database.iamAuth` the db-init Job has no password and no Secrets
Manager access: an init container mints an RDS IAM token for the master user
and checks it logs in. Rendering the chart cannot show any of that works — the
error a refused token must turn into, the errors that must stay as they are,
and the encoding of a token into a URL are all runtime behaviour, and each one
failing wedges the pre-upgrade hook of every deploy.

So this imports the script the chart ships and runs it against a fake
`psycopg2.connect`. No AWS, no database, no cluster.
"""

from __future__ import annotations

import importlib.util
import subprocess  # nosec B404
import sys
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote

import psycopg2
import pytest
import yaml
from helm_test_helpers import CHART_PATH

SCRIPT_PATH = CHART_PATH / "scripts" / "db_iam_bootstrap.py"

HOST = "fangorn-integ-db.cluster-abc.us-east-1.rds.amazonaws.com"
# A presigned token: every character that must be percent-encoded before it can
# sit in a URL's password field.
TOKEN = f"{HOST}:5432/?Action=connect&X-Amz-Signature=ab%2Fcd+ef"

AUTH_FAILURE = psycopg2.OperationalError(
    'FATAL:  PAM authentication failed for user "fangorn_admin"\n'
)
UNREACHABLE = psycopg2.OperationalError(
    "could not translate host name to address: Name or service not known\n"
)


def _load_script() -> ModuleType:
    """Import the chart's script file as a module."""
    spec = importlib.util.spec_from_file_location("db_iam_bootstrap", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeConnection:
    """Enough of a psycopg2 connection to be opened and closed."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class Harness:
    """The script with its Postgres and token minter stubbed."""

    def __init__(self, tmp_path: Path, monkeypatch, *, connect_outcomes: list) -> None:
        self.module = _load_script()
        self.credentials = tmp_path / "credentials"
        self.connect_calls: list[dict] = []
        self._outcomes = list(connect_outcomes)
        self.tokens_minted = 0

        def fake_connect(**kwargs):
            self.connect_calls.append(kwargs)
            outcome = self._outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return FakeConnection()

        def fake_mint() -> str:
            self.tokens_minted += 1
            return TOKEN

        monkeypatch.setattr(self.module.psycopg2, "connect", fake_connect)
        monkeypatch.setattr(
            self.module, "make_token_minter", lambda **_kwargs: fake_mint
        )
        for name, value in (
            ("DB_DIRECT_HOST", HOST),
            ("DB_PORT", "5432"),
            ("DB_NAME", "fangorn"),
            ("DB_ADMIN_USER", "fangorn_admin"),
            ("AWS_DEFAULT_REGION", "us-east-1"),
            ("CREDENTIALS_DIR", str(self.credentials)),
        ):
            monkeypatch.setenv(name, value)

    def run(self) -> int:
        return self.module.main()

    @property
    def admin_url(self) -> str:
        return (self.credentials / "admin.url").read_text()

    @property
    def token_file(self) -> str:
        return (self.credentials / "admin.token").read_text()


class TestIamLoginWorks:
    def test_one_token_login_to_the_cluster_endpoint(self, tmp_path, monkeypatch):
        harness = Harness(tmp_path, monkeypatch, connect_outcomes=[None])
        assert harness.run() == 0
        assert len(harness.connect_calls) == 1
        assert harness.connect_calls[0]["password"] == TOKEN
        assert harness.connect_calls[0]["sslmode"] == "require"
        assert harness.connect_calls[0]["user"] == "fangorn_admin"
        assert harness.connect_calls[0]["host"] == HOST

    def test_writes_a_percent_encoded_admin_url(self, tmp_path, monkeypatch):
        harness = Harness(tmp_path, monkeypatch, connect_outcomes=[None])
        harness.run()
        assert harness.admin_url == (
            "postgresql://fangorn_admin:"
            "fangorn-integ-db.cluster-abc.us-east-1.rds.amazonaws.com%3A5432%2F%3F"
            "Action%3Dconnect%26X-Amz-Signature%3Dab%252Fcd%2Bef"
            f"@{HOST}:5432/fangorn?sslmode=require"
        )
        # Decoding the password field must return the token byte for byte —
        # libpq and dbmate both decode it, and a token that loses a character is
        # an authentication failure nobody can read out of the log.
        password = harness.admin_url.split("@", 1)[0].rsplit(":", 1)[1]
        assert unquote(password) == TOKEN
        assert harness.token_file == TOKEN

    def test_credential_files_are_owner_readable_only(self, tmp_path, monkeypatch):
        harness = Harness(tmp_path, monkeypatch, connect_outcomes=[None])
        harness.run()
        for name in ("admin.url", "admin.token"):
            mode = (harness.credentials / name).stat().st_mode & 0o777
            assert mode == 0o600, name

    def test_the_url_token_is_minted_after_the_check(self, tmp_path, monkeypatch):
        # Tokens are accepted for ~15 minutes when opening a connection, so the
        # one handed to the main container must not be the one already spent.
        harness = Harness(tmp_path, monkeypatch, connect_outcomes=[None])
        harness.run()
        assert harness.tokens_minted == 2


class TestUnconvertedCluster:
    def test_a_refused_token_stops_with_the_conversion_step_named(
        self, tmp_path, monkeypatch
    ):
        harness = Harness(tmp_path, monkeypatch, connect_outcomes=[AUTH_FAILURE])
        with pytest.raises(
            SystemExit, match="MasterUserAuthenticationType=iam-db-auth"
        ):
            harness.run()
        # One attempt, with the token: there is no password to fall back to.
        assert [call["password"] for call in harness.connect_calls] == [TOKEN]
        assert not (harness.credentials / "admin.url").exists()

    def test_the_script_has_no_secrets_manager_path(self):
        source = SCRIPT_PATH.read_text()
        assert "boto3" not in source
        assert "secretsmanager" not in source
        assert "GRANT" not in source


class TestFatalErrors:
    def test_a_connectivity_error_is_re_raised_as_it_is(self, tmp_path, monkeypatch):
        # A wrong host, a missing database or a TLS failure is not "unconverted
        # cluster" and must not be reported as one.
        harness = Harness(tmp_path, monkeypatch, connect_outcomes=[UNREACHABLE])
        with pytest.raises(psycopg2.OperationalError):
            harness.run()
        assert len(harness.connect_calls) == 1

    @pytest.mark.parametrize(
        "message",
        [
            'FATAL:  PAM authentication failed for user "fangorn_admin"',
            'FATAL:  password authentication failed for user "fangorn_admin"',
            "fe_sendauth: no password supplied",
        ],
    )
    def test_authentication_messages_are_recognised(self, message):
        module = _load_script()
        assert module.is_auth_failure(psycopg2.OperationalError(message))

    @pytest.mark.parametrize(
        "message",
        [
            "could not translate host name to address",
            'FATAL:  database "fangorn" does not exist',
            "server does not support SSL, but SSL was required",
        ],
    )
    def test_other_messages_are_not(self, message):
        module = _load_script()
        assert not module.is_auth_failure(psycopg2.OperationalError(message))

    def test_a_missing_host_fails_before_connecting(self, tmp_path, monkeypatch):
        harness = Harness(tmp_path, monkeypatch, connect_outcomes=[None])
        monkeypatch.setenv("DB_DIRECT_HOST", "")
        with pytest.raises(SystemExit, match="DB_DIRECT_HOST"):
            harness.run()
        assert harness.connect_calls == []


class TestTheChartShipsThisScript:
    def test_the_configmap_carries_the_tested_file(self):
        """The rendered ConfigMap must be this file, not a copy that drifted."""
        result = subprocess.run(  # nosec B603 B607
            [
                "helm",
                "template",
                "fangorn",
                str(CHART_PATH),
                "--set",
                "dbInit.enabled=true",
                "--set",
                "database.iamAuth=true",
                "--set",
                "database.region=us-east-1",
                "--show-only",
                "templates/db-init-job.yaml",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        configmap = next(
            doc
            for doc in yaml.safe_load_all(result.stdout)
            if doc
            and doc["kind"] == "ConfigMap"
            and doc["metadata"]["name"].endswith("db-iam-bootstrap")
        )
        shipped = configmap["data"]["db_iam_bootstrap.py"]
        assert shipped.strip() == SCRIPT_PATH.read_text().strip()
