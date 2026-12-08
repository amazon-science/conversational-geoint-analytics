"""Deploy-blocking Helm render invariants — one definition, two callers.

Each check asserts a *property*, not a list, so the next instance of a bug class
is caught without anyone remembering to extend an enumeration. Everything is a
pure function over `helm template` output, so the same properties run from both:

    CI          packages/infrastructure/helm/tests/*        (pytest)
    a deploy    scripts/_preflight.sh -> `--env <name>`     (before anything runs)

Rendering is `helm template` only: no `--validate`, no cluster, no network, so it
runs in a disconnected environment. `.tpl` value files are substituted from the
ambient environment (an unset placeholder becomes empty); the values that stay
empty offline are load-balancer annotations, which no property below reads.

Run standalone:
    python packages/infrastructure/helm/render_invariants.py --env review
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess  # nosec B404
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import yaml

HELM_ROOT = Path(__file__).resolve().parent
INFRA_ROOT = HELM_ROOT.parent
PLATFORM_CHART = HELM_ROOT / "fangorn"
GATEWAY_CHART = HELM_ROOT / "gateway"
CLUSTERS_DIR = INFRA_ROOT / "clusters"
# Publishes the gateway's /roots/<server> routes, off by default (gateway values).
DIRECT_ROOTS_ROUTES_ON = {"roots.exposeDirectRoutes": "true"}
COMPONENTS_FILE = INFRA_ROOT / "config" / "components.yaml"
PLATFORM_VALUES_TPL = PLATFORM_CHART / "values.yaml.tpl"
FEATURES_LIB = INFRA_ROOT / "scripts" / "_features-lib.sh"

EXTERNAL_CHART_BACKENDS = frozenset({
    "fangorn-mlflow",
    "grafana-service",
    "tempo",
})

PLATFORM_MANAGED_SECRETS = frozenset({
    "aws-credentials",
})

#: The ConfigMap whose key switches EKS Auto Mode's NetworkPolicy enforcement on.
VPC_CNI_CONFIGMAP = ("kube-system", "amazon-vpc-cni")
NETWORK_POLICY_CONTROLLER_KEY = "enable-network-policy-controller"

#: The overlay file that declares it, applied after the platform's helm upgrade.
NETWORK_POLICY_FILE = "network-policy.yaml"

#: Overlay files `apply-cluster-config.sh` applies before Helm runs.
PRE_HELM_OVERLAY_FILES = ("infrastructure.yaml", "platform.yaml")

#: Overlays whose cluster enforces NetworkPolicy with its own CNI: k3s ships one.
SELF_ENFORCING_OVERLAYS = frozenset({"local"})

#: EKS overlays still rendering policies their cluster does not enforce. Turning
#: enforcement on changes what every selected pod can reach, so each one is a
#: deliberate rollout (docs/deployment/network-policy-enforcement.md); the
#: change that adds an overlay's ConfigMap removes its entry.
ENFORCEMENT_PENDING: frozenset[str] = frozenset()

# Plain `kind: Secret` names accepted as credential creators. A closed
# allowlist, not "any plain Secret", so the invariant still fails a
# hand-committed credential in integ/prod. Empty in the fork: review generates
# the LiteLLM key in-cluster (clusters/review/platform.yaml).
ALLOWED_COMMITTED_SECRETS: frozenset[str] = frozenset()


class RenderError(RuntimeError):
    """`helm template` failed. Carries helm's own stderr."""


