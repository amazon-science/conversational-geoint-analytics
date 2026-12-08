"""Tests for fangorn.warden.observability.metrics module."""

from unittest.mock import patch

from fangorn.warden.observability.metrics import (
    _get_meter,
    measure_authz_duration,
    record_authz_decision,
    record_ext_authz_decision,
    record_grant_validation,
    record_token_exchange,
)


class TestMetricsModuleInit:
    """Test lazy initialization and basic operation."""

    def test_get_meter_returns_meter(self):
        meter = _get_meter()
        assert meter is not None

    def test_get_meter_returns_same_instance(self):
        m1 = _get_meter()
        m2 = _get_meter()
        assert m1 is m2


class TestRecordFunctions:
    """Test that record functions don't raise (no-op meter provider)."""

    def test_record_authz_decision_allow(self):
        record_authz_decision("allow", "ws-test", "jwt")

    def test_record_authz_decision_deny(self):
        record_authz_decision("deny", "ws-test", "execution_token")

    def test_record_token_exchange_success(self):
        record_token_exchange("success", "success")

    def test_record_token_exchange_error(self):
        record_token_exchange("error", "invalid_jwt")

    def test_record_ext_authz_decision_allow(self):
        record_ext_authz_decision("allow", "jwt")

    def test_record_ext_authz_decision_deny(self):
        record_ext_authz_decision("deny", "session_cookie")

    def test_record_grant_validation_valid(self):
        record_grant_validation("valid")

    def test_record_grant_validation_invalid(self):
        record_grant_validation("invalid")

    def test_record_grant_validation_exhausted(self):
        record_grant_validation("exhausted")

    def test_record_grant_validation_mismatch(self):
        record_grant_validation("mismatch")


class TestMeasureAuthzDuration:
    """Test the duration context manager."""

    def test_measure_authz_duration_executes_block(self):
        executed = False
        with measure_authz_duration("authorize"):
            executed = True
        assert executed

    def test_measure_authz_duration_records_time(self):
        with patch(
            "fangorn.warden.observability.metrics._get_duration_histogram"
        ) as mock_hist:
            mock_histogram = mock_hist.return_value
            with measure_authz_duration("ext_authz"):
                pass
            mock_histogram.record.assert_called_once()
            args = mock_histogram.record.call_args
            elapsed = args[0][0]
            assert elapsed >= 0
            assert args[1]["attributes"]["endpoint"] == "ext_authz"

    def test_measure_authz_duration_records_on_exception(self):
        with patch(
            "fangorn.warden.observability.metrics._get_duration_histogram"
        ) as mock_hist:
            mock_histogram = mock_hist.return_value
            try:
                with measure_authz_duration("token_exchange"):
                    raise ValueError("test error")
            except ValueError:
                pass
            mock_histogram.record.assert_called_once()
