"""install-operators.sh's chart scheme, run as shipped, for the wiring tests.

``chart_url`` resolves an operator's chart the way the script does for a mode:
EKS from its ECR (``CHART_SOURCE``), any other cluster with no registry from the
operator's row in operator-charts.manifest (``chart_source``).
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._script_scan import extract_function

_INFRA = Path(__file__).resolve().parents[2]
_INSTALL = _INFRA / "scripts" / "install-operators.sh"
ECR_HELM = "oci://ecr.example/fangorn-x-helm"


def chart_url(mode: str, operator: str, version: str = "1.0.0") -> str:
    """What ``chart_url <operator> <version>`` prints under MODE=<mode>."""
    source = ECR_HELM if mode == "aws" else ""
    body = (
        f'source "{_INFRA / "operator-versions.env"}"\n'
        f'source "{_INFRA / "scripts" / "_manifest-lib.sh"}"\n'
        f'MODE={mode}\nCHART_SOURCE="{source}"\n'
        + extract_function(_INSTALL, "chart_name")
        + "\n"
        + extract_function(_INSTALL, "chart_url")
        + f"\nchart_url {operator} {version}\n"
    )
    result = subprocess.run(  # nosec B603 B607
        ["bash", "-c", body], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()
