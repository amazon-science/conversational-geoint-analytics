"""Tests for CodeInterpreter — the persistent execution environment.

These tests spin up real CodeInterpreter instances and execute real code.
No mocking of the execution — we verify the actual sandbox behavior.
"""

import dataclasses
import importlib
import io
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.domain.models.sandbox import (
    AllowedModule,
    SandboxConfig,
    SandboxMode,
)
from fangorn.entmoot.infrastructure.sandbox.interpreter import (
    _NETWORK_MODULES,
    InProcessCodeExecutor,  # noqa: F401
)
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
    NAMESPACE_REGISTRY,
    build_scoped_namespaces,
)
from fangorn.entmoot.infrastructure.sandbox.tool import _is_independent_sdk_cell


def _data_science_config() -> SandboxConfig:
    """Unrestricted config with the data-science libs."""
    return SandboxConfig(
        mode=SandboxMode.UNRESTRICTED,
        max_execution_time_ms=10000,
        allowed_modules=[
            AllowedModule(name="json"),
            AllowedModule(name="math"),
            AllowedModule(name="time"),
            AllowedModule(name="collections"),
            AllowedModule(name="numpy", alias="np"),
            AllowedModule(name="pandas", alias="pd"),
            AllowedModule(name="sklearn"),
        ],
    )


