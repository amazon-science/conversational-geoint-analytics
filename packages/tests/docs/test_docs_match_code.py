"""Docs must agree with the code they describe.

Every documentation defect this suite guards against was a real one, found by
hand: a route table listing a service that isn't deployed, a server inventory
naming a package that doesn't exist, a mode table three renames out of date, an
event table listing two deleted events.

The rule: a fact that is derivable from code does not get hand-maintained in prose
without a test holding it to account.

Run with:
    uv run pytest packages/tests/docs/ -v
"""

from __future__ import annotations

import ast
import builtins
import re
import subprocess
import tomllib
from pathlib import Path

import yaml

from fangorn.entmoot.infrastructure.sandbox.sdk_registry import NAMESPACE_REGISTRY
from fangorn.roots.connectors.opensearch.config import OpenSearchConfig
from fangorn.roots.geospatial.esri.models.server_settings import EsriMCPServerConfig
from fangorn.roots.geospatial.ogc.models.config import OGCMCPServerConfig

REPO_ROOT = Path(__file__).resolve().parents[3]
#: Roots server package directories, across every domain package.
#: Server id → capability package; the id derives from the module path
#: (fangorn.roots.<domain>.<capability> serves as roots-<domain>-<capability>).
ROOTS_SERVER_DIRS = {
    f"roots-{p.parent.name}-{p.name}".replace("_", "-"): p
    for p in REPO_ROOT.glob("packages/roots/*/fangorn/roots/*/*")
    if p.is_dir()
    and not p.name.startswith("__")
    and p.name not in ("common", "science")
}
ROOTS_GUIDE = REPO_ROOT / "packages/roots/AGENTS.md"

GATEWAY_ROUTES = (
    REPO_ROOT / "packages/infrastructure/helm/gateway/templates/httproutes.yaml"
)
COMPONENTS_YAML = REPO_ROOT / "packages/infrastructure/config/components.yaml"
AGENT_MODEL = REPO_ROOT / "src/entmoot/fangorn/entmoot/domain/models/agent.py"
EVENTS = REPO_ROOT / "src/heartwood/fangorn/heartwood/streaming/events.py"

ROOT_AGENTS_MD = REPO_ROOT / "AGENTS.md"
INFRA_AGENTS_MD = REPO_ROOT / "packages/infrastructure/AGENTS.md"
ROOTS_COMPONENT_DOC = REPO_ROOT / "docs/architecture/components/roots.md"
HEARTWOOD_COMPONENT_DOC = REPO_ROOT / "docs/architecture/components/heartwood.md"
PERF_TUNING_DOC = REPO_ROOT / "docs/deployment/performance-tuning.md"


def _table_rows(markdown: str, after_heading: str) -> list[str]:
    """Rows of the first Markdown table following a line containing `after_heading`."""
    lines = markdown.splitlines()
    start = next((i for i, ln in enumerate(lines) if after_heading in ln), None)
    assert start is not None, (
        f"Could not find {after_heading!r} — the table moved or was reworded. "
        "Update this test rather than deleting it."
    )
    rows: list[str] = []
    seen_table = False
    for ln in lines[start:]:
        if ln.startswith("|"):
            seen_table = True
            rows.append(ln)
        elif seen_table and not ln.startswith("|"):
            break
    return rows


def _section(markdown: str, heading: str) -> str:
    """Text from the line containing `heading` up to the next Markdown heading.

    Route and namespace facts moved from tables into inline prose. The invariant
    a test guards is the *set of facts*, not the shape they are written in, so
    scan the section rather than parsing a table at a fixed phrase.
    """
    lines = markdown.splitlines()
    start = next((i for i, ln in enumerate(lines) if heading in ln), None)
    assert start is not None, (
        f"Could not find {heading!r} — the section moved or was renamed. "
        "Update this test rather than deleting it."
    )
    out = [lines[start]]
    for ln in lines[start + 1 :]:
        if ln.startswith("#"):
            break
        out.append(ln)
    return "\n".join(out)


def _dict_literal(source: str, name: str) -> str:
    """The text of the dict literal assigned to `name`.

    Slicing to the end of the file instead would scrape every later dict as if it
    were part of this one — how a second mapping added below a registry silently
    widened the set of names this suite accepts as real. Read from the parse tree
    rather than by matching braces, which cannot tell a real one from a brace in a
    string or a comment, and starts from wherever the name is first *mentioned*
    (a docstring above the assignment will do) rather than where it is assigned.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == name for t in targets):
            continue
        assert isinstance(node.value, ast.Dict), (
            f"{name} is no longer a dict literal — update this test"
        )
        segment = ast.get_source_segment(source, node.value)
        assert segment, f"Could not read {name}'s literal — update this test"
        return segment
    raise AssertionError(f"{name} is not assigned in this module — update this test")


def test_dict_literal_reads_the_assignment_not_the_first_mention() -> None:
    """The scraper the suite's own assertions rest on has to find the real table."""
    source = (
        "def explain():\n"
        '    """Unlike REGISTRY = {"phantom": 1}, this is prose."""\n'
        "\n"
        "REGISTRY: dict[str, int] = {\n"
        '    "real": 1,\n'
        "}\n"
    )
    assert _dict_literal(source, "REGISTRY") == '{\n    "real": 1,\n}'


def test_dict_literal_stops_at_the_assignment_not_the_next_dict() -> None:
    """The other half of the scraper's contract: it must not run past its own dict.

    Slicing to the end of the file instead scrapes every later mapping as if it
    were part of this one, silently widening the set of names the suite accepts as
    real. This was previously caught only indirectly, by a canary asserting that a
    second dict in `sdk_registry.py` was not being scraped as live namespaces — so
    the coverage vanished the moment that dict was deleted. Asserted directly here,
    against a synthetic source, it holds regardless of what the registry contains.
    """
    source = (
        "REGISTRY: dict[str, int] = {\n"
        '    "real": 1,\n'
        "}\n"
        "\n"
        "SOMETHING_ELSE: dict[str, str] = {\n"
        '    "phantom": "x",\n'
        "}\n"
    )
    assert _dict_literal(source, "REGISTRY") == '{\n    "real": 1,\n}'


