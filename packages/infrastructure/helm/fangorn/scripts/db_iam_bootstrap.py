"""Prepare an IAM-token login for db-init, and hand it to the main container.

Runs as an init container of the db-init Job when ``database.iamAuth`` is on.
Two jobs, in order:

1. Check that the master user logs in with an IAM token. db-init holds no
   password and no Secrets Manager access. The cluster's master user is
   IAM-only (``MasterUserAuthenticationType=iam-db-auth``, set by the Database
   stack), so a refused token means that setting or this pod's
   ``rds-db:connect`` grant is wrong, and this fails saying so.
2. Write a freshly minted token, and a ready-to-use admin URL, into the
   in-memory ``/credentials`` volume the main container reads. RDS IAM tokens
   are accepted for ~15 minutes when ESTABLISHING a connection (an established
   session is unaffected), which is why the token is minted here rather than
   carried in the chart, and why the main container must start promptly.

The token is never logged.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import quote

import psycopg2

from fangorn.heartwood.db import make_token_minter

DEFAULT_CREDENTIALS_DIR = "/credentials"
TOKEN_FILE = "admin.token"
URL_FILE = "admin.url"
SSL_MODE = "require"

# Aurora reports a rejected IAM token through these messages. Anything else — an
# unreachable host, a missing database, a TLS failure — is a different defect
# and is re-raised as it is.
AUTH_FAILURE_MARKERS = (
    "pam authentication failed",
    "password authentication failed",
    "no password supplied",
)


def is_auth_failure(exc: Exception) -> bool:
    """Whether ``exc`` is Postgres rejecting the credential we presented.

    Args:
        exc: The exception raised by :func:`psycopg2.connect`.

    Returns:
        ``True`` when the failure is authentication, not connectivity.
    """
    message = str(exc).lower()
    return any(marker in message for marker in AUTH_FAILURE_MARKERS)


def connect(*, host: str, port: int, dbname: str, user: str, password: str):
    """Open a TLS connection to Postgres with an explicit credential."""
    return psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password,
        sslmode=SSL_MODE,
    )


def verify_iam_login(*, host: str, port: int, dbname: str, user: str, mint) -> None:
    """Open and close one connection authenticated with a fresh IAM token."""
    conn = connect(host=host, port=port, dbname=dbname, user=user, password=mint())
    conn.close()


def write_credentials(
    directory: Path, *, host: str, port: int, dbname: str, user: str, token: str
) -> Path:
    """Write the token and an admin URL for the main container.

    The URL percent-encodes the token: an RDS auth token is a presigned query
    string full of ``&``, ``=`` and ``%`` characters, which libpq and dbmate
    would otherwise read as URL structure.

    Args:
        directory: The shared in-memory volume.
        host: Direct cluster host the token was minted for.
        port: Postgres port.
        dbname: Database name.
        user: Master user the token authenticates.
        token: A freshly minted RDS IAM auth token.

    Returns:
        The path of the URL file.
    """
    directory.mkdir(parents=True, exist_ok=True)
    url = (
        f"postgresql://{user}:{quote(token, safe='')}@{host}:{port}/{dbname}"
        f"?sslmode={SSL_MODE}"
    )
    for name, content in ((TOKEN_FILE, token), (URL_FILE, url)):
        path = directory / name
        path.write_text(content)
        path.chmod(0o600)
    return directory / URL_FILE


def _required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"ERROR: {name} is required but empty")
    return value


def main() -> int:
    """Check IAM login works, then publish a token for the main container."""
    host = _required_env("DB_DIRECT_HOST")
    port = int(os.environ.get("DB_PORT", "5432"))
    dbname = _required_env("DB_NAME")
    user = _required_env("DB_ADMIN_USER")
    region = os.environ.get("AWS_DEFAULT_REGION") or os.environ.get("AWS_REGION")
    credentials_dir = Path(os.environ.get("CREDENTIALS_DIR", DEFAULT_CREDENTIALS_DIR))

    mint = make_token_minter(host=host, port=port, user=user, region=region)

    print(f"Checking IAM login for {user}@{host}:{port}", flush=True)
    try:
        verify_iam_login(host=host, port=port, dbname=dbname, user=user, mint=mint)
    except psycopg2.Error as exc:
        if not is_auth_failure(exc):
            raise
        raise SystemExit(
            f"ERROR: {user} refused an IAM token. The master user is IAM-only "
            "only when the cluster has MasterUserAuthenticationType=iam-db-auth "
            "(the Database stack sets it; re-run the CDK deploy if the cluster "
            "predates it). Otherwise check this pod's rds-db:connect grant."
        ) from exc
    print("IAM login works", flush=True)

    path = write_credentials(
        credentials_dir, host=host, port=port, dbname=dbname, user=user, token=mint()
    )
    print(f"Wrote admin connection URL to {path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
