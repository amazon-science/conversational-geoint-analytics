#!/usr/bin/env python3
"""Re-derive downstream version references after a Renovate bump.

Renovate bumps the source-of-truth values; this script propagates the
derived references into every file that consumes them. Runs as a
`postUpgradeTasks` step so all changes land in the *same* MR.

Derived values, by class:

1. Dockerfile companions (Flink/Spark):
    ICEBERG_FLINK_MINOR   — Flink major.minor (e.g. Flink 2.1.x → "2.1")
    ICEBERG_SPARK_MINOR   — Spark major.minor (e.g. Spark 4.0.2 → "4.0")
    SCALA_VERSION         — Scala major.minor baked into the Spark image

2. Observability chart image tags:
    packages/infrastructure/helm/observability/values.yaml
    The `image.tag` lines must match operator-versions.env. When Renovate
    bumps GRAFANA_IMAGE_VERSION=13.0.4 in that env file, grafana's
    `tag: "13.0.1"` needs updating so the deploy pulls the new image.

3. Fangorn chart third-party image tags:
    packages/infrastructure/helm/fangorn/values.yaml
    `dbInit.{kubectlTag,postgresTag,dbmateTag}`, `litellm.image.tag` and
    `ollama.image.tag` must match KUBECTL_VERSION / POSTGRES_VERSION /
    DBMATE_VERSION / LITELLM_IMAGE_VERSION / OLLAMA_IMAGE_VERSION, as ship tags
    for the rebuilt images.
    helm-deploy-fangorn.sh --sets them on every scripted deploy (the ship tags
    on AWS, the upstream tags on a local k3s), but the chart has to render from
    its own values too (helm/tests, the deploy preflight, a direct helm
    install), and those renders read the defaults — a stale default runs a
    different migration binary than lint:migrations validated against.

4. Operator images the chart ships (OpenTelemetry, CloudNativePG, Fluent):
    packages/infrastructure/operator-versions.env
    The appVersion (and Fluent's default fluentbit.image.tag), read from the
    chart release with `helm show` (why: packages/infrastructure/AGENTS.md,
    "Chart-derived operator images"). The comment above each derived pin
    records the chart release it was read from and the value read: the
    network is touched only when that record and the chart pin disagree, a
    pin edited by hand is restored from the record, and `--check` reports
    either disagreement offline.
    The Envoy proxy image (ENVOY_PROXY_IMAGE_VERSION) is derived the same way
    from the gateway-helm release, but gateway-helm leaves the proxy image
    empty, so it is read from the Envoy Gateway source at that tag: the
    binary's `DefaultEnvoyProxyImage`, the proxy the release runs.

5. Gateway chart image tag:
    packages/infrastructure/helm/gateway/values.yaml
    `envoyProxy.tag` must match ENVOY_PROXY_IMAGE_VERSION, the tag install.sh
    pushes, for a proxy image derived from global.imageRegistry.

6. Operand images of the fork's custom resources:
    packages/infrastructure/helm/auth/values.yaml and
    packages/infrastructure/helm/fangorn-data/values.yaml
    The Keycloak CR's `keycloak.image.tag` (KEYCLOAK_VERSION, as the ship tag of
    Fangorn's Keycloak rebuild), each CNPG Cluster's `postgresql.image.tag`
    (CNPG_POSTGRES_IMAGE_VERSION) and the ValkeyCluster's `valkey.imageTag`
    (VALKEY_VERSION). helm-deploy-auth.sh and helm-deploy-data.sh set the full
    references on a scripted deploy; a direct `helm install` from a bundle
    derives them from global.imageRegistry and these tags, so a stale one pulls
    an image install.sh never pushed.

7. Predictor image Python pins:
    packages/infrastructure/docker/predictor/requirements.txt
    Every ``name==version`` pin must be the version uv.lock resolves: the
    training Job pickles with the locked versions and the predictor image
    unpickles with the pinned ones
    (packages/roots/mlops/tests/predictor/test_image_pins.py guards it). A lock refresh or a pyproject bump moves uv.lock, so the
    pins are rewritten from it. Needs Python 3.11+ (tomllib); on an older
    interpreter this class is skipped with a warning.

For an image Fangorn rebuilds (docker/third-party/<name>/), the chart default
is its ship tag, `<upstream tag>-fangorn.<hash of the build inputs>`, the tag
it is in a registry under (image_ship_tag in scripts/_manifest-lib.sh). So a
Dockerfile edit, or a SECURITY_PATCH_EPOCH bump, needs this script run too.

Operator *chart* versions need no sync step: operator-charts.manifest
references ${VARS} from operator-versions.env directly and _manifest-lib.sh
resolves them at deploy time, so a bump propagates on its own.

Run location: repo root (Renovate's cwd inside the MR working tree).

Usage:
    python3 packages/infrastructure/scripts/sync-derived-versions.py
    python3 packages/infrastructure/scripts/sync-derived-versions.py --check   # non-zero if a rewrite is needed
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess  # nosec B404
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(".")
FLINK_DOCKERFILE = Path("packages/infrastructure/docker/flink/Dockerfile")
SPARK_DOCKERFILE = Path("packages/infrastructure/docker/spark/Dockerfile")
OPERATOR_VERSIONS_ENV = Path("packages/infrastructure/operator-versions.env")
MANIFEST_LIB = Path("packages/infrastructure/scripts/_manifest-lib.sh")
OBSERVABILITY_VALUES = Path("packages/infrastructure/helm/observability/values.yaml")
FANGORN_VALUES = Path("packages/infrastructure/helm/fangorn/values.yaml")
OPERATOR_CHARTS_MANIFEST = Path("packages/infrastructure/operator-charts.manifest")
GATEWAY_VALUES = Path("packages/infrastructure/helm/gateway/values.yaml")
AUTH_VALUES = Path("packages/infrastructure/helm/auth/values.yaml")
DATA_VALUES = Path("packages/infrastructure/helm/fangorn-data/values.yaml")
UV_LOCK = Path("uv.lock")
PREDICTOR_REQUIREMENTS = Path(
    "packages/infrastructure/docker/predictor/requirements.txt"
)

# Spark -> Scala mapping. The Spark team picks *one* Scala build per Spark
# minor — the published image tag is `apache/spark:<spark>-scala<scala>-…`.
# When Spark announces support for a new Scala minor, extend this table.
SPARK_TO_SCALA = {
    "3.5": "2.13",
    "4.0": "2.13",
    "4.1": "2.13",
    "4.2": "2.13",
}

# env-var name in operator-versions.env -> (values.yaml yq-style dotted path, strip_v)
# strip_v=True removes a leading "v" from the env value (e.g. "v0.48.0" -> "0.48.0").
# The first dotted component is the top-level section; the last is the key
# rewritten under it.
OPERATOR_ENV_TO_VALUES_YAML: dict[str, tuple[str, bool]] = {
    "OTEL_COLLECTOR_IMAGE_VERSION": ("otelCollector.image.tag", False),
    "GRAFANA_TEMPO_IMAGE_VERSION": ("tempo.image.tag", False),
    "GRAFANA_IMAGE_VERSION": ("grafana.image.tag", False),
    "ADOT_COLLECTOR_IMAGE_VERSION": ("adotCollector.image.tag", False),
    # The FluentBit CR's image (itself derived from the fluent-operator chart).
    "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION": ("fluentBit.image.tag", False),
}

# Same shape, for the fangorn chart's db-init job. Mirrors the three --set
# overrides in helm-deploy-fangorn.sh, so a scripted deploy and a standalone
# render agree.
FANGORN_ENV_TO_VALUES_YAML: dict[str, tuple[str, bool]] = {
    "KUBECTL_VERSION": ("dbInit.kubectlTag", False),
    "POSTGRES_VERSION": ("dbInit.postgresTag", False),
    "DBMATE_VERSION": ("dbInit.dbmateTag", False),
    "LITELLM_IMAGE_VERSION": ("litellm.image.tag", False),
    "OLLAMA_IMAGE_VERSION": ("ollama.image.tag", False),
}

# The dev-infrastructure chart's PostgreSQL and Valkey. `make dev-infra` --sets
# the upstream tags for a local k3s; a cluster with a registry (own-cluster.md)
# installs it with these defaults, which must be the tags install.sh pushes.
FANGORN_DEV_ENV_TO_VALUES_YAML: dict[str, tuple[str, bool]] = {
    "POSTGRES_VERSION": ("postgresql.image.tag", False),
    "VALKEY_VERSION": ("valkey.image.tag", False),
}

GATEWAY_ENV_TO_VALUES_YAML: dict[str, tuple[str, bool]] = {
    "ENVOY_PROXY_IMAGE_VERSION": ("envoyProxy.tag", False),
}

AUTH_ENV_TO_VALUES_YAML: dict[str, tuple[str, bool]] = {
    "KEYCLOAK_VERSION": ("keycloak.image.tag", False),
    "CNPG_POSTGRES_IMAGE_VERSION": ("postgresql.image.tag", False),
}

DATA_ENV_TO_VALUES_YAML: dict[str, tuple[str, bool]] = {
    "CNPG_POSTGRES_IMAGE_VERSION": ("postgresql.image.tag", False),
    "VALKEY_VERSION": ("valkey.imageTag", False),
}

# The env vars above that tag an image Fangorn rebuilds, by its
# operator-images.manifest name: their charts default to the image's ship tag.
REBUILT_IMAGE_FOR_ENV: dict[str, str] = {
    "GRAFANA_TEMPO_IMAGE_VERSION": "grafana-tempo",
    "GRAFANA_IMAGE_VERSION": "grafana",
    "KUBECTL_VERSION": "kubectl",
    "POSTGRES_VERSION": "postgres",
    "DBMATE_VERSION": "dbmate",
    "LITELLM_IMAGE_VERSION": "litellm",
    "OLLAMA_IMAGE_VERSION": "ollama",
    "KEYCLOAK_VERSION": "keycloak",
}

# operator-versions.env image pin -> (operator-charts.manifest row, chart field).
# `appVersion` is read from Chart.yaml; any other field is a dotted path into
# the chart's values.yaml. Each pin sits directly under a DERIVED_COMMENT line,
# which records the chart release read and the value it held.
CHART_DERIVED_IMAGES: dict[str, tuple[str, str]] = {
    "OTEL_OPERATOR_IMAGE_VERSION": ("opentelemetry-operator", "appVersion"),
    "CNPG_OPERATOR_IMAGE_VERSION": ("cloudnative-pg", "appVersion"),
    "FLUENT_OPERATOR_IMAGE_VERSION": ("fluent-operator", "appVersion"),
    "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION": (
        "fluent-operator",
        "fluentbit.image.tag",
    ),
    "ENVOY_PROXY_IMAGE_VERSION": ("gateway-helm", "DefaultEnvoyProxyImage"),
}
# The derived field read from the Envoy Gateway source, not from the chart.
ENVOY_DEFAULT_PROXY_FIELD = "DefaultEnvoyProxyImage"
ENVOY_GATEWAY_SHARED_TYPES = (
    "https://raw.githubusercontent.com/envoyproxy/gateway/{version}/"
    "api/v1alpha1/shared_types.go"
)
_ENVOY_DEFAULT_PROXY = re.compile(
    r'^\s*DefaultEnvoyProxyImage\s*=\s*"[^"]*/envoyproxy/envoy:(?P<tag>[^"@]+)',
    re.MULTILINE,
)
DERIVED_COMMENT = (
    "# derived by sync-derived-versions.py from chart {chart} {version} {field}: "
    "{value}"
)
_DERIVED_LINE = re.compile(
    r"^# derived by sync-derived-versions\.py from chart "
    r"(?P<chart>\S+) (?P<version>\S+) (?P<field>[^\s:]+): (?P<value>\S+)$"
)
_SIMPLE_VAR = re.compile(r"^\$\{([A-Z0-9_]+)\}$")


class ChartRow(NamedTuple):
    """One operator-charts.manifest row: name|type|source|version."""

    name: str
    kind: str
    source: str
    version: str


def extract_arg(content: str, name: str) -> str | None:
    match = re.search(rf"^ARG\s+{re.escape(name)}=(\S+)", content, re.MULTILINE)
    return match.group(1) if match else None


def set_arg(content: str, name: str, value: str) -> str:
    return re.sub(
        rf"^(ARG\s+{re.escape(name)}=)\S+",
        lambda m: m.group(1) + value,
        content,
        count=1,
        flags=re.MULTILINE,
    )


def major_minor(version: str) -> str:
    """'2.1.0' -> '2.1'. '2.1' -> '2.1'. 'v2.1.0' -> '2.1'."""
    stripped = version.lstrip("v")
    parts = stripped.split(".")
    if len(parts) < 2:
        raise ValueError(f"version {version!r} has no major.minor")
    return f"{parts[0]}.{parts[1]}"


def sync_flink(content: str) -> tuple[str, list[str]]:
    """Derive ICEBERG_FLINK_MINOR from FLINK_VERSION. Returns (new_content, changes)."""
    changes: list[str] = []
    flink = extract_arg(content, "FLINK_VERSION")
    if not flink:
        raise RuntimeError(f"FLINK_VERSION not found in {FLINK_DOCKERFILE}")

    expected_minor = major_minor(flink)
    current_minor = extract_arg(content, "ICEBERG_FLINK_MINOR")
    if current_minor != expected_minor:
        content = set_arg(content, "ICEBERG_FLINK_MINOR", expected_minor)
        changes.append(
            f"ICEBERG_FLINK_MINOR: {current_minor!r} -> {expected_minor!r} "
            f"(derived from FLINK_VERSION={flink})"
        )
    return content, changes


def sync_spark(content: str) -> tuple[str, list[str]]:
    """Derive ICEBERG_SPARK_MINOR and SCALA_VERSION from SPARK_VERSION."""
    changes: list[str] = []
    spark = extract_arg(content, "SPARK_VERSION")
    if not spark:
        raise RuntimeError(f"SPARK_VERSION not found in {SPARK_DOCKERFILE}")

    expected_minor = major_minor(spark)
    current_minor = extract_arg(content, "ICEBERG_SPARK_MINOR")
    if current_minor != expected_minor:
        content = set_arg(content, "ICEBERG_SPARK_MINOR", expected_minor)
        changes.append(
            f"ICEBERG_SPARK_MINOR: {current_minor!r} -> {expected_minor!r} "
            f"(derived from SPARK_VERSION={spark})"
        )

    expected_scala = SPARK_TO_SCALA.get(expected_minor)
    if expected_scala is None:
        raise RuntimeError(
            f"No Scala mapping for Spark {expected_minor}. "
            f"Update SPARK_TO_SCALA in {__file__} after confirming which "
            f"Scala minor the apache/spark:{spark}-scala<X>-… image tag uses."
        )
    current_scala = extract_arg(content, "SCALA_VERSION")
    if current_scala != expected_scala:
        content = set_arg(content, "SCALA_VERSION", expected_scala)
        changes.append(
            f"SCALA_VERSION: {current_scala!r} -> {expected_scala!r} "
            f"(derived from SPARK_VERSION={spark})"
        )
    return content, changes


def load_operator_versions(env_path: Path) -> dict[str, str]:
    """Parse operator-versions.env. Returns {VAR: value}."""
    versions: dict[str, str] = {}
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        versions[key.strip()] = value.strip()
    return versions


def ship_tags(names: list[str]) -> dict[str, str]:
    """Each named image's ship tag, from image_ship_tag in _manifest-lib.sh."""
    script = (
        f'source "{OPERATOR_VERSIONS_ENV}" && source "{MANIFEST_LIB}" || exit 1\n'
        'for n in "$@"; do t=$(image_ship_tag "$n") || exit 1; echo "$n=$t"; done\n'
    )
    out = subprocess.run(  # nosec B603 B607
        ["bash", "-c", script, "ship-tags", *names],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines())


