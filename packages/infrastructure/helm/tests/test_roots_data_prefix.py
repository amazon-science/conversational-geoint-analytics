"""Xylem and every roots server learn where datasets live from one chart value.

Xylem writes datasets under ``XYLEM_S3_PREFIX``; the roots location guard
checks a dataset against ``ROOTS_DATA_PREFIX``; the capabilities server gates
request-supplied locations on ``ROOTS_CAPABILITIES_DATA_PREFIX``. They must name
the same prefix, so the chart renders all three from ``components.yaml``
``storage.prefix`` — never from any one server's own output ``*_S3_PREFIX``. If
one of them moved without the others, the guard would refuse every dataset
Xylem resolves.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml
from helm_test_helpers import CHART_PATH, render_aws_env, render_local_env

ROOTS_ENV_VAR = "ROOTS_DATA_PREFIX"
XYLEM_ENV_VAR = "XYLEM_S3_PREFIX"
CAPABILITIES_ENV_VAR = "ROOTS_CAPABILITIES_DATA_PREFIX"
# Servers whose tool calls pass through install_location_guard.
GUARDED_COMPONENTS = (
    "roots-platform-analytics",
    "roots-geospatial-geoprocessing",
    "roots-geospatial-spatial-analytics",
    "roots-text-documents",
)
HEARTWOOD_LAYOUT = (
    Path(__file__).resolve().parents[4]
    / "src/heartwood/fangorn/heartwood/utils/workspace_layout.py"
)
RENDERS = pytest.mark.parametrize(
    "render",
    [
        render_local_env,
        lambda: render_aws_env("review"),
        lambda: render_local_env({"storage": {"prefix": "custom"}}),
    ],
    ids=["local", "review", "override"],
)


def _deployment_env(manifests: list[dict]) -> dict[str, dict[str, str]]:
    """Plain-value env of every rendered Deployment, by component."""
    envs = {}
    for manifest in manifests:
        if manifest.get("kind") != "Deployment":
            continue
        labels = manifest["spec"]["template"]["metadata"]["labels"]
        component = labels.get("app.kubernetes.io/component", "")
        container = manifest["spec"]["template"]["spec"]["containers"][0]
        envs[component] = {
            entry["name"]: entry.get("value")
            for entry in container.get("env", [])
            if "value" in entry
        }
    return envs


def _dataset_prefixes(envs: dict[str, dict[str, str]]) -> dict[str, str | None]:
    """The dataset prefix each consumer was rendered with, by ``component:var``."""
    prefixes = {f"xylem:{XYLEM_ENV_VAR}": envs["xylem"].get(XYLEM_ENV_VAR)}
    for component, env in envs.items():
        if component.startswith("roots-"):
            prefixes[f"{component}:{ROOTS_ENV_VAR}"] = env.get(ROOTS_ENV_VAR)
    prefixes[f"roots-mlops-capabilities:{CAPABILITIES_ENV_VAR}"] = envs[
        "roots-mlops-capabilities"
    ].get(CAPABILITIES_ENV_VAR)
    return prefixes


class TestDatasetPrefixIsOneValue:
    @RENDERS
    def test_xylem_and_every_roots_server_agree(self, render):
        envs = _deployment_env(render())
        missing = {
            "xylem",
            "roots-mlops-capabilities",
            *GUARDED_COMPONENTS,
        } - envs.keys()
        assert not missing, f"components not rendered: {sorted(missing)}"
        prefixes = _dataset_prefixes(envs)
        assert None not in prefixes.values(), (
            f"dataset prefix not rendered: "
            f"{sorted(k for k, v in prefixes.items() if v is None)}"
        )
        assert len(set(prefixes.values())) == 1, (
            f"Xylem, the guarded roots servers and capabilities must share one "
            f"dataset prefix (components.yaml storage.prefix): {prefixes}"
        )

    def test_override_moves_them_together(self):
        envs = _deployment_env(render_local_env({"storage": {"prefix": "custom"}}))
        assert set(_dataset_prefixes(envs).values()) == {"custom"}

    def test_storage_prefix_is_the_code_default(self):
        """With ``storage.prefix`` unset nothing renders and each service falls
        back to its code default, so the chart value must be that default."""
        default = re.search(
            r'^DEFAULT_DATA_PREFIX = "([^"]+)"',
            HEARTWOOD_LAYOUT.read_text(),
            re.MULTILINE,
        )
        assert default
        envs = _deployment_env(render_local_env())
        assert set(_dataset_prefixes(envs).values()) == {default.group(1)}


def _with_capabilities_env(name: str) -> dict:
    """Overrides giving the chart's capabilities server an ``env`` entry ``name``."""
    chart = yaml.safe_load((CHART_PATH / "values.yaml").read_text())
    servers = chart["roots"]["capabilities"]["servers"]
    servers[0]["env"][name] = "other"
    return {"roots": {"capabilities": {"servers": servers}}}


class TestServerEnvCannotSplitThem:
    @pytest.mark.parametrize(
        ("overrides", "name"),
        [
            ({"xylem": {"env": {XYLEM_ENV_VAR: "other"}}}, XYLEM_ENV_VAR),
            (_with_capabilities_env(CAPABILITIES_ENV_VAR), CAPABILITIES_ENV_VAR),
            (_with_capabilities_env(ROOTS_ENV_VAR), ROOTS_ENV_VAR),
        ],
        ids=["xylem", "capabilities", "roots"],
    )
    def test_an_env_that_sets_it_fails_the_render(self, overrides, name):
        with pytest.raises(subprocess.CalledProcessError) as failed:
            render_local_env(overrides)
        assert f"env must not set {name}" in failed.value.stderr
