"""Capability transport strategies — the adapter between an MCP
tool's JSON-Schema boundary and the wire contract a KServe predictor
expects.

Registered capabilities cover every ML / analytics runtime we
plan to host: sklearn + xgboost tabular models, PyTorch / TensorFlow
tensor models, NLP text classifiers, raw-bytes preprocessors, and
arbitrary SciPy / SQL / SDK-authored endpoints. Each of those runtimes
exposes a different wire shape. If the capabilities server hard-coded
one shape (as it did before this module), every new runtime required
changes in four places (smoke test, MCP handler, wire wrapper, schema
conversion) and silent bugs slipped in between them.

This module collapses that surface into a single protocol — a
``CapabilityTransport`` implementation — with exactly three methods:

* :meth:`CapabilityTransport.build_sample` synthesises a payload the
  register-time smoke test can send without knowing anything about the
  model.
* :meth:`CapabilityTransport.to_wire` translates the structured kwargs
  the caller sent to an MCP tool invocation into the body + content-type
  a KServe predictor understands.
* :meth:`CapabilityTransport.from_wire` coerces the predictor's
  response into JSON that flows back through the tool-result surface.

Adding a runtime is a single-file change: write the strategy, register
it, point the training path at the new ``kind``. No edits in the
smoke test, handler, or wire client.

Closed enum of kinds, modelled after SageMaker's content-type
contract:

======== ==================================================== ============================
``kind`` Agent-facing input shape                             Backing runtimes
======== ==================================================== ============================
tabular  ``{feature: value, ...}`` — feature-flat dict        sklearn, xgboost, any
                                                              MLflow ColSpec model
tensor   ``{input: [[...]]}`` — typed ndarray                 PyTorch, TensorFlow, CV,
                                                              FFT, embeddings
text     ``{input: "..."}`` — a single string                 NLP classifiers, fine-tuned
                                                              LLMs, text embedders
bytes    ``{input: "<base64>"}`` — opaque blob                image/audio/PDF
                                                              preprocessors
======== ==================================================== ============================

A fifth "passthrough" kind (arbitrary JSON forwarded unchanged) is
tracked for a follow-up MR. It needs its own security story — bounded
schemas, content-type allow-lists, probably per-capability
input/output validation — which this MR intentionally doesn't attempt.

Every kind produces a KServe v1 ``instances`` envelope or declares its
own content-type. ``from_wire`` always returns a JSON-serializable
object — MCP tool results are JSON-typed at the boundary, so even a
``bytes`` response gets base64-encoded back.

Why this lives in ``fangorn.roots.mlops.common``: both the training half
(``roots-mlops-training``) and the serving half (``roots-mlops-capabilities``) need to
agree on kind semantics (training picks the kind; serving invokes it
through the transport). One module shared by the MLOps domain keeps them
from drifting.
"""

from __future__ import annotations

import base64
from typing import Any, Protocol

from fangorn.heartwood.enums import CapabilityKind
from fangorn.roots.core.schema_fields import FEATURE_ORDER_EXTENSION, json_schema_type

_DEFAULT_CONTENT_TYPE = "application/json"


def _feature_order(input_schema: dict[str, Any] | None) -> list[str] | None:
    """Return the declared feature order from the schema, or ``None``.

    Prefers the explicit ``x-fangorn-feature-order`` extension (which
    survives JSONB persistence). Callers that haven't set the
    extension yet — unit tests with hand-authored schemas, fresh
    registrations before the server's pre-persist hook fires — fall
    back to ``properties.keys()`` insertion order, which is correct for
    in-memory dicts but unreliable once the schema has been through
    JSONB storage.
    """
    schema = input_schema or {}
    ext = schema.get(FEATURE_ORDER_EXTENSION)
    if isinstance(ext, list) and all(isinstance(x, str) for x in ext):
        return list(ext)
    properties = schema.get("properties") or {}
    if properties:
        return list(properties.keys())
    return None


