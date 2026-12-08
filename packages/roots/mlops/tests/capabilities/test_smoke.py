"""Tests for the register-time smoke path.

Two pieces:

* ``_smoke_test_endpoint`` — wraps the predict call and classifies the
  outcome. Failures here block the capability registration.
* Interaction with the transport registry — the smoke path delegates
  sample synthesis and wire-shaping to
  :mod:`fangorn.roots.mlops.common.capability_transport`; transport-level behaviour
  has its own tests in ``test_transport.py``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from fangorn.heartwood.enums import CapabilityKind

_WEATHER_INPUT = {
    "type": "object",
    "properties": {"temperature": {"type": "number"}},
}
_LABELS_OUTPUT = {
    "type": "object",
    "properties": {
        "predictions": {
            "type": "array",
            "items": {"enum": ["clear", "rain", "storm"]},
        }
    },
    "required": ["predictions"],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ROOTS_CAPABILITIES_POSTGRES_DSN", "postgresql://u@h/db")
    monkeypatch.setenv("ROOTS_CAPABILITIES_WARDEN_URL", "http://warden:8010")


@pytest.fixture
def smoke_test():
    from fangorn.roots.mlops.capabilities._dynamic import (
        smoke_test_endpoint as _smoke_test_endpoint,
    )

    return _smoke_test_endpoint


@pytest.fixture
def fake_clock(monkeypatch):
    """Deterministic, instant control of the smoke test's wall-clock budget.

    The warm-up loop bounds itself with a ``time.monotonic()`` deadline, so a
    real clock would make budget tests depend on wall time (slow + flaky).
    Patch both ``time.monotonic`` and ``asyncio.sleep`` in ``_dynamic`` so the
    virtual clock only advances when the code sleeps — retries happen instantly
    and the deadline is hit deterministically. Returns the ``slept`` list for
    assertions.
    """
    state = {"now": 1000.0}
    slept: list[float] = []

    async def _sleep(s):
        slept.append(s)
        state["now"] += s  # advance virtual time by the (possibly clamped) sleep

    monkeypatch.setattr(
        "fangorn.roots.mlops.capabilities._dynamic.time.monotonic", lambda: state["now"]
    )
    monkeypatch.setattr(
        "fangorn.roots.mlops.capabilities._dynamic.asyncio.sleep", _sleep
    )
    return slept


class TestSmokeTestEndpoint:
    @pytest.mark.asyncio
    async def test_success_returns_ok(self, smoke_test):
        """KServe accepted the synthetic sample — capability is safe
        to register."""
        predict = AsyncMock()
        predict.predict = AsyncMock(return_value={"predictions": ["clear"]})
        schema = {
            "type": "object",
            "properties": {"temperature": {"type": "number"}},
            "required": ["temperature"],
        }

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-classify-weather",
            kind=CapabilityKind.TABULAR,
            input_schema=schema,
            sample_input=None,
        )

        assert report["ok"] is True
        assert report["endpoint"] == "mlops-serve-classify-weather"
        assert report["kind"] == "tabular"
        assert report["sample_sent"] == {"temperature": 0.0}
        # The wire body is what hit KServe; the sample is what the
        # transport synthesised. For tabular, wire wraps sample.
        predict.predict.assert_awaited_once()
        call = predict.predict.await_args
        assert call.kwargs["endpoint_name"] == "mlops-serve-classify-weather"
        assert call.kwargs["body"] == {"instances": [{"temperature": [0.0]}]}
        assert call.kwargs["content_type"] == "application/json"

    @pytest.mark.asyncio
    async def test_http_status_error_reports_code_and_body(self, smoke_test):
        """KServe returning 500 / 422 is what we're trying to catch —
        capture both the status and a snippet of the body so the
        building agent sees actionable feedback."""
        request = httpx.Request("POST", "http://x")
        response = httpx.Response(
            500, text='{"error": "schema mismatch"}', request=request
        )
        predict = AsyncMock()
        predict.predict = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "boom", request=request, response=response
            )
        )
        schema = {
            "type": "object",
            "properties": {"temperature": {"type": "number"}},
            "required": ["temperature"],
        }

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-x",
            kind=CapabilityKind.TABULAR,
            input_schema=schema,
            sample_input=None,
        )

        assert report["ok"] is False
        assert "500" in report["error"]
        assert "schema mismatch" in report["error"]

    @pytest.mark.asyncio
    async def test_transport_error_skips_with_reason(self, smoke_test):
        """Transport-layer failures (DNS, connect refused, timeout)
        don't prove drift — the endpoint didn't respond either way.
        Report ``ok: True, skipped: True`` so the caller persists the
        capability; the invoke-time workspace-label verifier gates real
        traffic. A 4xx/5xx *is* drift and stays fatal (covered above).

        ``ready_timeout_s=0`` runs the one-shot path (no warmup polling) so
        the skip fallback is asserted deterministically without sleeping."""
        predict = AsyncMock()
        predict.predict = AsyncMock(side_effect=httpx.ConnectError("refused"))

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-x",
            kind=CapabilityKind.TABULAR,
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "number"}},
                "required": ["x"],
            },
            sample_input=None,
            ready_timeout_s=0,
        )

        assert report["ok"] is True
        assert report["skipped"] is True
        assert "unreachable" in report["reason"].lower()
        # One-shot: no retry when the budget is zero.
        assert predict.predict.await_count == 1

    @pytest.mark.asyncio
    async def test_warmup_polls_then_succeeds(self, smoke_test, fake_clock):
        """A predictor still warming up refuses the first connections, then
        starts serving. The smoke test must POLL through the transport errors
        and succeed once the endpoint is up — this is the deploy→register
        warmup race that otherwise registers a not-yet-serving endpoint.
        Virtual clock keeps it instant."""
        slept = fake_clock

        # Refuse twice (warming up), then serve.
        predict = AsyncMock()
        predict.predict = AsyncMock(
            side_effect=[
                httpx.ConnectError("refused"),
                httpx.ConnectError("refused"),
                {"predictions": ["clear"]},
            ]
        )

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-warming",
            kind=CapabilityKind.TABULAR,
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "number"}},
                "required": ["x"],
            },
            sample_input=None,
            ready_timeout_s=30,
            poll_interval_s=3,
        )

        assert report["ok"] is True
        assert "skipped" not in report  # actually served, not a skip
        assert predict.predict.await_count == 3
        assert slept == [3, 3]  # slept between the two retries

    @pytest.mark.asyncio
    async def test_status_error_not_retried_during_warmup(self, smoke_test, fake_clock):
        """A 4xx/5xx is real drift, not warmup — it must return immediately,
        never consuming the readiness budget."""
        slept = fake_clock
        request = httpx.Request("POST", "http://x")
        response = httpx.Response(422, text="bad schema", request=request)
        predict = AsyncMock()
        predict.predict = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "boom", request=request, response=response
            )
        )

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-drift",
            kind=CapabilityKind.TABULAR,
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "number"}},
                "required": ["x"],
            },
            sample_input=None,
            ready_timeout_s=30,
        )

        assert report["ok"] is False
        assert "422" in report["error"]
        assert predict.predict.await_count == 1  # not retried
        assert slept == []

    @pytest.mark.asyncio
    async def test_absent_isvc_skips_warmup_poll_immediately(
        self, smoke_test, monkeypatch
    ):
        """When the verifier confirms the ISVC does not exist (404), the smoke
        test must skip the warm-up poll immediately instead of waiting out the
        full budget on a DNS name that will never resolve. This is the root-cause
        fix for the component-test timeout: registering against a stub endpoint
        no longer blocks for ready_timeout_s. Without the verifier it would poll
        the entire budget (asserted by test_transport_error_skips_with_reason)."""
        slept: list[float] = []
        monkeypatch.setattr(
            "fangorn.roots.mlops.capabilities._dynamic.asyncio.sleep",
            lambda s: slept.append(s),  # noqa: ARG005
        )
        predict = AsyncMock()
        predict.predict = AsyncMock(side_effect=httpx.ConnectError("no route"))

        # Verifier confirms absence: get_workspace_id raises 404 after its retry.
        request = httpx.Request("GET", "http://k8s")
        response = httpx.Response(404, request=request)
        verifier = AsyncMock()
        verifier.get_workspace_id = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "not found", request=request, response=response
            )
        )

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-nonexistent",
            kind=CapabilityKind.TABULAR,
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "number"}},
                "required": ["x"],
            },
            sample_input=None,
            ready_timeout_s=90,  # a big budget — the point is we DON'T use it
            poll_interval_s=3,
            verifier=verifier,
        )

        assert report["ok"] is True
        assert report["skipped"] is True
        assert "does not exist" in report["reason"].lower()
        # The whole point: one predict attempt, then immediate skip. No polling.
        assert predict.predict.await_count == 1
        assert slept == []

    @pytest.mark.asyncio
    async def test_existing_isvc_still_polls_warmup(self, smoke_test, fake_clock):
        """A verifier that confirms the ISVC EXISTS (pod warming up) must not
        short-circuit — the deploy->register warm-up race stays covered. The
        endpoint refuses twice, then serves."""
        slept = fake_clock
        predict = AsyncMock()
        predict.predict = AsyncMock(
            side_effect=[
                httpx.ConnectError("refused"),
                httpx.ConnectError("refused"),
                {"predictions": ["clear"]},
            ]
        )
        # ISVC exists (has a workspace label) → not absent → keep polling.
        verifier = AsyncMock()
        verifier.get_workspace_id = AsyncMock(return_value="ws-1")

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-warming",
            kind=CapabilityKind.TABULAR,
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "number"}},
                "required": ["x"],
            },
            sample_input=None,
            ready_timeout_s=30,
            poll_interval_s=3,
            verifier=verifier,
        )

        assert report["ok"] is True
        assert "skipped" not in report
        assert predict.predict.await_count == 3
        assert slept == [3, 3]

    @pytest.mark.asyncio
    async def test_verifier_error_falls_back_to_polling(self, smoke_test, fake_clock):
        """If the K8s API itself errors (RBAC/timeout), existence is
        undeterminable — we must NOT short-circuit (could be a real warm-up).
        Fall back to the budget-bounded poll, then skip when it expires."""
        predict = AsyncMock()
        predict.predict = AsyncMock(side_effect=httpx.ConnectError("refused"))
        verifier = AsyncMock()
        verifier.get_workspace_id = AsyncMock(
            side_effect=RuntimeError("k8s api unreachable")
        )

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-unknown",
            kind=CapabilityKind.TABULAR,
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "number"}},
                "required": ["x"],
            },
            sample_input=None,
            ready_timeout_s=6,
            poll_interval_s=3,
            verifier=verifier,
        )

        # Undeterminable existence → polled the budget, then skipped as
        # unreachable (not the absent-skip path).
        assert report["ok"] is True
        assert report["skipped"] is True
        assert "unreachable" in report["reason"].lower()
        assert predict.predict.await_count > 1

    @pytest.mark.asyncio
    async def test_tabular_without_properties_fails_fast(self, smoke_test):
        """A tabular capability with an empty schema has nothing to
        smoke with; the transport's ``TransportBuildError`` surfaces
        via the smoke report as ``ok: False`` rather than silently
        shipping an untested endpoint."""
        predict = AsyncMock()
        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-empty",
            kind=CapabilityKind.TABULAR,
            input_schema={"type": "object"},  # no properties
            sample_input=None,
        )
        assert report["ok"] is False
        assert "no properties" in report["error"].lower()
        # No predict call should have fired — we bailed before the wire step.
        predict.predict.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_tensor_kind_hits_tensor_transport(self, smoke_test):
        """The smoke path dispatches on ``kind`` — a tensor capability
        produces a zero-tensor wire body, not a tabular feature dict."""
        predict = AsyncMock()
        predict.predict = AsyncMock(return_value={"predictions": [[0.0]]})

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-cv",
            kind=CapabilityKind.TENSOR,
            input_schema={
                "type": "object",
                "properties": {"input": {"type": "array", "items": {"type": "number"}}},
            },
            sample_input=None,
        )

        assert report["ok"] is True
        assert report["kind"] == "tensor"
        call = predict.predict.await_args
        assert call.kwargs["body"] == {"instances": [[0.0]]}


class TestSmokeOutputContract:
    """The smoke response must satisfy the capability's declared output_schema.

    The deployer declares what callers receive; a reachable endpoint that
    answers with something else is as broken as one that rejects the input.
    """

    @pytest.mark.asyncio
    async def test_score_vector_violates_declared_labels(self, smoke_test):
        """A classifier served through a runtime that emits class
        probabilities fails registration instead of shipping."""
        predict = AsyncMock()
        predict.predict = AsyncMock(
            return_value={"predictions": [[0.9997, 0.0002, 0.0001]]}
        )

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-weather",
            kind=CapabilityKind.TABULAR,
            input_schema=_WEATHER_INPUT,
            sample_input=None,
            output_schema=_LABELS_OUTPUT,
        )

        assert report["ok"] is False
        assert "predictions/0" in report["error"]
        assert report["response"] == {"predictions": [[0.9997, 0.0002, 0.0001]]}

    @pytest.mark.asyncio
    async def test_encoded_class_index_violates_declared_labels(self, smoke_test):
        predict = AsyncMock()
        predict.predict = AsyncMock(return_value={"predictions": [1]})

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-weather",
            kind=CapabilityKind.TABULAR,
            input_schema=_WEATHER_INPUT,
            sample_input=None,
            output_schema=_LABELS_OUTPUT,
        )

        assert report["ok"] is False

    @pytest.mark.asyncio
    async def test_label_response_satisfies_declared_labels(self, smoke_test):
        predict = AsyncMock()
        predict.predict = AsyncMock(return_value={"predictions": ["rain"]})

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-weather",
            kind=CapabilityKind.TABULAR,
            input_schema=_WEATHER_INPUT,
            sample_input=None,
            output_schema=_LABELS_OUTPUT,
        )

        assert report["ok"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("output_schema", [None, {}])
    async def test_undeclared_output_accepts_any_response(
        self, smoke_test, output_schema
    ):
        predict = AsyncMock()
        predict.predict = AsyncMock(return_value={"predictions": [[0.5, 0.5]]})

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-weather",
            kind=CapabilityKind.TABULAR,
            input_schema=_WEATHER_INPUT,
            sample_input=None,
            output_schema=output_schema,
        )

        assert report["ok"] is True

    @pytest.mark.asyncio
    async def test_contract_checks_the_body_callers_receive(self, smoke_test):
        """Validation runs on the transport's ``from_wire`` output — for a
        compute capability a bare list arrives wrapped under ``output``."""
        predict = AsyncMock()
        predict.predict = AsyncMock(return_value=[0.1, 0.2])

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-fft",
            kind=CapabilityKind.COMPUTE,
            input_schema={"type": "object", "properties": {"x": {"type": "number"}}},
            sample_input=None,
            output_schema={"type": "object", "required": ["output"]},
        )

        assert report["ok"] is True

    @pytest.mark.asyncio
    async def test_invalid_output_schema_is_reported(self, smoke_test):
        predict = AsyncMock()
        predict.predict = AsyncMock(return_value={"predictions": ["rain"]})

        report = await smoke_test(
            predict=predict,
            endpoint_name="mlops-serve-weather",
            kind=CapabilityKind.TABULAR,
            input_schema=_WEATHER_INPUT,
            sample_input=None,
            output_schema={"type": "list of labels"},
        )

        assert report["ok"] is False
        assert "not a valid JSON Schema" in report["error"]


class TestSmokeTestable:
    """Which capabilities a synthesised payload can legitimately exercise.

    A dataset-reference capability's payload is a handle to real workspace
    data. Nothing can invent one, so smoke-testing it would 500 the predictor
    and the smoke path would read that as signature drift — failing
    registration for every model-backed compute capability and leaving the
    model deployed but unreachable.
    """

    @pytest.fixture
    def testable(self):
        from fangorn.roots.mlops.capabilities._dynamic import smoke_testable

        return smoke_testable

    def test_feature_column_schema_is_testable(self, testable):
        assert testable(
            {"type": "object", "properties": {"speed": {"type": "number"}}}, None
        )

    def test_dataset_ref_schema_is_not_testable_without_a_sample(self, testable):
        assert not testable(
            {"type": "object", "properties": {"dataset": {"type": "object"}}}, None
        )

    def test_a_supplied_sample_makes_a_dataset_ref_testable(self, testable):
        """The caller pointed at real data, so the endpoint can be exercised."""
        assert testable(
            {"type": "object", "properties": {"dataset": {"type": "object"}}},
            {"dataset": {"location": "s3://bucket/fangorn/ws-A/query/x.parquet"}},
        )

    def test_one_handle_among_real_columns_still_blocks(self, testable):
        """A partly-synthesisable payload is not synthesisable.

        The handle would arrive as an empty placeholder and the predictor
        would raise on the missing ``location`` — indistinguishable, from the
        smoke path, from the endpoint rejecting the schema.
        """
        assert not testable(
            {
                "type": "object",
                "properties": {
                    "dataset": {"type": "object"},
                    "threshold": {"type": "number"},
                },
            },
            None,
        )

    def test_empty_schema_is_testable(self, testable):
        """No properties is *unknown*, not a handle — the existing smoke path
        already reports its own error for that case."""
        assert testable({"type": "object"}, None)
        assert testable({}, None)