def with_ship_tags(versions: dict[str, str]) -> dict[str, str]:
    """`versions` with each rebuilt image's variable set to its ship tag."""
    tags = ship_tags(sorted(set(REBUILT_IMAGE_FOR_ENV.values())))
    return {
        **versions,
        **{env: tags[name] for env, name in REBUILT_IMAGE_FOR_ENV.items()},
    }


def sync_values_yaml(
    content: str, versions: dict[str, str], mapping: dict[str, tuple[str, bool]]
) -> tuple[str, list[str]]:
    """Update quoted scalar lines in a Helm values.yaml from operator-versions.env.

    For each ``env_var -> (section.<...>.key, strip_v)`` in ``mapping``, finds
    the first ``    key: "value"`` line under the top-level ``section:`` block
    and rewrites its value.
    """
    changes: list[str] = []
    new_content = content

    for env_var, (dotted_path, strip_v) in mapping.items():
        upstream = versions.get(env_var)
        if not upstream:
            continue
        desired = upstream.lstrip("v") if strip_v else upstream

        # dotted_path is e.g. "grafana.image.tag" or "dbInit.dbmateTag":
        # anchor on the top-level section and rewrite the named key's value.
        parts = dotted_path.split(".")
        section, key = parts[0], parts[-1]

        # Build a pattern that:
        #   1. Anchors on the section key at column 0
        #   2. Skips intermediate lines (non-greedy)
        #   3. Captures the `key: "value"` line and its indentation
        pattern = (
            rf"(^{re.escape(section)}:\s*\n"
            rf"(?:[ \t]+[^\n]*\n)*?"
            rf"[ \t]+{re.escape(key)}:\s+\")(?P<tag>[^\"]+)(\")"
        )
        match = re.search(pattern, new_content, re.MULTILINE)
        if not match:
            continue
        current = match.group("tag")
        if current == desired:
            continue
        start, end = match.span("tag")
        new_content = new_content[:start] + desired + new_content[end:]
        changes.append(
            f"values.yaml {dotted_path}: {current!r} -> {desired!r} "
            f"(derived from {env_var}={upstream})"
        )

    return new_content, changes


