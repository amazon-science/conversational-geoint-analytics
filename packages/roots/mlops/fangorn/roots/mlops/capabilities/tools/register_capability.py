"""RegisterCapability tool — persist a capability and expose it as an MCP tool.

This is the culmination of the training flow: after training completes,
the agent calls ``RegisterCapability`` with the
endpoint coordinates, JSON Schemas derived from the MLflow signature,
and structured instructions. The handler validates the schemas, runs a
register-time smoke test against the KServe endpoint, persists the
capability row to Postgres, installs the dynamic MCP tool, and publishes
it into the gateway registry so it becomes discoverable cluster-wide.
That publish is retried with backoff and its outcome is reported on the
response (``discoverable``); nothing re-introspects a self-publishing
server on a timer, so a lost publish is surfaced rather than self-healed.

Re-registration (same workspace + name) updates in place — this is how
model retraining produces a new endpoint version without breaking the
tool's consumer contracts. Each registration that changes anything records
a new version and retires the one it replaces; one identical to the active
version records nothing. A re-registration that moves to a new endpoint
is smoke-tested before the row changes, and the endpoint it moved off is
torn down afterwards. Schemas, kind and sample input not supplied on
a re-registration are carried forward from the existing row so partial
updates don't accidentally blank required columns. ``eval_metrics`` is carried
forward only while the endpoint and ``model_ref`` stay the same: it describes
the model it was measured on.

``candidate=true`` instead records the registration as a candidate version:
smoke-tested and stored, while nothing that serves changes. A candidate that
rolls the capability back also names the earlier version it restores and why.
"""

from __future__ import annotations

import json
import re
from textwrap import dedent
from typing import TYPE_CHECKING, Any

import httpx
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field, ValidationError

from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import CapabilityInfo
from fangorn.heartwood.models.dimensions.capability import missing_instruction_sections
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH
from fangorn.roots.mlops.capabilities._dynamic import (
    canonical_capability_name,
    ensure_feature_order,
    normalize_input_schema,
    register_capability_tool,
    smoke_test_endpoint,
    smoke_testable,
    validate_dataset_refs,
    workspace_data_prefix,
)
from fangorn.roots.mlops.capabilities.app import app, config, tool_scope
from fangorn.roots.mlops.capabilities.dataset_access import presign_dataset_refs
from fangorn.roots.mlops.capabilities.evaluation import unevaluable_reason
from fangorn.roots.mlops.capabilities.exceptions import CapabilityVersionNotFoundError
from fangorn.roots.mlops.capabilities.provenance import (
    CapabilityProvenance,
    ServingImage,
    missing_fields,
)
from fangorn.roots.mlops.capabilities.schema_diff import (
    schema_report,
    with_inherited_input_keys,
)
from fangorn.roots.mlops.common.capability_transport import dataset_ref_property_names

if TYPE_CHECKING:
    from fangorn.roots.mlops.capabilities.context import CapabilitiesToolContext

# A rollback reason is a sentence or two kept with the version.
MAX_ROLLBACK_REASON_LENGTH = 1000