def test_documented_gateway_routes_match_helm() -> None:
    """The routes AGENTS.md documents must match the gateway's HTTPRoutes."""
    helm = GATEWAY_ROUTES.read_text()
    helm = "\n".join(ln for ln in helm.splitlines() if not ln.lstrip().startswith("#"))
    real = {
        m.group(1)
        for m in re.finditer(r"value:\s*(/[\w/{}.-]*)", helm)
        # Skip templated route values — an unrendered `{{ … }}` expression is not a
        # literal route. Both the roots fleet (`/roots/{{ $routePath }}`) and the
        # per-service docs routes (`/{{ $svc }}/{{ $docPath }}`) are templated and
        # covered by summary rows in the doc rather than enumerated here.
        if "{{" not in m.group(1)
    }

    section = _section(ROOT_AGENTS_MD.read_text(), "### Routes")
    documented = {
        route
        for route in re.findall(r"`(/[\w/{}<>.-]*)`", section)
        if "<" not in route and "{{" not in route
    }

    assert not (documented - real), (
        f"AGENTS.md documents routes the gateway does not serve: {sorted(documented - real)}"
    )
    assert not (real - documented), (
        f"Gateway serves routes AGENTS.md does not document: {sorted(real - documented)}"
    )


def test_documented_roots_servers_exist_as_packages() -> None:
    """Every `roots-*` server named in the component doc must be a real package."""
    named = set(re.findall(r"\*\*(roots-[a-z-]+)\*\*", ROOTS_COMPONENT_DOC.read_text()))
    phantom = named - set(ROOTS_SERVER_DIRS)
    assert not phantom, f"Docs name roots servers with no package: {sorted(phantom)}"


def test_documented_test_suites_are_complete() -> None:
    """`testing.md` enumerates the suites under `packages/tests/`. Keep it complete.

    The tree gate checks that documented entries *exist*; it cannot see one that is
    missing. `packages/tests/architecture/` was added and the page still said "Four
    test suites", so a whole suite was invisible to anyone reading the docs.
    """
    real = {
        p.name
        for p in (REPO_ROOT / "packages/tests").iterdir()
        if p.is_dir() and not p.name.startswith(("_", "."))
    }
    assert real, "Could not read packages/tests/ — update this test"

    doc = (REPO_ROOT / "docs/architecture/containers/testing.md").read_text()
    block = re.search(r"packages/tests/\n(.*?)```", doc, re.DOTALL)
    assert block, "testing.md no longer carries the packages/tests/ tree"
    listed = set(re.findall(r"[├└]──\s+(\w+)/", block.group(1)))

    assert not (listed - real), f"Tree lists absent suites: {sorted(listed - real)}"
    assert not (real - listed), f"Suites missing from the tree: {sorted(real - listed)}"

    # The prose count must match too — "Four test suites" outlived the fourth.
    words = {4: "four", 5: "five", 6: "six", 7: "seven"}
    stated = re.search(r"^(\w+) test suites", doc, re.M)
    assert stated, "testing.md no longer states how many suites there are"
    assert stated.group(1).lower() == words.get(len(real)), (
        f"testing.md says {stated.group(1)!r} test suites; there are {len(real)}"
    )


def test_roots_package_inventory_is_complete() -> None:
    """`packages/roots/AGENTS.md` must not carry a stale hand-copied package list.

    A hand-copied inventory of a directory is the shape that goes stale silently,
    so the doc has two honest options: enumerate the packages — then the list must
    match the tree exactly, both ways — or delegate to the authoritative source
    (`[project.scripts]` in `pyproject.toml`) and keep no list to drift.
    """
    doc = ROOTS_GUIDE.read_text()
    real = set(ROOTS_SERVER_DIRS)

    m = re.search(r"^Packages:\s*(.+?)(?:\n\n|\nFor )", doc, re.M | re.DOTALL)
    if m:
        listed = set(re.findall(r"`(\w+)`", m.group(1)))
        assert not (listed - real), (
            f"Inventory lists absent packages: {sorted(listed - real)}"
        )
        assert not (real - listed), (
            f"Packages missing from the inventory: {sorted(real - listed)}"
        )
        return

    # The doc delegates instead of enumerating. Hold the delegate to the tree so
    # the invariant survives the delegation: every server package (all dirs but
    # `common`) must have a `roots-*` console script, and vice versa.
    assert "[project.scripts]" in doc, (
        "packages/roots/AGENTS.md neither enumerates the roots packages nor points at "
        "the authoritative `[project.scripts]` source — a reader cannot find them."
    )
    entry_points = set()
    for pyproject in REPO_ROOT.glob("packages/roots/*/pyproject.toml"):
        text = pyproject.read_text()
        if "[project.scripts]" not in text:
            continue
        block = text.split("[project.scripts]", 1)[1].split("\n[", 1)[0]
        # A console script is named for the server id it runs.
        entry_points |= set(re.findall(r'^(roots-[a-z-]+)\s*=\s*"[^"]+"', block, re.M))
    servers = real
    assert not (servers - entry_points), (
        f"roots packages with no [project.scripts] entry: {sorted(servers - entry_points)}"
    )
    assert not (entry_points - servers), (
        f"[project.scripts] names absent packages: {sorted(entry_points - servers)}"
    )


def test_enabled_servers_in_config_are_documented() -> None:
    """A server the chart deploys should be described somewhere in the docs."""
    parsed = yaml.safe_load(COMPONENTS_YAML.read_text()) or {}
    enabled = {
        name
        for name, cfg in (parsed.get("components") or {}).items()
        if not (isinstance(cfg, dict) and cfg.get("enabled") is False)
    }
    doc = ROOTS_COMPONENT_DOC.read_text()

    def _documented(server: str) -> bool:
        # Multi-instance fleets are documented by family, not per instance: the
        # family is the server id an instance id extends (roots-geospatial-esri-2
        # → roots-geospatial-esri), so another instance needs no edit here.
        families = [i for i in ROOTS_SERVER_DIRS if server.startswith(f"{i}-")]
        family = max(families, key=len) if families else server
        return bool(
            re.search(rf"\b{re.escape(family)}\b", doc)
            or re.search(rf"\b{re.escape(server)}\b", doc)
        )

    missing = [s for s in sorted(enabled) if not _documented(s)]
    assert not missing, f"Enabled servers absent from the docs: {missing}"