def parse_chart_manifest(content: str) -> dict[str, ChartRow]:
    """operator-charts.manifest rows by chart name."""
    rows: dict[str, ChartRow] = {}
    for line in content.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        row = ChartRow(*line.split("|"))
        rows[row.name] = row
    return rows


def yq_scalar(content: str, dotted: str) -> str | None:
    """The scalar at a dotted mapping path in YAML CONTENT, or None if absent.

    Read with mikefarah yq v4 (the fangorn-dev image's, where Renovate runs
    this): a real YAML parser decides which image gets pinned, so `--check`
    never has to trust a hand-rolled one. yq prints a scalar as written, so
    `1.30` stays `1.30`. A null, a mapping or a sequence at the path is None.

    Args:
        content: A YAML document (`helm show chart` / `helm show values`).
        dotted: The mapping path, e.g. ``fluentbit.image.tag``.

    Returns:
        The scalar's text (``""`` for an empty string), or None.

    Raises:
        RuntimeError: yq is missing, is not mikefarah yq, or fails.
    """
    yq = shutil.which("yq")
    if yq is None:
        raise RuntimeError(
            "yq is not on PATH; sync-derived-versions.py reads chart image tags "
            "with mikefarah yq v4 (installed in the fangorn-dev image)"
        )
    version = subprocess.run(  # nosec B603
        [yq, "--version"], capture_output=True, text=True, check=False, timeout=30
    )
    if "mikefarah" not in version.stdout:
        raise RuntimeError(
            f"{yq} is not mikefarah yq v4 (`yq --version` printed "
            f"{(version.stdout or version.stderr).strip()!r}); install it from "
            "https://github.com/mikefarah/yq"
        )
    path = "".join(f"[{json.dumps(key)}]" for key in dotted.split("."))
    result = subprocess.run(  # nosec B603
        [yq, "-r", f'.{path} | select(kind == "scalar" and tag != "!!null")', "-"],
        input=content,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"yq could not read {dotted}:\n{result.stderr}")
    # A selected scalar prints with a trailing newline, even an empty one; a
    # path that selects nothing prints nothing.
    if not result.stdout:
        return None
    return result.stdout.removesuffix("\n")


