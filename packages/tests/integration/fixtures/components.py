"""Component enablement fixtures backed by components.yaml.

Loads packages/infrastructure/config/components.yaml once per test session
and provides a helper to check whether a given MCP component is enabled.
The top-level ``features`` map (the deployment profile) is resolved the way
Helm resolves it: the base file, then the ``clusters/<spec>/global.yaml`` and
``clusters/<spec>/values.yaml`` the deploy scripts pass after it. See
``_load_features``.
Fixtures that depend on a roots-* / esri-* / ogc-* server should call
``component_enabled`` before the live health probe so disabled components
skip cleanly with a clear reason rather than failing a live probe that
was always going to fail.

The YAML schema is:

    components:
      roots-geospatial-geoprocessing: {}                 # presence => enabled
      roots-geospatial-location: {enabled: false}     # explicit disable
      # absent keys => disabled

See the file header at packages/infrastructure/config/components.yaml
for full semantics.
"""

import os
from pathlib import Path

import pytest
import yaml


def find_repo_root(start: Path) -> Path:
    """Walk up from ``start`` to find the Fangorn repo root.

    The repo root is identified by both a ``pyproject.toml`` file and a
    ``packages`` directory — uniquely matches the Fangorn workspace root and
    does not accidentally match a parent workspace that happens to contain
    either marker alone.
    """
    for candidate in [start, *start.parents]:
        if (candidate / "pyproject.toml").is_file() and (
            candidate / "packages"
        ).is_dir():
            return candidate
    raise RuntimeError(
        f"Could not locate Fangorn repo root from {start}. "
        "Expected a pyproject.toml + packages/ directory."
    )


REPO_ROOT = find_repo_root(Path(__file__).resolve())
COMPONENTS_PATH = REPO_ROOT / "packages/infrastructure/config/components.yaml"
CLUSTERS_DIR = REPO_ROOT / "packages/infrastructure/clusters"


def _cluster_spec() -> str:
    """The ``clusters/<spec>/`` directory whose values the cluster was deployed
    with, mirroring ``scripts/_deploy-common.sh``.

    ``CLUSTER_SPEC`` wins if set. Otherwise ``TARGET`` names its own overlay,
    except for the interchangeable review slots (review1..reviewN), which share
    the one ``review`` spec. No ``TARGET`` at all means a local k3s run — what
    ``make integ`` does.
    """
    spec = os.getenv("CLUSTER_SPEC")
    if spec:
        return spec
    target = os.getenv("TARGET")
    if not target:
        return "local"
    if (CLUSTERS_DIR / target).is_dir():
        return target
    return "review" if target.startswith("review") else target


def _features_overlay_path() -> Path:
    """The cluster's ``values.yaml``, whose ``features`` block overrides the
    global default.

    Derived from the target, because the alternative — requiring an env var —
    fails silently: the suite would read the global default (heavy subsystems
    OFF), skip every MLOps test, and report green.
    """
    return CLUSTERS_DIR / _cluster_spec() / "values.yaml"


def _load_raw() -> dict:
    """Load the full YAML from disk.

    Raises ``FileNotFoundError`` if the config is missing. A silent fallback
    would disable every component in the suite and make the failure mode
    indistinguishable from an intentional fleet-disable.
    """
    if not COMPONENTS_PATH.is_file():
        raise FileNotFoundError(
            f"components.yaml not found at {COMPONENTS_PATH}. "
            "Integration tests require this config to gate fixtures — "
            "check that you're running from a complete Fangorn checkout."
        )
    return yaml.safe_load(COMPONENTS_PATH.read_text()) or {}


def _load() -> dict:
    """Load the components map from disk."""
    return _load_raw().get("components") or {}