def test_documented_execution_modes_match_the_enum() -> None:
    """`ExecutionMode` is the source of truth for what modes exist."""
    tree = ast.parse(AGENT_MODEL.read_text())
    real = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name == "ExecutionMode"
        for stmt in node.body
        if isinstance(stmt, ast.Assign)
        for target in stmt.targets
        if isinstance(target, ast.Name)
    }
    assert real, "Could not parse ExecutionMode — update this test"

    doc = (REPO_ROOT / "docs/architecture/c4-model.md").read_text()
    claimed = set(re.findall(r"`ExecutionMode` is `([A-Z |]+)`", doc))
    assert claimed, "c4-model.md no longer states the execution modes"
    assert len(claimed) == 1, f"c4-model.md states the modes {len(claimed)}×: {claimed}"
    stated = {m.strip() for m in claimed.pop().split("|")}
    assert stated == real, f"Docs say {sorted(stated)}, enum says {sorted(real)}"


def test_documented_streaming_events_match_code() -> None:
    """The heartwood event table must not drift from streaming/events.py."""
    real = set(
        re.findall(r"^class ([A-Za-z0-9]+Event)\(", EVENTS.read_text(), re.M)
    ) - {"BaseEvent"}
    named = set(re.findall(r"`([A-Za-z]+Event)`", HEARTWOOD_COMPONENT_DOC.read_text()))
    assert not (named - real), (
        f"Docs name events that do not exist: {sorted(named - real)}"
    )
    assert not (real - named), f"Events missing from the docs: {sorted(real - named)}"


def test_stated_event_counts_are_right() -> None:
    """Only the exact claim shape "N event types" — not any sentence with a number."""
    real = set(
        re.findall(r"^class ([A-Za-z0-9]+Event)\(", EVENTS.read_text(), re.M)
    ) - {"BaseEvent"}
    # heartwood.md must state the count, so this assertion can never pass vacuously
    # (it did: nothing contained the phrase, so the loop body never ran).
    hw = HEARTWOOD_COMPONENT_DOC.read_text()
    stated = re.findall(r"\((\d+) event types\)", hw)
    assert stated, (
        "heartwood.md no longer states '(N event types)' — restore it or this "
        "assertion silently checks nothing"
    )
    for n in stated:
        assert int(n) == len(real), (
            f"heartwood.md says {n} event types; code has {len(real)}"
        )

    # Any doc stating an event count at all must state the right one. No guard is
    # needed here (unlike heartwood.md above, which MUST carry the claim) — but the
    # pattern is deliberately broad so a count added anywhere is caught.
    for doc in sorted(_tracked("*.md")):
        rel_doc = doc.relative_to(REPO_ROOT).as_posix()
        if not rel_doc.startswith("docs/") or rel_doc.startswith((
            "docs/adrs/",
            "docs/investigations/",
        )):
            continue
        for n in re.findall(r"(\d+)\s+event types\b", doc.read_text(errors="replace")):
            assert int(n) == len(real), (
                f"{doc.relative_to(REPO_ROOT)} says {n} event types; code has {len(real)}"
            )


def test_documented_tool_names_exist() -> None:
    """Every PascalCase tool name in the docs must be a registered MCP tool.

    This exists because a hand-written PascalCase conversion of the roots tool
    table invented `DetectRendezvous` and dropped `Train` — the training entry point.
    Registered names come from `name="..."` and are constrained by a DB CHECK
    (`heartwood/utils/naming.py`), and eval datasets match on them, so a phantom
    name is not cosmetic. A tool table that moves fails the test: skipping the
    missing page would check nothing and pass.
    """
    # Tracked files only: an untracked or duplicated copy under src/ or
    # packages/roots/ would widen `registered` and let a phantom name pass.
    registered: set[str] = set()
    for src in _tracked("*.py"):
        if (
            not src
            .relative_to(REPO_ROOT)
            .as_posix()
            .startswith(("src/", "packages/roots/"))
        ):
            continue
        registered |= set(
            re.findall(r'name="([A-Z][A-Za-z0-9]*)"', src.read_text(errors="replace"))
        )
    # Local (in-process) tools are namespaced; the docs cite the bare verb.
    registered |= {
        m.split("_", 1)[1]
        for m in re.findall(
            r'"(entmoot-local_[A-Za-z]+)"',
            (
                REPO_ROOT / "src/entmoot/fangorn/entmoot/domain/local_tool_suites.py"
            ).read_text(),
        )
    }
    assert registered, "Could not extract any tool names — update this test"

    # Only scan tool TABLES, not prose — the READMEs also name implementation
    # classes (BallTree, ProductKDE) that are not tools.
    phantom: list[str] = []

    roots_doc = REPO_ROOT / "docs/architecture/components/roots.md"
    for row in roots_doc.read_text().splitlines():
        if not row.startswith("| **roots-"):
            continue
        cells = row.split("|")
        if len(cells) < 4:
            continue
        for name in re.findall(r"`([A-Z][A-Za-z0-9]+)`", cells[3]):
            if name not in registered:
                phantom.append(f"components/roots.md: `{name}`")

    sa_doc = (
        REPO_ROOT
        / "packages/roots/geospatial/fangorn/roots/geospatial/spatial_analytics/README.md"
    )
    for row in sa_doc.read_text().splitlines():
        m = re.match(r"\|\s*`([A-Z][A-Za-z0-9]+)`\s*\|", row)
        if m and m.group(1) not in registered:
            phantom.append(f"spatial_analytics/README.md: `{m.group(1)}`")

    assert not phantom, "Docs name tools that are not registered:\n  " + "\n  ".join(
        sorted(set(phantom))
    )


