"""The UI's basemap override surface, asserted as properties.

`ui.env` is a free-form map rendered verbatim into the UI container and the only
place a basemap override is stated. Three properties must hold, and none is a
list a future variable could escape:

  1. Every `ui.env` key reaches the container, on both render paths (hot-reload
     and standalone — only the latter filters `envFromSecrets`).
  2. A configured tile base is matched by a derived CSP origin, so the browser
     is allowed to fetch it (else every tile is blocked and the map is blank
     with nothing failing server-side).
  3. The default render names no public tile CDN — an air-gapped deploy must not
     inherit an unreachable internet host as its basemap.

Cheap `helm template` renders — no cluster, no network.
"""

from __future__ import annotations

import subprocess

import pytest
from helm_test_helpers import helm_template_with_values

_PUBLIC_TILE_HOSTS = ("cartocdn.com", "tile.openstreetmap.org", "api.mapbox.com")

_GLOBALS = {
    "global": {
        "imageRegistry": "r",
        "pythonRepository": "p",
        "pythonImageTag": "t",
        "predictorRepository": "x",
        "predictorImageTag": "t",
        "uiRepository": "u",
        "uiImageTag": "t",
    }
}


def _render(ui: dict, *, hot_reload: bool = False) -> dict:
    """Render the chart and return the UI container spec."""
    values: dict = {**_GLOBALS, "ui": dict(ui)}
    if hot_reload:
        values["global"] = {**_GLOBALS["global"], "hostSourcePath": "/src"}
        values["ui"]["hotReload"] = {"enabled": True}
    for doc in helm_template_with_values(values):
        labels = doc.get("metadata", {}).get("labels", {})
        if doc.get("kind") == "Deployment" and (
            labels.get("app.kubernetes.io/component") == "ui"
        ):
            return doc["spec"]["template"]["spec"]["containers"][0]
    pytest.fail("no UI Deployment in the render")


def _env(container: dict) -> dict[str, str]:
    return {
        e["name"]: e.get("value", "") for e in container.get("env", []) if "value" in e
    }


@pytest.mark.parametrize("hot_reload", [False, True])
def test_every_ui_env_key_reaches_the_container(hot_reload: bool) -> None:
    """Property 1: a key stated in `ui.env` is a key the UI process can read."""
    overrides = {
        "NEXT_PUBLIC_TILE_BASE_URL": "https://tiles.internal.example",
        "NEXT_PUBLIC_BASEMAP_STYLE": "/map-styles/site.json",
        "NEXT_PUBLIC_BASEMAP_STYLE_DARK": "/map-styles/site-dark.json",
    }
    env = _env(_render({"env": overrides}, hot_reload=hot_reload))
    missing = {k: v for k, v in overrides.items() if env.get(k) != v}
    assert not missing, f"ui.env key(s) never reached the UI container: {missing}"


@pytest.mark.parametrize("hot_reload", [False, True])
def test_csp_origin_is_derived_from_the_tile_base(hot_reload: bool) -> None:
    """Property 2: scheme+host of the tile base becomes the CSP origin."""
    env = _env(
        _render(
            {"env": {"NEXT_PUBLIC_TILE_BASE_URL": "https://tiles.internal:8443/v1/"}},
            hot_reload=hot_reload,
        )
    )
    assert env.get("BASEMAP_TILE_ORIGIN") == "https://tiles.internal:8443"


@pytest.mark.parametrize(
    "extra_env",
    [
        pytest.param({}, id="no-explicit-origin"),
        pytest.param(
            {"BASEMAP_TILE_ORIGIN": "https://*.tiles.internal"},
            id="explicit-origin-set",
        ),
    ],
)
def test_render_fails_for_a_scheme_less_tile_base(extra_env: dict[str, str]) -> None:
    """Property 2, enforced: a base that cannot yield an origin fails the render.

    `tiles.internal` (no scheme — the likely operator typo) parses to an empty
    scheme and host, so no origin can be derived. Rendering must fail loudly
    rather than emit nothing and leave a blank map with no server-side signal —
    including when an explicit `BASEMAP_TILE_ORIGIN` is set, which must not let a
    malformed tile base render unchecked.
    """
    with pytest.raises(subprocess.CalledProcessError) as exc:
        _render({"env": {"NEXT_PUBLIC_TILE_BASE_URL": "tiles.internal", **extra_env}})
    assert "NEXT_PUBLIC_TILE_BASE_URL" in (exc.value.stderr or "")


def test_explicit_csp_origin_wins() -> None:
    """A wildcard covering shard hostnames the tile base cannot express."""
    env = _env(
        _render({
            "env": {
                "NEXT_PUBLIC_TILE_BASE_URL": "https://tiles.internal",
                "BASEMAP_TILE_ORIGIN": "https://*.tiles.internal",
            }
        })
    )
    assert env["BASEMAP_TILE_ORIGIN"] == "https://*.tiles.internal"


def test_no_csp_origin_for_a_same_origin_tile_base() -> None:
    """A relative tile base is served by the UI itself; 'self' already covers it."""
    env = _env(_render({"env": {"NEXT_PUBLIC_TILE_BASE_URL": "/tiles"}}))
    assert "BASEMAP_TILE_ORIGIN" not in env


@pytest.mark.parametrize("hot_reload", [False, True])
def test_default_render_names_no_public_tile_cdn(hot_reload: bool) -> None:
    """Property 3: the default configuration points at nothing on the internet."""
    env = _env(_render({"env": {}}, hot_reload=hot_reload))
    offenders = sorted(
        f"{name}={value}"
        for name, value in env.items()
        if any(host in value for host in _PUBLIC_TILE_HOSTS)
    )
    assert not offenders, f"default UI environment names a public tile CDN: {offenders}"
