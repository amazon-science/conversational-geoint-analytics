"""Tests for the chat AgentSkills plugin assembly (skills_util).

The mechanism tests run over the built-in skills Entmoot ships, so
the generated SDK reference is checked against the real playbooks; the content
those playbooks must carry is tested in ``tests/skills``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from strands import Agent

from fangorn.entmoot.application.executors.chat.roles import (
    MODEL_BUILDER,
    ROLE_ONLY_SCOPES,
)
from fangorn.entmoot.application.executors.chat.skills_util import (
    build_chat_skills_plugin,
    offered_skills,
    skill_scoped_namespaces,
)
from fangorn.entmoot.application.skills import (
    parse_skill_document,
    shipped_skill_documents,
)
from fangorn.entmoot.domain.models.skill import Skill, SkillOrigin
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import ALL_SCOPES, MLOPS_SCOPES

SHIPPED = tuple(
    parse_skill_document(document) for document in shipped_skill_documents()
)


def _probe(
    name: str,
    *scopes: str,
    lead_only: bool = False,
    origin: SkillOrigin = SkillOrigin.BUILTIN,
    is_modified: bool = False,
) -> Skill:
    now = datetime(2026, 10, 26, tzinfo=UTC)
    return Skill(
        name=name,
        description=f"{name} description",
        instructions=f"{name} instructions",
        sdk_scopes=list(scopes),
        lead_only=lead_only,
        origin=origin,
        is_modified=is_modified,
        revision=1,
        created_at=now,
        updated_at=now,
    )


def _offered(plugin) -> set[str]:
    return {s.name for s in plugin.get_available_skills()} if plugin else set()


def _instructions(name: str, scopes=ALL_SCOPES) -> str:
    plugin = build_chat_skills_plugin(SHIPPED, scopes)
    return next(s for s in plugin.get_available_skills() if s.name == name).instructions


class TestShippedWiring:
    def test_every_named_scope_is_a_real_sdk_namespace(self):
        """A typo'd scope is silent: the skill is simply never offered."""
        named = {scope for skill in SHIPPED for scope in skill.sdk_scopes}
        assert named <= ALL_SCOPES, (
            f"a built-in skill names sdk-scopes the sandbox cannot build: "
            f"{sorted(named - ALL_SCOPES)}"
        )

    def test_every_shipped_skill_is_offered_with_all_scopes(self):
        """The guard that keeps the per-skill tests below from skipping one."""
        offered = _offered(build_chat_skills_plugin(SHIPPED, ALL_SCOPES))
        assert offered == {s.name for s in SHIPPED}

    def test_the_mlops_scopes_are_exactly_the_model_skills(self):
        """With the ML plane off its scopes are withheld, and that alone must
        drop the two model skills — no other skill may depend on them."""
        without_ml = ALL_SCOPES - MLOPS_SCOPES
        assert _offered(build_chat_skills_plugin(SHIPPED, without_ml)) == {
            s.name for s in SHIPPED
        } - {"automl", "model-building"}

    def test_only_the_model_builder_is_offered_model_building(self):
        """The playbook ends in automl.submit, which only the role holds."""
        lead = build_chat_skills_plugin(SHIPPED, ALL_SCOPES - ROLE_ONLY_SCOPES)
        builder = build_chat_skills_plugin(
            SHIPPED, set(MODEL_BUILDER.scopes), for_worker=True
        )

        assert "model-building" not in _offered(lead)
        assert "model-building" in _offered(builder)
        # And the lead's playbook goes the other way: the builder is never
        # handed the instructions to brief itself.
        assert "automl" in _offered(lead)
        assert "automl" not in _offered(builder)