def _build_verbs(guide: Path) -> set[str]:
    """The ``namespace.verb`` names a guide lists right after "the build verbs"."""
    listed = re.search(r"build verbs\W*((?:`[a-z_]+\.[a-z_]+`/?)+)", guide.read_text())
    assert listed, f"{guide.relative_to(REPO_ROOT)} names no build verbs"
    return set(re.findall(r"`([a-z_]+\.[a-z_]+)`", listed.group(1)))


def _sdk_serves(verb: str) -> bool:
    """Whether a sandbox SDK namespace has a method for ``namespace.verb``."""
    namespace, method = verb.split(".")
    return callable(getattr(NAMESPACE_REGISTRY.get(namespace), method, None))


def _console_scripts(pyproject: Path) -> set[str]:
    return set(
        tomllib.loads(pyproject.read_text()).get("project", {}).get("scripts", {})
    )


def test_the_repo_guide_names_build_verbs_the_sdk_serves() -> None:
    """The root AGENTS.md names the verbs a build runs through; each must be a
    method the sandbox SDK serves."""
    guide = _build_verbs(ROOT_AGENTS_MD)
    unserved = sorted(verb for verb in guide if not _sdk_serves(verb))
    assert not unserved, f"no sandbox SDK method serves {unserved}"


def test_the_infrastructure_guide_names_real_entry_points() -> None:
    """The entry points the guide says the Python image creates are console
    scripts a distribution declares, so a reader can run the ones it names."""
    listed = re.search(r"entry points \(([^)]*)\)", INFRA_AGENTS_MD.read_text())
    assert listed, "the guide no longer lists entry points — update this test"
    named = set(re.findall(r"`([\w-]+)`", listed.group(1)))
    declared = set().union(*map(_console_scripts, _tracked("*/pyproject.toml")))
    assert named, "the entry-point list names nothing — update this test"
    assert not named - declared, f"no distribution declares {sorted(named - declared)}"


def test_documented_viewports_match_the_registries() -> None:
    """The built-in viewport list must match what is actually registered.

    Two registries between them decide what a user can open — the static
    `viewport-registry.tsx` and the `core-viewports-plugin.ts` plugin (`lineage` is
    only in the first, `members` only in the second). Deliberately NOT compared
    against the `ViewportType` union: that carries `code-sandbox` and `settings`,
    which have no registered implementation, so the union would document viewports
    nobody can open.
    """
    static_reg = (
        REPO_ROOT / "packages/ui/app/components/viewport/viewport-registry.tsx"
    ).read_text()
    plugin_reg = (
        REPO_ROOT / "packages/ui/app/lib/plugins/core-viewports-plugin.ts"
    ).read_text()
    real = set(re.findall(r'^\s{4}"?([a-z-]+)"?:\s*dynamic', static_reg, re.M))
    real |= set(re.findall(r'type:\s*"([a-z-]+)"', plugin_reg))
    assert real, "Could not read either viewport registry — update this test"

    doc = (REPO_ROOT / "docs/architecture/components/ui.md").read_text()
    row = next((ln for ln in doc.splitlines() if "**Built-in viewports**" in ln), None)
    assert row, "components/ui.md no longer lists the built-in viewports"
    # Viewport ids appear as bare words in this row, not backticked.
    words = set(re.findall(r"[a-z]+(?:-[a-z]+)*", row.split("|")[2]))

    missing = real - words
    assert not missing, f"Registered viewports absent from the docs: {sorted(missing)}"


def test_counted_tool_lists_are_complete() -> None:
    """A roots row claiming "N tools: ..." must list exactly that server's tools.

    `roots-geospatial-spatial-analytics` enumerates 20 by name. The name check only proves each
    one exists — it cannot catch a tool that is registered but missing from the list,
    or a count that outlived the list. Both sides derive from the server's own
    `name="..."` registrations.
    """
    doc = ROOTS_COMPONENT_DOC.read_text()
    checked = 0
    for row in doc.splitlines():
        m = re.match(r"\|\s*\*\*roots-([a-z-]+)\*\*.*?\|\s*(\d+) tools?:(.*)$", row)
        if not m:
            continue
        server, stated, listed_cell = m.group(1), int(m.group(2)), m.group(3)
        listed = set(re.findall(r"`([A-Z][A-Za-z0-9]*)`", listed_cell))

        pkg = ROOTS_SERVER_DIRS[f"roots-{server}"] / "tools"
        assert pkg.is_dir(), f"No tools package for roots-{server}"
        real: set[str] = set()
        for src in sorted(pkg.glob("*.py")):
            real |= set(
                re.findall(
                    r'name="([A-Z][A-Za-z0-9]*)"', src.read_text(errors="replace")
                )
            )
        assert real, f"Could not read tool names for roots-{server}"

        assert not (listed - real), (
            f"roots-{server} lists unregistered tools: {sorted(listed - real)}"
        )
        assert not (real - listed), (
            f"roots-{server} tools missing from the docs: {sorted(real - listed)}"
        )
        assert stated == len(real), (
            f"roots-{server} says {stated} tools; {len(real)} are registered"
        )
        checked += 1

    assert checked, (
        "No 'N tools:' rows found — the table was reworded; update this test"
    )


