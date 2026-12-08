"""Local k3s AWS credentials: static keys, or the EC2 instance role live.

What this pins, offline, with curl / aws / kubectl / helm stubbed on PATH and
every script run from a scratch copy of the repo with its own .env:

- On an EC2 host with SOURCE=imds, `make aws-secret` / `make refresh-creds`
  (push-aws-credentials.sh) put NO keys in the `aws-credentials` Secret or the
  storage-initializer, only the region (.env's, else the instance's), so each
  pod's SDK fetches the instance role itself.
- Before it does, a probe pod checks that pods can reach the instance metadata
  service; if they cannot, the push stops with the hop-limit fix. A push that
  stops leaves the Secret and .env exactly as they were: .env changes only
  after everything else has succeeded.
- `--write-env` on that source clears the keys from .env rather than writing a
  copy a later `--reuse` would prefer over the live role. `--reuse` passes over
  keys STS proves dead and a copy of this instance's own role, and clears them
  once the push succeeds; keys STS could not check are pushed as they are.
- A static source (a CLI profile) writes its keys into the Secret, and
  `--write-env` puts them in .env in place of any earlier ones. The keys reach
  kubectl only through private files, and a storage-initializer patch that
  fails fails the push.
- The Secret is swapped whole in one call, never deleted first.
- `make refresh-creds` only rewrites the Secret and restarts the pods in every
  namespace that reads it, whichever source it switches to: the chart reads the
  keys through optional references (helm/tests/test_local_aws_credentials.py),
  so the pod spec is the same for both and the release is left alone.
"""

from __future__ import annotations

import json
import os
import pty
import select
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

_INFRA = Path(__file__).resolve().parents[2]
_REPO = _INFRA.parents[1]
_SCRIPTS = _INFRA / "scripts"

ROLE = "fangorn-dev-role"
INSTANCE_ID = "i-0123456789abcdef0"
NAMESPACES = ("fangorn-platform", "fangorn-mlops", "fangorn-infrastructure")
PROBE_IMAGE = "probe-image:test"
IMDS_CREDS = {
    "Code": "Success",
    "Type": "AWS-HMAC",
    "AccessKeyId": "ASIAIMDSFAKE",
    "SecretAccessKey": "imds-fake-secret",  # pragma: allowlist secret
    "Token": "imds-fake-token",
    "Expiration": "2099-01-01T00:00:00Z",
    "LastUpdated": "2026-01-01T00:00:00Z",
}
NO_KEYS = "S3_BUCKET=b\n"
ENV_KEYS = (
    "S3_BUCKET=b\nAWS_ACCESS_KEY_ID={key}\n"
    "AWS_SECRET_ACCESS_KEY=env-secret\nAWS_SESSION_TOKEN=env-token\n"
    "AWS_DEFAULT_REGION=us-west-2\n"
)
ENV_KEYS_CLEARED = "S3_BUCKET=b\nAWS_DEFAULT_REGION=us-west-2\n"

# IMDSv2 as resolve-aws-creds.sh asks it: the token, the role list, the role's
# credentials, the region, the instance ID. NO_IMDS makes the host not an EC2
# instance.
_CURL_STUB = f"""#!/usr/bin/env bash
[[ -n "${{NO_IMDS:-}}" ]] && exit 7
for arg in "$@"; do [[ "$arg" == http://* ]] && url="$arg"; done
case "$url" in
  */api/token) echo imds-token ;;
  */security-credentials/) echo {ROLE} ;;
  */security-credentials/{ROLE}) echo '{json.dumps(IMDS_CREDS)}' ;;
  */placement/region) echo us-east-1 ;;
  */instance-id) echo {INSTANCE_ID} ;;
  *) exit 7 ;;
esac
"""

