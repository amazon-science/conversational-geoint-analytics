"""End-to-end search→download flow for the STAC harvest capability.

The acceptance gate for the DownloadAsset tool. Exercises the full pipeline:

1. Discover a per-collection query tool at runtime (its name is generated, so
   it is never hardcoded) and run a STAC search → persisted discovery dataset.
2. Read the discovery dataset rows to find a real item_id and an available
   asset key (from the ``asset_<key>_href`` columns enrichment adds).
3. Call DownloadAsset for a small asset (thumbnail preferred) through the
   gateway → streamed into workspace storage as a BLOB.
4. Verify via REST that the BLOB registered with structure=blob, a byte size,
   an S3 location, and a lineage edge to the discovery dataset.
5. Verify the BLOB read path returns 415 (binary, not text) rather than 500.
6. Verify the presigned download hands back the harvested bytes themselves — the
   only way a BLOB leaves the platform, and the only step that proves the route
   signs the key the *connector* wrote rather than one it re-derived.
7. Verify the object is really at the registered ``location`` in S3, and that
   deleting the dataset actually removes those bytes.

Step 6 is the binary half of the download contract: the byte-exact,
egress-free half runs against roots-platform-artifacts in ``test_connector_download.py``,
but only a real BLOB exercises a key whose extension came from a MIME type with
parameters (``image/tiff; application=geotiff``) — the case where an independent
key reconstruction guesses ``.bin`` and the signed URL 404s in the browser while
this API still answers 200.

Step 7 exists because S3 is *silently* forgiving here. ``delete_object`` on a
key that does not exist returns success, so a delete that derives the wrong key
looks identical to one that worked — while the real object survives and the
metadata row that pointed at it is gone. Nothing short of reading S3 directly
can tell those apart, which is why the assertion is on the bucket rather than
on the REST status code. The concrete trigger is a BLOB whose ``mime_type``
carries parameters (``image/tiff; application=geotiff``): the writer's key ends
``.tiff``, and any independent reconstruction that does not strip the parameter
guesses ``.bin``.

Cleanup is two-layered because this runs against the shared analyst workspace,
not a per-test one: ids are deleted when known, and a per-test title prefix is
swept afterwards to reap objects that were written server-side but whose ids
never reached a variable (a timeout inside ``call_tool``, a receipt-parse miss).

Everything goes through the **xylem gateway** (``xylem_mcp_url``), never the
roots-geospatial-stac server directly. Registration into the catalogue is a gateway
passthrough concern — roots servers never self-register — so calling roots-geospatial-stac
directly would write bytes to S3 and register nothing, and every assertion from
step 4 on would fail. That also means tool names here are gateway-qualified
(``roots-geospatial-stac_DownloadAsset``).

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/roots/test_stac_harvest.py -v
"""

import re

