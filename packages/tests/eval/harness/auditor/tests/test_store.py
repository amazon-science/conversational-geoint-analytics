"""Tests for audit persistence (store.py)."""

from packages.tests.eval.harness.auditor.models import (
    AuditConfig,
    AuditRun,
    FindingClaim,
    ProbeRecord,
)
from packages.tests.eval.harness.auditor.store import (
    list_audit_runs,
    load_audit_run,
    load_probe_trace,
    load_session,
    save_audit_run,
    save_probe_trace,
    save_session,
)
from packages.tests.eval.harness.token_usage import (
    ROLE_AUDITOR_AGENT,
    ROLE_TARGET_AGENT,
    TokenUsageRollup,
)


def _make_run(audit_id="test123", timestamp="2026-01-01_00-00-00") -> AuditRun:
    return AuditRun(
        audit_id=audit_id,
        timestamp=timestamp,
        config=AuditConfig(),
        lenses=["tool-selection"],
        findings=[
            FindingClaim(
                finding_id="f1",
                lens="tool-selection",
                verdict="CONFIRMED",
                claim="broken",
            ),
        ],
        probes=[
            ProbeRecord(
                probe_id="p1",
                query="test?",
                mode="chat",
                execution_id="ex1",
                input_tokens=10,
                output_tokens=3,
                usage_rollups=[
                    TokenUsageRollup(
                        role=ROLE_TARGET_AGENT,
                        model_name="sonnet-4.6",
                        input_tokens=10,
                        output_tokens=3,
                    )
                ],
            ),
        ],
        usage_rollups=[
            TokenUsageRollup(
                role=ROLE_AUDITOR_AGENT,
                model_name="opus-4.6",
                input_tokens=20,
                output_tokens=5,
            ),
            TokenUsageRollup(
                role=ROLE_TARGET_AGENT,
                model_name="sonnet-4.6",
                input_tokens=10,
                output_tokens=3,
            ),
        ],
    )


def _make_probe() -> ProbeRecord:
    return ProbeRecord(
        probe_id="probe-abc",
        query="find fires",
        mode="chat",
        execution_id="exec-xyz",
        seed_id="seed-a",
        answer="found 3 fires",
        tool_calls=[{"name": "RunSQL", "status": "success"}],
        input_tokens=10,
        output_tokens=3,
        usage_rollups=[
            TokenUsageRollup(
                role=ROLE_TARGET_AGENT,
                model_name="sonnet-4.6",
                input_tokens=10,
                output_tokens=3,
            )
        ],
        tags=["OK"],
        replay_of_probe_id="baseline-probe",
    )


class TestSaveAndLoadAuditRun:
    def test_save_creates_file(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._audit_dir", lambda: tmp_path
        )
        run = _make_run()
        path = save_audit_run(run)
        assert path.exists()

    def test_load_by_id(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._audit_dir", lambda: tmp_path
        )
        run = _make_run(audit_id="abc123")
        save_audit_run(run)
        loaded = load_audit_run("abc123")
        assert loaded is not None
        assert loaded.audit_id == "abc123"

    def test_load_nonexistent(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._audit_dir", lambda: tmp_path
        )
        assert load_audit_run("nonexistent") is None

    def test_roundtrip_preserves_data(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._audit_dir", lambda: tmp_path
        )
        run = _make_run()
        save_audit_run(run)
        loaded = load_audit_run("test123")
        assert loaded.timestamp == "2026-01-01_00-00-00"
        assert len(loaded.findings) == 1
        assert loaded.findings[0].verdict == "CONFIRMED"


class TestListAuditRuns:
    def test_index_updates(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._audit_dir", lambda: tmp_path
        )
        save_audit_run(_make_run(audit_id="a1"))
        entries = list_audit_runs()
        assert len(entries) == 1
        assert entries[0]["audit_id"] == "a1"
        assert entries[0]["audit_mode"] == "lens"
        assert entries[0]["seed_id"] == ""
        assert entries[0]["lenses"] == ["tool-selection"]
        assert entries[0]["findings_count"] == 1
        assert entries[0]["findings_total"] == 1
        assert entries[0]["target_confirmed_count"] == 1
        assert entries[0]["non_target_findings_count"] == 0
        assert entries[0]["finding_subject_counts"] == {
            "target": 1,
            "harness": 0,
            "seed": 0,
            "environment": 0,
        }
        assert entries[0]["input_tokens"] == 30
        assert entries[0]["output_tokens"] == 8
        assert len(entries[0]["usage_rollups"]) == 2

    def test_multiple_saves(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._audit_dir", lambda: tmp_path
        )
        save_audit_run(_make_run(audit_id="a1"))
        save_audit_run(_make_run(audit_id="a2", timestamp="2026-01-02_00-00-00"))
        entries = list_audit_runs()
        assert len(entries) == 2


class TestProbeTrace:
    def test_save_and_load(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._trace_dir", lambda: tmp_path
        )
        probe = _make_probe()
        save_probe_trace(probe)
        loaded = load_probe_trace("exec-xyz")
        assert loaded is not None
        assert loaded["probe_id"] == "probe-abc"
        assert loaded["query"] == "find fires"
        assert loaded["seed_id"] == "seed-a"
        assert loaded["input_tokens"] == 10
        assert loaded["output_tokens"] == 3
        assert loaded["usage_rollups"][0]["role"] == ROLE_TARGET_AGENT
        assert loaded["replay_of_probe_id"] == "baseline-probe"

    def test_load_missing(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._trace_dir", lambda: tmp_path
        )
        assert load_probe_trace("nonexistent") is None


class TestSession:
    def test_save_and_load(self, monkeypatch, tmp_path):
        sessions = tmp_path / "sessions"
        sessions.mkdir()
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._session_dir", lambda: sessions
        )
        snapshot = {
            "scope": "agent",
            "schema_version": "1.0",
            "data": {"messages": []},
            "app_data": {},
        }
        save_session("audit123", snapshot)
        loaded = load_session("audit123")
        assert loaded is not None
        assert loaded["scope"] == "agent"

    def test_load_missing(self, monkeypatch, tmp_path):
        sessions = tmp_path / "sessions"
        sessions.mkdir()
        monkeypatch.setattr(
            "packages.tests.eval.harness.auditor.store._session_dir", lambda: sessions
        )
        assert load_session("nonexistent") is None