def _load_features() -> dict:
    """The EFFECTIVE features map: global default merged with the env overlay.

    Precedence matches Helm's, which is what makes this agree with the cluster
    under test: the deploy scripts pass components.yaml, then
    ``clusters/<spec>/global.yaml`` when there is one, then
    ``clusters/<spec>/values.yaml`` (``cluster_values_files`` in
    ``scripts/_features-lib.sh``), so a per-environment ``features`` entry wins
    while entries it does not mention keep the global default. Reading the
    global default alone would have the suite skip every mlops test against an
    integ/review/local cluster that runs them.

    A resolved overlay path that does not exist RAISES rather than falling back
    to the global default, for the same reason :func:`_load_raw` raises: the
    fallback is the exact false pass this function exists to prevent. It is
    reachable — a misspelled ``CLUSTER_SPEC``/``TARGET``, both of which are
    honoured verbatim — and it would silently skip every gated test while the
    pipeline went green.

    Raises:
        FileNotFoundError: If the resolved overlay path is not a file.
    """
    features = dict(_load_raw().get("features") or {})
    overlay = _features_overlay_path()
    if not overlay.is_file():
        raise FileNotFoundError(
            f"features overlay {overlay} not found — CLUSTER_SPEC/TARGET "
            "names a values file that does not exist. "
            "Refusing to fall back to the global default, which would "
            "silently skip every feature-gated test."
        )
    for path in (overlay.with_name("global.yaml"), overlay):
        if path.is_file():
            loaded = yaml.safe_load(path.read_text()) or {}
            features.update(loaded.get("features") or {})
    return features


def component_enabled(cfg: dict, name: str) -> bool:
    """Check whether a component is enabled in the provided config dict.

    Args:
        cfg: The components map (from the ``components_config`` fixture).
        name: Helm server name (e.g. ``roots-geospatial-location``, ``roots-geospatial-esri-1``).

    Returns:
        True if the component key is present and not explicitly disabled.
    """
    if name not in cfg:
        return False
    entry = cfg[name] or {}
    return entry.get("enabled", True) is not False


def feature_enabled(cfg: dict, name: str) -> bool:
    """Check whether a top-level feature is enabled.

    Args:
        cfg: The features map (from the ``features_config`` fixture).
        name: Feature name (e.g. ``mlops``, ``observability``).

    Returns:
        True if the feature key is present and not explicitly disabled.
    """
    if name not in cfg:
        return False
    entry = cfg[name] or {}
    return entry.get("enabled", True) is not False


@pytest.fixture(scope="session")
def components_config() -> dict:
    """Session-scoped map loaded from components.yaml.

    Scope note: the file is read once at first use and cached for the rest of
    the pytest session. If you edit components.yaml mid-session, end the
    session and re-run to pick up the change.
    """
    return _load()


@pytest.fixture(scope="session")
def features_config() -> dict:
    """Session-scoped effective features map (components.yaml + env overlay)."""
    return _load_features()


def roots_direct_routes_exposed() -> bool:
    """Whether this deployment exposes the gateway's direct ``/roots/*`` routes.

    The routes render only with the gateway chart's ``roots.exposeDirectRoutes``,
    off in every environment. ``FANGORN_ROOTS_DIRECT_ROUTES=true`` says
    a cluster was deployed with it on. The env var, not a probe, is the source:
    a probe could never fail the test that asserts the routes are gone.
    """
    return os.getenv("FANGORN_ROOTS_DIRECT_ROUTES", "").lower() in ("true", "1", "yes")


def litellm_gateway_enabled() -> bool:
    """Whether this cluster's overlay enables the in-cluster LiteLLM gateway.

    ``litellm`` is a top-level chart value, not a ``components:``/``features:``
    entry, so it is read straight from the resolved ``clusters/<spec>/
    values.yaml`` (raising on a missing overlay, like ``_load_features``).
    """
    overlay = _features_overlay_path()
    if not overlay.is_file():
        raise FileNotFoundError(
            f"overlay {overlay} not found — CLUSTER_SPEC/TARGET/FEATURES_OVERLAY "
            "names a values file that does not exist. Refusing to report the "
            "gateway disabled, which would turn a mis-resolved env into a skip."
        )
    loaded = yaml.safe_load(overlay.read_text()) or {}
    litellm = loaded.get("litellm") or {}
    return litellm.get("enabled", False) is True


def openai_compatible_model_ids() -> list[str]:
    """The model ids this cluster's overlay declares the gateway serves."""
    overlay = _features_overlay_path()
    if not overlay.is_file():
        raise FileNotFoundError(
            f"overlay {overlay} not found — CLUSTER_SPEC/TARGET/FEATURES_OVERLAY "
            "names a values file that does not exist."
        )
    loaded = yaml.safe_load(overlay.read_text()) or {}
    entmoot = loaded.get("entmoot") or {}
    openai_compatible = entmoot.get("openaiCompatible") or {}
    return list(openai_compatible.get("modelIds") or [])
