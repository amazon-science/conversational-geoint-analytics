"""Tests for IAM database auth on the Iceberg catalog.

Covers the config side (``IcebergCatalogConfig.iam_auth`` and what it does to
``pyiceberg_uri()`` / ``jdbc_uri()``) and the SQLAlchemy ``do_connect`` hook
(``attach_iam_auth``). boto3 is mocked at the ``fangorn.heartwood.db.iam`` seam so no
AWS credentials are needed.
"""

from __future__ import annotations

from unittest.mock import MagicMock
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from fangorn.heartwood.db import iam as iam_module
from fangorn.heartwood.iceberg import IcebergCatalogConfig, attach_iam_auth
from fangorn.heartwood.iceberg.iam import IAM_SSL_MODE

TOKEN = "proxy.example:5432/?Action=connect&DBUser=xylem_user&X-Amz-Signature=abc%2F"
PASSWORDLESS_DSN = "postgresql://xylem_user@proxy.example:5432/fangorn?sslmode=require"
PASSWORD_DSN = "postgresql://xylem_user:static@proxy.example:5432/fangorn"


@pytest.fixture(autouse=True)
def _ambient_region(monkeypatch: pytest.MonkeyPatch) -> None:
    # IcebergCatalogConfig.region is alias-only (ICEBERG_REGION / AWS_REGION /
    # AWS_DEFAULT_REGION) — it reads the ambient region, never a kwarg.
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("ICEBERG_REGION", raising=False)


@pytest.fixture
def rds_client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    client = MagicMock()
    client.generate_db_auth_token.return_value = TOKEN
    boto3_mock = MagicMock()
    boto3_mock.client.return_value = client
    monkeypatch.setattr(iam_module, "boto3", boto3_mock, raising=False)
    monkeypatch.setattr(iam_module, "HAS_BOTO3", True)
    return client


def _config(dsn: str, *, iam_auth: bool) -> IcebergCatalogConfig:
    return IcebergCatalogConfig(
        catalog_uri=dsn, warehouse="s3://bucket/xylem/iceberg", iam_auth=iam_auth
    )


def _engine(dsn: str) -> Engine:
    # A real engine over a mock DBAPI so the do_connect event has a real target
    # and the DBAPI connect call can be inspected.
    return create_engine(dsn, module=MagicMock())


def _connect_via_pool(engine: Engine) -> None:
    engine.pool._invoke_creator(None)  # type: ignore[attr-defined]


class TestOffPath:
    """iam_auth=False leaves every existing behaviour byte-for-byte alone."""

    def test_defaults_off(self):
        cfg = IcebergCatalogConfig(catalog_uri=PASSWORD_DSN, warehouse="s3://b/w")
        assert cfg.iam_auth is False

    def test_pyiceberg_uri_unchanged(self, rds_client):
        uri = _config(PASSWORD_DSN, iam_auth=False).pyiceberg_uri()
        assert urlsplit(uri).password == "static"
        rds_client.generate_db_auth_token.assert_not_called()

    def test_jdbc_uri_returns_dsn_password(self, rds_client):
        _, user, password = _config(PASSWORD_DSN, iam_auth=False).jdbc_uri()
        assert (user, password) == ("xylem_user", "static")
        rds_client.generate_db_auth_token.assert_not_called()

    def test_attach_is_a_noop(self, rds_client):
        engine = _engine(PASSWORD_DSN)
        assert attach_iam_auth(engine, _config(PASSWORD_DSN, iam_auth=False)) is False
        rds_client.generate_db_auth_token.assert_not_called()

    def test_from_fields_forwards_flag(self):
        from pydantic import SecretStr

        cfg = IcebergCatalogConfig.from_fields(
            SecretStr(PASSWORDLESS_DSN), "s3://b/w", iam_auth=True
        )
        assert cfg is not None and cfg.iam_auth is True
        cfg = IcebergCatalogConfig.from_fields(SecretStr(PASSWORDLESS_DSN), "s3://b/w")
        assert cfg is not None and cfg.iam_auth is False


class TestPyicebergUri:
    """SqlCatalog connects in its constructor, so the URI must carry a token."""

    def test_embeds_encoded_token_and_ssl(self, rds_client):
        uri = _config(PASSWORDLESS_DSN, iam_auth=True).pyiceberg_uri()
        parts = urlsplit(uri)
        # urlsplit leaves userinfo percent-encoded; the raw token has '?', '&',
        # '=' and '%' that would otherwise split the URL.
        assert unquote(parts.password or "") == TOKEN
        assert "?" not in (parts.password or "")
        assert parts.username == "xylem_user"
        assert parts.hostname == "proxy.example"
        assert parts.port == 5432
        assert parts.path == "/fangorn"
        query = parse_qs(parts.query)
        assert query["sslmode"] == ["require"]
        # RDS Proxy refuses the libpq `options` startup parameter; the role's
        # default search_path selects the schema instead.
        assert "options" not in query

    def test_adds_sslmode_when_dsn_lacks_it(self, rds_client):
        uri = _config(
            "postgresql://xylem_user@proxy.example/fangorn", iam_auth=True
        ).pyiceberg_uri()
        assert parse_qs(urlsplit(uri).query)["sslmode"] == ["require"]

    def test_replaces_a_password_the_dsn_carried(self, rds_client):
        uri = _config(PASSWORD_DSN, iam_auth=True).pyiceberg_uri()
        assert unquote(urlsplit(uri).password or "") == TOKEN

    def test_token_minted_for_dsn_target(self, rds_client):
        _config(PASSWORDLESS_DSN, iam_auth=True).pyiceberg_uri()
        rds_client.generate_db_auth_token.assert_called_once_with(
            DBHostname="proxy.example",
            Port=5432,
            DBUsername="xylem_user",
            Region="us-east-1",
        )

    def test_region_is_the_catalog_region(self, rds_client, monkeypatch):
        monkeypatch.setattr(iam_module, "boto3", boto3 := MagicMock(), raising=False)
        boto3.client.return_value = rds_client
        monkeypatch.setenv("ICEBERG_REGION", "eu-west-1")
        _config(PASSWORDLESS_DSN, iam_auth=True).pyiceberg_uri()
        boto3.client.assert_called_once_with("rds", region_name="eu-west-1")