def _tracked(pattern: str) -> list[Path]:
    """Git-tracked files matching a glob, as absolute paths.

    An uncommitted deletion is still tracked, so paths are filtered to what is
    actually on disk — the callers read every file they are handed.
    """
    out = subprocess.run(
        ["git", "ls-files", pattern],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [
        REPO_ROOT / f
        for f in out
        if "node_modules" not in f and (REPO_ROOT / f).is_file()
    ]


def test_documented_class_names_exist() -> None:
    """A backticked class name in the docs must be a type that exists in the tree.

    Narrowed to CamelCase names ending in a suffix the repo uses for its own types
    (`Response`, `Store`, `Executor`, `Registry`, ...) so third-party names
    (`BaseModel`, `AsyncMock`, `TestClient`) need no listing. Both sides are derived
    from the tree, so adding a class needs no edit here. This caught a
    `WorkspaceObjectListResponse` that never existed — the real list wrapper is
    `PaginatedResponse[WorkspaceObjectResponse]`.
    """
    suffixes = (
        "Response|Request|Result|Store|Handler|Executor|Repository|Repo|Service"
        "|Settings|Condition|Ref|Payload|Registry|Manager|Provider|Adapter|Scorer|Loop"
        # `Factory` earns its place: the docs described the mode dispatcher as an
        # `ExecutorFactory` class long after it became the `create_executor()`
        # function, and nothing caught it.
        "|Factory"
    )
    shaped = re.compile(rf"^[A-Z][A-Za-z0-9]*(?:{suffixes})$")

    defined: set[str] = set()
    for path in _tracked("*.py"):
        text = path.read_text(errors="replace")
        defined |= set(re.findall(r"^\s*class\s+(\w+)", text, re.M))
        # A type alias is a real name too — `WorkspaceRole = Literal[...]` is not a
        # class, and a doc citing one should not read as a phantom.
        defined |= set(re.findall(r"^([A-Z]\w*)\s*(?::\s*TypeAlias\s*)?=", text, re.M))
        # An alias is a real name too — for third-party imports, at least; the
        # architecture suite separately bans aliasing first-party symbols.
        defined |= set(re.findall(r"\bimport\s+\w+\s+as\s+(\w+)", text))
    for path in _tracked("*.ts") + _tracked("*.tsx"):
        text = path.read_text(errors="replace")
        defined |= set(re.findall(r"\b(?:class|interface|type|enum)\s+(\w+)", text))
        # A TS name the app only imports (e.g. from @fangorn/react) still counts as
        # real; matching any shaped occurrence in source covers that.
        defined |= set(re.findall(rf"\b([A-Z][A-Za-z0-9]*(?:{suffixes}))\b", text))
    # Kubernetes kinds are type names too — a doc may name a CRD the cluster
    # installs (ClusterSecretStore, ScheduledSparkApplication). Derived from the
    # manifests rather than allow-listed, so a new CRD needs no edit here.
    for path in _tracked("*.yaml") + _tracked("*.yml") + _tracked("*.tpl"):
        defined |= set(
            re.findall(
                r"^\s*kind:\s*([A-Z]\w+)", path.read_text(errors="replace"), re.M
            )
        )
    assert defined, "Could not extract any class names — update this test"

    # Names the prose invents to illustrate a pattern, or that another system owns.
    illustrative = {
        "InMemoryMetadataStore",  # example of a fake, inside a "never do this" list
        "MemoryObjectHandler",  # same list
        "EmptyResponse",  # a bot-runtime concept, not repo code
    }

    missing: list[str] = []
    for path in _tracked("*.md"):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel.startswith(("docs/adrs/", "docs/pdrs/", "docs/investigations/")):
            continue
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            # A struck-through name is one the glossary deliberately records as
            # retired, so a search for the old name lands on the replacement. It is
            # supposed to not exist.
            retired = set(re.findall(r"~~`(\w+)`~~", line))
            for tok in re.findall(r"`(\w+)`", line):
                if tok in retired:
                    continue
                if shaped.match(tok) and tok not in defined and tok not in illustrative:
                    missing.append(f"{rel}:{n}: `{tok}`")

    assert not missing, "Docs name classes that do not exist:\n  " + "\n  ".join(
        missing
    )


def test_documented_function_calls_exist() -> None:
    """A backticked `snake_case(` in the docs must name a callable that exists.

    `packages/tests/integration/AGENTS.md` told anyone adding a fixture to call
    `_require_reachable(...)`. The underscore belongs to the *module* (`_health.py`);
    the function is `require_reachable`, so the instruction as written did not
    resolve. Both sides are derived from the tree — adding a function needs no edit
    here — and builtins come from the `builtins` module rather than a list.
    """
    defined: set[str] = set()
    for path in _tracked("*.py"):
        text = path.read_text(errors="replace")
        defined |= set(re.findall(r"^\s*(?:async\s+)?def\s+(\w+)", text, re.M))
        defined |= set(re.findall(r"^\s*class\s+(\w+)", text, re.M))
    for path in _tracked("*.ts") + _tracked("*.tsx"):
        text = path.read_text(errors="replace")
        defined |= set(re.findall(r"(?:function|const|let)\s+(\w+)", text))
        defined |= set(re.findall(r"(\w+)\s*[:=]\s*(?:async\s*)?\(", text))
    assert defined, "Could not extract any callables — update this test"

    defined |= set(dir(builtins))
    # Names another system owns, so the tree can't define them.
    external = {
        "model_dump",  # pydantic
        "model_validate",  # pydantic
        "model_dump_json",  # pydantic
        "iceberg_scan",  # a DuckDB SQL function, not Python
        "read_parquet",  # ditto
    }

    missing: list[str] = []
    for path in _tracked("*.md"):
        rel_path = path.relative_to(REPO_ROOT).as_posix()
        if rel_path.startswith(("docs/adrs/", "docs/pdrs/", "docs/investigations/")):
            continue
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            for m in re.finditer(r"`([a-z_][a-z0-9_]{3,})\(", line):
                name = m.group(1)
                if name in defined or name in external:
                    continue
                missing.append(f"{rel_path}:{n}: `{name}()`")

    assert not missing, "Docs name functions that do not exist:\n  " + "\n  ".join(
        missing
    )


def test_stated_llm_optout_count_is_right() -> None:
    """The docs say N `llm` files ignore SKIP_LLM_TESTS. Count them and check.

    The previous wording ("25 of the 29") had already drifted to 26 of 30 — a
    plausible-looking fraction nobody could notice was stale. The remaining number
    is the actionable one (it is why `-m "not llm"` alone is not enough), so it is
    derived here rather than trusted.
    """
    # Derived from git, not a filesystem walk: `rglob` counted every matching file
    # twice in CI (it reaches the same file through more than one path there), so
    # this asserted 8 against a doc that correctly said four. Every other check in
    # this suite goes through `_tracked` for the same reason — a count taken from
    # the working tree is not reproducible, and a gate that isn't reproducible
    # fails on the environment rather than on the facts.
    integ_prefix = "packages/tests/integration/"
    ignoring = 0
    for path in {p.resolve() for p in _tracked("*.py")}:
        rel_path = path.relative_to(REPO_ROOT).as_posix()
        if not rel_path.startswith(integ_prefix) or not path.name.startswith("test_"):
            continue
        text = path.read_text(errors="replace")
        if "pytest.mark.llm" in text and "SKIP_LLM_TESTS" not in text:
            ignoring += 1
    assert ignoring, "Found no llm-marked files — update this test"

    word = {
        1: "one",
        2: "two",
        3: "three",
        4: "four",
        5: "five",
        6: "six",
        7: "seven",
        8: "eight",
        9: "nine",
        10: "ten",
    }
    stale: list[str] = []
    for path in _tracked("*.md"):
        rel = path.relative_to(REPO_ROOT).as_posix()
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            m = re.search(r"(\w+) `llm` files ignore", line)
            if not m:
                continue
            said = m.group(1).lower()
            actual = {word.get(ignoring, ""), str(ignoring)}
            if said not in actual:
                stale.append(f"{rel}:{n}: says {said!r}, actual is {ignoring}")
    assert not stale, "Stale SKIP_LLM_TESTS opt-out count:\n  " + "\n  ".join(stale)


def test_stated_platform_counts_are_right() -> None:
    """Counts the docs assert about the platform, each recomputed from its source.

    Every one of these was verified by hand at least once and then went stale, or
    nearly did. A count is the cheapest thing in a doc to get wrong and the hardest
    to notice, so each is derived from the file that decides it. `spec` maps a
    regex over the prose to a callable that computes the truth.
    """
    aws_lib = REPO_ROOT / "packages/infrastructure/aws/lib"

    def enabled_mcp_servers() -> int:
        parsed = yaml.safe_load(COMPONENTS_YAML.read_text()) or {}
        return sum(
            1
            for name, cfg in (parsed.get("components") or {}).items()
            if name.startswith("roots-")
            and not (isinstance(cfg, dict) and cfg.get("enabled") is False)
        )

    def vpc_endpoints() -> int:
        text = (aws_lib / "stacks/network-stack.ts").read_text()
        return len(
            re.findall(
                r"(?:Interface|Gateway)VpcEndpointAwsService\.[A-Z_0-9]+",
                text,
            )
        )

    def judge_dimensions() -> int:
        """The LLM judge's scoring dimensions, from the keys it demands back."""
        text = (
            REPO_ROOT / "packages/tests/eval/harness/judges/llm_judge.py"
        ).read_text()
        block = text[text.index("Respond ONLY with a JSON object") :]
        keys = set(re.findall(r'"(\w+)": <1-5>', block))
        return len(keys - {"overall"})

    spec = [
        (r"~?(\d+) MCP server deployments", enabled_mcp_servers),
        (r"~?(\d+) VPC endpoints", vpc_endpoints),
        (r"LLM-as-[Jj]udge \((\d+) dimensions\)", judge_dimensions),
        (r"LLM-as-judge scoring across (\d+) dimensions", judge_dimensions),
    ]
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}

    stale: list[str] = []
    for path in _tracked("*.md"):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel.startswith(("docs/adrs/", "docs/pdrs/", "docs/investigations/")):
            continue
        lines = path.read_text(errors="replace").splitlines()
        for pattern, compute in spec:
            for n, line in enumerate(lines, 1):
                m = re.search(pattern, line)
                if not m:
                    continue
                said = words.get(m.group(1), None)
                if said is None:
                    said = int(m.group(1))
                actual = compute()
                if said != actual:
                    stale.append(
                        f"{rel}:{n}: says {said}, actual is {actual} ({m.group(0)!r})"
                    )

    assert not stale, "Stale platform counts:\n  " + "\n  ".join(stale)


