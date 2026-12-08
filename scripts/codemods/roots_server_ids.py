"""Derive every Roots server id from its capability's module path.

See ``docs/adrs/2026/q4/fangorn-namespace-packages.md`` ("Capabilities, not
processes"). A server id is ``roots-<domain>-<capability>`` for the capability
module ``fangorn.roots.<domain>.<capability>`` (underscores become hyphens); a
connector that runs one server per external endpoint appends ``-<instance>``.
Run from the repository root with ``python3 scripts/codemods/roots_server_ids.py``
after ``fangorn_namespace.py``. Idempotent, like it.

Phases:

1. Rename the three capability modules whose id would repeat its domain
   (``fangorn.roots.mlops.mlops`` and so on), with their test directories.
2. Rewrite the old server ids in tracked text files: the id itself
   (``roots-mlops``, also as the prefix of a qualified tool name
   ``roots-mlops_Train``), its Kubernetes name (``fangorn-roots-mlops``), and its
   underscored service key (``roots_mlops``, as in ``require_roots_mlops``).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# (domain directory, old capability, new capability)
MODULE_RENAMES = [
    ("packages/roots/mlops", "mlops", "mlops", "training"),
    ("packages/roots/text", "text", "text_analysis", "documents"),
    ("packages/roots/geospatial", "geospatial", "geospatial", "geoprocessing"),
]

SERVER_IDS = {
    "roots-analytics": "roots-platform-analytics",
    "roots-artifacts": "roots-platform-artifacts",
    "roots-openapi": "roots-connectors-openapi",
    "roots-opensearch": "roots-connectors-opensearch",
    "roots-text-analysis": "roots-text-documents",
    "roots-geospatial": "roots-geospatial-geoprocessing",
    "roots-spatial-analytics": "roots-geospatial-spatial-analytics",
    "roots-location": "roots-geospatial-location",
    "roots-stac": "roots-geospatial-stac",
    "roots-ogc": "roots-geospatial-ogc",
    "roots-esri": "roots-geospatial-esri",
    "roots-mlops": "roots-mlops-training",
    "roots-kserve": "roots-mlops-kserve",
    "roots-capabilities": "roots-mlops-capabilities",
    "roots-predictor": "roots-mlops-predictor",
    # Per-endpoint connector instances, as every environment names them.
    "esri-server-1": "roots-geospatial-esri-1",
    "esri-server-2": "roots-geospatial-esri-2",
    "ogc-server-usgs": "roots-geospatial-ogc-usgs",
    "ogc-server-noaa": "roots-geospatial-ogc-noaa",
}

# ``fangorn-roots-geospatial`` and ``fangorn-roots-mlops`` are distributions as
# well as Kubernetes names; only rewrite them where a cluster object is meant.
_AMBIGUOUS_K8S = {"roots-geospatial", "roots-mlops"}
_K8S_SCOPES = (
    "packages/infrastructure/",
    "packages/tests/integration/",
    "Makefile",
)

EXCLUDED_PREFIXES = (
    # Files that spell pre-rename names on purpose: dated records and the
    # tests and tools that check or replay them.
    "packages/tests/architecture/test_roots_no_pre_split_paths.py",
    "packages/tests/migrations/test_retire_pre_namespace_rate_limit_keys.py",
    "packages/tests/migrations/test_retire_pre_namespace_server_ids.py",
    "docs/adrs/",
    "docs/investigations/",
    "scripts/codemods/",
    "Fangorn-baseline-check/",
    # Applied migrations are history; the new one names the old ids on purpose.
    "packages/infrastructure/helm/fangorn/db/migrations/",
    # Its fixtures spell the pre-rename names on purpose.
    "packages/tests/architecture/test_no_pre_namespace_names.py",
)
EXCLUDED_NAMES = {
    "uv.lock",
    "package-lock.json",
    "CHANGELOG.md",
    "CHANGELOG.archive.md",
}
EXCLUDED_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".parquet",
                     ".zip", ".gz", ".whl", ".pkl", ".woff", ".woff2")  # fmt: skip


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout


def _move_tree(old: str, new: str) -> None:
    for src in [f for f in _git("ls-files", "-z", "--", old).split("\0") if f]:
        dst = new + src[len(old) :]
        (REPO / dst).parent.mkdir(parents=True, exist_ok=True)
        _git("mv", "-k", src, dst)


def rename_modules() -> None:
    for domain_dir, domain, old, new in MODULE_RENAMES:
        package = f"{domain_dir}/fangorn/roots/{domain}"
        _move_tree(f"{package}/{old}/", f"{package}/{new}/")
        _move_tree(f"{domain_dir}/tests/{old}/", f"{domain_dir}/tests/{new}/")


def _module_rules() -> list[tuple[re.Pattern[str], str]]:
    rules = []
    for domain_dir, domain, old, new in MODULE_RENAMES:
        rules += [
            (
                re.compile(rf"\bfangorn\.roots\.{domain}\.{old}(?![\w])"),
                f"fangorn.roots.{domain}.{new}",
            ),
            (
                re.compile(rf"\bfangorn/roots/{domain}/{old}(?![\w])"),
                f"fangorn/roots/{domain}/{new}",
            ),
            (
                re.compile(rf"\b{re.escape(domain_dir)}/tests/{old}(?![\w])"),
                f"{domain_dir}/tests/{new}",
            ),
        ]
    return rules


def _id_pattern(ids: list[str], *, prefix: str = "", sep: str = "-") -> re.Pattern:
    alternation = "|".join(
        re.escape(prefix + i.replace("-", sep))
        for i in sorted(ids, key=len, reverse=True)
    )
    # Not inside a longer id or name on either side; a following ``_`` is a
    # qualified tool name (``roots-mlops_Train``) for the hyphen form. A
    # following ``.ext`` is a file name, left alone.
    after = r"(?![A-Za-z0-9-]|\.[A-Za-z])" if sep == "-" else r"(?![A-Za-z0-9_-])"
    # A ``/`` may precede an id: it is a path or URL segment
    # (``xylem/ws-1/roots-esri/``).
    return re.compile(rf"(?<![A-Za-z0-9._-])({alternation}){after}")


def rewrite(text: str, rel: str) -> str:
    for pattern, replacement in _module_rules():
        text = pattern.sub(replacement, text)

    plain = _id_pattern(list(SERVER_IDS))
    text = plain.sub(lambda m: SERVER_IDS[m.group(1)], text)

    # A pyproject names distributions, never cluster objects.
    is_cluster_file = rel.startswith(_K8S_SCOPES) and not rel.endswith("pyproject.toml")
    k8s_ids = [i for i in SERVER_IDS if i not in _AMBIGUOUS_K8S or is_cluster_file]
    # A Kubernetes name may follow ``/`` (``http://fangorn-x:8000``,
    # ``Deployment/fangorn-x``).
    k8s = re.compile(
        r"(?<![A-Za-z0-9._-])fangorn-("
        + "|".join(map(re.escape, sorted(k8s_ids, key=len, reverse=True)))
        + r")(?![A-Za-z0-9-]|\.[A-Za-z])"
    )

    def kube(match: re.Match[str]) -> str:
        # ``--package fangorn-roots-mlops`` names the distribution.
        if text[max(0, match.start() - 10) : match.start()].endswith("--package "):
            return match.group(0)
        return f"fangorn-{SERVER_IDS[match.group(1)]}"

    text = k8s.sub(kube, text)

    underscored = {
        i.replace("-", "_"): n.replace("-", "_") for i, n in SERVER_IDS.items()
    }
    keys = re.compile(
        r"(?<![A-Za-z0-9/.-])("
        + "|".join(map(re.escape, sorted(underscored, key=len, reverse=True)))
        + r")(?![A-Za-z0-9_-])"
    )
    return keys.sub(lambda m: underscored[m.group(1)], text)


def rewrite_references() -> list[str]:
    changed = []
    for rel in _git("ls-files", "-z").split("\0"):
        if not rel or rel.startswith(EXCLUDED_PREFIXES):
            continue
        if Path(rel).name in EXCLUDED_NAMES or rel.endswith(EXCLUDED_SUFFIXES):
            continue
        path = REPO / rel
        if path.is_symlink() or not path.is_file():
            continue
        try:
            original = path.read_text()
        except UnicodeDecodeError:
            continue
        text = rewrite(original, rel)
        if text != original:
            path.write_text(text)
            changed.append(rel)
    return changed


def main() -> int:
    rename_modules()
    print(f"rewrote {len(rewrite_references())} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
