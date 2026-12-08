"""Tests for the rds_iam SQLAlchemy create-engine plugin.

Pure unit tests: boto3 is mocked (as in test_iam.py) and no connection is ever
opened. `create_engine` does not connect, so resolving the plugin through the
entry point is safe here — and resolving it is half of what these tests are
for. The other half is the connect-time behaviour, driven by firing the
`do_connect` event the way SQLAlchemy's pool does.
"""

from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine

from fangorn.heartwood.db import iam as iam_module
from fangorn.heartwood.db.sqlalchemy_iam import RdsIamPlugin

# The URL the chart renders for MLflow under IAM auth (no `options`: RDS Proxy
# refuses it; the schema comes from the role default search_path).
IAM_URL = (
    "postgresql://mlflow_user@proxy.example.internal:5432/fangorn"
    "?sslmode=require&plugin=rds_iam"
)


@pytest.fixture
def mock_rds_client(monkeypatch):
    client = MagicMock()
    client.generate_db_auth_token.side_effect = [
        "token-1",
        "token-2",
        "token-3",
    ]
    boto3_mock = MagicMock()
    boto3_mock.client.return_value = client
    monkeypatch.setattr(iam_module, "boto3", boto3_mock, raising=False)
    monkeypatch.setattr(iam_module, "HAS_BOTO3", True)
    return client


@pytest.fixture
def region_env(monkeypatch):
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


def _fire_do_connect(engine, cparams: dict) -> dict:
    """Run the engine's do_connect listeners over one connect's parameters.

    This is what the pool's connect function does (`engine/create.py`): the
    listeners on the dialect are handed the mutable `cparams` dict and may
    rewrite it before the DBAPI sees it.
    """
    for listener in engine.dialect.dispatch.do_connect:
        listener(engine.dialect, None, [], cparams)
    return cparams


class TestPluginResolution:
    def test_plugin_loads_from_the_url(self, mock_rds_client, region_env):
        # The entry point is the whole activation mechanism: MLflow only ever
        # passes a URL, so if `rds_iam` does not resolve, nothing else can make
        # it authenticate.
        engine = create_engine(IAM_URL)
        assert len(list(engine.dialect.dispatch.do_connect)) == 1

    def test_plugin_argument_never_reaches_the_dbapi(self, mock_rds_client, region_env):
        engine = create_engine(IAM_URL)
        assert "plugin" not in engine.url.query
        _cargs, cparams = engine.dialect.create_connect_args(engine.url)
        assert "plugin" not in cparams
        # The rest of the URL is left alone, because the plugin claims no query
        # arguments of its own.
        assert dict(engine.url.query) == {"sslmode": "require"}
        other = create_engine(IAM_URL + "&application_name=mlflow")
        assert other.url.query["application_name"] == "mlflow"

    def test_an_engine_without_the_plugin_gets_no_listener(self):
        engine = create_engine("postgresql://u@h:5432/d")
        assert not engine.dialect._has_events

    def test_update_url_is_a_no_op(self, mock_rds_client, region_env):
        from sqlalchemy.engine import make_url

        url = make_url("postgresql://u@h:5432/d")
        plugin = RdsIamPlugin(url, {})
        assert plugin.update_url(url) == url


class TestTokenInjection:
    def test_password_is_a_fresh_token_per_connect(self, mock_rds_client, region_env):
        engine = create_engine(IAM_URL)
        first = _fire_do_connect(engine, {"host": "proxy.example.internal"})
        second = _fire_do_connect(engine, {"host": "proxy.example.internal"})
        assert first["password"] == "token-1"
        assert second["password"] == "token-2"

    @pytest.mark.parametrize("weaker", ["disable", "allow", "prefer", None])
    def test_tls_is_forced(self, mock_rds_client, region_env, weaker):
        engine = create_engine(IAM_URL)
        cparams = _fire_do_connect(
            engine, {} if weaker is None else {"sslmode": weaker}
        )
        assert cparams["sslmode"] == "require"

    @pytest.mark.parametrize("stricter", ["verify-ca", "verify-full"])
    def test_stricter_tls_is_kept(self, mock_rds_client, region_env, stricter):
        # Same policy as fangorn.heartwood.iceberg.attach_iam_auth: never downgrade.
        engine = create_engine(IAM_URL)
        cparams = _fire_do_connect(engine, {"sslmode": stricter})
        assert cparams["sslmode"] == stricter

    def test_token_targets_the_url_host_port_and_user(
        self, mock_rds_client, region_env
    ):
        engine = create_engine(IAM_URL)
        _fire_do_connect(engine, {})
        assert mock_rds_client.generate_db_auth_token.call_args.kwargs == {
            "DBHostname": "proxy.example.internal",
            "Port": 5432,
            "DBUsername": "mlflow_user",
            "Region": "us-east-1",
        }

    def test_default_port_when_the_url_omits_it(self, mock_rds_client, region_env):
        engine = create_engine("postgresql://xylem_user@proxy.example/d?plugin=rds_iam")
        _fire_do_connect(engine, {})
        assert mock_rds_client.generate_db_auth_token.call_args.kwargs["Port"] == 5432

    def test_aws_region_wins_over_aws_default_region(
        self, mock_rds_client, region_env, monkeypatch
    ):
        monkeypatch.setenv("AWS_REGION", "eu-west-1")
        engine = create_engine(IAM_URL)
        _fire_do_connect(engine, {})
        assert (
            mock_rds_client.generate_db_auth_token.call_args.kwargs["Region"]
            == "eu-west-1"
        )

    def test_one_rds_client_per_engine(self, mock_rds_client, region_env, monkeypatch):
        engine = create_engine(IAM_URL)
        _fire_do_connect(engine, {})
        _fire_do_connect(engine, {})
        assert iam_module.boto3.client.call_count == 1
        assert mock_rds_client.generate_db_auth_token.call_count == 2


class TestErrors:
    def test_a_url_without_a_username_is_refused(self, mock_rds_client, region_env):
        # A passwordless DSN with no user is the misconfiguration this plugin
        # cannot paper over: there is no principal to mint a token for.
        with pytest.raises(ValueError, match="host and username"):
            create_engine("postgresql://proxy.example:5432/fangorn?plugin=rds_iam")

    def test_missing_boto3_is_reported(self, monkeypatch, region_env):
        monkeypatch.setattr(iam_module, "HAS_BOTO3", False)
        with pytest.raises(RuntimeError, match="requires boto3"):
            create_engine(IAM_URL)
