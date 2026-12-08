"""Unit tests for the MCP helper utilities in ``fixtures/mcp.py``.

These are pure unit tests — no cluster, no network, no fixtures.  They
regression-guard the three load-bearing rules encoded in
``xylem_gateway_mcp_url``'s docstring:

1. The suffix is ``/gateway/mcp/`` (NOT ``/api/v1/gateway/mcp``).
2. The trailing slash is present (FastAPI's mount returns 307 otherwise
   and MCP clients don't follow redirects).
3. Inputs that would produce a doubled ``/api/v1/api/v1`` path are
   rejected at construction time instead of silently 404-ing in teardown.

The backstory on rule 3: a variant of the doubled-path bug silently
starved KServe for 44 hours because the 404 from ``.../api/v1/api/v1/...``
was swallowed by ``except Exception: pass`` in test teardown, leaving
stale endpoints behind on every failed build.
"""

from __future__ import annotations

import json

import pytest
from fixtures.mcp import (
    assert_invocation_success,
    assert_prediction_values_are_labels,
    assert_predictions_are_labels,
    check_transient_invocation,
    cleanup_error,
    extract_prediction_values,
    prediction_values_from_body,
    xylem_gateway_mcp_url,
)
from mcp.types import CallToolResult, TextContent

pytestmark = pytest.mark.static


def _result(*, is_error: bool, text: str = "") -> CallToolResult:
    """A minimal CallToolResult, as the MCP SDK would hand one to teardown."""
    return CallToolResult(
        isError=is_error,
        content=[TextContent(type="text", text=text)] if text else [],
    )


def _prediction_result(body: object) -> CallToolResult:
    """A CallToolResult whose single text item is ``body`` JSON-encoded, the
    exact shape the capability transport produces (``from_wire`` is identity,
    then ``json.dumps``)."""
    return CallToolResult(
        isError=False,
        content=[TextContent(type="text", text=json.dumps(body))],
    )


class TestXylemGatewayMcpUrlHappyPath:
    """Rules 1 and 2: shape of the produced URL."""

    def test_suffix_is_gateway_mcp_with_trailing_slash(self) -> None:
        """Standard input: ``…/xylem/api/v1`` → ``…/xylem/api/v1/gateway/mcp/``."""
        result = xylem_gateway_mcp_url("http://localhost:3000/xylem/api/v1")
        assert result == "http://localhost:3000/xylem/api/v1/gateway/mcp/"

    def test_trailing_slash_always_present(self) -> None:
        """Rule 2: MCP clients don't follow the 307 FastAPI issues otherwise."""
        result = xylem_gateway_mcp_url("http://svc/xylem/api/v1")
        assert result.endswith("/gateway/mcp/")

    def test_no_doubled_api_v1_in_happy_path(self) -> None:
        """Rule 1: helper must NOT prepend a second ``/api/v1``."""
        result = xylem_gateway_mcp_url("http://svc/xylem/api/v1")
        assert "/api/v1/api/v1" not in result
        # Exactly one occurrence of /api/v1 in the constructed path.
        assert result.count("/api/v1") == 1

    def test_tolerates_trailing_slash_on_input(self) -> None:
        """Callers sometimes pass a base URL with a trailing slash; the
        helper should produce the same canonical result either way —
        never ``…/api/v1//gateway/mcp/``."""
        with_slash = xylem_gateway_mcp_url("http://svc/xylem/api/v1/")
        without_slash = xylem_gateway_mcp_url("http://svc/xylem/api/v1")
        assert with_slash == without_slash
        assert "//gateway" not in with_slash


class TestXylemGatewayMcpUrlRejectsBadInputs:
    """Rule 3: catch misuse at construction time, not in teardown."""

    def test_rejects_already_contains_gateway_mcp(self) -> None:
        """If the caller already constructed the MCP URL and passes it
        back in, that's the doubled-path bug in disguise."""
        with pytest.raises(ValueError, match="already contains '/gateway/mcp'"):
            xylem_gateway_mcp_url("http://svc/xylem/api/v1/gateway/mcp/")

    def test_rejects_doubled_api_v1_segment(self) -> None:
        """The exact shape of the 44-hour KServe-starvation bug."""
        with pytest.raises(ValueError, match="doubled '/api/v1'"):
            xylem_gateway_mcp_url("http://svc/xylem/api/v1/api/v1")

    def test_rejects_doubled_api_v1_with_trailing_slash(self) -> None:
        """Same bug with a trailing slash on input."""
        with pytest.raises(ValueError, match="doubled '/api/v1'"):
            xylem_gateway_mcp_url("http://svc/xylem/api/v1/api/v1/")


