"""Prove that no database username/password login works in an IAM-auth environment.

Runs inside a pod in the target cluster (it needs the VPC route to Aurora and the
RDS Proxy), started by ``verify-db-passwordless.sh``. Everything it needs arrives
as one JSON document on stdin, so no credential ever appears in a pod spec:

``cluster_host``, ``proxy_host``, ``port``, ``dbname``
    Where to connect.
``admin_user``, ``admin_token``
    An RDS IAM token for the master user, used for the catalogue checks.
``service_users``
    The login roles the platform provisions.
``candidates``
    Every per-service username/password pair the environment still holds in
    Secrets Manager. Usually empty under IAM auth, where the master user has no
    password at all; check 2 covers it.

Checks:

1. Each candidate password is refused at both the cluster endpoint and the
   proxy. A successful login is a finding. An error that is not an
   authentication refusal (timeout, DNS) is inconclusive and also fails the
   scan, because it proves nothing.
2. The master user logs in with an IAM token, and from that session every login
   role other than AWS-managed ``rds*`` roles is an ``rds_iam`` member. Postgres
   refuses password authentication for ``rds_iam`` members, so this covers
   passwords the scan could not have been given.
3. Every expected service user exists, can log in, is an ``rds_iam`` member,
   and has its schema as its role-default ``search_path`` (the only way a
   proxied session selects a schema).

Prints one line per check and ``SCAN-RESULT: PASS`` or ``SCAN-RESULT: FAIL``
last. Passwords and tokens are never printed.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any

import psycopg2

CONNECT_TIMEOUT_SECONDS = 10
SSL_MODE = "require"

# Lower-cased substrings of the errors that mean the server judged the
# credential and refused it:
#   Aurora, role without a usable password .. password authentication failed
#   Aurora, rds_iam member given a password . PAM authentication failed
#   RDS Proxy with IAM required ............. The IAM authentication failed for
#                                             the role <user>
# Deliberately narrow. Any other error (timeout, DNS, TLS) is "inconclusive" and
# fails the scan: a login that never reached the credential check proves nothing.
REFUSAL_MARKERS = (
    "password authentication failed",
    "pam authentication failed",
    "the iam authentication failed for the role",
)

LOGIN_ROLES_QUERY = """
SELECT r.rolname,
       pg_has_role(r.rolname, 'rds_iam', 'MEMBER') AS is_iam,
       COALESCE(r.rolconfig, ARRAY[]::text[]) AS config
FROM pg_roles r
WHERE r.rolcanlogin
ORDER BY r.rolname
"""

Connector = Callable[..., Any]


def is_refusal(exc: Exception) -> bool:
    """Whether ``exc`` is the server refusing the credential.

    Args:
        exc: The exception raised by the connect call.

    Returns:
        ``True`` for an authentication refusal, ``False`` for anything else.
    """
    message = str(exc).lower()
    return any(marker in message for marker in REFUSAL_MARKERS)


def schema_for(user: str) -> str:
    """The schema a service user works in: ``xylem_user`` -> ``xylem``."""
    return user.removesuffix("_user")


def is_aws_managed(role: str) -> bool:
    """Whether ``role`` is one of Aurora's own roles (``rdsadmin`` and similar)."""
    return role.startswith("rds")


