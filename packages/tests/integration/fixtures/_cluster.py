"""Running kubectl and helm against the cluster under test — fixture-free.

Tests that read the cluster directly cannot verify anything without the tools
or the cluster. Either missing fails, like any other unreachable service
(``fixtures._health.require_reachable``), so a green run never hides a check
that did not run. ``FANGORN_ALLOW_MISSING=true`` turns that into a skip for a
deliberately partial local stack; CI never sets it.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404

import pytest

from ._health import require_reachable

_UNREACHABLE = (
    "connection refused",
    "was refused",
    "no such host",
    "unable to connect",
)


def run(tool: str, *args: str, stdin: str | None = None, timeout: int = 60) -> str:
    """Run kubectl or helm and return stdout.

    A missing tool, an unreachable cluster or a timeout goes through
    ``require_reachable``. Anything the API server refuses fails.
    """
    require_reachable(shutil.which(tool) is not None, f"{tool} is not installed")
    try:
        result = subprocess.run(  # nosec B603
            [tool, *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        require_reachable(False, f"{tool} timed out: {e}")
        raise
    if result.returncode != 0:
        stderr = result.stderr.strip()
        require_reachable(
            not any(m in stderr.lower() for m in _UNREACHABLE),
            f"no cluster access: {stderr}",
        )
        pytest.fail(f"{tool} {' '.join(args)} failed: {stderr}")
    return result.stdout


def kubectl_json(*args: str) -> dict:
    """``kubectl <args> -o json``, parsed."""
    return json.loads(run("kubectl", *args, "-o", "json"))
