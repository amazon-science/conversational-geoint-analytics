"""Tests for verify-db-passwordless.sh.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The wrapper gathers every stored database password, checks the cluster for
credential objects, and runs db_password_scan.py in a pod. These pin that it
passes only on a clean environment, that credentials reach the pod on stdin (not
in its spec), and that password-auth environments are reported as not
applicable. `aws` and `kubectl` are stubbed; `jq` is real.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "verify-db-passwordless.sh"
MASTER_ARN = (
    "arn:aws:secretsmanager:us-west-1:111122223333:secret:"
    "fangorn-review3-db-credentials-AbC"
)
MASTER_PASSWORD = "old-master-password"
# The ECR repository name carries the environment: fangorn-<env>-python.
IMAGE = "111122223333.dkr.ecr.us-west-1.amazonaws.com/fangorn-review3-python:ctx-abc"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")


def _run(
    tmp_path: Path,
    *,
    iam_auth: str = "true",
    secrets_in: dict[str, str] | None = None,
    leftover_service_secret: bool = False,
    scan_result: str = "PASS",
    secrets_read_fails: bool = False,
    target: str = "review3",
    deployed_images: str | None = None,
) -> tuple[int, str, dict]:
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    captured = tmp_path / "captured"
    captured.mkdir()
    secrets_in = secrets_in or {}
    if deployed_images is None:
        deployed_images = f"busybox:1 {IMAGE} x.dkr/fangorn-review3-ui:ctx-1"
    secrets_read_line = (
        'echo "Error from server (Forbidden)" >&2; exit 1'
        if secrets_read_fails
        else ":"
    )
    master_json = json.dumps({"username": "fangorn_admin", "password": MASTER_PASSWORD})
    warden_answer = (
        f"echo '{json.dumps({'username': 'warden_user', 'password': 'old-warden'})}'"
        if leftover_service_secret
        else 'echo "ResourceNotFoundException" >&2; exit 254'
    )
    (bindir / "aws").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> "{captured}/aws-calls"\n'
        'case "$*" in\n'
        f'  *database/iam-auth*) echo "{iam_auth}" ;;\n'
        '  *database/endpoint*) echo "cluster.example" ;;\n'
        '  *database/proxy-endpoint*) echo "proxy.example" ;;\n'
        '  *database/port*) echo "5432" ;;\n'
        '  *database/name*) echo "fangorn" ;;\n'
        f'  *database/secret-arn*) echo "{MASTER_ARN}" ;;\n'
        f"  *get-secret-value*db-credentials*) echo '{master_json}' ;;\n"
        f"  *get-secret-value*db-warden-user*) {warden_answer} ;;\n"
        '  *get-secret-value*) echo "An error occurred (ResourceNotFoundException)'
        ' when calling the GetSecretValue operation" >&2; exit 254 ;;\n'
        '  *generate-db-auth-token*) echo "admin-token" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    secret_lines = "\\n".join(
        f"secret/{name}" for name in secrets_in.get("platform", "").split() if name
    )
    (bindir / "kubectl").write_text(
        "#!/usr/bin/env bash\n"
        f'CAP="{captured}"\n'
        'case "$1 $2" in\n'
        '  "get secrets")\n'
        f"    {secrets_read_line}\n"
        '    if [[ "$*" == *fangorn-platform* ]]; then printf "'
        f"{secret_lines}"
        '"; fi ;;\n'
        '  "get crd") exit 0 ;;\n'
        '  "get externalsecrets") echo \'{"items": []}\' ;;\n'
        f'  "get deploy") echo "{deployed_images}" ;;\n'
        '  "delete pod") exit 0 ;;\n'
        '  "run db-password-scan-"*)\n'
        '    cat > "$CAP/stdin.json"\n'
        '    printf "%s\\n" "$@" > "$CAP/args"\n'
        f'    echo "PASS password login fangorn_admin@cluster: refused"\n'
        f'    [ "{scan_result}" = NONE ] && {{ echo "error: timed out waiting for the condition"; exit 1; }}\n'
        f'    echo "SCAN-RESULT: {scan_result}" ;;\n'
        "  *) exit 0 ;;\n"
        "esac\n"
    )
    for tool in ("aws", "kubectl"):
        (bindir / tool).chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin"}
    proc = subprocess.run(  # nosec B603
        ["bash", str(SCRIPT), target],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    payload_file = captured / "stdin.json"
    payload = json.loads(payload_file.read_text()) if payload_file.exists() else {}
    args_file = captured / "args"
    payload["_args"] = args_file.read_text() if args_file.exists() else ""
    return proc.returncode, proc.stdout + proc.stderr, payload


class TestVerifyDbPasswordless:
    def test_clean_environment_passes(self, tmp_path):
        code, out, _ = _run(tmp_path)

        assert code == 0, out
        assert "PASS no database credential Secrets in fangorn-platform" in out
        assert "SUMMARY: 0 failure(s)" in out

    def test_password_auth_environment_is_not_applicable(self, tmp_path):
        code, out, payload = _run(tmp_path, iam_auth="false")

        assert code == 0
        assert "NOT APPLICABLE" in out
        assert payload == {"_args": ""}

    def test_leftover_credential_secret_fails(self, tmp_path):
        code, out, _ = _run(tmp_path, secrets_in={"platform": "fangorn-db-credentials"})

        assert code != 0
        assert (
            "FAIL database credential Secrets in fangorn-platform: "
            "secret/fangorn-db-credentials"
        ) in out

    def test_scan_failure_fails(self, tmp_path):
        code, out, _ = _run(tmp_path, scan_result="FAIL")

        assert code != 0
        assert "FAIL in-cluster login scan found a password-capable login" in out

    def test_the_master_secret_is_never_read(self, tmp_path):
        # The master user has no password under IAM auth; the rds_iam
        # membership check covers it, so the scan has no secret to fetch.
        code, out, payload = _run(tmp_path)

        assert code == 0, out
        assert payload["candidates"] == []
        calls = (tmp_path / "captured" / "aws-calls").read_text()
        assert "database/secret-arn" not in calls
        assert "db-credentials" not in calls
        assert "admin-token" not in payload["_args"]

    def test_leftover_service_secret_is_tested(self, tmp_path):
        _, out, payload = _run(tmp_path, leftover_service_secret=True)

        assert {c["user"]: c["password"] for c in payload["candidates"]} == {
            "warden_user": "old-warden",
        }
        assert "old-warden" not in payload["_args"]

    def test_absent_service_secrets_are_reported_not_failed(self, tmp_path):
        code, out, _ = _run(tmp_path)

        assert code == 0, out
        assert "PASS fangorn-review3-db-mlflow-user: not stored" in out

    def test_scan_targets_both_endpoints_and_every_service_user(self, tmp_path):
        _, _, payload = _run(tmp_path)

        assert payload["cluster_host"] == "cluster.example"
        assert payload["proxy_host"] == "proxy.example"
        assert payload["admin_token"] == "admin-token"
        assert payload["service_users"] == [
            "warden_user",
            "xylem_user",
            "entmoot_user",
            "capabilities_user",
            "mlflow_user",
        ]

    def test_scan_pod_uses_the_deployed_python_image(self, tmp_path):
        _, _, payload = _run(tmp_path)

        assert f"--image={IMAGE}" in payload["_args"].splitlines()

    @pytest.mark.parametrize("target", ["review1-alice", "dev-alice"])
    def test_hyphenated_environment_finds_its_own_python_image(self, tmp_path, target):
        # The image used to be matched by shape — fangorn plus at most ONE
        # hyphenated segment before -python — so an environment whose name has
        # a hyphen (review1-alice, dev-alice) found no image and failed.
        image = f"111122223333.dkr.ecr.us-east-2.amazonaws.com/fangorn-{target}-python:ctx-1"
        code, out, payload = _run(
            tmp_path,
            target=target,
            deployed_images=f"busybox:1 {image} x.dkr/fangorn-{target}-ui:ctx-1",
        )

        assert code == 0, out
        assert f"--image={image}" in payload["_args"].splitlines()

    def test_another_environments_python_image_is_not_used(self, tmp_path):
        # Matching on this environment's repository name, not on the shape of
        # any fangorn-*-python image.
        code, out, _ = _run(
            tmp_path,
            target="review3",
            deployed_images="x.dkr/fangorn-review1-python:ctx-1",
        )

        assert code != 0
        assert "no platform Python image" in out

    def test_local_registry_python_image_is_accepted(self, tmp_path):
        image = "localhost:5000/fangorn-python:dev"
        code, out, payload = _run(tmp_path, deployed_images=f"busybox:1 {image}")

        assert code == 0, out
        assert f"--image={image}" in payload["_args"].splitlines()

    def test_unreadable_secrets_fail_instead_of_passing(self, tmp_path):
        code, out, _ = _run(tmp_path, secrets_read_fails=True)

        assert code != 0
        assert "FAIL could not list Secrets in fangorn-platform" in out
        assert "PASS no database credential Secrets" not in out

    def test_scan_without_a_verdict_is_a_launch_failure(self, tmp_path):
        code, out, _ = _run(tmp_path, scan_result="NONE")

        assert code != 0
        assert "never reported a verdict (kubectl run exit 1)" in out
        assert "found a password-capable login" not in out

    def test_scan_pod_name_is_unique_per_run(self, tmp_path):
        _, _, first = _run(tmp_path / "a")
        _, _, second = _run(tmp_path / "b")

        name_a = first["_args"].splitlines()[1]
        name_b = second["_args"].splitlines()[1]
        assert name_a.startswith("db-password-scan-")
        assert name_a != name_b
