"""configure-llm-policy.sh authenticates and stores the policy correctly.

Two functions carry the risk. `get_auth_token`'s cognito branch resolves the
client secret through env var → legacy k8s secret → the ESO-managed secret →
`describe-user-pool-client`; the ESO path is the one an operator run depends on
and the reason nothing but CI ever authenticated. `configure_policy` guards a
malformed settings response, is idempotent unless FORCE=true, and maps the PUT
status (200 stored, 409 concurrent-success, anything else a failure).

These tests drive the real functions extracted from the shipped script, because
`configure-llm-policy.sh` calls `main "$@"` at import and cannot be sourced, with
the `_admin-lib.sh` it sources, which holds `get_auth_token`. Only curl/kubectl/aws are stubbed; jq and base64 are real.
"""

from __future__ import annotations

import shlex
import subprocess  # nosec B404
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "configure-llm-policy.sh"
_ADMIN_LIB = _SCRIPT.parent / "_admin-lib.sh"

_CLEAN_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": str(Path.home()),
}

_STUBS = """
log_info()  { echo "INFO: $*"; }
log_error() { echo "ERROR: $*" >&2; }
log_warn()  { echo "WARN: $*"; }
"""

# A ConfigMap that selects the cognito auth branch, with the fields the branch
# reads (.cognito.domain, .cognito.machineClientId).
_COGNITO_CONFIG = (
    '{"authProvider":"cognito",'
    '"cognito":{"domain":"https://auth.example.com",'
    '"machineClientId":"client-abc"}}'
)


def _extract_function(name: str) -> str:
    """Pull one shell function verbatim out of the shipped script.

    Brace-counting rather than a regex: the body contains nested blocks and
    strings. Keeps the test honest — it runs the real code, not a paraphrase.
    """
    text = _SCRIPT.read_text()
    start = text.index(f"{name}() {{")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise AssertionError(f"unbalanced braces extracting {name}")


def _run_auth_token(env: dict[str, str], stubs: str) -> subprocess.CompletedProcess:
    """Drive get_auth_token, echo the AUTH_TOKEN it sets, preserve the status."""
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + stubs
        + f'\nsource "{_ADMIN_LIB}"\n'
        + "\nget_auth_token; rc=$?\n"
        + 'echo "AUTH_TOKEN=${AUTH_TOKEN:-}"\nexit $rc\n'
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**_CLEAN_ENV, "CONFIG_JSON": _COGNITO_CONFIG, **env},
        timeout=60,
    )


class TestCognitoSecretResolution:
    def test_env_var_wins_without_touching_the_cluster(self):
        """COGNITO_CLIENT_SECRET set: used directly, no kubectl/aws calls."""
        stub = """
kubectl() { echo "kubectl-should-not-run" >&2; return 1; }
aws()     { echo "aws-should-not-run" >&2; return 1; }
curl()    { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({"COGNITO_CLIENT_SECRET": "from-env"}, stub)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout
        assert "kubectl-should-not-run" not in r.stderr
        assert "aws-should-not-run" not in r.stderr

    def test_reads_the_legacy_secret(self):
        """env unset: the legacy fangorn-cognito-credentials/client-secret."""
        # base64 of "legacy-secret"; the script pipes the value through base64 -d.
        stub = """
