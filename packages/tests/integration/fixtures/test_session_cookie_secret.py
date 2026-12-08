"""Unit tests for ``read_session_cookie_secret`` in ``fixtures/auth.py``.

Pure unit tests — kubectl is stubbed. They pin which outcomes skip (the tooling
to read the secret is missing) and which fail (Warden answered without one).
"""

from __future__ import annotations

import subprocess

import pytest
from _pytest.outcomes import Failed, Skipped
from fixtures import auth

pytestmark = pytest.mark.static


@pytest.fixture
def no_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FANGORN_SESSION_COOKIE_SECRET", raising=False)
    monkeypatch.delenv("FANGORN_ALLOW_MISSING", raising=False)
    monkeypatch.setattr(auth.shutil, "which", lambda _name: "/usr/bin/kubectl")


def _kubectl_returns(
    monkeypatch: pytest.MonkeyPatch, returncode: int, stdout: str, stderr: str
) -> None:
    def run(args, **_kwargs):
        return subprocess.CompletedProcess(args, returncode, stdout, stderr)

    monkeypatch.setattr(auth.subprocess, "run", run)


class TestReadSessionCookieSecret:
    def test_the_env_override_wins(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("FANGORN_SESSION_COOKIE_SECRET", " from-env ")

        assert auth.read_session_cookie_secret() == "from-env"

    @pytest.mark.usefixtures("no_env_override")
    def test_reads_the_warden_pods_secret(self, monkeypatch: pytest.MonkeyPatch):
        _kubectl_returns(monkeypatch, 0, "pod-secret\n", "")

        assert auth.read_session_cookie_secret() == "pod-secret"

    @pytest.mark.usefixtures("no_env_override")
    def test_no_kubectl_skips(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(auth.shutil, "which", lambda _name: None)

        with pytest.raises(Skipped):
            auth.read_session_cookie_secret()

    @pytest.mark.usefixtures("no_env_override")
    def test_kubectl_timeout_skips(self, monkeypatch: pytest.MonkeyPatch):
        def run(args, **_kwargs):
            raise subprocess.TimeoutExpired(args, 30)

        monkeypatch.setattr(auth.subprocess, "run", run)

        with pytest.raises(Skipped):
            auth.read_session_cookie_secret()

    @pytest.mark.usefixtures("no_env_override")
    @pytest.mark.parametrize(
        "stderr",
        [
            "Error from server (Forbidden): pods is forbidden",
            "Unable to connect to the server: dial tcp: i/o timeout",
        ],
    )
    def test_no_access_skips(self, monkeypatch: pytest.MonkeyPatch, stderr: str):
        _kubectl_returns(monkeypatch, 1, "", stderr)

        with pytest.raises(Skipped):
            auth.read_session_cookie_secret()

    @pytest.mark.usefixtures("no_env_override")
    def test_a_missing_warden_deployment_fails(self, monkeypatch: pytest.MonkeyPatch):
        _kubectl_returns(
            monkeypatch,
            1,
            "",
            'Error from server (NotFound): deployments.apps "fangorn-warden" not found',
        )

        with pytest.raises(Failed):
            auth.read_session_cookie_secret()

    @pytest.mark.usefixtures("no_env_override")
    def test_a_warden_without_the_secret_fails(self, monkeypatch: pytest.MonkeyPatch):
        # printenv exits 1 silently for an unset variable.
        _kubectl_returns(monkeypatch, 1, "", "")

        with pytest.raises(Failed):
            auth.read_session_cookie_secret()

    @pytest.mark.usefixtures("no_env_override")
    def test_an_empty_secret_fails(self, monkeypatch: pytest.MonkeyPatch):
        _kubectl_returns(monkeypatch, 0, "\n", "")

        with pytest.raises(Failed):
            auth.read_session_cookie_secret()
