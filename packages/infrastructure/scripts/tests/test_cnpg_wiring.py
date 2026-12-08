"""CloudNativePG wiring outside the chart: version pins and the Makefile.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_cnpg_wiring.py

The local platform Postgres is a CNPG Cluster. Its versions are pinned in
operator-versions.env for Renovate, `make dev-infra` (helm-deploy-data.sh) must
not return before the
Cluster is Ready (db-init, a pre-install hook of the next release, connects to
it). The Makefile checks read `make -n`, the recipe make would actually run.
`make clean-all`'s teardown (teardown-local.sh) is covered in
test_teardown_local.py.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_PINS = _REPO / "packages" / "infrastructure" / "operator-versions.env"
_DEPLOY_DATA = _REPO / "packages" / "infrastructure" / "scripts" / "helm-deploy-data.sh"


def _pin(var: str) -> str:
    match = re.search(rf"^{var}=(\S+)$", _PINS.read_text(), re.M)
    assert match, f"{var} is not pinned in operator-versions.env"
    return match.group(1)


_RENOVATE = {
    "CNPG_VERSION": (
        "# renovate: datasource=docker depName=cloudnative-pg/charts/cloudnative-pg "
        "registryUrl=https://ghcr.io"
    ),
    # The chart's appVersion, read from the chart by sync-derived-versions.py.
    "CNPG_OPERATOR_IMAGE_VERSION": (
        "# derived by sync-derived-versions.py from chart cloudnative-pg "
        f"{_pin('CNPG_VERSION')} appVersion: {_pin('CNPG_OPERATOR_IMAGE_VERSION')}"
    ),
    "CNPG_POSTGRES_IMAGE_VERSION": (
        "# renovate: datasource=docker depName=cloudnative-pg/postgresql "
        "registryUrl=https://ghcr.io versioning=docker"
    ),
}


@pytest.fixture(scope="module")
def dev_infra() -> list[str]:
    return _dry_run("dev-infra")


def _dry_run(target: str) -> list[str]:
    result = subprocess.run(  # nosec B603 B607
        ["make", "--no-print-directory", "-n", target],
        capture_output=True,
        text=True,
        cwd=str(_REPO),
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def _index(lines: list[str], pattern: str) -> int:
    for i, line in enumerate(lines):
        if re.search(pattern, line):
            return i
    raise AssertionError(f"no recipe line matches {pattern!r}")


class TestPins:
    @pytest.mark.parametrize("var", sorted(_RENOVATE))
    def test_each_pin_carries_its_renovate_comment(self, var):
        lines = _PINS.read_text().splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith(f"{var}="))
        assert lines[at - 1] == _RENOVATE[var]

    def test_the_operand_stays_on_the_aurora_major(self):
        text = _PINS.read_text()
        assert re.search(r"^CNPG_POSTGRES_IMAGE_VERSION=17\.", text, re.M)
        # db-init's psql client image is a separate pin and stays.
        assert re.search(r"^POSTGRES_VERSION=17-alpine$", text, re.M)


class TestDevInfra:
    """`make dev-infra` runs helm-deploy-data.sh; the release, the pinned image
    and the Ready wait are asserted against the script in
    test_helm_deploy_data.py. Here: the script carries the pin and waits."""

    def test_the_image_comes_from_the_pin(self):
        text = _DEPLOY_DATA.read_text()
        assert (
            "postgresql.imageName=ghcr.io/cloudnative-pg/postgresql:"
            "${CNPG_POSTGRES_IMAGE_VERSION" in text
        )

    def test_it_waits_for_the_cluster_after_the_release(self):
        lines = _DEPLOY_DATA.read_text().splitlines()
        helm = _index(lines, r"helm upgrade --install fangorn-data ")
        wait = _index(
            lines, r'kubectl wait --for=condition=Ready "cluster/\$\{PG_CLUSTER\}"'
        )
        assert wait > helm

    def test_dev_runs_it_and_never_waits_on_the_old_pods(self, dev_infra):
        recipe = "\n".join(_dry_run("dev"))
        assert "instance=fangorn-dev" not in recipe
        assert "helm-deploy-data.sh" in "\n".join(dev_infra)
