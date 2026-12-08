"""Tests for fangorn.heartwood.iceberg.scoped_catalog."""

from fangorn.heartwood.aws.scoped_credentials import ScopedCredentials
from fangorn.heartwood.iceberg import scoped_catalog


class FakeCatalog:
    """Stands in for a SqlCatalog: properties plus a shared engine."""

    def __init__(self) -> None:
        self.properties = {
            "s3.region": "us-east-1",
            "warehouse": "s3://b/xylem/iceberg",
        }
        self.engine = object()


CREDS = ScopedCredentials(
    workspace_id="ws-a",
    access_key_id="ASIAWSA",
    secret_access_key="secret",
    session_token="token",
)


class TestScopedCatalog:
    def test_no_credentials_returns_the_shared_catalog(self):
        catalog = FakeCatalog()

        assert scoped_catalog(catalog, None) is catalog

    def test_view_shares_the_engine_and_adds_the_credentials(self):
        catalog = FakeCatalog()

        view = scoped_catalog(catalog, CREDS)

        assert view is not catalog
        assert view.engine is catalog.engine
        assert view.properties["s3.access-key-id"] == "ASIAWSA"
        assert view.properties["s3.secret-access-key"] == "secret"
        assert view.properties["s3.session-token"] == "token"
        assert view.properties["s3.region"] == "us-east-1"

    def test_shared_catalog_is_left_unscoped(self):
        catalog = FakeCatalog()

        scoped_catalog(catalog, CREDS)

        assert "s3.access-key-id" not in catalog.properties