class TestCodeInterpreterBasics:
    def test_execute_returns_structured_result(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("print('hello world')")
        assert result.success is True
        assert "hello world" in result.output
        assert result.error is None

    def test_execute_returns_error_on_exception(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("1 / 0")
        assert result.success is False
        assert "ZeroDivisionError" in result.output
        assert result.error is not None

    def test_traceback_hides_internal_sandbox_frames(self):
        """A failed cell surfaces the agent's own frame + the real error, but
        NOT this sandbox's internal exec/framework frames (which bloat context
        and mislead the model about what failed in its code)."""
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("def boom():\n    raise ValueError('nope')\nboom()")
        assert result.success is False
        # The user's cell + the real error are present.
        assert "<execute_python>" in result.output
        assert "ValueError: nope" in result.output
        assert "in boom" in result.output
        # Internal sandbox frames are stripped — no interpreter.py, no bare exec.
        assert "interpreter.py" not in result.output
        assert "in execute" not in result.output

    def test_traceback_hides_sdk_internal_frames_below_the_cell(self):
        """When the cell calls an SDK method that raises, the SDK's OWN call
        stack (invoker/_guided → namespace method → coerce_ref) must be stripped
        too — only the agent's cell frame + the exception message survive.

        Regression for the discovery-redesign context blow-up: a bad
        ``analytics.preview(<dict without id>)`` leaked
        ``invoker.py:_guided`` / ``analytics.py:preview`` / ``invoker.py:coerce_ref``
        frames into the agent's context on every retry, driving thrash. The
        exception *message* carries the fix ("pass a dataset id"), so dropping
        the frames loses nothing actionable.
        """
        interp = InProcessCodeExecutor(config=_data_science_config())

        # A stand-in SDK object whose method descends through helper frames
        # (mirroring _guided → preview → coerce_ref) before raising. Its module
        # is this test file — a stable non-"<execute_python>" filename, exactly
        # the kind of internal frame the formatter must drop.
        class _FakeSDK:
            def _coerce_ref(self, _v: object) -> None:
                raise ValueError(
                    "Dataset dict is missing required 'id' key. "
                    "Pass a dataset ID or WorkspaceRef instead."
                )

            def preview(self, dataset: object) -> None:
                return self._coerce_ref(dataset)

        interp.set_variables({"analytics": _FakeSDK()})
        result = interp.execute("row = {'no': 'id'}\nanalytics.preview(row)")

        assert result.success is False
        # The agent's own cell frame + the actionable message survive.
        assert "<execute_python>" in result.output
        assert "missing required 'id' key" in result.output
        # The SDK's internal frames are gone — no method-body frames, no path
        # to this test module's internals leaking in.
        assert "in preview" not in result.output
        assert "in _coerce_ref" not in result.output
        assert "test_interpreter" not in result.output

    def test_no_output_returns_success(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("x = 42")
        assert result.success is True
        assert result.to_str() == "Code executed successfully (no output)."


class TestPersistentNamespace:
    def test_variables_persist_across_calls(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        interp.execute("my_var = 'persisted'")
        result = interp.execute("print(my_var)")
        assert "persisted" in result.output

    def test_dataframe_persists_across_calls(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        interp.execute("df = pd.DataFrame({'a': [1,2,3], 'b': [4,5,6]})")
        result = interp.execute("print(df.columns.tolist())")
        assert "a" in result.output
        assert "b" in result.output

    def test_function_persists_across_calls(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        interp.execute("def add(x, y): return x + y")
        result = interp.execute("print(add(3, 4))")
        assert "7" in result.output

    def test_loop_state_accumulates(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        interp.execute("results = []")
        interp.execute("results.append('step1')")
        interp.execute("results.append('step2')")
        result = interp.execute("print(results)")
        assert "step1" in result.output
        assert "step2" in result.output


class TestDataScienceLibraries:
    def test_numpy_works(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("arr = np.array([1, 2, 3]); print(arr.mean())")
        assert "2.0" in result.output

    def test_pandas_works(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute(
            "df = pd.DataFrame({'x': [1,2,3]}); print(df.describe())"
        )
        assert "mean" in result.output

    def test_sklearn_works(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute(
            "from sklearn.model_selection import train_test_split\n"
            "X = [[1],[2],[3],[4],[5],[6]]\n"
            "y = [0,0,0,1,1,1]\n"
            "X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.5, random_state=42)\n"
            "print(f'train={len(X_train)}, test={len(X_test)}')"
        )
        assert result.success
        assert "train=3" in result.output

    def test_pandas_column_inspection(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        interp.execute(
            "df = pd.DataFrame({\n"
            "    'grid_code': [1, 2, 1, 2],\n"
            "    'mag': [4.5, 3.2, 5.1, 2.8],\n"
            "})"
        )
        result = interp.execute("print(df.columns.tolist())")
        assert "grid_code" in result.output


class TestImportGuard:
    def test_allowed_import_works(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("import json; print(json.dumps({'ok': True}))")
        assert result.success
        assert '{"ok": true}' in result.output

    def test_blocked_import_raises(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("import os")
        assert result.success is False
        assert "ImportError" in result.output

    def test_the_science_library_is_not_importable(self):
        """Domain techniques run in MLOps training Jobs and predictors and in
        the domain's servers; agent code reaches them through the gateway or a
        build, never by importing the library in the sandbox."""
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("import fangorn.roots.geospatial.science")
        assert result.success is False
        assert "ImportError" in result.output

    def test_blocked_subprocess_import(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("import subprocess")
        assert result.success is False

    def test_blocked_inspect_import_points_to_help(self):
        """`import inspect` (the agent's instinct for method discovery) is
        blocked, but the error must steer it to the pre-imported help() rather
        than leave it to thrash — a dead-end seen in the traces."""
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute("import inspect")
        assert result.success is False
        assert "ImportError" in result.output
        assert "help(" in result.output

    def test_importing_a_namespace_binds_that_namespace(self):
        """`import data` is the agent's reflex; it binds what the cell holds."""
        data = SimpleNamespace(sources=SimpleNamespace(name="the sources"))
        interp = InProcessCodeExecutor(
            config=_data_science_config(), sdk_namespaces={"data": data}
        )
        result = interp.execute(
            "import data\nimport data as d\nfrom data import sources\n"
            "print(data is d, sources.name)"
        )
        assert result.success, result.output
        assert "True the sources" in result.output
        assert interp.namespace["d"] is data

    def test_a_dotted_import_under_a_namespace_says_it_is_an_attribute(self):
        interp = InProcessCodeExecutor(
            config=_data_science_config(),
            sdk_namespaces={"data": SimpleNamespace(sources=SimpleNamespace())},
        )
        result = interp.execute("import data.sources")
        assert result.success is False
        assert "'data' is an SDK object, not a package" in result.output
        assert "'sources' is an attribute of it, not a module" in result.output

    def test_a_namespace_the_turn_lacks_is_refused(self):
        interp = InProcessCodeExecutor(
            config=_data_science_config(), sdk_namespaces={"data": SimpleNamespace()}
        )
        result = interp.execute("import ml")
        assert result.success is False
        assert "Import of 'ml' is not allowed" in result.output

    def test_submodule_import_works(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute(
            "from collections import Counter\nprint(Counter([1,1,2,3]).most_common(1))"
        )
        assert result.success
        assert "(1, 2)" in result.output

    def test_sklearn_submodule_import_works(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute(
            "from sklearn.linear_model import LogisticRegression\n"
            "print(type(LogisticRegression()).__name__)"
        )
        assert "LogisticRegression" in result.output


class TestDottedImportsBindWhatPythonBinds:
    def test_an_aliased_dotted_import_binds_the_submodule(self):
        interp = InProcessCodeExecutor(config=SandboxConfig.for_data_science())
        result = interp.execute(
            "import shapely.geometry as g\nprint(g.Point(1, 2).wkt)"
        )
        assert result.success, result.output
        assert "POINT (1 2)" in result.output

    def test_a_plain_dotted_import_keeps_the_top_name_the_package(self):
        interp = InProcessCodeExecutor(config=SandboxConfig.for_data_science())
        result = interp.execute(
            "import shapely.geometry\n"
            "print(shapely.__name__, shapely.geometry.__name__)"
        )
        assert result.success, result.output
        assert "shapely shapely.geometry" in result.output

    def test_a_dotted_import_does_not_replace_an_earlier_binding(self):
        interp = InProcessCodeExecutor(config=_data_science_config())
        result = interp.execute(
            "import collections\nimport collections.abc\n"
            "print(collections.Counter('aab').most_common(1))"
        )
        assert result.success, result.output
        assert "[('a', 2)]" in result.output


class TestSDKNamespaceIntegration:
    def test_sdk_namespaces_available(self):
        mock_ns = MagicMock()
        mock_ns.datasets.return_value = {"items": [{"id": "ds-1"}]}

        interp = InProcessCodeExecutor(
            config=_data_science_config(), sdk_namespaces={"workspace": mock_ns}
        )
        result = interp.execute("result = workspace.datasets(); print(result)")
        assert "ds-1" in result.output
        mock_ns.datasets.assert_called_once()

    def test_sdk_and_pandas_work_together(self):
        mock_ns = MagicMock()
        mock_ns.schema.return_value = {
            "columns": [
                {"name": "grid_code", "type": "BIGINT"},
                {"name": "mag", "type": "DOUBLE"},
            ]
        }

        interp = InProcessCodeExecutor(
            config=_data_science_config(), sdk_namespaces={"workspace": mock_ns}
        )
        result = interp.execute(
            "schema = workspace.schema('ds-1')\n"
            "cols = [c['name'] for c in schema['columns']]\n"
            "print(f'Columns: {cols}')"
        )
        assert "grid_code" in result.output


class TestOutputTruncation:
    def test_large_output_truncated(self):
        config = _data_science_config()
        config.max_output_size = 100
        interp = InProcessCodeExecutor(config=config)
        result = interp.execute("print('x' * 500)")
        assert len(result.output) <= 200
        assert "truncated" in result.output

    def test_truncation_keeps_the_last_print(self):
        config = _data_science_config()
        config.max_output_size = 200
        interp = InProcessCodeExecutor(config=config)
        result = interp.execute("print('x' * 2000)\nprint('ANSWER=42')")
        assert result.output.rstrip().endswith("ANSWER=42")


class TestSandboxModuleAllowlist:
    """What may be added to the allowlist, and what must stay off it.

    The import guard screens only the TOP-LEVEL name, so allowing a module also
    allows every attribute reachable from it (`traceback.sys`, `pandas.eval`,
    even `pandas.read_csv(<url>)` over the network). Neither module choice nor
    the removed builtins isolate cell code; the worker pod's NetworkPolicy and
    security context bound what it can do.

    What this class pins is narrower: a NEW module must not hand back a builtin
    the interpreter removes. `open` is the sharp case — any module re-exporting
    it silently undoes that steering.
    """

    # Builtins the interpreter removes on purpose (see `_DENIED_BUILTINS`).
    # A module re-exporting one of these gives it back.
    _REMOVED_BUILTINS = ("open", "eval", "exec", "compile", "input", "breakpoint")

    def test_no_module_added_for_agent_ergonomics_restores_a_removed_builtin(self):
        """The four modules added to unblock the agent, audited individually.

        Scoped to those four rather than the whole list: `pandas.eval` and
        `re.compile` predate this and are a separate (already-shipped) decision,
        so an absolute rule over every module would fail on existing code and
        teach nothing.
        """
        offenders: dict[str, list[str]] = {}
        for name in ("pprint", "itertools", "shapely", "geopandas"):
            module = importlib.import_module(name)
            found = [a for a in self._REMOVED_BUILTINS if hasattr(module, a)]
            if found:
                offenders[name] = found
        assert offenders == {}, (
            f"these hand back a builtin the sandbox removes: {offenders}. The "
            "import guard checks only the top-level name, so the attribute is "
            "reachable from sandbox code."
        )

    def test_io_stays_out_because_io_open_is_builtins_open(self):
        """Regression on a rejected candidate the agent asked for."""
        assert io.open is open  # exactly the builtin the sandbox removes
        names = {spec.name for spec in SandboxConfig.for_data_science().allowed_modules}
        assert "io" not in names

    def test_dataclasses_stays_out_because_it_exposes_sys(self):
        """Rejected candidate: `dataclasses.sys.modules` reaches `os`."""
        assert hasattr(dataclasses, "sys")
        assert "os" in dataclasses.sys.modules
        names = {spec.name for spec in SandboxConfig.for_data_science().allowed_modules}
        assert "dataclasses" not in names

    def test_the_modules_the_agent_reached_for_are_available(self):
        """pprint and the geometry libs, which parse the WKT the tools hand
        back, must be importable."""
        names = {spec.name for spec in SandboxConfig.for_data_science().allowed_modules}
        assert {"pprint", "itertools", "shapely", "geopandas"} <= names

    def test_the_presets_share_one_stdlib_allowlist(self):
        """The shared definition exists so chat and data-science cannot diverge;
        a module added to one preset's stdlib set must appear in both.
        """
        chat = {spec.name for spec in SandboxConfig().allowed_modules}
        science = {
            spec.name for spec in SandboxConfig.for_data_science().allowed_modules
        }

        assert chat <= science
        assert {"pprint", "itertools", "traceback"} <= chat

    def test_shapely_parses_the_wkt_the_tools_return(self):
        interp = InProcessCodeExecutor(config=SandboxConfig.for_data_science())
        result = interp.execute(
            "from shapely import wkt\n"
            "g = wkt.loads('POLYGON ((0 0, 1 0, 1 1, 0 1, 0 0))')\n"
            "print(round(g.area, 2))"
        )
        assert result.success, result.output
        assert "1.0" in result.output

    def test_pprint_is_usable(self):
        interp = InProcessCodeExecutor(config=SandboxConfig.for_data_science())
        result = interp.execute("import pprint; pprint.pprint({'a': 1})")
        assert result.success, result.output
        assert "'a': 1" in result.output


def _named_sdk_calls(text: str) -> list[str]:
    """Dotted calls the text tells the agent to make, e.g. ``data.sources.search``.

    Deliberately does NOT filter to registered namespaces — an unknown root is
    the failure being hunted (a steer naming a retired ``catalog.search``), not a
    reason to skip the path.
    """
    return sorted(set(re.findall(r"\b([a-z_]+(?:\.[a-z_]+)+)\s*\(", text)))


def _resolves_in_the_sdk(path: str) -> bool:
    """True if a dotted path resolves to something callable on a live namespace.

    Walks live instances rather than classes because parts of the surface the
    agent sees (``data.sources``) are instance attributes.
    """
    root, *rest = path.split(".")
    if root not in NAMESPACE_REGISTRY:
        return False
    target: object = build_scoped_namespaces([root], MagicMock())[root]
    for attribute in rest:
        target = getattr(target, attribute, None)
        if target is None:
            return False
    return callable(target)


class TestBlockedHttpImportsNameTheAlternative:
    """A refused HTTP import must name the tool that does work.

    Fetching a URL is a legitimate need, but nothing in a bare refusal points at
    the registered fetch tool. Same shape as the existing inspect/importlib
    steer: refuse, but say what to do instead.
    """

    @pytest.mark.parametrize("module", sorted(_NETWORK_MODULES))
    def test_the_refusal_points_at_the_fetch_tool(self, module):
        interp = InProcessCodeExecutor(config=_data_science_config())

        result = interp.execute(f"import {module}")

        assert result.success is False
        assert "not allowed" in result.output
        assert "data.sources" in result.output
        assert "tools.call" in result.output

    def test_every_verb_the_steer_names_actually_exists(self):
        """A steer naming a retired verb is a worse dead-end than a bare refusal,
        and a substring assertion cannot catch that — so resolve every call the
        refusal names against the live SDK.
        """
        interp = InProcessCodeExecutor(config=_data_science_config())
        refusal = interp.execute("import requests").output

        named = _named_sdk_calls(refusal)
        assert named, "the steer must name at least one usable call"
        for path in named:
            assert _resolves_in_the_sdk(path), (
                f"the refusal tells the agent to call {path}(), which does not "
                "exist in the SDK"
            )

    def test_an_unrelated_blocked_import_keeps_the_plain_refusal(self):
        """The steer is targeted; it must not swallow every other refusal."""
        interp = InProcessCodeExecutor(config=_data_science_config())

        result = interp.execute("import subprocess")

        assert result.success is False
        assert "data.sources" not in result.output

    def test_an_allowed_import_is_unaffected(self):
        interp = InProcessCodeExecutor(config=_data_science_config())

        result = interp.execute("import json; print(json.dumps({'ok': 1}))")

        assert result.success, result.output


class TestBatchingIsSafe:
    """A mid-cell failure must not lose the work that already succeeded.

    This is the load-bearing fact behind batching. If step 3 of 5 destroyed
    steps 1-2, then one-SDK-call-per-cell would be the CORRECT strategy and no
    amount of prompt guidance should change it. The guarantee is what makes the
    advice honest, so it is pinned here.
    """

    def test_output_before_a_failure_is_returned(self):
        interp = InProcessCodeExecutor(config=_data_science_config())

        result = interp.execute(
            "print('fetched a')\nprint('fetched b')\nraise ValueError('c broke')"
        )

        assert result.success is False
        assert "fetched a" in result.output
        assert "fetched b" in result.output
        assert "c broke" in result.output

    def test_variables_assigned_before_a_failure_stay_bound(self):
        interp = InProcessCodeExecutor(config=_data_science_config())

        interp.execute(
            "results = {}\n"
            "for n in ['a', 'b', 'c']:\n"
            "    if n == 'c':\n"
            "        raise ValueError('broken')\n"
            "    results[n] = n.upper()"
        )
        after = interp.execute("print(sorted(results))")

        assert after.success, after.output
        assert "'a'" in after.output and "'b'" in after.output


class TestSerializationDetection:
    """Detect an avoidable round-trip — but do NOT tell the agent in-band.

    The batching decision happens one cell EARLIER, so a note appended to an
    already-paid round-trip carries no move the agent can make when it arrives —
    unlike the repeat-call notice, whose recovery applies immediately. So this
    stays a log line rather than guidance, keeping the pattern observable for a
    structural fix (a batch-shaped verb, where the efficient form is the easy
    one).

    The check is deliberately narrow: a false positive would train the agent to
    ignore the channel.
    """

    def _chk(self, current: str, previous: str) -> bool:
        return _is_independent_sdk_cell(current, previous)

    def test_the_measured_pattern_is_flagged(self):
        """Three sources fetched across three cells that share no data."""
        assert self._chk(
            "highways = data.sources.us_route(location=area)",
            "airports = data.sources.airport(location=area)",
        )

    def test_a_cell_using_the_previous_result_is_not_flagged(self):
        """The legitimate reason to split: this step needs the last one's output."""
        assert not self._chk(
            "top5 = analytics.sql([quakes], 'SELECT * FROM q LIMIT 5')",
            "quakes = data.sources.usgs_seismic_data()",
        )

    def test_local_only_work_is_not_flagged(self):
        """No platform call means no round-trip worth complaining about."""
        assert not self._chk("print(df.head())", "df = data.sources.airport()")

    def test_the_first_cell_of_a_turn_is_not_flagged(self):
        assert not self._chk("airports = data.sources.airport()", "")

    def test_a_previous_cell_that_bound_nothing_is_not_flagged(self):
        """Pure inspection has no results to carry forward."""
        assert not self._chk(
            "airports = data.sources.airport()", "print(dir(data.sources))"
        )

    def test_a_throwaway_underscore_is_not_treated_as_a_result(self):
        """`_ = ...` binds nothing the next cell could meaningfully use, so the
        previous cell counts as having produced no results and the check stays
        quiet rather than nagging about an unavoidable split."""
        assert not self._chk(
            "airports = data.sources.airport()", "_ = data.sources.us_route()"
        )
