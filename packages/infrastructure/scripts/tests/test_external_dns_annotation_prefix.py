"""external-dns must read the prefix the charts annotate with.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

There are two independent sides to this: the gateway chart writes annotation keys
into a Service, and the external-dns install tells the controller which prefix to
read. They are different files, and nothing about a mismatch fails: external-dns
stays Ready, finds no annotation it recognises, and — running `--policy=sync` —
concludes the record it owns is no longer wanted and DELETES it. That is an
outage whose only symptom is NXDOMAIN.

v0.22.0 made this live: the default prefix changed from
`external-dns.alpha.kubernetes.io/` to `external-dns.kubernetes.io/` with no
fallback. These assert the two sides still name the same prefix, so neither can
be edited alone.
"""

from __future__ import annotations

import re
from pathlib import Path

_INFRA_DIR = Path(__file__).resolve().parents[2]
_VERSIONS = _INFRA_DIR / "operator-versions.env"
_INSTALL_OPERATORS = _INFRA_DIR / "scripts" / "install-operators.sh"
_GATEWAY_TEMPLATES = _INFRA_DIR / "helm" / "gateway" / "templates"

_PREFIX_VAR = "EXTERNAL_DNS_ANNOTATION_PREFIX"

# Any annotation key external-dns could own, in either prefix generation.
_ANNOTATION_KEY = re.compile(
    r"external-dns(?:\.[a-z0-9-]+)*\.kubernetes\.io/[a-z0-9-]+"
)


def _configured_prefix() -> str:
    match = re.search(rf"^{_PREFIX_VAR}=(.*)$", _VERSIONS.read_text(), re.MULTILINE)
    assert match, f"operator-versions.env defines no {_PREFIX_VAR}"
    return match.group(1).strip()


class TestTheConfiguredPrefix:
    def test_it_is_set_and_ends_with_a_slash(self) -> None:
        """An empty value renders `--annotation-prefix=`, which reads nothing.

        external-dns requires the trailing slash — it concatenates the prefix onto
        the key name rather than joining them.
        """
        prefix = _configured_prefix()
        assert prefix, f"{_PREFIX_VAR} is empty — external-dns would read no prefix"
        assert prefix.endswith("/"), (
            f"{_PREFIX_VAR}={prefix!r} must end with '/': the prefix is "
            f"concatenated onto the annotation name"
        )

    def test_the_install_passes_the_variable_not_a_literal(self) -> None:
        """A second literal is a second source, which is the drift this prevents."""
        script = _INSTALL_OPERATORS.read_text()
        assert f"--annotation-prefix=${{{_PREFIX_VAR}}}" in script, (
            "install-operators.sh does not pass --annotation-prefix from "
            f"${_PREFIX_VAR}, so external-dns falls back to its own default"
        )

    def test_the_install_asserts_the_flag_reached_the_container(self) -> None:
        """A skipped or stale release leaves the flag off while every pod is Ready.

        The install asserts the running Deployment's args, because the values a
        release records are not evidence that the container got them.
        """
        script = _INSTALL_OPERATORS.read_text()
        assert "spec.template.spec.containers[*].args" in script, (
            "nothing checks the external-dns container's args after install, so a "
            "flag that never reached it would read as a successful deploy"
        )


class TestTheChartsAnnotateWithThatPrefix:
    def test_every_annotation_key_carries_the_configured_prefix(self) -> None:
        """A property over the templates, so a new annotation is covered for free."""
        prefix = _configured_prefix()
        offenders: list[str] = []
        for path in sorted(_GATEWAY_TEMPLATES.glob("*.yaml")):
            for line_number, line in enumerate(path.read_text().splitlines(), 1):
                for key in _ANNOTATION_KEY.findall(line):
                    if not key.startswith(prefix):
                        offenders.append(f"{path.name}:{line_number}: {key}")
        assert not offenders, (
            f"these annotation keys are not under {prefix}, so external-dns is "
            f"configured to read a prefix nothing writes — and under --policy=sync "
            f"it deletes the record instead: {offenders}"
        )

    def test_the_check_sees_real_annotation_keys(self) -> None:
        """Non-vacuous: the regex must actually find the chart's own keys.

        Without this, renaming the annotations to something the pattern misses
        would leave the property above green with nothing behind it.
        """
        keys = {
            key
            for path in _GATEWAY_TEMPLATES.glob("*.yaml")
            for key in _ANNOTATION_KEY.findall(path.read_text())
        }
        assert any(key.endswith("/hostname") for key in keys), keys
