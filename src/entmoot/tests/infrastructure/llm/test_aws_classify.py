"""Bedrock/Mantle model compatibility classification."""

from typing import Any

from fangorn.entmoot.domain.models.llm import (
    TOOL_CAPABILITY_UNSUPPORTED,
    TOOL_CAPABILITY_UNVERIFIED,
    ModelAvailability,
    ModelCapabilities,
)
from fangorn.entmoot.infrastructure.llm.aws import (
    TEXT_STREAMING_UNSUPPORTED,
    classify_capabilities,
    classify_compatibility,
)


def _classify(
    *,
    metadata: dict[str, Any],
    has_text_input: bool = True,
    has_text_output: bool = True,
    streaming: bool = True,
) -> tuple[ModelAvailability, bool, ModelCapabilities, list[str]]:
    capabilities, base_compatible, tool_capability_known = classify_capabilities(
        "test-model",
        has_text_input=has_text_input,
        has_text_output=has_text_output,
        streaming=streaming,
        metadata=metadata,
    )
    reasons: list[str] = []
    availability, selectable = classify_compatibility(
        ModelAvailability.AVAILABLE,
        reasons,
        capabilities=capabilities,
        base_compatible=base_compatible,
        tool_capability_known=tool_capability_known,
    )
    return availability, selectable, capabilities, reasons


def test_missing_text_or_streaming_is_unsupported() -> None:
    availability, selectable, capabilities, reasons = _classify(
        metadata={"capabilities": {"tool_use": True}},
        has_text_output=False,
    )

    assert availability == ModelAvailability.UNSUPPORTED
    assert selectable is False
    assert capabilities.tool_use is True
    assert capabilities.chat is False
    assert reasons == [TEXT_STREAMING_UNSUPPORTED]


def test_declared_false_tool_capability_is_unsupported() -> None:
    availability, selectable, capabilities, reasons = _classify(
        metadata={"capabilities": {"tool_use": False, "streaming": True}},
    )

    assert availability == ModelAvailability.UNSUPPORTED
    assert selectable is False
    assert capabilities.tool_use is False
    assert reasons == [TOOL_CAPABILITY_UNSUPPORTED]


def test_undeclared_tool_capability_requires_verification() -> None:
    availability, selectable, capabilities, reasons = _classify(
        metadata={"capabilities": {"streaming": True}},
    )

    assert availability == ModelAvailability.AVAILABLE
    assert selectable is False
    assert capabilities.tool_use is False
    assert reasons == [TOOL_CAPABILITY_UNVERIFIED]


def test_enabled_tool_capability_is_selectable() -> None:
    availability, selectable, capabilities, reasons = _classify(
        metadata={"capabilities": {"tool_use": True, "streaming": True}},
    )

    assert availability == ModelAvailability.AVAILABLE
    assert selectable is True
    assert capabilities.tool_use is True
    assert reasons == []
