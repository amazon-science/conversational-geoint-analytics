"""Static guard: the two halves of the workspace data boundary must agree.

A request-supplied dataset location is checked twice — once by the capabilities
server before dispatch (``ROOTS_CAPABILITIES_DATA_PREFIX``) and once inside the
predictor pod (``FANGORN_WORKSPACE_PREFIX``, built by the mlops deploy tool from
``ROOTS_MLOPS_S3_PREFIX``). Datasets themselves are written under
``XYLEM_S3_PREFIX``. All three must name the same prefix: if the gate's prefix
differs from where data lives, it rejects every legitimate handle, and the
feature it protects is dead on arrival.

That is exactly what shipped once. The gate read the capabilities server's OWN
``s3_prefix``, which the chart sets to ``roots-mlops-capabilities`` while datasets live
under ``xylem`` — so every model-backed compute invocation was refused for data
it owned, in every deployed environment. The unit tests could not catch it: they
assert the FORMULA against a test-local constant, which passes whatever the
chart says.

The chart now renders ``ROOTS_CAPABILITIES_DATA_PREFIX`` and ``XYLEM_S3_PREFIX``
from ``components.yaml`` ``storage.prefix`` (their rendered equality is pinned
by ``helm/tests/test_roots_data_prefix.py``). ``ROOTS_MLOPS_S3_PREFIX`` is still
a literal in the chart values, so this test pins it, and the code defaults, to
that one value — a divergence fails in unit CI rather than on a cluster.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[5]
CHART_VALUES = REPO_ROOT / "packages/infrastructure/helm/fangorn/values.yaml"
CLUSTERS_DIR = REPO_ROOT / "packages/infrastructure/clusters"
COMPONENTS_FILE = REPO_ROOT / "packages/infrastructure/config/components.yaml"
HEARTWOOD_XYLEM_MODEL = REPO_ROOT / "src/heartwood/fangorn/heartwood/models/xylem.py"

CAPABILITIES_KEY = "ROOTS_CAPABILITIES_DATA_PREFIX"
MLOPS_KEY = "ROOTS_MLOPS_S3_PREFIX"

pytestmark = pytest.mark.skipif(
    not CHART_VALUES.is_file(),
    reason="not a monorepo checkout — no chart values to read",
)


def _env_values(key: str, path: Path) -> list[str]:
    """Every value assigned to ``key`` in a values file.

    Deliberately a regex over the raw text rather than a YAML parse: the keys
    live inside a list of per-server ``env`` maps, and the assertion is about
    the literal each occurrence sets. A list makes a second, conflicting
    occurrence visible instead of silently taking the last one.
    """
    pattern = re.compile(
        rf"^\s*{re.escape(key)}\s*:\s*[\"']?([^\"'\s#]+)", re.MULTILINE
    )
    return pattern.findall(path.read_text())


def _storage_prefix(path: Path) -> str | None:
    """``storage.prefix`` in a values file, or None when it sets none."""
    values = yaml.safe_load(path.read_text()) or {}
    return (values.get("storage") or {}).get("prefix")


class TestChartPrefixesAgree:
    def test_storage_prefix_is_set(self):
        """An unset prefix means the chart renders nothing and the capabilities
        gate falls back to its code default while mlops reads the chart."""
        assert _storage_prefix(COMPONENTS_FILE), (
            f"storage.prefix is not set in {COMPONENTS_FILE.name}. Without it "
            f"the chart renders no {CAPABILITIES_KEY} and the capabilities "
            "server's data boundary depends on a code default — the drift this "
            "test exists to catch."
        )

    def test_capabilities_prefix_is_not_a_chart_literal(self):
        """The chart renders it from storage.prefix; a literal would split it
        from Xylem the moment storage.prefix moved."""
        assert not _env_values(CAPABILITIES_KEY, CHART_VALUES), (
            f"{CHART_VALUES.name} sets {CAPABILITIES_KEY}; the chart renders it "
            "from components.yaml storage.prefix."
        )

    def test_storage_and_mlops_prefixes_match(self):
        storage = _storage_prefix(COMPONENTS_FILE)
        mlops = set(_env_values(MLOPS_KEY, CHART_VALUES))
        assert mlops == {storage}, (
            f"storage.prefix={storage!r} (rendered as {CAPABILITIES_KEY}) != "
            f"{MLOPS_KEY}={sorted(mlops)}. These are the two halves of one "
            "workspace read boundary: the capabilities server checks a "
            "request-supplied dataset location against the first, and the "
            "predictor pod re-checks against the second. A mismatch refuses "
            "every legitimate dataset handle."
        )

    def test_prefix_matches_where_xylem_writes_datasets(self):
        """With storage.prefix unset, Xylem writes under heartwood's
        XylemConfig default — the chart value must be that same default."""
        default = re.search(
            r"s3_prefix:\s*str\s*=\s*Field\(\s*default=\"([^\"]+)\"",
            HEARTWOOD_XYLEM_MODEL.read_text(),
        )
        assert default, (
            f"could not read the s3_prefix default from {HEARTWOOD_XYLEM_MODEL}"
        )
        storage = _storage_prefix(COMPONENTS_FILE)
        assert storage == default.group(1), (
            f"storage.prefix={storage!r} but xylem's code default is "
            f"{default.group(1)!r}. The gate would reject every handle."
        )

    def test_no_cluster_overlay_diverges(self):
        """An overlay may repeat the prefixes but must not split them apart."""
        base_storage = _storage_prefix(COMPONENTS_FILE)
        base_mlops = set(_env_values(MLOPS_KEY, CHART_VALUES))
        for overlay in sorted(CLUSTERS_DIR.glob("*/values.yaml")):
            storage = _storage_prefix(overlay) or base_storage
            mlops = set(_env_values(MLOPS_KEY, overlay)) or base_mlops
            assert not _env_values(CAPABILITIES_KEY, overlay), (
                f"{overlay} sets {CAPABILITIES_KEY}; the chart renders it."
            )
            assert mlops == {storage}, (
                f"{overlay} resolves storage.prefix={storage!r} and "
                f"{MLOPS_KEY}={sorted(mlops)} — one overrides the base while "
                "the other does not, splitting the boundary."
            )