class TestOffering:
    def test_drops_a_skill_whose_scope_is_unavailable(self):
        skills = [_probe("a", "spatial"), _probe("b", "scripts")]
        assert [s.name for s in offered_skills(skills, {"scripts"})] == ["b"]

    def test_drops_a_skill_naming_a_scope_that_does_not_exist(self):
        """Stored scopes are opaque to Xylem, so a typo arrives here."""
        assert offered_skills([_probe("a", "spatail")], ALL_SCOPES) == []

    def test_a_skill_with_no_scopes_is_always_offered(self):
        assert [s.name for s in offered_skills([_probe("a")], set())] == ["a"]

    def test_workers_are_not_offered_lead_only_skills(self):
        skills = [_probe("lead", "ml", lead_only=True), _probe("any", "ml")]
        assert [s.name for s in offered_skills(skills, {"ml"}, for_worker=True)] == [
            "any"
        ]

    def test_no_offered_skills_means_no_plugin(self):
        assert build_chat_skills_plugin([_probe("a", "ml")], set()) is None


class TestScopedNamespaces:
    def test_withholds_only_scopes_an_offered_skill_carries(self):
        """A scope is never withheld with no playbook left to carry it."""
        skills = [_probe("a", "ml", "notes"), _probe("b", "spatial")]
        assert skill_scoped_namespaces(skills, {"ml", "spatial"}) == {"spatial"}

    def test_a_worker_keeps_a_lead_only_skills_scopes(self):
        skills = [_probe("automl", "ml", lead_only=True)]
        assert skill_scoped_namespaces(skills, {"ml"}) == {"ml"}
        assert skill_scoped_namespaces(skills, {"ml"}, for_worker=True) == set()

    def test_a_custom_skill_never_withholds_a_scope(self):
        """An admin's skill naming a core scope must not pull it from the catalogue."""
        skills = [_probe("rtx", "spatial", origin=SkillOrigin.CUSTOM)]
        assert skill_scoped_namespaces(skills, {"spatial"}) == set()

    def test_an_edited_builtin_never_withholds_a_scope(self):
        skills = [_probe("spatial-analytics", "spatial", "data", is_modified=True)]
        assert skill_scoped_namespaces(skills, {"spatial", "data"}) == set()


class TestSkillsPlugin:
    def test_progressive_disclosure_metadata_only(self):
        """Injected prompt XML carries name+description, NOT full instructions."""
        xml = build_chat_skills_plugin(SHIPPED, ALL_SCOPES)._generate_skills_xml()
        assert "<name>spatial-analytics</name>" in xml
        assert "build_kde" not in xml

    def test_records_are_not_mutated_by_the_sdk_reference(self):
        """The reference is appended to the plugin's copy, so building twice
        never doubles it and a shared snapshot stays as Xylem served it."""
        before = [s.instructions for s in SHIPPED]
        build_chat_skills_plugin(SHIPPED, ALL_SCOPES)
        assert _instructions("spatial-analytics").count("## SDK reference") == 1
        assert [s.instructions for s in SHIPPED] == before

    def test_scope_bound_skill_carries_live_sdk_reference(self):
        """Activating spatial-analytics yields the playbook + live spatial.* API."""
        spatial = _instructions("spatial-analytics")
        assert "## SDK reference — `spatial.*`" in spatial
        assert "spatial.build_kde" in spatial
        assert "spatial.find_hotspots" in spatial

    def test_script_authoring_carries_live_scripts_reference(self):
        """The scripts.* signatures are generated, never hand-copied, so the
        skill and the current SDK can't drift apart."""
        scripts = _instructions("script-authoring")
        assert "## SDK reference — `scripts.*`" in scripts
        for verb in ("scripts.write", "scripts.invoke", "scripts.schedule"):
            assert verb in scripts

    def test_the_lead_playbook_carries_the_live_builds_reference(self):
        """The lead follows a build with builds.*, generated from the namespace
        so the playbook and the verbs cannot drift. It carries no submit."""
        automl = _instructions("automl")
        assert "## SDK reference — `builds.*`" in automl
        assert "builds.status" in automl
        assert "builds.cancel" in automl
        assert "submit" not in automl.split("## SDK reference", 1)[1]

    def test_the_model_building_playbook_carries_the_live_automl_reference(self):
        """The model-builder submits with automl.*, generated the same way."""
        building = _instructions("model-building")
        assert "## SDK reference — `automl.*`" in building
        assert "automl.submit" in building

    @pytest.mark.parametrize(
        ("skill", "missing"), [("automl", "builds"), ("model-building", "automl")]
    )
    def test_a_model_skill_is_dropped_when_its_scope_is_unavailable(
        self, skill: str, missing: str
    ):
        offered = _offered(build_chat_skills_plugin(SHIPPED, ALL_SCOPES - {missing}))
        assert skill not in offered
        assert "script-authoring" in offered