def test_documented_namespaces_match_the_makefile() -> None:
    """The docs must name exactly the namespaces the Makefile creates.

    It claimed the Envoy Gateway controller runs in `fangorn-infrastructure`; the
    Makefile installs it into `fangorn-gateway`, and `fangorn-auth` was missing
    outright — so a reader looking for Keycloak or a gateway pod searched the
    wrong namespace. Both sides are derived: the `NS_*` assignments decide.
    """
    makefile = (REPO_ROOT / "Makefile").read_text()
    real = set(re.findall(r"^NS_[A-Z_]+\s*:?=\s*(fangorn-[a-z-]+)", makefile, re.M))
    assert real, "Could not read NS_* namespaces from the Makefile"

    section = _section(ROOT_AGENTS_MD.read_text(), "### Namespaces")
    documented = set(re.findall(r"`(fangorn-[a-z-]+)`", section))

    assert not (documented - real), (
        f"AGENTS.md documents namespaces the Makefile does not create: "
        f"{sorted(documented - real)}"
    )
    assert not (real - documented), (
        f"Namespaces the Makefile creates but AGENTS.md omits: {sorted(real - documented)}"
    )


def test_gateway_controller_namespace_is_right() -> None:
    """Whichever doc names the Envoy Gateway controller's namespace must be right.

    Two docs stated it and disagreed with each other; the installer decides.
    """
    installer = (
        REPO_ROOT / "packages/infrastructure/scripts/install-operators.sh"
    ).read_text()
    m = re.search(r"install_operator\s+envoy-gateway\s+(\S+)", installer)
    assert m, "Could not find the envoy-gateway install call — update this test"
    real = m.group(1)

    wrong: list[str] = []
    for path in _tracked("*.md"):
        rel_path = path.relative_to(REPO_ROOT).as_posix()
        if rel_path.startswith(("docs/adrs/", "docs/pdrs/", "docs/investigations/")):
            continue
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if not re.search(r"Envoy Gateway controller", line):
                continue
            named = set(re.findall(r"`(fangorn-[a-z-]+)`", line))
            if named and real not in named:
                wrong.append(
                    f"{rel_path}:{n}: says {sorted(named)}, installs into {real}"
                )

    assert not wrong, "Wrong namespace for the gateway controller:\n  " + "\n  ".join(
        wrong
    )