# Every call is logged with the AWS_MAX_ATTEMPTS it ran under. STS answers by
# access key: the *EXPIRED*, *INVALIDID* and *BADSIG* keys get the errors that
# prove keys dead; *CLOCKSKEW*, *DENIED*, *THROTTLED* and *UNREACHABLE* get
# errors that do not; ASIAROLECOPY is a session of this instance's role and
# ASIAOTHERHOST one of another instance's. AWS_PROFILES lists the configured
# profiles (default: dev).
_AWS_STUB = f"""#!/usr/bin/env bash
printf '%s AWS_MAX_ATTEMPTS=%s\\n' "$*" "${{AWS_MAX_ATTEMPTS:-}}" >> "$AWS_LOG"
sts_error() {{
  echo "An error occurred ($1) when calling the GetCallerIdentity operation: $2" >&2
  exit 254
}}
case "$*" in
  "configure export-credentials --profile dev --format process")
    echo '{{"Version": 1, "AccessKeyId": "AKIAPROFILEFAKE", "SecretAccessKey": "profile-secret", "SessionToken": "profile-token"}}' ;;
  "configure get region --profile dev") echo us-east-1 ;;
  "configure list-profiles")
    for p in ${{AWS_PROFILES-dev}}; do echo "$p"; done ;;
  "sts get-caller-identity"*)
    case "${{AWS_ACCESS_KEY_ID:-}}" in
      *EXPIRED*) sts_error ExpiredToken "The security token included in the request is expired" ;;
      *INVALIDID*) sts_error InvalidClientTokenId "The security token included in the request is invalid." ;;
      *BADSIG*) sts_error SignatureDoesNotMatch "The request signature we calculated does not match the signature you provided." ;;
      *CLOCKSKEW*) sts_error SignatureDoesNotMatch "Signature expired: 20261101T000000Z is now earlier than 20261105T000000Z" ;;
      *DENIED*) sts_error AccessDenied "User is not authorized to perform: sts:GetCallerIdentity" ;;
      *THROTTLED*) sts_error Throttling "Rate exceeded" ;;
      *UNREACHABLE*)
        echo 'Could not connect to the endpoint URL: "https://sts.us-west-2.amazonaws.com/"' >&2
        exit 255 ;;
      ASIAROLECOPY) echo "arn:aws:sts::123456789012:assumed-role/{ROLE}/{INSTANCE_ID}" ;;
      ASIAOTHERHOST) echo "arn:aws:sts::123456789012:assumed-role/{ROLE}/i-0fedcba9876543210" ;;
      *) echo "arn:aws:iam::123456789012:user/dev" ;;
    esac ;;
  *) exit 1 ;;
esac
"""

# Records every call on one line, and the contents, mode and directory of every
# file a call reads values from. The probe pod ends in PROBE_PHASE (default
# Succeeded) and its log holds IMDS_PROBE_OUTPUT. `run` prints nothing, as an
# attach that starts after a fast container exits does. SECRET_EXISTS,
# NO_STORAGE_CONTAINER and KUBECTL_PATCH_FAILS shape the cluster.
_KUBECTL_STUB = """#!/usr/bin/env bash
call="$*"
printf '%s\\n' "${call//$'\\n'/ }" >> "$KUBECTL_LOG"
for arg in "$@"; do
  case "$arg" in
    --from-env-file=*|--patch-file=*)
      file="${arg#*=}"
      cat "$file" >> "$KUBECTL_LOG.files"
      python3 -c 'import os, sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777), os.path.dirname(sys.argv[1]))' "$file" >> "$KUBECTL_LOG.modes" ;;
  esac
done
[[ "$*" == *"-f -"* ]] && cat > /dev/null
case "$1 $2" in
  "run "*) ;;
  "wait "*) [[ "${PROBE_PHASE:-Succeeded}" == Succeeded ]] || exit 1 ;;
  "get pod") printf '%s' "${PROBE_PHASE:-Succeeded}" ;;
  "logs "*) printf '%s\\n' "${IMDS_PROBE_OUTPUT-IMDS-PROBE: reachable}" ;;
  "get secret") [[ -n "${SECRET_EXISTS:-}" ]] || exit 1 ;;
  "get ClusterStorageContainer") [[ -z "${NO_STORAGE_CONTAINER:-}" ]] || exit 1 ;;
  "patch "*) [[ -z "${KUBECTL_PATCH_FAILS:-}" ]] || exit 1 ;;
  "create secret") echo "kind: Secret" ;;
esac
exit 0
"""

