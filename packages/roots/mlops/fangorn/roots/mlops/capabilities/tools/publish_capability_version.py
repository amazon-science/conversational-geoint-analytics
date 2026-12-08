"""PublishCapabilityVersion tool — make an evaluated candidate the version that serves.

A candidate recorded by ``RegisterCapability(candidate=true)`` and scored by
``EvaluateCapabilityVersion`` is published here. Every check runs before
anything changes: the smoke test passed, the evaluation scored the candidate's
own endpoint, the version it was compared with is still the active one, the
interface stays compatible for existing callers, its provenance is complete
(``provenance.missing_fields``), and the endpoint is ready. The
store then swaps the active version in one transaction, and the tool is
installed and published to the gateway. The replaced endpoint is left serving
for a drain period; the endpoint reaper deletes it afterwards, so a restart of
this server cannot strand it.
"""

from __future__ import annotations

import json
from textwrap import dedent
from typing import TYPE_CHECKING, Any

import httpx
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.capabilities._dynamic import (
    canonical_capability_name,
    register_capability_tool,
)
from fangorn.roots.mlops.capabilities.app import app, config, tool_scope
from fangorn.roots.mlops.capabilities.clients import EndpointVerificationError
from fangorn.roots.mlops.capabilities.evaluation import metric_regression
from fangorn.roots.mlops.capabilities.provenance import missing_fields
from fangorn.roots.mlops.capabilities.schema_diff import SchemaReport, schema_report
from fangorn.roots.mlops.capabilities.store import (
    Capability,
    CapabilityVersion,
    VersionState,
)

if TYPE_CHECKING:
    from fangorn.roots.mlops.capabilities.context import CapabilitiesToolContext


