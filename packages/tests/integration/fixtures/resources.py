"""Resource fixtures that create and clean up test resources.

This module provides fixtures that create real resources (agents, datasets,
uploaded documents) for use in tests, with automatic cleanup on teardown.
"""

import uuid
from collections.abc import AsyncGenerator
from io import BytesIO

import httpx
import pytest
from fixtures.mcp import get_all_mcp_text, persisted_dataset_id


@pytest.fixture
async def test_agent(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a test agent for use in tests.

    This fixture fails fast if Entmoot is broken, rather than skipping.
    Use this instead of creating agents inline with runtime skips.
    """
    agent_data = {
        "id": f"fixture-agent-{unique_id}",
        "name": f"Fixture Agent {unique_id}",
        "description": "Agent created by test fixture",
        "system_prompt": "You are a helpful test agent.",
        "tool_groups": [
            {"name": "xylem-workspace", "description": "Core workspace tools"},
        ],
        "model_id": "us.anthropic.claude-sonnet-4-6",
        "max_iterations": 5,
    }

    response = await authenticated_client.post(
        f"{entmoot_url}/agents",
        json=agent_data,
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 201, (
        f"test_agent fixture setup failed: {response.status_code} {response.text}"
    )

    yield response.json()

    # Cleanup - ignore errors during teardown
    await authenticated_client.delete(
        f"{entmoot_url}/agents/{agent_data['id']}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


async def _create_and_fetch_dataset(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
) -> dict:
    """Create a fixture dataset and return its full metadata.

    Shape: 60 rows, 3 numeric features, a categorical ``region`` target
    with 3 classes of 20 rows each. This is large enough for sklearn
    train/test splits and predictor pod deployment (a 3-row fixture
    memorizes every label and the serving runtime refuses to stand up).
    """
    dataset_id = f"fixture-dataset-{unique_id}"
    # Deterministic, classifiable: region is a linear function of (x, y).
    rows: list[dict[str, object]] = []
    for i in range(60):
        x = (i % 10) - 5
        y = (i // 10) * 2 - 5
        value = float(x * 2 + y)
        if x + y < -3:
            region = "west"
        elif x + y > 3:
            region = "east"
        else:
            region = "center"
        rows.append({"id": i + 1, "x": x, "y": y, "value": value, "region": region})
    create = await client.post(
        f"{xylem_url}/datasets",
        json={
            "dataset_id": dataset_id,
            "source": "integration-test-fixture",
            "title": f"Fixture Dataset {unique_id}",
            "data": rows,
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert create.status_code == 201, (
        f"dataset fixture setup failed: {create.status_code} {create.text}"
    )
    meta = await client.get(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert meta.status_code == 200
    return meta.json()


@pytest.fixture
async def test_dataset(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a test dataset for use in tests. Auto-deleted on teardown."""
    dataset = await _create_and_fetch_dataset(
        authenticated_client, xylem_url, workspace_id, unique_id
    )
    yield dataset
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{dataset['id']}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


@pytest.fixture(scope="session")
def _persistent_dataset_registry() -> list[tuple[str, str]]:
    """Session-scoped list of ``(workspace_id, dataset_id)`` to sweep at end.

    ``persistent_test_dataset`` deliberately outlives its test body (async
    workers may still read it), so it can't clean up at function teardown.
    Instead each created dataset is recorded here and swept once when the
    session ends — see ``_sweep_persistent_datasets``.
    """
    return []


@pytest.fixture(scope="session", autouse=True)
async def _sweep_persistent_datasets(
    _persistent_dataset_registry: list[tuple[str, str]],
    auth_provider,
) -> AsyncGenerator[None, None]:
    """Delete every ``persistent_test_dataset`` this session created, at session end.

    Scope is DELIBERATELY narrow: only the datasets recorded in this session's
    registry. It must NOT sweep the workspace by source/name — CI runs the suite
    as multiple concurrent sessions (component/capability/flows jobs) that SHARE
    a workspace, so a blanket "delete all integration-test-fixture datasets"
    sweep would delete another in-flight job's freshly-seeded datasets (observed:
    the dataset_comparison flow finding its seeds gone mid-run). Per-test
    fixtures clean up their own datasets in teardown; this only mops up the
    persistent ones that intentionally outlive their test body. Best-effort.
    """
    yield
    if not _persistent_dataset_registry:
        return
    from fixtures.services import GATEWAY_URL  # noqa: PLC0415

    xylem_url = f"{GATEWAY_URL}/xylem/api/v1"
    try:
        token = await auth_provider.get_token("admin")
    except Exception:
        return

    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"}, timeout=30.0
    ) as client:
        for ws_id, ds_id in _persistent_dataset_registry:
            try:
                await client.delete(
                    f"{xylem_url}/datasets/{ds_id}",
                    headers={"X-Fangorn-Workspace": ws_id},
                )
            except Exception:
                pass