class TestRefusalWireFormat:
    """Pin the shape the UI keys on to distinguish a refusal from a playbook.

    The UI cannot see ``toolResult.status`` — the event stream flattens a tool
    result to its text — so it tells "no such skill" apart from a loaded
    playbook by matching the plugin's refusal template. That template belongs to
    vendored upstream code, meaning an upstream rewording would silently make
    every refusal render as a successful load, with a fully green UI suite.
    This is the test that fails instead.

    The pattern is anchored, which is what frees a playbook to *discuss* skills:
    it has to open like a refusal to be taken for one, not merely mention the
    words. So this pins the whole template, not a substring of it — a reworded
    prefix has to fail here.

    Keep in lockstep with ``SKILL_REJECTION`` in
    ``packages/ui/app/components/chat/event-renderers/tool-activity-event-renderer.tsx``.
    """

    # Transcribed from the UI's SKILL_REJECTION. The renderer trims the result
    # before matching, so these tests do too.
    UI_REFUSAL_PATTERN = re.compile(r"^Skill '.*' not found\. Available skills:")

    @pytest.mark.asyncio
    async def test_unknown_skill_refusal_matches_the_ui_pattern(self):
        """An unknown name is refused with text the UI recognises."""
        plugin = build_chat_skills_plugin(SHIPPED, ALL_SCOPES)
        agent = Agent(tools=[], plugins=[plugin], callback_handler=None)
        result = await plugin.skills(
            skill_name="no-such-skill",
            tool_context=SimpleNamespace(agent=agent),
        )
        assert self.UI_REFUSAL_PATTERN.match(result.strip()), (
            "the refusal no longer matches the pattern the UI keys on — a "
            "refused activation would render as 'Loaded ... skill'. Update "
            f"SKILL_REJECTION in the renderer to match: {result[:200]!r}"
        )

    # The UI's second discriminator: after ruling out a refusal it treats a
    # result opening with one of these as a framework error (bad args, an
    # exception), because the stream drops the status field that marked it.
    UI_ERROR_PREFIXES = ("error", "exception", "traceback")

    @pytest.mark.asyncio
    async def test_the_other_refusal_opens_like_an_error(self):
        """An absent ``skill_name`` is refused as an error, not as prose.

        The UI does not special-case this template; it relies on the refusal
        opening with "Error:" so the generic error path catches it. Reworded to
        open with anything else, it would render as a successful load.
        """
        plugin = build_chat_skills_plugin(SHIPPED, ALL_SCOPES)
        agent = Agent(tools=[], plugins=[plugin], callback_handler=None)
        result = await plugin.skills(
            skill_name="",
            tool_context=SimpleNamespace(agent=agent),
        )
        assert result.lstrip().lower().startswith(self.UI_ERROR_PREFIXES), (
            "the missing-argument refusal no longer opens like an error, so the "
            f"UI would render it as a loaded skill: {result[:200]!r}"
        )

    @pytest.mark.asyncio
    async def test_no_playbook_opens_like_a_refusal(self):
        """The other half of the contract: no playbook may look like a refusal.

        The whole residual constraint, now the pattern is anchored: a playbook
        may say "Available skills:" wherever it likes, it just cannot *open*
        with the refusal template.
        """
        plugin = build_chat_skills_plugin(SHIPPED, ALL_SCOPES)
        agent = Agent(tools=[], plugins=[plugin], callback_handler=None)
        for skill in plugin.get_available_skills():
            result = await plugin.skills(
                skill_name=skill.name,
                tool_context=SimpleNamespace(agent=agent),
            )
            assert not self.UI_REFUSAL_PATTERN.match(result.strip()), (
                f"{skill.name}'s playbook opens like the plugin's refusal, so "
                "activating it renders as a failed activation"
            )

    @pytest.mark.asyncio
    async def test_no_playbook_opens_like_a_framework_error(self):
        """No playbook may open with the prose the UI reads as a hard failure.

        The UI has to key on this because the stream flattens a tool result to
        its text and discards the status that distinguished an error. That is a
        deliberate trade — catching real failures matters more than a playbook
        whose first word happens to be "Error" — and it is only safe while the
        playbooks we author keep their side of it. This is that side.
        """
        plugin = build_chat_skills_plugin(SHIPPED, ALL_SCOPES)
        agent = Agent(tools=[], plugins=[plugin], callback_handler=None)
        for skill in plugin.get_available_skills():
            result = await plugin.skills(
                skill_name=skill.name,
                tool_context=SimpleNamespace(agent=agent),
            )
            opening = result.lstrip().lower()
            for prefix in self.UI_ERROR_PREFIXES:
                assert not opening.startswith(prefix), (
                    f"{skill.name}'s playbook opens with {prefix!r}, which the "
                    "UI reads as a failed activation — it would render red as "
                    "plain text instead of as the playbook"
                )


