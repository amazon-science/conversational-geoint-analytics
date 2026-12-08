"""docs/deployment/own-cluster.md installs a platform whose renders hold together.

Run with:
    uv run pytest packages/tests/docs/test_own_cluster_page.py

The page is the one guide for a cluster of your own. This test takes exactly its
settings (`site/env.sh`), its values files (its `cat > site/... <<EOF` blocks)
and its commands, and runs them offline: the `helm upgrade --install` commands
as `helm template` on the charts in this repository, the operator install and
`make bundle` against stub tools, and the unpack and upgrade blocks against a
release built here. It checks what a cold reader would hit:

- every Secret, ConfigMap and pull secret a pod references is created by a step
  of the page or by a chart, in the lite profile and with MLOps on, with
  either of step 5's credential blocks;
- each credential block leaves the pods a helper that prints credentials;
- every image is one `install.sh --registry` pushes;
- sign-in holds together: the browser, Keycloak's tokens and Warden name one
  issuer, the servers reach Keycloak at its Service, and the realm and the
  tunnel let the browser in;
- the operator install takes the registry, pull secret and files the charts get;
- the release table names what the page's `make bundle` writes, and an upgrade
  runs the new release's scripts;
- the real helm-deploy-gateway.sh layers the same files in the same order and
  renders the same routes, and every route leads to a Service the platform runs;
- "Making changes" names the steps that read each file, a restart reaches every
  pod that holds AWS credentials, and the rebuild guide's tag reaches the pods.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess  # nosec B404
import tarfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from packages.infrastructure.helm.render_invariants import (
    job_created_secret_names,
    pod_containers,
    pod_specs,
)
from packages.infrastructure.scripts.tests._install_operators_harness import (
    SHIP,
    SYSTEM_PATH,
    V,
    bin_dir,
    images,
    installs,
    set_values,
)
from packages.tests.docs import own_cluster_page as page

_INFRA = page.REPO / "packages" / "infrastructure"
# Upstream's fangorn-dev chart is the fork's fangorn-data (a CloudNativePG
# Cluster and a ValkeyCluster).
_CHART_DIRS = {
    "fangorn-data": "fangorn-data",
    "fangorn-auth": "auth",
    "fangorn": "fangorn",
    "fangorn-gateway": "gateway",
}
_ROUTING = {"HTTPRoute", "SecurityPolicy", "ReferenceGrant", "BackendTrafficPolicy"}
_FIRST_PARTY = {"python", "ui", "predictor", "flink", "spark"}
_MLOPS_ON = "features:\n  mlops: {enabled: true}\n"
# The fork's custom resources that run pods through an operator: the pod spec
# is the operator's, but the image and pull secrets are the CR's own.
_OPERAND_CRS = {"Keycloak", "Cluster", "ValkeyCluster"}
# Namespaces only the operator install pulls into (TestTheOperatorInstall).
_OPERATOR_ONLY = {"fangorn-infrastructure"}
_REBUILD_GUIDE = page.REPO / "docs" / "deployment" / "build-from-source.md"


def _section(text: str, heading: str) -> str:
    """The text under `heading`, up to the next heading of its level or above."""
    level = heading.split(" ", 1)[0]
    body = text.split(f"\n{heading}\n", 1)[1]
    ends = [f"\n{'#' * n} " for n in range(1, len(level) + 1)]
    return min((body.split(end, 1)[0] for end in ends), key=len)


def _template(words: list[str], site: Path, *extra: Path) -> list[dict]:
    """A page `helm upgrade --install` as `helm template` of the repo's chart."""
    release, namespace = words[3], words[words.index("-n") + 1]
    sets = [s for flag, s in zip(words, words[1:], strict=False) if flag == "--set"]
    out = subprocess.run(  # nosec B603 B607
        ["helm", "template", release, str(_INFRA / "helm" / _CHART_DIRS[release])]
        + ["-n", namespace]
        + [a for f in [*page.files(words, site), *extra] for a in ("-f", str(f))]
        + [a for s in sets for a in ("--set", s)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return page.write_site(tmp_path_factory.mktemp("own-cluster"))


@pytest.fixture(scope="module")
def renders(site: Path) -> dict[str, tuple[str, list[dict]]]:
    """Each release of the page: (namespace, rendered documents)."""
    return {
        words[3]: (words[words.index("-n") + 1], _template(words, site))
        for words in page.commands("helm upgrade --install")
    }


def _namespace(namespace: str, docs: list[dict], owner: str) -> str:
    return (
        next(
            (
                d["metadata"].get("namespace")
                for d in docs
                if f"{d['kind']}/{d['metadata']['name']}" == owner
            ),
            None,
        )
        or namespace
    )


def _references(namespace: str, docs: list[dict]) -> set[tuple[str, str, str, str]]:
    """(kind, namespace, name, key) of every required Secret/ConfigMap a pod uses,
    the Envoy proxy pod an EnvoyProxy describes included."""
    refs = set()
    for proxy in (d for d in docs if d["kind"] == "EnvoyProxy"):
        deployment = proxy["spec"]["provider"]["kubernetes"]["envoyDeployment"]
        ns = proxy["metadata"].get("namespace") or namespace
        for secret in (deployment.get("pod") or {}).get("imagePullSecrets") or []:
            refs.add(("Secret", ns, secret["name"], ".dockerconfigjson"))
    for cr in (d for d in docs if d["kind"] in _OPERAND_CRS):
        ns = cr["metadata"].get("namespace") or namespace
        for secret in cr["spec"].get("imagePullSecrets") or []:
            refs.add(("Secret", ns, secret["name"], ".dockerconfigjson"))
        # The Keycloak CR's own env, which the operator puts on its container.
        for env in cr["spec"].get("env") or []:
            ref = (env.get("valueFrom") or {}).get("secretKeyRef")
            if ref and not ref.get("optional"):
                refs.add(("Secret", ns, ref["name"], ref["key"]))
    for owner, spec in pod_specs(docs):
        ns = _namespace(namespace, docs, owner)
        for secret in spec.get("imagePullSecrets") or []:
            refs.add(("Secret", ns, secret["name"], ".dockerconfigjson"))
        for volume in spec.get("volumes") or []:
            if "secret" in volume and not volume["secret"].get("optional"):
                refs.add(("Secret", ns, volume["secret"]["secretName"], ""))
            if "configMap" in volume and not volume["configMap"].get("optional"):
                refs.add(("ConfigMap", ns, volume["configMap"]["name"], ""))
        for container in pod_containers(spec):
            for env in container.get("env") or []:
                source = env.get("valueFrom") or {}
                for kind, field in (
                    ("Secret", "secretKeyRef"),
                    ("ConfigMap", "configMapKeyRef"),
                ):
                    ref = source.get(field)
                    if ref and not ref.get("optional"):
                        refs.add((kind, ns, ref["name"], ref["key"]))
    return refs


def _chart_made(renders: dict) -> dict[tuple[str, str, str], set[str]]:
    made = {}
    for namespace, docs in renders.values():
        for d in docs:
            if d["kind"] in ("Secret", "ConfigMap"):
                ns = d["metadata"].get("namespace") or namespace
                keys = set(d.get("data") or {}) | set(d.get("stringData") or {})
                made[(d["kind"], ns, d["metadata"]["name"])] = keys
    return made


def _missing(renders: dict, page_made: dict) -> list[str]:
    """References that nothing creates: not a chart, a step of the page, or the
    db-init Job, which creates the services' database Secrets as it runs."""
    chart_made = _chart_made(renders)
    every_doc = [d for _namespace, docs in renders.values() for d in docs]
    names = {
        name
        for namespace, docs in renders.values()
        for _kind, _ns, name, _key in _references(namespace, docs)
    }
    job_made = job_created_secret_names(every_doc, names)
    missing = []
    for namespace, docs in renders.values():
        for kind, ns, name, key in _references(namespace, docs):
            keys = chart_made.get((kind, ns, name))
            if keys is None and (ns, name) in page_made:
                keys = page_made[(ns, name)] or {key}
            if keys is None and kind == "Secret" and name in job_made:
                continue
            if keys is None or (key and keys and key not in keys):
                missing.append(f"{kind} {ns}/{name} key={key or '-'}")
    return sorted(set(missing))


def _env(docs: list[dict], deployment: str) -> dict[str, str]:
    """The literal env of a Deployment's first container."""
    found = next(
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"] == deployment
    )
    (container, *_) = found["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e["value"] for e in container.get("env") or [] if "value" in e}


def _pushed(version: str) -> tuple[set[str], set[str]]:
    """Repositories install.sh --registry pushes, and their tags: first-party
    images at prod/latest/<version>, the rest at their ship tags: the
    operator-images.manifest tag, plus a build hash for an image Fangorn rebuilds."""
    s = page.settings()
    prefix = f"{s['REGISTRY']}/fangorn-{s['ENV_NAME']}"
    refs = {
        f"{prefix}-{name}:{tag}"
        for name in _FIRST_PARTY
        for tag in ("prod", "latest", version)
    }
    for line in (_INFRA / "operator-images.manifest").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, _source, _tag, repo = line.split("|")
            refs.add(f"{prefix}/{repo}:{SHIP[name]}")
    return refs, {r.rsplit(":", 1)[0] for r in refs}


class TestThePageInstallsAWholePlatform:
    def test_the_page_installs_every_chart_it_needs(self, renders: dict):
        assert set(renders) == set(_CHART_DIRS)

    @pytest.mark.parametrize("variant", ["helper", "key"])
    def test_every_secret_and_configmap_a_pod_uses_is_created(
        self, renders: dict, variant: str
    ):
        """With either block of step 5: the one step 6's file is written for."""
        s = page.settings()
        referenced = {
            (kind, ns, name)
            for namespace, docs in renders.values()
            for kind, ns, name, _key in _references(namespace, docs)
        }
        for ns in set(s["PULL_NAMESPACES"].split()) - _OPERATOR_ONLY:
            assert ("Secret", ns, "registry-pull") in referenced, ns
        for ns in s["AWS_NAMESPACES"].split():
            assert ("Secret", ns, "aws-credential-process") in referenced, ns
        assert ("Secret", "fangorn-platform", "fangorn-auth-secrets") in referenced
        assert ("Secret", "fangorn-platform", "fangorn-db-superuser") in referenced
        made = page.created(text=page.run_with(variant))
        assert _missing(renders, made) == []

    def test_with_mlops_every_namespace_has_what_its_pods_use(
        self, site: Path, tmp_path: Path
    ):
        """The page's MLOps lists in site/env.sh cover fangorn-mlops too."""
        mlops = tmp_path / "mlops.yaml"
        mlops.write_text(_MLOPS_ON)
        renders = {
            words[3]: (words[words.index("-n") + 1], _template(words, site, mlops))
            for words in page.commands("helm upgrade --install")
        }
        namespaces = {
            ns
            for namespace, docs in renders.values()
            for _kind, ns, _name, _key in _references(namespace, docs)
        }
        assert "fangorn-mlops" in namespaces
        variant = page.mlops_settings()
        assert namespaces <= set(variant["PULL_NAMESPACES"].split())
        assert _missing(renders, page.created(variant)) == []

    def test_every_image_is_one_install_sh_pushes(self, renders: dict):
        version = yaml.safe_load(
            (_INFRA / "helm" / "fangorn" / "Chart.yaml").read_text()
        )["appVersion"]
        refs, repos = _pushed(str(version))
        env_name = page.settings()["ENV_NAME"]
        bad = []
        for _namespace, docs in renders.values():
            for owner, spec in pod_specs(docs):
                for container in pod_containers(spec):
                    # A Keycloak CR's podTemplate container is a patch the
                    # operator merges into its own: its image is the CR's.
                    image = container.get("image")
                    if image is None and owner.startswith("Keycloak/"):
                        continue
                    repo = image.rsplit(":", 1)[0]
                    first_party = repo in repos and repo.rsplit("/", 1)[-1].startswith(
                        f"fangorn-{env_name}-"
                    )
                    if not (image in refs or first_party):
                        bad.append(f"{owner}: {image}")
            # The fork's operand CRs name their image themselves.
            for cr in (d for d in docs if d["kind"] in _OPERAND_CRS):
                image = cr["spec"].get("image") or cr["spec"].get("imageName")
                if image not in refs:
                    bad.append(f"{cr['kind']}/{cr['metadata']['name']}: {image}")
        assert sorted(set(bad)) == []

    def test_every_operand_cr_is_rendered(self, renders: dict):
        """So the image check above covers each of them."""
        kinds = sorted(
            d["kind"]
            for _namespace, docs in renders.values()
            for d in docs
            if d["kind"] in _OPERAND_CRS
        )
        assert kinds == ["Cluster", "Cluster", "Keycloak", "ValkeyCluster"]

    def test_the_values_the_chart_requires_reach_the_services(self, renders: dict):
        s = page.settings()
        docs = renders["fangorn"][1]
        xylem = _env(docs, "fangorn-xylem")
        assert s["BUCKET"] in xylem.values()
        assert any(
            "fangorn-data-postgresql" in str(e.get("value", ""))
            for owner, spec in pod_specs(docs)
            if owner.startswith("Job/")
            for c in pod_containers(spec)
            for e in c.get("env") or []
        )
        ui = _env(docs, "fangorn-ui")
        assert (
            _env(docs, "fangorn-warden")["FANGORN_CORS_ORIGINS"].split(",")[0]
            == (ui["BETTER_AUTH_URL"])
        )

    def test_the_proxy_image_is_the_mirrored_envoy(self, renders: dict):
        proxy = next(
            d for d in renders["fangorn-gateway"][1] if d["kind"] == "EnvoyProxy"
        )
        image = proxy["spec"]["provider"]["kubernetes"]["envoyDeployment"]["container"][
            "image"
        ]
        refs, _repos = _pushed("unused")
        assert image in refs
        assert image.endswith(":" + V["ENVOY_PROXY_IMAGE_VERSION"])

    def test_every_pod_that_signs_aws_calls_may_reach_instance_metadata(
        self, site: Path, tmp_path: Path
    ):
        """What the credentials troubleshooting section says about egress, with
        MLOps and the script scheduler on."""
        extra = tmp_path / "everything.yaml"
        extra.write_text(_MLOPS_ON + "scriptScheduler:\n  enabled: true\n")
        docs = _template(
            next(
                w for w in page.commands("helm upgrade --install") if w[3] == "fangorn"
            ),
            site,
            extra,
        )
        policies = {
            d["metadata"]["name"]: d
            for d in docs
            if d["kind"] == "NetworkPolicy" and "Egress" in d["spec"]["policyTypes"]
        }

        def allows(policy: dict, port: int, cidr: str | None = None) -> bool:
            return any(
                any(p.get("port") == port for p in rule.get("ports") or [])
                and (
                    cidr is None
                    or {"ipBlock": {"cidr": cidr}} in (rule.get("to") or [])
                )
                for rule in policy["spec"].get("egress") or []
            )

        def labels(node: object) -> dict:
            """The labels of the pod template under a workload."""
            if isinstance(node, dict):
                template = node.get("template")
                if isinstance(template, dict) and "spec" in template:
                    return (template.get("metadata") or {}).get("labels") or {}
                for value in node.values():
                    found = labels(value)
                    if found:
                        return found
            return {}

        checked = []
        for d in docs:
            pod = labels(d.get("spec") or {})
            mounts = any(
                v.get("name") == "aws-config"
                for _owner, spec in pod_specs([d])
                for v in spec.get("volumes") or []
            )
            if not (pod and mounts):
                continue
            for name, policy in policies.items():
                selector = policy["spec"]["podSelector"].get("matchLabels") or {}
                if selector.items() <= pod.items():
                    checked.append(name)
                    assert allows(policy, 80, "169.254.169.254/32"), name
        assert "fangorn-script-scheduler" in checked
        assert not allows(policies["fangorn-script-scheduler"], 443)

    def test_every_route_leads_to_a_service_the_platform_runs(self, site: Path):
        direct = site / "direct-routes.yaml"
        direct.write_text("roots:\n  exposeDirectRoutes: true\n")
        found = {
            words[3]: _template(words, site, direct)
            for words in page.commands("helm upgrade --install")
            if words[3] in ("fangorn", "fangorn-gateway")
        }
        services = {
            d["metadata"]["name"] for d in found["fangorn"] if d["kind"] == "Service"
        }
        backends = {
            ref["name"]
            for d in found["fangorn-gateway"]
            if d["kind"] == "HTTPRoute"
            for rule in d["spec"]["rules"]
            for ref in rule.get("backendRefs", [])
        }
        assert any(name.startswith("fangorn-roots-") for name in backends)
        assert backends <= services, sorted(backends - services)


_STUB_KUBECTL = """#!/usr/bin/env bash
# `create secret`: store each --from-file as $STORE/<namespace>/<key>.
[[ "$1 $2" == "create secret" ]] || { cat > /dev/null; exit 0; }
ns=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -n) ns="$2"; shift ;;
    --from-file=*) kv="${1#--from-file=}"; mkdir -p "$STORE/$ns"
                   cp "${kv#*=}" "$STORE/$ns/${kv%%=*}" ;;
  esac
  shift
done
"""


def _credential_volume(site: Path) -> tuple[dict, dict, dict[str, str]]:
    """Step 6's credential volume, its mount, and the env it sets."""
    pod = yaml.safe_load((site / "site" / "global.yaml").read_text())["global"]
    (volume,) = pod["extraVolumes"]
    (volume_mount,) = pod["extraVolumeMounts"]
    assert volume_mount["name"] == volume["name"]
    env = {e["name"]: e.get("value") for e in pod["extraEnv"]}
    return volume, volume_mount, env


class TestCredentials:
    @pytest.mark.parametrize("variant", ["helper", "key"])
    def test_each_step_5_block_leaves_the_pods_a_working_helper(
        self, tmp_path: Path, variant: str
    ):
        """The block, run as written, fills exactly the keys step 6 mounts.
        Mounted with step 6's modes, the config names the helper, which runs
        under /bin/sh and prints credentials. The site's own helper is a
        stand-in here."""
        root = page.write_site(tmp_path / "home")
        block = page.credential_blocks()[variant]
        own = tmp_path / "own-helper"
        own.write_text(
            "#!/bin/sh\n"
            'echo \'{"Version": 1, "AccessKeyId": "own", "SecretAccessKey": "own"}\'\n'
        )
        block = re.sub(
            r"^cp \S+ site/credentials\.sh$",
            f"cp {own} site/credentials.sh",
            block,
            flags=re.M,
        )
        stubs = tmp_path / "bin"
        stubs.mkdir()
        (stubs / "kubectl").write_text(_STUB_KUBECTL)
        (stubs / "kubectl").chmod(0o755)
        store = tmp_path / "store"
        subprocess.run(  # nosec B603 B607
            ["bash", "-euc", block],
            cwd=root,
            env={"PATH": f"{stubs}:/usr/bin:/bin", "STORE": str(store)},
            check=True,
            capture_output=True,
        )

        volume, volume_mount, env = _credential_volume(root)
        assert volume["secret"]["secretName"] == "aws-credential-process"
        items = volume["secret"]["items"]
        at = volume_mount["mountPath"]
        expected = "own" if variant == "helper" else "AKIAIOSFODNN7EXAMPLE"
        for ns in page.settings()["AWS_NAMESPACES"].split():
            assert {p.name for p in (store / ns).iterdir()} == {
                item["key"] for item in items
            }
            files = tmp_path / "mount" / ns
            files.mkdir(parents=True)
            for item in items:
                shutil.copy(store / ns / item["key"], files / item["path"])
                (files / item["path"]).chmod(item["mode"])
            profile = re.search(
                rf"^\[profile {env['AWS_PROFILE']}\]\n(.*?)(?:^\[|\Z)",
                Path(env["AWS_CONFIG_FILE"].replace(at, str(files))).read_text(),
                re.S | re.M,
            )
            assert profile, ns
            command = re.search(r"^credential_process = (\S+)$", profile[1], re.M)
            helper = Path(command[1].replace(at, str(files)))
            if variant == "key":
                assert helper.read_text().startswith("#!/bin/sh\n")
            out = subprocess.run(  # nosec B603
                [str(helper)], capture_output=True, text=True, check=True
            ).stdout
            printed = json.loads(out)
            assert printed["Version"] == 1
            assert printed["AccessKeyId"] == expected
            assert printed["SecretAccessKey"]

    def test_every_pod_that_mounts_the_credentials_can_read_them(
        self, site: Path, renders: dict
    ):
        """The mounted files belong to root, or to the pod's fsGroup. A pod
        with no fsGroup runs as a user who is neither, so each file must be
        readable by others, and the helper runnable by them; only the helper
        is executable."""
        volume, _mount, _env = _credential_volume(site)
        modes = {i["path"]: i["mode"] for i in volume["secret"]["items"]}
        assert modes == {"config": 0o644, "credentials.sh": 0o755}
        checked = []
        for _namespace, docs in renders.values():
            for owner, spec in pod_specs(docs):
                if volume["name"] not in {v["name"] for v in spec.get("volumes") or []}:
                    continue
                checked.append(owner)
                user = (spec.get("securityContext") or {}).get("runAsUser")
                group = (spec.get("securityContext") or {}).get("fsGroup")
                shift = 3 if group is not None else 0
                for path, mode in modes.items():
                    assert (mode >> shift) & 0o4, (owner, path)
                    runs = path == "credentials.sh"
                    assert bool((mode >> shift) & 0o1) == runs, (owner, path)
                assert user != 0, owner
        assert "Deployment/fangorn-xylem" in checked


def test_no_step_puts_a_password_on_a_command_line():
    """Passwords and keys reach the tools from files or stdin; a literal is
    allowed only for the evaluation realm's published client secrets."""
    for line in page.bash().splitlines():
        if " login " in line:
            assert "--password-stdin" in line and " -p " not in line, line
        assert not re.search(r"--password(?!-stdin)|--docker-password", line), line
        for value in re.findall(r"--from-literal=\w+=(\S+)", line):
            assert "$" not in value, line


_RUNS_THE_HELPER = re.compile(r"(?:^|\s--\s+|\bsh\s+)\S*credentials\.sh(?:\s|$)")


def test_no_step_prints_the_credential_helpers_raw_output():
    """The helper prints live AWS keys, so a step that runs it shows only the
    key names and Version."""
    runs = [line for line in page.bash().splitlines() if _RUNS_THE_HELPER.search(line)]
    assert runs, "no step runs the credential helper"
    for line in runs:
        assert re.search(r"credentials\.sh\s*\|\s*jq\s+'keys\b[^']*'\s*$", line), line


_SECRET_FILES = (
    "site/registry-password",
    "site/credentials.sh",
    "site/dockerconfig.json",
    "site/jwt-secret",
)


def test_every_step_that_writes_a_secret_file_makes_it_private():
    """umask lasts only for the shell it is set in, and a reader may run each
    step in a new shell, so each block that writes one sets the mode itself."""
    written = []
    for block in re.findall(r"```bash\n(.*?)```", page.PAGE.read_text(), re.S):
        for name in _SECRET_FILES:
            at = block.find(f"> {name}")
            if at < 0:
                continue
            written.append(name)
            assert "umask 077" in block[:at] or f"chmod 600 {name}" in block, name
    assert sorted(set(written)) == sorted(_SECRET_FILES)


class TestSignIn:
    """The evaluation Keycloak, as the browser, Keycloak and the services see it."""

    def _keycloak(self, renders: dict) -> tuple[str, str, int]:
        """Keycloak's issuer host, its Service's in-cluster host, and its port.

        The fork's Keycloak is a Keycloak CR: its issuer is the CR's
        spec.hostname.hostname, a URL, and the chart's Service fronts the pods
        the operator runs for it."""
        namespace, docs = renders["fangorn-auth"]
        service = next(
            d
            for d in docs
            if d["kind"] == "Service" and d["metadata"]["name"].endswith("-keycloak")
        )
        (keycloak,) = [d for d in docs if d["kind"] == "Keycloak"]
        issuer = urlsplit(keycloak["spec"]["hostname"]["hostname"])
        port = int(service["spec"]["ports"][0]["port"])
        assert issuer.port == port
        fqdn = f"{service['metadata']['name']}.{namespace}.svc.cluster.local"
        return issuer.hostname, fqdn, port

    def test_the_browser_tokens_and_warden_name_one_issuer(self, renders: dict):
        host, _fqdn, port = self._keycloak(renders)
        docs = renders["fangorn"][1]
        browser = _env(docs, "fangorn-ui")["NEXT_PUBLIC_KEYCLOAK_URL"]
        warden = _env(docs, "fangorn-warden")["WARDEN_KEYCLOAK_ISSUER_URL"]
        assert browser == warden == f"http://{host}:{port}"

    def test_the_servers_reach_keycloak_at_its_service(self, renders: dict):
        """The port matters too: Keycloak takes the issuer's port from the
        request, so the server's tokens name the browser's issuer only on the
        same port."""
        _host, fqdn, port = self._keycloak(renders)
        docs = renders["fangorn"][1]
        ui, warden = _env(docs, "fangorn-ui"), _env(docs, "fangorn-warden")
        for url in (
            ui["KEYCLOAK_INTERNAL_URL"],
            ui["WARDEN_SERVICE_TOKEN_URL"],
            warden["WARDEN_KEYCLOAK_URL"],
        ):
            assert urlsplit(url).netloc == f"{fqdn}:{port}", url
        assert urlsplit(ui["NEXT_PUBLIC_KEYCLOAK_URL"]).port == port

    def test_the_realm_lets_the_ui_sign_in(self, renders: dict):
        # The fork's realm is a KeycloakRealmImport CR's spec.realm.
        realm = next(
            d["spec"]["realm"]
            for d in renders["fangorn-auth"][1]
            if d["kind"] == "KeycloakRealmImport"
            and d["spec"]["realm"].get("realm") == "fangorn"
        )
        client = next(c for c in realm["clients"] if c["clientId"] == "fangorn-ui")
        ui = _env(renders["fangorn"][1], "fangorn-ui")
        assert ui["NEXT_PUBLIC_KEYCLOAK_CLIENT_ID"] == "fangorn-ui"
        callback = f"{ui['BETTER_AUTH_URL']}/api/auth/oauth2/callback/keycloak"
        assert any(fnmatch.fnmatch(callback, uri) for uri in client["redirectUris"])
        assert ui["BETTER_AUTH_URL"] in client["webOrigins"]

    def test_the_tunnel_forwards_the_browsers_two_ports(self, renders: dict):
        ui = _env(renders["fangorn"][1], "fangorn-ui")
        (ssh,) = page.commands("ssh ")
        forwarded = {
            int(spec.split(":", 1)[0])
            for flag, spec in zip(ssh, ssh[1:], strict=False)
            if flag == "-L"
        }
        assert forwarded == {
            urlsplit(ui["BETTER_AUTH_URL"]).port,
            urlsplit(ui["NEXT_PUBLIC_KEYCLOAK_URL"]).port,
        }


class TestTheOperatorInstall:
    def test_it_takes_the_registry_secret_and_files_the_charts_get(
        self, site: Path, tmp_path: Path
    ):
        s = page.settings()
        (words,) = [
            w
            for w in page.commands("MODE=local bash")
            if "install-operators.sh" in w[2]
        ]
        args = [str(f) if str(f).startswith("site/") else f for f in words[3:]]
        args = [
            str(site / a)
            if a.startswith("site/")
            else str(page.REPO / a)
            if "/" in a and not a.startswith("-")
            else a
            for a in args
        ]
        calls_file = tmp_path / "calls.txt"
        calls_file.write_text("")
        # Step 7's OPERATOR_FILES_DIR, holding what step 2's install.sh
        # --files-dir extracts from the operators bundle.
        (export,) = page.commands("export OPERATOR_FILES_DIR=")
        files_dir = Path(export[1].split("=", 1)[1].replace("$PWD/", f"{site}/"))
        for line in (_INFRA / "operator-files.manifest").read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                name = files_dir / line.split("|", 1)[0]
                name.parent.mkdir(parents=True, exist_ok=True)
                name.write_text(
                    f"app.kubernetes.io/version: {V['KEYCLOAK_OPERATOR_VERSION']}\n"
                )
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(page.REPO / words[2]), *args],
            input="",
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bin_dir(tmp_path)}:{SYSTEM_PATH}",
                "HOME": str(tmp_path),
                "CALLS": str(calls_file),
                "KUBECONFIG": "/nonexistent/kubeconfig",
                "OPERATOR_FILES_DIR": str(files_dir),
                words[0].split("=")[0]: words[0].split("=")[1],
            },
            timeout=120,
        )
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr
        calls = calls_file.read_text().splitlines()
        prefix = f"{s['REGISTRY']}/fangorn-{s['ENV_NAME']}"
        envoy = installs(calls)["envoy-gateway"]
        assert envoy[0] == f"{s['CHARTS']}/gateway-helm"
        assert set(images(set_values(envoy)).values()) == {
            f"{prefix}/envoyproxy/gateway:{SHIP['envoy-gateway']}",
            f"{prefix}/envoyproxy/envoy:{V['ENVOY_PROXY_IMAGE_VERSION']}",
        }
        assert set_values(envoy)["global.imagePullSecrets[0].name"] == "registry-pull"
        checked = {
            c.split()[5]
            for c in calls
            if c.startswith("kubectl get secret registry-pull")
        }
        assert checked and checked <= set(s["PULL_NAMESPACES"].split())
        # The fork's operators: fangorn-infrastructure in every profile, and the
        # Keycloak Operator's fangorn-auth.
        assert {"fangorn-infrastructure", "fangorn-auth"} <= checked
        assert {"cloudnative-pg", "valkey-operator", "fluent-operator"} <= set(
            installs(calls)
        )
        # The Keycloak Operator's manifests come from the bundle, not GitHub.
        assert not [c for c in calls if c.startswith("curl ")], calls

        platform = next(
            w for w in page.commands("helm upgrade --install") if w[3] == "fangorn"
        )
        assert page.files(words, site, "--values") == page.files(platform, site)


