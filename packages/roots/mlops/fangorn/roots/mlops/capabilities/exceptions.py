"""Capability catalogue errors."""

from fangorn.heartwood.exceptions import ErrorCode, FangornError


class CapabilityNameTakenError(FangornError):
    """Raised when a capability name already belongs to another workspace."""

    error_code = ErrorCode.VALIDATION_ERROR


class CapabilityVersionNotFoundError(FangornError):
    """Raised when a capability has no version with the number given."""

    error_code = ErrorCode.TOOL_NOT_FOUND


__all__ = ["CapabilityNameTakenError", "CapabilityVersionNotFoundError"]
