"""IAM database-auth wiring for the entmoot Postgres stores.

IAM auth used to be forwarded store by store: each store took ``dsn``,
``iam_auth`` and ``region`` and built its own pool, so a dropped or swapped
argument in any one of seven constructors silently fell back to password auth.
Now each process builds one pool through ``fangorn.heartwood.db.build_pool`` and the
stores take only that pool, so there is nothing per store left to misforward.

These tests pin that: no store accepts connection parameters. The single
pass-through that remains — config flags to the factory to
``asyncpg.create_pool`` — is pinned per entrypoint in
``tests/api/test_main_pool_wiring.py`` (``TestIamPassThrough``).
"""

import inspect
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.persistence.offload_store import (
    PostgresOffloadStorage,
)
from fangorn.entmoot.infrastructure.persistence.postgres_alerts import (
    PostgresAlertStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_llm_settings import (
    PostgresLLMSettingsStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_model_catalog import (
    PostgresModelCatalogStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_scripts import (
    PostgresScriptStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_store import PostgresAgentStore
from fangorn.entmoot.infrastructure.persistence.session_store import (
    PostgresSessionStore,
)

ALL_STORES = [
    pytest.param(PostgresAgentStore, id="agent-store"),
    pytest.param(PostgresSessionStore, id="session-store"),
    pytest.param(PostgresOffloadStorage, id="offload-store"),
    pytest.param(PostgresScriptStore, id="script-store"),
    pytest.param(PostgresAlertStore, id="alert-store"),
    pytest.param(PostgresLLMSettingsStore, id="llm-settings-store"),
    pytest.param(PostgresModelCatalogStore, id="model-catalog-store"),
]


class TestStoresTakeOnlyThePool:
    @pytest.mark.parametrize("store_cls", ALL_STORES)
    def test_constructor_accepts_only_a_pool(self, store_cls: type) -> None:
        params = list(inspect.signature(store_cls.__init__).parameters)

        assert params == ["self", "pool"]

    @pytest.mark.parametrize("store_cls", ALL_STORES)
    def test_rejects_connection_parameters(self, store_cls: type) -> None:
        with pytest.raises(TypeError):
            store_cls(dsn="postgresql://u:p@h/db", iam_auth=True)  # type: ignore[call-arg]

    @pytest.mark.parametrize("store_cls", ALL_STORES)
    def test_runs_on_the_pool_it_is_given(self, store_cls: type) -> None:
        pool = MagicMock(name="shared-pool")

        assert store_cls(pool=pool)._pool is pool
