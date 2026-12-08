"""Tests for the capability transport registry.

The transport layer sits between the agent-facing MCP tool surface and
the wire KServe's predictor expects. Each kind has three methods:
``build_sample`` (for the register-time smoke test), ``to_wire``
(for invocation), and ``from_wire`` (to normalise the response).

These tests exercise each kind's contract in isolation so the
capabilities server can rely on the registry without duplicating the
shape assertions at every call site.
"""

from __future__ import annotations

import base64

import pytest

from fangorn.heartwood.enums import CapabilityKind
from fangorn.roots.mlops.common.capability_transport import (
    TransportBuildError,
    dataset_ref_property_names,
    get_transport,
    has_dataset_ref_property,
    is_dataset_ref_schema,
)

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class TestRegistry:
    def test_all_enum_values_have_transports(self):
        """Every ``CapabilityKind`` member must be dispatchable — if it
        isn't, the smoke path and the invocation handler both 500 at
        runtime on the first row that carries the orphaned kind."""
        for kind in CapabilityKind:
            transport = get_transport(kind)
            assert transport.kind == kind

    def test_get_transport_accepts_string_value(self):
        """DB rows carry ``kind`` as text; the registry must accept the
        string without a manual coerce at every callsite."""
        transport = get_transport("tabular")
        assert transport.kind == CapabilityKind.TABULAR

    def test_unknown_kind_raises_with_valid_list(self):
        with pytest.raises(ValueError, match="Unknown capability kind"):
            get_transport("not-a-kind")


# ---------------------------------------------------------------------------
# Tabular — sklearn, xgboost, MLflow ColSpec.
# ---------------------------------------------------------------------------


