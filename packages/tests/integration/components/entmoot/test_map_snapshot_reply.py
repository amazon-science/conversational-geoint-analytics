"""Integration tests for the browser's reply to ``ui.snapshot()``.

``POST /executions/{id}/map-snapshots/{request_id}`` is how a browser hands the
agent the map image it asked for. Against the deployed stack (real auth, real
Valkey, a real execution) the contract is:

- the execution's owner can deliver a reply while the turn is live;
- a second image for the same request is not delivered (first image wins);
- a malformed request id or a non-image body is refused;
- once the execution is terminal, a late reply is a conflict.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_map_snapshot_reply.py -v
"""

import asyncio
import base64
import os
import time
import uuid

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")
TERMINAL_STATES = ("completed", "failed", "cancelled")
# A minimal JPEG prefix: the endpoint checks the magic bytes, not the pixels.
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


def _image_body() -> dict:
    return {
        "image_base64": base64.b64encode(JPEG).decode(),
        "media_type": "image/jpeg",
        "width": 800,
        "height": 500,
    }


async def _submit_chat(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str
) -> str:
    response = await client.post(
        f"{entmoot_url}/executions",
        json={
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": [
                    {
                        "role": "user",
                        "content": "Write a detailed 2000-word essay on cartography.",
                    }
                ],
                "client_capabilities": ["map_snapshot"],
            },
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 202, response.text
    return response.json()["execution_id"]


async def _cancel_and_wait(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, execution_id: str
) -> str:
    headers = {"X-Fangorn-Workspace": workspace_id}
    await client.post(
        f"{entmoot_url}/executions/{execution_id}/cancel", headers=headers
    )
    status = ""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        response = await client.get(
            f"{entmoot_url}/executions/{execution_id}/status", headers=headers
        )
        assert response.status_code == 200, response.text
        status = response.json()["status"]
        if status in TERMINAL_STATES:
            return status
        await asyncio.sleep(0.5)
    return status


class TestMapSnapshotReply:
    """Marked ``llm``: a live execution needs the platform model route."""

    @pytest.mark.llm
    @pytest.mark.timeout(180)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_owner_delivers_once_then_a_finished_turn_refuses(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        headers = {"X-Fangorn-Workspace": workspace_id}
        execution_id = await _submit_chat(
            authenticated_client, entmoot_url, workspace_id
        )
        try:
            request_id = uuid.uuid4().hex
            path = f"{entmoot_url}/executions/{execution_id}/map-snapshots/{request_id}"

            first = await authenticated_client.post(
                path, json=_image_body(), headers=headers
            )
            assert first.status_code == 200, first.text
            assert first.json() == {
                "execution_id": execution_id,
                "request_id": request_id,
                "delivered": True,
            }

            repeat = await authenticated_client.post(
                path, json=_image_body(), headers=headers
            )
            assert repeat.status_code == 200, repeat.text
            assert repeat.json()["delivered"] is False

            status = await _cancel_and_wait(
                authenticated_client, entmoot_url, workspace_id, execution_id
            )
            assert status in TERMINAL_STATES, f"execution never finished: {status!r}"

        finally:
            # Leave nothing running in the shared workspace if an assert failed.
            await _cancel_and_wait(
                authenticated_client, entmoot_url, workspace_id, execution_id
            )

        late = await authenticated_client.post(
            f"{entmoot_url}/executions/{execution_id}/map-snapshots/{uuid.uuid4().hex}",
            json=_image_body(),
            headers=headers,
        )
        assert late.status_code == 409, late.text

    @pytest.mark.failure_mode
    @pytest.mark.llm
    @pytest.mark.timeout(180)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_malformed_replies_are_refused(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        headers = {"X-Fangorn-Workspace": workspace_id}
        execution_id = await _submit_chat(
            authenticated_client, entmoot_url, workspace_id
        )
        try:
            bad_id = await authenticated_client.post(
                f"{entmoot_url}/executions/{execution_id}/map-snapshots/not-an-id",
                json=_image_body(),
                headers=headers,
            )
            assert bad_id.status_code == 422, bad_id.text

            not_jpeg = await authenticated_client.post(
                f"{entmoot_url}/executions/{execution_id}/map-snapshots/{uuid.uuid4().hex}",
                json={"image_base64": base64.b64encode(b"GIF89a").decode()},
                headers=headers,
            )
            assert not_jpeg.status_code == 422, not_jpeg.text
        finally:
            await _cancel_and_wait(
                authenticated_client, entmoot_url, workspace_id, execution_id
            )

    @pytest.mark.failure_mode
    async def test_unknown_execution_is_not_found(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        response = await authenticated_client.post(
            f"{entmoot_url}/executions/no-such-execution/map-snapshots/{uuid.uuid4().hex}",
            json=_image_body(),
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404, response.text
