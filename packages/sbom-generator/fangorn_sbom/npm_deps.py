"""npm closures for the UI runtime and the CDK build toolchain.

Resolved straight from the root `package-lock.json` (npm workspaces hoist into a
single lockfile). We deliberately do NOT use `npm ls` or `cyclonedx-npm`: both
hard-fail on unmet *optional* peer deps that this tree legitimately carries (e.g.
`@better-auth/mongo-adapter` wanting `mongodb`), even in `--package-lock-only`
mode. Walking the lockfile is deterministic and needs no `node_modules`.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import quote

from .licenses import license_choice
from .models import (
    Bom,
    Component,
    ExternalReference,
    Hash,
    metadata,
)

UI_WORKSPACES = (
    "packages/ui/app",
    "packages/ui/core",
    "packages/ui/react",
    "packages/ui/plugins",
)
CDK_WORKSPACES = ("packages/infrastructure/aws",)

_SHA512_PREFIX = "sha512-"


def purl(name: str, version: str) -> str:
    """Build an npm purl, URL-encoding the scope segment if present."""
    if name.startswith("@"):
        scope, _, bare = name.partition("/")
        return f"pkg:npm/{quote(scope, safe='')}/{bare}@{version}"
    return f"pkg:npm/{name}@{version}"


class LockfileGraph:
    """The npm lockfile as a resolvable dependency graph."""

    def __init__(self, packages: dict[str, dict]) -> None:
        self._packages = packages

    @classmethod
    def from_path(cls, path: Path) -> LockfileGraph:
        """Load a `package-lock.json`."""
        return cls(json.loads(path.read_text())["packages"])

    def resolve(self, importer: str, name: str) -> tuple[str | None, dict | None]:
        """Resolve `name` as required from `importer`.

        Mirrors npm's `node_modules` lookup: walk up the directory chain checking
        `<dir>/node_modules/<name>` at each level.
        """
        base = importer.split("/node_modules/")[0] if importer else ""
        segments = [segment for segment in base.split("/") if segment]
        while True:
            prefix = "/".join(segments)
            candidate = (
                f"{prefix}/node_modules/{name}" if prefix else f"node_modules/{name}"
            )
            if candidate in self._packages:
                return candidate, self._packages[candidate]
            if not segments:
                return None, None
            segments.pop()

    def closure(self, roots: list[str], include_dev: bool) -> set[str]:
        """Transitively resolve dependencies from the given workspace paths.

        Optional deps are followed when present but never required.

        Args:
            roots: Workspace paths as keyed in the lockfile.
            include_dev: Whether to follow `devDependencies` from the roots.

        Returns:
            Lockfile paths of every reachable third-party package.
        """
        fields = ["dependencies", "optionalDependencies"]
        if include_dev:
            fields.append("devDependencies")

        seen: set[str] = set()
        stack: list[tuple[str, str]] = []
        for root in roots:
            node = self._packages.get(root, {})
            for field in fields:
                stack.extend((root, dep) for dep in (node.get(field) or {}))

        while stack:
            importer, name = stack.pop()
            path, node = self.resolve(importer, name)
            if path is None or node is None or path in seen:
                continue
            # Workspace symlinks are first-party source, not a third-party dep —
            # skip the link itself but follow what it depends on.
            if node.get("link"):
                target = node.get("resolved")
                if target and target in self._packages:
                    stack.extend(
                        (target, dep)
                        for field in ("dependencies", "optionalDependencies")
                        for dep in (self._packages[target].get(field) or {})
                    )
                continue
            seen.add(path)
            stack.extend(
                (path, dep)
                for field in ("dependencies", "optionalDependencies")
                for dep in (node.get(field) or {})
            )
        return seen

    def components(self, paths: set[str]) -> list[Component]:
        """Convert resolved lockfile paths into CycloneDX components.

        npm nests the same name@version at several depths for peer-resolution
        reasons; that is one distinct artifact and CycloneDX requires components
        to be unique, so de-duplicate by purl.
        """
        components: list[Component] = []
        emitted: set[str] = set()

        for path in sorted(paths):
            node = self._packages[path]
            name = path.split("node_modules/")[-1]
            version = node.get("version")
            if not version:
                continue
            reference = purl(name, version)
            if reference in emitted:
                continue
            emitted.add(reference)

            raw = node.get("license")
            values = (
                [raw]
                if isinstance(raw, str)
                else [item for item in (raw or []) if isinstance(item, str)]
            )
            licenses = [
                choice for choice in (license_choice(v) for v in values) if choice
            ]

            hashes = None
            integrity = node.get("integrity", "")
            if integrity.startswith(_SHA512_PREFIX):
                digest = base64.b64decode(integrity[len(_SHA512_PREFIX) :]).hex()
                hashes = [Hash(alg="SHA-512", content=digest)]

            external = None
            if node.get("resolved"):
                external = [
                    ExternalReference(type="distribution", url=node["resolved"])
                ]

            components.append(
                Component(
                    type="library",
                    name=name,
                    version=version,
                    bom_ref=reference,
                    purl=reference,
                    licenses=licenses or None,
                    hashes=hashes,
                    external_references=external,
                )
            )
        return components


def build_bom(
    graph: LockfileGraph,
    roots: list[str],
    include_dev: bool,
    name: str,
    description: str,
    version: str,
    commit: str,
    timestamp: str,
) -> Bom:
    """Build one npm closure BOM."""
    components = graph.components(graph.closure(roots, include_dev))
    return Bom(
        metadata=metadata(name, version, commit, timestamp, description),
        components=components,
    )
