"""Helpers for eval-managed live agent definitions.

The live eval harness tests target models by creating concrete Agent definitions
with the desired model_id, then executing those agent ids. This keeps model
selection in the Agent CRUD layer instead of the execution request payload.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from typing import Any

import httpx

from packages.tests.eval.harness.auth import get_auth_token

MANAGED_BY = "eval-harness"


def build_eval_agent_id(
    source_agent_id: str,
    model_name: str,
    model_id: str,
    *,
    run_id: str = "",
    cleanup_on_completion: bool = False,
) -> str:
    """Build a deterministic agent id for an eval-managed target agent."""
    source_slug = _slug(source_agent_id) or "agent"
    model_slug = _slug(model_name) or "model"
    suffix_input = f"{source_agent_id}:{model_name}:{model_id}"
    if cleanup_on_completion:
        suffix_input = f"{suffix_input}:{run_id}"
    suffix = hashlib.sha1(suffix_input.encode()).hexdigest()[:10]
    return f"eval-{source_slug}-{model_slug}-{suffix}"[:120]


async def ensure_eval_agent(
    *,
    entmoot_url: str,
    headers: dict[str, str],
    source_agent_id: str,
    model_name: str,
    model_id: str,
    run_id: str = "",
    cleanup_on_completion: bool = False,
    timeout: float = 15.0,
) -> str:
    """Create, update, or reuse a model-specific eval agent."""
    base_url = entmoot_url.rstrip("/")
    eval_agent_id = build_eval_agent_id(
        source_agent_id,
        model_name,
        model_id,
        run_id=run_id,
        cleanup_on_completion=cleanup_on_completion,
    )

    async with httpx.AsyncClient(timeout=timeout) as client:
        source = await _get_agent(client, base_url, headers, source_agent_id)
        desired = _build_agent_payload(
            source=source,
            eval_agent_id=eval_agent_id,
            source_agent_id=source_agent_id,
            model_name=model_name,
            model_id=model_id,
            cleanup_on_completion=cleanup_on_completion,
            run_id=run_id,
        )

        existing_response = await client.get(
            f"{base_url}/api/v1/agents/{eval_agent_id}", headers=headers
        )
        if existing_response.status_code == 200:
            existing = existing_response.json()
            if _agent_matches(existing, desired):
                return eval_agent_id
            update_response = await client.put(
                f"{base_url}/api/v1/agents/{eval_agent_id}",
                headers=headers,
                json=_update_payload(desired),
            )
            update_response.raise_for_status()
            return eval_agent_id
        if existing_response.status_code != 404:
            existing_response.raise_for_status()

        create_response = await client.post(
            f"{base_url}/api/v1/agents", headers=headers, json=desired
        )
        if create_response.status_code == 409:
            update_response = await client.put(
                f"{base_url}/api/v1/agents/{eval_agent_id}",
                headers=headers,
                json=_update_payload(desired),
            )
            update_response.raise_for_status()
        else:
            create_response.raise_for_status()

    return eval_agent_id


async def cleanup_eval_agents(
    *,
    entmoot_url: str,
    headers: dict[str, str],
    agent_ids: list[str] | set[str],
    timeout: float = 15.0,
) -> dict[str, list[str]]:
    """Best-effort cleanup for run-scoped eval agents only."""
    base_url = entmoot_url.rstrip("/")
    deleted: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []

    async with httpx.AsyncClient(timeout=timeout) as client:
        for agent_id in sorted(set(agent_ids)):
            if not agent_id.startswith("eval-"):
                skipped.append(agent_id)
                continue
            try:
                response = await client.get(
                    f"{base_url}/api/v1/agents/{agent_id}", headers=headers
                )
                if response.status_code == 404:
                    skipped.append(agent_id)
                    continue
                response.raise_for_status()
                agent = response.json()
                metadata = agent.get("metadata") if isinstance(agent, dict) else {}
                if not _is_cleanup_managed(metadata):
                    skipped.append(agent_id)
                    continue
                delete_response = await client.delete(
                    f"{base_url}/api/v1/agents/{agent_id}", headers=headers
                )
                if delete_response.status_code not in (204, 404):
                    delete_response.raise_for_status()
                deleted.append(agent_id)
            except Exception:
                failed.append(agent_id)

    return {"deleted": deleted, "skipped": skipped, "failed": failed}


def cleanup_eval_agents_sync(config: Any, agent_ids: list[str] | set[str]) -> None:
    """Synchronous wrapper for audit orchestrators."""
    if not agent_ids:
        return

    async def _cleanup() -> None:
        token = await get_auth_token()
        headers = build_headers(token, getattr(config, "workspace_id", ""))
        entmoot_url = getattr(config, "entmoot_url", "") or (
            f"{getattr(config, 'gateway_url', 'http://localhost:3000').rstrip('/')}/entmoot"
        )
        await cleanup_eval_agents(
            entmoot_url=entmoot_url,
            headers=headers,
            agent_ids=agent_ids,
        )

    asyncio.run(_cleanup())


def build_headers(token: str | None, workspace_id: str = "") -> dict[str, str]:
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if workspace_id:
        headers["X-Fangorn-Workspace"] = workspace_id
    return headers


async def _get_agent(
    client: httpx.AsyncClient, base_url: str, headers: dict[str, str], agent_id: str
) -> dict[str, Any]:
    response = await client.get(f"{base_url}/api/v1/agents/{agent_id}", headers=headers)
    response.raise_for_status()
    return response.json()


def _build_agent_payload(
    *,
    source: dict[str, Any],
    eval_agent_id: str,
    source_agent_id: str,
    model_name: str,
    model_id: str,
    cleanup_on_completion: bool,
    run_id: str,
) -> dict[str, Any]:
    source_name = source.get("name") or source_agent_id
    metadata = {
        "managed_by": MANAGED_BY,
        "source_agent_id": source_agent_id,
        "target_model_name": model_name,
        "target_model_id": model_id,
        "cleanup_on_completion": cleanup_on_completion,
    }
    if run_id:
        metadata["run_id"] = run_id

    return {
        "id": eval_agent_id,
        "name": f"Eval {source_name} ({model_name})"[:120],
        "description": f"Eval-managed clone of {source_agent_id} for {model_name}",
        "system_prompt": source.get("system_prompt", ""),
        "tool_groups": source.get("tool_groups", []),
        "execution_mode": source.get("execution_mode", "chat"),
        "model_id": model_id,
        "max_iterations": source.get("max_iterations", 10),
        "metadata": metadata,
    }


# Fields carried on the agent model but not accepted by the agent-update path
# (no DB column) — sending them on PUT triggers a 500 "Invalid column for agent
# update". They ride along on create (the model tolerates them) but must be
# stripped from updates, and excluded from the match check so an unchanged agent
# isn't needlessly (and fatally) re-updated on every run.
_NON_UPDATABLE_FIELDS = frozenset({"id", "strict_groups"})


def _update_payload(desired: dict[str, Any]) -> dict[str, Any]:
    """Desired agent config reduced to fields the update endpoint accepts."""
    return {k: v for k, v in desired.items() if k not in _NON_UPDATABLE_FIELDS}


def _agent_matches(existing: dict[str, Any], desired: dict[str, Any]) -> bool:
    for field in (
        "system_prompt",
        "tool_groups",
        "execution_mode",
        "model_id",
        "max_iterations",
        "metadata",
    ):
        if existing.get(field) != desired.get(field):
            return False
    return True


def _is_cleanup_managed(metadata: Any) -> bool:
    return (
        isinstance(metadata, dict)
        and metadata.get("managed_by") == MANAGED_BY
        and metadata.get("cleanup_on_completion") is True
    )


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:40]