def test_documented_pod_identity_roles_match_cdk() -> None:
    """The docs enumerate the Pod Identity roles. Check the list, not a count.

    `containers/infrastructure.md` names them inline; an enumeration is more useful
    to a reader than a number, and it is just as checkable. A previous pass said
    "four" when there are five.
    """
    text = (
        REPO_ROOT / "packages/infrastructure/aws/lib/stacks/eks-stack.ts"
    ).read_text()
    roles = set(re.findall(r'createPodIdentityRole\(\s*"([\w-]+)"', text))
    assert roles, "Found no createPodIdentityRole calls — update this test"

    doc = (REPO_ROOT / "docs/architecture/containers/infrastructure.md").read_text()
    row = next(
        (line for line in doc.splitlines() if "Pod Identity roles" in line), None
    )
    assert row, "infrastructure.md no longer describes the Pod Identity roles"

    missing = sorted(r for r in roles if r.lower() not in row.lower())
    assert not missing, f"Pod Identity roles absent from the docs: {missing}"


def test_documented_service_ports_match_the_chart() -> None:
    """A `<service>:<port>` or `<SERVICE>_URL=...:<port>` in the docs must be real.

    Ports are copy-paste bait: `ROOTS_OGC_WARDEN_URL=http://localhost:8001` sat in
    a README while Warden has always listened on 8010, so anyone following it got a
    connection refused. Both sides are derived — the port for each service comes
    from the chart's values, and the services are whatever the chart defines.
    """
    values = yaml.safe_load(
        (REPO_ROOT / "packages/infrastructure/helm/fangorn/values.yaml").read_text()
    )
    ports: dict[str, int] = {}
    for name, cfg in values.items():
        if isinstance(cfg, dict) and isinstance(cfg.get("port"), int):
            ports[name.lower()] = cfg["port"]
    assert ports, "Could not read any service ports from values.yaml"

    wrong: list[str] = []
    for path in _tracked("*.md"):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel.startswith(("docs/adrs/", "docs/pdrs/", "docs/investigations/")):
            continue
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            # The service is the LAST segment before _URL: in
            # ROOTS_OGC_WARDEN_URL the target is warden, not roots.
            for svc, port in re.findall(r"([A-Za-z]+)_URL=\S*?:(\d{4})", line):
                key = svc.lower()
                if key in ports and int(port) != ports[key]:
                    wrong.append(
                        f"{rel}:{n}: {svc} on :{port}, chart says :{ports[key]}"
                    )
            for svc, port in re.findall(r"fangorn-([a-z]+):(\d{4})", line):
                if svc in ports and int(port) != ports[svc]:
                    wrong.append(
                        f"{rel}:{n}: {svc} on :{port}, chart says :{ports[svc]}"
                    )

    assert not wrong, "Documented ports disagree with the chart:\n  " + "\n  ".join(
        wrong
    )


def test_documented_sdk_namespaces_exist() -> None:
    """A `<ns>.<verb>` the docs show the agent writing must be a real SDK namespace.

    `concepts/tool-discovery.md` taught `reports.create(...)`. `reports` is the
    pre-rename name of `artifacts` and is not in NAMESPACE_REGISTRY, so the code as
    documented raises NameError. This is the page that teaches the agent-facing
    surface, so it is the worst possible place for that.
    """
    registry = (
        REPO_ROOT / "src/entmoot/fangorn/entmoot/infrastructure/sandbox/sdk_registry.py"
    ).read_text()
    literal = _dict_literal(registry, "NAMESPACE_REGISTRY")
    namespaces = set(re.findall(r'^\s+"(\w+)":', literal, re.M))
    assert namespaces, "Could not read NAMESPACE_REGISTRY — update this test"
    # ``notes`` is a real agent-facing scope that sits outside the registry
    # because it needs a shared board and an author role, not just an invoker.
    extra = set(re.findall(r'^(\w+)_SCOPE = "(\w+)"', registry, re.M))
    namespaces.update(scope for _const, scope in extra)

    # Only pages that teach the sandbox SDK; other docs use dotted prose freely.
    pages = [
        "docs/concepts/tool-discovery.md",
        "docs/architecture/components/entmoot.md",
    ]
    # Namespace-shaped calls only: a lowercase word, a dot, a verb, an open paren.
    # The (?<![.\w]) guard matters: without it `data.sources.search(` also matches
    # as `sources.search(` and the sub-namespace is reported as a phantom.
    call = re.compile(r"(?<![.\w])([a-z][a-z_]{2,})\.([a-z_]+)\(")
    # Dotted names in these pages that are not SDK calls.
    other = {"os", "self", "np", "pd", "df", "json", "asyncio", "logger", "re"}

    unknown: list[str] = []
    for rel in pages:
        path = REPO_ROOT / rel
        if not path.exists():
            continue
        text = path.read_text(errors="replace")
        historical = False
        for n, line in enumerate(text.splitlines(), 1):
            # A "— Before" section deliberately shows the removed surface, to explain
            # why the current one exists. tool-discovery.md says outright that the
            # `catalog` namespace was removed, so those calls are not claims.
            if line.startswith("## "):
                historical = "Before" in line
            if historical:
                continue
            for ns, verb in call.findall(line):
                if ns in namespaces or ns in other:
                    continue
                # a local variable holding a handle, e.g. `result.summarize()`
                if re.search(rf"\b{ns}\s*=", text):
                    continue
                unknown.append(f"{rel}:{n}: `{ns}.{verb}()`")

    assert not unknown, "Docs show SDK namespaces that do not exist:\n  " + "\n  ".join(
        sorted(set(unknown))
    )