class TestTheRelease:
    def test_the_table_names_what_the_pages_make_bundle_writes(self, tmp_path: Path):
        """The page's `make bundle STAGE=all`, as make expands it, run with stub
        docker, skopeo and curl, a helm that only packages for real, and no
        image builds. The stub's images carry this checkout's rebuild stamp, as
        images built from it do."""
        (make,) = [w for w in page.commands("make bundle") if "STAGE=all" in w]
        expanded = (
            subprocess
            .run(  # nosec B603 B607
                ["make", "-s", "-n", *make[1:]],
                cwd=page.REPO,
                capture_output=True,
                text=True,
                check=True,
            )
            .stdout.replace("\\\n", " ")
            .split()
        )
        assert expanded[:2] == ["./packages/infrastructure/scripts/bundle.sh", "all"]
        assert "--env" not in expanded
        stubs = tmp_path / "bin"
        stubs.mkdir()
        real_helm = shutil.which("helm")
        stamp = _INFRA / "scripts" / "rebuild-stamp.sh"
        for tool, body in {
            "docker": (
                f'[[ "$*" == *fangorn.rebuild-stamp* ]] && image="${{3#fangorn-}}" '
                f'&& exec sh "{stamp}" "${{image%%:*}}"\nexit 0'
            ),
            "skopeo": "exit 0",
            "curl": "exit 0",
            "helm": f'[[ "$1" == package ]] && exec "{real_helm}" "$@"; exit 0',
        }.items():
            (stubs / tool).write_text(f"#!/usr/bin/env bash\n{body}\n")
            (stubs / tool).chmod(0o755)
        out = tmp_path / "dist"
        result = subprocess.run(  # nosec B603 B607
            [
                str(page.REPO / expanded[0]),
                *expanded[1:],
                "--skip-build",
                "--output-dir",
                str(out),
            ],
            cwd=page.REPO,
            capture_output=True,
            text=True,
            env={
                "PATH": f"{stubs}:{os.environ['PATH']}",
                "HOME": str(tmp_path),
                "VERSION_OVERRIDE": "9.9.9",
            },
            timeout=600,
        )
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr
        written = {p.name.replace("9.9.9", "<version>") for p in out.glob("*.tar.gz")}
        table = set(
            re.findall(r"`(fangorn-[a-z-]+-<version>\.tar\.gz)`", page.PAGE.read_text())
        )
        assert written == table - {"fangorn-source-<version>.tar.gz"}

    def test_an_upgrade_runs_the_new_releases_scripts(self, tmp_path: Path):
        """Step 1 then the upgrade, on two releases built here: the upgrade's
        install.sh is the new tag's, and site/ survives the checkout."""
        repo = tmp_path / "upstream"
        script = repo / "packages" / "infrastructure" / "scripts" / "install.sh"
        script.parent.mkdir(parents=True)
        bundles = tmp_path / "bundles"
        bundles.mkdir()

        def git(*args: str, cwd: Path = repo) -> None:
            subprocess.run(  # nosec B603 B607
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                cwd=cwd,
                check=True,
                capture_output=True,
            )

        git("init", "-q")
        for version in ("1.0.0", "1.1.0"):
            script.write_text(f'echo "install.sh {version} $*" >> "$HOME/ran"\n')
            git("add", "-A")
            git("commit", "-qm", version)
            git("tag", f"v{version}")
            staging = tmp_path / f"stage-{version}"
            staging.mkdir()
            git("bundle", "create", str(staging / "fangorn.bundle"), f"v{version}")
            with tarfile.open(
                bundles / f"fangorn-source-{version}.tar.gz", "w:gz"
            ) as tar:
                tar.add(staging / "fangorn.bundle", arcname="fangorn.bundle")

        blocks = re.findall(r"```bash\n(.*?)```", page.PAGE.read_text(), re.S)
        first = next(b for b in blocks if "cat > site/env.sh" in b)
        upgrade = page.PAGE.read_text().split("## Upgrading", 1)[1]
        upgrade = re.search(r"```bash\n(.*?)```", upgrade, re.S).group(1)

        def env_sh(version: str, block: str) -> str:
            block = re.sub(
                r"^export VERSION=\S+", f"export VERSION={version}", block, flags=re.M
            )
            return re.sub(
                r"^export BUNDLES=\S+", f"export BUNDLES={bundles}", block, flags=re.M
            )

        home = tmp_path / "home"
        home.mkdir()
        run = {"HOME": str(home), "PATH": os.environ["PATH"]}
        subprocess.run(  # nosec B603 B607
            ["bash", "-euc", env_sh("1.0.0", first)],
            env=run,
            check=True,
            capture_output=True,
        )
        work = home / "fangorn"
        (work / "site" / "env.sh").write_text(
            env_sh("1.1.0", (work / "site" / "env.sh").read_text())
        )
        (work / "site" / "jwt-secret").write_text("kept")
        subprocess.run(  # nosec B603 B607
            ["bash", "-euc", upgrade],
            cwd=work,
            env=run,
            check=True,
            capture_output=True,
        )
        assert (home / "ran").read_text().startswith("install.sh 1.1.0 acme ")
        assert (work / "site" / "jwt-secret").read_text() == "kept"


