"""assert_container_args — the check that a flag reached the running container.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

A release's recorded values are not evidence that its pod got them, so the
external-dns install reads the live Deployment's args and fails when a flag it
depends on is absent. These run the shipped function against a stubbed
`kubectl` so the deployment name, namespace, jsonpath and condition sense are
exercised rather than grepped for.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "install-operators.sh"

_ANNOTATION = "--annotation-prefix=external-dns.alpha.kubernetes.io/"
_TXT = "--txt-prefix=extdns-%{record_type}."


def _run(tmp_path: Path, live_args: list[str] | None, *flags: str):
    """Run assert_container_args against a kubectl whose Deployment has `live_args`.

    `live_args is None` stands for a Deployment kubectl cannot read. The stub
    records its argv so a test can check what was asked for.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    reply = "" if live_args is None else json.dumps(live_args)
    (tmp_path / "reply.txt").write_text(reply)
    (bindir / "kubectl").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{tmp_path}/calls.txt"\n'
        f'[[ -s "{tmp_path}/reply.txt" ]] || exit 1\n'
        f'cat "{tmp_path}/reply.txt"\n'
    )
    (bindir / "kubectl").chmod(0o755)
    quoted = " ".join(f"'{flag}'" for flag in flags)
    script = (
        "set -euo pipefail\n"
        + extract_function(_SCRIPT, "assert_container_args")
        + f"\nassert_container_args external-dns fangorn-infrastructure {quoted}\n"
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        timeout=30,
    )


class TestAssertContainerArgs:
    def test_every_flag_present_passes(self, tmp_path):
        result = _run(tmp_path, ["--policy=sync", _ANNOTATION, _TXT], _ANNOTATION, _TXT)
        assert result.returncode == 0, result.stderr

    def test_a_missing_flag_fails_and_is_named(self, tmp_path):
        result = _run(tmp_path, ["--policy=sync", _ANNOTATION], _ANNOTATION, _TXT)
        assert result.returncode == 1
        assert _TXT in result.stderr
        assert _ANNOTATION not in result.stderr

    def test_an_unreadable_deployment_fails(self, tmp_path):
        """kubectl erroring must not read as "no flags required"."""
        result = _run(tmp_path, None, _ANNOTATION)
        assert result.returncode == 1
        assert _ANNOTATION in result.stderr

    def test_flags_match_as_fixed_strings(self, tmp_path):
        """`%{…}` and `.` are literal; a glob or regex reading would mis-match."""
        result = _run(
            tmp_path, ["--txt-prefix=extdns-X"], "--txt-prefix=extdns-%{record_type}."
        )
        assert result.returncode == 1

    def test_it_reads_the_named_deployment_once(self, tmp_path):
        _run(tmp_path, [_ANNOTATION, _TXT], _ANNOTATION, _TXT)
        calls = (tmp_path / "calls.txt").read_text().splitlines()
        assert len(calls) == 1, calls
        assert "get deployment external-dns -n fangorn-infrastructure" in calls[0]
        assert "{.spec.template.spec.containers[*].args}" in calls[0]


class TestTheExternalDnsInstallUsesIt:
    def test_both_flags_are_asserted_in_one_call(self):
        script = _SCRIPT.read_text()
        call = script[script.index("assert_container_args external-dns") :]
        call = call[: call.index("; then")]
        assert "${EXTERNAL_DNS_ANNOTATION_PREFIX}" in call
        assert "${EXTERNAL_DNS_TXT_PREFIX}" in call


class TestTheCloudNativePgInstallArgs:
    """The CNPG operator's args come from the pins, never from literals."""

    def _call(self) -> str:
        """The CNPG_ARGS array and the install call that consumes it."""
        script = _SCRIPT.read_text()
        call = script[script.index("CNPG_ARGS=(") :]
        call = call[: call.index("\n    kubectl rollout status")]
        assert '"${CNPG_ARGS[@]}"' in call
        return call

    def test_the_image_tag_is_the_operator_pin(self):
        assert '"image.tag=${CNPG_OPERATOR_IMAGE_VERSION}"' in self._call()

    def test_the_chart_version_is_the_chart_pin(self):
        assert (
            '"$(chart_url cloudnative-pg "$CNPG_VERSION")" "$CNPG_VERSION"'
            in self._call()
        )

    def test_monitoring_objects_the_local_stack_cannot_serve_are_off(self):
        """No Prometheus Operator CRDs locally: a PodMonitor would fail to apply."""
        call = self._call()
        assert "monitoring.podMonitorEnabled=false" in call
        assert "monitoring.grafanaDashboard.create=false" in call
