"""Dynamic MCP tool construction for registered capabilities.

Each row in the capabilities catalogue becomes a live MCP tool on this
server. That's a different flow from the static tools in ``tools/`` —
those are decorated at import time, whereas capability tools are built
at registration time (or rebuilt from the store at startup) and installed
directly into FastMCP's tool manager.

The helpers here are private to the capabilities package, but the unit
tests exercise them directly. ``server.py`` re-exports them under their
historical underscore-prefixed names so existing test imports from
``fangorn.roots.mlops.capabilities.server`` keep working.

Why this pattern cannot use ``@tool_handler``
---------------------------------------------
``@tool_handler`` decorates a static Python function — it reads the
signature to build JSON Schema. Capability tools have a different schema
per row, derived from the capability's stored ``input_schema``. We
build the FastMCP :class:`Tool` object by hand and install it into the
runtime registry dict.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import jsonschema
from mcp.server.fastmcp import Context
from mcp.server.fastmcp.tools import Tool
from mcp.server.fastmcp.utilities.func_metadata import ArgModelBase, FuncMetadata
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import create_model

from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, raise_tool_error, require_request_context
from fangorn.roots.core.schema_fields import (
    FEATURE_ORDER_EXTENSION,
    jsonschema_to_pydantic_fields,
)
from fangorn.roots.core.storage import format_workspace_data_prefix, is_under_prefix
from fangorn.roots.mlops.capabilities.clients import (
    EndpointVerificationError,
    KServeEndpointVerifier,
    KServePredictClient,
)
from fangorn.roots.mlops.capabilities.dataset_access import presign_dataset_refs
from fangorn.roots.mlops.capabilities.store import CapabilitiesStore, Capability
from fangorn.roots.mlops.common.capability_transport import (
    TransportBuildError,
    get_transport,
    has_dataset_ref_property,
)


def workspace_data_prefix(workspace_id: str) -> str | None:
    """The S3 prefix a capability's request-supplied data must sit under.

    Reads ``data_prefix`` — the prefix DATASETS are written under — and not
    this server's own ``s3_prefix``, which the chart scopes per server
    (``roots-mlops-capabilities``) and which therefore names a location no dataset
    has ever lived at. Formatting is delegated to
    :func:`fangorn.roots.core.storage.format_workspace_data_prefix` so this gate and
    the predictor harness's cannot drift apart again.

    Deliberately the ``{data_prefix}/<ws>/`` layout alone, not all three
    layouts the other servers' location guard accepts
    (``fangorn.roots.core.workspace_location``): the predictor reads a dataset handle
    as one object through a presigned GET, and its harness re-checks against
    this same single prefix (``FANGORN_WORKSPACE_PREFIX``). An Iceberg table
    root or a bucket-root glob is not a single object it could read, so
    admitting them here would only move the refusal into the pod.

    Returns ``None`` when no bucket is configured (or the bucket or workspace
    id is malformed), which means the boundary is *unknown*, not absent —
    :func:`validate_dataset_refs` fails closed on it.
    """
    from fangorn.roots.mlops.capabilities.app import config  # noqa: PLC0415 — avoid import cycle

    return format_workspace_data_prefix(
        config.s3_bucket, config.data_prefix, workspace_id
    )


def validate_dataset_refs(kwargs: dict[str, Any], workspace_id: str) -> None:
    """Reject request-supplied dataset locations outside the workspace.

    Model-backed compute capabilities take a dataset reference and read it
    inside the predictor pod — which holds workspace AWS credentials. An
    unvalidated ``location`` is therefore a read primitive for everything
    those credentials reach, so it is checked before it ever leaves this
    process. The harness re-checks independently, since the endpoint is also
    reachable in-cluster without passing through here.

    Recognises the ``WorkspaceObject`` shape the SDK hands out
    (``{"location": "s3://..."}``) under any key — the same contract
    ``ml.train(dataset=...)`` accepts.

    Fails CLOSED when the boundary cannot be computed (no bucket configured):
    a scheme-only check would accept any ``s3://`` location in the request body
    and hand it to a pod holding workspace credentials, so an unconfigured
    server refuses dataset references rather than reading them unbounded.

    Raises:
        A tool error with ``WORKSPACE_ACCESS_DENIED`` when a location uses a
        non-``s3://`` scheme, falls outside the workspace prefix, or the
        prefix is unconfigured.
    """
    allowed = workspace_data_prefix(workspace_id)
    for key, value in kwargs.items():
        if not isinstance(value, dict) or "location" not in value:
            continue
        location = value.get("location")
        if not isinstance(location, str) or not location.startswith("s3://"):
            raise_tool_error(
                f"Argument {key!r} has a dataset location that is not an "
                f"s3:// URI ({location!r}). The endpoint reads it from object "
                "storage, so a local path is unreadable there.",
                ErrorCode.WORKSPACE_ACCESS_DENIED,
            )
        if allowed is None:
            logger.error(
                "Refusing dataset reference: workspace data boundary is "
                "unconfigured (no s3_bucket)",
                argument=key,
                workspace_id=workspace_id,
            )
            raise_tool_error(
                f"Argument {key!r} is a dataset reference, but this server "
                "has no data bucket configured, so the workspace read "
                "boundary cannot be enforced. Set "
                "ROOTS_CAPABILITIES_S3_BUCKET (and DATA_PREFIX) — refusing "
                "rather than reading an unbounded location.",
                ErrorCode.WORKSPACE_ACCESS_DENIED,
            )
        if not is_under_prefix(location, allowed):
            logger.warning(
                "Rejected out-of-workspace dataset location",
                argument=key,
                location=location,
                workspace_id=workspace_id,
            )
            raise_tool_error(
                f"Argument {key!r} points at {location}, which is outside "
                "this workspace's data. Pass a dataset handle from this "
                "workspace (e.g. the result of data.query() or "
                "workspace.save()).",
                ErrorCode.WORKSPACE_ACCESS_DENIED,
            )


def canonical_capability_name(name: str) -> str:
    """Fold a capability name to its canonical separator form.

    The MCP tool layer (Strands) treats ``-`` and ``_`` as EQUIVALENT, so
    ``weather-classifier`` and ``weather_classifier`` collide when an agent
    loads both at once ("Cannot add a duplicate tool which differs by a '-' or
    '_'"), which crashes the consuming agent. We pick ``_`` as the canonical
    separator and apply this at EVERY name-input boundary (register, delete,
    lookup) so a capability is addressable by any separator variant and a
    near-duplicate registration becomes a re-registration (update in place)
    rather than a second, colliding tool. Asymmetry here is a trap: canonicalize
    only on write and a caller who registered ``foo-bar`` can never delete it.
    """
    return name.replace("-", "_")


def normalize_input_schema(input_schema: dict[str, Any]) -> dict[str, Any]:
    """Coerce an agent-supplied schema into a proper object JSON Schema.

    The platform-derived schema (from the MLflow signature) is already a
    well-formed ``{"type": "object", "properties": {...}}``. But an agent that
    hand-builds ``input_schema`` for ``register_endpoint`` often passes BARE
    PROPERTIES — ``{"humidity": {"type": "number"}, "temp": {"type": "number"}}``
    — with no object wrapper. Stored as-is, every downstream consumer that reads
    ``schema["properties"]`` (sample synthesis, feature-order pinning, the
    predictor's payload→array mapping) finds nothing, so prediction 500s with
    numpy's "at least one array or dtype is required".

    This wraps that bare-properties shape into ``{"type": "object",
    "properties": <dict>}``. Detection is conservative: only a dict that has
    neither a top-level ``type`` nor a ``properties`` key, and whose every value
    is itself a dict (a property spec), is treated as bare properties. A schema
    that is already a proper object (or anything ambiguous) is returned
    unchanged.
    """
    if not isinstance(input_schema, dict) or not input_schema:
        return input_schema
    if "type" in input_schema or "properties" in input_schema:
        return input_schema
    if all(isinstance(v, dict) for v in input_schema.values()):
        return {"type": "object", "properties": dict(input_schema)}
    return input_schema


def ensure_feature_order(input_schema: dict[str, Any]) -> dict[str, Any]:
    """Pin the JSON-Schema property order into an explicit array extension.

    The capabilities catalogue stores ``input_schema`` as PostgreSQL
    JSONB, which normalises object keys alphabetically on write.
    Training-time column order (from the MLflow signature) would be
    lost round-tripping through storage, and sklearn's
    ``_check_feature_names`` would then 500 every real predict. To
    preserve the order, we write it to an array-typed extension
    (``x-fangorn-feature-order``) before the row ever reaches JSONB —
    JSONB preserves array element order, so the extension survives the
    round-trip intact.

    Idempotent: if the caller already supplied the extension (e.g. a
    re-registration carrying forward a prior row, or an SDK-authored
    capability that set it explicitly), we respect it. Otherwise we
    derive the order from ``properties.keys()`` while the dict still
    has its in-memory insertion order.
    """
    schema = dict(input_schema or {})
    properties = schema.get("properties") or {}
    if not properties:
        return schema
    existing = schema.get(FEATURE_ORDER_EXTENSION)
    if isinstance(existing, list) and all(isinstance(x, str) for x in existing):
        return schema
    schema[FEATURE_ORDER_EXTENSION] = list(properties.keys())
    return schema


# Register-time readiness budget. A freshly deployed predictor is often still
# pulling its image / warming up when RegisterCapability runs (deploy returns
# as soon as the ISVC is created, it does not wait for the pod to serve). A
# one-shot smoke test therefore races the warmup: it sees connection-refused,
# poll on *transport* errors (warming up) up to this budget before falling back
# to the skip behaviour. A 4xx/5xx is NOT retried — that is real signature
# drift, which is exactly what the smoke test exists to surface immediately.
#
# These are the FUNCTION-LEVEL defaults; the deploy-time values are supplied by
# the caller from CapabilitiesConfig (smoke_ready_timeout / smoke_poll_interval,
# env-overridable via ROOTS_CAPABILITIES_*) so slow-pull clusters can tune the
# budget without a code change. Keep these in sync with the config defaults.
_SMOKE_READY_TIMEOUT_S = 90.0
_SMOKE_POLL_INTERVAL_S = 3.0

# Invocations retry while the predictor has not accepted the request, and once
# when its response is cut off part way.
_INVOKE_POLL_INTERVAL_S = 0.5
_NOT_READY_STATUSES = frozenset({404, 503})
_INPUT_ERROR_STATUSES = frozenset({400, 413, 415, 422})
# The connection dropped before a whole response arrived, as when a predictor
# pod is drained or killed mid-request. A prediction has no side effects, so the
# request is sent again, and another replica answers it. Only once: a payload
# that kills its predictor would take every replica down if retried until the
# deadline.
_CUT_OFF_ERRORS = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)
_CUT_OFF_RETRIES = 1


def _is_not_ready(error: httpx.HTTPError) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in _NOT_READY_STATUSES
    return isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout))


async def predict_until_ready(
    *,
    predict: KServePredictClient,
    endpoint_name: str,
    body: Any,
    content_type: str,
    ready_timeout_s: float,
    poll_interval_s: float = _INVOKE_POLL_INTERVAL_S,
) -> dict[str, Any] | list[Any] | bytes:
    """Predict, retrying failures that a retry can cure, until ``ready_timeout_s``.

    A predictor that has not accepted the request is retried until the
    deadline; a response cut off part way is retried once within it.
    """
    deadline = time.monotonic() + ready_timeout_s
    cut_offs = 0
    while True:
        try:
            return await predict.predict(
                endpoint_name=endpoint_name, body=body, content_type=content_type
            )
        except httpx.HTTPError as e:
            remaining = deadline - time.monotonic()
            cut_off = isinstance(e, _CUT_OFF_ERRORS)
            retried = cut_off and cut_offs < _CUT_OFF_RETRIES
            if not (_is_not_ready(e) or retried) or remaining <= 0:
                raise
            if cut_off:
                cut_offs += 1
            logger.info(
                "Capability predictor response cut off, retrying"
                if cut_off
                else "Capability predictor not ready, retrying",
                endpoint=endpoint_name,
                remaining_s=round(remaining, 1),
                error=str(e),
            )
            await asyncio.sleep(min(poll_interval_s, remaining))


def classify_predict_error(error: httpx.HTTPError) -> ErrorCode:
    """Map a failed predict call to the error code the caller sees."""
    if _is_not_ready(error):
        return ErrorCode.CAPABILITY_NOT_READY
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status in _INPUT_ERROR_STATUSES:
            return ErrorCode.CAPABILITY_INPUT_ERROR
        if status == 504:
            return ErrorCode.CAPABILITY_TIMEOUT
        return ErrorCode.CAPABILITY_MODEL_ERROR
    if isinstance(error, httpx.TimeoutException):
        return ErrorCode.CAPABILITY_TIMEOUT
    return ErrorCode.CAPABILITY_MODEL_ERROR


def smoke_testable(
    input_schema: dict[str, Any] | None,
    sample_input: dict[str, Any] | None,
) -> bool:
    """Whether a smoke payload can be built for this capability.

    A dataset handle cannot be synthesised, so a schema carrying one is testable
    only with a ``sample_input`` that points at data in the caller's workspace.
    """
    if sample_input is not None:
        return True
    return not has_dataset_ref_property(input_schema)


async def _isvc_confirmed_absent(
    verifier: KServeEndpointVerifier, endpoint_name: str
) -> bool:
    """True only when the K8s API definitively reports the ISVC does not exist.

    Distinguishes "genuinely absent" (404 → skip warm-up poll) from every
    ambiguous case ("exists / warming up", or the K8s API itself is
    unreachable). Ambiguity returns False so the caller keeps polling — we
    only short-circuit on a *confirmed* absence, never on uncertainty, so the
    deploy->register warm-up race stays covered.
    """
    try:
        # get_workspace_id raises HTTPStatusError(404) after its own retry when
        # the ISVC is genuinely gone; any label (or None) means it exists.
        await verifier.get_workspace_id(endpoint_name)
        return False
    except httpx.HTTPStatusError as e:
        return e.response is not None and e.response.status_code == 404
    except Exception:
        # K8s API unreachable / RBAC / timeout — can't confirm absence, so
        # don't short-circuit; fall back to warm-up polling.
        return False


async def smoke_test_endpoint(
    *,
    predict: KServePredictClient,
    endpoint_name: str,
    kind: CapabilityKind,
    input_schema: dict[str, Any],
    sample_input: dict[str, Any] | None,
    output_schema: dict[str, Any] | None = None,
    ready_timeout_s: float = _SMOKE_READY_TIMEOUT_S,
    poll_interval_s: float = _SMOKE_POLL_INTERVAL_S,
    verifier: KServeEndpointVerifier | None = None,
) -> dict[str, Any]:
    """Predict against the endpoint, polling for warmup, with a transport sample.

    The transport registered for ``kind`` synthesises the smoke
    payload from ``input_schema`` (and ``sample_input`` when supplied).
    Different runtimes speak different wire shapes; the transport is
    what keeps this function runtime-agnostic.

    Readiness polling: a just-deployed predictor may not be serving yet, so a
    *transport-layer* failure (DNS, connection refused, TLS) is retried for up
    to ``ready_timeout_s`` before we conclude the endpoint is unreachable. This
    closes the deploy→register warmup race without changing the drift semantics
    below. ``ready_timeout_s=0`` disables polling (one-shot), which the unit
    tests use to assert behaviour deterministically.

    Absent-endpoint short-circuit: warm-up polling only helps when the ISVC
    exists and its pod is booting. When a ``verifier`` is supplied and it
    confirms (via the K8s API) that the InferenceService does not exist, we skip
    the poll immediately instead of waiting out the whole budget on a DNS name
    that will never resolve — this keeps registration fast both for real builds
    that target a never-created endpoint and for component tests that stage
    capabilities against stub endpoint names. Undeterminable existence (no
    verifier, or the K8s API erroring) falls back to polling.

    Returns a report dict with:
      - ``ok: True`` on success (endpoint scored the sample).
      - ``ok: False`` with a hard failure the caller treats as fatal
        (the endpoint was reachable and refused the payload — that's
        real signature/runtime drift — or it answered with a body that
        violates ``output_schema``, e.g. a classifier serving score vectors
        where it declared labels).
      - ``ok: True, skipped: True`` with a reason when the endpoint
        stays unreachable for the whole budget (DNS, connection refused).
        We distinguish *unreachable* from *rejected*: only the latter proves
        drift. An unreachable endpoint might simply not exist yet in this
        environment (component tests stage capabilities against stub
        endpoint names; the invoke-time verifier still catches a
        missing ISVC before any real prediction lands). Persisting the
        capability and logging a warning is preferable to blocking
        registration on an infra-layer condition we can't diagnose
        from here.

    The distinction matters: a 4xx/5xx from KServe is *drift* (the
    runtime disagrees with ``input_schema``), which the smoke test
    was added to catch — so it returns immediately, never retried. A DNS
    failure is *absence*, which warmup polling gives time to resolve.
    """
    transport = get_transport(kind)
    try:
        sample = transport.build_sample(input_schema, sample_input)
    except TransportBuildError as e:
        return {
            "ok": False,
            "endpoint": endpoint_name,
            "kind": kind.value,
            "error": str(e),
        }
    try:
        wire_body, content_type = transport.to_wire(input_schema, sample)
    except TransportBuildError as e:
        return {
            "ok": False,
            "endpoint": endpoint_name,
            "kind": kind.value,
            "sample_sent": sample,
            "error": f"Transport build failed: {e}",
        }

    # Poll on transport errors (predictor warming up) until the budget is spent.
    # Budget is WALL-CLOCK from loop start via a monotonic deadline — the
    # predict call, the ISVC-existence check, and the sleep all consume real
    # seconds, so accumulating poll_interval_s alone would undercount and let a
    # "90s" budget run several minutes, risking the upstream MCP call timeout.
    # ready_timeout_s=0 → deadline is already passed on the first failure → one
    # shot (unit tests rely on this).
    deadline = time.monotonic() + ready_timeout_s
    last_transport_error: httpx.HTTPError | None = None
    while True:
        try:
            response = await predict.predict(
                endpoint_name=endpoint_name,
                body=wire_body,
                content_type=content_type,
            )
            break
        except httpx.HTTPStatusError as e:
            code = e.response.status_code if e.response is not None else None
            body = e.response.text[:300] if e.response is not None else ""
            if code == 404:
                # KServe returns 404 while the model server is still loading
                # the artifact from S3 — the pod is running but the model
                # isn't registered yet. Treat like a transport error (retry).
                last_transport_error = e
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    waited = ready_timeout_s - max(0.0, remaining)
                    return {
                        "ok": True,
                        "skipped": True,
                        "endpoint": endpoint_name,
                        "kind": kind.value,
                        "sample_sent": sample,
                        "reason": (
                            f"KServe model loading (404) after "
                            f"{waited:.0f}s warmup wait: {body}"
                        ),
                    }
                logger.info(
                    "Smoke test: model not loaded yet (404), retrying",
                    endpoint=endpoint_name,
                    status_code=code,
                )
                await asyncio.sleep(min(poll_interval_s, remaining))
                continue
            # Non-404 HTTP error → real drift. Never retried.
            return {
                "ok": False,
                "endpoint": endpoint_name,
                "kind": kind.value,
                "sample_sent": sample,
                "error": f"KServe returned {code}: {body}",
            }
        except httpx.HTTPError as e:
            # Transport-layer failure — endpoint not serving yet (or absent).
            last_transport_error = e

            # Only warm-up polling is worthwhile, and only when the ISVC
            # actually EXISTS (pod booting). If the ISVC is genuinely absent,
            # its predictor DNS name will never resolve — polling it for the
            # full budget is pure waste, both in tests that stage capabilities
            # against stub endpoint names and in production when a build
            # registers against an endpoint that was never created. Ask the
            # K8s API directly (via the verifier) and skip immediately when the
            # ISVC is confirmed absent. Undeterminable existence (no verifier,
            # or the K8s API itself erroring) falls back to the warm-up poll so
            # we never regress the deploy->register race.
            if verifier is not None and await _isvc_confirmed_absent(
                verifier, endpoint_name
            ):
                return {
                    "ok": True,
                    "skipped": True,
                    "endpoint": endpoint_name,
                    "kind": kind.value,
                    "sample_sent": sample,
                    "reason": (
                        f"KServe InferenceService {endpoint_name!r} does not "
                        f"exist — skipping warmup poll (nothing to wait for). "
                        f"The invoke-time verifier gates real traffic."
                    ),
                }

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # Budget exhausted (wall-clock): treat as unreachable. Persist
                # and let the invoke-time verifier gate real traffic.
                waited = ready_timeout_s - max(0.0, remaining)
                return {
                    "ok": True,
                    "skipped": True,
                    "endpoint": endpoint_name,
                    "kind": kind.value,
                    "sample_sent": sample,
                    "reason": (
                        f"KServe unreachable after {waited:.0f}s warmup wait: {e}"
                    ),
                }
            logger.info(
                "Smoke test: endpoint not ready yet, retrying",
                endpoint=endpoint_name,
                remaining_s=round(remaining, 1),
                timeout_s=ready_timeout_s,
                error=str(last_transport_error),
            )
            # Don't sleep past the deadline (bounds the final wait so total
            # wall-clock never overshoots ready_timeout_s by more than one
            # predict/verify round-trip).
            await asyncio.sleep(min(poll_interval_s, remaining))

    delivered = transport.from_wire(response)
    violation = output_schema_violation(output_schema, delivered)
    if violation is not None:
        return {
            "ok": False,
            "endpoint": endpoint_name,
            "kind": kind.value,
            "sample_sent": sample,
            "response": delivered,
            "error": violation,
        }
    return {
        "ok": True,
        "endpoint": endpoint_name,
        "kind": kind.value,
        "sample_sent": sample,
    }


def output_schema_violation(
    output_schema: dict[str, Any] | None, delivered: Any
) -> str | None:
    """Check a smoke response against the capability's declared output.

    ``output_schema`` is the producer's declaration of what callers receive,
    so the delivered body (after the transport's ``from_wire``) must satisfy
    it. An empty or absent schema declares nothing and accepts anything.

    Args:
        output_schema: The JSON Schema the deployer declared for the output.
        delivered: The response body exactly as an invoking caller sees it.

    Returns:
        A message naming the mismatch, or ``None`` when the response conforms.
    """
    if not output_schema:
        return None
    try:
        validator_cls = jsonschema.validators.validator_for(output_schema)
        validator_cls.check_schema(output_schema)
    except jsonschema.SchemaError as e:
        return f"output_schema is not a valid JSON Schema: {e.message}"
    error = jsonschema.exceptions.best_match(
        validator_cls(output_schema).iter_errors(delivered)
    )
    if error is None:
        return None
    location = "/".join(str(p) for p in error.absolute_path) or "<root>"
    preview = json.dumps(delivered, default=str)[:300]
    return (
        f"The endpoint's response does not match the declared output_schema "
        f"at {location}: {error.message}. Response: {preview}. Fix the "
        f"predictor so it returns what output_schema declares (a classifier "
        f"must return its original class labels, not encoded indices or "
        f"score vectors), or correct output_schema if it misdescribes a "
        f"valid response."
    )


def build_capability_tool(
    capability: Capability,
    predict: KServePredictClient,
    verifier: KServeEndpointVerifier,
) -> Tool:
    """Build the FastMCP :class:`Tool` for one capability row."""
    schema = capability.input_schema or {"type": "object", "properties": {}}
    model_fields = jsonschema_to_pydantic_fields(schema)
    # FastMCP requires an ``ArgModelBase`` subclass; empty schema → empty model.
    arg_model = create_model(
        f"{capability.name}Args",
        __base__=ArgModelBase,
        **(model_fields or {}),
    )
    fn_metadata = FuncMetadata(arg_model=arg_model)

    description = capability.description
    if capability.instructions:
        description = (
            f"{description}\n\n**How to use**\n{capability.instructions}"
            if description
            else f"**How to use**\n{capability.instructions}"
        )

    async def handler(ctx: Context, **kwargs: Any) -> list[TextContent]:
        # Workspace isolation: Xylem's invoke_tool check + Warden
        # already gated this at the gateway. We re-verify the ISVC's
        # ``fangorn.mlops/workspace-id`` label before dispatching so
        # that if the serving infrastructure drifted from the registered
        try:
            require_request_context()
        except Exception:
            raise_tool_error(
                "Authentication required to invoke capability",
                ErrorCode.AUTH_REQUIRED,
            )

        try:
            await verifier.verify_belongs_to(
                capability.endpoint_name, capability.workspace_id
            )
        except EndpointVerificationError as e:
            logger.error(
                f"Capability {capability.name} endpoint verification failed",
                capability=capability.name,
                endpoint=capability.endpoint_name,
                expected_workspace_id=capability.workspace_id,
                error=str(e),
            )
            raise_tool_error(str(e), ErrorCode.WORKSPACE_ACCESS_DENIED)

        # Drop any Nones — downstream JSON Schema validators treat
        # ``{"x": null}`` differently from ``{}``; we want the
        # omit-if-absent behaviour.
        non_null = {k: v for k, v in kwargs.items() if v is not None}

        # Gate any dataset reference before it reaches the endpoint. Sits with
        # the ISVC workspace check above: both stop a request from reading data
        # that belongs to a different workspace.
        validate_dataset_refs(non_null, capability.workspace_id)

        # Then grant the read the pod cannot grant itself. The predictor's role
        # covers predictor artifacts only, so a validated location travels with
        # a presigned GET for exactly that object and the endpoint fetches it
        # with no credentials — see roots/capabilities/dataset_access.py.
        try:
            non_null = await presign_dataset_refs(
                non_null,
                allowed_prefix=workspace_data_prefix(capability.workspace_id),
            )
        except ValueError as e:
            logger.error(
                f"Refusing to presign a dataset read for {capability.name}",
                capability=capability.name,
                workspace_id=capability.workspace_id,
                error=str(e),
            )
            raise_tool_error(str(e), ErrorCode.WORKSPACE_ACCESS_DENIED)
        except Exception as e:
            # Anything else is an S3/credential failure on our side, not the
            # caller's. Named so it does not surface as an opaque endpoint 500.
            logger.exception(f"Could not presign dataset read: {e}")
            raise_tool_error(
                f"Could not grant {capability.name} access to its dataset: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        transport = get_transport(capability.kind)

        logger.info(
            f"Invoking capability {capability.name}",
            capability=capability.name,
            kind=capability.kind.value,
            endpoint=capability.endpoint_name,
            workspace_id=capability.workspace_id,
        )
        try:
            wire_body, content_type = transport.to_wire(
                capability.input_schema, non_null
            )
        except TransportBuildError as e:
            raise_tool_error(
                f"Capability {capability.name} input shape error: {e}",
                ErrorCode.CAPABILITY_INPUT_ERROR,
            )
        from fangorn.roots.mlops.capabilities.app import config  # noqa: PLC0415 — import cycle

        try:
            result = await predict_until_ready(
                predict=predict,
                endpoint_name=capability.endpoint_name,
                body=wire_body,
                content_type=content_type,
                ready_timeout_s=config.invoke_ready_timeout,
                poll_interval_s=config.invoke_poll_interval,
            )
        except httpx.HTTPError as e:
            code = classify_predict_error(e)
            if isinstance(e, httpx.HTTPStatusError):
                detail = f"returned {e.response.status_code}: {e.response.text[:500]}"
            else:
                detail = f"failed: {type(e).__name__}: {e}"
            logger.warning(
                f"Capability {capability.name} invocation failed",
                capability=capability.name,
                endpoint=capability.endpoint_name,
                error_code=code.value,
                error=str(e),
            )
            raise_tool_error(f"Capability {capability.name} {detail}", code)

        return [TextContent(type="text", text=json.dumps(transport.from_wire(result)))]

    meta = {"fangorn": {"workspace_id": capability.workspace_id}}
    annotations = MCPToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=True,
    )

    return Tool(
        fn=handler,
        name=capability.name,
        title=capability.name,
        description=description or f"ML capability {capability.name}",
        parameters=schema,
        annotations=annotations.model_dump(by_alias=True),
        fn_metadata=fn_metadata,
        is_async=True,
        context_kwarg="ctx",
        meta=meta,
    )


def fastmcp_tools_dict(app: FangornMCP) -> dict[str, Tool]:
    """Return FastMCP's runtime tool registry.

    FastMCP exposes ``@app.tool`` for decorator-time registration but
    doesn't ship a public API for *dynamic* registration after the app
    is constructed. The ``_tool_manager._tools`` dict IS the runtime
    registry — every read (``list_tools``, ``call_tool``) iterates it.
    We poke directly into that dict to install/remove per-capability
    tools as capability rows are upserted/deleted, mirroring the
    pattern Xylem's passthrough manager uses (see
    ``src/xylem/fangorn/xylem/infrastructure/mcp/passthrough.py``). Wrapping
    the double-private access in one helper keeps the pattern
    searchable and gives us one place to migrate if FastMCP adds a
    public surface.
    """
    return app._tool_manager._tools


def register_capability_tool(
    app: FangornMCP,
    capability: Capability,
    predict: KServePredictClient,
    verifier: KServeEndpointVerifier,
) -> None:
    """Install the capability's tool into FastMCP's tool manager."""
    tool = build_capability_tool(capability, predict, verifier)
    fastmcp_tools_dict(app)[capability.name] = tool
    logger.info(
        f"Registered capability tool: {capability.name}",
        workspace_id=capability.workspace_id,
        endpoint_name=capability.endpoint_name,
    )


def unregister_capability_tool(app: FangornMCP, name: str) -> None:
    """Remove the capability's tool from FastMCP's tool manager."""
    removed = fastmcp_tools_dict(app).pop(name, None)
    if removed is not None:
        logger.info(f"Unregistered capability tool: {name}")


async def rebuild_tools_from_store(
    app: FangornMCP,
    store: CapabilitiesStore,
    predict: KServePredictClient,
    verifier: KServeEndpointVerifier,
) -> int:
    """Called at lifespan startup. Rebuilds the dynamic tool set.

    For each persisted capability, we verify the underlying KServe ISVC
    still exists AND still carries the correct workspace label before
    registering the tool locally. If the ISVC is missing (e.g. was
    deleted while the capabilities pod was down) or has drifted, we
    skip registration and log a loud warning. This is the startup
    equivalent of the register-time smoke test: we refuse to expose a
    tool whose serving side is demonstrably broken.
    """
    caps = await store.list_all()
    registered = 0
    skipped: list[str] = []
    for cap in caps:
        try:
            await verifier.verify_belongs_to(cap.endpoint_name, cap.workspace_id)
        except EndpointVerificationError as e:
            skipped.append(cap.name)
            logger.warning(
                f"Startup: skipping capability {cap.name} — endpoint "
                "verification failed. Tool will NOT be exposed until "
                "the ISVC is recreated or the capability is "
                "re-registered.",
                capability=cap.name,
                workspace_id=cap.workspace_id,
                endpoint=cap.endpoint_name,
                error=str(e),
            )
            continue
        try:
            register_capability_tool(app, cap, predict, verifier)
            registered += 1
        except Exception as e:
            skipped.append(cap.name)
            logger.exception(f"Failed to restore capability {cap.name} at startup: {e}")
    logger.info(
        f"Rebuilt {registered} capability tool(s) from catalogue "
        f"({len(skipped)} skipped)",
        registered=registered,
        skipped=skipped,
    )
    return registered


__all__ = [
    "build_capability_tool",
    "canonical_capability_name",
    "classify_predict_error",
    "ensure_feature_order",
    "fastmcp_tools_dict",
    "predict_until_ready",
    "rebuild_tools_from_store",
    "register_capability_tool",
    "smoke_test_endpoint",
    "smoke_testable",
    "unregister_capability_tool",
    "validate_dataset_refs",
    "workspace_data_prefix",
]
