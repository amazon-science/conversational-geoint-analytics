"""capability-rollback.sh asks Entmoot for a rollback and follows it to the end.

The request names the workspace and carries the owner's token; a refusal stops
the run with Entmoot's reason; the poll prints the result of a completed
rollback and fails with the error of one that failed. The real functions are
run out of the shipped script with only curl stubbed; jq is real.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "capability-rollback.sh"
_ENV = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
_STUBS = """
log_info()  { echo "INFO: $*" >&2; }
log_warn()  { echo "WARN: $*" >&2; }
log_error() { echo "ERROR: $*" >&2; }
AUTH_TOKEN=tok-1
"""


def _run(function: str, call: str, curl: str, env: dict[str, str] | None = None):
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + curl
        + "\n"
        + extract_function(_SCRIPT, function)
        + f"\n{call}\n"
    )
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**_ENV, **(env or {})},
        timeout=60,
    )


def _curl_answering(status: int, body: dict) -> str:
    """A curl that records its arguments and answers ``-w`` with ``status``."""
    return f"""
curl() {{
  printf '%s\\n' "$@" > "$CURL_ARGS"
  local out=""
  while [[ $# -gt 0 ]]; do
    if [[ "$1" == "-o" ]]; then out="$2"; fi
    shift
  done
  printf '%s' '{json.dumps(body)}' > "$out"
  printf '%s' '{status}'
}}
"""


class TestRequestRollback:
    def test_an_accepted_rollback_prints_its_execution_id(self, tmp_path):
        args = tmp_path / "args"
        r = _run(
            "request_rollback",
            "request_rollback http://gw/entmoot ws-1",
            _curl_answering(202, {"execution_id": "exec-9"}),
            {
                "CURL_ARGS": str(args),
                "NAME": "weather",
                "TO": "1",
                "REASON": 'v2 "misclassifies" storms',
            },
        )

        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "exec-9"
        sent = args.read_text().splitlines()
        assert "http://gw/entmoot/api/v1/capabilities/weather/rollback" in sent
        assert "Authorization: Bearer tok-1" in sent
        assert "X-Fangorn-Workspace: ws-1" in sent
        body = json.loads(sent[sent.index("-d") + 1])
        assert body == {"to_version": 1, "reason": 'v2 "misclassifies" storms'}

    def test_a_refusal_stops_with_entmoots_reason(self, tmp_path):
        r = _run(
            "request_rollback",
            "request_rollback http://gw/entmoot ws-1",
            _curl_answering(
                403, {"detail": "Rolling a capability back needs the owner role"}
            ),
            {
                "CURL_ARGS": str(tmp_path / "args"),
                "NAME": "weather",
                "TO": "1",
                "REASON": "r",
            },
        )

        assert r.returncode == 1
        assert r.stdout == ""
        assert "HTTP 403" in r.stderr
        assert "needs the owner role" in r.stderr


def _curl_reporting(state: dict) -> str:
    return f"curl() {{ printf '%s' '{json.dumps(state)}'; }}"


class TestWaitForRollback:
    def test_a_completed_rollback_prints_its_result(self):
        result = {"version": 3, "rolled_back_from": 1, "endpoint_name": "ep-new"}
        r = _run(
            "wait_for_rollback",
            "wait_for_rollback http://gw/entmoot ws-1 exec-9",
            _curl_reporting({
                "status": "completed",
                "duration_ms": 1234,
                "output_summary": json.dumps(result),
            }),
        )

        assert r.returncode == 0, r.stderr
        assert json.loads(r.stdout) == result
        assert "completed in 1234ms" in r.stderr

    def test_a_failed_rollback_fails_with_its_error(self):
        r = _run(
            "wait_for_rollback",
            "wait_for_rollback http://gw/entmoot ws-1 exec-9",
            _curl_reporting({
                "status": "failed",
                "error": "Rollback of weather to version 4 failed: there is no "
                "version 4",
            }),
        )

        assert r.returncode == 1
        assert "there is no version 4" in r.stderr


class TestArguments:
    def test_a_missing_or_malformed_argument_stops_before_any_call(self):
        for env in (
            {"NAME": "weather", "TO": "1"},
            {"NAME": "weather", "TO": "v1", "REASON": "r"},
            {"NAME": "../weather", "TO": "1", "REASON": "r"},
        ):
            r = subprocess.run(  # nosec B603
                ["bash", str(_SCRIPT)],
                capture_output=True,
                text=True,
                env={**_ENV, **env},
                timeout=60,
            )

            assert r.returncode == 1, env
            assert "kubectl" not in r.stderr
