"""End-to-end test for Text Analysis persistence.

Tests the complete pipeline: upload a real PDF into the workspace
→ invoke AnalyzeDocument → Textract extracts blocks → blocks flattened and
written to S3 → dataset registered in the Xylem catalogue with
``block_id`` as its identity column → columns readable back through DuckDB.

This is the only suite that exercises the persist path against real Textract
and a real catalogue. A second case uploads a 3-page PDF, to check that Textract
accepts the single-page PDFs the connector splits it into. The unit tests in
``packages/roots/text/tests/documents/test_tools.py`` assert the same path against
an ``AsyncMock``, so they pin the call but cannot catch a schema that Xylem
refuses, an identity declaration that never lands, or a column whose dtype
survives pandas but not DuckDB.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/capabilities/roots/test_text_analysis_persistence.py -v

Every AnalyzeDocument error fails this test, including a missing Textract
entitlement. roots-text-documents is ENABLED in components.yaml, and an enabled
component that cannot do its job must fail rather than skip — see
``packages/tests/integration/AGENTS.md``. The uniform escape hatch for a
deliberately-partial local stack is ``FANGORN_ALLOW_MISSING=true``, which the
``require_*`` fixtures already honour; CI must never set it.
"""

import json
import uuid

import httpx
import pytest
from conftest import (
    POLL_INTERVAL_SECONDS,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
    persisted_dataset_id,
    poll_for_dataset_completion,
)

from fangorn.heartwood.models.document import TEXT_EXTRACTION_TRANSFORMATION

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

# The lineage depth the explorer asks for (EXTRACTION_LINEAGE_DEPTH in
# packages/ui/app/lib/documents/chunk-columns.ts, pinned to Xylem's citation
# limit + 1 by architecture/test_ui_chunk_columns.py). Using the same value here
# means this test fails if that request would not reach the document.
EXPLORER_LINEAGE_DEPTH = 5

MAX_POLL_ATTEMPTS = 20  # 40 seconds — Textract + persist is slower than a geocode


# Columns persist_blocks() promises for every block, per the tool description
# and docs/architecture/components/roots.md.
_REQUIRED_COLUMNS = {
    "block_id",
    "document_id",
    "block_type",
    "page",
    "text",
    "confidence",
}