@app.tool(
    name="RegisterCapability",
    description=dedent("""
        Register (or re-register) an ML capability as a live MCP tool.

        This is the final step of the model-authoring flow. It:

        1. Validates and persists the capability metadata to Postgres.
        2. Runs a register-time smoke test against the KServe endpoint to
           verify that the declared ``input_schema`` matches what the
           predictor actually accepts and that its response satisfies the
           declared ``output_schema`` (catches signature drift early).
        3. Installs a dynamic MCP tool on this server whose name is the
           capability's ``name`` and whose input schema is derived from
           ``input_schema``.
        4. Publishes the tool into the gateway registry so it becomes
           discoverable to agents and plans cluster-wide. The publish is
           retried with backoff; the response reports ``discoverable``, true
           only once the gateway lists the tool for this workspace, and when
           it does not a ``discoverability_warning`` says so — re-running
           registration republishes it.

        **Names are global.** A capability name belongs to one workspace, with
        ``-`` and ``_`` read as the same character, because the tool is keyed by
        the bare name. Registering a name another workspace uses fails with
        ``VALIDATION_ERROR`` before anything is smoke-tested; choose another
        name, such as one with a short unique suffix.

        **Re-registration** (same workspace + name) updates the existing
        row in place. ``input_schema``, ``output_schema``, ``kind`` and
        ``sample_input`` not supplied on re-register are carried forward from
        the prior row. ``eval_metrics`` is carried forward only when
        ``endpoint_name`` and ``model_ref`` are unchanged, since it describes
        the model it was measured on. Each registration that changes
        anything records a new version, reported as ``version``, and retires
        the previous one; ListCapabilityVersions lists them. A registration
        identical to the current one records nothing and republishes the
        tool. A re-registration that names a different endpoint (a
        retrained model) is smoke-tested first; if it fails, the capability
        keeps serving from its current endpoint. If it passes, the capability
        moves to the new endpoint, and the previous one keeps answering calls
        already made for ``replaced_endpoint_drain_seconds`` before the endpoint
        reaper deletes it (unless another capability or a candidate still uses
        it). The response reports ``created`` (False for a re-registration) and
        ``replaced_endpoint``; ``replaced_endpoint_warning`` says when the reaper
        is off and the caller must delete it.

        **Candidates**: with ``candidate=true`` the registration is recorded
        as a candidate version instead. It is always smoke-tested, is never a
        tool or listed, and the active version keeps serving; its endpoint
        must differ from the active version's. The response has ``status:
        "candidate"``, its ``version_id`` and ``version``, and ``schema``: the
        interface ``hash`` and how it changes the active version's (``change``
        is ``new``, ``none``, ``compatible`` or ``breaking``, with
        ``reasons``). Registering the same candidate again returns it. A
        candidate EvaluateCapabilityVersion could not score (an input that is
        not a row of values, such as a dataset handle) is refused with
        ``CAPABILITY_NOT_EVALUABLE`` and nothing recorded. A
        candidate that rolls the capability back passes ``rolled_back_from``
        (the number of the earlier version it restores) and
        ``rollback_reason``; both are recorded with it once, and
        ListCapabilityVersions returns them.
        EvaluateCapabilityVersion scores it, and PublishCapabilityVersion then
        makes it the version that serves, replacing the version that was
        active when it was registered. DeleteEndpoint on its endpoint discards
        it.

        **Smoke test semantics**: the transport for the declared ``kind``
        synthesises a type-correct sample from ``input_schema`` (or uses
        ``sample_input`` when supplied). Registration fails unless the
        endpoint scores that sample and its response satisfies
        ``output_schema``; an endpoint that is not serving yet fails with
        ``CAPABILITY_NOT_READY``, so deploy and wait for it before registering.

        **Idempotent**: calling with the same arguments produces the same
        persisted state and the same tool registration.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def register_capability(
    ctx: Context,
    name: str = Field(
        description=(
            "Short identifier (letters/digits/underscore/hyphen), at most "
            f"{MAX_CAPABILITY_NAME_LENGTH} characters so the gateway can list "
            "it. Becomes the MCP tool name, and no other workspace may use it."
        )
    ),
    endpoint_name: str = Field(
        description="KServe InferenceService name (e.g. mlops-serve-abc)."
    ),
    model_name: str = Field(
        description="KServe model name (URL path segment used in the predict URL)."
    ),
    description: str = Field(
        description=(
            "Plain-text: what the capability predicts, its strengths, "
            "and its limits (2-4 sentences)."
        )
    ),
    instructions: str = Field(
        description=(
            "Plain-text: which workspace datasets supply features, what "
            "preprocessing a caller must replicate, and input-value caveats. "
            "Use canonical H2 markdown sections: ## Data sources, "
            "## Preprocessing, ## Invocation, ## Caveats."
        )
    ),
    input_schema: dict[str, Any] | None = Field(
        default=None,
        description=(
            "JSON Schema for endpoint inputs. Required on first "
            "registration; carried forward on re-register when omitted."
        ),
    ),
    output_schema: dict[str, Any] | None = Field(
        default=None,
        description=(
            "JSON Schema for the prediction response, as callers receive "
            "it. The register-time smoke response must satisfy it, so a "
            "classifier should declare its predictions as an enum of the "
            "original class labels. Not enforced at invoke time."
        ),
    ),
    kind: CapabilityKind | None = Field(
        default=None,
        description=(
            "Transport kind — selects the wire adapter between the MCP "
            "tool surface and the KServe predictor. One of: tabular, "
            "tensor, text, bytes, passthrough. Defaults to tabular."
        ),
    ),
    sample_input: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional register-time smoke-test override. The transport "
            "synthesises a default from input_schema; supply this to pin "
            "realistic values when the signature cannot express a value "
            "constraint the endpoint enforces. Required when input_schema "
            "takes a dataset reference."
        ),
    ),
    model_ref: str | None = Field(
        default=None,
        description="Optional WorkspaceObject id of the training artifact (ModelInfo).",
    ),
    dataset_ids: list[str] | None = Field(
        default=None,
        description="Workspace dataset ids used to train the model.",
    ),
    eval_metrics: dict[str, float] | None = Field(
        default=None,
        description=(
            "Holdout metrics the caller measured (accuracy, f1, "
            "mean_anomaly_score, etc.), stored as reported. Distinct from "
            "MLflow training metrics. A candidate's server-measured score is "
            "its evaluation (EvaluateCapabilityVersion), which takes precedence "
            "where both exist. None when no metrics were reported. Carried "
            "forward when omitted only if endpoint_name and model_ref are "
            "unchanged; otherwise a re-registration without them has none."
        ),
    ),
    candidate: bool = Field(
        default=False,
        description=(
            "Record a smoke-tested candidate version instead of publishing; "
            "the active version keeps serving."
        ),
    ),
    provenance: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Candidate only: what the version was built from, as roots-mlops-training "
            "reported it: {artifacts: Deploy's artifacts, training: {run_id, "
            "model_uri, training_image, environment} from GetTrainingJobStatus "
            "plus dataset from Train}. Leave training out for a capability that "
            "serves only code. Recorded once; PublishCapabilityVersion refuses a "
            "version missing a required field, and the response lists them."
        ),
    ),
    rolled_back_from: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Candidate only: for a rollback, the number of the earlier version of "
            "this capability it restores. Requires rollback_reason."
        ),
    ),
    rollback_reason: str | None = Field(
        default=None,
        description=(
            "Candidate only: why the capability is rolled back, at most "
            f"{MAX_ROLLBACK_REASON_LENGTH} characters. Requires rolled_back_from."
        ),
    ),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        if not workspace_id:
            tc.raise_error(
                "Workspace id missing on request context.",
                ErrorCode.AUTH_REQUIRED,
            )
        rollback_reason = (rollback_reason or "").strip() or None
        if rolled_back_from is not None or rollback_reason is not None:
            if not candidate:
                tc.raise_error(
                    "A rollback is recorded on a candidate version only; pass "
                    "candidate=true.",
                    ErrorCode.VALIDATION_ERROR,
                )
            if rolled_back_from is None or rollback_reason is None:
                tc.raise_error(
                    "rolled_back_from and rollback_reason are passed together.",
                    ErrorCode.VALIDATION_ERROR,
                )
            if len(rollback_reason) > MAX_ROLLBACK_REASON_LENGTH:
                tc.raise_error(
                    f"rollback_reason has {len(rollback_reason)} characters; use "
                    f"at most {MAX_ROLLBACK_REASON_LENGTH}.",
                    ErrorCode.VALIDATION_ERROR,
                )
        given = CapabilityProvenance()
        if provenance is not None:
            if not candidate:
                tc.raise_error(
                    "provenance is recorded on candidate versions only; pass "
                    "candidate=true.",
                    ErrorCode.VALIDATION_ERROR,
                )
            try:
                # The serving images, the served model and the release are read
                # here, never taken from the caller.
                given = CapabilityProvenance.model_validate({
                    key: provenance.get(key) for key in ("artifacts", "training")
                })
            except ValidationError as e:
                tc.raise_error(
                    f"provenance is not in the shape roots-mlops-training reports it: {e}",
                    ErrorCode.VALIDATION_ERROR,
                )

        # Canonicalize the capability name so the stored name == the MCP tool
        # name and a near-duplicate (weather-classifier vs weather_classifier)
        # folds into a re-registration instead of a colliding second tool.
        name = canonical_capability_name(name)

        # The gateway lists this tool as "<server>_<name>" and drops one longer
        # than its tool-name limit with only a log line, which would leave a
        # capability that registers and answers but that no agent can find.
        # The limit is shared with entmoot, which refuses such a build.
        if len(name) > MAX_CAPABILITY_NAME_LENGTH:
            tc.raise_error(
                f"Capability name {name!r} has {len(name)} characters; it can "
                f"have at most {MAX_CAPABILITY_NAME_LENGTH}, because the "
                "gateway lists it as "
                f"'{config.server_name}_<name>' and drops a longer one. Choose "
                "a shorter name.",
                ErrorCode.QUERY_ERROR,
            )

        # Load existing row to carry forward schemas on re-register.
        existing = await tc.store.get(workspace_id, name)
        # A name belongs to one workspace: the tool, the gateway and this
        # server's tools are all keyed by it. Ask before the smoke test, which
        # a build reaches only after it has deployed an endpoint; the unique
        # index still decides a race. A workspace that holds the name is not
        # asked.
        if existing is None and await tc.store.name_taken_elsewhere(workspace_id, name):
            tc.raise_error(
                f"Capability name {name!r} is already used by another "
                "workspace. Choose a different name.",
                ErrorCode.VALIDATION_ERROR,
            )
        # A row with no active version holds only candidates and serves nothing.
        if existing is not None and existing.active_version_id is None:
            if not candidate:
                tc.raise_error(
                    f"Capability {name!r} holds only candidate versions, which "
                    "cannot be published yet. Delete the capability to register "
                    "it directly, or choose another name.",
                    ErrorCode.VALIDATION_ERROR,
                )
            existing = None

        # Resolve fields: use supplied values, fall back to existing row.
        resolved_input_schema = (
            input_schema
            if input_schema is not None
            else (existing.input_schema if existing else None)
        )
        resolved_output_schema = (
            output_schema
            if output_schema is not None
            else (existing.output_schema if existing else {})
        )
        resolved_kind = (
            kind
            if kind is not None
            else (existing.kind if existing else CapabilityKind.TABULAR)
        )
        resolved_sample = (
            sample_input
            if sample_input is not None
            else (existing.sample_input if existing else None)
        )
        # Metrics describe the model they were measured on. Every deploy gets a
        # new endpoint name, so the same endpoint and model_ref is the same
        # model, and a re-registration that edits only its text keeps them.
        resolved_eval_metrics = (
            eval_metrics
            if eval_metrics is not None
            else (
                existing.eval_metrics
                if existing is not None
                and existing.endpoint_name == endpoint_name
                and existing.model_ref == model_ref
                else None
            )
        )

        # sample_input is agent-supplied and its dataset location gets read by
        # the smoke test below, so it takes the same workspace check an
        # invocation takes. Load-bearing since the smoke test presigns that
        # location: an unchecked one would make sample_input a read primitive
        # for anything in the bucket.
        if resolved_sample:
            validate_dataset_refs(resolved_sample, workspace_id)

        # input_schema is required on first registration.
        if resolved_input_schema is None:
            tc.raise_error(
                f"input_schema is required for first registration of {name!r}. "
                "On re-register it is carried forward from the existing row, "
                "but no existing row was found.",
                ErrorCode.QUERY_ERROR,
            )

        # An agent often hand-builds input_schema as bare properties (no
        # {"type":"object","properties":...} wrapper); wrap it before anything
        # downstream reads schema["properties"] (sample synthesis, feature
        # order, the predictor's payload→array mapping) and finds nothing.
        resolved_input_schema = normalize_input_schema(resolved_input_schema)

        # A candidate inherits the top-level input_schema keys it omits from the
        # active version, so a retrain whose freshly written schema only leaves
        # out "type" or additionalProperties is not judged breaking. A rollback
        # restores its version's schema exactly, so it inherits nothing.
        if (
            candidate
            and existing is not None
            and input_schema is not None
            and rolled_back_from is None
        ):
            resolved_input_schema = with_inherited_input_keys(
                resolved_input_schema, existing.input_schema or {}
            )

        # Pin feature order before the schema hits JSONB storage.
        resolved_input_schema = ensure_feature_order(resolved_input_schema)

        # Validate + sanitize property names for Bedrock tool compatibility.
        # Bedrock requires ^[a-zA-Z0-9_.-]{1,64}$ for schema property keys.
        properties = (resolved_input_schema or {}).get("properties", {})
        sanitized: dict[str, Any] = {}
        for key, val in properties.items():
            clean_key = re.sub(r"[^a-zA-Z0-9_.\-]", "_", key)[:64]
            if clean_key != key:
                logger.warning(
                    f"Sanitized input_schema property: {key!r} → {clean_key!r}",
                    capability_name=name,
                )
            if clean_key in sanitized:
                tc.raise_error(
                    f"Property key collision after sanitization: "
                    f"{key!r} sanitizes to {clean_key!r} which already exists. "
                    f"Rename one of the conflicting properties.",
                    ErrorCode.QUERY_ERROR,
                )
            sanitized[clean_key] = val
        if sanitized and resolved_input_schema:
            resolved_input_schema = {**resolved_input_schema, "properties": sanitized}

        try:
            info = CapabilityInfo(
                name=name,
                endpoint_name=endpoint_name,
                model_name=model_name,
                model_ref=model_ref,
                description=description,
                instructions=instructions,
                input_schema=resolved_input_schema,
                output_schema=resolved_output_schema,
                dataset_ids=list(dataset_ids or []),
                kind=resolved_kind,
                sample_input=resolved_sample,
                eval_metrics=resolved_eval_metrics,
            )
        except Exception as e:
            tc.raise_error(
                f"Failed to build CapabilityInfo for {name!r}: {e}",
                ErrorCode.QUERY_ERROR,
            )

        # A candidate is published only once it is evaluated, so one that can
        # never be is refused before the smoke test and before anything is
        # recorded. The caller can register the endpoint directly instead.
        if candidate and (
            refusal := unevaluable_reason(resolved_kind, resolved_input_schema)
        ):
            tc.raise_error(
                f"{refusal} {name!r} was not recorded as a candidate, since it "
                "could never be published; register it without candidate=true.",
                ErrorCode.CAPABILITY_NOT_EVALUABLE,
            )

        # Check instruction quality (advisory, not blocking).
        missing_sections = missing_instruction_sections(instructions)
        if missing_sections:
            logger.warning(
                f"Capability {name!r} instructions missing canonical sections: "
                f"{missing_sections}. Registration proceeds but the capability "
                "will be less discoverable to agents.",
                capability=name,
                missing_sections=missing_sections,
            )

        # Or deleting the candidate's endpoint would take the active version down.
        if (
            candidate
            and existing is not None
            and existing.endpoint_name == endpoint_name
        ):
            tc.raise_error(
                f"A candidate of {name!r} needs its own endpoint; "
                f"{endpoint_name!r} serves the active version.",
                ErrorCode.VALIDATION_ERROR,
            )

        # Smoke-test a first registration, and a retrain that moves the
        # capability to a new endpoint, before the row changes: a broken
        # retrain then fails with the working capability still in place. A
        # re-registration of the SAME endpoint skips it. That endpoint was
        # validated when it was registered, and re-checking it would turn an
        # idempotent republish into an error whenever it is briefly
        # unreachable, which the agent then retries until the turn times out.
        #
        # A dataset-reference capability needs a sample_input to be tested:
        # its payload is a handle to real workspace data, which cannot be
        # synthesised, so a first registration or a candidate refuses one
        # without it. A candidate is never on its active version's endpoint, so
        # it is always tested.
        smoke_report: dict[str, Any] | None = None
        testable = smoke_testable(resolved_input_schema, resolved_sample)
        retrains_endpoint = (
            existing is not None and existing.endpoint_name != endpoint_name
        )
        if (existing is None or candidate) and not testable:
            handles = ", ".join(
                f'"{prop}": <dataset handle>'
                for prop in dataset_ref_property_names(resolved_input_schema)
            )
            tc.raise_error(
                f"Capability {name!r} takes a dataset reference, so registration "
                "needs a sample_input to smoke-test it. Pass a handle to a dataset "
                "from this workspace, such as the training dataset: "
                f"sample_input={{{handles}}}.",
                ErrorCode.VALIDATION_ERROR,
            )
        if (existing is None or retrains_endpoint) and testable:
            # Presign into a COPY, and only for the call. The row keeps the
            # unsigned sample: a stored URL would expire long before the next
            # re-register read it back, and would outlive the check above that
            # authorised it.
            smoke_sample = resolved_sample
            if resolved_sample:
                try:
                    smoke_sample = await presign_dataset_refs(
                        resolved_sample,
                        allowed_prefix=workspace_data_prefix(workspace_id),
                    )
                except Exception as e:
                    tc.raise_error(
                        f"Could not grant the smoke test access to the dataset "
                        f"in sample_input for {name!r}: {e}",
                        ErrorCode.INVOCATION_ERROR,
                    )
            smoke_report = await smoke_test_endpoint(
                predict=tc.predict,
                endpoint_name=endpoint_name,
                kind=resolved_kind,
                input_schema=resolved_input_schema,
                sample_input=smoke_sample,
                output_schema=resolved_output_schema,
                ready_timeout_s=config.smoke_ready_timeout,
                poll_interval_s=config.smoke_poll_interval,
                # Lets the smoke test skip the warm-up poll when the ISVC is
                # confirmed absent (never-created endpoint) instead of waiting
                # out the full budget on an unresolvable DNS name.
                verifier=tc.verifier,
            )
            if not smoke_report["ok"]:
                tc.raise_error(
                    f"Smoke test failed for {name!r} at endpoint "
                    f"{endpoint_name!r}: {smoke_report.get('error', 'unknown error')}",
                    ErrorCode.INVOCATION_ERROR,
                )
            if smoke_report.get("skipped"):
                reason = smoke_report.get("reason", "unreachable")
                if await tc.verifier.isvc_exists(endpoint_name):
                    tc.raise_error(
                        f"Smoke test could not reach endpoint {endpoint_name!r} "
                        f"for {name!r}, but its InferenceService EXISTS — the "
                        "predictor is deployed yet not serving (commonly a "
                        "CrashLoopBackOff). Refusing to register a capability "
                        "that would fail every invocation. Check the predictor "
                        f"logs. Reason: {reason}",
                        ErrorCode.INVOCATION_ERROR,
                    )
                serving = (
                    f"{name!r} keeps serving from {existing.endpoint_name!r}"
                    if retrains_endpoint
                    else f"{name!r} was not registered"
                )
                tc.raise_error(
                    f"Smoke test could not reach endpoint {endpoint_name!r}, so "
                    f"{serving}. Deploy the model and wait for it to be ready "
                    f"before registering it. Reason: {reason}",
                    ErrorCode.CAPABILITY_NOT_READY,
                )

        if candidate:
            try:
                version = await tc.store.add_candidate(
                    workspace_id,
                    info,
                    smoke_test=smoke_report,
                    provenance=await _with_serving_record(tc, endpoint_name, given),
                    rolled_back_from=rolled_back_from,
                    rollback_reason=rollback_reason,
                )
            except CapabilityVersionNotFoundError as e:
                tc.raise_error(str(e), ErrorCode.TOOL_NOT_FOUND)
            schema = schema_report(existing.to_info() if existing else None, info)
            return tc.text_response(
                json.dumps({
                    "status": "candidate",
                    "name": name,
                    "capability_id": version.capability_id,
                    "version_id": version.id,
                    "version": version.version,
                    "schema": schema.model_dump(),
                    "smoke_test": version.smoke_test,
                    "provenance_missing": missing_fields(version.provenance),
                    "rolled_back_from": version.rolled_back_from_version,
                    "rollback_reason": version.rollback_reason,
                })
            )

        row = await tc.store.upsert(
            workspace_id, info, expected=existing, smoke_test=smoke_report
        )
        if row is None:
            # Another registration of this name landed after the read above.
            # Overwriting it would strand the endpoint it registered, which
            # nothing would then remove.
            tc.raise_error(
                f"Capability {name!r} was registered by another request while "
                f"this one ran, so {endpoint_name!r} was not registered. Re-run "
                "registration to replace it.",
                ErrorCode.INVOCATION_ERROR,
            )

        # Invalidate the verifier cache for this endpoint so that the
        # next invocation re-checks ISVC labels fresh. The row now keeps the
        # endpoint reaper off it.
        tc.verifier.invalidate(row.endpoint_name)

        register_capability_tool(app, row, tc.predict, tc.verifier)

        # The tool now serves from the new endpoint. The old one keeps answering
        # calls made before the swap for the publish drain, as after a publish;
        # the endpoint reaper deletes it once nothing uses it.

        published = False
        try:
            auth_headers = tc.worker.request_context.to_headers()
            published = await tc.xylem_refresh.refresh_self(
                config.server_name,
                auth_headers,
                operation="register",
                capability=name,
                listed=True,
            )
        except Exception as e:
            logger.warning(
                f"Xylem refresh after register did not complete: {e}",
                capability=name,
            )

        payload: dict[str, Any] = {
            "capability_id": row.id,
            "name": row.name,
            "workspace_id": row.workspace_id,
            "endpoint_name": row.endpoint_name,
            "status": "registered",
            "created": existing is None,
            "version": row.version,
            "discoverable": published,
        }
        if not published:
            payload["discoverability_warning"] = (
                "The capability is registered, but after retries the gateway "
                "does not list it for this workspace, so agents cannot find it "
                "yet. Re-running registration republishes it."
            )
        if retrains_endpoint:
            payload["replaced_endpoint"] = existing.endpoint_name
            payload["replaced_endpoint_drain_seconds"] = config.publish_drain_seconds
            if not config.reaper_enabled:
                payload["replaced_endpoint_warning"] = (
                    f"The endpoint reaper is off, so {existing.endpoint_name!r} "
                    "keeps running until it is deleted with DeleteEndpoint."
                )
        if resolved_eval_metrics is not None:
            payload["eval_metrics"] = resolved_eval_metrics
        if smoke_report is not None:
            payload["smoke_test"] = smoke_report
        if missing_sections:
            payload["instruction_warnings"] = {
                "missing_sections": missing_sections,
                "message": (
                    "Instructions were missing canonical sections: "
                    f"{missing_sections}. Downstream callers rely on "
                    "these to know which datasets feed features and how "
                    "to preprocess them."
                ),
            }

        return [TextContent(type="text", text=json.dumps(payload))]


async def _with_serving_record(
    tc: CapabilitiesToolContext, endpoint_name: str, given: CapabilityProvenance
) -> CapabilityProvenance:
    """``given`` plus what this server reads itself.

    The endpoint's serving images and the exact model Deploy stamped on it, and
    this platform's release. An unreadable cluster records neither, which
    publishing then refuses.
    """
    images: list[ServingImage] = []
    served_model_uri: str | None = None
    try:
        images = [
            ServingImage(**image)
            for image in await tc.verifier.serving_images(endpoint_name)
        ]
        served_model_uri = await tc.verifier.served_model_uri(endpoint_name)
    except httpx.HTTPError as e:
        logger.warning(
            f"Could not read what {endpoint_name!r} serves: {e}",
            endpoint=endpoint_name,
        )
    return given.model_copy(
        update={
            "serving_images": images,
            "served_model_uri": served_model_uri,
            "release": config.release or None,
        }
    )