class TestMakingChanges:
    def test_the_table_names_each_step_that_reads_a_file(self):
        section = _section(page.PAGE.read_text(), "### Changing a setting")
        table = {
            name: {int(n) for n in re.findall(r"\d+", numbers)}
            for name, numbers in re.findall(
                r"^\| `(site/[^`]+)` \| ([^|]+) \|$", section, re.M
            )
        }
        reads: dict[str, set[int]] = {}
        for number, body in page.steps().items():
            for block in page.blocks(body):
                joined = block.replace("\\\n", " ")
                for name in re.findall(r"(?:-f|--values) (site/\S+\.yaml)", joined):
                    reads.setdefault(name, set()).add(number)
        assert table == reads

    def test_the_in_place_edit_reaches_every_platform_container(
        self, site: Path, tmp_path: Path
    ):
        """The section's `yq -i` example, run on the page's files, adds the
        variable to every container step 10 deploys."""
        section = _section(page.PAGE.read_text(), "### Changing a setting")
        edits = [
            line
            for block in page.blocks(section)
            for line in block.splitlines()
            if line.startswith("yq -i ")
        ]
        assert edits
        edited = tmp_path / "edited"
        shutil.copytree(site / "site", edited / "site")
        for line in edits:
            subprocess.run(shlex.split(line), cwd=edited, check=True)  # nosec B603
        added = {
            e["name"]
            for e in yaml.safe_load((edited / "site" / "global.yaml").read_text())[
                "global"
            ]["extraEnv"]
        } - {
            e["name"]
            for e in yaml.safe_load((site / "site" / "global.yaml").read_text())[
                "global"
            ]["extraEnv"]
        }
        assert added
        (platform,) = [
            w for w in page.commands("helm upgrade --install") if w[3] == "fangorn"
        ]
        lacking = [
            f"{owner}:{container['name']}"
            for owner, spec in pod_specs(_template(platform, edited))
            if owner.startswith("Deployment/")
            for container in spec["containers"]
            if not added <= {e["name"] for e in container.get("env") or []}
        ]
        assert lacking == []

    def test_a_restart_reaches_every_pod_that_holds_aws_credentials(
        self, site: Path, tmp_path: Path
    ):
        """Every workload that mounts the credentials is one the rotation's
        restart reaches, or a Job that reads them on its next run."""
        section = _section(page.PAGE.read_text(), "### Rotating the AWS credentials")
        (block,) = page.blocks(section)
        loop = re.search(
            r'^for ns in (\S+); do\n\s*kubectl rollout restart deployment -n "\$ns"\n',
            block,
            re.M,
        )
        assert loop and loop[1] == "$AWS_NAMESPACES", block
        # The fork's Keycloak is a Keycloak CR: the operator runs its pod, so the
        # rotation deletes the pod rather than restarting a Deployment.
        operator_run = {
            ("Keycloak", ns)
            for ns, label in re.findall(
                r"^kubectl delete pod -n (\S+) -l (\S+)$", block, re.M
            )
            if label == "app=keycloak"
        }
        mlops = tmp_path / "mlops.yaml"
        mlops.write_text(_MLOPS_ON)
        for extra, variables in (
            ((), page.settings()),
            ((mlops,), page.mlops_settings()),
        ):
            restarted = set(variables["AWS_NAMESPACES"].split())
            mounting = []
            for words in page.commands("helm upgrade --install"):
                namespace = words[words.index("-n") + 1]
                docs = _template(words, site, *extra)
                for owner, spec in pod_specs(docs):
                    volumes = {v.get("name") for v in spec.get("volumes") or []}
                    if "aws-config" in volumes:
                        mounting.append(owner)
                        kind = owner.split("/")[0]
                        ns = _namespace(namespace, docs, owner)
                        if kind == "Keycloak":
                            assert (kind, ns) in operator_run, owner
                            continue
                        assert kind in {"Deployment", "Job", "CronJob"}
                        assert ns in restarted, owner
            assert mounting

    def test_the_rebuild_guide_rolls_out_the_images_it_builds(
        self, site: Path, tmp_path: Path
    ):
        """build-from-source.md's case for this page: it rebuilds on the images
        install.sh pushed and pushes to the same repositories, and its tag
        lines, in the file step 10 passes, put exactly those images on the
        pods."""
        guide = _REBUILD_GUIDE.read_text()
        case = _section(guide, "### On a cluster of your own")
        s = page.settings()
        lines = [
            line
            for block in page.blocks(case)
            for line in block.replace("\\\n", " ").splitlines()
        ]
        builds = {}
        for line in lines:
            if line.startswith("make rebuild-from-bundle "):
                words = shlex.split(page.expand(line, s))[2:]
                args = dict(word.split("=", 1) for word in words)
                builds[args["IMAGE"]] = args
        shipped = {
            ref.replace("<registry>", s["REGISTRY"]).replace("<env>", s["ENV_NAME"])
            for ref in re.findall(
                r"^\s*\| `fangorn-[^`]+` \| `([^`]+)` \|$",
                _section(guide, "### The sequence"),
                re.M,
            )
        }
        assert {
            builds["python"]["BASE"],
            builds["ui"]["BASE"],
            builds["ui"]["DEPS"],
        } == shipped
        for args in builds.values():
            assert args["PUSH"] == "1"
            assert args["TAG"].rsplit(":", 1)[0] == args["BASE"].rsplit(":", 1)[0]

        assert "(own-cluster.md#10-install-the-platform)" in case
        (platform,) = [
            w for w in page.commands("helm upgrade --install") if w[3] == "fangorn"
        ]
        assert "helm upgrade --install fangorn " in page.steps()[10]
        rolled = tmp_path / "rolled"
        shutil.copytree(site / "site", rolled / "site")
        for line in lines:
            if line.startswith("yq -i "):
                subprocess.run(shlex.split(line), cwd=rolled, check=True)  # nosec B603
        images = {
            container["image"]
            for _owner, spec in pod_specs(_template(platform, rolled))
            for container in pod_containers(spec)
        }
        for args in builds.values():
            repository = args["TAG"].rsplit(":", 1)[0]
            running = {i for i in images if i.rsplit(":", 1)[0] == repository}
            assert running == {args["TAG"]}, args["IMAGE"]