class TestAlwaysOnScopes:
    """``ui`` gates a skill but keeps its catalogue in the always-on prompt."""

    def test_a_skill_naming_ui_does_not_withhold_the_ui_catalogue(self):
        skills = [_probe("viewer", "ui"), _probe("spatial", "spatial")]
        assert skill_scoped_namespaces(skills, {"ui", "spatial"}) == {"spatial"}

    def test_the_skill_is_still_gated_on_ui(self):
        skills = [_probe("viewer", "ui")]
        assert offered_skills(skills, {"workspace"}) == []
        assert [s.name for s in offered_skills(skills, {"ui"})] == ["viewer"]

    def test_the_ui_signatures_are_not_appended_to_the_playbook(self):
        """They are already in the prompt; appending would only duplicate them."""
        assert "## SDK reference — `ui.*`" not in _instructions("document-viewing")


class _FakeWorkspace:
    """Stands in for ``workspace`` when a skill's setup block is exec'd."""

    def find(self, *_args, **_kwargs):
        return [SimpleNamespace(table_name="chunks")]


def _layout_setup(instructions: str, namespace: dict) -> tuple[str, str, str]:
    """Exec the skill's own block that defines ``LAYOUT``; return (LAYOUT, cols, t).

    ``namespace`` supplies the handles the block reads (``workspace``,
    ``chunks``, ...), as the sandbox would.
    """
    import textwrap

    setup = next(
        textwrap.dedent(b)
        for b in re.findall(r"```python\n(.*?)```", instructions, re.DOTALL)
        if "LAYOUT = " in b
    )
    exec(setup, namespace)  # noqa: S102 - the skill's own setup block
    return namespace["LAYOUT"], namespace["cols"], namespace["t"]


