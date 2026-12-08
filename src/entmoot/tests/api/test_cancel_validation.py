"""Non-LLM HTTP-contract tests for the cancel endpoint (#615).

Exercises the LLM-independent outcomes of ``cancel_execution`` in the execute
route — 404 (unknown execution), 409 (already-terminal), 409 (illegal
transition), and the 200 happy path — none of which need Bedrock. The sibling
regenerate feature has ``test_regenerate_validation.py``; this gives the cancel
endpoint the same coverage so its whole HTTP contract stays exercised even when
``SKIP_LLM_TESTS`` is set.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from fangorn.entmoot.api.routes import execute as execute_route
from fangorn.entmoot.api.routes.execute import cancel_execution, get_execution_status
from fangorn.entmoot.application.lifecycle import IllegalTransitionError
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.heartwood import RequestContext


def _make_context(workspace_id: str = "ws-1") -> RequestContext:
    return RequestContext(
        workspace_id=workspace_id,
        principal_id="user-1",
        auth_token="test-token",
        scopes=["workspace:read"],
    )


def _fake_lifecycle(
    *, status: ExecutionStatus, is_terminal: bool, cancel_error: Exception | None = None
) -> MagicMock:
    lifecycle = MagicMock()
    lifecycle.status = status
    lifecycle.is_terminal = is_terminal
    lifecycle.raw_state = {"user_id": "user-1"}
    if cancel_error is not None:
        lifecycle.request_cancel = AsyncMock(side_effect=cancel_error)
    else:
        lifecycle.request_cancel = AsyncMock()
    return lifecycle


class TestAPersonCancelsOnlyTheirOwnRuns:
    @pytest.mark.asyncio
    async def test_a_colleagues_run_is_not_found(self) -> None:
        lifecycle = _fake_lifecycle(status=ExecutionStatus.RUNNING, is_terminal=False)
        lifecycle.raw_state = {"user_id": "user-colleague"}
        with patch.object(
            execute_route, "_load_lifecycle", AsyncMock(return_value=lifecycle)
        ):
            with pytest.raises(HTTPException) as exc:
                await cancel_execution("exec-1", _make_context(), MagicMock())

        assert exc.value.status_code == 404
        lifecycle.request_cancel.assert_not_awaited()


class TestAColleaguesTurnIsNotReadable:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("state", "is_readable"),
        [
            ({"user_id": "user-1"}, True),
            ({"user_id": "user-colleague"}, False),
            ({"user_id": "user-colleague", "script_id": "script-1"}, True),
        ],
    )
    async def test_status_reads_own_turns_and_every_script_run(
        self, state: dict[str, str], is_readable: bool
    ) -> None:
        lifecycle = _fake_lifecycle(status=ExecutionStatus.RUNNING, is_terminal=False)
        lifecycle.workspace_id = "ws-1"
        lifecycle.response_id = None
        lifecycle.raw_state = state
        with patch.object(
            execute_route.ExecutionLifecycle,
            "from_hash",
            AsyncMock(return_value=lifecycle),
        ):
            if is_readable:
                response = await get_execution_status(
                    "exec-1", _make_context(), MagicMock()
                )
                assert response.execution_id == "exec-1"
            else:
                with pytest.raises(HTTPException) as exc:
                    await get_execution_status("exec-1", _make_context(), MagicMock())
                assert exc.value.status_code == 404


class TestCancelExecutionHTTPContract:
    @pytest.mark.asyncio
    async def test_unknown_execution_propagates_404(self) -> None:
        """_load_lifecycle raises 404 for an unknown/cross-workspace id; the
        route lets it propagate rather than requesting cancel."""
        with patch.object(
            execute_route,
            "_load_lifecycle",
            AsyncMock(
                side_effect=HTTPException(status_code=404, detail="Execution not found")
            ),
        ):
            with pytest.raises(HTTPException) as exc:
                await cancel_execution("exec-missing", _make_context(), MagicMock())

        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_terminal_execution_returns_409(self) -> None:
        """An already-terminal execution is a 409 with an 'already <status>'
        detail — request_cancel is never attempted."""
        lifecycle = _fake_lifecycle(status=ExecutionStatus.COMPLETED, is_terminal=True)
        with patch.object(
            execute_route, "_load_lifecycle", AsyncMock(return_value=lifecycle)
        ):
            with pytest.raises(HTTPException) as exc:
                await cancel_execution("exec-1", _make_context(), MagicMock())

        assert exc.value.status_code == 409
        assert exc.value.detail == "Execution already completed"
        lifecycle.request_cancel.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_illegal_transition_returns_409(self) -> None:
        """A non-terminal execution whose request_cancel races into an illegal
        transition (e.g. it just finished) surfaces a 409, not a 500."""
        lifecycle = _fake_lifecycle(
            status=ExecutionStatus.CANCELLING,
            is_terminal=False,
            cancel_error=IllegalTransitionError(
                "exec-1", ExecutionStatus.CANCELLING, ExecutionStatus.CANCELLING
            ),
        )
        with patch.object(
            execute_route, "_load_lifecycle", AsyncMock(return_value=lifecycle)
        ):
            with pytest.raises(HTTPException) as exc:
                await cancel_execution("exec-1", _make_context(), MagicMock())

        assert exc.value.status_code == 409
        assert exc.value.detail == "Execution already cancelling"

    @pytest.mark.asyncio
    async def test_happy_path_returns_cancel_response(self) -> None:
        """A running execution transitions and returns a CancelResponse
        carrying the post-transition status."""
        lifecycle = _fake_lifecycle(
            status=ExecutionStatus.CANCELLING, is_terminal=False
        )
        with patch.object(
            execute_route, "_load_lifecycle", AsyncMock(return_value=lifecycle)
        ):
            result = await cancel_execution("exec-1", _make_context(), MagicMock())

        lifecycle.request_cancel.assert_awaited_once()
        assert result.execution_id == "exec-1"
        assert result.status == ExecutionStatus.CANCELLING
        assert result.message == "Cancellation requested"


def _status_lifecycle(*, raw_state: dict) -> MagicMock:
    lifecycle = MagicMock()
    lifecycle.status = ExecutionStatus.COMPLETED
    lifecycle.is_terminal = True
    lifecycle.raw_state = raw_state
    return lifecycle


class TestGetExecutionStatusOutputRefs:
    """GET /status projects the produced-dataset refs a script run harvested.

    The refs are JSON-encoded onto the completed hash by lifecycle.complete;
    the route decodes them back so scripts.invoke's ScriptRunResult exposes
    run.output/.outputs. Malformed JSON must degrade to None, not 500 the poll.
    """

    @pytest.mark.asyncio
    async def test_output_refs_round_trip_from_hash(self) -> None:
        import json

        lifecycle = _status_lifecycle(
            raw_state={
                "status": "completed",
                "execution_type": "script",
                "script_id": "script-1",
                "output_refs": json.dumps([{"id": "ds-1", "title": "latest"}]),
            }
        )
        with patch.object(
            execute_route, "_load_lifecycle", AsyncMock(return_value=lifecycle)
        ):
            result = await get_execution_status("exec-1", _make_context(), MagicMock())

        assert result.output_refs == [{"id": "ds-1", "title": "latest"}]

    @pytest.mark.asyncio
    async def test_malformed_output_refs_degrade_to_none(self) -> None:
        lifecycle = _status_lifecycle(
            raw_state={"status": "completed", "output_refs": "not-json"}
        )
        with patch.object(
            execute_route, "_load_lifecycle", AsyncMock(return_value=lifecycle)
        ):
            result = await get_execution_status("exec-1", _make_context(), MagicMock())

        assert result.output_refs is None

    @pytest.mark.asyncio
    async def test_missing_output_refs_is_none(self) -> None:
        lifecycle = _status_lifecycle(raw_state={"status": "completed"})
        with patch.object(
            execute_route, "_load_lifecycle", AsyncMock(return_value=lifecycle)
        ):
            result = await get_execution_status("exec-1", _make_context(), MagicMock())

        assert result.output_refs is None