_HELM_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$HELM_LOG"
exit 0
"""


def _stub_bin(tmp_path: Path) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in (
        ("curl", _CURL_STUB),
        ("aws", _AWS_STUB),
        ("helm", _HELM_STUB),
    ):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    # A local k3s to the guard `make aws-secret` / `refresh-creds` run first
    # (k8s-check); every other call goes to the recording stub.
    install_fake_kubectl(bindir, fallthrough=_KUBECTL_STUB.split("\n", 1)[1])
    return bindir


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "PATH": (
            f"{_stub_bin(tmp_path)}:{Path(sys.executable).parent}"
            ":/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"
        ),
        "HOME": str(tmp_path),
        "KUBECTL_LOG": str(tmp_path / "kubectl.log"),
        "HELM_LOG": str(tmp_path / "helm.log"),
        "AWS_LOG": str(tmp_path / "aws.log"),
        "AWS_CREDENTIALS_NAMESPACES": " ".join(NAMESPACES),
        "IMDS_PROBE_IMAGE": PROBE_IMAGE,
        **extra,
    }


def _scripts(tmp_path: Path, dot_env: str) -> Path:
    """A copy of the two credential scripts in a scratch repo whose .env holds
    `dot_env`, so nothing reads or writes the real one; returns its scripts dir."""
    repo = tmp_path / "repo"
    scripts = repo / "packages" / "infrastructure" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("push-aws-credentials.sh", "resolve-aws-creds.sh"):
        shutil.copy(_SCRIPTS / name, scripts)
    (repo / ".env").write_text(dot_env)
    return scripts


def _dot_env(tmp_path: Path) -> str:
    return (tmp_path / "repo" / ".env").read_text()


def _ran(
    tmp_path: Path, script: str, *args: str, dot_env: str, **extra: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 B607
        ["bash", str(_scripts(tmp_path, dot_env) / script), *args],
        capture_output=True,
        text=True,
        env=_env(tmp_path, **extra),
        timeout=60,
        check=False,
    )


def _push(
    tmp_path: Path, *args: str, dot_env: str = NO_KEYS, **extra: str
) -> subprocess.CompletedProcess[str]:
    result = _ran(tmp_path, "push-aws-credentials.sh", *args, dot_env=dot_env, **extra)
    assert result.returncode == 0, result.stderr
    return result


def _push_refused(
    tmp_path: Path, *args: str, dot_env: str = NO_KEYS, **extra: str
) -> subprocess.CompletedProcess[str]:
    result = _ran(tmp_path, "push-aws-credentials.sh", *args, dot_env=dot_env, **extra)
    assert result.returncode != 0, result.stdout
    return result


def _resolve(tmp_path: Path, *args: str, dot_env: str = NO_KEYS) -> str:
    result = _ran(tmp_path, "resolve-aws-creds.sh", *args, dot_env=dot_env)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _kubectl_calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "kubectl.log"
    return log.read_text().splitlines() if log.exists() else []


def _kubectl_files(tmp_path: Path) -> str:
    return (tmp_path / "kubectl.log.files").read_text()


def _pushed_regions(tmp_path: Path) -> set[str]:
    return {
        line.split("=", 1)[1]
        for line in _kubectl_files(tmp_path).splitlines()
        if line.startswith("AWS_DEFAULT_REGION=")
    }


def _secret_renders(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("create secret generic aws-credentials")]


def _secret_writes(calls: list[str]) -> list[str]:
    """The calls that change a Secret on the cluster."""
    return [
        c
        for c in calls
        if c.startswith(("replace ", "create -f", "apply ", "delete secret"))
    ]


def _patches(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("patch ")]


def _probe_deleted(calls: list[str]) -> bool:
    return any(c.startswith("delete pod imds-probe-") for c in calls)


def _probes(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("run ")]


def _pick_interactively(tmp_path: Path, choice: str, **extra: str) -> str:
    """Runs resolve-aws-creds.sh with no source under /bin/bash on a terminal,
    answers its prompt with `choice`, and returns its stdout."""
    out = tmp_path / "picked"
    env = _env(tmp_path, **extra)
    script = str(_scripts(tmp_path, NO_KEYS) / "resolve-aws-creds.sh")
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execve(  # nosec B606
                "/bin/bash",
                ["/bin/bash", "-c", 'exec /bin/bash "$0" > "$1"', script, str(out)],
                env,
            )
        finally:
            os._exit(127)
    os.write(fd, f"{choice}\n".encode())
    terminal = b""
    while select.select([fd], [], [], 30)[0]:
        try:
            chunk = os.read(fd, 1024)
        except OSError:
            break
        if not chunk:
            break
        terminal += chunk
    _, status = os.waitpid(pid, 0)
    os.close(fd)
    assert os.waitstatus_to_exitcode(status) == 0, terminal.decode()
    return out.read_text()


class TestTheInstanceRoleIsNeverCopied:
    @pytest.mark.parametrize(("source", "kind"), [("imds", "imds"), ("dev", "static")])
    def test_the_resolver_names_the_source_kind(
        self, tmp_path: Path, source: str, kind: str
    ) -> None:
        out = _resolve(tmp_path, "--source", source)
        assert f"export AWS_CREDENTIAL_SOURCE='{kind}'" in out

    def test_the_secret_holds_only_the_region(self, tmp_path: Path) -> None:
        _push(tmp_path, "--source", "imds")
        calls = _kubectl_calls(tmp_path)
        renders = _secret_renders(calls)
        assert len(renders) == 3
        assert all("--from-env-file=" in call for call in renders)
        assert _kubectl_files(tmp_path).startswith("AWS_DEFAULT_REGION=us-east-1\n" * 3)
        assert not [c for c in calls if "AWS_ACCESS_KEY_ID" in c or "ASIAIMDSFAKE" in c]

    def test_the_storage_initializer_gets_only_the_region(self, tmp_path: Path) -> None:
        _push(tmp_path, "--source", "imds")
        (patch,) = _patches(_kubectl_calls(tmp_path))
        assert "--patch-file=" in patch
        env = json.loads(_kubectl_files(tmp_path).splitlines()[-1])[0]["value"]
        assert env == [{"name": "AWS_DEFAULT_REGION", "value": "us-east-1"}]

    def test_the_region_is_the_one_env_sets(self, tmp_path: Path) -> None:
        """.env's AWS_DEFAULT_REGION names where the bucket and Bedrock are,
        which need not be where the instance runs."""
        _push(tmp_path, "--source", "imds", dot_env="AWS_DEFAULT_REGION=eu-west-1\n")
        assert _pushed_regions(tmp_path) == {"eu-west-1"}

    def test_reuse_with_no_keys_in_env_pushes_only_the_region(
        self, tmp_path: Path
    ) -> None:
        """`make dev` on an EC2 host: `.env` holds no keys, so `--reuse` falls
        through to the instance role and copies none of its keys."""
        _push(tmp_path, "--reuse")
        assert len(_secret_renders(_kubectl_calls(tmp_path))) == 3
        assert "AWS_ACCESS_KEY_ID" not in _kubectl_files(tmp_path)

    def test_write_env_clears_the_keys_instead_of_saving_them(
        self, tmp_path: Path
    ) -> None:
        _push(
            tmp_path,
            "--source",
            "imds",
            "--write-env",
            dot_env=ENV_KEYS.format(key="ASIASTALE"),
        )
        assert _dot_env(tmp_path) == ENV_KEYS_CLEARED


class TestPodsMustReachTheInstanceRole:
    def test_a_probe_pod_requests_an_imds_token_first(self, tmp_path: Path) -> None:
        _push(tmp_path, "--source", "imds")
        calls = _kubectl_calls(tmp_path)
        (probe,) = _probes(calls)
        assert f"--image={PROBE_IMAGE}" in probe
        assert "--image-pull-policy=Never" in probe
        assert "-n fangorn-platform" in probe
        assert "http://169.254.169.254/latest/api/token" in probe
        assert 'method="PUT"' in probe
        (wait,) = [c for c in calls if c.startswith("wait ")]
        assert "--for=jsonpath={.status.phase}=Succeeded" in wait
        (logs,) = [c for c in calls if c.startswith("logs ")]
        order = [calls.index(c) for c in (probe, wait, logs, _secret_writes(calls)[0])]
        assert order == sorted(order)
        assert _probe_deleted(calls)

    def test_the_verdict_comes_from_the_log_not_an_attach(self, tmp_path: Path) -> None:
        """An attached `kubectl run -i` can return nothing with exit 0 when the
        container finishes first, which would hide an unreachable IMDS."""
        _push_refused(
            tmp_path, "--source", "imds", IMDS_PROBE_OUTPUT="IMDS-PROBE: unreachable"
        )
        (probe,) = _probes(_kubectl_calls(tmp_path))
        argv = probe.split(" -- ")[0].split()
        assert not {"-i", "--rm", "--attach", "--stdin"} & set(argv), argv

    def test_unreachable_imds_stops_with_the_hop_limit_fix(
        self, tmp_path: Path
    ) -> None:
        result = _push_refused(
            tmp_path, "--source", "imds", IMDS_PROBE_OUTPUT="IMDS-PROBE: unreachable"
        )
        assert "--http-put-response-hop-limit 2" in result.stderr
        assert "Secret is unchanged" in result.stderr
        calls = _kubectl_calls(tmp_path)
        assert not _secret_writes(calls)
        assert _probe_deleted(calls)

    @pytest.mark.parametrize("phase", ["Failed", "Pending"])
    def test_a_probe_that_does_not_succeed_warns_and_pushes(
        self, tmp_path: Path, phase: str
    ) -> None:
        """A failed pod, or one that never starts before the wait times out."""
        result = _push(tmp_path, "--source", "imds", PROBE_PHASE=phase)
        assert f"did not run (phase: {phase})" in result.stderr
        assert "unchecked" in result.stderr
        calls = _kubectl_calls(tmp_path)
        assert not [c for c in calls if c.startswith("logs ")]
        assert len(_secret_writes(calls)) == 3
        assert _probe_deleted(calls)

    def test_a_static_source_runs_no_probe(self, tmp_path: Path) -> None:
        _push(tmp_path, "--source", "dev")
        assert not _probes(_kubectl_calls(tmp_path))


class TestAPushThatStopsChangesNothing:
    @pytest.mark.parametrize(
        ("args", "dot_env"),
        [
            (
                ("--source", "imds", "--write-env", "--validate"),
                ENV_KEYS.format(key="AKIALONGLIVED"),
            ),
            (("--reuse",), ENV_KEYS.format(key="ASIAEXPIRED")),
            (("--reuse",), ENV_KEYS.format(key="ASIAROLECOPY")),
        ],
        ids=["refresh-creds-imds", "reuse-expired", "reuse-role-copy"],
    )
    def test_a_failed_probe_leaves_env_byte_identical(
        self, tmp_path: Path, args: tuple[str, ...], dot_env: str
    ) -> None:
        _push_refused(
            tmp_path,
            *args,
            dot_env=dot_env,
            IMDS_PROBE_OUTPUT="IMDS-PROBE: unreachable",
        )
        assert not _secret_writes(_kubectl_calls(tmp_path))
        assert _dot_env(tmp_path) == dot_env

    def test_a_failed_storage_initializer_patch_leaves_env_alone(
        self, tmp_path: Path
    ) -> None:
        dot_env = ENV_KEYS.format(key="AKIALONGLIVED")
        _push_refused(
            tmp_path,
            "--source",
            "dev",
            "--write-env",
            dot_env=dot_env,
            KUBECTL_PATCH_FAILS="1",
        )
        assert _dot_env(tmp_path) == dot_env


class TestTheSecretIsSwappedWhole:
    def test_an_existing_secret_is_replaced_in_one_call(self, tmp_path: Path) -> None:
        """A replace swaps the whole object, so no key an earlier push wrote
        survives, and no namespace is ever left without the Secret."""
        _push(tmp_path, "--source", "imds", SECRET_EXISTS="1")
        writes = _secret_writes(_kubectl_calls(tmp_path))
        assert len(writes) == 3
        assert all(w.startswith("replace -f ") for w in writes), writes

    def test_a_missing_secret_is_created(self, tmp_path: Path) -> None:
        _push(tmp_path, "--source", "dev")
        writes = _secret_writes(_kubectl_calls(tmp_path))
        assert len(writes) == 3
        assert all(w.startswith("create -f ") for w in writes), writes


class TestTheKeysStayPrivate:
    def test_no_key_reaches_a_command_line(self, tmp_path: Path) -> None:
        """Another user's `ps` sees every argv; the keys stay in private files."""
        _push(tmp_path, "--source", "dev")
        argv = "\n".join(_kubectl_calls(tmp_path))
        for value in ("AKIAPROFILEFAKE", "profile-secret", "profile-token"):
            assert value not in argv
        patch = json.loads(_kubectl_files(tmp_path).splitlines()[-1])[0]["value"]
        assert {"name": "AWS_ACCESS_KEY_ID", "value": "AKIAPROFILEFAKE"} in patch

    def test_the_key_files_are_private_and_removed(self, tmp_path: Path) -> None:
        _push(tmp_path, "--source", "dev")
        seen = [
            line.split(" ", 1)
            for line in (tmp_path / "kubectl.log.modes").read_text().splitlines()
        ]
        assert len(seen) == 4
        assert {mode for mode, _ in seen} == {"0o600"}
        assert not [d for _, d in seen if Path(d).exists()]


