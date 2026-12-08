"""OpenTelemetry metrics for Warden authorization decision endpoints."""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Generator

from opentelemetry import metrics

_meter: metrics.Meter | None = None


def _get_meter() -> metrics.Meter:
    """Return a lazily-initialized OTEL Meter named 'warden'."""
    global _meter
    if _meter is None:
        _meter = metrics.get_meter("warden")
    return _meter


_authz_decisions_total: metrics.Counter | None = None
_token_exchange_total: metrics.Counter | None = None
_ext_authz_decisions_total: metrics.Counter | None = None
_grant_validations_total: metrics.Counter | None = None
_authz_decision_duration_seconds: metrics.Histogram | None = None


def _get_authz_decisions_counter() -> metrics.Counter:
    global _authz_decisions_total
    if _authz_decisions_total is None:
        _authz_decisions_total = _get_meter().create_counter(
            name="authz_decisions_total",
            description="Total authorization decisions",
            unit="1",
        )
    return _authz_decisions_total


def _get_token_exchange_counter() -> metrics.Counter:
    global _token_exchange_total
    if _token_exchange_total is None:
        _token_exchange_total = _get_meter().create_counter(
            name="token_exchange_total",
            description="Total token exchange attempts",
            unit="1",
        )
    return _token_exchange_total


def _get_ext_authz_decisions_counter() -> metrics.Counter:
    global _ext_authz_decisions_total
    if _ext_authz_decisions_total is None:
        _ext_authz_decisions_total = _get_meter().create_counter(
            name="ext_authz_decisions_total",
            description="Total external authorization decisions",
            unit="1",
        )
    return _ext_authz_decisions_total


def _get_grant_validations_counter() -> metrics.Counter:
    global _grant_validations_total
    if _grant_validations_total is None:
        _grant_validations_total = _get_meter().create_counter(
            name="grant_validations_total",
            description="Total grant validation attempts",
            unit="1",
        )
    return _grant_validations_total


def _get_duration_histogram() -> metrics.Histogram:
    global _authz_decision_duration_seconds
    if _authz_decision_duration_seconds is None:
        _authz_decision_duration_seconds = _get_meter().create_histogram(
            name="authz_decision_duration_seconds",
            description="Duration of authorization decision processing",
            unit="s",
        )
    return _authz_decision_duration_seconds


def record_authz_decision(decision: str, workspace_id: str, method: str) -> None:
    """Record an authorization decision.

    Args:
        decision: "allow", "deny", or "error". "error" means a dependency failed
            and no policy was evaluated — it is not a refusal.
        workspace_id: The workspace the decision applies to.
        method: Authentication method — "jwt" or "execution_token". The
            session-cookie path is on /ext-authz and reports separately via
            `record_ext_authz_decision`.
    """
    _get_authz_decisions_counter().add(
        1,
        attributes={
            "decision": decision,
            "workspace_id": workspace_id,
            "method": method,
        },
    )


def record_token_exchange(result: str, reason: str) -> None:
    """Record a token exchange attempt.

    Args:
        result: "success" or "error"
        reason: e.g. "success", "invalid_jwt", "scope_exceeded", "not_member",
                "grant_invalid".
    """
    _get_token_exchange_counter().add(
        1,
        attributes={"result": result, "reason": reason},
    )


def record_ext_authz_decision(decision: str, method: str) -> None:
    """Record an external authorization (ext_authz) decision.

    Args:
        decision: "allow" or "deny"
        method: "jwt", "execution_token", or "session_cookie".
    """
    _get_ext_authz_decisions_counter().add(
        1,
        attributes={"decision": decision, "method": method},
    )


def record_grant_validation(result: str) -> None:
    """Record a grant validation outcome.

    Args:
        result: "valid", "invalid", "exhausted", or "mismatch".
    """
    _get_grant_validations_counter().add(
        1,
        attributes={"result": result},
    )


@contextmanager
def measure_authz_duration(endpoint: str) -> Generator[None, None, None]:
    """Context manager that records the duration of an authorization operation.

    Args:
        endpoint: "authorize", "token_exchange", or "ext_authz".
    """
    start = time.perf_counter()
    try:
        yield
    finally:
        elapsed = time.perf_counter() - start
        _get_duration_histogram().record(elapsed, attributes={"endpoint": endpoint})
