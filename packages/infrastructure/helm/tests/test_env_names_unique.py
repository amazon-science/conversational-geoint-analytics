"""No container renders the same env var twice, in any deploy-time render.

A duplicated name is not harmless: the pod keeps the last entry, and the next
``helm upgrade`` whose chart renders the name once makes the strategic-merge
patch delete it outright, so the container starts without it.

The check is ``render_invariants.repeated_env_names``, which preflight runs on
every deploy. The chart also refuses a server ``env`` that sets a name it
renders itself (the Warden URL and the S3 bucket), and the production UI
renders a ``ui.env`` entry only for a name its identity-provider env leaves out.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml
from helm_test_helpers import (
    AWS_ENV_VALUES_FILES,
    CHART_PATH,
    CLUSTERS_DIR,
    COMPONENTS_FILE,
    render_aws_env,
    render_local_env,
)
from render_invariants import (
    pod_containers,
    pod_specs,
    render_platform,
    repeated_env_names,
)


def _run_local(*extra_values: Path) -> subprocess.CompletedProcess[str]:
    """Run ``helm template`` as ``make dev-platform`` does (helm-deploy-fangorn.sh)."""
    return subprocess.run(  # nosec B603 B607
        [
            "helm",
            "template",
            "fangorn",
            str(CHART_PATH),
            "-f",
            str(COMPONENTS_FILE),
            "-f",
            str(CLUSTERS_DIR / "local" / "values.yaml"),
            "--set",
            "global.hostSourcePath=/src",
            "--set",
            "ui.env.JWT_SECRET=test",  # pragma: allowlist secret
            "--set",
            "objectStorage.bucket=bucket",
            *(arg for path in extra_values for arg in ("-f", str(path))),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )


def _render_local() -> list[dict]:
    result = _run_local()
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d is not None]


def _local_with_esri_env(tmp_path: Path, name: str) -> Path:
    """The local overlay with its first ESRI server also setting ``name``."""
    local = yaml.safe_load((CLUSTERS_DIR / "local" / "values.yaml").read_text())
    servers = local["roots"]["esri"]["servers"]
    servers[0].setdefault("env", {})[name] = "http://elsewhere:8010"
    overlay = tmp_path / "esri-env.yaml"
    overlay.write_text(yaml.safe_dump({"roots": {"esri": {"servers": servers}}}))
    return overlay


class TestEnvNamesUnique:
    def test_local(self) -> None:
        assert repeated_env_names(_render_local()) == []

    def test_local_with_the_production_ui(self) -> None:
        """`make dev-ui` turns hot reload off, so the UI renders its
        identity-provider env alongside the ui.env the local overlay sets."""
        docs = render_local_env({"ui": {"hotReload": {"enabled": False}}})
        assert repeated_env_names(docs) == []

    @pytest.mark.parametrize("env_name", sorted(AWS_ENV_VALUES_FILES))
    def test_aws_env(self, env_name: str) -> None:
        assert repeated_env_names(render_aws_env(env_name)) == []

    @pytest.mark.parametrize(
        "env_name",
        sorted(p.name for p in CLUSTERS_DIR.iterdir() if (p / "values.yaml").exists()),
    )
    def test_the_preflight_render(self, env_name: str) -> None:
        assert repeated_env_names(render_platform(env_name)) == []

    def test_a_duplicate_is_caught_in_any_pod_shape(self) -> None:
        container = {"name": "c", "env": [{"name": "A"}, {"name": "A"}]}
        init = {"name": "i", "env": [{"name": "B"}, {"name": "B"}]}
        cronjob = {
            "kind": "CronJob",
            "metadata": {"name": "j"},
            "spec": {
                "jobTemplate": {
                    "spec": {
                        "template": {
                            "spec": {
                                "initContainers": [init],
                                "containers": [container],
                            }
                        }
                    }
                }
            },
        }
        assert repeated_env_names([cronjob]) == ["CronJob/j:i: B", "CronJob/j:c: A"]


class TestChartOwnedEnv:
    @pytest.mark.parametrize("name", ["ROOTS_ESRI_WARDEN_URL", "ROOTS_ESRI_S3_BUCKET"])
    def test_a_server_env_that_sets_it_fails_the_render(
        self, tmp_path: Path, name: str
    ) -> None:
        result = _run_local(_local_with_esri_env(tmp_path, name))

        assert result.returncode != 0
        assert f"env must not set {name}" in result.stderr

    def test_an_unrelated_server_env_still_renders(self, tmp_path: Path) -> None:
        result = _run_local(_local_with_esri_env(tmp_path, "ROOTS_ESRI_EXTRA"))

        assert result.returncode == 0, result.stderr


_POD_SETTINGS_TPL = CHART_PATH / "templates" / "_pod-settings.tpl"


def _chart_env() -> dict[str, str]:
    """fangorn.chartEnv: the names the chart's helpers render, and the value
    to set for each."""
    text = _POD_SETTINGS_TPL.read_text()
    body = text.split('{{- define "fangorn.chartEnv" -}}', 1)[1].split("{{- end }}")[0]
    return yaml.safe_load(body)


def _rendered_names(docs: list[dict]) -> set[str]:
    return {
        entry["name"]
        for _, spec in pod_specs(docs)
        for container in pod_containers(spec)
        for entry in container.get("env") or []
    }


class TestExtraEnvMayNotRepeatAChartName:
    """A plain helm install has no preflight, so the chart itself refuses a
    global.extraEnv entry that repeats a name its helpers render, and says
    which value sets it."""

    @pytest.mark.parametrize("name", sorted(_chart_env()))
    def test_the_render_fails_and_names_the_value_to_set(
        self, tmp_path: Path, name: str
    ) -> None:
        extra = tmp_path / "extra-env.yaml"
        extra.write_text(
            yaml.safe_dump({"global": {"extraEnv": [{"name": name, "value": "x"}]}})
        )
        result = _run_local(extra)
        assert result.returncode != 0
        assert f"global.extraEnv must not set {name}" in result.stderr
        assert f"Set {_chart_env()[name]} instead" in result.stderr

    def test_other_names_render(self, tmp_path: Path) -> None:
        extra = tmp_path / "extra-env.yaml"
        extra.write_text(
            yaml.safe_dump({
                "global": {"extraEnv": [{"name": "AWS_PROFILE", "value": "x"}]}
            })
        )
        assert _run_local(extra).returncode == 0

    def test_every_aws_and_ca_name_the_chart_renders_is_listed(self) -> None:
        """Keeps the list honest: with the region, an S3 endpoint, the
        credentials Secret and a CA bundle all set, every AWS_* variable and
        CA bundle variable a container gets is one the chart refuses."""
        docs = render_aws_env(
            "review",
            overrides={
                "objectStorage": {
                    "region": "us-gov-west-1",
                    "endpoint": "https://s3.example.com",
                    "useAwsCredentialsSecret": True,
                },
                "global": {"caBundle": {"secretName": "ca"}},
            },
        )
        names = {
            name
            for name in _rendered_names(docs)
            if name.startswith("AWS_")
            or name in {"SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"}
        }
        assert names
        assert names <= set(_chart_env()), sorted(names - set(_chart_env()))