def catalogue_table_name(meta: dict) -> str:
    """The SQL table name Xylem's dataset resolution hands a roots tool.

    Through the gateway a dataset argument is replaced by the catalogue's
    reference, named ``table_name or title or id`` (``ResolvedDatasetReference``)
    — so SQL over it must use that name, not the dataset id.

    Args:
        meta: The ``GET /datasets/{id}`` body.
    """
    return meta.get("table_name") or meta.get("title") or meta["id"]


async def fetch_persisted_object(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    result,
) -> dict:
    """The catalogue record of a passthrough tool's persisted output.

    The record carries everything the tool's WorkspaceObject did (``id``,
    ``workspace_id``, ``location``, ``structure``, ``mime_type``,
    ``dimensions``, ``status``), as Xylem registered it.

    Args:
        client: An authenticated client for the caller.
        xylem_url: The Xylem service API base.
        workspace_id: The workspace the call ran in.
        result: The tool's ``CallToolResult`` from a passthrough session.

    Returns:
        The ``GET /datasets/{id}`` body.
    """
    dataset_id = persisted_dataset_id(result)
    assert dataset_id, (
        "Xylem persisted no output for this call; content: "
        f"{' | '.join(get_all_mcp_text(result))[:500]}"
    )
    response = await client.get(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 200, (
        f"Persisted output {dataset_id} not readable: "
        f"{response.status_code} {response.text}"
    )
    return response.json()


class DatasetTracker:
    """Records datasets a test creates so they're deleted at teardown (#579).

    Tests that create datasets INLINE (a direct ``POST /datasets`` rather than
    the ``test_dataset`` fixture) should register each id here so it doesn't
    accumulate in the shared review workspace — unbounded accumulation is what
    slowed the dataset listing on review5. Deletion is best-effort and per
    (workspace, dataset) so it never touches another concurrent job's data.

    Usage::

        async def test_x(authenticated_client, xylem_url, workspace_id,
                         tracked_datasets):
            ds_id = tracked_datasets.track(workspace_id, "my-ds")
            await authenticated_client.post(f"{xylem_url}/datasets",
                json={"dataset_id": ds_id, ...},
                headers={"X-Fangorn-Workspace": workspace_id})
            # ... assertions; no manual delete needed
    """

    def __init__(self) -> None:
        self._ids: list[tuple[str, str]] = []

    def track(self, workspace_id: str, dataset_id: str) -> str:
        """Register a (workspace, dataset) for teardown deletion; returns the id."""
        self._ids.append((workspace_id, dataset_id))
        return dataset_id

    def track_output(self, workspace_id: str, result: object) -> str | None:
        """Register the dataset Xylem's passthrough persisted a tool output under.

        Every tool call through the gateway MCP (``RunSQLQuery`` counts included)
        registers its output in the caller's workspace, so a test that calls a
        roots tool tracks each result here.

        Args:
            workspace_id: The workspace the call ran in.
            result: The tool's ``CallToolResult`` from a passthrough session.

        Returns:
            The dataset id, or ``None`` when the call persisted nothing.
        """
        dataset_id = persisted_dataset_id(result)
        if dataset_id:
            self.track(workspace_id, dataset_id)
        return dataset_id

    @property
    def tracked(self) -> list[tuple[str, str]]:
        return list(self._ids)


@pytest.fixture
async def tracked_datasets(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
) -> AsyncGenerator[DatasetTracker, None]:
    """Function-scoped dataset tracker with best-effort delete on teardown (#579).

    For inline-created datasets. Deletes only the exact ids the test registered
    (never a by-source/name sweep), so it's safe under the concurrent,
    workspace-sharing CI jobs (see _sweep_persistent_datasets for why blanket
    sweeps are unsafe).
    """
    tracker = DatasetTracker()
    yield tracker
    for ws_id, ds_id in tracker.tracked:
        try:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{ds_id}",
                headers={"X-Fangorn-Workspace": ws_id},
            )
        except Exception:
            pass