class TestReuseSetsAsideOnlyDeadKeys:
    def test_live_keys_in_env_are_pushed(self, tmp_path: Path) -> None:
        _push(tmp_path, "--reuse", dot_env=ENV_KEYS.format(key="AKIAENVFAKE"))
        assert len(_secret_renders(_kubectl_calls(tmp_path))) == 3
        pushed = _kubectl_files(tmp_path)
        for line in (
            "AWS_ACCESS_KEY_ID=AKIAENVFAKE",
            "AWS_SECRET_ACCESS_KEY=env-secret",  # pragma: allowlist secret
            "AWS_SESSION_TOKEN=env-token",
            "AWS_DEFAULT_REGION=us-west-2",
        ):
            assert pushed.count(line + "\n") == 3, pushed

    @pytest.mark.parametrize("key", ["ASIAEXPIRED", "AKIAINVALIDID", "AKIABADSIG"])
    def test_dead_keys_give_way_to_the_instance_role_and_are_cleared(
        self, tmp_path: Path, key: str
    ) -> None:
        """An old `refresh-creds SOURCE=imds` left a copy of the role's keys in
        .env; once STS proves them dead, `make dev` uses the role itself and
        clears them, so the next run has nothing stale to check."""
        result = _push(tmp_path, "--reuse", dot_env=ENV_KEYS.format(key=key))
        assert "expired or invalid" in result.stderr
        assert "AWS_ACCESS_KEY_ID" not in _kubectl_files(tmp_path)
        assert _pushed_regions(tmp_path) == {"us-west-2"}
        assert _dot_env(tmp_path) == ENV_KEYS_CLEARED

    def test_a_copy_of_this_instances_role_is_cleared_and_not_pushed(
        self, tmp_path: Path
    ) -> None:
        """An old `refresh-creds SOURCE=imds` left a copy of the role's keys in
        .env that has not expired yet; `make dev` uses the role itself."""
        result = _push(tmp_path, "--reuse", dot_env=ENV_KEYS.format(key="ASIAROLECOPY"))
        assert "copy of this instance's role" in result.stderr
        assert "AWS_ACCESS_KEY_ID" not in _kubectl_files(tmp_path)
        assert _dot_env(tmp_path) == ENV_KEYS_CLEARED

    def test_another_instances_role_session_is_pushed(self, tmp_path: Path) -> None:
        dot_env = ENV_KEYS.format(key="ASIAOTHERHOST")
        _push(tmp_path, "--reuse", dot_env=dot_env)
        assert _kubectl_files(tmp_path).count("AWS_ACCESS_KEY_ID=ASIAOTHERHOST\n") == 3
        assert _dot_env(tmp_path) == dot_env

    @pytest.mark.parametrize(
        "key", ["AKIAUNREACHABLE", "AKIATHROTTLED", "AKIACLOCKSKEW", "AKIADENIED"]
    )
    @pytest.mark.parametrize("on_ec2", [True, False], ids=["ec2", "laptop"])
    def test_keys_sts_could_not_check_are_pushed_as_they_are(
        self, tmp_path: Path, key: str, on_ec2: bool
    ) -> None:
        """Only proof that keys are dead sets them aside. Falling back to a
        EC2 host's role, which often lacks Bedrock, would leave the pods
        with AccessDenied, and a laptop has no role to fall back to."""
        dot_env = ENV_KEYS.format(key=key)
        result = _push(
            tmp_path, "--reuse", dot_env=dot_env, **({} if on_ec2 else {"NO_IMDS": "1"})
        )
        assert "could not be checked" in result.stderr
        assert _kubectl_files(tmp_path).count(f"AWS_ACCESS_KEY_ID={key}\n") == 3
        assert not _probes(_kubectl_calls(tmp_path))
        assert _dot_env(tmp_path) == dot_env

    def test_dead_keys_off_ec2_stop_the_push(self, tmp_path: Path) -> None:
        dot_env = ENV_KEYS.format(key="ASIAEXPIRED")
        result = _push_refused(tmp_path, "--reuse", dot_env=dot_env, NO_IMDS="1")
        assert "no usable credentials in .env" in result.stderr
        assert not _secret_writes(_kubectl_calls(tmp_path))
        assert _dot_env(tmp_path) == dot_env

    def test_the_sts_check_cannot_stall(self, tmp_path: Path) -> None:
        """A blackholed STS must not hang `make dev` on retries and long waits."""
        _push(tmp_path, "--reuse", dot_env=ENV_KEYS.format(key="AKIAENVFAKE"))
        (check,) = [
            line
            for line in (tmp_path / "aws.log").read_text().splitlines()
            if line.startswith("sts get-caller-identity")
        ]
        assert "--cli-connect-timeout" in check
        assert "--cli-read-timeout" in check
        assert check.endswith("AWS_MAX_ATTEMPTS=1")


