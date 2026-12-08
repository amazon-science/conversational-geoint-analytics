"""Execution routing audit model tests."""

import json

from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.entmoot.domain.models.execution import ExecutionStateResponse


def _ref(model_id: str) -> dict[str, str]:
    return {
        "provider": "bedrock_runtime",
        "model_id": model_id,
        "region": "us-east-1",
    }


def test_execution_state_decodes_routing_audit_json() -> None:
    response = ExecutionStateResponse(
        execution_id="exec-1",
        status=ExecutionStatus.COMPLETED,
        resolved_model_ref=json.dumps(_ref("fallback")),
        attempted_model_refs=json.dumps([
            _ref("primary"),
            _ref("fallback"),
        ]),
    )

    assert response.resolved_model_ref is not None
    assert response.resolved_model_ref.model_id == "fallback"
    assert [ref.model_id for ref in response.attempted_model_refs] == [
        "primary",
        "fallback",
    ]


def test_execution_state_drops_malformed_routing_audit_values() -> None:
    response = ExecutionStateResponse(
        execution_id="exec-1",
        status=ExecutionStatus.COMPLETED,
        resolved_model_ref='{"provider": "unknown"}',
        attempted_model_refs=json.dumps([
            _ref("valid"),
            {"provider": "unknown"},
            "not-an-object",
        ]),
    )

    assert response.resolved_model_ref is None
    assert [ref.model_id for ref in response.attempted_model_refs] == ["valid"]