class TestCleanupError:
    """``cleanup_error`` must forgive absence and nothing else.

    Both halves are load-bearing in opposite directions. Reporting an
    already-absent resource as a failure fails tests whose every assertion
    passed — how a green ``TestFFTCorrectness`` run ended in ``Resource cleanup
    failed: ... Endpoint not found``. Forgiving anything *else* is worse: a
    permission error or a 500 means the resource is still running, and
    swallowing it is exactly the ``except Exception: pass`` teardown that leaked
    InferenceServices for 44 hours.
    """

    def test_success_is_not_an_error(self) -> None:
        assert (
            cleanup_error(_result(is_error=False, text="deleted"), "endpoint x") is None
        )

    def test_absent_resource_counts_as_deleted(self) -> None:
        """Teardown wanted the resource gone; it is gone."""
        result = _result(is_error=True, text="Endpoint not found: mlops-serve-foo")
        assert cleanup_error(result, "endpoint mlops-serve-foo") is None

    def test_absence_is_matched_case_insensitively(self) -> None:
        """Tools do not agree on capitalisation; the classification must not care."""
        assert cleanup_error(_result(is_error=True, text="NOT FOUND"), "job j") is None

    def test_http_404_counts_as_deleted(self) -> None:
        """Some tools surface the raw kubernetes status instead of prose."""
        result = _result(is_error=True, text='{"status": 404, "reason": "NotFound"}')
        assert cleanup_error(result, "endpoint e") is None

    def test_a_real_failure_is_reported_with_its_target(self) -> None:
        """The resource is still up — teardown must fail loudly, naming it."""
        result = _result(is_error=True, text="Forbidden: workspace mismatch")
        note = cleanup_error(result, "endpoint mlops-serve-bar")
        assert note == "endpoint mlops-serve-bar: Forbidden: workspace mismatch"

    def test_an_error_with_no_content_still_reports(self) -> None:
        """An empty body is not evidence of absence, so it must not be forgiven."""
        assert cleanup_error(_result(is_error=True), "endpoint e") == "endpoint e: "


class TestExtractPredictionValues:
    """Every branch of the parser — the piece the two live builds can't cheaply
    exercise. The capability transport dumps the predictor's return verbatim, so
    each case here is a real on-the-wire body shape."""

    def test_plural_key_list(self) -> None:
        """The canonical shape: ``{"predictions": [<label>]}``."""
        assert extract_prediction_values(
            _prediction_result({"predictions": ["rain"]})
        ) == ["rain"]

    def test_singular_scalar_key(self) -> None:
        """Fallback to ``prediction`` and scalar→list wrap."""
        assert extract_prediction_values(
            _prediction_result({"prediction": "rain"})
        ) == ["rain"]

    def test_element_dict_is_unwrapped_to_label_field(self) -> None:
        """Per-instance dicts unwrap across the candidate keys."""
        assert extract_prediction_values(
            _prediction_result({"predictions": [{"prediction": "rain"}]})
        ) == ["rain"]

    def test_non_json_prose_yields_nothing(self) -> None:
        """A non-JSON body is skipped, not guessed at."""
        result = CallToolResult(
            isError=False,
            content=[TextContent(type="text", text="the forecast is rain")],
        )
        assert extract_prediction_values(result) == []

    def test_top_level_list_yields_nothing(self) -> None:
        """A JSON body that isn't a dict carries no ``prediction(s)`` key."""
        assert extract_prediction_values(_prediction_result(["rain"])) == []

    def test_multiple_predictions_flattened(self) -> None:
        """A batch response contributes every predicted value."""
        assert extract_prediction_values(
            _prediction_result({"predictions": ["rain", "storm"]})
        ) == ["rain", "storm"]


class TestPredictionValuesFromBody:
    """The body parser shared by the MCP, sandbox SDK and chat call-log paths."""

    def test_parsed_body_is_unwrapped(self) -> None:
        assert prediction_values_from_body({
            "predictions": [{"label": "rain"}, "storm"]
        }) == ["rain", "storm"]

    @pytest.mark.parametrize("body", [None, "rain", ["rain"], {"score": 0.9}])
    def test_body_without_predictions_yields_nothing(self, body: object) -> None:
        assert prediction_values_from_body(body) == []


class TestAssertPredictionValuesAreLabels:
    """The value-level check the SDK and chat paths call directly."""

    _LABELS = {"clear", "rain", "storm"}

    def test_label_values_pass(self) -> None:
        assert_prediction_values_are_labels(
            ["rain", "Clear"], self._LABELS, "ok", body_preview=""
        )

    def test_no_values_fails_quoting_the_body(self) -> None:
        with pytest.raises(AssertionError, match="could not parse.*'printed text'"):
            assert_prediction_values_are_labels(
                [], self._LABELS, "empty", body_preview="printed text"
            )

    def test_encoded_index_fails(self) -> None:
        with pytest.raises(AssertionError, match="encoded class index or a raw"):
            assert_prediction_values_are_labels(
                [2], self._LABELS, "int", body_preview=""
            )