def try_password(
    connect: Connector,
    *,
    host: str,
    port: int,
    dbname: str,
    user: str,
    password: str,
) -> tuple[str, str]:
    """Attempt one password login.

    Args:
        connect: ``psycopg2.connect`` or a test double.
        host: Endpoint to try.
        port: Postgres port.
        dbname: Database name.
        user: Role to log in as.
        password: The password to present.

    Returns:
        ``(status, detail)`` where status is ``refused``, ``ACCEPTED`` or
        ``inconclusive``.
    """
    try:
        conn = connect(
            host=host,
            port=port,
            dbname=dbname,
            user=user,
            password=password,
            sslmode=SSL_MODE,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - every failure is classified below
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
        if is_refusal(exc):
            return "refused", first_line
        return "inconclusive", f"{type(exc).__name__}: {first_line}"
    conn.close()
    return "ACCEPTED", "password login succeeded"


def check_catalogue(
    connect: Connector,
    *,
    host: str,
    port: int,
    dbname: str,
    admin_user: str,
    admin_token: str,
    service_users: list[str],
) -> list[tuple[bool, str]]:
    """Log in with the admin IAM token and check every login role.

    Returns:
        ``(ok, message)`` per check.
    """
    results: list[tuple[bool, str]] = []
    try:
        conn = connect(
            host=host,
            port=port,
            dbname=dbname,
            user=admin_user,
            password=admin_token,
            sslmode=SSL_MODE,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
        return [(False, f"admin IAM login to {host} failed: {first_line}")]

    try:
        with conn.cursor() as cursor:
            cursor.execute(LOGIN_ROLES_QUERY)
            rows = cursor.fetchall()
            roles = {row[0]: bool(row[1]) for row in rows}
            configs = {row[0]: list(row[2] or []) for row in rows}
    finally:
        conn.close()

    results.append((True, f"admin IAM login to {host} as {admin_user} works"))

    for role in sorted(roles):
        if is_aws_managed(role):
            results.append((True, f"login role {role}: AWS-managed, not checked"))
        elif roles[role]:
            results.append((True, f"login role {role}: rds_iam member"))
        else:
            results.append((
                False,
                f"login role {role}: NOT an rds_iam member (password-capable)",
            ))

    for user in service_users:
        if user not in roles:
            results.append((False, f"service user {user}: missing or cannot log in"))
            continue
        # RDS Proxy refuses the libpq `options` parameter, so a proxied
        # session's schema comes only from this role default. Without it
        # MLflow and the Iceberg catalog silently build in `public`.
        expected = f"search_path={schema_for(user)}"
        if expected in configs[user]:
            results.append((True, f"service user {user}: default {expected}"))
        else:
            results.append((
                False,
                f"service user {user}: role default {expected} missing "
                f"(has {configs[user] or 'none'})",
            ))

    return results


def run_scan(document: dict[str, Any], connect: Connector) -> tuple[bool, list[str]]:
    """Run every check described in the module docstring.

    Args:
        document: The stdin payload.
        connect: ``psycopg2.connect`` or a test double.

    Returns:
        ``(passed, report_lines)``.
    """
    port = int(document.get("port", 5432))
    dbname = document["dbname"]
    endpoints = [
        ("cluster", document["cluster_host"]),
        ("proxy", document["proxy_host"]),
    ]
    lines: list[str] = []
    passed = True

    candidates = document.get("candidates", [])
    if not candidates:
        lines.append("PASS no stored database passwords to try")

    for candidate in candidates:
        for label, host in endpoints:
            status, detail = try_password(
                connect,
                host=host,
                port=port,
                dbname=dbname,
                user=candidate["user"],
                password=candidate["password"],
            )
            ok = status == "refused"
            passed = passed and ok
            lines.append(
                f"{'PASS' if ok else 'FAIL'} password login "
                f"{candidate['user']}@{label} ({candidate['source']}): {status}"
                f" — {detail}"
            )

    for ok, message in check_catalogue(
        connect,
        host=document["cluster_host"],
        port=port,
        dbname=dbname,
        admin_user=document["admin_user"],
        admin_token=document["admin_token"],
        service_users=list(document.get("service_users", [])),
    ):
        passed = passed and ok
        lines.append(f"{'PASS' if ok else 'FAIL'} {message}")

    return passed, lines


def main() -> int:
    """Read the payload from stdin, run the scan, print the report."""
    document = json.load(sys.stdin)
    passed, lines = run_scan(document, psycopg2.connect)
    for line in lines:
        print(line, flush=True)
    print(f"SCAN-RESULT: {'PASS' if passed else 'FAIL'}", flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
