"""The workspace reader role's S3 grant names the prefixes heartwood writes under.

CDK scopes the reader role to ``WORKSPACE_LAYOUT_PREFIXES`` in
``packages/infrastructure/aws/lib/config/constants.ts``. Heartwood decides where
data actually lands: the ``s3_prefix`` default of ``XylemConfig`` (overridable
with ``XYLEM_S3_PREFIX``) and the Iceberg warehouse prefix. If the two sides
drift, nothing fails in CI; the reader is just denied its own workspace's data
once scoped credentials are on. This pins the TypeScript literals to the Python
values, and refuses a chart or cluster ``XYLEM_S3_PREFIX`` the role doesn't
grant. The chart renders ``XYLEM_S3_PREFIX`` from ``components.yaml``
``storage.prefix``, so that value is pinned too.

Run with:
    uv run pytest packages/tests/architecture/
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from fangorn.heartwood.iceberg.catalog import IcebergCatalogConfig
from fangorn.heartwood.models.xylem import XylemConfig

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA = REPO_ROOT / "packages/infrastructure"
CONSTANTS_TS = INFRA / "aws/lib/config/constants.ts"
COMPONENTS_YAML = INFRA / "config/components.yaml"
DEPLOY_VALUE_GLOBS = (
    "helm/**/*.yaml",
    "helm/**/*.tpl",
    "clusters/**/*.yaml",
    "config/deployments/*.yaml",
)

# `XYLEM_S3_PREFIX: x` (env map) or `- name: XYLEM_S3_PREFIX` + `value: x`.
_PREFIX_OVERRIDE = re.compile(
    r"XYLEM_S3_PREFIX[\"']?\s*(?::|\n\s*value:)\s*[\"']?([^\"'\s#]+)"
)
# A chart template that renders the value (`value: {{ . | quote }}`) is not an
# override; what it renders is pinned by the `storage.prefix` test.
_TEMPLATE_VALUE = "{{"


def _layout_prefixes() -> dict[str, str]:
    """``WORKSPACE_LAYOUT_PREFIXES`` as written in constants.ts."""
    block = re.search(
        r"export const WORKSPACE_LAYOUT_PREFIXES = \{(.*?)\} as const;",
        CONSTANTS_TS.read_text(),
        re.DOTALL,
    )
    assert block, f"WORKSPACE_LAYOUT_PREFIXES not found in {CONSTANTS_TS}"
    return dict(re.findall(r"(\w+):\s*\"([^\"]*)\"", block.group(1)))


class TestWorkspaceLayoutPrefixes:
    def test_names_exactly_the_two_layouts(self):
        assert set(_layout_prefixes()) == {"data", "iceberg"}

    def test_data_prefix_matches_xylem_default(self):
        assert (
            _layout_prefixes()["data"] == XylemConfig.model_fields["s3_prefix"].default
        )

    def test_iceberg_prefix_matches_warehouse_prefix(self):
        warehouse = IcebergCatalogConfig.model_construct().warehouse_prefix
        assert _layout_prefixes()["iceberg"] == warehouse

    def test_no_deploy_value_overrides_the_data_prefix(self):
        granted = _layout_prefixes()["data"]
        overrides = {
            f"{path.relative_to(INFRA)}: {value}"
            for pattern in DEPLOY_VALUE_GLOBS
            for path in INFRA.glob(pattern)
            for value in _PREFIX_OVERRIDE.findall(path.read_text())
            if value != granted and not value.startswith(_TEMPLATE_VALUE)
        }
        assert not overrides, (
            f"XYLEM_S3_PREFIX set to something other than {granted!r}, which "
            "the workspace reader role does not grant; change "
            f"WORKSPACE_LAYOUT_PREFIXES with it: {sorted(overrides)}"
        )

    def test_components_storage_prefix_is_granted(self):
        storage = yaml.safe_load(COMPONENTS_YAML.read_text())["storage"]
        assert storage["prefix"] == _layout_prefixes()["data"], (
            "components.yaml storage.prefix renders XYLEM_S3_PREFIX; the "
            "workspace reader role grants only WORKSPACE_LAYOUT_PREFIXES.data"
        )

    def test_a_template_expression_is_not_an_override(self):
        rendered = "- name: XYLEM_S3_PREFIX\n  value: {{ . | quote }}\n"
        assert _PREFIX_OVERRIDE.findall(rendered) == ["{{"]
        assert _PREFIX_OVERRIDE.findall(rendered)[0].startswith(_TEMPLATE_VALUE)

    def test_override_pattern_reads_both_env_forms(self):
        assert _PREFIX_OVERRIDE.findall("  XYLEM_S3_PREFIX: other\n") == ["other"]
        assert _PREFIX_OVERRIDE.findall(
            '- name: XYLEM_S3_PREFIX\n  value: "other"\n'
        ) == ["other"]
