"""helm-deploy-fangorn.sh adopts an environment's existing ServiceAccounts kept.

On EKS an environment can already have `fangorn-platform` (release namespace
and `fangorn-mlops`) and `fangorn-predictor` without Helm's ownership metadata.
The deploy adopts each one it finds into the `fangorn` release and gives it
`helm.sh/resource-policy: keep` there and then, so a rollback that runs before
any upgrade has applied the chart's copy of the account leaves it in place.

helm, kubectl and aws are stubbed on PATH, kubectl logging every call, and the
infrastructure tree is a copy under tmp_path (FANGORN_INFRA_DIR).
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_INFRA = _SCRIPTS.parent

_HELM_STUB = """#!/usr/bin/env bash
[[ "$1" == "get" ]] && { echo '{}'; exit 0; }
exit 0
"""
_KUBECTL_STUB = """#!/usr/bin/env bash
echo "$*" >> "$KUBECTL_LOG"
exit 0
"""
_FAILING_STUB = "#!/usr/bin/env bash\nexit 1\n"

_ADOPTED = [
    ("fangorn-platform", "fangorn-platform"),
    ("fangorn-mlops", "fangorn-platform"),
    ("fangorn-mlops", "fangorn-predictor"),
]


@pytest.fixture(scope="module")
def kubectl_calls(tmp_path_factory: pytest.TempPathFactory) -> list[str]:
    tmp_path = tmp_path_factory.mktemp("deploy")
    infra = tmp_path / "infra"
    for part in ("helm", "clusters/review"):
        shutil.copytree(_INFRA / part, infra / part)
    (infra / "config").mkdir()
    shutil.copy(_INFRA / "config/components.yaml", infra / "config")
    shutil.copy(_INFRA / "operator-versions.env", infra)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (
        ("helm", _HELM_STUB),
        ("kubectl", _KUBECTL_STUB),
        ("aws", _FAILING_STUB),
    ):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    kubectl_log = tmp_path / "kubectl.log"
    kubectl_log.touch()
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(_SCRIPTS / "helm-deploy-fangorn.sh")],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(tmp_path),
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
            "MODE": "aws",
            "TARGET": "review",
            "CLUSTER_SPEC": "review",
            "FANGORN_INFRA_DIR": str(infra),
            "FANGORN_REPO_ROOT": str(tmp_path),
            "AUTH_PROVIDER": "keycloak",
            "FANGORN_EDGE": '{"termination": "none"}',
            "AWS_ACCOUNT": "123456789012",
            "AWS_DEFAULT_REGION": "us-east-1",
            "CONTENT_HASH_PYTHON": "abc",
            "CONTENT_HASH_UI": "def",
            "KUBECTL_LOG": str(kubectl_log),
        },
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return kubectl_log.read_text().splitlines()


class TestAnExistingServiceAccountIsAdoptedKept:
    @pytest.mark.parametrize("account", _ADOPTED, ids=["/".join(a) for a in _ADOPTED])
    def test_its_annotation_names_the_release_and_the_keep_policy(
        self, kubectl_calls: list[str], account: tuple[str, str]
    ) -> None:
        namespace, name = account
        (annotate,) = [
            call.split()
            for call in kubectl_calls
            if call.startswith(f"annotate sa {name} -n {namespace} ")
        ]
        assert "meta.helm.sh/release-name=fangorn" in annotate
        assert "meta.helm.sh/release-namespace=fangorn-platform" in annotate
        assert "helm.sh/resource-policy=keep" in annotate
