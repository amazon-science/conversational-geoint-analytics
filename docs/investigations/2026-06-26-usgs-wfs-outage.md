# USGS govunits WFS outage — OGC integration test endpoint switch

**Date:** 2026-06-26
**Status:** Mitigated (test endpoint repointed to another USGS service; prod untouched)
**Affected:** `ogc_usgs` integration tests, OGC MCP inspector default

## Summary

The USGS National Map `govunits` WFS endpoint
(`https://carto-wfs.nationalmap.gov/arcgis/services/govunits/MapServer/WFSServer`)
began returning **HTTP 400 on every request** — including a spec-compliant bare
`GetCapabilities`. This is the endpoint our `ogc_usgs` integration tests depend
on, so it reddened the OGC component suite (`require_ogc_usgs` correctly *fails*
rather than skips an enabled-but-unreachable service).

The breakage is **per-MapServer, not host-wide**: on the *same host*
`carto-wfs.nationalmap.gov`, the `transportation` and `geonames` services return
healthy WFS capabilities while `govunits` 400s. We therefore stay on USGS
National Map and repointed the **non-prod** `ogc-server-usgs` to the
`transportation` service (8 US layers). **Prod was left unchanged** (Flux-
reconciled, product-facing under the "USGS National Map" brand) — when govunits
recovers, prod was never wrong.

## Diagnosis

A first pass concluded this was a host-wide / WFS-extension outage. **That was
wrong** — it was based on too small a sample (govunits + one hydro endpoint) and
a `<wfs:FeatureType>` grep that missed ArcGIS's actual `<wfs:Name>` layout.
Probing more services on the same host corrected it:

| Endpoint (same host unless noted) | GetCapabilities | Layers |
|---|---|---|
| `carto-wfs/govunits/MapServer/WFSServer` | ❌ **400** (`x-cache: Error from cloudfront`) | — |
| `carto-wfs/transportation/MapServer/WFSServer` | ✅ **200** | 8 |
| `carto-wfs/geonames/MapServer/WFSServer` | ✅ **200** | 7 |
| `carto-wfs/structures/MapServer/WFSServer` | ✅ **200** | 1 |
| `hydro.nationalmap.gov/wbd` (different host) | ❌ 400 | — |

So `govunits` (and some hydro services) have a per-service breakage, while other
MapServers on the same ArcGIS host serve WFS fine. The ArcGIS REST origin for
govunits is also healthy (`carto.nationalmap.gov/.../govunits/MapServer/0/query`
returns rows) — only the WFS facade for that one MapServer is failing. Reads as
a **transient USGS-side per-service problem**, not a decommission.

What we ruled out along the way:

| Hypothesis | Probe | Result |
|---|---|---|
| Our network / proxy broken | third-party WFS from same host | ✅ 200 |
| Our request shape wrong | v2.0.0 / v1.1.0 / case variants | ❌ govunits still 400 |
| Whole USGS host down | sibling services on same host | ✅ transportation/geonames 200 |

## Why `transportation`

- **Same host, same brand** as the original — no switch to foreign or
  third-party data; the server stays a genuine "USGS National Map" endpoint.
- `GetCapabilities` → **200**, **8 US layers**: `Interstate`, `US_Route`,
  `State_Route`, `US_Railroad`, `Local_Road`, `Trails`, `Airport`,
  `Airport_Runway` (USGS tests require >5 layer tools in per-layer mode —
  satisfied).
- `GetFeature` on `Interstate` → 200, `numberMatched="208864"`, real US
  geometry, served in EPSG:4326 (matches Fangorn's `[lon, lat]` / 4326
  convention). WFS 2.0.0, uses `typenames`/`count` — exactly what our client
  sends (`src/roots/roots/ogc/clients/wfs/v200.py`).

The USGS-bound tests only assert session init + tool discovery + `GetLayerInfo`
metadata; the CRS / spatial-filter assertions run against `ogc_noaa` (healthy).
`transportation` clears every assertion these tests make.

### Candidates considered and rejected

- **PDOK `gebiedsindelingen`** (NL): rock-solid, 55 layers, but Dutch data under
  a USGS-named server — cosmetically wrong, avoided once a USGS option was found.
- **Census TIGERweb** (ideal US state/county match): WAF-blocked — returns a
  200 masking a "Request Rejected" body, even with a browser UA. Unusable from CI.
- **ahocevar GeoServer** (`usa:states`): works, but it's a single hobbyist demo
  box with no SLA — swaps one reliability risk for another.

## Blast radius

- `ogc_usgs` fixture → `test_usgs_session_initializes`,
  `test_usgs_lists_tools_with_metadata`, `test_get_layer_info`, and the
  `canary/test_integrations.py` USGS probe.
- `ogc_noaa` (`opengeo.ncep.noaa.gov/geoserver/wwa/hazards/wfs`) is **healthy
  (200)** and backs the heavier invocation/spatial-filter tests, so most WFS
  *behavior* coverage was never affected.

## Changes made

Repointed `ROOTS_OGC_WFS_URL` and updated `displayName` for `ogc-server-usgs`
in the **non-prod** cluster values:

- `packages/infrastructure/clusters/integ/values.yaml`
- `packages/infrastructure/clusters/local/values.yaml`
- `packages/infrastructure/clusters/review/values.yaml`

Dev-facing references:

- `src/roots/roots/ogc/mcp.json` (inspector default)
- `src/roots/roots/ogc/README.md` (example config + inspector + standalone)

**Intentionally NOT changed:** `packages/infrastructure/clusters/prod/platform.yaml`.
Prod is Flux-reconciled and product-facing; it still points at `govunits`.
Since the switch is now within USGS National Map, prod could be repointed to
`transportation` too if the govunits outage proves long-lived — but that's a
product call, not a test fix, so it's left alone here.

`name`/`routePath`/`ROOTS_OGC_SERVER_NAME` were kept as `ogc-server-usgs` /
`ogc-usgs` because the integration test fixture contract (`ogc_usgs` →
`/roots/ogc-usgs`) keys on them. Only the URL and display label changed.

## Reverting

When the USGS `govunits` WFS recovers (re-probe:
`curl -s -o /dev/null -w '%{http_code}' "https://carto-wfs.nationalmap.gov/arcgis/services/govunits/MapServer/WFSServer?service=WFS&request=GetCapabilities"`
returns 200 with a `WFS_Capabilities` body), restore the original
`.../govunits/MapServer/WFSServer` URL and `displayName: "USGS National Map"` in
the files above, and grep for `2026-06-26-usgs-wfs-outage` to clear the
temporary comments.