def test_every_deployment_config_field_is_documented() -> None:
    """configuration-reference.md promises "every field". Hold it to that.

    It was missing four live, security-relevant ones: `network.publicApiEndpoint`
    (private EKS API endpoint), `edge.tls` / `edge.tlsSecretName` (whether the load
    balancer ever holds the private key), and the whole `deployment` block (the
    restricted-account IAM knobs). Exactly what someone deploying into a
    constrained account needs to find.

    The operator-facing edge fields live on `EdgeInput` in `edge.ts`, not on
    `deployment-config.ts` (which now declares only `edge?`), so collect both —
    otherwise the config block this surface makes the largest is uncovered and a
    new edge field can ship undocumented.
    """
    declared: set[str] = set()
    for rel in (
        "packages/infrastructure/aws/lib/config/deployment-config.ts",
        "packages/infrastructure/aws/lib/config/edge.ts",
    ):
        ts = (REPO_ROOT / rel).read_text()
        declared |= set(re.findall(r"readonly (\w+)\?:", ts))
    assert declared, "Could not read any config fields — update this test"

    doc = (REPO_ROOT / "docs/deployment/configuration-reference.md").read_text()
    cited = set(re.findall(r"`([\w.]+)`", doc))
    cited |= {c.rsplit(".", 1)[-1] for c in cited}

    missing = sorted(f for f in declared if f not in cited)
    assert not missing, f"Deployment-config fields absent from the reference: {missing}"


def test_documented_row_cap_defaults_match_config() -> None:
    """Every doc that hand-copies a row-cap default must match its config field.

    Two surfaces state these numbers — the operator-facing tuning page and the
    OpenSearch connector README. Assert each against
    ``model_fields[...].default`` so raising or lowering a cap cannot leave a
    stale number behind in either.
    """
    expected = {
        "ROOTS_OGC_MAX_OUTPUT": OGCMCPServerConfig.model_fields["max_output"].default,
        "ROOTS_ESRI_MAX_OUTPUT": EsriMCPServerConfig.model_fields["max_output"].default,
        "ROOTS_OPENSEARCH_MAX_RESULTS": OpenSearchConfig.model_fields[
            "max_results"
        ].default,
    }
    pages = {
        PERF_TUNING_DOC: tuple(expected),
        REPO_ROOT
        / "packages/roots/connectors/fangorn/roots/connectors/opensearch/README.md": (
            "ROOTS_OPENSEARCH_MAX_RESULTS",
        ),
    }
    for page, env_vars in pages.items():
        doc = page.read_text()
        for env_var in env_vars:
            match = re.search(rf"`{re.escape(env_var)}`\s*\|\s*`(\d+)`", doc)
            assert match, (
                f"{env_var} not found with a backticked default in {page.name}"
            )
            assert int(match.group(1)) == expected[env_var], (
                f"{page.name} documents {env_var} as {match.group(1)} but the "
                f"config default is {expected[env_var]}"
            )


REBUILD_DOC = REPO_ROOT / "docs/deployment/build-from-source.md"
INFRA = REPO_ROOT / "packages/infrastructure"


def _rebuild_section(start: str, end: str) -> str:
    doc = REBUILD_DOC.read_text()
    return doc[doc.index(start) : doc.index(end)]


def test_documented_rebuild_images_are_where_install_pushes_them() -> None:
    """The rebuild guide's tarballs, and the registry images they become, are
    the ones bundle.sh writes and install.sh pushes, and the make examples start
    from exactly those images.

    A rebuild starts from the prod python and ui images and takes the UI's
    node_modules from the image of the ui Dockerfile stage that keeps
    /opt/ui-deps, the directory Dockerfile.overlay mounts.
    """
    bundle = (INFRA / "scripts/bundle.sh").read_text()
    assert 'output="$OUTPUT_DIR/fangorn-${name}-${target}-${VERSION}.tar.gz"' in bundle
    install = (INFRA / "scripts/install.sh").read_text()
    assert (
        'ecr_image="$(fangorn_first_party_image "$REGISTRY" "$ENV_NAME" "$name")'
        ':${target}"'
    ) in install
    assert 'fangorn_first_party_image() {\n    echo "$1/fangorn-$2-$3"' in install

    ui = (INFRA / "docker/ui/Dockerfile").read_text()
    stages = re.split(r"^FROM \S+ AS (\w+)$", ui, flags=re.M)
    (deps_target,) = [
        name
        for name, body in zip(stages[1::2], stages[2::2])
        if "/opt/ui-deps/" in body
    ]
    assert "source=/opt/ui-deps" in (INFRA / "docker/ui/Dockerfile.overlay").read_text()
    needed = [("python", "prod"), ("ui", "prod"), ("ui", deps_target)]

    inventory = (INFRA / "first-party-images.env").read_text()
    for name, target in needed:
        targets = re.search(rf"^IMAGE_{name.upper()}_TARGETS=(.+)$", inventory, re.M)
        assert targets and target in targets.group(1).split(","), (name, target)

    sequence = _rebuild_section("### The sequence", "### What the Python rebuild")
    table = re.findall(r"^\s*\| `(fangorn-[^`]+)` \| `([^`]+)` \|$", sequence, re.M)
    assert dict(table) == {
        f"fangorn-{name}-{target}-<version>.tar.gz": (
            f"<registry>/fangorn-<env>-{name}:{target}"
        )
        for name, target in needed
    }
    registry_images = {
        image
        for image in re.findall(r"\b(?:BASE|DEPS)=(\S+)", sequence)
        if image.startswith("<registry>")
    }
    assert registry_images == {image for _, image in table}


def test_documented_rebuild_stamp_inputs_match_the_script() -> None:
    """The guide lists, per image, exactly what rebuild-stamp.sh hashes."""
    stamp = _rebuild_section("### The rebuild stamp", "## Troubleshooting")
    for image in ("python", "ui"):
        listed = subprocess.run(
            ["sh", str(INFRA / "scripts/rebuild-stamp.sh"), "--inputs", image],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        row = re.search(rf"^\| `{image}` \| (.+) \|$", stamp, re.M)
        assert row, f"no stamp row for {image}"
        assert re.findall(r"`([^`]+)`", row.group(1)) == listed