class TestTabularTransport:
    def setup_method(self):
        self.transport = get_transport(CapabilityKind.TABULAR)

    def test_build_sample_covers_every_property_in_order(self):
        """sklearn rejects missing features regardless of JSON Schema's
        ``required`` list — we must populate every declared property
        and preserve insertion order for ``_check_feature_names``."""
        schema = {
            "type": "object",
            "properties": {
                "temperature": {"type": "number"},
                "humidity": {"type": "integer"},
                "wind_speed": {"type": "number"},
            },
            "required": ["temperature"],
        }
        sample = self.transport.build_sample(schema)
        assert list(sample.keys()) == ["temperature", "humidity", "wind_speed"]
        assert sample == {"temperature": 0.0, "humidity": 0, "wind_speed": 0.0}

    def test_build_sample_tolerates_pydantic_anyof_shape(self):
        """Round-trips through ``model_json_schema()`` turn optional
        numerics into ``{"anyOf": [{"type": "integer"}, {"type":
        "null"}]}``. Without the anyOf fallback we'd emit a string
        placeholder and sklearn would reject the type."""
        schema = {
            "type": "object",
            "properties": {
                "humidity": {
                    "anyOf": [{"type": "integer"}, {"type": "null"}],
                    "default": None,
                }
            },
        }
        sample = self.transport.build_sample(schema)
        assert sample == {"humidity": 0}

    def test_build_sample_uses_enum_first_value(self):
        schema = {
            "type": "object",
            "properties": {"region": {"type": "string", "enum": ["NA", "EU"]}},
        }
        assert self.transport.build_sample(schema) == {"region": "NA"}

    def test_build_sample_without_properties_raises(self):
        with pytest.raises(TransportBuildError, match="no properties"):
            self.transport.build_sample({"type": "object"})

    def test_build_sample_with_explicit_override(self):
        """An author-supplied ``sample_input`` short-circuits synthesis
        — critical for capabilities whose signatures can't capture a
        value constraint (e.g. a classifier trained on specific
        strings)."""
        schema = {"type": "object", "properties": {"x": {"type": "number"}}}
        override = {"x": 42.0}
        assert self.transport.build_sample(schema, override) == override

    def test_to_wire_preserves_schema_order(self):
        """Agent kwargs often arrive alphabetical; the wire body must
        match training-time column order so ``_check_feature_names``
        passes."""
        schema = {
            "type": "object",
            "properties": {
                "c": {"type": "number"},
                "a": {"type": "number"},
                "b": {"type": "number"},
            },
        }
        body, ct = self.transport.to_wire(schema, {"a": 1.0, "b": 2.0, "c": 3.0})
        assert ct == "application/json"
        assert body == {"instances": [{"c": [3.0], "a": [1.0], "b": [2.0]}]}
        assert list(body["instances"][0].keys()) == ["c", "a", "b"]

    def test_to_wire_drops_none_values(self):
        schema = {"type": "object", "properties": {"x": {"type": "number"}}}
        body, _ = self.transport.to_wire(schema, {"x": 1.0, "extra": None})
        assert body == {"instances": [{"x": [1.0]}]}

    def test_to_wire_empty_row_raises_clear_error(self):
        """An empty payload must fail with a named cause, not reach sklearn as a
        zero-column frame ("at least one array or dtype is required")."""
        schema = {"type": "object", "properties": {"x": {"type": "number"}}}
        with pytest.raises(TransportBuildError, match="No features to predict on"):
            self.transport.to_wire(schema, {})

    def test_to_wire_honours_feature_order_extension(self):
        """Schemas that have been round-tripped through PostgreSQL JSONB
        have alphabetised ``properties`` keys — the real training order
        survives in the ``x-fangorn-feature-order`` extension. Without
        this override, a capability registered with training order
        ``[temperature, humidity, wind_speed, pressure]`` would reach
        KServe alphabetised (``humidity, pressure, temperature,
        wind_speed``) and sklearn's ``_check_feature_names`` would 500.
        """
        jsonb_normalised_schema = {
            "type": "object",
            # JSONB-sorted property keys (alphabetical).
            "properties": {
                "humidity": {"type": "integer"},
                "pressure": {"type": "integer"},
                "temperature": {"type": "number"},
                "wind_speed": {"type": "number"},
            },
            # Array preserves order through JSONB — this is the source
            # of truth for column order.
            "x-fangorn-feature-order": [
                "temperature",
                "humidity",
                "wind_speed",
                "pressure",
            ],
        }
        # Caller sends features in yet-another order.
        payload = {
            "pressure": 1013,
            "temperature": 22.1,
            "humidity": 45,
            "wind_speed": 12.5,
        }
        body, _ = self.transport.to_wire(jsonb_normalised_schema, payload)
        assert list(body["instances"][0].keys()) == [
            "temperature",
            "humidity",
            "wind_speed",
            "pressure",
        ]

    def test_build_sample_honours_feature_order_extension(self):
        """Synthetic smoke samples must respect the extension too —
        otherwise the register-time smoke sends alphabetised columns
        and triggers the same sklearn rejection."""
        schema = {
            "type": "object",
            "properties": {
                "humidity": {"type": "integer"},
                "pressure": {"type": "integer"},
                "temperature": {"type": "number"},
                "wind_speed": {"type": "number"},
            },
            "x-fangorn-feature-order": [
                "temperature",
                "humidity",
                "wind_speed",
                "pressure",
            ],
        }
        sample = self.transport.build_sample(schema)
        assert list(sample.keys()) == [
            "temperature",
            "humidity",
            "wind_speed",
            "pressure",
        ]

    def test_from_wire_is_identity(self):
        resp = {"predictions": [0, 1]}
        assert self.transport.from_wire(resp) is resp


# ---------------------------------------------------------------------------
# Tensor — PyTorch / TensorFlow / CV / FFT.
# ---------------------------------------------------------------------------


class TestTensorTransport:
    def setup_method(self):
        self.transport = get_transport(CapabilityKind.TENSOR)

    def test_build_sample_emits_zero_tensor(self):
        """A 1-D tensor input under the canonical ``input`` key."""
        schema = {
            "type": "object",
            "properties": {"input": {"type": "array", "items": {"type": "number"}}},
        }
        sample = self.transport.build_sample(schema)
        assert sample == {"input": [0.0]}

    def test_build_sample_nested_rank(self):
        """Nested ``array`` wrappers project nested rank — a 3×3 matrix
        would be ``items: {items: {type: number}}``."""
        schema = {
            "type": "object",
            "properties": {
                "input": {
                    "type": "array",
                    "items": {
                        "type": "array",
                        "items": {"type": "number"},
                    },
                }
            },
        }
        sample = self.transport.build_sample(schema)
        assert sample == {"input": [[0.0]]}

    def test_to_wire_wraps_tensor_in_instances(self):
        schema = {"type": "object", "properties": {"input": {"type": "array"}}}
        body, ct = self.transport.to_wire(schema, {"input": [[1, 2, 3]]})
        assert ct == "application/json"
        assert body == {"instances": [[[1, 2, 3]]]}

    def test_to_wire_missing_input_raises(self):
        with pytest.raises(TransportBuildError):
            self.transport.to_wire({}, {"not_input": "bad"})