import httpx
import pytest
from conftest import (
    POLL_INTERVAL_SECONDS,
    create_mcp_session,
    get_all_mcp_text,
    poll_for_dataset_completion,
    s3_object_exists,
    split_s3_uri,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

MAX_POLL_ATTEMPTS = 15  # 30 seconds max wait for a dataset to register

# A small AOI over Europe and a wide-ish window so the search reliably returns
# items regardless of cloud cover on any single day.
_SEARCH_BBOX = [10.0, 45.0, 11.0, 46.0]
_SEARCH_WINDOW = "2024-06-01T00:00:00Z/2024-06-30T00:00:00Z"

# Prefer a thumbnail — it is small (keeps the harvest inside the pod memory
# budget and under Envoy's 300s connection cap) and every Sentinel-2 item has
# one. Fall back to any available asset if the naming differs.
_PREFERRED_ASSET_KEYS = ("thumbnail", "rendered_preview", "overview")

# Gateway-qualified tool name: the gateway namespaces every proxied tool as
# ``<server_id>_<ToolName>``.
_DOWNLOAD_TOOL = "roots-geospatial-stac_DownloadAsset"

# The collection to harvest from, and the tool name it generates.
#
# This is pinned rather than "first tool matching sentinel-2" because Earth
# Search carries several Sentinel-2 collections and they do NOT hold the same
# items. ``sentinel-2-pre-c1-l2a`` is listed first by the catalog and matches a
# loose sentinel-2 substring, but it holds no items for this AOI/window at all
# (numberMatched=0), so picking it makes the search return empty — which lands
# ``status=empty, location=""`` and can never satisfy the completion poll, no
# matter how long the test waits.
#
# The tool name is derived by ``StacToolRegistrationManager.generate_tool_name``
# (collection id → PascalCase, non-alphanumerics dropped), so it is asserted
# against the live tool list below rather than trusted blindly; if that
# derivation changes, the assertion names the mismatch instead of silently
# falling through to a different collection.
_COLLECTION_ID = "sentinel-2-l2a"
_COLLECTION_TOOL = "roots-geospatial-stac_Sentinel2L2a"


def _extract_dataset_id(result) -> str | None:
    """Extract the persisted dataset ID from a gateway passthrough response."""
    for text in get_all_mcp_text(result):
        persist_match = re.search(r"Result persisted to datastore:\s*(\S+)", text)
        if persist_match:
            return persist_match.group(1)
        id_match = re.search(r'"id":\s*"([^"]+)"', text)
        if id_match:
            return id_match.group(1)
    return None


def _sentinel_tools(tool_names: list[str]) -> list[str]:
    """Every registered roots-geospatial-stac tool that looks Sentinel-2 related.

    Only used to make an assertion failure legible — the collection under test
    is pinned, so this exists to show what *was* available when the expected
    tool is missing.
    """
    return [
        name
        for name in tool_names
        if name.lower().startswith("roots-geospatial-stac")
        and "sentinel2" in name.lower()
    ]


def _pick_item_and_asset(rows: list[dict]) -> tuple[str, str] | None:
    """From discovery rows, pick an (item_id, asset_key) to harvest.

    Enrichment writes item_id and ``asset_<key>_href`` columns; derive the
    asset key from those column names, preferring a small thumbnail-like asset.
    """
    for row in rows:
        item_id = row.get("item_id")
        if not item_id:
            continue
        asset_keys = [
            col[len("asset_") : -len("_href")]
            for col, val in row.items()
            if col.startswith("asset_") and col.endswith("_href") and val
        ]
        if not asset_keys:
            continue
        for preferred in _PREFERRED_ASSET_KEYS:
            if preferred in asset_keys:
                return item_id, preferred
        return item_id, asset_keys[0]
    return None


async def _sweep_by_title_prefix(
    client: httpx.AsyncClient, xylem_url: str, workspace_id: str, prefix: str
) -> None:
    """Delete every dataset in the workspace whose title starts with prefix.

    Id-based cleanup can only reap what the test managed to capture. The write
    happens server-side inside ``call_tool``, so a timeout or a parse failure
    leaves a registered object with no id in hand — and this test runs against
    the shared analyst workspace, so those orphans accrue across CI runs.
    Sweeping by a per-test title prefix reaps them regardless of which path
    failed, because the title is chosen before the call rather than read back
    from the receipt.

    Best-effort: never raises, so a cleanup problem cannot mask the real
    assertion failure that sent us here.
    """
    try:
        cursor: str | None = None
        doomed: list[str] = []
        for _ in range(10):  # bounded: 10 pages × 100 ≫ anything one test makes
            params: dict[str, str | int] = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            resp = await client.get(
                f"{xylem_url}/datasets",
                params=params,
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            if resp.status_code != 200:
                return
            payload = resp.json()
            for item in payload.get("items", []):
                if (item.get("title") or "").startswith(prefix):
                    doomed.append(item["id"])
            cursor = payload.get("next_cursor")
            if not payload.get("has_more") or not cursor:
                break

        for dataset_id in doomed:
            await client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
    except Exception:  # noqa: BLE001 - cleanup must never mask a test failure
        return


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_stac")
class TestStacHarvestFlow:
    """search → download → BLOB registered, with a binary-safe read path."""

    async def test_search_then_download_persists_blob(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        unique_id: str,
        s3_client,
    ) -> None:
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        # Every title this test creates carries this prefix, so the finally
        # sweep can reap objects whose ids never made it into a variable.
        title_prefix = f"stac-harvest-{unique_id}"
        discovery_id: str | None = None
        blob_id: str | None = None

        try:
            async with create_mcp_session(
                xylem_mcp_url, mcp_headers, mcp_timeout_external
            ) as session:
                # --- Step 1: discover a collection tool and run a search ---
                tools_result = await session.list_tools()
                tool_names = [t.name for t in tools_result.tools]

                assert _DOWNLOAD_TOOL in tool_names, (
                    f"{_DOWNLOAD_TOOL} must be registered unconditionally and "
                    f"exposed through the gateway. roots-geospatial-stac tools: "
                    f"{[n for n in tool_names if n.startswith('roots-geospatial-stac')]}"
                )

                assert _COLLECTION_TOOL in tool_names, (
                    f"{_COLLECTION_TOOL} (for collection {_COLLECTION_ID}) is "
                    f"not registered. Sentinel-2 tools found: "
                    f"{_sentinel_tools(tool_names)}. Either the catalog no "
                    f"longer serves that collection, or generate_tool_name's "
                    f"collection-id → PascalCase derivation changed."
                )

                search_result = await session.call_tool(
                    name=_COLLECTION_TOOL,
                    arguments={
                        "output_title": f"{title_prefix} — Discovery",
                        "bbox": _SEARCH_BBOX,
                        "datetime_range": _SEARCH_WINDOW,
                        "max_items": 5,
                    },
                )
                # Same ordering rule as the harvest below — capture first.
                discovery_id = _extract_dataset_id(search_result)
                assert not search_result.isError, (
                    f"Discovery search failed: {search_result.content}"
                )
                assert discovery_id, (
                    f"Discovery search returned no dataset id. "
                    f"Content: {[t[:200] for t in get_all_mcp_text(search_result)]}"
                )

                # Wait for the discovery dataset to register before reading it.
                found_id, _loc, _elapsed = await poll_for_dataset_completion(
                    authenticated_client,
                    xylem_url,
                    discovery_id,
                    workspace_id,
                    MAX_POLL_ATTEMPTS,
                )
                if not found_id:
                    # The poll wants status=complete AND a location, so report
                    # both — "did not register" alone cannot distinguish a slow
                    # write from one that will never satisfy the predicate. A
                    # search matching zero items lands status=empty with
                    # location="", which polls to timeout no matter how long we
                    # wait; that is a stale AOI/window in this test, not a bug
                    # in the code under test.
                    final = await authenticated_client.get(
                        f"{xylem_url}/datasets/{discovery_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
                    detail = (
                        final.json()
                        if final.status_code == 200
                        else f"HTTP {final.status_code}: {final.text}"
                    )
                    if isinstance(detail, dict):
                        detail = {
                            k: detail.get(k)
                            for k in (
                                "status",
                                "location",
                                "size",
                                "progress",
                                "progress_message",
                                "error_message",
                            )
                        }
                    raise AssertionError(
                        f"Discovery dataset {discovery_id} never reached "
                        f"status=complete with a location in "
                        f"{MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s. "
                        f"Final state: {detail}. A status of 'empty' means the "
                        f"search matched no items — check the AOI/time window "
                        f"({_SEARCH_BBOX}, {_SEARCH_WINDOW}) against the "
                        f"catalog rather than the harvest code."
                    )

                # --- Step 2: find a real item + asset from the rows ---
                data_resp = await authenticated_client.get(
                    f"{xylem_url}/datasets/{discovery_id}/data",
                    headers={"X-Fangorn-Workspace": workspace_id},
                    params={"limit": 20},
                )
                assert data_resp.status_code == 200, (
                    f"Reading discovery rows failed: {data_resp.text}"
                )
                rows = _rows_from_data_response(data_resp.json())
                assert rows, "Discovery dataset returned no rows to harvest from."

                picked = _pick_item_and_asset(rows)
                assert picked, (
                    "No item with a downloadable asset href found in discovery rows."
                )
                item_id, asset_key = picked

                # --- Step 3: harvest the asset as a BLOB ---
                download_result = await session.call_tool(
                    name=_DOWNLOAD_TOOL,
                    arguments={
                        # Must be the same collection step 1 searched: the item
                        # id came from those rows, and a lookup in a different
                        # Sentinel-2 collection would 404 on an id it never held.
                        "collection_id": _COLLECTION_ID,
                        "item_id": item_id,
                        "asset_key": asset_key,
                        "output_title": f"{title_prefix} — Harvested {asset_key}",
                        # Must be `dataset_id`, not `dataset`: the gateway
                        # hydrates a `dataset` arg into a resolved reference
                        # dict, which the tool's `str | None` param rejects.
                        "dataset_id": discovery_id,
                    },
                )
                # Capture the id BEFORE asserting anything about the result:
                # the object is already persisted server-side by this point, so
                # an assertion that raises first would strand it. The sweep
                # covers what this cannot (a raise inside call_tool itself).
                blob_id = _extract_dataset_id(download_result)
                assert not download_result.isError, (
                    f"DownloadAsset failed: {download_result.content}"
                )
                assert blob_id, (
                    f"DownloadAsset returned no dataset id. "
                    f"Content: {[t[:200] for t in get_all_mcp_text(download_result)]}"
                )

                # The agent-facing receipt must not describe a byte count as
                # rows, nor point at a read tool that rejects binaries with 415.
                receipt = "\n".join(get_all_mcp_text(download_result))
                assert "records:" not in receipt, (
                    f"BLOB receipt must report bytes, not records: {receipt[:400]}"
                )
                assert "To read the rows" not in receipt, (
                    f"BLOB receipt must not advertise a tabular read: {receipt[:400]}"
                )

            # --- Step 4: verify the BLOB registered correctly ---
            meta_resp = await authenticated_client.get(
                f"{xylem_url}/datasets/{blob_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta_resp.status_code == 200, (
                f"BLOB {blob_id} not found via REST: {meta_resp.text}"
            )
            meta = meta_resp.json()
            assert meta["structure"] == "blob", (
                f"Expected structure=blob, got {meta['structure']}"
            )
            assert meta["location"].startswith("s3://"), (
                f"BLOB location should be an S3 URI: {meta['location']}"
            )
            assert meta.get("size", 0) > 0, (
                f"BLOB should have a positive byte size, got {meta.get('size')}"
            )
            assert meta.get("mime_type"), "BLOB should carry a mime_type."
            # Lineage: the discovery dataset must be a parent.
            parents = meta.get("parent_dataset_ids") or []
            assert discovery_id in parents, (
                f"BLOB should link to discovery dataset {discovery_id}; "
                f"parents={parents}"
            )

            # --- Step 5: the read path is binary-safe (415, not 500/200) ---
            content_resp = await authenticated_client.get(
                f"{xylem_url}/datasets/{blob_id}/content",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert content_resp.status_code == 415, (
                f"BLOB content read should return 415, got "
                f"{content_resp.status_code}: {content_resp.text}"
            )

            # --- Step 6: the presigned download returns the harvested bytes ---
            # /content refused above, so this route is the only way these bytes
            # reach a user. Xylem answers 200 with a plausible URL whichever key
            # it signed, so the URL has to actually be followed — and followed
            # by a client with no credentials, since carrying its own
            # authorization is the whole point of signing it.
            download_resp = await authenticated_client.get(
                f"{xylem_url}/datasets/{blob_id}/download",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert download_resp.status_code == 200, (
                f"Presign failed for the harvested BLOB: "
                f"{download_resp.status_code} {download_resp.text}"
            )
            download = download_resp.json()
            assert download["expires_in"] > 0, (
                f"A download URL with no lifetime is either permanent or already "
                f"dead: {download['expires_in']}"
            )

            async with httpx.AsyncClient(timeout=60.0) as anonymous:
                fetched = await anonymous.get(download["url"])

            assert fetched.status_code == 200, (
                f"Following the signed URL failed: {fetched.status_code}. S3 "
                f"answers 404/NoSuchKey when the route signed a reconstructed "
                f"key instead of the one the harvest wrote — for a MIME type "
                f"carrying parameters that reconstruction guesses '.bin'."
            )
            assert len(fetched.content) == meta["size"], (
                f"Downloaded {len(fetched.content)} bytes but the catalogue "
                f"records {meta['size']} — the URL addressed a different object "
                f"than the one that was harvested."
            )
            assert "attachment" in fetched.headers.get("content-disposition", ""), (
                f"Expected an attachment disposition, got "
                f"{fetched.headers.get('content-disposition')!r}. Without it the "
                f"browser renders the bytes inline, and the `download` attribute "
                f"cannot fix that cross-origin."
            )

            # --- Step 7: the bytes are where metadata says, and delete reaps
            # them. Asserted against S3 directly: a delete of a wrongly-derived
            # key returns success, so the REST status code cannot distinguish a
            # real delete from one that orphaned the object.
            blob_bucket, blob_key = split_s3_uri(meta["location"])
            assert s3_object_exists(s3_client, blob_bucket, blob_key), (
                f"Registered location does not exist in S3: {meta['location']}. "
                f"The writer and the metadata disagree about where the bytes are."
            )

            delete_resp = await authenticated_client.delete(
                f"{xylem_url}/datasets/{blob_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert delete_resp.status_code == 200, (
                f"Deleting BLOB {blob_id} failed: {delete_resp.text}"
            )
            # The id is reaped, so keep the finally block from re-deleting it.
            blob_id = None

            assert not s3_object_exists(s3_client, blob_bucket, blob_key), (
                f"BLOB object survived its dataset delete: "
                f"s3://{blob_bucket}/{blob_key}. The delete path derived a "
                f"different key than the writer used, so S3 reported success "
                f"while orphaning the real object — and the metadata row that "
                f"pointed at it is now gone."
            )
        finally:
            for cleanup_id in (blob_id, discovery_id):
                if cleanup_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{cleanup_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
            # Backstop for anything the ids above could not name — a write that
            # completed but whose id never reached a variable.
            await _sweep_by_title_prefix(
                authenticated_client, xylem_url, workspace_id, title_prefix
            )


def _rows_from_data_response(payload: dict) -> list[dict]:
    """Normalize the /data response into a list of row dicts.

    The endpoint returns GeoJSON for spatial datasets (features with
    properties) and a tabular shape otherwise; handle both.
    """
    data = payload.get("data", payload)
    if isinstance(data, dict) and data.get("type") == "FeatureCollection":
        return [f.get("properties", {}) for f in data.get("features", [])]
    if isinstance(data, dict) and "rows" in data:
        return data["rows"]
    if isinstance(data, list):
        return data
    features = payload.get("features")
    if isinstance(features, list):
        return [f.get("properties", {}) for f in features]
    return []