class TestAssertPredictionsAreLabels:
    """The contract the two live builds assert through this helper: served
    output is a class label, never an encoded index or a score vector."""

    _LABELS = {"clear", "rain", "storm"}

    def test_label_value_passes(self) -> None:
        assert_predictions_are_labels(
            _prediction_result({"predictions": ["rain"]}), self._LABELS, "ok"
        )

    def test_label_match_is_case_insensitive(self) -> None:
        assert_predictions_are_labels(
            _prediction_result({"predictions": ["Storm"]}), self._LABELS, "case"
        )

    def test_encoded_integer_fails_naming_both_causes(self) -> None:
        """The regression this MR removes — and the message must not assert
        a single cause, since a score vector trips the same check."""
        with pytest.raises(AssertionError, match="encoded class index or a raw"):
            assert_predictions_are_labels(
                _prediction_result({"predictions": [1]}), self._LABELS, "int"
            )

    def test_probability_vector_fails_with_the_same_wording(self) -> None:
        with pytest.raises(AssertionError, match="encoded class index or a raw"):
            assert_predictions_are_labels(
                _prediction_result({"predictions": [[0.1, 0.8, 0.1]]}),
                self._LABELS,
                "vector",
            )

    def test_unparseable_body_fails_distinctly(self) -> None:
        """No parseable prediction is a different failure from a wrong value."""
        result = CallToolResult(
            isError=False,
            content=[TextContent(type="text", text="not json")],
        )
        with pytest.raises(AssertionError, match="could not parse"):
            assert_predictions_are_labels(result, self._LABELS, "junk")


def _invocation(
    *, is_error: bool, error_code: str | None = None, text: str = ""
) -> dict:
    """A gateway REST ``ToolInvocationResult`` body, as ``/invoke`` returns it."""
    body: dict = {
        "content": [{"type": "text", "text": text}] if text else [],
        "is_error": is_error,
    }
    if error_code is not None:
        body["error_code"] = error_code
        body["error_message"] = text
    return body


class TestCheckTransientInvocation:
    """The gateway REST result is classified like an MCP CallToolResult."""

    @pytest.mark.parametrize(
        "code",
        [
            "TIMEOUT",
            "RATE_LIMITED",
            "SERVICE_UNAVAILABLE",
            "CONNECTION_ERROR",
            "CAPABILITY_NOT_READY",
        ],
    )
    def test_structured_transient_code_is_transient(self, code: str) -> None:
        """A 200 carrying is_error with a transient upstream code (the !793 case:
        a stalled ArcGIS page surfaced as TIMEOUT with an empty message)."""
        data = _invocation(
            is_error=True,
            error_code=code,
            text=json.dumps({"error_code": code, "message": ""}),
        )
        assert check_transient_invocation(data) == f"Transient external error: {code}"

    @pytest.mark.parametrize(
        "code", ["INVOCATION_ERROR", "AUTH_REQUIRED", "DATA_UNAVAILABLE"]
    )
    def test_non_transient_code_is_not_transient(self, code: str) -> None:
        data = _invocation(
            is_error=True,
            error_code=code,
            text=json.dumps({"error_code": code, "message": "bad where clause"}),
        )
        assert check_transient_invocation(data) is None

    def test_success_is_not_transient(self) -> None:
        assert (
            check_transient_invocation(_invocation(is_error=False, text="ok")) is None
        )

    def test_unstructured_timeout_text_matches_mcp_classifier(self) -> None:
        """No error_code: falls back to the same text scan as check_transient_error."""
        data = _invocation(is_error=True, text="upstream read timeout")
        assert check_transient_invocation(data) is not None

    def test_malformed_response_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            check_transient_invocation({"content": "not-a-list", "is_error": "maybe"})


class TestAssertInvocationSuccess:
    """Skip only on a transient upstream error; fail on everything else."""

    def test_success_passes(self) -> None:
        assert_invocation_success(_invocation(is_error=False, text="ok"), "Tool")

    def test_transient_error_skips(self) -> None:
        data = _invocation(
            is_error=True,
            error_code="TIMEOUT",
            text=json.dumps({"error_code": "TIMEOUT", "message": ""}),
        )
        with pytest.raises(pytest.skip.Exception, match="Tool: .*TIMEOUT"):
            assert_invocation_success(data, "Tool")

    def test_non_transient_error_fails(self) -> None:
        data = _invocation(
            is_error=True,
            error_code="INVOCATION_ERROR",
            text=json.dumps({"error_code": "INVOCATION_ERROR", "message": "boom"}),
        )
        with pytest.raises(AssertionError, match="Tool failed: .*boom"):
            assert_invocation_success(data, "Tool")
