"""Integration tests for script (plans-as-code) execution.

These tests require real services running (make dev + make port-forward). They
validate the full lifecycle: persist a flat script row → submit → poll → verify
events. The "model-template" concept is unified into scripts now — a
template is just a code script the executor runs deterministically.

Markers:
    component: Single-service tests with authentication.
"""

from __future__ import annotations

import pytest

from .conftest import (
    fetch_events,
    poll_until_terminal,
    store_script,
    submit_script_execution,
)

pytestmark = [pytest.mark.component, pytest.mark.asyncio]


class TestTemplateSubmission:
    async def test_template_submission_returns_202(
        self,
        authenticated_client,
        entmoot_url,
        workspace_id,
        auth_token,
        template_plan,
        script_registry,
    ):
        """POST /executions with type=script and a persisted script returns 202."""
        script_id = await store_script(
            authenticated_client, entmoot_url, workspace_id, template_plan, auth_token
        )
        script_registry.append(script_id)
        execution_id = await submit_script_execution(
            authenticated_client,
            entmoot_url,
            workspace_id,
            script_id,
            auth_token=auth_token,
        )
        assert execution_id
        assert len(execution_id) > 5


class TestTemplateLifecycle:
    async def test_template_runs_to_completion(
        self,
        authenticated_client,
        entmoot_url,
        workspace_id,
        auth_token,
        template_plan,
        script_registry,
    ):
        """Submit script, poll until completed."""
        script_id = await store_script(
            authenticated_client, entmoot_url, workspace_id, template_plan, auth_token
        )
        script_registry.append(script_id)
        execution_id = await submit_script_execution(
            authenticated_client,
            entmoot_url,
            workspace_id,
            script_id,
            auth_token=auth_token,
        )
        state = await poll_until_terminal(
            authenticated_client, entmoot_url, workspace_id, execution_id, auth_token
        )
        assert state.get("status") == "completed", (
            f"Script did not complete. Status: {state.get('status')}, "
            f"error: {state.get('error', 'none')}"
        )

    async def test_template_events_stream_correctly(
        self,
        authenticated_client,
        entmoot_url,
        workspace_id,
        auth_token,
        template_plan,
        script_registry,
    ):
        """SSE stream produces the script's stdout as content + a ResponseEndEvent.

        The flat-script executor runs the whole code body in one sandbox pass and
        emits the captured stdout as a single ContentEvent (not per-node step
        headers — there are no nodes now). So we assert the script's printed
        output appears in the content and the run ends ``completed``.
        """
        script_id = await store_script(
            authenticated_client, entmoot_url, workspace_id, template_plan, auth_token
        )
        script_registry.append(script_id)
        execution_id = await submit_script_execution(
            authenticated_client,
            entmoot_url,
            workspace_id,
            script_id,
            auth_token=auth_token,
        )
        await poll_until_terminal(
            authenticated_client, entmoot_url, workspace_id, execution_id, auth_token
        )
        events = await fetch_events(
            authenticated_client, entmoot_url, workspace_id, execution_id, auth_token
        )

        content_events = [e for e in events if e.get("type") == "content"]
        assert content_events, f"No content events emitted. Got: {events}"

        # The code prints result=4 and 'verified' — both must surface in stdout.
        content_texts = " ".join(e.get("content", "") for e in content_events)
        assert "result=4" in content_texts
        assert "verified" in content_texts

        # Terminal event
        end_events = [e for e in events if e.get("type") == "response_end"]
        assert len(end_events) == 1
        assert end_events[0].get("status") == "completed"


