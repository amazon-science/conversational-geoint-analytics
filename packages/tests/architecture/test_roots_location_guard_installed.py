"""Every roots server whose tools take a ``WorkspaceObject`` guards its location.

A tool reads ``WorkspaceObject.location`` with a pod role that reaches the whole
data bucket, so the server's ``create_app()`` must install
``fangorn.roots.core.workspace_location.install_location_guard``. Checked statically,
like ``test_roots_server_entrypoints``: importing every server needs its env config.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]
#: Server name -> its package directory, across every Roots domain package
#: (``packages/roots/<domain>/fangorn/roots/<domain>/<server>``).
_SERVER_DIRS = {
    server.name: server
    for project in _REPO.glob("packages/roots/*")
    for server in (project / "fangorn/roots" / project.name).glob("*")
    if (server / "server.py").is_file()
}

# Guards dataset references itself: its dynamic tools take handles as plain
# dicts, which ``capabilities._dynamic.validate_dataset_refs`` checks against
# the ``{data_prefix}/<ws>/`` layout alone, because that is the one prefix the
# predictor it hands them to may read (``FANGORN_WORKSPACE_PREFIX``). The
# guard would accept Iceberg and bucket-root layouts the predictor cannot read.
_SELF_GUARDED = {"capabilities"}

# Known gaps: servers whose tools take a dataset location this test cannot see
# (not annotated ``WorkspaceObject``) and that read it unchecked. Listed so the
# gap is visible here rather than implied closed; remove an entry when fixed.
# None today: mlops' ``Train(dataset: dict | None)`` checks the location it
# reads with ``require_workspace_location``.
_KNOWN_UNGUARDED: dict[str, str] = {}


def _takes_workspace_object(path: pathlib.Path) -> bool:
    """Whether any ``@app.tool`` function in ``path`` annotates a WorkspaceObject."""
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
            continue
        if not any("tool" in ast.unparse(d) for d in node.decorator_list):
            continue
        args = node.args.args + node.args.kwonlyargs
        if any(
            a.annotation and "WorkspaceObject" in ast.unparse(a.annotation)
            for a in args
        ):
            return True
    return False


def _servers_taking_workspace_objects() -> list[str]:
    return sorted(
        {
            name
            for name, server in _SERVER_DIRS.items()
            for path in server.rglob("*.py")
            if _takes_workspace_object(path)
        }
        - _SELF_GUARDED
    )


_SERVERS = _servers_taking_workspace_objects()


class TestLocationGuardInstalled:
    def test_servers_are_discovered(self) -> None:
        """Guard against a vacuous pass if the tool layout changes."""
        assert {"analytics", "geoprocessing", "spatial_analytics", "training"} <= set(
            _SERVERS
        )

    @pytest.mark.parametrize("server", sorted(_KNOWN_UNGUARDED))
    def test_known_gap_is_still_open(self, server: str) -> None:
        """Fails once the gap closes, so the entry is removed with the fix."""
        assert not _takes_workspace_object(
            _SERVER_DIRS[server].parent / _KNOWN_UNGUARDED[server]
        )
        server_py = (_SERVER_DIRS[server] / "server.py").read_text()
        assert "install_location_guard" not in server_py

    @pytest.mark.parametrize("server", _SERVERS)
    def test_create_app_installs_the_guard(self, server: str) -> None:
        tree = ast.parse((_SERVER_DIRS[server] / "server.py").read_text())
        create_app = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "create_app"
        )
        calls = {
            ast.unparse(node.func)
            for node in ast.walk(create_app)
            if isinstance(node, ast.Call)
        }
        rel = _SERVER_DIRS[server].relative_to(_REPO)
        assert "install_location_guard" in calls, (
            f"{rel}/server.py: create_app() must call "
            "install_location_guard(app, ...) before serving"
        )
