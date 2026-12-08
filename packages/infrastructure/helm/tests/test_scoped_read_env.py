"""Workspace-scoped read credentials reach every service that reads data.

CDK creates the workspace reader role and publishes its ARN to SSM;
helm-deploy-fangorn.sh reads it into values.yaml.tpl, and the deployment
config's `storage.scopedCredentials` rides the env contract as
FANGORN_STORAGE_SCOPED_CREDENTIALS. The chart hands both to xylem and every
roots server. Local k3s has no role: it must render no ARN and the flag off,
and is the only deployment that may read with its own credentials.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import render_aws_env, render_local_env

ARN_VAR = "FANGORN_STORAGE_READER_ROLE_ARN"
FLAG_VAR = "FANGORN_STORAGE_SCOPED_CREDENTIALS"
LOCAL_VAR = "FANGORN_STORAGE_ALLOW_LOCAL_CREDENTIALS"
READER_ARN = "arn:aws:iam::123456789012:role/fangorn-review-workspace-reader"


def _env_by_component(manifests: list[dict]) -> dict[str, dict[str, str]]:
    """Return {component: {env name: value}} for every Deployment."""
    out: dict[str, dict[str, str]] = {}
    for manifest in manifests:
        if manifest.get("kind") != "Deployment":
            continue
        labels = manifest["spec"]["template"]["metadata"]["labels"]
        component = labels.get("app.kubernetes.io/component", "")
        container = manifest["spec"]["template"]["spec"]["containers"][0]
        out[component] = {
            entry["name"]: entry.get("value")
            for entry in container.get("env", [])
            if "value" in entry
        }
    return out


def _readers(envs: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Xylem and the roots servers — the services that read workspace data."""
    readers = {
        name: env
        for name, env in envs.items()
        if name == "xylem" or name.startswith("roots-")
    }
    assert "xylem" in readers, "xylem did not render"
    assert any(n.startswith("roots-") for n in readers), "no roots server rendered"
    return readers


class TestLocal:
    def test_no_role_arn_and_flag_off(self):
        for name, env in _readers(_env_by_component(render_local_env())).items():
            assert ARN_VAR not in env, f"{name} got a reader role ARN locally"
            assert env.get(FLAG_VAR) == "false", name

    def test_flag_renders_when_turned_on(self):
        manifests = render_local_env({"objectStorage": {"scopedCredentials": True}})
        for name, env in _readers(_env_by_component(manifests)).items():
            assert env.get(FLAG_VAR) == "true", name

    def test_local_credentials_are_allowed_only_here(self):
        for name, env in _readers(_env_by_component(render_local_env())).items():
            assert env.get(LOCAL_VAR) == "true", name

    def test_services_that_do_not_read_data_get_nothing(self):
        envs = _env_by_component(render_local_env())
        for name in ("warden", "entmoot", "ui"):
            if name in envs:
                assert ARN_VAR not in envs[name]
                assert FLAG_VAR not in envs[name]
                assert LOCAL_VAR not in envs[name]


class TestAws:
    @pytest.mark.parametrize("env_name", ["review", "integ"])
    def test_role_arn_from_ssm_reaches_every_reader(self, env_name):
        manifests = render_aws_env(
            env_name,
            {"STORAGE_READER_ROLE_ARN": READER_ARN},
        )
        for name, env in _readers(_env_by_component(manifests)).items():
            assert env.get(ARN_VAR) == READER_ARN, name
            assert env.get(FLAG_VAR) == "false", name

    def test_flag_from_env_contract(self):
        manifests = render_aws_env(
            "review",
            {
                "STORAGE_READER_ROLE_ARN": READER_ARN,
                "FANGORN_STORAGE_SCOPED_CREDENTIALS": "true",
            },
        )
        for name, env in _readers(_env_by_component(manifests)).items():
            assert env.get(FLAG_VAR) == "true", name

    @pytest.mark.parametrize("env_name", ["review", "integ"])
    def test_aws_never_allows_local_credentials(self, env_name):
        # Without this a flag turned on with a missing ARN would read with the
        # platform role instead of refusing to start.
        manifests = render_aws_env(
            env_name,
            {"FANGORN_STORAGE_SCOPED_CREDENTIALS": "true"},
        )
        for name, env in _readers(_env_by_component(manifests)).items():
            assert LOCAL_VAR not in env, name

    def test_stack_without_the_role_renders_no_arn(self):
        # A stack deployed before the role existed has no SSM parameter; the
        # deploy exports an empty ARN and the template renders YAML null.
        for name, env in _readers(_env_by_component(render_aws_env("review"))).items():
            assert ARN_VAR not in env, name
            assert env.get(FLAG_VAR) == "false", name