kubectl() {
  case "$*" in
    *fangorn-cognito-credentials*client-secret*) echo "bGVnYWN5LXNlY3JldA==" ;;
    *) return 1 ;;
  esac
}
curl() { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({}, stub)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout

    def test_reads_the_eso_managed_secret(self):
        """env + legacy unset: the secret ESO actually creates. The fix path."""
        # base64 of "secret-from-eso".
        stub = """
kubectl() {
  case "$*" in
    *fangorn-auth-secrets*COGNITO_MACHINE_CLIENT_SECRET*) echo "c2VjcmV0LWZyb20tZXNv" ;;
    *) return 1 ;;
  esac
}
curl() { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({}, stub)
        assert "fangorn-auth-secrets" in r.stdout, r.stdout + r.stderr
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout, (
            "the ESO secret was found but no token was minted from it:\n"
            + r.stdout
            + r.stderr
        )

    def test_falls_back_to_describe_user_pool_client(self):
        """All k8s secrets absent, COGNITO_USER_POOL_ID set: ask Cognito."""
        stub = """
kubectl() { return 1; }
aws()     { echo "secret-from-cognito"; }
curl()    { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({"COGNITO_USER_POOL_ID": "us-east-1_ABC"}, stub)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "Resolving client secret from Cognito" in r.stdout
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout

    def test_every_source_absent_fails_naming_what_was_tried(self):
        """No secret anywhere and no user pool: fail non-zero with the message."""
        stub = """
kubectl() { return 1; }
aws()     { return 1; }
curl()    { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({}, stub)
        assert r.returncode != 0, "resolution failed but the function succeeded"
        combined = r.stdout + r.stderr
        assert "Cognito client secret not found" in combined
        assert "AUTH_TOKEN=" in r.stdout and "AUTH_TOKEN=TOKEN_OK" not in r.stdout


def _run_region_resolution(env: dict[str, str]) -> subprocess.CompletedProcess:
    """Drive the region-default snippet from main() in isolation.

    Mirrors the real precedence: FANGORN_LLM_PROVIDER selects the region
    universe, then FANGORN_LLM_REGION / AWS_REGION / AWS_DEFAULT_REGION (or the
    openai-compatible sentinel) fill it in. Echoes LLM_REGION so the test can
    assert on it without running the rest of main().
    """
    snippet = _extract_function("main")
    start = snippet.index('if [[ "${FANGORN_LLM_PROVIDER')
    end = snippet.index("local gateway_url")
    region_block = snippet[start:end]
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + region_block
        + '\necho "LLM_REGION=${LLM_REGION:-}"\n'
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**_CLEAN_ENV, **env},
        timeout=60,
    )


class TestRegionResolution:
    def test_openai_compatible_defaults_to_the_sentinel(self):
        """No region set: openai_compatible gets the sentinel, not an AWS region."""
        r = _run_region_resolution({
            "FANGORN_LLM_PROVIDER": "openai_compatible",
            "AWS_REGION": "us-east-1",
        })
        assert r.returncode == 0, r.stdout + r.stderr
        assert "LLM_REGION=openai-compatible" in r.stdout

    def test_bedrock_still_falls_back_to_aws_region(self):
        """Default provider: unchanged behavior, AWS_REGION still wins."""
        r = _run_region_resolution({"AWS_REGION": "us-west-2"})
        assert r.returncode == 0, r.stdout + r.stderr
        assert "LLM_REGION=us-west-2" in r.stdout

    def test_bedrock_with_no_region_anywhere_fails(self):
        r = _run_region_resolution({})
        assert r.returncode == 1, r.stdout + r.stderr
        assert "No region" in r.stderr


def _run_configure(
    env: dict[str, str], tmp_path: Path
) -> tuple[subprocess.CompletedProcess, str]:
    """Drive configure_policy with a fake curl that models both requests.

    The GET returns ``$GET_BODY``. The PUT (``-X PUT`` with ``-o <file>`` and
    ``-w '%{http_code}'``) writes ``$PUT_BODY`` to that file, echoes ``$PUT_CODE``
    as the status, and appends to a log so a test can assert the PUT did or did
    not happen. Returns (process, put-log-contents).
    """
    put_log = tmp_path / "put.log"
    put_log.write_text("")
    curl_stub = f"""
curl() {{
  local out="" is_put=0 prev=""
  for a in "$@"; do
    [[ "$prev" == "-o" ]] && out="$a"
    [[ "$prev" == "-X" && "$a" == "PUT" ]] && is_put=1
    prev="$a"
  done
  if [[ $is_put -eq 1 ]]; then
    printf 'PUT\\n' >> {shlex.quote(str(put_log))}
    [[ -n "$out" ]] && printf '%s' "${{PUT_BODY:-}}" > "$out"
    printf '%s' "${{PUT_CODE:-200}}"
  else
    printf '%s' "${{GET_BODY:-}}"
  fi
}}
"""
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + curl_stub
        + _extract_function("configure_policy")
        + '\nconfigure_policy "http://entmoot" "ws-1"; rc=$?\nexit $rc\n'
    )
    proc = subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            **_CLEAN_ENV,
            # main() sets these globals before calling configure_policy; supply
            # them so the function runs in isolation under `set -u`.
            "LLM_REGION": "us-east-1",
            "AUTH_TOKEN": "test-token",
            **env,
        },
        timeout=60,
    )
    return proc, put_log.read_text()


class TestConfigurePolicyRevisionGuard:
    def test_non_numeric_revision_is_rejected_without_a_put(self, tmp_path):
        """A settings GET without a numeric revision is a malformed response."""
        proc, put_log = _run_configure({"GET_BODY": '{"detail":"boom"}'}, tmp_path)
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "Unexpected LLM settings response" in proc.stderr
        assert put_log == "", "a PUT was issued despite a malformed settings read"


class TestConfigurePolicyIdempotency:
    def test_existing_policy_is_left_untouched(self, tmp_path):
        """revision != 0 and FORCE unset: log and return 0, never PUT."""
        proc, put_log = _run_configure(
            {"GET_BODY": '{"revision": 3, "primary": {"model_id": "m"}}'},
            tmp_path,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "already configured" in proc.stdout
        assert put_log == "", "an already-configured policy was overwritten"

    def test_force_overwrites_an_existing_policy(self, tmp_path):
        """FORCE=true: PUT even when a policy already exists."""
        proc, put_log = _run_configure(
            {
                "GET_BODY": '{"revision": 3, "primary": {"model_id": "m"}}',
                "FORCE": "true",
                "PUT_CODE": "200",
                "PUT_BODY": '{"revision": 4}',
            },
            tmp_path,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "PUT\n" in put_log, "FORCE=true did not issue the PUT"
        assert "Stored policy at revision 4" in proc.stdout


class TestConfigurePolicyPutStatus:
    def test_http_200_is_the_success_path(self, tmp_path):
        proc, put_log = _run_configure(
            {
                "GET_BODY": '{"revision": 0}',
                "PUT_CODE": "200",
                "PUT_BODY": '{"revision": 1}',
            },
            tmp_path,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "PUT\n" in put_log
        assert "Stored policy at revision 1" in proc.stdout

    def test_http_409_is_treated_as_success(self, tmp_path):
        """A concurrent write stored the desired end state — do not fail on it."""
        proc, _ = _run_configure(
            {"GET_BODY": '{"revision": 0}', "PUT_CODE": "409", "PUT_BODY": "{}"},
            tmp_path,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "configured concurrently" in proc.stdout

    def test_other_http_status_fails_reporting_code_and_body(self, tmp_path):
        proc, _ = _run_configure(
            {
                "GET_BODY": '{"revision": 0}',
                "PUT_CODE": "500",
                "PUT_BODY": '{"detail":"nope"}',
            },
            tmp_path,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        combined = proc.stdout + proc.stderr
        assert "HTTP 500" in combined
        assert "nope" in combined


def _run_verify(env: dict[str, str], tmp_path: Path) -> subprocess.CompletedProcess:
    """Drive verify_primary with a fake curl that routes by URL + method.

    GET .../models/refresh → $REFRESH_BODY (poll status); GET .../admin/llm/settings
    → $SETTINGS_BODY; POST .../models/test → $PROBE_BODY; GET ...selectable=true →
    $SELECTABLE_BODY. `sleep` is a no-op so the poll never waits.
    """
    curl_stub = """
sleep() { :; }
curl() {
  local url="" is_post=0 prev=""
  for a in "$@"; do
    [[ "$a" == http* ]] && url="$a"
    [[ "$prev" == "-X" && "$a" == "POST" ]] && is_post=1
    prev="$a"
  done
  local tok
  for tok in ${FAIL_URLS:-}; do
    [[ "$url" == *"$tok"* ]] && return 1
  done
  if [[ "$url" == *"/models/refresh"* ]]; then
    printf '%s' "${REFRESH_BODY:-{\\"running\\":false}}"
  elif [[ $is_post -eq 1 && "$url" == *"/models/test"* ]]; then
    # PROBE_BODY_FIRST, when set, answers only the first probe (the counter is a
    # file: curl runs inside $(...), so a shell variable would not survive).
    local n=0
    [[ -f "$PROBE_COUNT_FILE" ]] && n=$(<"$PROBE_COUNT_FILE")
    echo $((n + 1)) >"$PROBE_COUNT_FILE"
    if [[ $n -eq 0 && -n "${PROBE_BODY_FIRST:-}" ]]; then
      printf '%s' "$PROBE_BODY_FIRST"
    else
      printf '%s' "${PROBE_BODY:-}"
    fi
  elif [[ "$url" == *"selectable=true"* ]]; then
    printf '%s' "${SELECTABLE_BODY:-[]}"
  elif [[ "$url" == *"/admin/llm/settings"* ]]; then
    printf '%s' "${SETTINGS_BODY:-}"
  fi
}
"""
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + curl_stub
        + _extract_function("verify_primary")
        + '\nverify_primary "http://entmoot" "ws-1"; rc=$?\nexit $rc\n'
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            **_CLEAN_ENV,
            "LLM_REGION": "us-east-1",
            "AUTH_TOKEN": "test-token",
            "VERIFY_TIMEOUT": "1",
            "VERIFY_PROBE_ATTEMPTS": "2",
            "RETRY_INTERVAL": "0",
            "REFRESH_BODY": '{"running": false}',
            "PROBE_COUNT_FILE": str(tmp_path / "probe-count"),
            **env,
        },
        timeout=60,
    )


_PRIMARY_SETTINGS = (
    '{"primary":{"provider":"bedrock_runtime",'
    '"model_id":"us.anthropic.claude-sonnet-4-6","region":"us-east-1"}}'
)
_PRIMARY_SELECTABLE = (
    '[{"ref":{"provider":"bedrock_runtime",'
    '"model_id":"us.anthropic.claude-sonnet-4-6","region":"us-east-1"},'
    '"selectable":true}]'
)
# The primary's model id, selectable from a DIFFERENT region than the policy
# binds. Routing resolves the full ref, so this entry does not make the primary
# routable.
_OTHER_REGION_SELECTABLE = (
    '[{"ref":{"provider":"bedrock_runtime",'
    '"model_id":"us.anthropic.claude-sonnet-4-6","region":"us-west-2"},'
    '"selectable":true}]'
)


class TestVerifyPrimary:
    def test_primary_probed_and_selectable_succeeds(self, tmp_path):
        proc = _run_verify(
            {
                "SETTINGS_BODY": _PRIMARY_SETTINGS,
                "PROBE_BODY": '{"success": true, "error": null}',
                "SELECTABLE_BODY": _PRIMARY_SELECTABLE,
            },
            tmp_path,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "verified and selectable" in proc.stdout

    def test_failed_probe_fails_the_deploy_with_the_reason(self, tmp_path):
        proc = _run_verify(
            {
                "SETTINGS_BODY": _PRIMARY_SETTINGS,
                "PROBE_BODY": '{"success": false, "error": "temperature not supported"}',
                "SELECTABLE_BODY": "[]",
            },
            tmp_path,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "failed verification" in proc.stderr
        assert "temperature not supported" in proc.stderr

    def test_probe_ok_but_never_selectable_fails_after_reprobe(self, tmp_path):
        # The probe keeps succeeding but the primary never lists selectable: not
        # a transient race (re-probing re-applies the mark), so the deploy must
        # fail rather than ship #984's non-routable state.
        proc = _run_verify(
            {
                "SETTINGS_BODY": _PRIMARY_SETTINGS,
                "PROBE_BODY": '{"success": true, "error": null}',
                "SELECTABLE_BODY": "[]",
            },
            tmp_path,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "never became selectable" in proc.stderr

    def test_same_model_id_in_another_region_does_not_verify(self, tmp_path):
        # Selectability is confirmed on the FULL ref. A same-id entry from a
        # region the policy does not bind leaves the primary unroutable, so
        # accepting it would pass the gate and 503 on the first execution.
        proc = _run_verify(
            {
                "SETTINGS_BODY": _PRIMARY_SETTINGS,
                "PROBE_BODY": '{"success": true, "error": null}',
                "SELECTABLE_BODY": _OTHER_REGION_SELECTABLE,
            },
            tmp_path,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "never became selectable" in proc.stderr

    def test_deferred_mark_is_reprobed_not_counted_as_a_clobber(self, tmp_path):
        # A probe that lands while a discovery refresh still holds the catalog
        # lock passes but defers its mark (verification_persisted=false). That
        # is not a lost write: the script must wait out discovery and re-probe,
        # without spending the clobber re-probe budget on it.
        proc = _run_verify(
            {
                "SETTINGS_BODY": _PRIMARY_SETTINGS,
                "PROBE_BODY_FIRST": (
                    '{"success": true, "verification_persisted": false}'
                ),
                "PROBE_BODY": '{"success": true, "verification_persisted": true}',
                "SELECTABLE_BODY": _PRIMARY_SELECTABLE,
                "VERIFY_PROBE_ATTEMPTS": "1",
                "VERIFY_TIMEOUT": "30",
            },
            tmp_path,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "deferred" in proc.stdout
        assert "verified and selectable" in proc.stdout
        assert (tmp_path / "probe-count").read_text().strip() == "2"

    def test_mark_never_persisted_fails_naming_the_deferral(self, tmp_path):
        # Every probe defers its mark until the bound: the deploy is refused,
        # and the reason names the deferral, not a cross-replica clobber.
        proc = _run_verify(
            {
                "SETTINGS_BODY": _PRIMARY_SETTINGS,
                "PROBE_BODY": '{"success": true, "verification_persisted": false}',
                "SELECTABLE_BODY": "[]",
                "VERIFY_TIMEOUT": "0",
            },
            tmp_path,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "never persisted" in proc.stderr
        assert "clobbering" not in proc.stderr

    def test_no_primary_in_policy_fails(self, tmp_path):
        proc = _run_verify(
            {"SETTINGS_BODY": '{"primary": null}'},
            tmp_path,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "no primary model" in proc.stderr

    def test_unreachable_model_test_api_fails(self, tmp_path):
        proc = _run_verify(
            {"SETTINGS_BODY": _PRIMARY_SETTINGS, "FAIL_URLS": "/models/test"},
            tmp_path,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "Failed to reach the model-test API" in proc.stderr

    def test_unreachable_catalog_read_fails_not_misreported(self, tmp_path):
        # A failed selectable read must be its own error, not "not selectable".
        proc = _run_verify(
            {
                "SETTINGS_BODY": _PRIMARY_SETTINGS,
                "PROBE_BODY": '{"success": true, "error": null}',
                "FAIL_URLS": "selectable=true",
            },
            tmp_path,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "Failed to read the model catalog" in proc.stderr

    def test_skip_verify_short_circuits(self, tmp_path):
        proc = _run_verify(
            {"SKIP_VERIFY": "true", "SETTINGS_BODY": _PRIMARY_SETTINGS},
            tmp_path,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "SKIP_VERIFY=true" in proc.stdout

    def test_skip_discovery_implies_skip_verify(self, tmp_path):
        proc = _run_verify(
            {"SKIP_DISCOVERY": "true", "SETTINGS_BODY": _PRIMARY_SETTINGS},
            tmp_path,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "skipping primary verification" in proc.stdout
