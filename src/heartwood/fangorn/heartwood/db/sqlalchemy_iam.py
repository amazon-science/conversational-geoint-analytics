"""SQLAlchemy create-engine plugin for RDS IAM database authentication.

Some consumers build their engine from a URL and nothing else — MLflow reads
``MLFLOW_BACKEND_STORE_URI`` and calls ``create_engine`` itself, so there is no
constructor argument to hand a password provider to and no import hook to run.
SQLAlchemy's plugin entry points are the seam: adding ``?plugin=rds_iam`` to the
URL is enough to make every connection that engine opens authenticate with a
freshly minted RDS IAM token.

    postgresql://mlflow_user@proxy.internal:5432/fangorn?sslmode=require&plugin=rds_iam

The token is minted per connection (they are accepted for ~15 minutes when
establishing one), so a long-lived pool never holds a stale credential. The
region comes from the environment, which is what boto3 resolves from anyway.

This is the same ``do_connect`` mechanism ``fangorn.heartwood.iceberg.attach_iam_auth``
uses for the PyIceberg catalog, and the same token minter
(:func:`fangorn.heartwood.db.make_token_minter`) as the asyncpg pools. The difference is
only how it is activated: there, a call the service makes; here, the URL.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from sqlalchemy import event
from sqlalchemy.engine import CreateEnginePlugin

from fangorn.heartwood.db.iam import DEFAULT_PORT, make_token_minter
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine
    from sqlalchemy.engine.url import URL

__all__ = ["RdsIamPlugin"]

IAM_SSL_MODE = "require"
# libpq modes that already require TLS; IAM auth leaves them as the DSN set them
# so a stricter verify-ca/verify-full is never downgraded.
_TLS_REQUIRING_MODES = frozenset({"require", "verify-ca", "verify-full"})


class RdsIamPlugin(CreateEnginePlugin):
    """Authenticate every connection of an engine with an RDS IAM token.

    Registered as the ``rds_iam`` SQLAlchemy plugin entry point, so it is
    activated by ``?plugin=rds_iam`` on the URL and by nothing else.
    """

    def __init__(self, url: URL, kwargs: dict[str, Any]) -> None:
        """Capture the token target from the URL.

        Args:
            url: The engine URL, still carrying the ``plugin`` query argument.
            kwargs: ``create_engine`` keyword arguments (untouched — this plugin
                takes all of its configuration from the URL and the
                environment).
        """
        super().__init__(url, kwargs)
        self._host = url.host
        self._port = url.port or DEFAULT_PORT
        self._user = url.username
        self._region = os.environ.get("AWS_REGION") or os.environ.get(
            "AWS_DEFAULT_REGION"
        )

    def update_url(self, url: URL) -> URL:
        """Return the URL the dialect should see.

        Unchanged: SQLAlchemy strips ``plugin`` and ``plugins`` itself before
        calling this (``URL._instantiate_plugins``), and this plugin claims no
        query arguments of its own, so there is nothing left to remove. The
        method still has to exist — the base class raises
        ``NotImplementedError``.
        """
        return url

    def engine_created(self, engine: Engine) -> None:
        """Attach the per-connection token provider to ``engine``.

        Raises:
            ValueError: If the URL has no host or no username — there is
                nothing to mint a token for.
        """
        if not self._host or not self._user:
            raise ValueError(
                "The rds_iam plugin requires a URL with host and username; got "
                f"host={self._host!r}, user={self._user!r}"
            )

        mint = make_token_minter(
            host=self._host, port=self._port, user=self._user, region=self._region
        )

        @event.listens_for(engine, "do_connect")
        def _inject_iam_token(
            dialect: Any, conn_rec: Any, cargs: list[Any], cparams: dict[str, Any]
        ) -> None:
            cparams["password"] = mint()
            # IAM auth needs TLS: upgrade weaker modes, keep stricter ones.
            if cparams.get("sslmode") not in _TLS_REQUIRING_MODES:
                cparams["sslmode"] = IAM_SSL_MODE

        logger.info(
            "Engine authenticating with RDS IAM tokens",
            url=engine.url.render_as_string(hide_password=True),
        )
