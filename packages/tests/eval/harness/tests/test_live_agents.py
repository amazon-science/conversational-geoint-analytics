"""Tests for eval-managed live agent definitions."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from packages.tests.eval.harness.live_agents import (
    build_eval_agent_id,
    cleanup_eval_agents,
    ensure_eval_agent,
)

SOURCE_AGENT = {
    "id": "chat",
    "name": "Chat",
    "description": "Builtin chat agent",
    "system_prompt": "You are helpful.",
    "tool_groups": [{"name": "xylem-workspace", "description": "Core"}],
    "execution_mode": "chat",
    "max_iterations": 7,
    "metadata": {},
}


def _response(status_code: int, json_body: dict | list | None = None) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = json_body if json_body is not None else {}
    response.raise_for_status.return_value = None
    return response


def _client_context(client: MagicMock) -> MagicMock:
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=client)
    context.__aexit__ = AsyncMock(return_value=False)
    return context


def _expected_agent(*, cleanup_on_completion: bool = False, run_id: str = "") -> dict:
    eval_agent_id = build_eval_agent_id(
        "chat",
        "sonnet-4.6",
        "model-id",
        run_id=run_id,
        cleanup_on_completion=cleanup_on_completion,
    )
    metadata = {
        "managed_by": "eval-harness",
        "source_agent_id": "chat",
        "target_model_name": "sonnet-4.6",
        "target_model_id": "model-id",
        "cleanup_on_completion": cleanup_on_completion,
    }
    if run_id:
        metadata["run_id"] = run_id
    return {
        "id": eval_agent_id,
        "name": "Eval Chat (sonnet-4.6)",
        "description": "Eval-managed clone of chat for sonnet-4.6",
        "system_prompt": "You are helpful.",
        "tool_groups": [{"name": "xylem-workspace", "description": "Core"}],
        "execution_mode": "chat",
        "model_id": "model-id",
        "max_iterations": 7,
        "metadata": metadata,
    }


@pytest.mark.asyncio
async def test_ensure_eval_agent_creates_missing_agent():
    client = MagicMock()
    client.get = AsyncMock(side_effect=[_response(200, SOURCE_AGENT), _response(404)])
    client.post = AsyncMock(return_value=_response(201, {}))
    client.put = AsyncMock()

    with patch(
        "packages.tests.eval.harness.live_agents.httpx.AsyncClient",
        return_value=_client_context(client),
    ):
        agent_id = await ensure_eval_agent(
            entmoot_url="http://gateway/entmoot",
            headers={"Authorization": "Bearer token"},
            source_agent_id="chat",
            model_name="sonnet-4.6",
            model_id="model-id",
        )

    assert agent_id == _expected_agent()["id"]
    client.post.assert_awaited_once()
    assert client.post.await_args.kwargs["json"] == _expected_agent()
    client.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_eval_agent_reuses_matching_agent():
    client = MagicMock()
    client.get = AsyncMock(
        side_effect=[_response(200, SOURCE_AGENT), _response(200, _expected_agent())]
    )
    client.post = AsyncMock()
    client.put = AsyncMock()

    with patch(
        "packages.tests.eval.harness.live_agents.httpx.AsyncClient",
        return_value=_client_context(client),
    ):
        agent_id = await ensure_eval_agent(
            entmoot_url="http://gateway/entmoot",
            headers={},
            source_agent_id="chat",
            model_name="sonnet-4.6",
            model_id="model-id",
        )

    assert agent_id == _expected_agent()["id"]
    client.post.assert_not_awaited()
    client.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_eval_agent_updates_stale_agent():
    stale_agent = _expected_agent()
    stale_agent["model_id"] = "old-model"
    client = MagicMock()
    client.get = AsyncMock(
        side_effect=[_response(200, SOURCE_AGENT), _response(200, stale_agent)]
    )
    client.post = AsyncMock()
    client.put = AsyncMock(return_value=_response(200, {}))

    with patch(
        "packages.tests.eval.harness.live_agents.httpx.AsyncClient",
        return_value=_client_context(client),
    ):
        agent_id = await ensure_eval_agent(
            entmoot_url="http://gateway/entmoot",
            headers={},
            source_agent_id="chat",
            model_name="sonnet-4.6",
            model_id="model-id",
        )

    assert agent_id == _expected_agent()["id"]
    client.post.assert_not_awaited()
    client.put.assert_awaited_once()
    update_payload = client.put.await_args.kwargs["json"]
    assert "id" not in update_payload
    assert update_payload["model_id"] == "model-id"


@pytest.mark.asyncio
async def test_cleanup_eval_agents_deletes_only_run_scoped_managed_agents():
    managed_cleanup = {
        "metadata": {
            "managed_by": "eval-harness",
            "cleanup_on_completion": True,
        }
    }
    managed_persistent = {
        "metadata": {
            "managed_by": "eval-harness",
            "cleanup_on_completion": False,
        }
    }
    client = MagicMock()

    async def get_agent(url, **_kwargs):
        agent_id = url.rsplit("/", 1)[-1]
        if agent_id == "eval-good":
            return _response(200, managed_cleanup)
        if agent_id == "eval-persistent":
            return _response(200, managed_persistent)
        return _response(404, {})

    client.get = AsyncMock(side_effect=get_agent)
    client.delete = AsyncMock(return_value=_response(204, {}))

    with patch(
        "packages.tests.eval.harness.live_agents.httpx.AsyncClient",
        return_value=_client_context(client),
    ):
        result = await cleanup_eval_agents(
            entmoot_url="http://gateway/entmoot",
            headers={},
            agent_ids={"chat", "eval-good", "eval-missing", "eval-persistent"},
        )

    assert result == {
        "deleted": ["eval-good"],
        "skipped": ["chat", "eval-missing", "eval-persistent"],
        "failed": [],
    }
    client.delete.assert_awaited_once()
    assert client.delete.await_args.args[0].endswith("/api/v1/agents/eval-good")


def test_update_payload_strips_non_updatable_fields():
    """strict_groups has no DB column; sending it on PUT 500s. It must be
    stripped from the update payload (but kept for create)."""
    from packages.tests.eval.harness.live_agents import _update_payload

    desired = {
        "id": "eval-x",
        "system_prompt": "p",
        "tool_groups": [],
        "strict_groups": True,
        "execution_mode": "chat",
        "model_id": "m",
        "max_iterations": 10,
        "metadata": {},
    }
    payload = _update_payload(desired)
    assert "strict_groups" not in payload
    assert "id" not in payload
    assert payload["system_prompt"] == "p"
    assert payload["execution_mode"] == "chat"