def _assert_layout_filter_semantics(layout: str, cols: str, t: str) -> None:
    """Run a skill's ``LAYOUT`` filter on DuckDB and check what it promises.

    This is the SQL the agent copies, so it has to execute and must do what the
    prose says: drop only the ``LAYOUT_TABLE`` twin of a ``TABLE`` and never
    return ``LINE``/``WORD`` fragments.
    """
    import duckdb
    import pandas as pd

    def row(block_id, block_type, text, page=1):
        return dict(block_id=block_id, block_type=block_type, text=text, page=page)

    chunks = pd.DataFrame([
        row("para", "LAYOUT_TEXT", "Sentinel 40199 in a paragraph"),
        row("tbl", "TABLE", "units | 40199"),
        row("ltbl", "LAYOUT_TABLE", "units | 40199"),  # duplicate of tbl
        row("ltbl-solo", "LAYOUT_TABLE", "lonely | 40199"),  # no TABLE twin
        row("ltbl-other-page", "LAYOUT_TABLE", "units | 40199", page=2),
        row("kv", "KEY_VALUE_SET", "unrelated: value"),
        row("table-other", "TABLE", "unrelated table"),
        row("line", "LINE", "Sentinel 40199"),
        row("word", "WORD", "40199"),
    ])
    con = duckdb.connect()
    con.register(t, chunks)

    def ids(where):
        sql = f"SELECT {cols} FROM {t} AS b WHERE {where}"
        return sorted(con.execute(sql).df()["block_id"])

    # The duplicate LAYOUT_TABLE is dropped, the TABLE and the paragraph stay, a
    # LAYOUT_TABLE with no TABLE twin on its page is kept, and LINE/WORD
    # fragments never appear.
    assert ids(f"{layout} AND b.text ILIKE '%40199%'") == [
        "ltbl-other-page",
        "ltbl-solo",
        "para",
        "tbl",
    ]
    # Because the filter is one parenthesized unit, the text condition applies
    # to the TABLE and KEY_VALUE_SET rows too.
    assert "kv" not in ids(f"{layout} AND b.text ILIKE '%40199%'")
    assert "table-other" not in ids(f"{layout} AND b.text ILIKE '%40199%'")


