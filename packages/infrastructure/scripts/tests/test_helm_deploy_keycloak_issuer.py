"""helm-deploy-fangorn.sh gives an EKS Keycloak environment its base URL as issuer.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_helm_deploy_keycloak_issuer.py

Warden checks a token's issuer against `externalAuth.keycloak.issuerUrl` with
`/realms/<realm>` appended (`WardenSettings.get_keycloak_issuer()`), and the UI
sends the browser to the same URL. The deploy runs in MODE=aws against stub aws,
helm and kubectl: SSM names a Keycloak environment, and the helm stub keeps the
values files it is given.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import yaml

_INFRA = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA / "scripts" / "helm-deploy-fangorn.sh"
_KEYCLOAK = "https://sso.example.com"

_AWS = f"""#!/usr/bin/env bash
if [[ "$1 $2" == "ssm get-parameter" ]]; then
  case "$4" in
    */auth/provider) echo keycloak ;;
    */keycloak/url) echo {_KEYCLOAK} ;;
    */keycloak/realm) echo fangorn ;;
    */keycloak/client-id) echo fangorn-ui ;;
    */database/iam-auth) echo false ;;
    *) echo "value-${{4##*/}}" ;;
  esac
fi
exit 0
"""

_HELM = """#!/usr/bin/env bash
if [[ "$1" == "upgrade" ]]; then
  prev=""
  for arg in "$@"; do
    [[ "$prev" == "-f" ]] && { echo "---"; cat "$arg"; } >> "$VALUES_LOG"
    prev="$arg"
  done
fi
exit 0
"""


def _deployed_keycloak(tmp_path: Path) -> dict:
    """The externalAuth.keycloak the deploy passes helm, last file winning."""
    infra = tmp_path / "infra"
    shutil.copytree(_INFRA / "helm" / "fangorn", infra / "helm" / "fangorn")
    shutil.copytree(_INFRA / "clusters" / "integ", infra / "clusters" / "integ")
    (infra / "config").mkdir()
    shutil.copy(_INFRA / "config" / "components.yaml", infra / "config")
    shutil.copy(_INFRA / "operator-versions.env", infra)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in {
        "aws": _AWS,
        "helm": _HELM,
        "kubectl": "#!/usr/bin/env bash\nexit 0\n",
    }.items():
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    values_log = tmp_path / "values.yaml"
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=300,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(tmp_path),
            "KUBECONFIG": "/nonexistent/kubeconfig",
            "MODE": "aws",
            "TARGET": "integ",
            "AWS_DEFAULT_REGION": "us-west-2",
            "AWS_ACCOUNT": "111122223333",
            "CONTENT_HASH_PYTHON": "abc",
            "CONTENT_HASH_UI": "def",
            "FANGORN_INFRA_DIR": str(infra),
            "FANGORN_CERTS_MANIFEST": str(tmp_path / "absent.yaml"),
            "VALUES_LOG": str(values_log),
        },
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr
    keycloak: dict = {}
    for doc in yaml.safe_load_all(values_log.read_text()):
        keycloak.update(((doc or {}).get("externalAuth") or {}).get("keycloak") or {})
    return keycloak


def test_the_issuer_is_keycloaks_base_url(tmp_path: Path):
    keycloak = _deployed_keycloak(tmp_path)
    assert keycloak["url"] == _KEYCLOAK
    assert keycloak["issuerUrl"] == _KEYCLOAK
    assert "/realms/" not in keycloak["issuerUrl"]