class TestAStaticSourceKeepsItsKeys:
    def test_a_profile_writes_its_keys(self, tmp_path: Path) -> None:
        assert "static keys" in _push(tmp_path, "--source", "dev").stdout
        assert len(_secret_renders(_kubectl_calls(tmp_path))) == 3
        files = _kubectl_files(tmp_path)
        assert files.count("AWS_ACCESS_KEY_ID=AKIAPROFILEFAKE\n") == 3
        assert files.count("AWS_SESSION_TOKEN=profile-token\n") == 3

    def test_write_env_replaces_stale_keys_with_the_profiles(
        self, tmp_path: Path
    ) -> None:
        _push(
            tmp_path,
            "--source",
            "dev",
            "--write-env",
            dot_env=ENV_KEYS.format(key="ASIASTALE"),
        )
        assert _dot_env(tmp_path) == (
            "S3_BUCKET=b\nAWS_DEFAULT_REGION=us-west-2\n"
            "AWS_ACCESS_KEY_ID=AKIAPROFILEFAKE\n"
            "AWS_SECRET_ACCESS_KEY=profile-secret\nAWS_SESSION_TOKEN=profile-token\n"
        )
        assert not (tmp_path / "repo" / ".env.bak").exists()

    def test_a_failed_storage_initializer_patch_fails_the_push(
        self, tmp_path: Path
    ) -> None:
        result = _push_refused(tmp_path, "--source", "dev", KUBECTL_PATCH_FAILS="1")
        assert "could not patch the ClusterStorageContainer" in result.stderr
        assert "✓ AWS credentials" not in result.stdout

    def test_no_storage_container_to_patch_is_a_warning(self, tmp_path: Path) -> None:
        result = _push(tmp_path, "--source", "dev", NO_STORAGE_CONTAINER="1")
        assert "no ClusterStorageContainer" in result.stderr
        assert not _patches(_kubectl_calls(tmp_path))