# ---------------------------------------------------------------------------
# Text — NLP classifiers, fine-tuned LLMs.
# ---------------------------------------------------------------------------


class TestTextTransport:
    def setup_method(self):
        self.transport = get_transport(CapabilityKind.TEXT)

    def test_build_sample_returns_non_empty_placeholder(self):
        """Empty strings trip some tokenisers; the placeholder must be
        non-empty so reachable endpoints can score it."""
        sample = self.transport.build_sample({})
        assert isinstance(sample["input"], str)
        assert sample["input"]

    def test_to_wire_wraps_in_instances(self):
        body, ct = self.transport.to_wire({}, {"input": "hello"})
        assert ct == "application/json"
        assert body == {"instances": ["hello"]}

    def test_to_wire_rejects_non_string(self):
        with pytest.raises(TransportBuildError):
            self.transport.to_wire({}, {"input": 42})


# ---------------------------------------------------------------------------
# Bytes — opaque blob endpoints.
# ---------------------------------------------------------------------------


class TestBytesTransport:
    def setup_method(self):
        self.transport = get_transport(CapabilityKind.BYTES)

    def test_build_sample_is_valid_base64(self):
        sample = self.transport.build_sample({})
        # Round-trips — proves it's a valid base64 string.
        base64.b64decode(sample["input"], validate=True)

    def test_to_wire_decodes_to_bytes_with_octet_stream(self):
        payload = {"input": base64.b64encode(b"hello").decode("ascii")}
        body, ct = self.transport.to_wire({}, payload)
        assert body == b"hello"
        assert ct == "application/octet-stream"

    def test_to_wire_rejects_invalid_base64(self):
        with pytest.raises(TransportBuildError):
            self.transport.to_wire({}, {"input": "not!!base64@@@"})

    def test_from_wire_encodes_raw_bytes(self):
        """If the runtime responds with raw bytes, the MCP result must
        stay JSON-typed — base64 round-trip keeps the envelope JSONable."""
        result = self.transport.from_wire(b"\x00\x01\x02")
        assert "output_b64" in result
        assert base64.b64decode(result["output_b64"]) == b"\x00\x01\x02"

    def test_from_wire_passes_json_through(self):
        resp = {"predictions": ["cat"]}
        assert self.transport.from_wire(resp) is resp


# ---------------------------------------------------------------------------
# Compute — ml.deploy() predictors, JSON passthrough.
# ---------------------------------------------------------------------------


class TestComputeTransport:
    def setup_method(self):
        self.transport = get_transport(CapabilityKind.COMPUTE)

    def test_build_sample_gives_an_array_property_one_element(self):
        """An array is the common compute payload (a signal), and an EMPTY
        signal is a degenerate input most predictors reject — an FFT over zero
        samples raises, and the smoke test would read that 500 as drift."""
        schema = {
            "type": "object",
            "properties": {
                "signal": {"type": "array", "items": {"type": "number"}},
                "stride_hours": {"type": "number"},
            },
        }
        sample = self.transport.build_sample(schema)
        assert sample["signal"] == [0.0]
        assert isinstance(sample["stride_hours"], (int, float))

    def test_build_sample_covers_every_declared_property(self):
        schema = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "count": {"type": "integer"},
                "enabled": {"type": "boolean"},
            },
        }
        sample = self.transport.build_sample(schema)
        assert set(sample) == {"name", "count", "enabled"}

    def test_build_sample_prefers_an_explicit_override(self):
        override = {"dataset": {"location": "s3://bucket/ws/a.parquet"}}
        schema = {"type": "object", "properties": {"dataset": {"type": "object"}}}
        assert self.transport.build_sample(schema, override) == override

    def test_build_sample_without_properties_is_empty(self):
        """A schema-less compute capability is smoke-tested with an empty
        payload rather than raising — some predictors take no arguments."""
        assert self.transport.build_sample({"type": "object"}) == {}

    def test_to_wire_wraps_the_payload_unchanged(self):
        payload = {"signal": [1.0, 2.0], "stride_hours": 3.0}
        body, ct = self.transport.to_wire({}, payload)
        assert body == {"instances": [payload]}
        assert ct == "application/json"

    def test_from_wire_passes_a_dict_through(self):
        resp = {"predictions": [1], "track_ids": ["a"]}
        assert self.transport.from_wire(resp) is resp

    def test_from_wire_wraps_a_non_dict_response(self):
        assert self.transport.from_wire([1, 2]) == {"output": [1, 2]}


