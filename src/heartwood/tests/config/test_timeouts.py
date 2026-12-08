"""Tests for the platform timeout budget and client retry hints."""

import pytest

from fangorn.heartwood.config.timeouts import TIMEOUTS, TimeoutTiers


class TestTimeoutLadder:
    """The documented invariant: inner timeouts < outer timeouts."""

    def test_agent_tool_call_below_gateway_invocation(self):
        """Entmoot's per-tool budget must expire before Xylem's, so Xylem
        surfaces a structured error rather than a raw cancellation."""
        assert TIMEOUTS.agent_tool_call < TIMEOUTS.gateway_invocation

    def test_gateway_invocation_at_least_llm_invocation(self):
        """KServe predictions routed through the gateway must not be killed
        mid-inference."""
        assert TIMEOUTS.gateway_invocation >= TIMEOUTS.llm_invocation

    def test_external_request_below_external_operation(self):
        """A single attempt must fit inside the retried operation budget."""
        assert TIMEOUTS.external_request < TIMEOUTS.external_operation


class TestRetryAfterHints:
    """Retry-After values advertised to clients on a 503.

    These are not call budgets — they are backoff hints. They live in
    TimeoutTiers so every raise site reads the same declared value instead of
    embedding its own literal.
    """

    def test_transient_default(self):
        assert TIMEOUTS.retry_after_transient == 1

    def test_dependency_default(self):
        assert TIMEOUTS.retry_after_dependency == 2

    def test_transient_not_slower_than_dependency(self):
        """A fault expected to clear immediately should not advertise a longer
        backoff than an upstream dependency recovering."""
        assert TIMEOUTS.retry_after_transient <= TIMEOUTS.retry_after_dependency

    def test_hints_are_integers(self):
        """RFC 9110 delta-seconds is an integer; a float would serialise as
        "1.0" and be rejected by strict clients."""
        assert isinstance(TIMEOUTS.retry_after_transient, int)
        assert isinstance(TIMEOUTS.retry_after_dependency, int)

    def test_hints_are_positive(self):
        assert TIMEOUTS.retry_after_transient > 0
        assert TIMEOUTS.retry_after_dependency > 0

    @pytest.mark.parametrize(
        ("env_var", "field"),
        [
            ("FANGORN_TIMEOUT_RETRY_AFTER_TRANSIENT", "retry_after_transient"),
            ("FANGORN_TIMEOUT_RETRY_AFTER_DEPENDENCY", "retry_after_dependency"),
        ],
    )
    def test_overridable_via_env(self, monkeypatch, env_var: str, field: str):
        """Tunable without a code change — the point of pulling these out of
        the raise sites in the first place."""
        monkeypatch.setenv(env_var, "7")
        assert getattr(TimeoutTiers(), field) == 7
