"""Tests for SDK scoping registry."""

import inspect
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.analytics import (
    AnalyticsNamespace,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import catalog_full
from fangorn.entmoot.infrastructure.sandbox.sdk.mlops import MLNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.notes import NotesNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
    _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS,
    NAMESPACE_REGISTRY,
    _describe_namespace,
    _extract_description,
    build_scoped_namespaces,
    describe_namespaces,
    describe_scoped_catalog,
)


@pytest.fixture
def invoker() -> MagicMock:
    return MagicMock()


class TestNamespaceRegistry:
    def test_registry_contains_expected_keys(self):
        expected = {
            "alerts",
            "analytics",
            "artifacts",
            "automl",
            "builds",
            "capabilities",
            "data",
            "documents",
            "geo",
            "ml",
            "scripts",
            "spatial",
            "tools",
            "ui",
            "workspace",
        }
        assert set(NAMESPACE_REGISTRY.keys()) == expected

    def test_registry_values_are_types(self):
        for key, cls in NAMESPACE_REGISTRY.items():
            assert isinstance(cls, type), f"Registry[{key!r}] is not a type"


class TestBuildScopedNamespaces:
    def test_builds_requested_subset(self, invoker):
        result = build_scoped_namespaces(["ml", "analytics"], invoker)

        assert set(result.keys()) == {"ml", "analytics"}
        assert isinstance(result["ml"], MLNamespace)
        assert isinstance(result["analytics"], AnalyticsNamespace)

    def test_invoker_passed_to_constructors(self, invoker):
        result = build_scoped_namespaces(["ml"], invoker)

        ns = result["ml"]
        assert ns._invoker is invoker

    def test_alerts_scope_binds_the_injected_script_identity(self, invoker):
        # The alert identity must reach the namespace it closes over — this is
        # the seam that keeps the agent from ever typing a script id.
        result = build_scoped_namespaces(
            ["alerts"],
            invoker,
            alert_script_id="script-9",
            alert_execution_id="exec-9",
        )
        ns = result["alerts"]
        assert ns._script_id == "script-9"
        assert ns._execution_id == "exec-9"

    def test_alerts_scope_defaults_to_no_identity_for_preview(self, invoker):
        # No identity supplied (chat/authoring, or the describe pass) ⇒ the
        # namespace previews declarations instead of persisting them.
        ns = build_scoped_namespaces(["alerts"], invoker)["alerts"]
        assert ns._script_id is None
        assert ns._execution_id is None

    def test_unknown_scope_raises_value_error(self, invoker):
        with pytest.raises(ValueError, match="Unknown SDK namespace 'bogus'"):
            build_scoped_namespaces(["bogus"], invoker)

    def test_a_name_this_registry_no_longer_knows_fails_loudly(self, invoker):
        # A stored scope set is only valid for the SDK version it was authored
        # against. ``reports`` (renamed) and ``catalog`` (removed) are both dead
        # names, and neither is silently translated or dropped — the run refuses
        # up front rather than starting and dying mid-body on a NameError.
        for dead in ("reports", "catalog"):
            with pytest.raises(ValueError, match=f"Unknown SDK namespace '{dead}'"):
                build_scoped_namespaces(["data", dead], invoker)

    def test_unknown_mixed_with_valid_raises(self, invoker):
        with pytest.raises(ValueError, match="Unknown SDK namespace"):
            build_scoped_namespaces(["analytics", "nonexistent"], invoker)

    def test_empty_scopes_returns_empty_dict(self, invoker):
        result = build_scoped_namespaces([], invoker)
        assert result == {}

    def test_all_scopes_instantiate(self, invoker):
        result = build_scoped_namespaces(list(NAMESPACE_REGISTRY.keys()), invoker)

        assert len(result) == len(NAMESPACE_REGISTRY)
        for key in NAMESPACE_REGISTRY:
            assert key in result