def helm_show(row: ChartRow, version: str, field: str) -> str | None:
    """Read FIELD of ROW at VERSION with `helm show`, from the row's source.

    The source is the one install-operators.sh and mirror-charts.sh pull, so the
    image read here is the image of the chart those install.
    """
    helm = shutil.which("helm")
    if helm is None:
        raise RuntimeError("helm is not on PATH; it reads the chart's image tags")
    what = "chart" if field == "appVersion" else "values"
    if row.kind == "oci":
        ref = [row.source]
    elif row.kind == "https":
        ref = [row.name, "--repo", row.source]
    else:
        raise RuntimeError(
            f"chart {row.name} is a {row.kind!r} row; only oci and https charts "
            "can be read with helm show"
        )
    result = subprocess.run(  # nosec B603
        [helm, "show", what, *ref, "--version", version],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"helm show {what} {row.name} {version} failed:\n{result.stderr}"
        )
    return yq_scalar(result.stdout, field)


def _read_url(url: str) -> str:
    """The body of an https URL, as text."""
    with urllib.request.urlopen(url, timeout=60) as response:  # nosec B310
        return response.read().decode()


def envoy_default_proxy_tag(
    version: str, read: Callable[[str], str] = _read_url
) -> str:
    """The Envoy proxy tag Envoy Gateway VERSION runs by default.

    Args:
        version: The Envoy Gateway release tag (the gateway-helm version).
        read: Fetches a URL's body; the network by default.

    Returns:
        The tag of `DefaultEnvoyProxyImage`, without its digest.

    Raises:
        RuntimeError: The release source has no `DefaultEnvoyProxyImage`.
    """
    url = ENVOY_GATEWAY_SHARED_TYPES.format(version=version)
    match = _ENVOY_DEFAULT_PROXY.search(read(url))
    if not match:
        raise RuntimeError(f"{url} declares no envoyproxy/envoy DefaultEnvoyProxyImage")
    return match.group("tag")


