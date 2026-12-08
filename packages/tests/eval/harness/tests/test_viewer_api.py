"""Tests for viewer audit API compatibility boundaries."""

from __future__ import annotations

import json

from packages.tests.eval.harness.auditor.models import (
    AuditConfig,
    AuditRun,
    FindingClaim,
)
from packages.tests.eval.harness.auditor.store import save_audit_run
from packages.tests.eval.harness.viewer.api import api_get_audit, api_get_probe


def _point_audit_store_at_tmp(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "packages.tests.eval.harness.auditor.store._audit_dir", lambda: tmp_path
    )


def test_get_audit_reports_old_schema_without_raising(monkeypatch, tmp_path):
    _point_audit_store_at_tmp(monkeypatch, tmp_path)
    (tmp_path / "2026-01-01_00-00-00_old123.json").write_text(
        json.dumps({
            "audit_id": "old123",
            "timestamp": "2026-01-01_00-00-00",
            "config": {},
            "findings": [
                {
                    "finding_id": "f1",
                    "verdict": "CONFIRMED",
                    "statement": "legacy finding text",
                }
            ],
            "probes": [],
        })
    )

    response = api_get_audit("old123")

    assert response["audit_id"] == "old123"
    assert response["schema_status"] == "unsupported"
    assert "older auditor schema" in response["error"]


def test_get_probe_reports_old_schema_without_raising(monkeypatch, tmp_path):
    _point_audit_store_at_tmp(monkeypatch, tmp_path)
    (tmp_path / "2026-01-01_00-00-00_old123.json").write_text(
        json.dumps({
            "audit_id": "old123",
            "timestamp": "2026-01-01_00-00-00",
            "config": {},
            "findings": [{"finding_id": "f1", "verdict": "CONFIRMED"}],
            "probes": [],
        })
    )

    response = api_get_probe("old123", "probe123")

    assert response["audit_id"] == "old123"
    assert response["schema_status"] == "unsupported"


def test_get_audit_returns_current_schema(monkeypatch, tmp_path):
    _point_audit_store_at_tmp(monkeypatch, tmp_path)
    run = AuditRun(
        audit_id="new123",
        timestamp="2026-01-01_00-00-00",
        config=AuditConfig(),
        findings=[
            FindingClaim(
                finding_id="f1",
                verdict="CONFIRMED",
                claim="The agent drops relevant context.",
            )
        ],
    )
    save_audit_run(run)

    response = api_get_audit("new123")

    assert response["audit_id"] == "new123"
    assert response["findings"][0]["claim"] == "The agent drops relevant context."
    assert "error" not in response
