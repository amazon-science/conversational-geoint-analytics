"""Every roots server starts through ``run_server`` and serves behind Warden auth.

``run_server`` is the one place that forwards the ``MCPServerSettings`` uvicorn
knobs (``timeout_keep_alive``, which must outlive Envoy's 120 s upstream idle
timeout, and ``timeout_graceful_shutdown``). A ``main()`` that calls
``uvicorn.run`` itself, or passes ``run_server`` anything but the module's
``config``, silently drops them.

``create_app()`` must build the platform app with a Warden client: without one
``create_platform_app`` skips the auth middleware, and roots servers are
reachable in-cluster without passing through the gateway.

Checked statically: each server's config is built at import time from
server-specific required env vars, so importing all of them is impractical. The
entry points are read from ``[project.scripts]`` so a new server is covered
without editing this test.
"""

from __future__ import annotations

import ast
import pathlib
import tomllib

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]
#: Every Roots domain project directory (``packages/roots/<domain>``).
_DOMAIN_PROJECTS = sorted(
    p.parent for p in _REPO.glob("packages/roots/*/pyproject.toml")
)


def _server_files() -> list[pathlib.Path]:
    """Source file for every domain script whose target is ``<pkg>.server:main``."""
    files = []
    for project in _DOMAIN_PROJECTS:
        pyproject = tomllib.loads((project / "pyproject.toml").read_text())
        files += [
            project.joinpath(*target.split(":")[0].split(".")).with_suffix(".py")
            for target in pyproject["project"].get("scripts", {}).values()
            if target.endswith(".server:main")
        ]
    return sorted(files)


def _calls_in(path: pathlib.Path, function: str) -> list[ast.Call]:
    """Every call expression inside the module-level ``function``."""
    tree = ast.parse(path.read_text())
    body = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == function
    )
    return [node for node in ast.walk(body) if isinstance(node, ast.Call)]


_SERVER_FILES = _server_files()


class TestServerEntrypoints:
    def test_entry_points_are_discovered(self) -> None:
        """Guard against a vacuous pass if the pyproject layout changes."""
        assert len(_SERVER_FILES) >= 10
        assert all(path.is_file() for path in _SERVER_FILES)

    @pytest.mark.parametrize("path", _SERVER_FILES, ids=lambda p: p.parent.name)
    def test_main_starts_through_run_server(self, path: pathlib.Path) -> None:
        calls = {ast.unparse(call.func): call for call in _calls_in(path, "main")}
        rel = path.relative_to(_REPO)
        assert "uvicorn.run" not in calls, f"{rel}: call run_server, not uvicorn.run"
        assert "run_server" in calls, f"{rel}: main() must call run_server"
        args = [ast.unparse(arg) for arg in calls["run_server"].args]
        assert args[1:2] == ["config"], f"{rel}: run_server must receive config"

    @pytest.mark.parametrize("path", _SERVER_FILES, ids=lambda p: p.parent.name)
    def test_create_app_serves_behind_warden_auth(self, path: pathlib.Path) -> None:
        rel = path.relative_to(_REPO)
        calls = [
            call
            for call in _calls_in(path, "create_app")
            if ast.unparse(call.func).endswith(".create_platform_app")
        ]
        assert calls, f"{rel}: create_app() must return create_platform_app(...)"
        kwargs = {kw.arg: ast.unparse(kw.value) for kw in calls[0].keywords}
        assert kwargs.get("warden_client", "None") != "None", (
            f"{rel}: create_platform_app needs warden_client, or auth is skipped"
        )
        assert kwargs.get("fail_on_auth_error") != "False", (
            f"{rel}: auth failures must be refused, not degraded"
        )