def fetch_derived(row: ChartRow, version: str, field: str) -> str | None:
    """Read a derived pin's FIELD from ROW's release VERSION."""
    if field == ENVOY_DEFAULT_PROXY_FIELD:
        return envoy_default_proxy_tag(version)
    return helm_show(row, version, field)


def sync_chart_derived_images(
    content: str,
    versions: dict[str, str],
    rows: dict[str, ChartRow],
    mapping: dict[str, tuple[str, str]],
    fetch: Callable[[ChartRow, str, str], str | None] | None,
) -> tuple[str, list[str]]:
    """Re-read each derived image pin from its chart when the chart pin moved.

    A pin whose provenance names the current chart release but whose value was
    edited by hand is restored to the recorded value, without the network.
    ``fetch(row, version, field)`` reads the chart; with ``fetch=None`` (check
    mode) a stale pin is reported but not rewritten, without the network.
    """
    changes: list[str] = []
    new_content = content
    for env_var, (chart, field) in mapping.items():
        pin = re.search(
            rf"^(?P<comment>[^\n]*)\n{re.escape(env_var)}=(?P<value>\S*)$",
            new_content,
            re.MULTILINE,
        )
        derived = _DERIVED_LINE.match(pin.group("comment")) if pin else None
        if not derived:
            raise RuntimeError(
                f"{env_var} must sit directly under "
                "`"
                + DERIVED_COMMENT.format(
                    chart=chart, version="<v>", field=field, value="<image>"
                )
                + "`"
            )
        row = rows.get(chart)
        if row is None:
            raise RuntimeError(f"operator-charts.manifest has no {chart} row")
        var = _SIMPLE_VAR.match(row.version)
        if not var or var.group(1) not in versions:
            raise RuntimeError(
                f"{chart}'s manifest version {row.version!r} is not one "
                "operator-versions.env pin"
            )
        version = versions[var.group(1)]
        source = f"{chart} chart {version} {field}"
        if derived.group("chart", "version", "field") == (chart, version, field):
            recorded = derived.group("value")
            if pin.group("value") == recorded:
                continue
            # The chart is current but the image was edited by hand: the
            # provenance line holds what this chart release ships.
            changes.append(
                f"{env_var}: {pin.group('value')!r} -> {recorded!r} (edited by "
                f"hand; {source} is {recorded!r})"
            )
            if fetch is not None:
                start, end = pin.span("value")
                new_content = new_content[:start] + recorded + new_content[end:]
            continue
        if fetch is None:
            changes.append(
                f"{env_var}: read from {chart} chart {derived.group('version')}, "
                f"but the chart pin is {version} (derived from {source})"
            )
            continue
        value = fetch(row, version, field)
        if not value:
            raise RuntimeError(f"{chart} chart {version} sets no {field}")
        start, end = pin.span()
        new_content = (
            new_content[:start]
            + DERIVED_COMMENT.format(
                chart=chart, version=version, field=field, value=value
            )
            + f"\n{env_var}={value}"
            + new_content[end:]
        )
        changes.append(
            f"{env_var}: {pin.group('value')!r} -> {value!r} (derived from {source})"
        )
    return new_content, changes