def envsubst(template: str, mapping: dict[str, str]) -> str:
    """Bash-style `${VAR}` substitution. Unset variables become empty strings.

    Mirrors what the deploy scripts pipe through GNU `envsubst`, without needing
    it on PATH.
    """
    out = template
    for key, value in mapping.items():
        out = out.replace(f"${{{key}}}", value)
    return re.sub(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", "", out)


# The operator APIs helm/observability renders CRs for: a cluster serves them
# once install-operators.sh has run, and `helm template` needs them spelled out.
OBSERVABILITY_API_VERSIONS = (
    "opentelemetry.io/v1beta1",
    "grafana.integreatly.org/v1beta1",
    "fluentbit.fluent.io/v1alpha2",
)


def render(
    chart: Path,
    values: list[Path | str] | None = None,
    sets: dict[str, str] | None = None,
    *,
    namespace: str = "fangorn-platform",
    release: str = "fangorn",
    timeout: int = 120,
    api_versions: tuple[str, ...] = (),
) -> list[dict]:
    """`helm template` a chart and return its non-empty manifests.

    `namespace` is pinned because `helm template` otherwise takes
    `.Release.Namespace` from the ambient kube context, which makes a render
    machine-dependent. `api_versions` are passed as `--api-versions`, for a
    chart that refuses to render a custom resource no operator serves.
    """
    cmd = ["helm", "template", release, str(chart), "--namespace", namespace]
    for api_version in api_versions:
        cmd += ["--api-versions", api_version]
    for value in values or []:
        cmd += ["-f", str(value)]
    for key, value in (sets or {}).items():
        cmd += ["--set", f"{key}={value}"]
    try:
        result = subprocess.run(  # nosec B603 B607
            cmd, capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError as err:
        raise RenderError(
            "`helm` is not on PATH. The render invariants shell out to "
            "`helm template`; install helm and retry."
        ) from err
    if result.returncode != 0:
        raise RenderError(result.stderr.strip()[-2000:])
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def db_iam_auth() -> bool:
    """Whether the render is in the IAM database-auth topology.

    The deploy reads `DB_IAM_AUTH` from the SSM parameter CDK publishes;
    preflight exports the same name from the resolved deployment config
    (`FANGORN_DB_IAM_AUTH`) before calling this module. Unset means password
    auth — the chart default and what a scaffolded environment starts as.
    """
    return os.environ.get("DB_IAM_AUTH", "false") == "true"


def global_values(spec: str) -> list[Path]:
    """`clusters/<spec>/global.yaml`, the values every chart takes, if it exists."""
    path = CLUSTERS_DIR / spec / "global.yaml"
    return [path] if path.exists() else []


def render_platform(env: str, sets: dict[str, str] | None = None) -> list[dict]:
    """Render the platform chart exactly as `helm-deploy-fangorn.sh` composes it.

    values.yaml.tpl (envsubst) -> config/components.yaml -> clusters/<env>/global.yaml
    -> clusters/<env>/values.yaml. Without the full composition the MCP servers
    gated on components.yaml never render and every property below passes
    vacuously.
    """
    overlay = CLUSTERS_DIR / env / "values.yaml"
    if not overlay.exists():
        raise FileNotFoundError(f"no cluster overlay at {overlay}")
    mapping = {"TARGET": env, **dict(os.environ)}
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
        handle.write(envsubst(PLATFORM_VALUES_TPL.read_text(), mapping))
        tpl_path = handle.name
    try:
        return render(
            PLATFORM_CHART,
            [tpl_path, COMPONENTS_FILE, *global_values(env), overlay],
            sets,
        )
    finally:
        Path(tpl_path).unlink(missing_ok=True)


def gateway_values_file(spec: str) -> Path:
    """The gateway values file `helm-deploy-gateway.sh` auto-resolves for `spec`.

    Models the script's auto-resolution — static file, then `.tpl` — and its same
    absence of a fallback to another environment's file. The script's explicit
    `VALUES_FILE` override (its first branch) is a deploy-time input, not part of
    this resolution.
    """
    static = GATEWAY_CHART / f"values-{spec}.yaml"
    if static.exists():
        return static
    tpl = GATEWAY_CHART / f"values-{spec}.yaml.tpl"
    if tpl.exists():
        return tpl
    raise FileNotFoundError(
        f"no gateway values file for '{spec}': expected "
        f"helm/gateway/values-{spec}.yaml or values-{spec}.yaml.tpl"
    )


def features_block(values_file: Path) -> str:
    """A cluster values file's top-level `features:` block, as the deploy reads it.

    Shells out to `scripts/_features-lib.sh::features_block`, the one parse the
    deploy scripts use. A second implementation here could agree with the chart
    while disagreeing with what actually ships.
    """
    try:
        result = subprocess.run(  # nosec B603 B607
            [
                "bash",
                "-c",
                f'source "{FEATURES_LIB}"; features_block "$1"',
                "features_block",
                str(values_file),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError as err:
        raise RenderError(
            "`bash` is not on PATH. The deployment profile is read with "
            "scripts/_features-lib.sh so the render cannot disagree with the "
            "deploy; install bash and retry."
        ) from err
    if result.returncode != 0:
        raise RenderError(f"_features-lib.sh failed: {result.stderr.strip()}")
    return result.stdout


def render_gateway(spec: str, sets: dict[str, str] | None = None) -> list[dict]:
    """Render the gateway chart as `helm-deploy-gateway.sh` composes it.

    config/components.yaml -> clusters/<spec>/global.yaml ->
    values-<spec>.yaml{,.tpl} -> the `features` block of clusters/<spec>/values.yaml.
    The profile goes LAST because which heavy subsystems an environment runs is
    platform-wide, so one source decides it for both charts. A `.tpl` is
    substituted from the ambient environment; its placeholders are SSM-derived
    load-balancer annotations, which no property here reads.
    """
    values_file = gateway_values_file(spec)
    temporary: list[str] = []
    if values_file.suffix == ".tpl":
        mapping = {"TARGET": spec, **dict(os.environ)}
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
            handle.write(envsubst(values_file.read_text(), mapping))
            temporary.append(handle.name)
        values_file = Path(temporary[-1])
    values: list[Path | str] = [
        GATEWAY_CHART / "values.yaml",
        COMPONENTS_FILE,
        *global_values(spec),
        values_file,
    ]
    profile = features_block(CLUSTERS_DIR / spec / "values.yaml")
    if profile.strip():
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
            handle.write(profile)
            temporary.append(handle.name)
        values.append(temporary[-1])
    try:
        return render(
            GATEWAY_CHART,
            values,
            sets,
            namespace="fangorn-gateway",
            release="fangorn-gateway",
        )
    finally:
        for path in temporary:
            Path(path).unlink(missing_ok=True)


def images(docs: list[dict]) -> set[str]:
    """Every container image in a render, including CR specs' (e.g. EnvoyProxy).

    Walks every `image:` key rather than only PodSpec containers, so an image
    under a CRD spec (the gateway data plane) is covered like any other. Also
    takes the value of every `*_IMAGE` env var: the images roots-mlops-training starts
    training Jobs and predictors from, which no pod spec names. And the custom
    resources that name their operand under another key: a CloudNativePG
    Cluster's `imageName`, and a Grafana CR's `spec.version` when it is a full
    image reference rather than a bare version.
    """
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            name, value = node.get("name"), node.get("value")
            if isinstance(name, str) and name.endswith("_IMAGE") and value:
                found.add(str(value))
            for key, value in node.items():
                if key in ("image", "imageName") and isinstance(value, str) and value:
                    found.add(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(docs)
    for doc in docs:
        if isinstance(doc, dict) and doc.get("kind") == "Grafana":
            version = (doc.get("spec") or {}).get("version")
            if isinstance(version, str) and "/" in version:
                found.add(version)
    return found


def pod_specs(docs: list[dict]) -> Iterator[tuple[str, dict]]:
    """Every pod spec in a render, as (`<kind>/<name>`, spec): any mapping with a
    `containers` list, so a new workload is found without being named."""

    def walk(node: object, owner: str) -> Iterator[tuple[str, dict]]:
        if isinstance(node, dict):
            if isinstance(node.get("containers"), list):
                yield owner, node
            for value in node.values():
                yield from walk(value, owner)
        elif isinstance(node, list):
            for item in node:
                yield from walk(item, owner)

    for doc in docs:
        yield from walk(
            doc, f"{doc.get('kind', '?')}/{doc.get('metadata', {}).get('name', '?')}"
        )


def pod_containers(spec: dict) -> list[dict]:
    """A pod spec's init containers, then its containers."""
    return [*(spec.get("initContainers") or []), *spec["containers"]]


def repeated_env_names(docs: list[dict]) -> list[str]:
    """`<kind>/<name>:<container>: <env name>` for each name a container lists twice.

    The pod keeps the last entry, and the next `helm upgrade` whose render lists
    the name once makes the strategic-merge patch delete it, so the container
    restarts without it.
    """
    repeated = []
    for owner, spec in pod_specs(docs):
        for container in pod_containers(spec):
            counts = Counter(entry.get("name") for entry in container.get("env") or [])
            repeated.extend(
                f"{owner}:{container.get('name')}: {name}"
                for name, count in sorted(counts.items())
                if count > 1
            )
    return repeated


def images_outside_registry(docs: list[dict], registry: str) -> list[str]:
    """Images that would be pulled from somewhere other than `registry`.

    With a private registry configured, an image resolving anywhere else cannot
    be pulled at all in an environment with no public egress.
    """
    return sorted(image for image in images(docs) if not image.startswith(registry))


def dangling_route_backends(
    gateway_docs: list[dict],
    platform_docs: list[dict],
    external: frozenset[str] = EXTERNAL_CHART_BACKENDS,
) -> list[tuple[str, str]]:
    """(route, backend) pairs whose backend Service the platform chart never creates.

    The gateway and platform charts are fed separate values files. When they
    disagree about which servers exist, the gateway routes to Services that were
    never created and every request 500s — while the load balancer and its target
    group both report healthy, so nothing looks wrong.

    Do NOT skip a backend for "has an explicit namespace": every roots route sets
    one, so that check silently disables this property. And the Services render
    as `fangorn-<server-name>`, not `fangorn-roots-*`, so a prefix match misses
    them too.
    """
    services = {
        doc["metadata"]["name"] for doc in platform_docs if doc.get("kind") == "Service"
    }
    dangling: list[tuple[str, str]] = []
    for doc in gateway_docs:
        if doc.get("kind") != "HTTPRoute":
            continue
        for rule in doc.get("spec", {}).get("rules", []):
            for backend in rule.get("backendRefs", []):
                name = backend.get("name")
                if not name or name in services or name in external:
                    continue
                dangling.append((doc["metadata"]["name"], name))
    return dangling


@dataclass(frozen=True)
class SecretRef:
    """One place a rendered manifest requires a Secret to already exist."""

    name: str
    kind: str
    owner: str
    field: str
    optional: bool

    def __str__(self) -> str:
        shown = self.name or "<empty>"
        return f"{shown} ({self.kind}/{self.owner} {self.field})"


def secret_references(docs: list[dict]) -> list[SecretRef]:
    """Every Secret a render consumes by name.

    Covers `secretKeyRef`, `envFrom[].secretRef`, `volumes[].secret.secretName`,
    `imagePullSecrets`, the Spark CRD's `envSecretKeyRefs`, and Gateway API
    `certificateRefs` — i.e. it walks the shapes rather than the templates, so a
    new consumer of an existing shape is covered for free.

    A projected `serviceAccountToken` volume is NOT a Secret reference: the token
    is minted by the kubelet. Nothing here matches it.

    `imagePullSecrets` are recorded as optional: registry credentials are created
    out of band, so the render cannot say whether they exist. A pod whose pull
    secret is missing is still created, and sits in ImagePullBackOff.
    """
    refs: list[SecretRef] = []

    def add(name: object, owner: str, kind: str, field: str, optional: object) -> None:
        refs.append(
            SecretRef(
                name=name if isinstance(name, str) else "",
                kind=kind,
                owner=owner,
                field=field,
                optional=bool(optional),
            )
        )

    def walk(node: object, owner: str, kind: str) -> None:
        if isinstance(node, dict):
            secret_key_ref = node.get("secretKeyRef")
            if isinstance(secret_key_ref, dict):
                add(
                    secret_key_ref.get("name"),
                    owner,
                    kind,
                    "secretKeyRef",
                    secret_key_ref.get("optional"),
                )
            secret_ref = node.get("secretRef")
            if isinstance(secret_ref, dict):
                add(
                    secret_ref.get("name"),
                    owner,
                    kind,
                    "envFrom.secretRef",
                    secret_ref.get("optional"),
                )
            secret_volume = node.get("secret")
            if isinstance(secret_volume, dict) and "secretName" in secret_volume:
                add(
                    secret_volume.get("secretName"),
                    owner,
                    kind,
                    "volume.secret",
                    secret_volume.get("optional"),
                )
            for pull in node.get("imagePullSecrets") or []:
                if isinstance(pull, dict):
                    add(pull.get("name"), owner, kind, "imagePullSecrets", True)
            for spark_ref in (node.get("envSecretKeyRefs") or {}).values():
                if isinstance(spark_ref, dict):
                    add(
                        spark_ref.get("name"),
                        owner,
                        kind,
                        "envSecretKeyRefs",
                        False,
                    )
            for cert in node.get("certificateRefs") or []:
                if isinstance(cert, dict) and cert.get("kind", "Secret") == "Secret":
                    add(cert.get("name"), owner, kind, "certificateRefs", False)
            for value in node.values():
                walk(value, owner, kind)
        elif isinstance(node, list):
            for item in node:
                walk(item, owner, kind)

    for doc in docs:
        walk(
            doc,
            doc.get("metadata", {}).get("name", "?"),
            doc.get("kind", "?"),
        )
    return refs


def unnamed_secret_references(docs: list[dict]) -> list[SecretRef]:
    """Required references that rendered with an EMPTY name.

    A subsystem switched on without supplying its secret name renders
    `secretKeyRef.name:` blank. The API server accepts the manifest and every pod
    referencing it sits in CreateContainerConfigError forever, while the deploy
    reports success.
    """
    return [ref for ref in secret_references(docs) if not ref.optional and not ref.name]


def external_secret_targets(manifests: list[dict]) -> set[str]:
    """The Secret names ExternalSecrets will create.

    Reads `spec.target.name` and only falls back to `metadata.name` when it is
    absent: the proxy-topology ExternalSecrets deliberately differ from their own
    metadata name (a `-eso` suffix), so keying on `metadata.name` would report
    every one of them as uncreated.
    """
    targets: set[str] = set()
    for doc in manifests:
        if doc.get("kind") != "ExternalSecret":
            continue
        spec_target = doc.get("spec", {}).get("target", {}) or {}
        targets.add(spec_target.get("name") or doc.get("metadata", {}).get("name", ""))
    return {name for name in targets if name}


def plain_secret_names(manifests: list[dict]) -> set[str]:
    """Allowlisted plain `kind: Secret` names (not ExternalSecrets).

    Only ``ALLOWED_COMMITTED_SECRETS`` names count, so a hand-committed
    credential still fails the invariant.
    """
    return {
        doc["metadata"]["name"]
        for doc in manifests
        if doc.get("kind") == "Secret"
        and doc.get("metadata", {}).get("name") in ALLOWED_COMMITTED_SECRETS
    }


def cluster_external_secret_targets(
    env: str, *, proxy_enabled: bool, iam_auth: bool = False
) -> set[str]:
    """ExternalSecret AND plain Secret names from `clusters/<env>/`, as the
    deploy applies them.

    These are raw manifests applied by `apply-cluster-config.sh`, not chart
    templates, so no chart render can see them — and the credential files are
    gated: the master credential (`platform-password-secrets.yaml`) is applied
    only under password auth, the per-service proxy secrets only in the RDS-Proxy
    topology AND under password auth. Both gates are parameters here rather than
    assumed, mirroring `password_secrets_present` / `proxy_secrets_present`.
    `platform-test-seed-secrets.yaml` is applied whenever an overlay ships it
    (`test_seed_secrets_present`), so it needs no parameter.

    Also collects allowlisted plain `kind: Secret` names (see
    ``ALLOWED_COMMITTED_SECRETS``), a valid creator alongside ExternalSecrets.
    """
    files = [
        CLUSTERS_DIR / env / "platform.yaml",
        CLUSTERS_DIR / env / "platform-test-seed-secrets.yaml",
    ]
    if not iam_auth:
        files.append(CLUSTERS_DIR / env / "platform-password-secrets.yaml")
    if proxy_enabled and not iam_auth:
        files.append(CLUSTERS_DIR / env / "platform-proxy-secrets.yaml")
    targets: set[str] = set()
    for path in files:
        if not path.exists():
            continue
        rendered = envsubst(path.read_text(), {"TARGET": env, **dict(os.environ)})
        docs = [doc for doc in yaml.safe_load_all(rendered) if doc]
        targets |= external_secret_targets(docs)
        targets |= plain_secret_names(docs)
    return targets


def job_created_secret_names(docs: list[dict], candidates: set[str]) -> set[str]:
    """Candidate names a rendered Job's own script creates with `kubectl`.

    The db-init Job is a real creator, but the names only ever appear inside its
    `command:`/`args:` shell body, so no structural walk can see them. Matching
    the render's script text keeps the fact derived from the render instead of a
    hand-maintained list that drifts.

    Scoped per Job, and matched on whole names: a Job credits a name only when its
    OWN body runs `kubectl create secret`, so a create in one Job cannot vouch for
    a name another Job merely references; and the name must appear as a whole token
    (not a substring), so `warden-db` is not credited by a body that only mentions
    `warden-db-credentials`.
    """

    def script_of(doc: dict) -> str:
        bodies: list[str] = []

        def collect(node: object) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in {"command", "args"} and isinstance(value, list):
                        bodies.extend(item for item in value if isinstance(item, str))
                    else:
                        collect(value)
            elif isinstance(node, list):
                for item in node:
                    collect(item)

        collect(doc)
        return "\n".join(bodies)

    created: set[str] = set()
    for doc in docs:
        if doc.get("kind") not in {"Job", "CronJob"}:
            continue
        script = script_of(doc)
        if "kubectl create secret" not in script:
            continue
        for name in candidates:
            if name and re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", script):
                created.add(name)
    return created


def unsatisfied_secret_references(
    docs: list[dict], created: set[str]
) -> list[SecretRef]:
    """Required references naming a Secret nothing in this deploy will create.

    `created` is the union of every creator the caller can account for — rendered
    Secrets, ExternalSecret targets, names a Job's script creates, platform-managed
    names, and names the operator declared out of band in the deployment config.
    Anything outside it is a Secret that will never exist.
    """
    return [
        ref
        for ref in secret_references(docs)
        if not ref.optional and ref.name and ref.name not in created
    ]


def network_policies(docs: list[dict]) -> list[str]:
    """The names of the NetworkPolicies a render produces."""
    return sorted(
        doc["metadata"]["name"] for doc in docs if doc.get("kind") == "NetworkPolicy"
    )


def network_policy_enforced(env: str) -> bool:
    """Whether `clusters/<env>/network-policy.yaml` turns NetworkPolicy on.

    EKS Auto Mode stores NetworkPolicy objects and enforces none of them until
    the `amazon-vpc-cni` ConfigMap in `kube-system` sets
    `enable-network-policy-controller: "true"`. `helm-deploy-fangorn.sh`
    applies that file after a successful `helm upgrade`, so enforcement starts
    against the policies the deploy just rendered.
    """
    data = _controller_configmap_data(CLUSTERS_DIR / env / NETWORK_POLICY_FILE)
    return str((data or {}).get(NETWORK_POLICY_CONTROLLER_KEY, "")).lower() == "true"


def pre_helm_enforcement_files(env: str) -> list[str]:
    """The overlay files applied before Helm that declare the controller.

    `apply-cluster-config.sh` applies these before `helm upgrade`, so a
    controller ConfigMap in one of them would enforce the previous release's
    policies until Helm rewrites them.
    """
    return [
        name
        for name in PRE_HELM_OVERLAY_FILES
        if _controller_configmap_data(CLUSTERS_DIR / env / name) is not None
    ]


def _controller_configmap_data(path: Path) -> dict | None:
    """The `data` of the VPC CNI ConfigMap in `path`, or None if it has none."""
    if not path.exists():
        return None
    env = path.parent.name
    rendered = envsubst(path.read_text(), {"TARGET": env, **dict(os.environ)})
    for doc in yaml.safe_load_all(rendered):
        if not doc or doc.get("kind") != "ConfigMap":
            continue
        meta = doc.get("metadata", {})
        if (meta.get("namespace"), meta.get("name")) == VPC_CNI_CONFIGMAP:
            return doc.get("data") or {}
    return None


def envoy_service(gateway_docs: list[dict]) -> dict:
    """The EnvoyProxy CR's `envoyService` block — the edge Service's shape."""
    for doc in gateway_docs:
        if doc.get("kind") != "EnvoyProxy":
            continue
        provider = doc.get("spec", {}).get("provider", {})
        return provider.get("kubernetes", {}).get("envoyService", {}) or {}
    return {}


def effective_source_ranges(gateway_docs: list[dict]) -> list[str]:
    """`spec.loadBalancerSourceRanges` as it would reach the cluster."""
    return list(envoy_service(gateway_docs).get("loadBalancerSourceRanges") or [])


def _ok(message: str) -> None:
    print(f"  ✓ {message}", flush=True)


def _fail(message: str, *remediation: str) -> None:
    sys.stdout.flush()
    print(f"  ✗ {message}", file=sys.stderr, flush=True)
    for line in remediation:
        print(f"    {line}", file=sys.stderr, flush=True)


def _warn(message: str) -> None:
    sys.stdout.flush()
    print(f"  ⚠ {message}", file=sys.stderr, flush=True)


def _deploy_image_sets(env: str) -> dict[str, str]:
    """The image `--set` values `helm-deploy-fangorn.sh` re-sets registry-qualified.

    The platform chart leaves `global.imageRegistry` empty and the per-env repos
    bare (`fangorn-<env>-python`); the deploy script supplies the registry prefix
    at `helm upgrade` time. A render WITHOUT them resolves every image to a public
    or bare name, so the private-registry property below would fail on every
    scaffolded environment during a real bootstrap — the one composition wired into
    the blocking gate being the one missing the image values. Apply the same prefix
    the deploy will. Empty when no registry is configured (nothing to qualify).
    """
    registry = os.environ.get("ECR_REGISTRY", "")
    if not registry:
        return {}
    prefix = f"{registry}/fangorn-{os.environ.get('TARGET') or env}"
    return {
        "global.imageRegistry": prefix,
        "global.pythonRepository": f"{prefix}-python",
        "global.predictorRepository": f"{prefix}-predictor",
        "global.uiRepository": f"{prefix}-ui",
    }


def check_environment(env: str, spec: str | None = None) -> int:
    """Render `env`'s charts and assert the deploy-blocking properties.

    Returns 0 when every property holds. Emits the framework's `  ✓ / ✗ / ⚠`
    lines so the output is indistinguishable from a native `_preflight.sh` check.
    """
    spec = spec or env
    failed = 0

    try:
        gateway_docs = render_gateway(spec)
    except FileNotFoundError as err:
        _fail(
            f"gateway values file missing for '{spec}'",
            str(err),
            "There is no fallback to another environment's file: it would give this",
            "environment that one's routes and edge network ACL.",
            f"Create one: cp helm/gateway/values-template.yaml helm/gateway/values-{spec}.yaml",
        )
        return 1
    except RenderError as err:
        _fail(f"gateway chart does not render for '{spec}'", *str(err).splitlines())
        return 1

    try:
        platform_docs = render_platform(env, _deploy_image_sets(env))
    except FileNotFoundError as err:
        _fail(f"cluster overlay missing for '{env}'", str(err))
        return 1
    except RenderError as err:
        _fail(f"platform chart does not render for '{env}'", *str(err).splitlines())
        return 1

    _ok(
        f"charts render offline ({len(platform_docs)} platform + "
        f"{len(gateway_docs)} gateway manifests)"
    )

    # Checked with the direct roots routes on: off, the deploy publishes none and
    # the check would pass a values file whose server lists the platform never
    # deploys — until someone sets roots.exposeDirectRoutes on that cluster.
    dangling = dangling_route_backends(
        render_gateway(spec, DIRECT_ROOTS_ROUTES_ON), platform_docs
    )
    if dangling:
        _fail(
            f"{len(dangling)} HTTPRoute(s) point at Services this deploy never creates",
            *(f"{route} -> {backend}" for route, backend in dangling),
            "Each returns 500 while the load balancer and target group report healthy.",
            f"Drop the server from helm/gateway/values-{spec}.yaml, or add it to",
            f"clusters/{env}/values.yaml so the Service exists.",
        )
        failed = 1
    else:
        _ok("every HTTPRoute has a Service behind it")

    registry = os.environ.get("ECR_REGISTRY", "")
    if registry:
        escaped = images_outside_registry(platform_docs + gateway_docs, registry)
        if escaped:
            _fail(
                f"{len(escaped)} image(s) resolve outside {registry}",
                *escaped,
                "An environment with no public egress cannot pull them.",
                "Mirror them and set global.imageRegistry / envoyProxy.image.",
            )
            failed = 1
        else:
            _ok(f"every image resolves to {registry}")
    else:
        _warn("ECR_REGISTRY unset — skipped the private-registry image check")

    docs = platform_docs + gateway_docs
    repeated = repeated_env_names(docs)
    if repeated:
        _fail(
            f"{len(repeated)} env name(s) repeated within a container",
            *repeated,
            "The next helm upgrade deletes each one from the running container.",
            "Set each name once: drop it from the values that repeat a name the",
            "chart renders.",
        )
        failed = 1
    else:
        _ok("no container lists an env name twice")

    unnamed = unnamed_secret_references(docs)
    if unnamed:
        _fail(
            f"{len(unnamed)} required Secret reference(s) rendered with no name",
            *(str(ref) for ref in unnamed),
            "The pods stay in CreateContainerConfigError while the deploy reports success.",
            "Set the secretName for the subsystem you enabled.",
        )
        failed = 1
    else:
        _ok("every required Secret reference has a name")

    created = _collect_created_secrets(env, docs)
    unsatisfied = unsatisfied_secret_references(docs, created)
    if unsatisfied:
        _fail(
            f"{len(unsatisfied)} Secret(s) are referenced but nothing creates them",
            *(str(ref) for ref in unsatisfied),
            "No chart renders them, no ExternalSecret targets them, and no job creates them.",
            f"Add an ExternalSecret to clusters/{env}/platform.yaml, or create the",
            "Secret out of band and name it in the deployment config.",
        )
        failed = 1
    else:
        _ok(f"every required Secret has a creator ({len(created)} accounted for)")

    failed |= _check_network_policy_enforcement(env, docs)

    service = envoy_service(gateway_docs)
    service_type = service.get("type", "")
    if service_type != "LoadBalancer":
        _fail(
            f"the Envoy service is type {service_type or '<unset>'}, not LoadBalancer",
            "Nothing outside the cluster can reach this environment.",
            f"Set envoyService.type: LoadBalancer in helm/gateway/values-{spec}.yaml.",
        )
        failed = 1
    else:
        _ok("the Envoy service is a LoadBalancer")

    return failed


def _check_network_policy_enforcement(env: str, docs: list[dict]) -> int:
    """Fail an EKS overlay whose rendered NetworkPolicies nothing enforces.

    Each policy reads as a boundary (the chat worker refused every inbound
    connection, an InferenceService reachable only from the platform) while
    the cluster lets every packet through.
    """
    early = pre_helm_enforcement_files(env)
    if early:
        _fail(
            f"clusters/{env}/{', '.join(early)} switches NetworkPolicy enforcement on",
            "That file is applied before helm upgrade, so the controller would",
            "enforce the previous release's policies. Declare the ConfigMap in",
            f"clusters/{env}/{NETWORK_POLICY_FILE}, which the deploy applies after Helm.",
        )
        return 1
    policies = network_policies(docs)
    if not policies or env in SELF_ENFORCING_OVERLAYS:
        return 0
    if network_policy_enforced(env):
        _ok(f"the cluster enforces the {len(policies)} NetworkPolicies rendered")
        return 0
    if env in ENFORCEMENT_PENDING:
        _warn(
            f"{len(policies)} NetworkPolicies render for '{env}' and its cluster "
            "enforces none of them (rollout pending)"
        )
        return 0
    namespace, name = VPC_CNI_CONFIGMAP
    _fail(
        f"{len(policies)} NetworkPolicies render for '{env}' and its cluster "
        "enforces none of them",
        "EKS Auto Mode enforces NetworkPolicy only when the VPC CNI's controller",
        f"is on. Add to clusters/{env}/{NETWORK_POLICY_FILE} a ConfigMap {name} in",
        f'{namespace} with data {NETWORK_POLICY_CONTROLLER_KEY}: "true".',
    )
    return 1


def _collect_created_secrets(env: str, docs: list[dict]) -> set[str]:
    """Every Secret name this deploy can account for a creator of."""
    consumed = {ref.name for ref in secret_references(docs) if ref.name}
    proxy_enabled = os.environ.get("FANGORN_DB_PROXY_ENABLED", "true") != "false"
    rendered = {doc["metadata"]["name"] for doc in docs if doc.get("kind") == "Secret"}
    created = (
        rendered
        | cluster_external_secret_targets(
            env, proxy_enabled=proxy_enabled, iam_auth=db_iam_auth()
        )
        | job_created_secret_names(docs, consumed)
        | set(PLATFORM_MANAGED_SECRETS)
    )
    declared = os.environ.get("FANGORN_CA_BUNDLE_SECRET", "")
    if declared:
        created.add(declared)
    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Assert Helm render invariants for an environment, offline."
    )
    parser.add_argument(
        "--env", required=True, help="environment name (clusters/<env>/)"
    )
    parser.add_argument(
        "--spec",
        default=None,
        help="config spec supplying the gateway values file (default: --env)",
    )
    args = parser.parse_args(argv)
    return check_environment(args.env, args.spec)


if __name__ == "__main__":
    sys.exit(main())
