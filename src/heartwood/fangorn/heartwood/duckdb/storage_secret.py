"""The DuckDB S3 secret that carries a workspace's read credentials.

With scoped credentials on, a DuckDB connection holds exactly one S3 secret,
``fangorn_storage``, in one of two states:

- **deny** between queries: scoped to every S3 scheme, pointing at a host that
  cannot resolve. A path read with no workspace credentials fails without a
  network call, and is never signed with the pod's own credentials.
- **workspace** for the length of one query: the workspace's credentials,
  scoped to every S3 scheme. S3 (the reader role's policy) is what refuses
  keys outside the workspace, not the scope.

Both states replace the same named secret, so there is never a second secret
that a longer or equal scope could make DuckDB prefer. The connection must
also be opened with ``allow_persistent_secrets`` off and the ``s3_*`` settings
blank, or DuckDB falls back to stored secrets or ``AWS_*`` environment keys.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.heartwood.duckdb.sql import sql_quote

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

    from fangorn.heartwood.aws.scoped_credentials import ScopedCredentials

__all__ = [
    "BLANK_S3_SETTINGS",
    "SCOPED_CONNECT_CONFIG",
    "STORAGE_SECRET_NAME",
    "deny_secret_sql",
    "prepare_scoped_connection",
    "workspace_secret_sql",
]

STORAGE_SECRET_NAME = "fangorn_storage"

# Every scheme DuckDB's httpfs routes to S3.
_SCOPES = "['s3://', 's3n://', 's3a://']"

# RFC 6761 reserves .invalid: it never resolves, so a denied read makes no
# network call.
_DENY_ENDPOINT = "fangorn-storage-denied.invalid"

BLANK_S3_SETTINGS = (
    "SET s3_access_key_id=''",
    "SET s3_secret_access_key=''",
    "SET s3_session_token=''",
)
"""Clear the fallback httpfs settings so nothing signs with ``AWS_*`` env keys."""

SCOPED_CONNECT_CONFIG: dict[str, bool] = {"allow_persistent_secrets": False}
"""Merge into ``duckdb.connect(config=...)`` for a scoped connection.

Stored secrets would otherwise give a path the storage secret denies a second
way in.
"""


def _endpoint_options(region: str | None, endpoint: str | None, use_ssl: bool) -> str:
    parts = []
    if region:
        parts.append(f", REGION '{sql_quote(region)}'")
    if endpoint:
        parts.append(
            f", ENDPOINT '{sql_quote(endpoint)}', USE_SSL {str(use_ssl).lower()}, "
            "VERIFY_SSL true, URL_STYLE 'path'"
        )
    return "".join(parts)


def deny_secret_sql() -> str:
    """SQL that puts the storage secret in its deny state."""
    return (
        f"CREATE OR REPLACE TEMPORARY SECRET {STORAGE_SECRET_NAME} "
        f"(TYPE s3, KEY_ID 'denied', SECRET 'denied', "
        f"ENDPOINT '{_DENY_ENDPOINT}', SCOPE {_SCOPES})"
    )


def workspace_secret_sql(
    credentials: ScopedCredentials,
    *,
    region: str | None = None,
    endpoint: str | None = None,
    use_ssl: bool = True,
) -> str:
    """SQL that loads a workspace's credentials into the storage secret.

    The statement embeds key material: never log it.

    Args:
        credentials: The workspace's read credentials.
        region: AWS region of the data bucket.
        endpoint: Custom S3 endpoint (``host:port``), if any.
        use_ssl: Use TLS for the custom endpoint.

    Returns:
        A ``CREATE OR REPLACE TEMPORARY SECRET`` statement.
    """
    token = ""
    if credentials.session_token is not None:
        session_token = sql_quote(credentials.session_token.get_secret_value())
        token = f", SESSION_TOKEN '{session_token}'"
    return (
        f"CREATE OR REPLACE TEMPORARY SECRET {STORAGE_SECRET_NAME} "
        f"(TYPE s3, KEY_ID '{sql_quote(credentials.access_key_id)}', "
        f"SECRET '{sql_quote(credentials.secret_access_key.get_secret_value())}'"
        f"{token}{_endpoint_options(region, endpoint, use_ssl)}, SCOPE {_SCOPES})"
    )


def prepare_scoped_connection(
    conn: DuckDBPyConnection, *, ca_cert_file: str | None = None
) -> None:
    """Leave ``conn`` able to sign S3 requests only through the storage secret.

    Blanks the ``s3_*`` fallbacks and puts the storage secret in its deny
    state; load a workspace's credentials with :func:`workspace_secret_sql`
    afterwards. Open ``conn`` with :data:`SCOPED_CONNECT_CONFIG` merged into
    its config and ``httpfs`` loaded.

    Args:
        conn: A connection opened with :data:`SCOPED_CONNECT_CONFIG`.
        ca_cert_file: CA bundle for a private-CA region, if any.
    """
    if ca_cert_file:
        conn.execute(f"SET ca_cert_file='{sql_quote(ca_cert_file)}'")
    for statement in BLANK_S3_SETTINGS:
        conn.execute(statement)
    conn.execute(deny_secret_sql())