class TestDocumentViewingSkill:
    """``document-viewing`` steers the agent to the real PDF viewer, not an SVG.

    An agent asked to "show where this came from" drew an SVG of the page, which
    is useless for a document. The playbook must send it to ``ui.open_document``
    (the same viewer as the explorer's Open Artifact), pass handles and block
    ids rather than coordinates, and say plainly not to draw the page.
    """

    @pytest.fixture
    def instructions(self):
        return _instructions("document-viewing")

    def test_is_gated_on_the_ui_scope(self):
        skill = next(s for s in SHIPPED if s.name == "document-viewing")
        assert skill.sdk_scopes == ["ui"]
        assert not skill.lead_only
        assert "document-viewing" in _offered(build_chat_skills_plugin(SHIPPED, {"ui"}))
        assert "document-viewing" not in _offered(
            build_chat_skills_plugin(SHIPPED, {"workspace"})
        )

    def test_points_at_the_viewer_verb(self, instructions):
        assert "ui.open_document(" in instructions
        assert "block_ids" in instructions
        assert "block_id" in instructions

    def test_forbids_drawing_the_page(self, instructions):
        text = instructions.lower()
        assert "do not draw it yourself" in text
        assert "svg" in text
        assert "coordinates" in text

    def test_prefers_layout_elements_over_lines_and_words(self, instructions):
        """Lines and words are fragments of a layout block; outlining them buries
        the answer under tiny overlapping boxes."""
        assert "Prefer layout elements over lines and words" in instructions
        for block_type in ("LAYOUT_TEXT", "LAYOUT_TABLE", "TABLE", "KEY_VALUE_SET"):
            assert block_type in instructions
        assert "LIKE 'LAYOUT_%'" in instructions
        assert "never mix a layout block with the lines or words" in instructions

    def test_ships_runnable_layout_query_examples(self, instructions):
        """The examples are code the agent will copy: they must be valid Python."""
        import ast
        import textwrap

        blocks = re.findall(r"```python\n(.*?)```", instructions, re.DOTALL)
        assert len([b for b in blocks if "analytics.sql" in b]) >= 5
        for code in blocks:
            ast.parse(textwrap.dedent(code))
        assert "LAYOUT = " in instructions
        assert "block_type = 'LINE'" in instructions
        assert "pick one level per call" in instructions

    def test_every_example_that_opens_the_document_checks_for_no_rows_first(
        self, instructions
    ):
        """An empty ``block_ids`` is accepted by the SDK, so the agent would open
        the document with nothing outlined and then describe boxes that are not
        there. Agents copy the examples as written, so each one must guard."""
        import re

        blocks = re.findall(r"```python\n(.*?)```", instructions, re.DOTALL)
        # The one-line signature in the introduction is not an example to copy.
        opening = [
            b for b in blocks if "ui.open_document(" in b and "analytics.sql" in b
        ]

        assert len(opening) >= 5
        for code in opening:
            assert "rows.empty" in code, code
            assert "else:" in code, code
            # The open call is in the else branch, never before the check.
            assert code.index("rows.empty") < code.index("ui.open_document(")
        assert "Never call `ui.open_document` with no rows" in instructions

    def test_the_layout_filter_is_parenthesized_wherever_it_is_shown(
        self, instructions
    ):
        """Unparenthesized, an appended ``AND text ILIKE`` binds to the last OR
        branch only, so every TABLE and KEY_VALUE_SET row matches regardless."""
        assert "WHERE (block_type LIKE 'LAYOUT_%' OR" in instructions
        assert "WHERE block_type LIKE 'LAYOUT_%' OR" not in instructions

    def test_a_table_is_one_box_not_two(self, instructions):
        """A LAYOUT_TABLE that matches a TABLE takes its text verbatim and both
        rows are kept; selecting both draws two stacked boxes."""
        assert "pass the `TABLE` only" in instructions
        assert "b.block_type = 'TABLE'" in instructions
        # The tables example no longer selects LAYOUT_TABLE alongside TABLE.
        assert "IN ('TABLE', 'LAYOUT_TABLE')" not in instructions

    def test_the_form_fields_have_their_own_query(self, instructions):
        assert "b.block_type = 'KEY_VALUE_SET'" in instructions

    def test_the_layout_filter_runs_and_drops_only_the_duplicate_table(
        self, instructions
    ):
        """Run the skill's own setup against DuckDB. This is the SQL the agent
        copies, so it has to execute and must do what the prose promises."""
        LAYOUT, cols, t = _layout_setup(instructions, {"workspace": _FakeWorkspace()})
        _assert_layout_filter_semantics(LAYOUT, cols, t)

    def test_it_says_when_to_cite_and_when_to_open(self, instructions):
        """Two verbs take the same block ids; without a rule the agent has nothing
        to choose between them. Cite what an answer is built from (kept when the
        chat reloads); open the document when the user asks to look at it."""
        text = " ".join(instructions.split())

        assert "documents.cite(table, block_ids)" in text
        assert "Answering from a document: cite" in text
        assert "The user asks to look at the page: open" in text
        assert "kept when the chat is reloaded" in text
        assert "nothing is kept" in text

    def test_names_the_rejections_the_agent_must_not_paper_over(self, instructions):
        assert "not an uploaded file" in instructions
        assert "cannot render" in instructions
        assert "do not tell the user the document is open" in instructions.lower()

    def test_every_sdk_verb_it_names_exists(self, instructions):
        from fangorn.entmoot.infrastructure.sandbox.sdk.documents import (
            DocumentsNamespace,
        )
        from fangorn.entmoot.infrastructure.sandbox.sdk.ui import UINamespace

        assert callable(getattr(UINamespace, "open_document", None))
        assert callable(getattr(DocumentsNamespace, "cite", None))
        for call in ("analytics.sql", "workspace.find"):
            assert call in instructions


