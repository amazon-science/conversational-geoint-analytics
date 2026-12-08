"""Conftest for Helm template tests — exposes shared rendering utilities.

Puts two directories on sys.path and re-exports their public symbols:

  tests/  — helm_test_helpers, the render/parse utilities these tests share.
  helm/   — render_invariants, the deploy-blocking invariants. That module is
            NOT a test module: `scripts/_preflight.sh` runs it against a live
            environment before a deploy. It lives beside the charts so both
            callers reach the same definition, and this is the one place that
            needs to say so.
"""

import sys
from pathlib import Path

_tests_dir = str(Path(__file__).resolve().parent)
_helm_dir = str(Path(__file__).resolve().parent.parent)
for _path in (_tests_dir, _helm_dir):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from helm_test_helpers import (  # noqa: E402, F401
    AWS_ENV_VALUES_FILES,
    CHART_PATH,
    CLUSTERS_DIR,
    COMPONENTS_FILE,
    HELM_ROOT,
    INFRA_ROOT,
    VALUES_TPL,
    deep_merge,
    helm_template,
    helm_template_chart,
    helm_template_cluster,
    helm_template_with_values,
    parse_cpu,
    parse_memory_gi,
    render_aws_env,
)