@pytest.fixture
async def persistent_test_dataset(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
    _persistent_dataset_registry: list[tuple[str, str]],
) -> dict:
    """Create a test dataset that survives test teardown.

    Use for tests that trigger async worker code (e.g. capability builds) —
    the worker may access the dataset long after the test body returns
    and the normal ``test_dataset`` teardown would race. The dataset is
    registered for a session-end sweep (``_sweep_persistent_datasets``)
    so it does not leak in S3.
    """
    dataset = await _create_and_fetch_dataset(
        authenticated_client, xylem_url, workspace_id, unique_id
    )
    _persistent_dataset_registry.append((workspace_id, dataset["id"]))
    return dataset


# =============================================================================
# Uploaded documents (AnalyzeDocument and documents.analyze)
# =============================================================================

# Rendered into the PDF and asserted back out of the persisted LINE blocks.
# Distinctive enough that a match cannot be coincidence, and plain enough that
# OCR cannot reasonably disagree about it.
PDF_HEADING = "FANGORN TEXT ANALYSIS FIXTURE"
PDF_SENTINEL = "Sentinel value 40199 alpha"

# Multi-page fixture: distinct text per page, so the test can tell which page a
# line came from. The page-3 marker appears nowhere else.
MULTI_PAGE_PDF_LINES = {
    1: "Page one carries the alpha marker 11111",
    2: "Page two carries the bravo marker 22222",
    3: "Page three carries the charlie marker 33333",
}


def build_single_page_pdf() -> bytes:
    """Render a one-page PDF carrying known text.

    Uses matplotlib's PDF backend. It is not a roots dependency — it comes in
    via ``fangorn.roots.geospatial.science``, so it is present in the workspace venv these
    tests run from without adding a new declaration anywhere. A vector-text
    PDF is deliberate: Textract reads embedded text directly, which keeps the
    assertion about our persist path rather than about OCR accuracy on a
    rasterized scan.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig = plt.figure(figsize=(8.5, 11))
    fig.text(0.1, 0.85, PDF_HEADING, fontsize=20)
    fig.text(0.1, 0.75, PDF_SENTINEL, fontsize=14)
    fig.text(0.1, 0.65, "Line three of the fixture document.", fontsize=14)

    buffer = BytesIO()
    fig.savefig(buffer, format="pdf")
    plt.close(fig)
    return buffer.getvalue()


def build_multi_page_pdf() -> bytes:
    """Render a PDF with one known line of text per page."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages

    buffer = BytesIO()
    with PdfPages(buffer) as pdf:
        for page, line in MULTI_PAGE_PDF_LINES.items():
            fig = plt.figure(figsize=(8.5, 11))
            fig.text(0.1, 0.85, f"FANGORN MULTI PAGE FIXTURE {page}", fontsize=20)
            fig.text(0.1, 0.75, line, fontsize=14)
            pdf.savefig(fig)
            plt.close(fig)
    return buffer.getvalue()


PARQUET_MIME = "application/vnd.apache.parquet"