def _document_behind(graph: dict, extraction_id: str) -> list[str]:
    """Ids of the BLOBs the extraction's producing invocation read.

    Follows the graph's EDGES (document -> invocation -> extraction), exactly as
    the explorer does, never picking a blob out of the node list: an unrelated
    blob in the graph must not count.
    """
    nodes = {n["id"]: n for n in graph["nodes"]}
    producers = [
        e["source"]
        for e in graph["edges"]
        if e["target"] == extraction_id
        and nodes.get(e["source"], {}).get("type") == "invocation"
    ]
    return sorted({
        e["source"]
        for e in graph["edges"]
        if e["target"] in producers
        and nodes.get(e["source"], {}).get("type") == "dataset"
        and nodes[e["source"]].get("structure") == "blob"
    })


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_text_documents")
class TestAnalyzeDocumentPersistence:
    """AnalyzeDocument persists flattened Textract blocks to the catalogue."""

    async def test_analyze_document_persists_blocks(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        uploaded_pdf: dict,
        tracked_datasets,
    ) -> None:
        """A real PDF round-trips into a queryable block dataset.

        1. A single-page PDF is uploaded as a BLOB (``uploaded_pdf`` fixture,
           which also deletes it)
        2. Invoke AnalyzeDocument **through the Xylem gateway**
        3. Dataset registers in the catalogue and completes
        4. ``dimensions.tabular.identity_column`` is ``block_id``
        5. The schema carries the promised block columns
        6. The document's own text comes back in the persisted rows
        7. ``xylem-workspace_ResolveCitations`` resolves a real ``block_id`` of
           that dataset to its page and bbox, and rejects an invented one

        The call goes through the gateway, not straight to the worker, because
        catalogue registration is the gateway's job: the worker writes parquet
        to S3 and returns a DATASET-labelled block (WorkspaceObject
        .to_mcp_response), and Xylem's passthrough handler is what intercepts
        it, registers the dataset, and appends "Result persisted to datastore:
        {id}". Called directly, the S3 write still happens but nothing
        registers — the id never appears in the catalogue. Same routing as
        test_location_persistence.py, and it means this test also covers the
        server being registered in the gateway registry.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        document = uploaded_pdf
        assert document.get("location"), f"uploaded object has no location: {document}"

        output_title = f"Blocks {uuid.uuid4().hex[:8]}"

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            result = await session.call_tool(
                # Gateway-qualified name: "<server_id>_<ToolName>". Fixed by
                # our own values.yaml, so it is spelled out rather than
                # discovered — a SearchTools lookup would turn "the tool is not
                # registered" into a confusing "not found in search results".
                # 35 chars, well inside MAX_TOOL_NAME_LENGTH (64), so the
                # registry cannot drop it for length.
                name="roots-text-documents_AnalyzeDocument",
                arguments={
                    # A bare id, not a hand-built dict: the gateway flattens a
                    # WorkspaceObject parameter to a string and resolves the id
                    # against this workspace before forwarding to the worker.
                    # That is the authorized path — a caller-supplied dict would
                    # let the location be forged past the workspace check.
                    "document": document["id"],
                    "output_title": output_title,
                    # No feature_types: the tool's own default (which includes
                    # LAYOUT) is what an agent gets, so it is what is tested.
                },
            )

            # Every error fails, entitlement included. An AccessDeniedException
            # here means the platform role is missing its Textract grant (or
            # the pod's credentials are stale) — the connector is broken in
            # this environment, which is exactly what this test exists to
            # report. Use FANGORN_ALLOW_MISSING for a partial local stack.
            if result.isError:
                pytest.fail(f"AnalyzeDocument failed: {get_all_mcp_text(result)}")

            dataset_id = persisted_dataset_id(result)
            assert dataset_id is not None, (
                f"AnalyzeDocument response carried no dataset id. "
                f"Content: {[t[:200] for t in get_all_mcp_text(result)]}"
            )

            # Registered here, not at the end: everything below — the polling,
            # the schema and row assertions — is what is most likely to fail,
            # and teardown deletes the dataset either way.
            tracked_datasets.track(workspace_id, dataset_id)

            _, found_location, _ = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )
            if not found_location:
                pytest.fail(
                    f"Dataset {dataset_id} never registered in the catalogue "
                    f"after {MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s."
                )

        ws_headers = {"X-Fangorn-Workspace": workspace_id}

        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}", headers=ws_headers
        )
        assert meta_response.status_code == 200, (
            f"dataset metadata unavailable: {meta_response.status_code}"
        )
        meta = meta_response.json()

        # The identity declaration is the part unit tests can only see as a
        # kwarg on a mock. Here it has to have survived Xylem's own validation.
        tabular = (meta.get("dimensions") or {}).get("tabular") or {}
        assert tabular.get("identity_column") == "block_id", (
            f"expected block_id identity, got {tabular!r}"
        )

        schema_response = await authenticated_client.get(
            f"{xylem_url}/object/{dataset_id}/schema", headers=ws_headers
        )
        assert schema_response.status_code == 200, (
            f"schema unavailable: {schema_response.status_code} "
            f"{schema_response.text[:200]}"
        )
        columns = {c["name"] for c in schema_response.json()["columns"]}
        missing = _REQUIRED_COLUMNS - columns
        assert not missing, f"persisted schema missing {sorted(missing)}; got {columns}"

        # Finally: the rows describe *this* document. A schema-only assertion
        # would pass just as well on an empty frame with the right headers.
        data_response = await authenticated_client.get(
            f"{xylem_url}/object/{dataset_id}/data",
            headers=ws_headers,
            params={"limit": 500},
        )
        assert data_response.status_code == 200, (
            f"data unavailable: {data_response.status_code}"
        )

        # Parsed, not grepped. A substring check over json.dumps of the whole
        # response also matches a column name, the dataset title or the
        # description — so it would pass on a document Textract never read.
        rows = data_response.json()["data"]
        assert isinstance(rows, list), f"expected tabular rows, got {type(rows)}"

        line_rows = [r for r in rows if r.get("block_type") == "LINE"]
        assert line_rows, (
            f"no LINE blocks persisted from a text PDF; "
            f"block types present: {sorted({r.get('block_type') for r in rows})}"
        )

        line_text = " ".join(r.get("text") or "" for r in line_rows)
        assert "40199" in line_text, (
            f"the fixture's sentinel is absent from the LINE rows' text — "
            f"Textract read a different document, or the text column is empty. "
            f"Got: {line_text[:300]!r}"
        )

        # Every row names the document it was extracted from. Checked on the
        # rows Xylem served, so it also covers the column surviving the dtype
        # round trip through parquet and DuckDB.
        assert {r.get("document_id") for r in rows} == {document["id"]}, (
            f"expected every row's document_id to be {document['id']!r}; "
            f"got {sorted({str(r.get('document_id')) for r in rows})}"
        )

        # The default features include LAYOUT, and a LAYOUT_* row is a chunk
        # whose text is assembled from its LINE children. This is the one place
        # real Textract output meets assemble_text's assumptions about the
        # block shape, so a Textract change there fails here, not in the agent.
        layout_rows = [
            r for r in rows if str(r.get("block_type") or "").startswith("LAYOUT_")
        ]
        assert layout_rows, (
            f"no LAYOUT_* blocks persisted; "
            f"block types present: {sorted({r.get('block_type') for r in rows})}"
        )
        layout_text = " ".join(r.get("text") or "" for r in layout_rows)
        assert "40199" in layout_text, (
            f"the sentinel is absent from the LAYOUT_* rows' assembled text — "
            f"the chunk text was not assembled from the LINE children. "
            f"Got: {layout_text[:300]!r}"
        )

        # Lineage: the explorer's "Open Artifact" decides eligibility, and finds
        # the document, from this live response alone. Its unit tests build the
        # graph by hand and its jest tests mock the lineage hook, so only here
        # does the real extraction's graph have to carry both things the action
        # needs: the extraction's recorded transformation, and an edge path from
        # the uploaded document through the invocation to the dataset.
        lineage_response = await authenticated_client.get(
            f"{xylem_url}/lineage/{dataset_id}",
            headers=ws_headers,
            params={"direction": "ancestors", "depth": EXPLORER_LINEAGE_DEPTH},
        )
        assert lineage_response.status_code == 200, (
            f"lineage unavailable: {lineage_response.status_code} "
            f"{lineage_response.text[:200]}"
        )
        graph = lineage_response.json()
        assert graph["root_id"] == dataset_id

        extraction = next(
            (
                n
                for n in graph["nodes"]
                if n["id"] == dataset_id and n["type"] == "dataset"
            ),
            None,
        )
        assert extraction is not None, (
            f"the extraction is not a dataset node of its own lineage: "
            f"{[n['id'] for n in graph['nodes']]}"
        )
        assert extraction.get("transformation") == TEXT_EXTRACTION_TRANSFORMATION, (
            f"the extraction node does not carry the text-extraction transformation "
            f"({TEXT_EXTRACTION_TRANSFORMATION!r}); got {extraction.get('transformation')!r} "
            f"— the explorer would find no extraction to open the document from"
        )

        # An edge path document -> invocation -> extraction, ending at the
        # uploaded file, which is a BLOB node.
        assert _document_behind(graph, dataset_id) == [document["id"]], (
            f"no edge path from the uploaded document through the invocation to "
            f"the extraction. nodes={[(n['id'], n['type'], n.get('structure')) for n in graph['nodes']]} "
            f"edges={[(e['source'], e['target']) for e in graph['edges']]}"
        )

        # Citations: the same real dataset, through the gateway-qualified tool
        # name and Xylem's real catalogue lookup, storage-scope check and
        # lineage walk. The unit tests build their own parquet and patch the
        # read, so only this step shows ResolveCitations accepts what
        # AnalyzeDocument actually wrote. The block is one that carries the
        # sentinel, so the assertion is about *that* region of the document.
        cited = next(
            r
            for r in layout_rows
            if "40199" in (r.get("text") or "") and (r.get("bbox_width") or 0) > 0
        )
        invented = f"not-a-block-{uuid.uuid4().hex}"

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            resolved = await session.call_tool(
                name="xylem-workspace_ResolveCitations",
                arguments={
                    "dataset_id": dataset_id,
                    "block_ids": [cited["block_id"], invented],
                },
            )
            assert not resolved.isError, (
                f"ResolveCitations failed: {get_all_mcp_text(resolved)}"
            )
            resolution = json.loads(get_mcp_text(resolved))

            [citation] = resolution["citations"]
            assert citation["block_id"] == cited["block_id"]
            assert citation["dataset_id"] == dataset_id
            assert citation["document_id"] == document["id"]
            assert citation["document_title"] == document["title"]
            assert citation["page"] == cited["page"] == 1
            assert "40199" in citation["text"]
            # The geometry is the row's own (clamped to the page, so compare
            # origin and extent, not a recomputed box).
            bbox = citation["bbox"]
            assert bbox["left"] == pytest.approx(cited["bbox_left"], abs=1e-4)
            assert bbox["top"] == pytest.approx(cited["bbox_top"], abs=1e-4)
            assert 0 < bbox["width"] <= 1
            assert 0 < bbox["height"] <= 1

            # An id the model made up is refused, not resolved to anything.
            assert [r["block_id"] for r in resolution["rejected"]] == [invented], (
                f"expected only the invented id rejected, got "
                f"{resolution['rejected']!r}"
            )

            # A dataset id that is not in this workspace is a tool error, not a
            # resolution — the same answer an unreadable one gets.
            unknown = await session.call_tool(
                name="xylem-workspace_ResolveCitations",
                arguments={
                    "dataset_id": f"no-such-dataset-{uuid.uuid4().hex}",
                    "block_ids": [cited["block_id"]],
                },
            )
            assert unknown.isError, (
                f"a dataset outside the workspace resolved: {get_all_mcp_text(unknown)}"
            )

    async def test_the_sdks_document_handle_is_accepted(
        self,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        uploaded_pdf: dict,
        tracked_datasets,
    ) -> None:
        """``documents.analyze`` calls AnalyzeDocument through the REST invoke
        path the SDK uses, with a ``workspace.find`` handle dumped to a ref
        dict rather than a bare id; Xylem resolves it and the worker extracts."""
        handle = {
            key: uploaded_pdf[key]
            for key in ("id", "workspace_id", "title", "structure", "mime_type")
            if uploaded_pdf.get(key)
        }

        response = await authenticated_client.post(
            f"{xylem_url}/gateway/tools/roots-text-documents/AnalyzeDocument/invoke",
            json={
                "arguments": {
                    "document": handle,
                    "output_title": f"SDK handle blocks {uuid.uuid4().hex[:8]}",
                },
                "tool_call_meta": {
                    "execution_id": f"integ-sdk-handle-{uuid.uuid4().hex[:8]}",
                    "workspace_id": workspace_id,
                    "tool_call_id": f"sdk-handle-{uuid.uuid4().hex[:8]}",
                    "tool_name": "roots-text-documents_AnalyzeDocument",
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=180.0,
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert not body.get("is_error"), body
        artifact = body.get("artifact") or {}
        assert artifact.get("id"), f"AnalyzeDocument produced no dataset: {body}"
        tracked_datasets.track(workspace_id, artifact["id"])
        _, found_location, _ = await poll_for_dataset_completion(
            authenticated_client,
            xylem_url,
            artifact["id"],
            workspace_id,
            MAX_POLL_ATTEMPTS,
        )
        assert found_location, f"{artifact['id']} never registered in the catalogue"

    async def test_multi_page_pdf_keeps_original_page_numbers(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        uploaded_multi_page_pdf: dict,
        tracked_datasets,
    ) -> None:
        """A 3-page PDF is split, accepted by Textract, and paged correctly.

        The connector cuts the PDF into single-page PDFs with pypdf and calls
        AnalyzeDocument once per page. The unit tests mock Textract, so only
        this case checks that Textract accepts what the splitter produces.
        Every single-page response reports ``Page = 1``, so the assertions
        are that the persisted ``page`` column is {1, 2, 3} and that each
        page's own text sits on its own page.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }
        output_title = f"Multi-page blocks {uuid.uuid4().hex[:8]}"

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            result = await session.call_tool(
                name="roots-text-documents_AnalyzeDocument",
                arguments={
                    "document": uploaded_multi_page_pdf["id"],
                    "output_title": output_title,
                    "feature_types": ["TABLES", "FORMS"],
                },
            )
            if result.isError:
                pytest.fail(f"AnalyzeDocument failed: {get_all_mcp_text(result)}")

            dataset_id = persisted_dataset_id(result)
            assert dataset_id is not None, (
                f"AnalyzeDocument response carried no dataset id. "
                f"Content: {[t[:200] for t in get_all_mcp_text(result)]}"
            )
            tracked_datasets.track(workspace_id, dataset_id)

            _, found_location, _ = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )
            if not found_location:
                pytest.fail(
                    f"Dataset {dataset_id} never registered in the catalogue "
                    f"after {MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s."
                )

        data_response = await authenticated_client.get(
            f"{xylem_url}/object/{dataset_id}/data",
            headers={"X-Fangorn-Workspace": workspace_id},
            params={"limit": 500},
        )
        assert data_response.status_code == 200, (
            f"data unavailable: {data_response.status_code}"
        )
        rows = data_response.json()["data"]

        assert {r.get("page") for r in rows} == {1, 2, 3}, (
            f"expected pages {{1, 2, 3}}, got {sorted({r.get('page') for r in rows})}"
        )

        line_text_by_page: dict[int, str] = {}
        for row in rows:
            if row.get("block_type") == "LINE":
                page = row["page"]
                line_text_by_page[page] = (
                    f"{line_text_by_page.get(page, '')} {row.get('text') or ''}"
                )

        # Each page's own marker is on that page, and on no other: a page
        # number that was never remapped would put every line on page 1.
        markers = {1: "11111", 2: "22222", 3: "33333"}
        for page, marker in markers.items():
            assert marker in line_text_by_page.get(page, ""), (
                f"page {page}'s marker {marker} is not in that page's LINE rows. "
                f"Got: {line_text_by_page!r}"
            )
            for other, text in line_text_by_page.items():
                if other != page:
                    assert marker not in text, (
                        f"page {page}'s marker {marker} also appears on page "
                        f"{other}: {text[:200]!r}"
                    )
