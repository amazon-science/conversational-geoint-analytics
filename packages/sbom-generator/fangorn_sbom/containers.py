"""Container base images and pinned build components.

Parsed out of the Dockerfiles and operator manifests rather than maintained by
hand, so this inventory cannot drift from what actually builds.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from .models import Bom, Component, Property, metadata

DOCKERFILES = (
    "packages/infrastructure/docker/python/Dockerfile.base",
    "packages/infrastructure/docker/python/Dockerfile",
    "packages/infrastructure/docker/ui/Dockerfile.base",
    "packages/infrastructure/docker/ui/Dockerfile",
    "packages/infrastructure/docker/flink/Dockerfile",
    "packages/infrastructure/docker/spark/Dockerfile",
    "packages/infrastructure/docker/predictor/Dockerfile",
    "packages/infrastructure/docker/dev/Dockerfile",
)

OPERATOR_VERSIONS_ENV = "packages/infrastructure/operator-versions.env"

_FROM_RE = re.compile(r"^FROM\s+(?!\$\{?BASE_IMAGE)(\S+)", re.M)
_VERSION_ARG_RE = re.compile(r"^ARG\s+([A-Z0-9_]*VERSION)\s*=\s*(\S+)", re.M)
_ANY_ARG_RE = re.compile(r"^ARG\s+([A-Z0-9_]+)\s*=\s*(\S+)", re.M)

# `[^{}]*` (not `[^}]*`) for the default branch is load-bearing: it makes this
# regex skip an outer `${A:-${B}}` on the first pass so the INNER var resolves
# first, and the recursion in `expand` then resolves the outer one. With `[^}]*`
# the outer match consumed only one of the two closing braces and left a stray
# `}` in the version string.
_VAR_RE = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^{}]*))?\}")

_MAX_EXPAND_DEPTH = 5


def _oci_purl(image: str, tag: str) -> str:
    """Build an OCI purl for a fully-qualified image reference."""
    return f"pkg:oci/{image.rsplit('/', 1)[-1]}?repository_url={image}&tag={tag}"


class _Inventory:
    """Accumulates components, de-duplicating on (name, version)."""

    def __init__(self) -> None:
        self._seen: set[tuple[str, str]] = set()
        self.components: list[Component] = []

    def add(
        self,
        name: str,
        version: str,
        kind: str,
        source: str,
        purl: str | None = None,
    ) -> None:
        """Record a component unless an identical name/version already exists."""
        key = (name, version)
        if key in self._seen:
            return
        self._seen.add(key)
        self.components.append(
            Component(
                type=kind,
                name=name,
                version=version,
                bom_ref=purl or f"{name}@{version}",
                purl=purl,
                properties=[Property(name="fangorn:source", value=source)],
            )
        )


def read_operator_versions(repo_root: Path) -> dict[str, str]:
    """Load `operator-versions.env` into a plain mapping."""
    versions: dict[str, str] = {}
    path = repo_root / OPERATOR_VERSIONS_ENV
    if not path.exists():
        return versions
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        versions[key.strip()] = value.strip()
    return versions


def expand(value: str, versions: dict[str, str], depth: int = 0) -> str:
    """Resolve `${VAR}` and `${VAR:-default}`, following indirection.

    Args:
        value: Raw string possibly containing variable references.
        versions: Variable mapping, typically from `operator-versions.env`.
        depth: Recursion guard counter.

    Returns:
        The value with every resolvable reference substituted. Unresolvable
        references are left verbatim so the caller can skip them.
    """
    if depth > _MAX_EXPAND_DEPTH:
        return value

    def substitute(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        resolved = versions.get(name)
        if resolved:
            return resolved
        return default if default is not None else match.group(0)

    expanded = _VAR_RE.sub(substitute, value)
    if expanded == value:
        return expanded
    return expand(expanded, versions, depth + 1)


def _expand_local_args(value: str, local_args: dict[str, str]) -> str:
    """Substitute ARGs declared in the same Dockerfile into an image tag."""
    return re.sub(
        r"\$\{?([A-Z0-9_]+)\}?",
        lambda m: local_args.get(m.group(1), m.group(0)),
        value,
    )


def _collect_dockerfile(text: str, source: str, inventory: _Inventory) -> None:
    """Add base images and pinned `*_VERSION` ARGs from one Dockerfile."""
    # `FROM apache/spark:${SPARK_VERSION}-...` interpolates ARGs declared in the
    # same file, so collect those defaults before resolving image tags —
    # otherwise the inventory records a literal "${SPARK_VERSION}" as a version.
    local_args = {
        key: value
        for key, value in _ANY_ARG_RE.findall(text)
        if not value.startswith("$")
    }

    for ref in _FROM_RE.findall(text):
        # Skip intra-Dockerfile stage references (bare names like `base`).
        if ref.startswith("$") or ("/" not in ref and ":" not in ref):
            continue
        image, _, tag = ref.partition(":")
        tag = _expand_local_args(tag, local_args) if tag else "latest"
        # A tag still holding an unresolved ARG is supplied by CI at build time;
        # recording the variable name would be noise, not provenance.
        if "$" in tag:
            continue
        inventory.add(image, tag, "container", source, purl=_oci_purl(image, tag))

    for name, value in _VERSION_ARG_RE.findall(text):
        if value.startswith("$"):
            continue
        inventory.add(
            name.rsplit("_VERSION", 1)[0].lower().replace("_", "-"),
            value.lstrip("v"),
            "library",
            source,
        )


def _manifest_rows(repo_root: Path, name: str) -> Iterator[list[str]]:
    """Yield pipe-delimited, comment-stripped rows from an operator manifest."""
    path = repo_root / "packages/infrastructure" / name
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            yield [field.strip() for field in line.split("|")]


def collect(repo_root: Path) -> list[Component]:
    """Inventory every base image and pinned component the build consumes.

    Args:
        repo_root: Repository root.

    Returns:
        Components sorted by (type, name, version) for reproducible output.
    """
    inventory = _Inventory()

    for dockerfile in DOCKERFILES:
        path = repo_root / dockerfile
        if not path.exists():
            continue
        _collect_dockerfile(path.read_text(), dockerfile, inventory)

    versions = read_operator_versions(repo_root)

    # Operator images/charts mirrored into ECR are declared in these manifests
    # (the source of truth shared with mirror-charts.sh/bundle.sh), with tags
    # referencing ${VARS} from operator-versions.env. Resolve them so the
    # customer-facing inventory carries real versions, not variable names.
    #
    # operator-images.manifest: name|source|tag|ecr_repo
    for row in _manifest_rows(repo_root, "operator-images.manifest"):
        if len(row) < 3:
            continue
        source, tag = row[1], expand(row[2], versions)
        inventory.add(
            source,
            tag,
            "container",
            "operator-images.manifest",
            purl=_oci_purl(source, tag),
        )

    # operator-charts.manifest: name|type|source|version
    for row in _manifest_rows(repo_root, "operator-charts.manifest"):
        if len(row) < 4:
            continue
        chart, version = row[0], expand(row[3], versions)
        inventory.add(
            chart,
            version.lstrip("v"),
            "library",
            "operator-charts.manifest",
            purl=f"pkg:helm/{chart}@{version}",
        )

    # Charts mirrored into ECR through paths OTHER than mirror-charts.sh, so they
    # are absent from operator-charts.manifest but still deployed. See the
    # OPERATOR_CHARTS comment in aws/lib/stacks/ecr-stack.ts; versions come from
    # the Flux HelmRelease specs in clusters/prod/infrastructure.yaml.
    extras = (
        ("argo-workflows", "1.0.x", "vendored outside mirror-charts.sh"),
        (
            "gateway-api",
            expand("${GATEWAY_API_VERSION}", versions).lstrip("v"),
            "CRDs applied directly by install-operators.sh",
        ),
    )
    for chart, version, note in extras:
        if version.startswith("$"):
            continue
        inventory.add(
            chart,
            version,
            "library",
            f"ecr-stack.ts ({note})",
            purl=f"pkg:helm/{chart}@{version}",
        )

    return sorted(inventory.components, key=lambda c: (c.type, c.name, c.version))


def build_bom(repo_root: Path, version: str, commit: str, timestamp: str) -> Bom:
    """Build the container inventory BOM."""
    return Bom(
        metadata=metadata("fangorn-containers", version, commit, timestamp),
        components=collect(repo_root),
    )