class TestJdbcUri:
    def test_password_is_a_fresh_token(self, rds_client):
        jdbc, user, password = _config(PASSWORDLESS_DSN, iam_auth=True).jdbc_uri()
        assert jdbc.startswith("jdbc:postgresql://proxy.example:5432/fangorn?")
        assert user == "xylem_user"
        assert password == TOKEN

    def test_iam_uri_leaves_the_schema_to_the_role_default(self, rds_client):
        # Same rule as pyiceberg_uri: no schema selector on a proxy connection,
        # so the JDBC and PyIceberg catalogs pick the schema the same way.
        jdbc, _, _ = _config(PASSWORDLESS_DSN, iam_auth=True).jdbc_uri()
        assert parse_qs(urlsplit(jdbc.removeprefix("jdbc:")).query) == {
            "sslmode": ["require"],
            "ssl": ["true"],
        }

    def test_password_uri_keeps_current_schema(self, rds_client):
        jdbc, _, _ = _config(PASSWORD_DSN, iam_auth=False).jdbc_uri()
        assert parse_qs(urlsplit(jdbc.removeprefix("jdbc:")).query)[
            "currentSchema"
        ] == ["xylem"]

    def test_raw_jdbc_uri_cannot_be_iam_authenticated(self, rds_client):
        cfg = _config("jdbc:postgresql://h:5432/db", iam_auth=True)
        with pytest.raises(ValueError, match="PostgreSQL DSN"):
            cfg.jdbc_uri()


class TestAttachIamAuth:
    def test_hook_overrides_password_per_connect(self, rds_client):
        cfg = _config(PASSWORDLESS_DSN, iam_auth=True)
        engine = _engine(PASSWORDLESS_DSN)
        assert attach_iam_auth(engine, cfg) is True

        rds_client.generate_db_auth_token.side_effect = ["tok-1", "tok-2"]
        # The pool's creator is create_engine's connect closure, which runs the
        # do_connect listeners and then the DBAPI connect — the real path a new
        # pooled connection takes, minus the pool bookkeeping.
        _connect_via_pool(engine)
        _connect_via_pool(engine)
        # Each DBAPI connect got its own token and TLS forced on.
        calls = engine.dialect.loaded_dbapi.connect.call_args_list
        assert len(calls) == 2
        assert [c.kwargs["password"] for c in calls] == ["tok-1", "tok-2"]
        assert all(c.kwargs["sslmode"] == IAM_SSL_MODE for c in calls)

    def test_a_failed_mint_is_logged_with_its_target_and_reraised(self, rds_client):
        # Both callers swallow catalog errors, so the hook itself must name the
        # cause — without ever logging a token.
        from botocore.exceptions import NoCredentialsError

        from fangorn.heartwood.logging import logger

        engine = _engine(PASSWORDLESS_DSN)
        attach_iam_auth(engine, _config(PASSWORDLESS_DSN, iam_auth=True))
        rds_client.generate_db_auth_token.side_effect = NoCredentialsError()
        records: list[str] = []
        sink = logger.add(lambda m: records.append(str(m)), level="ERROR")
        try:
            with pytest.raises(NoCredentialsError):
                _connect_via_pool(engine)
        finally:
            logger.remove(sink)
        assert len(records) == 1
        assert "RDS IAM token mint failed for the Iceberg catalog" in records[0]
        assert "xylem_user" in records[0]
        assert "proxy.example" in records[0]

    def test_hook_keeps_an_explicit_sslmode(self, rds_client):
        dsn = "postgresql://xylem_user@proxy.example:5432/fangorn?sslmode=verify-full"
        engine = _engine(dsn)
        attach_iam_auth(engine, _config(dsn, iam_auth=True))
        _connect_via_pool(engine)
        call = engine.dialect.loaded_dbapi.connect.call_args
        assert call.kwargs["sslmode"] == "verify-full"

    def test_missing_boto3_raises(self, monkeypatch):
        monkeypatch.setattr(iam_module, "HAS_BOTO3", False)
        cfg = _config(PASSWORDLESS_DSN, iam_auth=True)
        with pytest.raises(RuntimeError, match="requires boto3"):
            attach_iam_auth(_engine(PASSWORDLESS_DSN), cfg)

    def test_dsn_without_user_raises(self, rds_client):
        dsn = "postgresql://proxy.example:5432/fangorn"
        cfg = _config(dsn, iam_auth=True)
        with pytest.raises(ValueError, match="host and username"):
            attach_iam_auth(_engine(dsn), cfg)