class TestDocumentQaSkill:
    """``document-qa`` teaches extract -> find -> SQL -> cite for uploaded documents.

    The guidance must match what ``AnalyzeDocument`` does today: one call covers
    every page (the tool splits and bounds its own concurrency), so the agent is
    told not to fan out per-page calls.
    """

    @pytest.fixture
    def instructions(self):
        return _instructions("document-qa")

    def test_is_gated_on_documents_and_lead_only(self):
        skill = next(s for s in SHIPPED if s.name == "document-qa")
        assert skill.sdk_scopes == ["documents"]
        assert skill.lead_only
        assert "document-qa" in _offered(
            build_chat_skills_plugin(SHIPPED, {"documents"})
        )
        assert "document-qa" not in _offered(
            build_chat_skills_plugin(SHIPPED, {"workspace"})
        )
        assert "document-qa" not in _offered(
            build_chat_skills_plugin(SHIPPED, {"documents"}, for_worker=True)
        )

    def test_names_each_step_of_the_flow(self, instructions):
        for verb in (
            "documents.analyze(",
            "workspace.find(",
            "analytics.sql(",
            "documents.cite(",
        ):
            assert verb in instructions

    def test_does_not_name_the_tools_behind_the_verbs(self, instructions):
        """The verb-to-tool mapping belongs to the SDK; the agent only calls verbs."""
        for tool in ("AnalyzeDocument", "SearchDatasets", "Textract"):
            assert tool not in instructions

    def test_finds_before_it_extracts(self, instructions):
        """The billed step comes last: look for a chunk dataset, extract if none."""
        assert instructions.index("## 1. Find") < instructions.index("## 2. Extract")
        assert instructions.index("workspace.find(") < instructions.index(
            "documents.analyze("
        )

    def test_extracts_in_one_call_and_forbids_per_page_fan_out(self, instructions):
        text = " ".join(instructions.split())
        assert "One call per document covers every page" in text
        assert "loop over pages" in text
        assert "throttling" in text

    def test_reuses_an_existing_extraction(self, instructions):
        text = " ".join(instructions.split())
        assert "Look before you extract" in text
        assert "only if step 1 found nothing" in text
        assert "Billed per page, so extract once" in text

    def test_failed_extraction_is_not_answered_from(self, instructions):
        text = " ".join(instructions.split())
        assert "nothing partial is saved" in text
        assert "do not answer from a document you could not extract" in text

    def test_cites_ids_never_coordinates_and_only_accepted_ones(self, instructions):
        text = " ".join(instructions.split())
        assert "Never write page numbers or coordinates yourself" in text
        assert 'result["cited"]' in text
        assert 'result["rejected"]' in text
        assert "do not tell the user the answer is cited" in text

    def test_sql_examples_select_block_id_and_prefer_layout_blocks(self, instructions):
        assert "Always select `block_id`" in instructions
        assert "LIKE 'LAYOUT_%'" in instructions
        assert "Prefer layout-level blocks" in instructions

    def test_the_layout_filter_runs_and_drops_only_the_duplicate_table(
        self, instructions
    ):
        """The same DuckDB check as document-viewing, on this skill's example."""
        chunks = {"table_name": "chunks"}
        LAYOUT, cols, t = _layout_setup(instructions, {"chunks": chunks})
        _assert_layout_filter_semantics(LAYOUT, cols, t)

    def test_the_layout_filter_matches_document_viewings(self, instructions):
        """The two skills repeat the block-selection rules; pin them together.

        If one filter is fixed and the other is not, an agent following the
        stale copy cites the same table twice.
        """

        def layout_definition(text: str) -> str:
            match = re.search(r'LAYOUT = f"""(.*?)"""', text, re.DOTALL)
            assert match, "no LAYOUT definition"
            return " ".join(match.group(1).split())

        assert layout_definition(instructions) == layout_definition(
            _instructions("document-viewing")
        )

    def test_python_examples_parse(self, instructions):
        import ast
        import textwrap

        blocks = re.findall(r"```python\n(.*?)```", instructions, re.DOTALL)
        assert len(blocks) >= 4
        for code in blocks:
            ast.parse(textwrap.dedent(code))

    def test_hands_off_to_document_viewing_for_showing_the_page(self, instructions):
        assert "document-viewing" in instructions

    def test_every_sdk_verb_it_names_exists(self, instructions):
        from fangorn.entmoot.infrastructure.sandbox.sdk.documents import (
            DocumentsNamespace,
        )
        from fangorn.entmoot.infrastructure.sandbox.sdk.workspace import (
            WorkspaceNamespace,
        )

        assert callable(getattr(DocumentsNamespace, "analyze", None))
        assert callable(getattr(DocumentsNamespace, "cite", None))
        assert callable(getattr(WorkspaceNamespace, "find", None))
        assert callable(getattr(WorkspaceNamespace, "schema", None))
