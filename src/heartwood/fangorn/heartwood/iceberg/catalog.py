"""Shared Iceberg catalog contracts for Fangorn services.

Table naming conventions and typed table-property model used by both
Roots (write path) and Xylem (read/hydration path).  Infrastructure
(the actual ``SqlCatalog`` wrapper) lives in the consuming service.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse

from pydantic import AliasChoices, BaseModel, Field, SecretStr

from fangorn.heartwood.config import BaseLoadableSettings
from fangorn.heartwood.db import make_token_minter, parse_dsn_target
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.dimensions import Dimensions
from fangorn.heartwood.utils.workspace_layout import (
    ICEBERG_WAREHOUSE_PREFIX,
    workspace_namespace,
)

_CATALOG_NAME = "fangorn"

_CATALOG_SCHEMA = "xylem"

_WAREHOUSE_PREFIX = ICEBERG_WAREHOUSE_PREFIX


class IcebergCatalogConfig(BaseLoadableSettings):
    """Shared Iceberg catalog connection parameters.

    Read from environment variables with the ``ICEBERG_`` prefix.
    Service-specific settings classes (``XylemConfig``, ``MCPServerSettings``)
    map their own prefixed fields onto this via ``iceberg_config()``.

    Environment Variables:
        ICEBERG_CATALOG_URI: PostgreSQL DSN or JDBC URI (required)
        ICEBERG_WAREHOUSE:   S3 warehouse root (required). Must be
            ``s3://<data bucket>/xylem/iceberg``
            (``fangorn.heartwood.utils.ICEBERG_WAREHOUSE_PREFIX``): the workspace
            layout check accepts Iceberg tables only under that prefix, so a
            warehouse anywhere else writes tables no workspace can read.
        ICEBERG_REGION:      AWS region for S3FileIO
        ICEBERG_IAM_AUTH:    Authenticate to the catalog DB with RDS IAM tokens
    """

    model_config = {"env_prefix": "ICEBERG_"}

    catalog_uri: SecretStr = Field(
        description="PostgreSQL DSN or JDBC URI for the Iceberg catalog"
    )
    warehouse: str = Field(description="S3 URI for the Iceberg warehouse")
    region: str = Field(
        min_length=1,
        validation_alias=AliasChoices(
            "ICEBERG_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"
        ),
        description=(
            "AWS region for S3FileIO — required; reads the ambient AWS region, "
            "overridable via ICEBERG_REGION. No default and no None."
        ),
    )
    iam_auth: bool = Field(
        default=False,
        description=(
            "Authenticate to the catalog PostgreSQL database with per-connection "
            "RDS IAM tokens instead of a password in the DSN (review/integ, "
            "where no DB password exists in the cluster). The DSN then carries "
            "only user, host, port and database; its password, if any, is "
            "ignored. Off by default: the DSN is used exactly as given."
        ),
    )

    @property
    def catalog_name(self) -> str:
        return _CATALOG_NAME

    @property
    def catalog_schema(self) -> str:
        return _CATALOG_SCHEMA

    @property
    def warehouse_prefix(self) -> str:
        return _WAREHOUSE_PREFIX

    @classmethod
    def from_fields(
        cls,
        catalog_uri: SecretStr | None,
        warehouse: str | None,
        *,
        iam_auth: bool = False,
    ) -> IcebergCatalogConfig | None:
        """Build config from optional fields; returns None if either is missing."""
        if catalog_uri and warehouse:
            return cls(
                catalog_uri=catalog_uri.get_secret_value(),
                warehouse=warehouse,
                iam_auth=iam_auth,
            )
        return None

    @staticmethod
    def warehouse_for_bucket(bucket: str) -> str:
        """Derive the Iceberg warehouse URI from a bucket name."""
        return f"s3://{bucket}/{_WAREHOUSE_PREFIX}"

    def iam_token_minter(self) -> Callable[[], str]:
        """Return a callable minting RDS IAM auth tokens for the catalog DSN.

        Only meaningful when :attr:`iam_auth` is on; the caller decides what to
        do with the token (SQLAlchemy connect hook, JDBC password, ...). The DSN
        must be a PostgreSQL URL — a raw ``jdbc:`` URI carries no user to mint
        for.

        Raises:
            ValueError: If ``iam_auth`` is off, or the DSN lacks host/user.
            RuntimeError: If boto3 is not installed.
        """
        if not self.iam_auth:
            raise ValueError("iam_token_minter() requires iam_auth to be enabled")
        dsn = self.catalog_uri.get_secret_value()
        if dsn.startswith("jdbc:"):
            raise ValueError(
                "IAM auth for the Iceberg catalog requires a PostgreSQL DSN "
                "(postgresql://user@host:port/db), not a jdbc: URI"
            )
        host, port, user = parse_dsn_target(dsn)
        return make_token_minter(host=host, port=port, user=user, region=self.region)

    def jdbc_uri(self) -> tuple[str, str | None, str | None]:
        """Parse ``catalog_uri`` into ``(jdbc_uri, user, password)``.

        With password auth, appends ``?currentSchema=<schema>`` so the JDBC
        catalog shares the same PostgreSQL schema as PyIceberg's ``SqlCatalog``.
        Under :attr:`iam_auth` it does not: the connection goes through RDS
        Proxy, and both catalog clients take the schema from the role's
        default ``search_path`` (see :meth:`pyiceberg_uri`).

        Under :attr:`iam_auth` the returned password is a freshly minted IAM
        token rather than whatever the DSN carried. Tokens expire after ~15
        minutes, so a JDBC client that reconnects later must mint again — the
        Iceberg ``JdbcCatalog`` keeps its pooled connections open for the life
        of a job, which is what makes the one-shot mint workable there.
        """
        jdbc, user, password = _parse_catalog_uri(
            self.catalog_uri.get_secret_value(), set_schema=not self.iam_auth
        )
        if self.iam_auth:
            password = self.iam_token_minter()()
        return jdbc, user, password

    def pyiceberg_uri(self) -> str:
        """Return ``catalog_uri`` ready for PyIceberg's ``SqlCatalog``.

        With password auth the URI gets ``options=-csearch_path=<schema>``.
        Under :attr:`iam_auth` it does not: the connection goes through RDS
        Proxy, which refuses the libpq ``options`` startup parameter, and the
        role's own default ``search_path`` (set by the db-init bootstrap)
        selects the schema instead. The URI then carries a freshly minted IAM
        token as its password and ``sslmode=require``. ``SqlCatalog`` connects
        during construction (it probes the catalog tables), before any caller
        can hook its engine, so the first connection has to authenticate from
        the URI alone; :func:`fangorn.heartwood.iceberg.attach_iam_auth` then re-mints
        for every connection the pool opens after that.
        """
        uri = self.catalog_uri.get_secret_value()
        if not self.iam_auth:
            return _ensure_search_path(uri)
        uri = _with_password(uri, self.iam_token_minter()())
        return _ensure_query_param(uri, "sslmode", "require")

    def pyiceberg_properties(self) -> dict[str, str]:
        """Catalog properties for constructing a PyIceberg ``SqlCatalog``.

        Single source of truth for every ``SqlCatalog(...)`` in the platform
        (roots write path + xylem read path) so S3 FileIO behaviour can't drift
        between them. Includes the S3 retry strategy: PyArrow's default is only
        3 attempts, which a review-env S3 throttling burst (``503 SlowDown`` on
        ``CreateMultipartUpload``) exceeds — failing the whole tool call on a
        transient, retryable error. ``FangornS3RetryStrategy`` raises the
        ceiling with exponential backoff.

        ``pool_pre_ping`` makes the engine test a pooled connection before
        reusing it. Under IAM auth the catalog goes through RDS Proxy, which
        closes client connections idle past its ``idleClientTimeout``; without
        the ping the next query runs on a dead socket ("SSL connection has been
        closed unexpectedly"). A replacement connection mints a fresh token via
        :func:`fangorn.heartwood.iceberg.attach_iam_auth`.
        """
        return {
            "uri": self.pyiceberg_uri(),
            "warehouse": self.warehouse,
            "pool_pre_ping": "true",
            # Pass the required region explicitly (S3FileIO reads s3.region, the
            # catalog client reads client.region) so neither resolves its own.
            "s3.region": self.region,
            "client.region": self.region,
            "s3.retry-strategy-impl": (
                "fangorn.heartwood.iceberg.s3_retry.FangornS3RetryStrategy"
            ),
        }


def _parse_catalog_uri(
    dsn: str, *, set_schema: bool = True
) -> tuple[str, str | None, str | None]:
    """Convert a PostgreSQL DSN to a JDBC URI with separate credentials.

    Args:
        dsn: PostgreSQL DSN, or a ``jdbc:`` URI returned unchanged.
        set_schema: Add ``currentSchema`` for the catalog schema.

    Returns:
        ``(jdbc_uri, user, password)``.
    """
    if dsn.startswith("jdbc:"):
        return dsn, None, None

    parsed = urlparse(dsn)
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    dbname = parsed.path.lstrip("/") if parsed.path else "fangorn"

    jdbc_params: dict[str, str] = (
        {"currentSchema": _CATALOG_SCHEMA} if set_schema else {}
    )
    qs = parse_qs(parsed.query)
    if "sslmode" in qs:
        jdbc_params["sslmode"] = qs["sslmode"][0]
        jdbc_params["ssl"] = "true"

    jdbc_query = urlencode(jdbc_params)
    jdbc_uri = f"jdbc:postgresql://{host}:{port}/{dbname}"
    if jdbc_query:
        jdbc_uri = f"{jdbc_uri}?{jdbc_query}"

    return jdbc_uri, parsed.username, parsed.password


# Internal property key constants — use FangornTableProperties instead.
_PROP_DIMENSIONS = "fangorn.dimensions"
_PROP_SOURCE = "fangorn.source"
_PROP_TYPE = "fangorn.type"


class FangornTableProperties(BaseModel):
    """Typed contract for ``fangorn.*`` Iceberg table properties.

    Roots writes these via :meth:`to_iceberg` when creating/updating
    tables.  Xylem reads them via :meth:`from_iceberg` during catalog
    hydration.  Using a single model guarantees the two sides stay in
    sync — a field added here is immediately available to both.
    """

    dimensions: Dimensions | None = None
    """Dimensional capabilities (spatial CRS/extent, temporal range)."""

    source: str | None = None
    """Origin server identifier (e.g. ``roots-geospatial-geoprocessing``)."""

    dataset_type: str | None = None
    """Dataset type enum value (e.g. ``SPATIAL``, ``TABULAR``)."""

    @classmethod
    def property_keys(cls) -> frozenset[str]:
        """Every ``fangorn.*`` key this model owns.

        A writer that means to be authoritative — one finalizing a table an
        earlier write already described — must clear the keys it no longer
        asserts, because :meth:`to_iceberg` omits them and Iceberg properties are
        append-only.
        """
        return frozenset({_PROP_DIMENSIONS, _PROP_SOURCE, _PROP_TYPE})

    def to_iceberg(self) -> dict[str, str]:
        """Serialize to Iceberg table property strings.

        Only non-None fields are included — Iceberg properties are
        append-only so omitting a key leaves any existing value intact.
        """
        props: dict[str, str] = {}
        if self.dimensions is not None:
            props[_PROP_DIMENSIONS] = self.dimensions.model_dump_json(exclude_none=True)
        if self.source is not None:
            props[_PROP_SOURCE] = self.source
        if self.dataset_type is not None:
            props[_PROP_TYPE] = self.dataset_type
        return props

    @classmethod
    def from_iceberg(cls, props: dict[str, str]) -> FangornTableProperties:
        """Deserialize from Iceberg table property strings.

        Tolerant of missing or malformed values — fields that cannot be
        parsed are left as ``None`` with a debug log.
        """
        dimensions = None
        raw_dims = props.get(_PROP_DIMENSIONS)
        if raw_dims:
            try:
                dimensions = Dimensions.model_validate_json(raw_dims)
            except Exception:
                logger.debug(
                    "Could not deserialize dimensions from catalog property",
                    raw=raw_dims[:200] if raw_dims else None,
                )

        return cls(
            dimensions=dimensions,
            source=props.get(_PROP_SOURCE),
            dataset_type=props.get(_PROP_TYPE),
        )


class IcebergTableNaming:
    """Deterministic Iceberg namespace / table identifier conventions.

    These match the conventions used by :class:`IcebergStorage` in Roots
    so that Xylem can locate a table by ``(workspace_id, source, dataset_id)``
    without importing Roots.
    """

    @staticmethod
    def namespace(workspace_id: str) -> str:
        """Iceberg namespace for a workspace."""
        return workspace_namespace(workspace_id)

    @staticmethod
    def table_id(workspace_id: str, source: str, dataset_id: str) -> str:
        """Fully-qualified Iceberg table identifier.

        Returns:
            ``"{namespace}.{source}_{dataset_id}"`` with hyphens replaced
            by underscores.
        """
        ns = IcebergTableNaming.namespace(workspace_id)
        safe_source = source.replace("-", "_")
        safe_id = dataset_id.replace("-", "_")
        return f"{ns}.{safe_source}_{safe_id}"


def _ensure_search_path(uri: str, schema: str = _CATALOG_SCHEMA) -> str:
    """Ensure a PostgreSQL URI sets ``search_path`` to the given schema."""
    if not uri.startswith(("postgresql://", "postgres://")):
        return uri

    parsed = urlparse(uri)
    params = parse_qs(parsed.query)

    options = params.get("options", [])
    if any("search_path" in o for o in options):
        return uri

    options.append(f"-csearch_path={schema}")
    params["options"] = options
    new_query = urlencode(params, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def _ensure_query_param(uri: str, key: str, value: str) -> str:
    """Add ``key=value`` to the URI query string unless ``key`` is already set."""
    parsed = urlparse(uri)
    params = parse_qs(parsed.query)
    if key in params:
        return uri
    params[key] = [value]
    return urlunparse(parsed._replace(query=urlencode(params, doseq=True)))


def _with_password(uri: str, password: str) -> str:
    """Return ``uri`` with its userinfo password replaced by ``password``.

    The password is percent-encoded: an RDS IAM token is a presigned URL and
    carries ``?``, ``&``, ``=`` and ``%`` that would otherwise be parsed as
    part of the netloc or query.
    """
    parsed = urlparse(uri)
    user = quote(parsed.username or "", safe="")
    host = parsed.hostname or ""
    if ":" in host:  # bare IPv6 literal
        host = f"[{host}]"
    netloc = f"{user}:{quote(password, safe='')}@{host}"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return urlunparse(parsed._replace(netloc=netloc))