async def upload_object(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    *,
    body: bytes,
    title: str,
    description: str,
    mime_type: str,
    structure: str,
    delete_on_failure: bool = False,
) -> dict:
    """Upload bytes through the presigned flow and return the catalogue entry.

    Two steps, matching ``xylem/api/rest/routes/upload.py``: presign a scoped
    PUT, then register the uploaded bytes. The caller sets ``mime_type`` here
    because ``POST /object/register`` has no field to set it with, and the
    text-analysis tools reject anything outside ``SUPPORTED_MIME_TYPES``.

    ``delete_on_failure`` removes the catalogue entry (and its S3 object) when
    a step after the presign fails. It deletes through ``/datasets``, so it is
    for ``structured`` uploads; a blob is deleted through ``/object`` by its
    caller.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    presign = await client.post(
        f"{xylem_url}/upload/presign",
        headers=headers,
        json={
            "title": title,
            "mime_type": mime_type,
            "structure": structure,
            "description": description,
        },
    )
    assert presign.status_code == 201, (
        f"presign failed: {presign.status_code} {presign.text[:300]}"
    )
    presigned = presign.json()
    object_id = presigned["ref"]["id"]

    try:
        # Straight to S3 — no workspace headers, and deliberately not the
        # authenticated client: the presigned URL carries its own credentials
        # and an Authorization header alongside them is rejected as a double
        # signature. Content-Type is part of the signature, so it must match.
        async with httpx.AsyncClient(timeout=60.0) as raw:
            put = await raw.put(
                presigned["upload_url"],
                content=body,
                headers={"Content-Type": mime_type},
            )
        assert put.status_code in (200, 204), (
            f"presigned PUT failed: {put.status_code} {put.text[:300]}"
        )

        complete = await client.post(
            f"{xylem_url}/upload/complete",
            headers=headers,
            json={"id": object_id},
        )
        assert complete.status_code == 200, (
            f"upload/complete failed: {complete.status_code} {complete.text[:300]}"
        )

        # /upload/complete answers a WorkspaceRef, which deliberately carries
        # no storage path; the catalogue entry still does.
        registered = await client.get(
            f"{xylem_url}/datasets/{object_id}", headers=headers
        )
        assert registered.status_code == 200, (
            f"reading the uploaded object failed: {registered.status_code} "
            f"{registered.text[:300]}"
        )
        return registered.json()
    except BaseException as original:
        if delete_on_failure:
            gone = await client.delete(
                f"{xylem_url}/datasets/{object_id}", headers=headers
            )
            if gone.status_code not in (200, 202, 204, 404):
                original.add_note(
                    f"orphaned upload {presigned['s3_key']} left behind — "
                    f"delete returned {gone.status_code}"
                )
        raise


async def upload_pdf_blob(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    pdf_bytes: bytes,
    description: str = "Single-page PDF fixture for AnalyzeDocument.",
) -> dict:
    """Upload a PDF as a blob and return its object metadata."""
    return await upload_object(
        client,
        xylem_url,
        workspace_id,
        body=pdf_bytes,
        title=f"Text analysis fixture {uuid.uuid4().hex[:8]}",
        description=description,
        mime_type="application/pdf",
        structure="blob",
    )


async def upload_parquet_dataset(
    xylem_url: str,
    auth_token: str,
    workspace_id: str,
    *,
    body: bytes,
    title: str,
    description: str,
) -> dict:
    """Upload parquet bytes; return the ``{id, location}`` dataset handle.

    The location lands inside the workspace prefix, which is what a predictor's
    guard checks, so tests go through xylem rather than writing S3.
    """
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {auth_token}"}, timeout=60.0
    ) as client:
        entry = await upload_object(
            client,
            xylem_url,
            workspace_id,
            body=body,
            title=title,
            description=description,
            mime_type=PARQUET_MIME,
            structure="structured",
            delete_on_failure=True,
        )
    assert entry["location"].startswith("s3://"), entry["location"]
    return {"id": entry["id"], "location": entry["location"]}


@pytest.fixture
async def uploaded_pdf(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
):
    """Upload the fixture PDF, and delete it on teardown.

    A fixture rather than an inline call so the object is removed even when the
    body fails — with reruns=2 an unguarded upload leaves up to three PDFs in
    the shared workspace every other capability test uses. Objects and datasets
    delete through different endpoints, so the dataset side is handled
    separately by ``tracked_datasets``.
    """
    document = await upload_pdf_blob(
        authenticated_client,
        xylem_url,
        workspace_id,
        build_single_page_pdf(),
    )
    try:
        yield document
    finally:
        try:
            await authenticated_client.delete(
                f"{xylem_url}/object/{document['id']}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
        except Exception:
            # Best-effort, matching DatasetTracker: a cleanup failure must not
            # mask the test's own result.
            pass


@pytest.fixture
async def uploaded_multi_page_pdf(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
):
    """Upload the 3-page fixture PDF, and delete it on teardown."""
    document = await upload_pdf_blob(
        authenticated_client,
        xylem_url,
        workspace_id,
        build_multi_page_pdf(),
        description="Three-page PDF fixture for AnalyzeDocument.",
    )
    try:
        yield document
    finally:
        try:
            await authenticated_client.delete(
                f"{xylem_url}/object/{document['id']}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
        except Exception:
            # Best-effort, as for uploaded_pdf.
            pass