@app.tool(
    name="PublishCapabilityVersion",
    description=dedent("""
        Publish an evaluated candidate version, so the capability's tool serves
        it.

        The candidate must have passed its smoke test, have an evaluation of
        its own endpoint (EvaluateCapabilityVersion), have the provenance
        RegisterCapability recorded for it (its response's provenance_missing
        lists what is absent), and have a ready endpoint. It replaces the version that was active when it was
        registered; if another version became active since, nothing is
        published and a new candidate is needed. A candidate whose interface
        change is ``breaking`` is refused, because calls to the current tool
        would fail.

        The candidate becomes active and the version it replaces is retired in
        one step; then the tool is installed and published to the gateway, and
        ``discoverable`` is true once the gateway lists it. The replaced
        version's endpoint keeps answering calls already made for
        ``replaced_endpoint_drain_seconds``, then is deleted. ``regression``
        compares the two evaluations ({metric, previous, current, worse}); it
        is null when either version has none, they measured different metrics,
        or the metric has no better direction, and a worse score is reported,
        not refused. Publishing the active version again republishes its tool.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def publish_capability_version(
    ctx: Context,
    name: str = Field(description="Capability name."),
    version: int = Field(
        ge=1,
        description=(
            "Candidate version number, as RegisterCapability(candidate=true) "
            "returned it."
        ),
    ),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        if not workspace_id:
            tc.raise_error(
                "Workspace id missing on request context.", ErrorCode.AUTH_REQUIRED
            )
        name = canonical_capability_name(name)

        versions = await tc.store.list_versions(workspace_id, name)
        candidate = next((v for v in versions if v.version == version), None)
        if candidate is None:
            tc.raise_error(
                f"Version {version} of {name!r} was not found in this workspace.",
                ErrorCode.TOOL_NOT_FOUND,
            )
        active = next((v for v in versions if v.state is VersionState.ACTIVE), None)

        if candidate.state is VersionState.ACTIVE:
            row = await tc.store.get(workspace_id, name)
            if row is not None and row.active_version_id == candidate.id:
                return await _install_and_publish(
                    tc, row, candidate, already_published=True
                )
        if candidate.state is not VersionState.CANDIDATE:
            tc.raise_error(
                f"Version {version} of {name!r} is {candidate.state.value}; only a "
                "candidate can be published.",
                ErrorCode.VALIDATION_ERROR,
            )
        smoke = candidate.smoke_test or {}
        if not smoke.get("ok") or smoke.get("skipped"):
            tc.raise_error(
                f"Version {version} of {name!r} has no passing smoke test, so it "
                "cannot be published.",
                ErrorCode.VALIDATION_ERROR,
            )
        evaluation = candidate.evaluation
        endpoint_name = candidate.info.endpoint_name
        if evaluation is None:
            tc.raise_error(
                f"Version {version} of {name!r} has not been evaluated. Run "
                "EvaluateCapabilityVersion on it before publishing it.",
                ErrorCode.VALIDATION_ERROR,
            )
        if evaluation.endpoint_name != endpoint_name:
            tc.raise_error(
                f"Version {version} of {name!r} was evaluated on "
                f"{evaluation.endpoint_name!r}, not on its own endpoint "
                f"{endpoint_name!r}, so its evaluation does not describe it.",
                ErrorCode.VALIDATION_ERROR,
            )
        active_id = active.id if active else None
        if active_id != candidate.base_active_version_id:
            serving = f"version {active.version}" if active else "no version"
            tc.raise_error(
                f"{name!r} now serves {serving}, not the version that version "
                f"{version} was compared with when it was registered. Register a "
                "new candidate to compare it with what serves now.",
                ErrorCode.VALIDATION_ERROR,
            )
        schema = schema_report(active.info if active else None, candidate.info)
        if schema.change == "breaking":
            tc.raise_error(
                f"Version {version} of {name!r} changes its interface in a "
                f"breaking way ({'; '.join(schema.reasons)}), so calls to the "
                "current tool would fail. It was not published.",
                ErrorCode.VALIDATION_ERROR,
            )

        missing = missing_fields(candidate.provenance)
        if missing:
            tc.raise_error(
                f"Version {version} of {name!r} lacks the provenance publishing "
                f"needs: {', '.join(missing)}. Register a new candidate with them.",
                ErrorCode.VALIDATION_ERROR,
            )

        # Readiness first: a deleted endpoint is not ready, where the ownership
        # check would report it as another workspace's.
        try:
            ready = await tc.verifier.is_ready(endpoint_name)
            if ready:
                await tc.verifier.verify_belongs_to(endpoint_name, workspace_id)
        except EndpointVerificationError as e:
            tc.raise_error(str(e), ErrorCode.WORKSPACE_ACCESS_DENIED)
        except httpx.HTTPError as e:
            tc.raise_error(
                f"Could not check endpoint {endpoint_name!r} before publishing "
                f"version {version} of {name!r}: {e}",
                ErrorCode.INVOCATION_ERROR,
            )
        if not ready:
            tc.raise_error(
                f"Endpoint {endpoint_name!r} of version {version} of {name!r} is "
                "not ready, so it was not published. Publish it once it serves.",
                ErrorCode.CAPABILITY_NOT_READY,
            )

        published = await tc.store.publish_candidate(
            workspace_id,
            name,
            version,
            published_by=tc.worker.request_context.principal_id,
        )
        if published is None:
            tc.raise_error(
                f"Version {version} of {name!r} changed while it was being "
                "published, so nothing was published. ListCapabilityVersions "
                "shows what serves now.",
                ErrorCode.INVOCATION_ERROR,
            )
        logger.info(
            "Published a capability version",
            capability=name,
            version=version,
            endpoint=endpoint_name,
            replaced=published.replaced.version if published.replaced else None,
        )
        return await _install_and_publish(
            tc,
            published.capability,
            published.version,
            schema=schema,
            replaced=published.replaced,
        )


async def _install_and_publish(
    tc: CapabilitiesToolContext,
    row: Capability,
    version: CapabilityVersion,
    *,
    schema: SchemaReport | None = None,
    replaced: CapabilityVersion | None = None,
    already_published: bool = False,
) -> list[TextContent]:
    """Serve ``row`` from this server's tool, publish it, and report the result."""
    tc.verifier.invalidate(row.endpoint_name)
    register_capability_tool(app, row, tc.predict, tc.verifier)
    discoverable = False
    try:
        discoverable = await tc.xylem_refresh.refresh_self(
            config.server_name,
            tc.worker.request_context.to_headers(),
            operation="publish",
            capability=row.name,
            listed=True,
        )
    except Exception as e:
        logger.warning(
            f"Xylem refresh after publish did not complete: {e}",
            capability=row.name,
        )

    payload: dict[str, Any] = {
        "status": "published",
        "name": row.name,
        "capability_id": row.id,
        "version_id": version.id,
        "version": version.version,
        "endpoint_name": row.endpoint_name,
        "evaluation": (
            version.evaluation.model_dump(mode="json") if version.evaluation else None
        ),
        "discoverable": discoverable,
        "published_by": version.published_by,
    }
    if already_published:
        payload["already_published"] = True
    if schema is not None:
        payload["schema"] = schema.model_dump()
    if replaced is not None:
        payload["replaced"] = {
            "version": replaced.version,
            "endpoint_name": replaced.info.endpoint_name,
            "evaluation": (
                replaced.evaluation.model_dump(mode="json")
                if replaced.evaluation
                else None
            ),
        }
        regression = metric_regression(replaced.evaluation, version.evaluation)
        payload["regression"] = regression.model_dump() if regression else None
        if replaced.info.endpoint_name != row.endpoint_name:
            payload["replaced_endpoint_drain_seconds"] = config.publish_drain_seconds
            if not config.reaper_enabled:
                payload["replaced_endpoint_warning"] = (
                    f"The endpoint reaper is off, so {replaced.info.endpoint_name!r} "
                    "keeps running until it is deleted with DeleteEndpoint."
                )
    if not discoverable:
        payload["discoverability_warning"] = (
            "The version is published, but after retries the gateway does not "
            "list it for this workspace, so agents cannot find it yet. "
            "Publishing it again republishes it."
        )
    return [TextContent(type="text", text=json.dumps(payload))]
