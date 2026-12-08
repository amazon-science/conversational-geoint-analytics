"""Tests for ``db_admin_dsn`` in ssm-helpers.sh.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

Out-of-band maintenance — the review schema reset in helm-destroy.sh and the CI
capability/dataset sweeps — connects to Postgres as the master user. Under IAM
database auth there is no password to read anywhere, so the helper mints an IAM
token against the CLUSTER endpoint (the master user is not registered with the
proxy) and percent-encodes it, because a presigned token is full of characters a
URL parser would otherwise consume. Under password auth it reads the
fangorn-db-credentials Secret, exactly as the callers used to inline.

`aws` and `kubectl` are stubbed on PATH; nothing here touches AWS or a cluster.
"""

from __future__ import annotations

import base64
import subprocess  # nosec B404
from pathlib import Path

_HELPERS = Path(__file__).resolve().parents[1] / "ssm-helpers.sh"

ENDPOINT = "fangorn-review1-db.cluster-abc.us-east-1.rds.amazonaws.com"
# A realistic RDS auth token: a presigned query string, so every reserved
# character the encoder has to deal with is present.
TOKEN = (
    f"{ENDPOINT}:5432/?Action=connect&DBUser=fangorn_admin&X-Amz-Signature=ab%2Fcd+ef"
)
ENCODED_TOKEN = (
    "fangorn-review1-db.cluster-abc.us-east-1.rds.amazonaws.com%3A5432%2F%3F"
    "Action%3Dconnect%26DBUser%3Dfangorn_admin%26X-Amz-Signature%3Dab%252Fcd%2Bef"
)
K8S_DSN = "postgresql://fangorn_admin:fromk8s@direct.example:5432/fangorn"


def _run(
    tmp_path: Path,
    *,
    iam_auth: str,
    k8s_dsn: str | None,
    token: str | None = TOKEN,
    endpoint: str = ENDPOINT,
    db_name: str = "fangorn",
) -> tuple[int, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # One aws stub for both calls the helper can make: the SSM lookups and the
    # token presign. An empty answer models a parameter that does not exist.
    token_body = f'printf "%s" "{token}"' if token is not None else "exit 254"
    (bindir / "aws").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$*" == *"generate-db-auth-token"* ]]; then\n'
        f"  {token_body}\n"
        "  exit 0\n"
        "fi\n"
        'case "$*" in\n'
        f'  *database/iam-auth*) printf "%s" "{iam_auth}" ;;\n'
        f'  *database/endpoint*) printf "%s" "{endpoint}" ;;\n'
        '  *database/port*) printf "%s" "5432" ;;\n'
        f'  *database/name*) printf "%s" "{db_name}" ;;\n'
        "  *) exit 254 ;;\n"
        "esac\n"
    )
    if k8s_dsn is None:
        (bindir / "kubectl").write_text("#!/usr/bin/env bash\nexit 1\n")
    else:
        encoded = base64.b64encode(k8s_dsn.encode()).decode()
        (bindir / "kubectl").write_text(
            f'#!/usr/bin/env bash\nprintf "%s" "{encoded}"\n'
        )
    for name in ("aws", "kubectl"):
        (bindir / name).chmod(0o755)

    result = subprocess.run(  # nosec B607
        ["bash", "-c", f'. "{_HELPERS}"; db_admin_dsn review1'],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin",
            "HOME": str(tmp_path),
        },
    )
    return result.returncode, result.stdout


class TestIamAuth:
    def test_mints_a_token_against_the_cluster_endpoint(self, tmp_path):
        rc, out = _run(tmp_path, iam_auth="true", k8s_dsn=K8S_DSN)
        assert rc == 0
        assert out == (
            f"postgresql://fangorn_admin:{ENCODED_TOKEN}@{ENDPOINT}:5432/fangorn"
            "?sslmode=require"
        )

    def test_the_k8s_secret_is_never_read_under_iam_auth(self, tmp_path):
        # The Secret may still exist from an earlier password-auth deploy; using
        # it would authenticate with a password this topology has abolished.
        rc, out = _run(tmp_path, iam_auth="true", k8s_dsn=K8S_DSN)
        assert rc == 0
        assert "fromk8s" not in out

    def test_a_failed_presign_is_a_non_zero_exit(self, tmp_path):
        rc, out = _run(tmp_path, iam_auth="true", k8s_dsn=None, token=None)
        assert rc == 1
        assert out == ""

    def test_an_unknown_cluster_endpoint_is_a_non_zero_exit(self, tmp_path):
        rc, out = _run(tmp_path, iam_auth="true", k8s_dsn=None, endpoint="")
        assert rc == 1
        assert out == ""


class TestPasswordAuth:
    def test_reads_the_dsn_from_the_k8s_secret(self, tmp_path):
        rc, out = _run(tmp_path, iam_auth="false", k8s_dsn=K8S_DSN)
        assert rc == 0
        assert out == K8S_DSN

    def test_absent_iam_auth_parameter_takes_the_password_path(self, tmp_path):
        # An environment whose CDK predates the parameter: the lookup fails and
        # the helper must not try to mint a token.
        rc, out = _run(tmp_path, iam_auth="", k8s_dsn=K8S_DSN)
        assert rc == 0
        assert out == K8S_DSN

    def test_no_secret_is_a_non_zero_exit_with_no_output(self, tmp_path):
        # The callers branch on this — an empty string with rc 0 is exactly the
        # silent skip the helper exists to remove.
        rc, out = _run(tmp_path, iam_auth="false", k8s_dsn=None)
        assert rc == 1
        assert out == ""