def _script_render(tmp_path: Path, site: Path) -> tuple[list[str], list]:
    """helm-deploy-gateway.sh (MODE=aws) on an environment made of the page's files."""
    infra = tmp_path / "infra"
    (infra / "config").mkdir(parents=True)
    shutil.copy(_INFRA / "config" / "components.yaml", infra / "config")
    shutil.copy(_INFRA / "operator-versions.env", infra)
    shutil.copytree(_INFRA / "helm" / "gateway", infra / "helm" / "gateway")
    env_dir = infra / "clusters" / "acme"
    env_dir.mkdir(parents=True)
    shutil.copy(site / "site" / "global.yaml", env_dir / "global.yaml")
    (env_dir / "values.yaml").write_text("{}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "helm").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1 $2" == "get values" ]]; then echo "{}"; exit 0; fi\n'
        'if [[ "$1" == "upgrade" ]]; then\n'
        '  printf "%s\\n" "$@" > "$ARGS"\n'
        "  shift 2\n"
        f'  exec "{shutil.which("helm")}" template "$@" > "$RENDER"\n'
        "fi\n"
        "exit 0\n"
    )
    (bindir / "kubectl").write_text("#!/usr/bin/env bash\nexit 0\n")
    (bindir / "aws").write_text("#!/usr/bin/env bash\nexit 1\n")
    for tool in ("helm", "kubectl", "aws"):
        (bindir / tool).chmod(0o755)
    args, render = tmp_path / "args.txt", tmp_path / "render.yaml"
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(_INFRA / "scripts" / "helm-deploy-gateway.sh")],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(tmp_path),
            "KUBECONFIG": "/nonexistent/kubeconfig",
            "MODE": "aws",
            "TARGET": "acme",
            "CLUSTER_SPEC": "acme",
            "FANGORN_INFRA_DIR": str(infra),
            "FANGORN_SKIP_CONFIG": "true",
            "AWS_ACCOUNT": "111122223333",
            "AWS_DEFAULT_REGION": "us-west-2",
            "VALUES_FILE": str(site / "site" / "gateway.values.yaml"),
            "ARGS": str(args),
            "RENDER": str(render),
        },
        timeout=120,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr
    words = args.read_text().splitlines()
    files = [f for flag, f in zip(words, words[1:], strict=False) if flag == "-f"]
    return files, [d for d in yaml.safe_load_all(render.read_text()) if d]


def test_the_page_and_helm_deploy_gateway_layer_and_route_alike(
    tmp_path: Path, site: Path, renders: dict
):
    script_files, script_render = _script_render(tmp_path, site)
    page_words = next(
        w for w in page.commands("helm upgrade --install") if w[3] == "fangorn-gateway"
    )
    page_files = page.files(page_words, site)
    assert (
        [Path(f).name for f in script_files[:3]]
        == [f.name for f in page_files]
        == [
            "components.yaml",
            "global.yaml",
            "gateway.values.yaml",
        ]
    )

    def routing(docs: list) -> list:
        return sorted(
            (d for d in docs if d["kind"] in _ROUTING),
            key=lambda d: (d["kind"], d["metadata"]["name"]),
        )

    assert routing(script_render) == routing(renders["fangorn-gateway"][1])