class TestDescribeNamespaces:
    """Snapshot tests for describe_namespaces introspection output.

    Guards against silent regressions — e.g., a decorator wrapping a
    signature, a forward-ref annotation producing repr noise, or a
    missing docstring causing a blank description line.
    """

    def test_every_public_method_appears(self, invoker):
        namespaces = build_scoped_namespaces(list(NAMESPACE_REGISTRY.keys()), invoker)
        output = describe_namespaces(namespaces)

        # Spot-check key methods from each namespace
        assert "ml.train(" in output
        assert "ml.deploy(" in output
        assert "ml.register_endpoint(" in output
        assert "analytics.sql(" in output
        assert "analytics.summarize(" in output
        assert "data.query(" in output
        assert "geo.geocode(" in output
        assert "workspace.datasets(" in output
        assert "workspace.schema(" in output
        assert "tools.call(" in output
        assert "ui.show(" in output
        assert "ui.open_dataset(" in output
        # Stringized annotations must be unquoted for readability — no
        # ``dataset: "'str | ...'"`` repr noise leaking into the catalogue.
        assert "\"'" not in output

    def test_signatures_include_keyword_only_marker(self, invoker):
        namespaces = build_scoped_namespaces(["ml"], invoker)
        output = describe_namespaces(namespaces)

        # ml.train has keyword-only params after code
        train_line = next(
            l for l in output.splitlines() if l.strip().startswith("ml.train(")
        )
        assert ", *," in train_line

    def test_descriptions_are_present(self, invoker):
        namespaces = build_scoped_namespaces(["ml", "analytics"], invoker)
        output = describe_namespaces(namespaces)

        # Each method's one-line doc rides as a trailing/lead code comment
        # (#619 renders the reference as Python, not a → signature list).
        assert "# Submit model training as a Kubernetes Job" in output
        assert "# Deploy a predictor as a KServe endpoint." in output
        assert "# Run SQL across datasets and get the RESULT ROWS back" in output

    def test_rendered_as_python_code_block_not_tool_catalogue(self, invoker):
        """#619: the reference must READ as Python — a framing header comment
        that names it as in-scope code (not a tool), and method lines that are
        callable code with ``#`` doc comments — because a catalogue-shaped list
        drove workers to import the namespaces or call them as top-level tools."""
        namespaces = build_scoped_namespaces(["ml"], invoker)
        output = describe_namespaces(namespaces)

        assert (
            "# ml — SDK object already in scope; call inside execute_python "
            "(do not import, not a tool):"
        ) in output
        # Method line is code with an inline doc comment, not "name → doc".
        train_line = next(
            l for l in output.splitlines() if l.strip().startswith("ml.train(")
        )
        assert "   # " in train_line
        assert "→" not in output

    def test_multiline_descriptions_preserved(self, invoker):
        namespaces = build_scoped_namespaces(["ml"], invoker)
        output = describe_namespaces(namespaces)

        # ml.train has the MUST requirements in description
        assert "The training script MUST:" in output
        assert "FANGORN_EXPERIMENT_NAME" in output

    def test_scoped_output_omits_unrequested_namespaces(self, invoker):
        namespaces = build_scoped_namespaces(["analytics", "workspace"], invoker)
        output = describe_namespaces(namespaces)

        assert "analytics.sql(" in output
        assert "workspace.datasets(" in output
        assert "ml.train(" not in output
        assert "geo.geocode(" not in output

    def test_empty_namespaces_returns_empty_string(self):
        assert describe_namespaces({}) == ""

    def test_non_namespace_entries_are_skipped(self):
        """A plain callable injected alongside namespaces (e.g. help) must NOT
        be described — describing a bare function emits a bogus 'Call self as a
        function' line that leaks into the always-on catalogue."""
        ns = build_scoped_namespaces(["data"], MagicMock())
        ns["help"] = lambda *a, **k: None  # not a SandboxNamespace
        out = describe_namespaces(ns)
        assert "data.query(" in out
        assert "help(" not in out
        assert "Call self" not in out

    def test_nested_sources_discovery_methods_render(self, invoker):
        """``data.sources`` is a nested introspectable namespace; its discovery
        methods (``search``/``groups``) MUST appear in the static reference.

        Without this the only *rendered* generic reach is ``tools.call``, so
        agents fall back to spamming it: the search affordance exists but is
        invisible in the one place the agent reads its capabilities."""
        namespaces = build_scoped_namespaces(["data"], invoker)
        output = describe_namespaces(namespaces)
        assert "data.sources.search(" in output
        assert "data.sources.groups(" in output

    def test_nested_namespace_render_never_enumerates(self):
        """Rendering nested namespace methods must introspect the CLASS, never
        the live instance — ``dir()``/enumeration on a live ``SourcesNamespace``
        bridges to the gateway and self-deadlocks on the loop thread. A raising
        ``list_sources`` proves the render path never touches enumeration."""
        inv = MagicMock()
        inv.list_sources.side_effect = AssertionError("enumeration would deadlock")
        data_ns = build_scoped_namespaces(["data"], inv)["data"]
        out = _describe_namespace("data", data_ns)
        assert "data.sources.search(" in out
        assert not inv.list_sources.called


