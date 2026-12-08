"""A cluster the tests cannot reach fails the run unless the operator says so.

``fixtures._cluster.run`` is how the component tests read the cluster with
kubectl and helm. A missing tool or an unreachable API server goes through
``require_reachable``: a failure by default, a skip only with
``FANGORN_ALLOW_MISSING=true``. Anything else the tool reports, a wrong context
or a missing user included, is a real failure either way. Checked offline with a
stub kubectl on PATH.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fixtures._cluster import run

pytestmark = pytest.mark.static

REFUSED = (
    "The connection to the server 127.0.0.1:6443 was refused - did you specify "
    "the right host or port?"
)
NO_CONTEXT = 'error: context "fangorn" does not exist in the kubeconfig'


@pytest.fixture
def kubectl_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], None]:
    def install(stderr: str) -> None:
        stub = tmp_path / "kubectl"
        stub.write_text(f"#!/bin/sh\necho '{stderr}' >&2\nexit 1\n")
        stub.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    monkeypatch.delenv("FANGORN_ALLOW_MISSING", raising=False)
    return install


class TestAnUnreachableClusterFails:
    def test_by_default(self, kubectl_says: Callable[[str], None]) -> None:
        kubectl_says(REFUSED)
        with pytest.raises(pytest.fail.Exception, match="no cluster access"):
            run("kubectl", "get", "pods")

    def test_a_missing_tool_too(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("FANGORN_ALLOW_MISSING", raising=False)
        monkeypatch.setenv("PATH", "/nonexistent")
        with pytest.raises(pytest.fail.Exception, match="kubectl is not installed"):
            run("kubectl", "get", "pods")

    def test_and_skips_only_when_allowed(
        self, kubectl_says: Callable[[str], None], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kubectl_says(REFUSED)
        monkeypatch.setenv("FANGORN_ALLOW_MISSING", "true")
        with pytest.raises(pytest.skip.Exception):
            run("kubectl", "get", "pods")


class TestAMisconfiguredClusterIsNeverSkipped:
    def test_a_wrong_context_fails_even_when_missing_is_allowed(
        self, kubectl_says: Callable[[str], None], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kubectl_says(NO_CONTEXT)
        monkeypatch.setenv("FANGORN_ALLOW_MISSING", "true")
        with pytest.raises(pytest.fail.Exception, match="kubectl get pods failed"):
            run("kubectl", "get", "pods")
