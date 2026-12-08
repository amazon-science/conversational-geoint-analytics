"""helm-deploy-fangorn.sh deploys a rebuilt image by the tag it is given.

PYTHON_IMAGE_TAG and UI_IMAGE_TAG name the python and ui tags as they are, with
no ctx- prefix, so `TARGET=<env> PYTHON_IMAGE_TAG=site-1 make deploy-aws` rolls
out an image rebuilt by rebuild-from-bundle.sh. Unset, the deploy passes
exactly the tags it always did. The script runs in MODE=aws with aws, kubectl
and helm stubbed on PATH.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA / "scripts" / "helm-deploy-fangorn.sh"
_SPEC = "tagtest"
_REGISTRY = "123456789012.dkr.ecr.us-east-1.amazonaws.com"

_STUB = """#!/usr/bin/env bash
if [[ "$(basename "$0") $1" == "helm upgrade" ]]; then
    printf '%s\\n' "$@" > "$HELM_ARGS"
fi
if [[ "$(basename "$0") $1" == "aws ssm" ]]; then
    case "$*" in */auth/provider*) echo cognito ;; *) echo stub-value ;; esac
fi
exit 0
"""


@pytest.fixture
def deploy(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("aws", "kubectl", "helm"):
        (bindir / name).write_text(_STUB)
        (bindir / name).chmod(0o755)
    infra = tmp_path / "infra"
    (infra / "clusters" / _SPEC).mkdir(parents=True)
    (infra / "helm" / "fangorn").mkdir(parents=True)
    shutil.copy(
        _INFRA / "helm/fangorn/values.yaml.tpl", infra / "helm/fangorn/values.yaml.tpl"
    )
    (infra / "config").mkdir()
    shutil.copy(_INFRA / "config/components.yaml", infra / "config/components.yaml")
    shutil.copy(_INFRA / "operator-versions.env", infra / "operator-versions.env")
    args = tmp_path / "helm-args"

    def run(**env: str) -> dict[str, str]:
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(_SCRIPT)],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "HOME": str(tmp_path),
                "MODE": "aws",
                "TARGET": _SPEC,
                "CLUSTER_SPEC": _SPEC,
                "AWS_ACCOUNT": "123456789012",
                "AWS_DEFAULT_REGION": "us-east-1",
                "ECR_REGISTRY": _REGISTRY,
                "GATEWAY_URL": "https://fangorn.example.com",
                "CONTENT_HASH_PYTHON": "py123",
                "CONTENT_HASH_UI": "ui456",
                "FANGORN_INFRA_DIR": str(infra),
                "FANGORN_REPO_ROOT": str(tmp_path),
                "FANGORN_CERTS_MANIFEST": str(tmp_path / "no-certs.yaml"),
                "HELM_ARGS": str(args),
                **env,
            },
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        values = args.read_text().splitlines()
        tags = dict(
            value.split("=", 1)
            for flag, value in zip(values, values[1:], strict=False)
            if flag == "--set" and value.startswith("global.")
        )
        return tags, result.stdout

    return run


class TestImageTags:
    def test_unset_the_tags_are_the_content_hashes(self, deploy):
        tags, _ = deploy()
        assert tags["global.pythonImageTag"] == "ctx-py123"
        assert tags["global.predictorImageTag"] == "ctx-py123"
        assert tags["global.uiImageTag"] == "ctx-ui456"
        assert tags["global.pythonRepository"] == f"{_REGISTRY}/fangorn-{_SPEC}-python"

    def test_a_python_tag_is_used_as_given_and_the_predictor_keeps_its_own(
        self, deploy
    ):
        tags, banner = deploy(PYTHON_IMAGE_TAG="site-1")
        assert tags["global.pythonImageTag"] == "site-1"
        assert tags["global.predictorImageTag"] == "ctx-py123"
        assert tags["global.uiImageTag"] == "ctx-ui456"
        assert "    python    = site-1\n    predictor = ctx-py123\n" in banner

    def test_a_ui_tag_is_used_as_given(self, deploy):
        tags, banner = deploy(UI_IMAGE_TAG="site-2")
        assert tags["global.uiImageTag"] == "site-2"
        assert tags["global.pythonImageTag"] == "ctx-py123"
        assert "    ui        = site-2\n" in banner

    def test_latest_is_still_used_as_is(self, deploy):
        tags, _ = deploy(CONTENT_HASH_PYTHON="latest", CONTENT_HASH_UI="latest")
        assert tags["global.pythonImageTag"] == "latest"
        assert tags["global.uiImageTag"] == "latest"


class TestDeployAwsBanner:
    """deploy-aws.sh prints the tags its fangorn phase deploys."""

    @pytest.mark.parametrize(
        ("env", "python", "ui"),
        [
            (
                {"CONTENT_HASH_PYTHON": "py123", "CONTENT_HASH_UI": "ui456"},
                "ctx-py123",
                "ctx-ui456",
            ),
            (
                {"CONTENT_HASH_PYTHON": "latest", "UI_IMAGE_TAG": "site-2"},
                "latest",
                "site-2",
            ),
            (
                {"PYTHON_IMAGE_TAG": "site-1", "CONTENT_HASH_UI": "ui456"},
                "site-1",
                "ctx-ui456",
            ),
        ],
    )
    def test_the_banner_shows_the_deployed_tags(self, env, python, ui, tmp_path):
        infra = tmp_path / "packages" / "infrastructure"
        shutil.copytree(
            _INFRA / "scripts",
            infra / "scripts",
            ignore=shutil.ignore_patterns("__pycache__", "tests"),
        )
        shutil.copytree(_INFRA / "clusters", infra / "clusters")
        shutil.copy(_INFRA / "operator-versions.env", infra / "operator-versions.env")
        (infra / "scripts" / "helm-deploy-fangorn.sh").write_text("exit 0\n")
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(infra / "scripts" / "deploy-aws.sh"), "--only", "fangorn"],
            capture_output=True,
            text=True,
            env={
                "TARGET": "integ",
                "FANGORN_SKIP_CONFIG": "true",
                "AWS_ACCOUNT": "123456789012",
                "AWS_DEFAULT_REGION": "us-east-1",
                "PATH": os.environ["PATH"],
                "HOME": str(tmp_path),
                **env,
            },
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"  Image tag (python) = {python}\n" in result.stdout
        assert f"  Image tag (ui)     = {ui}\n" in result.stdout


class TestOneTagRule:
    def test_both_scripts_take_the_tags_from_the_one_rule(self):
        scripts = _INFRA / "scripts"
        defined = [
            p.name
            for p in scripts.glob("*.sh")
            if "deployed_image_tag() {" in p.read_text()
        ]
        assert defined == ["_deploy-common.sh"]
        own_rule = re.compile(
            r"ctx-\$\{?(_predictor_tag|_python_tag|_ui_tag|2|CONTENT_HASH_(PYTHON|UI))\b"
        )
        for name in ("helm-deploy-fangorn.sh", "deploy-aws.sh"):
            text = (scripts / name).read_text()
            assert "$(deployed_image_tag " in text, name
            assert not own_rule.search(text), name