class TestDescribeScopedCatalog:
    """The scope-keyed, cached SDK reference the agent prompts render from.

    Equivalent to ``describe_namespaces`` over live namespaces of the same
    scopes (modulo section order), but built from a bare invoker-less catalogue
    so it never enumerates and is safe on the event-loop thread.
    """

    def test_matches_live_describe_modulo_order(self, invoker):
        """The scoped catalogue must carry the SAME per-namespace sections as
        rendering the live namespaces — no method or doc lost, only order may
        differ (the catalogue sorts scopes; the live path preserves spec order).
        This equivalence is what makes the catalogue a safe substitute for the
        live path."""
        scopes = ["ml", "analytics", "data", "workspace", "notes"]
        live = build_scoped_namespaces(
            [s for s in scopes if s != "notes"],
            invoker,
        )
        live["notes"] = NotesNamespace(MagicMock(), "ml-trainer")

        live_sections = set(describe_namespaces(live).split("\n\n"))
        scoped_sections = set(describe_scoped_catalog(frozenset(scopes)).split("\n\n"))
        assert scoped_sections == live_sections

    def test_includes_notes_scope(self):
        """A chat lead and its spawned workers share the ``notes`` scope; the
        catalogue must render notes.* even though notes isn't in
        NAMESPACE_REGISTRY (it needs a runtime board). Description only reads
        signatures, so a board-less NotesNamespace renders fine — omitting it
        would silently drop the notes reference from the prompt."""
        out = describe_scoped_catalog(frozenset(["workspace", "notes"]))
        assert "# notes " in out
        assert "notes.write(" in out
        assert "notes.read(" in out

    def test_no_registry_scopes_and_no_notes_is_empty(self):
        assert describe_scoped_catalog(frozenset(["nonsense"])) == ""

    def test_cached_per_scope_set(self):
        """Same scope set returns the identical cached object (the inspect pass
        runs once per scope set, not once per agent)."""
        a = describe_scoped_catalog(frozenset(["ml", "workspace"]))
        b = describe_scoped_catalog(frozenset(["workspace", "ml"]))
        assert a is b


