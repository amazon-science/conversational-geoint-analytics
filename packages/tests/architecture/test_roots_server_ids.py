"""Every Roots server id is derived from its capability's module path.

A capability ``fangorn.roots.<domain>.<capability>`` serves as
``roots-<domain>-<capability>`` (underscores become hyphens); a connector that
runs one server per external endpoint appends ``-<instance>``. The id is the
console script's name, the server's default ``server_name``, every Helm server
entry's ``name`` and the prefix of its qualified tool names, so a trace, an
eval's ``expected_tools`` or a stored tool setting leads to the module without a
lookup table. Moving a module fails here, forcing a deliberate rename of a
public id rather than a silent one.

See ``docs/adrs/2026/q4/fangorn-namespace-packages.md``.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

from fangorn.heartwood.utils.naming import MAX_SERVER_ID_LENGTH, validate_server_id

REPO = Path(__file__).resolve().parents[3]
CHART = REPO / "packages/infrastructure/helm/fangorn"
_TARGET = re.compile(
    r"^fangorn\.roots\.(?P<domain>[a-z_]+)\.(?P<capability>[a-z_]+)"
    r"(?:\.server)?:main$"
)

#: Connectors whose environments run one server per external endpoint.
_PER_ENDPOINT = {"esri", "ogc", "stac", "openapi", "opensearch"}


def derive(domain: str, capability: str) -> str:
    """The server id of ``fangorn.roots.<domain>.<capability>``."""
    return f"roots-{domain}-{capability}".replace("_", "-")


def _scripts() -> dict[str, tuple[str, str]]:
    """Console script → (domain, capability), for every Roots domain package."""
    scripts = {}
    for pyproject in sorted(REPO.glob("packages/roots/*/pyproject.toml")):
        project = tomllib.loads(pyproject.read_text())["project"]
        for script, target in project.get("scripts", {}).items():
            match = _TARGET.match(target)
            assert match, f"{pyproject}: {script} = {target!r} names no capability"
            scripts[script] = (match["domain"], match["capability"])
    return scripts


def _chart_types() -> dict[str, tuple[str, str]]:
    """Helm values key → (server type, the type's console script)."""
    servers = (CHART / "templates/mcp-servers.yaml").read_text()
    helpers = (CHART / "templates/_helpers.tpl").read_text()
    keys = re.findall(
        r"range \.Values\.roots\.(\w+)\.servers \}\}\n.*?\n"
        r'.*?"type" "([\w-]+)"',
        servers,
    )
    commands = dict(
        re.findall(
            r'eq \$type "([\w-]+)" -\}\}\n[^\n]*\n\s*"command" \(list "([\w-]+)"\)',
            helpers,
        )
    )
    return {key: (kind, commands[kind]) for key, kind in keys}


def _server_entries() -> list[tuple[str, str, str]]:
    """(values file, values key, server name) for every Helm server entry."""
    files = [
        CHART / "values.yaml",
        *sorted(REPO.glob("packages/infrastructure/clusters/*/values.yaml")),
    ]
    entries = []
    for path in files:
        roots = (yaml.safe_load(path.read_text()) or {}).get("roots") or {}
        for key, block in roots.items():
            for server in (
                (block or {}).get("servers") or [] if isinstance(block, dict) else []
            ):
                entries.append((path.relative_to(REPO).as_posix(), key, server["name"]))
    return entries


def _config_defaults() -> dict[str, str]:
    """Capability directory → its config's default ``server_name``."""
    defaults = {}
    for config in sorted(REPO.glob("packages/roots/*/fangorn/roots/*/*/**/config.py")):
        match = re.search(
            r"server_name: str = Field\(\s*default=\"([^\"]+)\"", config.read_text()
        )
        if match:
            capability_dir = config.relative_to(REPO).parts[:7]
            defaults["/".join(capability_dir)] = match[1]
    return defaults


class TestScriptsAreDerived:
    def test_there_are_servers_to_check(self) -> None:
        assert len(_scripts()) >= 14

    def test_every_console_script_is_its_capabilitys_id(self) -> None:
        wrong = {
            script: derive(*where)
            for script, where in _scripts().items()
            if script != derive(*where)
        }
        assert not wrong, f"console script → the id its module derives: {wrong}"

    def test_every_id_is_a_valid_server_id(self) -> None:
        for script in _scripts():
            assert validate_server_id(script), script


class TestTheChartUsesTheDerivedIds:
    def test_every_server_type_runs_a_real_capability(self) -> None:
        scripts = _scripts()
        types = _chart_types()
        assert len(types) >= 14
        for key, (kind, command) in types.items():
            assert command in scripts, f"{key} ({kind}) runs unknown {command}"

    def test_every_server_entry_is_named_for_its_capability(self) -> None:
        types = _chart_types()
        entries = _server_entries()
        assert entries
        wrong = []
        for path, key, name in entries:
            kind, command = types[key]
            per_endpoint = kind in _PER_ENDPOINT
            if name == command or (
                per_endpoint
                and re.fullmatch(rf"{command}-[a-z0-9]+(-[a-z0-9]+)*", name)
            ):
                continue
            wrong.append(f"{path}: roots.{key} {name!r} (expected {command})")
        assert not wrong, "\n".join(wrong)

    def test_every_entry_fits_the_registry(self) -> None:
        for path, key, name in _server_entries():
            assert len(name) <= MAX_SERVER_ID_LENGTH, f"{path}: {name}"


class TestTheConfigDefaultsAreTheIds:
    def test_a_single_instance_servers_default_is_its_id(self) -> None:
        defaults = _config_defaults()
        assert len(defaults) >= 12
        scripts = {
            f"packages/roots/{domain}/fangorn/roots/{domain}/{capability}": script
            for script, (domain, capability) in _scripts().items()
        }
        wrong = {
            where: (default, scripts[where])
            for where, default in defaults.items()
            if where in scripts
            and where.split("/")[-1] not in _PER_ENDPOINT
            and default != scripts[where]
        }
        assert not wrong, f"capability → (default server_name, its id): {wrong}"