_REQUIREMENT_PIN = re.compile(
    r"^(?P<name>[A-Za-z0-9_.\-]+)==(?P<version>[^\s;#]+)", re.MULTILINE
)


def normalise_name(name: str) -> str:
    """PEP 503 normalised distribution name ('PyYAML' -> 'pyyaml')."""
    return re.sub(r"[-_.]+", "-", name).lower()


def load_locked_versions(lock_path: Path) -> dict[str, tuple[str, ...]]:
    """Locked versions per normalised package name from uv.lock.

    A package normally resolves to one version; a marker fork yields several.
    """
    import tomllib  # noqa: PLC0415 - 3.11+; keeps the rest of the script 3.9-safe

    with lock_path.open("rb") as fh:
        lock = tomllib.load(fh)
    versions: dict[str, set[str]] = {}
    for pkg in lock.get("package", []):
        if "version" in pkg:
            versions.setdefault(normalise_name(pkg["name"]), set()).add(pkg["version"])
    return {name: tuple(sorted(found)) for name, found in versions.items()}


def sync_requirement_pins(
    content: str, locked: dict[str, tuple[str, ...]]
) -> tuple[str, list[str]]:
    """Rewrite each ``name==version`` pin to the version uv.lock resolves.

    Comments, ordering and the name's spelling are kept. A pin uv.lock does
    not resolve is left alone (test_image_pins.py flags it separately).

    Raises:
        RuntimeError: if uv.lock resolves a pinned package to several versions,
            which a single pin cannot mirror.
    """
    changes: list[str] = []

    def _rewrite(match: re.Match[str]) -> str:
        name, current = match.group("name"), match.group("version")
        found = locked.get(normalise_name(name))
        if not found:
            return match.group(0)
        if len(found) > 1:
            raise RuntimeError(
                f"uv.lock resolves {name} to several versions {found}; "
                f"pick one for {PREDICTOR_REQUIREMENTS} by hand."
            )
        desired = found[0]
        if desired == current:
            return match.group(0)
        changes.append(f"{name}: {current!r} -> {desired!r} (from {UV_LOCK})")
        return f"{name}=={desired}"

    return _REQUIREMENT_PIN.sub(_rewrite, content), changes