class TestTheInteractivePrompt:
    @pytest.mark.filterwarnings(
        "ignore:This process .* is multi-threaded:DeprecationWarning"
    )
    @pytest.mark.parametrize(
        ("profiles", "choice", "kind"),
        [("dev", "3", "static"), ("", "2", "imds")],
        ids=["a-profile", "no-profiles"],
    )
    def test_it_resolves_the_source_picked_under_the_system_bash(
        self, tmp_path: Path, profiles: str, choice: str, kind: str
    ) -> None:
        """/bin/bash is 3.2 on a stock Mac."""
        out = _pick_interactively(tmp_path, choice, AWS_PROFILES=profiles)
        assert f"export AWS_CREDENTIAL_SOURCE='{kind}'" in out


def _make(tmp_path: Path, *args: str, dot_env: str = NO_KEYS) -> None:
    """`make <args>` from a copy of the Makefile and the two scripts it runs,
    so `--write-env` writes a scratch .env. The Makefile supplies the
    namespaces and the probe image itself."""
    scripts = _scripts(tmp_path, dot_env)
    repo = scripts.parents[2]
    shutil.copy(_INFRA / "operator-versions.env", scripts.parent)
    shutil.copy(_REPO / "Makefile", repo)
    # k8s-check, which the credential targets depend on.
    shutil.copy(_SCRIPTS / "require-local-k3s.sh", scripts)
    env = _env(tmp_path)
    del env["AWS_CREDENTIALS_NAMESPACES"], env["IMDS_PROBE_IMAGE"]
    result = subprocess.run(  # nosec B603 B607
        ["make", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def _restarts(calls: list[str]) -> set[str]:
    return {
        c.split(" -n ")[1].split()[0]
        for c in calls
        if c.startswith("rollout restart deployment")
        and c.endswith("-l app.kubernetes.io/instance=fangorn")
    }


class TestTheMakeTargets:
    @pytest.mark.parametrize("source", ["imds", "dev"])
    def test_refresh_creds_rewrites_the_secret_and_leaves_the_release_alone(
        self, tmp_path: Path, source: str
    ) -> None:
        _make(tmp_path, "refresh-creds", f"SOURCE={source}")
        calls = _kubectl_calls(tmp_path)
        assert len(_secret_writes(calls)) == 3
        assert _restarts(calls) == set(NAMESPACES)
        assert not (tmp_path / "helm.log").exists()

    def test_the_secret_and_the_restart_follow_the_makefile_namespaces(
        self, tmp_path: Path
    ) -> None:
        _make(tmp_path, "refresh-creds", "SOURCE=dev", "NS_PLATFORM=platform-elsewhere")
        calls = _kubectl_calls(tmp_path)
        namespaces = {c.split(" -n ")[1].split()[0] for c in _secret_renders(calls)}
        expected = {"platform-elsewhere", "fangorn-mlops", "fangorn-infrastructure"}
        assert namespaces == expected
        assert _restarts(calls) == expected

    def test_the_probe_uses_the_makefile_image(self, tmp_path: Path) -> None:
        _make(tmp_path, "refresh-creds", "SOURCE=imds")
        (probe,) = _probes(_kubectl_calls(tmp_path))
        assert "--image=fangorn-python:dev" in probe

    def test_aws_secret_keeps_the_storage_initializer_in_step(
        self, tmp_path: Path
    ) -> None:
        """`make dev` runs `make aws-secret`; a role key an earlier
        `refresh-creds` patched in must not outlive the Secret's."""
        _make(tmp_path, "aws-secret")
        (patch,) = _patches(_kubectl_calls(tmp_path))
        assert "ClusterStorageContainer default" in patch
        env = json.loads(_kubectl_files(tmp_path).splitlines()[-1])[0]["value"]
        assert env == [{"name": "AWS_DEFAULT_REGION", "value": "us-east-1"}]