class TestDatasetRefPredicates:
    """ANY vs ALL — the two predicates answer different questions.

    ``has_dataset_ref_property`` gates smoke-testability: ONE unsynthesisable
    handle is enough to spoil the whole payload. ``is_dataset_ref_schema``
    decides whether a capability takes handles *instead of* feature columns,
    which is what batch scoring needs to know. A mixed schema separates them,
    so collapsing the two would silently break one caller.
    """

    MIXED = {
        "type": "object",
        "properties": {
            "dataset": {"type": "object"},
            "threshold": {"type": "number"},
        },
    }
    HANDLES_ONLY = {"type": "object", "properties": {"dataset": {"type": "object"}}}
    COLUMNS_ONLY = {
        "type": "object",
        "properties": {"speed_mean": {"type": "number"}},
    }

    def test_mixed_schema_has_a_handle_but_is_not_handles_only(self):
        assert has_dataset_ref_property(self.MIXED) is True
        assert is_dataset_ref_schema(self.MIXED) is False

    def test_names_only_the_handle_properties(self):
        assert dataset_ref_property_names(self.MIXED) == ["dataset"]
        assert dataset_ref_property_names(self.COLUMNS_ONLY) == []

    def test_handles_only_satisfies_both(self):
        assert has_dataset_ref_property(self.HANDLES_ONLY) is True
        assert is_dataset_ref_schema(self.HANDLES_ONLY) is True

    def test_feature_columns_satisfy_neither(self):
        assert has_dataset_ref_property(self.COLUMNS_ONLY) is False
        assert is_dataset_ref_schema(self.COLUMNS_ONLY) is False

    @pytest.mark.parametrize("schema", [None, {}, {"type": "object"}])
    def test_empty_schemas_satisfy_neither(self, schema):
        assert has_dataset_ref_property(schema) is False
        assert is_dataset_ref_schema(schema) is False

    # An OPTIONAL handle carries no top-level "type" — the type sits in an
    # anyOf branch beside null, which is what `model_json_schema()` emits and
    # what agent-authored `ml.deploy` schemas copy. Read as a plain property it
    # looked like a feature column, so a handle-only capability stopped being
    # recognised as one and batch scoring built a UDF over a literal "dataset"
    # column no dataset has.
    OPTIONAL_HANDLE = {
        "type": "object",
        "properties": {
            "dataset": {"anyOf": [{"type": "object"}, {"type": "null"}]},
        },
    }
    OPTIONAL_HANDLE_ONE_OF = {
        "type": "object",
        "properties": {
            "dataset": {"oneOf": [{"type": "object"}, {"type": "null"}]},
        },
    }

    @pytest.mark.parametrize("schema", [OPTIONAL_HANDLE, OPTIONAL_HANDLE_ONE_OF])
    def test_an_optional_handle_counts_as_a_handle(self, schema):
        assert has_dataset_ref_property(schema) is True
        assert is_dataset_ref_schema(schema) is True

    def test_an_optional_feature_column_is_still_a_column(self):
        """The anyOf tolerance must not sweep in optional scalars: the branch
        type is what decides, not the presence of anyOf."""
        schema = {
            "type": "object",
            "properties": {
                "speed_mean": {"anyOf": [{"type": "number"}, {"type": "null"}]},
            },
        }
        assert has_dataset_ref_property(schema) is False
        assert is_dataset_ref_schema(schema) is False

    def test_an_optional_handle_beside_a_column_is_still_mixed(self):
        schema = {
            "type": "object",
            "properties": {
                "dataset": {"anyOf": [{"type": "object"}, {"type": "null"}]},
                "threshold": {"type": "number"},
            },
        }
        assert has_dataset_ref_property(schema) is True
        assert is_dataset_ref_schema(schema) is False


# A "passthrough" kind (arbitrary JSON forwarded unchanged) is
# deliberately deferred to a follow-up MR. See fangorn.heartwood.enums.CapabilityKind
# for the plan; it needs a security model before it ships.