class TestTemplateFailure:
    async def test_template_failure_surfaces_real_traceback(
        self,
        authenticated_client,
        entmoot_url,
        workspace_id,
        auth_token,
        failing_template_plan,
        script_registry,
    ):
        """A script that raises → step-1 stdout + real-traceback error + failed.

        The #372 contract: the terminal event carries the actual Python exception,
        not an opaque 'Step failed'. A ZeroDivisionError body must surface as a
        failed run whose error names the real cause.
        """
        script_id = await store_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            failing_template_plan,
            auth_token,
        )
        script_registry.append(script_id)
        execution_id = await submit_script_execution(
            authenticated_client,
            entmoot_url,
            workspace_id,
            script_id,
            auth_token=auth_token,
        )
        state = await poll_until_terminal(
            authenticated_client, entmoot_url, workspace_id, execution_id, auth_token
        )
        assert state.get("status") == "failed"

        events = await fetch_events(
            authenticated_client, entmoot_url, workspace_id, execution_id, auth_token
        )

        # The code before the error ran (printed x=1).
        content_events = [e for e in events if e.get("type") == "content"]
        content_texts = " ".join(e.get("content", "") for e in content_events)
        assert "x=1" in content_texts

        # Error event carries the real exception (ZeroDivisionError / division).
        error_events = [e for e in events if e.get("type") == "error"]
        assert len(error_events) >= 1
        err_blob = " ".join(e.get("message", "") for e in error_events) + str(
            state.get("error", "")
        )
        assert "ZeroDivisionError" in err_blob or "division by zero" in err_blob, (
            f"Terminal error lacks the real traceback (opaque error?): {err_blob}"
        )

    async def test_template_with_invalid_params_fails_cleanly(
        self,
        authenticated_client,
        entmoot_url,
        workspace_id,
        auth_token,
        script_registry,
    ):
        """A $params reference with no saved default/override → fails cleanly.

        The executor substitutes $params.<name> from the merged
        defaults+overrides; a name with neither raises 'Missing required template
        parameter', so the run must terminate ``failed`` with that error named.
        """
        from uuid import uuid4

        script = {
            "id": f"script-integ-param-fail-{uuid4().hex}",
            "name": "param-fail-script",
            "code": "x = $params.required_key\nx",
            "sdk_scopes": [],
        }
        script_id = await store_script(
            authenticated_client, entmoot_url, workspace_id, script, auth_token
        )
        script_registry.append(script_id)
        # Submit WITHOUT providing the required param (and none was saved).
        execution_id = await submit_script_execution(
            authenticated_client,
            entmoot_url,
            workspace_id,
            script_id,
            parameter_overrides={},
            auth_token=auth_token,
        )
        state = await poll_until_terminal(
            authenticated_client, entmoot_url, workspace_id, execution_id, auth_token
        )
        assert state.get("status") == "failed"

        events = await fetch_events(
            authenticated_client, entmoot_url, workspace_id, execution_id, auth_token
        )
        error_events = [e for e in events if e.get("type") == "error"]
        assert any("required_key" in e.get("message", "") for e in error_events)


class TestTemplateIdempotency:
    async def test_template_idempotent_rerun(
        self,
        authenticated_client,
        entmoot_url,
        workspace_id,
        auth_token,
        template_plan,
        script_registry,
    ):
        """Run the same script twice → both complete (second is idempotent)."""
        script_id = await store_script(
            authenticated_client, entmoot_url, workspace_id, template_plan, auth_token
        )
        script_registry.append(script_id)

        # First run
        eid1 = await submit_script_execution(
            authenticated_client,
            entmoot_url,
            workspace_id,
            script_id,
            auth_token=auth_token,
        )
        state1 = await poll_until_terminal(
            authenticated_client, entmoot_url, workspace_id, eid1, auth_token
        )
        assert state1.get("status") == "completed"

        # Second run — same script, same params
        eid2 = await submit_script_execution(
            authenticated_client,
            entmoot_url,
            workspace_id,
            script_id,
            auth_token=auth_token,
        )
        state2 = await poll_until_terminal(
            authenticated_client, entmoot_url, workspace_id, eid2, auth_token
        )
        assert state2.get("status") == "completed"
        assert eid1 != eid2  # Different execution IDs
