"""Tests for the inline-rows boundary.

A tool's FULL result rows must reach the code-native SDK while staying OUT of

* ``response.content`` — the blocks that become the LLM's context, and
* the persisted catalogue record — which holds references, never row data.

Neither may depend on the catalogue write, which is best-effort:
``_persist_labeled_dataset`` swallows any failure and returns ``None``. So these
drive the real conversion path, with persistence forced to both outcomes.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.types import Annotations, CallToolResult, TextContent

from fangorn.heartwood.enums import ContentLabels
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.models import ToolInvocationResult
from fangorn.xylem.domain.exceptions import ResultRegistrationError
from fangorn.xylem.domain.models import ToolResultPersistence
from fangorn.xylem.domain.services.invocation import (
    InvocationService,
    _parse_inline_rows,
)

_ROWS = [{"day": "2024-01-01", "n": 53}, {"day": "2024-01-02", "n": 61}]
_SECRET = "000-00-0000"


@pytest.fixture
def artifact() -> dict:
    """A persisted-dataset artifact projection (what the catalogue registered)."""
    return {"id": "res-1", "title": "Query Result", "size": 2}


def _block(text: str, label: str) -> TextContent:
    return TextContent(
        type="text",
        text=text,
        annotations=Annotations(audience=["user"], label=label),
    )


def _worker_result(
    *, rows: str | None = None, dataset: bool = True, preview: bool = True
):
    """A worker result shaped like RunSQLQuery's.

    THREE blocks, not two: ``WorkspaceObject.to_mcp_response()`` emits PREVIEW
    and DATASET, and the tool appends DATA after it. The count decides which
    ``to_serializable()`` branch runs, and so whether the agent gets a handle
    carrying ``id`` or an ``{"items": [...]}`` wrapper without one.
    """
    content = []
    if preview:
        content.append(
            _block("Query returned 2 rows, 2 columns.", ContentLabels.PREVIEW.value)
        )
    if dataset:
        content.append(
            _block(
                json.dumps({"id": "res-1", "title": "Query Result"}),
                ContentLabels.DATASET.value,
            )
        )
    if rows is not None:
        content.append(_block(rows, ContentLabels.DATA.value))
    return CallToolResult(content=content, isError=False)


async def _finalize(result, *, persisted=None, persist_error=None):
    """Run the real conversion path with persistence forced to an outcome."""
    service = InvocationService(
        registry_service=MagicMock(),
        connector=MagicMock(),
        catalogue=None,
        resolver=MagicMock(),
        persister=SimpleNamespace(
            persist=AsyncMock(return_value=persisted, side_effect=persist_error)
        ),
    )
    service.lineage = None
    return await service._finalize_invocation(
        result=result,
        tool=SimpleNamespace(output_schema=None),
        server_id="roots-platform-analytics",
        tool_name="RunSQLQuery",
        context=SimpleNamespace(workspace_id="ws-1"),
        arguments={},
        parent_dataset_ids=[],
        tool_call_meta=None,
    )


def _content_text(response) -> str:
    return "\n".join(c.get_text() or "" for c in response.content)


class TestRowsReachTheSdkAndNotTheModel:
    async def test_rows_land_on_the_response_for_the_sdk(self, artifact):
        response = await _finalize(
            _worker_result(rows=json.dumps(_ROWS)),
            persisted=ToolResultPersistence(
                datastore_ref="res-1",
                artifact=artifact,
                result_summary=[{"type": "text", "text": "receipt"}],
            ),
        )

        assert response.data == _ROWS
        assert response.to_serializable()["data"] == _ROWS
        assert response.to_serializable()["id"] == "res-1"

    async def test_rows_never_reach_the_llm_content(self, artifact):
        response = await _finalize(
            _worker_result(rows=json.dumps([{"ssn": _SECRET}])),
            persisted=ToolResultPersistence(
                datastore_ref="res-1",
                artifact=artifact,
                preview=[{"type": "text", "text": "rows: 2024-01-01=53, ..."}],
                result_summary=[{"type": "text", "text": "receipt"}],
            ),
        )

        blob = _content_text(response)
        assert _SECRET not in blob
        assert [c.get_text() for c in response.content] == [
            "rows: 2024-01-01=53, ...",
            "receipt",
        ]

    async def test_the_artifact_projection_stays_row_free(self, artifact):
        """The catalogue record was written from this dict; rows must not enter it."""
        response = await _finalize(
            _worker_result(rows=json.dumps(_ROWS)),
            persisted=ToolResultPersistence(
                datastore_ref="res-1",
                artifact=artifact,
                result_summary=[{"type": "text", "text": "receipt"}],
            ),
        )

        assert "data" not in response.artifact
        assert "data" not in artifact

        serialized = response.to_serializable()

        assert serialized["data"] == _ROWS
        assert "data" not in response.artifact


class TestAFailedCatalogueWriteLosesNothingAndLeaksNothing:
    """A transient database error must cost neither the rows nor their containment."""

    async def test_rows_still_reach_the_response(self):
        response = await _finalize(
            _worker_result(rows=json.dumps(_ROWS)), persisted=None
        )

        assert response.persisted is False
        assert response.data == _ROWS
        assert response.to_serializable()["data"] == _ROWS

    async def test_the_serialized_handle_carries_no_id_without_an_artifact(self):
        """Known gap, pinned so it cannot change silently.

        A real producer emits PREVIEW + DATASET + DATA, so two blocks survive the
        strip and ``to_serializable()`` takes its multi-block branch — which does
        not parse the DATASET JSON, so no ``id`` reaches the top level. The rows are
        there, but ``_frame_sql_result`` bails on a handle with no ``id`` and hands
        the dict back unframed, so ``analytics.sql()`` yields a dict rather than a
        DataFrame on this path.

        Closing it means either teaching the consumer to frame rows without an id
        or promoting the dataset block in the multi-block branch. Both are consumer
        or contract changes. Asserted here rather than left implicit because the
        success path looks identical.
        """
        response = await _finalize(
            _worker_result(rows=json.dumps(_ROWS)), persisted=None
        )
        serialized = response.to_serializable()

        assert serialized["data"] == _ROWS
        assert "id" not in serialized
        assert "items" in serialized

    async def test_rows_still_do_not_reach_the_model(self):
        response = await _finalize(
            _worker_result(rows=json.dumps([{"ssn": _SECRET}])), persisted=None
        )

        blob = _content_text(response)
        assert _SECRET not in blob
        # The handle the agent needs is still there — only DATA is withheld.
        assert "res-1" in blob


class TestNoDataBlock:
    async def test_a_tool_that_does_not_inline_reports_no_rows(self, artifact):
        response = await _finalize(
            _worker_result(rows=None),
            persisted=ToolResultPersistence(
                datastore_ref="ds-9",
                artifact=artifact,
                result_summary=[{"type": "text", "text": "receipt"}],
            ),
        )

        assert response.data is None
        assert "data" not in response.to_serializable()

    async def test_an_empty_row_list_is_honored_not_treated_as_absent(self, artifact):
        """A query that legitimately returned zero rows must still hand the SDK
        an empty list — a falsy check here would make the SDK raise its
        "rows withheld / too large" error on an empty result."""
        response = await _finalize(
            _worker_result(rows="[]"),
            persisted=ToolResultPersistence(datastore_ref="res-0", artifact=artifact),
        )

        assert response.data == []
        assert response.to_serializable()["data"] == []

    async def test_only_the_data_label_is_filtered(self):
        """Guard against over-stripping: PREVIEW and DATASET both survive."""
        response = await _finalize(
            _worker_result(rows=json.dumps(_ROWS)), persisted=None
        )

        texts = [c.get_text() for c in response.content]
        assert len(texts) == 2
        assert any("Query returned" in t for t in texts), "preview kept"
        assert any("Query Result" in t for t in texts), "dataset handle kept"


class TestAMalformedBlockIsStillContained:
    """Containment must not depend on the payload parsing.

    The strip and the parse are separate halves of the same pass. Testing the
    parser in isolation says nothing about what reached ``content``, which is the
    leak-relevant half — a block whose rows we could not read is exactly the one
    that must not fall through to the model.
    """

    async def test_an_unparseable_block_is_dropped_from_content(self):
        response = await _finalize(
            _worker_result(rows=f"not json but contains {_SECRET}"), persisted=None
        )

        assert response.data is None
        assert _SECRET not in _content_text(response)

    async def test_a_wrong_shaped_block_is_dropped_from_content(self):
        response = await _finalize(
            _worker_result(rows=f'{{"ssn": "{_SECRET}"}}'), persisted=None
        )

        assert response.data is None
        assert _SECRET not in _content_text(response)

    async def test_a_later_malformed_block_cannot_discard_good_rows(self):
        """First DATA block wins; every one of them is still stripped.

        Two blocks is not a shape any producer emits today, so the point is that
        the choice is stated rather than incidental: reassigning per block would
        let a trailing malformed block throw away rows already read.
        """
        result = CallToolResult(
            content=[
                _block(
                    json.dumps({"id": "res-1", "title": "Query Result"}),
                    ContentLabels.DATASET.value,
                ),
                _block(json.dumps(_ROWS), ContentLabels.DATA.value),
                _block(f"not json {_SECRET}", ContentLabels.DATA.value),
            ],
            isError=False,
        )

        response = await _finalize(result, persisted=None)

        assert response.data == _ROWS
        assert _SECRET not in _content_text(response)
        assert len(response.content) == 1  # both DATA blocks gone


class TestInlineRowParsing:
    """A block that is not a list of records must be dropped, not passed on.

    The wire contract is a JSON array of objects; consumers do
    ``pd.DataFrame(records)``. Handing on a scalar or a bare string would build a
    frame of a shape no caller expects, which is worse than no rows at all.
    """

    def test_a_record_array_parses(self):
        rows, problem = _parse_inline_rows(_block(json.dumps(_ROWS), "data"))
        assert rows == _ROWS
        assert problem is None

    def test_unparseable_json_reports_a_problem(self):
        rows, problem = _parse_inline_rows(_block("not json", "data"))
        assert rows is None
        assert "unparseable" in problem

    def test_a_non_list_payload_reports_a_problem(self):
        rows, problem = _parse_inline_rows(_block('{"n": 1}', "data"))
        assert rows is None
        assert "not a list of records" in problem

    def test_a_list_of_scalars_reports_a_problem(self):
        rows, problem = _parse_inline_rows(_block("[1, 2, 3]", "data"))
        assert rows is None
        assert "not a list of records" in problem

    def test_an_empty_block_is_not_a_problem(self):
        """Nothing to carry and nothing wrong — no operator-facing warning."""
        assert _parse_inline_rows(_block("", "data")) == (None, None)


class TestApplyPersistenceNoLongerTouchesRows:
    """The fold owns the catalogue's record, not the tool's output."""

    def test_the_fold_leaves_data_alone(self, artifact):
        response = ToolInvocationResult(content=[], data=_ROWS)

        InvocationService._apply_persistence(
            response,
            ToolResultPersistence(datastore_ref="res-1", artifact=artifact),
        )

        assert response.data == _ROWS
        assert response.artifact == artifact
        assert "data" not in response.artifact

    def test_the_fold_still_marks_persistence(self, artifact):
        response = ToolInvocationResult(content=[])

        InvocationService._apply_persistence(
            response,
            ToolResultPersistence(datastore_ref="res-1", artifact=artifact),
        )

        assert response.persisted is True
        assert response.datastore_ref == "res-1"


class TestRegistrationFailureIsNotPresentedAsSuccess:
    """A dataset the catalogue could not record must not reach the agent as usable."""

    @pytest.mark.asyncio
    async def test_failed_registration_is_an_error_with_no_id_or_rows(self):
        response = await _finalize(
            _worker_result(rows=json.dumps(_ROWS)),
            persist_error=ResultRegistrationError("res-1", "db down"),
        )

        assert response.is_error is True
        assert response.error_code == "SERVICE_UNAVAILABLE"
        assert response.persisted is False
        assert response.datastore_ref is None
        assert response.artifact is None
        assert response.data is None
        assert "res-1" in response.error_message  # says which one failed
        assert "could not register" in response.get_text_content().lower()

    @pytest.mark.asyncio
    async def test_malformed_payload_is_not_retryable(self):
        response = await _finalize(
            _worker_result(),
            persist_error=ResultRegistrationError(
                "res-1", "bad payload", ErrorCode.INVOCATION_ERROR
            ),
        )

        assert response.is_error is True
        assert response.error_code == "INVOCATION_ERROR"

    @pytest.mark.asyncio
    async def test_other_persist_failures_still_pass_the_content_through(self):
        """An image/document store outage must not wipe a valid tool output."""
        response = await _finalize(_worker_result(), persist_error=OSError("boom"))

        assert response.is_error is False
        assert "Query returned 2 rows" in response.get_text_content()