def process(path: Path, sync_fn) -> list[str]:
    original = path.read_text()
    new, changes = sync_fn(original)
    if changes and new != original:
        path.write_text(new)
    return changes


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Re-derive Flink/Spark companions, chart values.yaml image tags and "
            "the operator images their charts ship"
        )
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Do not write; exit 1 if any file would change.",
    )
    args = parser.parse_args()

    all_changes: list[str] = []

    # 1) Dockerfile companions (driven by their own ARGs)
    for path, fn in [(FLINK_DOCKERFILE, sync_flink), (SPARK_DOCKERFILE, sync_spark)]:
        if not path.exists():
            print(f"Skipping missing file: {path}", file=sys.stderr)
            continue
        if args.check:
            _, changes = fn(path.read_text())
        else:
            changes = process(path, fn)
        for c in changes:
            print(f"{path}: {c}")
            all_changes.append(c)

    if OPERATOR_VERSIONS_ENV.exists():
        # 4) Operator images read from their charts. Before 2) + 3), which
        # re-read the file this rewrites.
        rows = parse_chart_manifest(OPERATOR_CHARTS_MANIFEST.read_text())
        versions = load_operator_versions(OPERATOR_VERSIONS_ENV)

        def derive(content: str) -> tuple[str, list[str]]:
            return sync_chart_derived_images(
                content,
                versions,
                rows,
                CHART_DERIVED_IMAGES,
                None if args.check else fetch_derived,
            )

        if args.check:
            _, changes = derive(OPERATOR_VERSIONS_ENV.read_text())
        else:
            changes = process(OPERATOR_VERSIONS_ENV, derive)
        for c in changes:
            print(f"{OPERATOR_VERSIONS_ENV}: {c}")
            all_changes.append(c)

        # 2), 3), 5) + 6) Chart values.yaml image tags (driven by
        # operator-versions.env), rebuilt images at their ship tags. The ship
        # tags hash the build inputs, so they are computed only when a chart is
        # there to take them.
        targets = []
        for path, mapping in [
            (OBSERVABILITY_VALUES, OPERATOR_ENV_TO_VALUES_YAML),
            (FANGORN_VALUES, FANGORN_ENV_TO_VALUES_YAML),
            (GATEWAY_VALUES, GATEWAY_ENV_TO_VALUES_YAML),
            (AUTH_VALUES, AUTH_ENV_TO_VALUES_YAML),
            (DATA_VALUES, DATA_ENV_TO_VALUES_YAML),
        ]:
            if path.exists():
                targets.append((path, mapping))
            else:
                print(f"Skipping missing file: {path}", file=sys.stderr)
        if targets:
            versions = with_ship_tags(load_operator_versions(OPERATOR_VERSIONS_ENV))
        for path, mapping in targets:
            sync_fn = lambda content, v=versions, m=mapping: sync_values_yaml(
                content, v, m
            )
            if args.check:
                _, changes = sync_fn(path.read_text())
            else:
                changes = process(path, sync_fn)
            for c in changes:
                print(f"{path}: {c}")
                all_changes.append(c)
    else:
        print(
            f"Skipping values.yaml sync: {OPERATOR_VERSIONS_ENV} not found",
            file=sys.stderr,
        )

    # 7) Predictor image pins (driven by uv.lock)
    if not (UV_LOCK.exists() and PREDICTOR_REQUIREMENTS.exists()):
        print(
            f"Skipping predictor pin sync: {UV_LOCK} or "
            f"{PREDICTOR_REQUIREMENTS} not found",
            file=sys.stderr,
        )
    else:
        try:
            locked = load_locked_versions(UV_LOCK)
        except ImportError:
            locked = None
            print(
                "Skipping predictor pin sync: needs Python 3.11+ (tomllib); "
                "run with `uv run python`.",
                file=sys.stderr,
            )
        if locked is not None:
            sync_fn = lambda content, v=locked: sync_requirement_pins(content, v)
            path = PREDICTOR_REQUIREMENTS
            if args.check:
                _, changes = sync_fn(path.read_text())
            else:
                changes = process(path, sync_fn)
            for c in changes:
                print(f"{path}: {c}")
                all_changes.append(c)

    if args.check and all_changes:
        return 1
    if not all_changes:
        print("All derived versions already in sync.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