def _object_properties(input_schema: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The schema entries named by :func:`dataset_ref_property_names`."""
    properties = (input_schema or {}).get("properties") or {}
    return [properties[name] for name in dataset_ref_property_names(input_schema)]


def dataset_ref_property_names(input_schema: dict[str, Any] | None) -> list[str]:
    """Names of a schema's object-typed properties — candidate dataset handles.

    An object-typed property is never a scorable feature column; in this
    codebase it is the ``WorkspaceObject`` handle shape
    (``{"location": "s3://..."}``) that a capability resolves itself.

    Resolves the type through :func:`json_schema_type` rather than reading
    ``prop["type"]``, so an *optional* handle counts. An optional field has no
    top-level ``type`` at all — it is ``anyOf: [{type: object}, {type: null}]``,
    the shape ``model_json_schema()`` emits and agent-authored schemas copy — so
    the direct read classified it as a feature column, and a handle-only schema
    stopped looking like one.
    """
    properties = (input_schema or {}).get("properties") or {}
    return [
        name
        for name, prop in properties.items()
        if isinstance(prop, dict) and json_schema_type(prop) == "object"
    ]


def has_dataset_ref_property(input_schema: dict[str, Any] | None) -> bool:
    """Whether ANY property is a dataset handle.

    Used where a single unsynthesisable argument is enough to change
    behaviour — register-time smoke testing cannot invent a handle that points
    at real workspace data, so one such property spoils the whole payload.
    """
    return bool(_object_properties(input_schema))


def is_dataset_ref_schema(input_schema: dict[str, Any] | None) -> bool:
    """Whether the schema describes dataset handles *instead of* feature columns.

    A capability that engineers its own features advertises
    ``{"dataset": {"type": "object"}}`` and names no columns at all. Batch
    scoring checks this before reading the schema as a feature order —
    otherwise it would build a UDF over a literal ``"dataset"`` column no
    dataset has. Every property must be object-typed: a schema mixing a handle
    with real columns still has columns worth reading. An empty schema is
    *unknown*, not a handle.
    """
    properties = (input_schema or {}).get("properties") or {}
    if not properties:
        return False
    return len(_object_properties(input_schema)) == len(properties)


class CapabilityTransport(Protocol):
    """Protocol every transport strategy implements.

    All three methods are pure — no I/O, no async. The capabilities
    server is responsible for running them in the right order around
    the actual predict call.
    """

    kind: CapabilityKind

    def build_sample(
        self,
        input_schema: dict[str, Any],
        sample_input: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return a payload the register-time smoke test can send.

        Args:
            input_schema: JSON Schema the capability advertises.
            sample_input: Optional caller-supplied override. Most kinds
                synthesise a valid sample from the schema; supplying this
                pins the smoke-test values when the signature can't
                capture a value constraint (e.g. a string enum the
                MLflow type system types as plain ``string``).

        Raises:
            TransportBuildError: When the schema is structurally
                incompatible with the kind (e.g. a tabular schema with
                no properties) AND no usable ``sample_input`` was
                provided.
        """
        ...

    def to_wire(
        self,
        input_schema: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[Any, str]:
        """Convert a tool-invocation payload to ``(wire_body, content_type)``.

        Args:
            input_schema: Schema the payload was validated against.
            payload: The kwargs the agent passed to the tool.

        Returns:
            ``(body, content_type)``. ``body`` is either a JSON-serialisable
            object (the client will ``json.dumps`` it) or ``bytes`` for
            kinds that emit raw payloads.
        """
        ...

    def from_wire(self, response: Any) -> Any:
        """Coerce a KServe response body to a JSON-serialisable object.

        The MCP tool-result envelope is JSON-typed, so ``bytes`` and
        other non-JSON shapes must be encoded here.
        """
        ...


class TransportBuildError(ValueError):
    """Raised when a transport can't synthesise a smoke sample.

    The register path translates this into a clear agent-facing error
    so the agent knows to supply a ``sample_input`` or pick a different
    kind.
    """


# Tabular — sklearn, xgboost, MLflow ColSpec models.


class TabularTransport:
    """Feature-flat dict in, ``{instances: [{col: [val], ...}]}`` out.

    Matches the wire contract ``kserve-sklearnserver`` expects (see
    :func:`kserve.utils.utils.get_predict_input`): each row is a dict of
    length-1 lists, which pandas accepts as a 1-row named-column
    DataFrame without an index hint. Scalar-dict rows
    (``{"f": 22.1}``) fail with ``ValueError: If using all scalar
    values, you must pass an index``.

    Column order comes from the schema's
    ``x-fangorn-feature-order`` extension (an ordered JSON array that
    survives PostgreSQL JSONB persistence) or, failing that, from the
    in-memory ``properties`` dict's insertion order. sklearn's
    ``_check_feature_names`` enforces order at ``predict`` time; any
    reorder here would surface as a 500 from KServe.

    The smoke sample populates **every** declared property, not just
    the required ones, because sklearn rejects DataFrames missing any
    ``feature_names_in_`` column. JSON Schema's "optional means may be
    absent" is stricter than sklearn's "every feature must be present."
    For tabular models we err towards the ML-native side.
    """

    kind = CapabilityKind.TABULAR

    def build_sample(
        self,
        input_schema: dict[str, Any],
        sample_input: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if sample_input is not None:
            return dict(sample_input)
        properties = (input_schema or {}).get("properties") or {}
        if not properties:
            raise TransportBuildError(
                "Tabular capability input_schema has no properties; "
                "cannot synthesise a smoke sample. Ensure the MLflow "
                "signature was logged or supply sample_input."
            )
        order = _feature_order(input_schema) or list(properties.keys())
        # Build the sample in the authoritative order so every downstream
        # consumer (wire, logs, the response body) sees training order.
        return {
            name: _placeholder_for(properties[name])
            for name in order
            if name in properties
        }

    def to_wire(
        self,
        input_schema: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[Any, str]:
        non_null = {k: v for k, v in payload.items() if v is not None}
        order = _feature_order(input_schema)
        if order:
            row: dict[str, Any] = {
                prop: non_null[prop] for prop in order if prop in non_null
            }
            # Any kwargs outside the declared order pass through at the
            # end — tolerate "extra" fields rather than silently drop them.
            for k, v in non_null.items():
                if k not in row:
                    row[k] = v
        else:
            row = non_null
        if not row:
            # No features survived — an empty instance reaches sklearn as a
            # zero-column frame and 500s with the opaque "at least one array or
            # dtype is required". Fail here with a message that names the cause.
            raise TransportBuildError(
                "No features to predict on: the payload produced an empty row. "
                "Either the payload was empty or its keys matched none of the "
                f"capability's features (declared: {_feature_order(input_schema)}, "
                f"payload keys: {sorted(payload)})."
            )
        # Each feature wrapped as a length-1 list so pandas treats the
        # row as a named-column DataFrame.
        instance = {k: [v] for k, v in row.items()}
        return {"instances": [instance]}, _DEFAULT_CONTENT_TYPE

    def from_wire(self, response: Any) -> Any:
        return response


# Tensor — PyTorch / TensorFlow, CV, FFT, embeddings.

_TENSOR_INPUT_KEY = "input"


class TensorTransport:
    """ndarray in, ``{instances: [...]}`` out.

    Agent-facing shape is always ``{input: [[...]]}`` — one wrapped
    ndarray under a fixed key. The schema's ``properties.input`` should
    declare a nested ``array`` type; when it doesn't (or isn't present)
    we treat any caller-supplied positional list as the tensor.

    Smoke-sample synthesis builds a zero-filled array matching the
    schema's declared dimensionality. If the schema is a bare array
    without shape hints, we emit a single-element 1-D array — enough
    for most runtimes to validate the pipeline without meaningful
    numerics.
    """

    kind = CapabilityKind.TENSOR

    def build_sample(
        self,
        input_schema: dict[str, Any],
        sample_input: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if sample_input is not None:
            return dict(sample_input)
        properties = (input_schema or {}).get("properties") or {}
        input_spec = properties.get(_TENSOR_INPUT_KEY) or (input_schema or {})
        tensor = _zero_tensor_for(input_spec)
        return {_TENSOR_INPUT_KEY: tensor}

    def to_wire(
        self,
        input_schema: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[Any, str]:
        tensor = payload.get(_TENSOR_INPUT_KEY)
        if tensor is None:
            # Tolerate callers that sent the ndarray directly without the
            # "input" key — some sdk-wrapped flows send the bare list.
            if isinstance(payload, list):
                tensor = payload
            else:
                tensor = next(
                    (v for v in payload.values() if isinstance(v, list)), None
                )
        if tensor is None:
            raise TransportBuildError(
                "Tensor capability expects a list-typed 'input' in the payload."
            )
        return {"instances": [tensor]}, _DEFAULT_CONTENT_TYPE

    def from_wire(self, response: Any) -> Any:
        return response


# Text — NLP classifiers, fine-tuned LLMs.

_TEXT_INPUT_KEY = "input"


class TextTransport:
    """Single-string in, ``{instances: ["..."]}`` out.

    Agent-facing shape is ``{input: "some text"}``. The wire body is a
    KServe ``instances`` list of one string — that's the shape
    ``huggingfaceserver`` and most NLP runtimes parse natively.

    Smoke sample is a fixed non-empty placeholder ("smoke-test"). An
    empty string trips some tokenisers' minimum-length checks.
    """

    kind = CapabilityKind.TEXT

    def build_sample(
        self,
        input_schema: dict[str, Any],
        sample_input: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if sample_input is not None:
            return dict(sample_input)
        return {_TEXT_INPUT_KEY: "smoke-test"}

    def to_wire(
        self,
        input_schema: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[Any, str]:
        text = payload.get(_TEXT_INPUT_KEY)
        if not isinstance(text, str):
            raise TransportBuildError(
                "Text capability expects a string 'input' in the payload."
            )
        return {"instances": [text]}, _DEFAULT_CONTENT_TYPE

    def from_wire(self, response: Any) -> Any:
        return response


# Bytes — opaque blobs for image/audio/PDF preprocessors.


class BytesTransport:
    """base64-encoded blob in, raw POST body out.

    Agent-facing shape is ``{input: "<base64>"}``. At the wire we decode
    to ``bytes`` and POST directly with ``Content-Type:
    application/octet-stream`` — matches the SageMaker binary-input
    convention and works with every KServe runtime that advertises a
    bytes endpoint.

    Response is assumed to be JSON (most KServe runtimes wrap outputs
    in JSON even when input was bytes). If a runtime responds with raw
    bytes, ``from_wire`` base64-encodes them so the tool result stays
    JSON-typed.
    """

    kind = CapabilityKind.BYTES

    def build_sample(
        self,
        input_schema: dict[str, Any],
        sample_input: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if sample_input is not None:
            return dict(sample_input)
        # A 16-byte zero blob — small but non-empty, matches what most
        # binary pipelines will accept long enough for the runtime to
        # reject on content, not on length.
        return {_TEXT_INPUT_KEY: base64.b64encode(b"\x00" * 16).decode("ascii")}

    def to_wire(
        self,
        input_schema: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[Any, str]:
        raw = payload.get(_TEXT_INPUT_KEY)
        if not isinstance(raw, str):
            raise TransportBuildError(
                "Bytes capability expects a base64 string 'input' in the payload."
            )
        try:
            body = base64.b64decode(raw, validate=True)
        except (ValueError, TypeError) as e:
            raise TransportBuildError(f"Invalid base64 input: {e}") from e
        return body, "application/octet-stream"

    def from_wire(self, response: Any) -> Any:
        if isinstance(response, (bytes, bytearray)):
            return {"output_b64": base64.b64encode(bytes(response)).decode("ascii")}
        return response


class ComputeTransport:
    """JSON passthrough — no per-field wrapping.

    The agent's payload is forwarded to the KServe predictor as-is
    (inside the v1 ``instances`` envelope). No column-wrapping, no
    tensor reshaping. Use for ``ml.deploy()`` stateless compute
    functions that expect raw dicts.
    """

    kind = CapabilityKind.COMPUTE

    def build_sample(
        self,
        input_schema: dict[str, Any],
        sample_input: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if sample_input is not None:
            return dict(sample_input)
        props = input_schema.get("properties", {})
        sample: dict[str, Any] = {}
        for name, spec in props.items():
            # An array of numbers is the common compute payload (a signal), so
            # it gets one element rather than the shared helper's empty list —
            # an empty signal is a degenerate input most predictors reject.
            if json_schema_type(spec) == "array":
                sample[name] = [0.0]
            else:
                sample[name] = _placeholder_for(spec)
        return sample

    def to_wire(
        self,
        input_schema: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[Any, str]:
        return {"instances": [payload]}, "application/json"

    def from_wire(self, response: Any) -> Any:
        if isinstance(response, dict):
            return response
        return {"output": response}


# Registry — one entry per kind. Add a row to register a new runtime.


_TRANSPORTS: dict[CapabilityKind, CapabilityTransport] = {
    CapabilityKind.TABULAR: TabularTransport(),
    CapabilityKind.TENSOR: TensorTransport(),
    CapabilityKind.TEXT: TextTransport(),
    CapabilityKind.BYTES: BytesTransport(),
    CapabilityKind.COMPUTE: ComputeTransport(),
}


def get_transport(kind: str | CapabilityKind) -> CapabilityTransport:
    """Look up the transport for a kind, with a helpful error on typos.

    Accepts both the enum and its string value so callers reading
    ``kind`` out of a DB row don't need to coerce first.
    """
    if isinstance(kind, str):
        try:
            kind = CapabilityKind(kind)
        except ValueError as e:
            valid = ", ".join(k.value for k in CapabilityKind)
            raise ValueError(
                f"Unknown capability kind {kind!r}; valid kinds: {valid}"
            ) from e
    return _TRANSPORTS[kind]


def _placeholder_for(prop: dict[str, Any]) -> Any:
    """Return a type-correct placeholder value for one JSON-Schema property."""
    enum = prop.get("enum")
    if isinstance(enum, list) and enum:
        return enum[0]
    t = json_schema_type(prop)
    if t == "integer":
        return 0
    if t == "number":
        return 0.0
    if t == "boolean":
        return False
    if t == "array":
        return []
    if t == "object":
        return {}
    return ""


def _zero_tensor_for(prop: dict[str, Any]) -> Any:
    """Build a zero-filled value (scalar or array) for a tensor schema.

    Walks nested ``array`` wrappers to synthesise the right rank. Each
    dimension collapses to length 1 unless the schema's ``minItems``
    pins a specific size — enough to exercise the pipeline without
    large placeholder data.

    Returns a scalar placeholder at the leaf and wraps upward at each
    ``array`` layer. So an N-dimensional tensor schema (``array`` of
    ``array`` … of ``number``) produces an N-dimensional nested list.
    """
    if json_schema_type(prop) != "array":
        return _placeholder_for(prop)
    items = prop.get("items") or {}
    size = int(prop.get("minItems") or 1)
    return [_zero_tensor_for(items) for _ in range(size)]
