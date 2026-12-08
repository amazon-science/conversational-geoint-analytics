"""Provider-neutral error helpers: probe_error vs safe_error.

safe_error is the log-safe, code-only summary discovery uses; probe_error is
the operator-facing probe-failure detail that surfaces the provider's own
message so distinct ValidationExceptions are distinguishable. These pin the one
behavioural difference between them, plus probe_error's length bound.
"""

import httpx
import openai
from botocore.exceptions import ClientError

from fangorn.entmoot.infrastructure.llm import base


def _client_error(code: str, message: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "Converse")


def _openai_status_error(
    message: str, *, code: str = "validation_error", nested: bool = False
) -> Exception:
    # Mantle returns the fields flat; the classic OpenAI envelope nests them
    # under "error". Default to the flat shape a live probe proved Mantle uses.
    body = (
        {"error": {"message": message, "code": code}}
        if nested
        else {"message": message, "code": code, "type": "invalid_request_error"}
    )
    request = httpx.Request("POST", "https://mantle.example")
    response = httpx.Response(400, request=request)
    return openai.APIStatusError(message, response=response, body=body)


def test_probe_error_surfaces_the_aws_message_where_safe_error_hides_it() -> None:
    message = "This model doesn't support the temperature field. Remove temperature."
    error = _client_error("ValidationException", message)

    # safe_error is code-only: it drops the AWS message entirely (this is the
    # ambiguity being fixed — every ValidationException reads alike in the log).
    assert message not in base.safe_error(error)
    assert base.safe_error(error).endswith(": ValidationException")
    # probe_error carries the code AND the message so an operator can act.
    assert base.probe_error(error) == f"ValidationException: {message}"


def test_probe_error_is_length_bounded() -> None:
    # AWS validation messages carry no secrets, but the surfaced detail is still
    # bounded against an unexpectedly large body.
    error = _client_error("ValidationException", "x" * 5000)

    detail = base.probe_error(error)

    assert len(detail) == base._PROBE_ERROR_MAX_LENGTH
    assert detail.startswith("ValidationException: xxx")


def test_probe_error_on_empty_message_is_bare_code() -> None:
    # Bedrock AccessDeniedException often arrives with no Message; the detail
    # must be the bare code, not a dangling "AccessDeniedException: ".
    error = _client_error("AccessDeniedException", "")

    assert base.probe_error(error) == "AccessDeniedException"


def test_probe_error_on_empty_code_falls_back_to_type_name() -> None:
    # A malformed envelope with no Code must still yield a non-empty label.
    error = _client_error("", "something went wrong")

    assert base.probe_error(error) == "ClientError: something went wrong"


def test_probe_error_falls_through_to_safe_error_for_non_boto() -> None:
    error = TimeoutError("provider timed out")

    # No AWS envelope to read, so it must match safe_error exactly.
    assert base.probe_error(error) == base.safe_error(error)
    assert "TimeoutError" in base.probe_error(error)


def test_probe_error_surfaces_the_openai_message_where_safe_error_hides_it() -> None:
    # An OpenAI-compatible provider (Mantle) returns the actionable detail in a
    # JSON error body; safe_error reduces it to "HTTP 400", losing exactly the
    # distinction an operator needs.
    message = "The model does not support the '/v1/responses' API"
    error = _openai_status_error(message)

    assert base.safe_error(error) == "HTTP 400 from provider catalog"
    detail = base.probe_error(error)
    assert message in detail
    assert "validation_error" in detail
    # The classic nested {"error": {...}} envelope parses identically.
    assert message in base.probe_error(_openai_status_error(message, nested=True))


def test_probe_error_openai_body_is_length_bounded() -> None:
    error = _openai_status_error("x" * 5000)

    assert len(base.probe_error(error)) <= base._PROBE_ERROR_MAX_LENGTH


def test_openai_error_fields_reads_both_shapes() -> None:
    # The shared extraction both probe_error and the Mantle surface classifiers
    # rely on: flat (Mantle) and nested (classic OpenAI) bodies both parse.
    flat = _openai_status_error("flat detail", code="validation_error")
    nested = _openai_status_error("nested detail", nested=True)

    assert base.openai_error_fields(flat) == {
        "message": "flat detail",
        "code": "validation_error",
    }
    assert base.openai_error_fields(nested)["message"] == "nested detail"
    assert base.openai_error_fields(TimeoutError("no body")) == {}


class TestIsOpenaiSdkCandidateFailure:
    """Shared by Bedrock Mantle and openai_compatible, both OpenAI-SDK based."""

    def test_connection_error_is_a_candidate_failure(self) -> None:
        error = openai.APIConnectionError(
            request=httpx.Request("POST", "https://gateway.example")
        )
        assert base.is_openai_sdk_candidate_failure(error) is True

    def test_httpx_transport_error_is_a_candidate_failure(self) -> None:
        error = httpx.ConnectError(
            "connect failed", request=httpx.Request("POST", "https://gateway.example")
        )
        assert base.is_openai_sdk_candidate_failure(error) is True

    def test_auth_and_not_found_statuses_are_candidate_failures(self) -> None:
        request = httpx.Request("POST", "https://gateway.example")
        for status in (401, 403, 404):
            response = httpx.Response(status, request=request)
            error = openai.APIStatusError("denied", response=response, body=None)
            assert base.is_openai_sdk_candidate_failure(error) is True

    def test_server_error_status_is_not_a_candidate_failure(self) -> None:
        # 5xx/429 are the SDK retry layer's job, not routing's.
        request = httpx.Request("POST", "https://gateway.example")
        response = httpx.Response(500, request=request)
        error = openai.APIStatusError("boom", response=response, body=None)
        assert base.is_openai_sdk_candidate_failure(error) is False

    def test_unrelated_error_is_not_a_candidate_failure(self) -> None:
        assert base.is_openai_sdk_candidate_failure(ValueError("bad")) is False