class TestCatalogDescriptionBudget:
    """The always-on catalogue must not carry full docstrings.

    It rides in the system prompt on EVERY model call, so a full docstring per
    method is re-sent on every call of a long turn — the dominant cost of a long
    turn. The budget stops on PARAGRAPH boundaries: a description cut mid-sentence
    is worse than a short one, because the agent acts on a half-stated rule.
    """

    def _describe(self, doc: str) -> str:
        def fn() -> None:
            pass

        fn.__doc__ = doc
        return _extract_description(fn, _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS)

    def test_the_summary_paragraph_is_always_kept_whole(self):
        """It is the one line that lets the agent pick the right verb."""
        summary = "Do the thing that matters. " * 30  # far over the budget
        kept = self._describe(summary + "\n\nExtra detail.")

        assert kept.startswith("Do the thing that matters.")
        assert "Extra detail." not in kept

    def test_a_short_docstring_survives_intact(self):
        doc = "Run SQL and get rows back.\n\nOne call, no read-back."
        kept = self._describe(doc)

        assert "One call, no read-back." in kept

    def test_truncation_lands_on_a_paragraph_boundary(self):
        """Never mid-sentence — a half-stated rule is worse than none."""
        doc = (
            "Summary line.\n\n"
            + ("Second paragraph text. " * 12)
            + "\n\n"
            + ("Third paragraph that must be dropped. " * 12)
        )
        kept = self._describe(doc)

        assert "Third paragraph" not in kept
        assert kept.rstrip().endswith(".")

    def test_args_and_below_are_still_excluded(self):
        doc = "Summary.\n\nDetail.\n\nArgs:\n    x: a thing\n\nReturns:\n    None"
        kept = self._describe(doc)

        assert "Args:" not in kept
        assert "a thing" not in kept

    def test_no_docstring_yields_nothing(self):
        assert self._describe("") == ""

    def test_the_real_catalogue_keeps_its_load_bearing_phrases(self):
        """Guard two load-bearing rules against future edits that would shrink
        the budget further."""
        text = describe_scoped_catalog(frozenset({"analytics", "workspace"}))

        # analytics.sql returns rows in ONE call (no separate read-back step).
        assert "ONE call" in text
        # workspace.save persists to s3:// — training Jobs cannot read /mnt.
        assert "s3://" in text

    def test_the_real_catalogue_is_materially_smaller_than_full_docstrings(self):
        """A real, long verb docstring must actually be cut to the budget —
        not merely shortened by stripping blank lines.
        """
        full = inspect.getdoc(AnalyticsNamespace.sql) or ""
        before_args = full.split("Args:")[0]
        budgeted = _extract_description(
            AnalyticsNamespace.sql, _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS
        )

        assert len(before_args) > _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS, (
            "fixture no longer exercises the budget: this docstring now fits"
        )
        assert len(budgeted) <= _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS
        assert budgeted != before_args

    def test_paragraph_breaks_survive_the_budget(self):
        """Structure is load-bearing for a multi-part description, and a substring
        assertion cannot see it — so pin the blank line itself.
        """

        def verb() -> None:
            pass

        verb.__doc__ = "Summary line.\n\nSecond paragraph.\n\nThird paragraph."

        rendered = _extract_description(verb, _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS)

        assert rendered == "Summary line.\n\nSecond paragraph.\n\nThird paragraph."

    def test_paragraph_breaks_survive_the_full_opt_out(self):
        """The opt-out path carries the contracts, so it needs structure most."""

        @catalog_full
        def verb() -> None:
            pass

        verb.__doc__ = "Summary.\n\nMUST do this.\n\nMUST do that."

        assert (
            _extract_description(verb, _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS)
            == "Summary.\n\nMUST do this.\n\nMUST do that."
        )

    def test_a_contract_docstring_opts_out_of_the_budget(self):
        """Some descriptions are requirements, not guidance.

        ``ml.train`` states four things a training script MUST do (the FANGORN_*
        env vars to read, the experiment to set); a script omitting any of them
        fails. SEADS shares this catalogue builder, so truncating them would
        break model authoring — hence an explicit opt-out rather than tuning the
        budget until nothing anywhere is affected. The opt-out is the
        :func:`catalog_full` marker attribute, so no opt-out text reaches the
        agent through the catalogue or ``help()``.
        """
        doc = (
            "Summary.\n\n"
            + "Requirement paragraph. " * 40
            + "\n\nMore requirements here."
        )

        def budgeted() -> None:
            pass

        budgeted.__doc__ = doc

        @catalog_full
        def whole() -> None:
            pass

        whole.__doc__ = doc

        # Without the marker the tail is dropped; with it the whole doc survives.
        assert "More requirements here." not in _extract_description(
            budgeted, _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS
        )
        assert "More requirements here." in _extract_description(
            whole, _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS
        )

    def test_ml_train_keeps_its_requirements(self):
        text = describe_scoped_catalog(frozenset({"ml"}))

        assert "The training script MUST:" in text
        assert "FANGORN_EXPERIMENT_NAME" in text
