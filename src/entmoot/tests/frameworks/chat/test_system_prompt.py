"""Guards on chat system-prompt assembly (base + included skill fragments)."""

from __future__ import annotations

from fangorn.entmoot.application.executors.chat.prompts_util import (
    render_chat_system_prompt,
)


class TestPromptAssembly:
    def test_always_on_sections_present(self):
        """UI/artifact rules are universal — they live in the base prompt."""
        p = render_chat_system_prompt()
        assert "<ui_action_rules>" in p
        assert "<artifact_rules>" in p
        assert "<output_priority>" in p

    def test_domain_playbooks_are_NOT_inlined(self):
        """Spatial/plan playbooks are on-demand skills, not base-prompt prose.

        They must NOT sit in the base prompt (that would defeat progressive
        disclosure); they load via the skills tool when activated.
        """
        p = render_chat_system_prompt()
        assert "spatial_temporal_analytics" not in p
        # The base prompt explains the skills mechanism instead.
        assert "skills" in p.lower()

    def test_code_native_framing_present(self):
        p = render_chat_system_prompt()
        assert "execute_python" in p
        # Discovery is by introspection now (dir(data.sources)/help), not by
        # keyword-searching a tool registry — catalog.* was removed from chat.
        assert "data.sources" in p
        assert "catalog.search" not in p
        assert "WorkspaceObject" in p
        assert "spawn" in p

    def test_ui_actions_use_sdk_handles_not_native_tool_calls(self):
        p = render_chat_system_prompt()
        assert "ui.show(dataset)" in p
        assert "WorkspaceObject handle" in p
        assert "never a hand-typed dataset id" in p
        assert "UIAction is a direct tool" not in p
        assert "call `UIAction`" not in p

    def test_the_prompt_points_at_open_document_instead_of_an_svg_mockup(self):
        """The agent drew an SVG of the page when asked where text came from. The
        verb must be listed beside the other viewport helpers, with the rule that
        the agent passes handles and block ids, never geometry, or it will not
        find it and the SVG stays the path of least resistance."""
        p = render_chat_system_prompt()
        ui_rules = p[p.index("<ui_action_rules>") : p.index("</ui_action_rules>")]
        navigation = ui_rules[ui_rules.index("Viewport navigation:") :]

        assert "ui.open_document(document" in navigation
        assert "block_id` values from a query you ran" in navigation
        assert "never coordinates" in navigation
        assert "not an SVG/HTML mock-up" in navigation

    def test_a_bullet_is_not_inserted_into_the_middle_of_the_ui_actions_bullet(self):
        """The map-framing guidance (ST_Extent, query_extent, ui.show(bbox=...)) is
        the second half of the UI actions bullet. A bullet inserted before it filed
        that guidance under another heading in every chat's always-on prompt."""
        p = render_chat_system_prompt()
        start = p.index("- **UI actions**")
        end_marker = "Use the plain `ui.show(dataset)` only when the whole\n  layer is the answer."
        end = p.index(end_marker, start) + len(end_marker)
        ui_actions_bullet = p[start:end]

        # Framing guidance is inside the bullet, with no other bullet between.
        assert "Frame the map on the extent relevant to the" in ui_actions_bullet
        assert "query_extent" in ui_actions_bullet
        assert "\n- " not in ui_actions_bullet

        # The document-viewing bullet comes after it, as its own bullet.
        document = p.index("- **Showing extracted text on its source page**")
        assert document > end
        assert "document-viewing" in p[document : document + 300]
        assert "Frame the map" not in p[document : document + 400]

    def test_the_prompt_says_to_highlight_the_answer_and_dim_the_context(self):
        """The answer-highlighting guidance is its own bullet, and the layer verbs
        are listed with the other map helpers."""
        p = render_chat_system_prompt()
        ui_rules = p[p.index("<ui_action_rules>") : p.index("</ui_action_rules>")]
        start = p.index("- **Make the answer stand out on the map**")
        bullet = p[start : p.index("\n- ", start + 1)]

        assert 'ui.style(answer, color="red", width=4)' in bullet
        assert "opacity=0.25" in bullet
        assert "ui.hide_others(answer)" in bullet
        assert "ui.clear_layers(keep=answer)" in bullet

        helpers = ui_rules[ui_rules.index("Map and data:") :]
        for verb in ("ui.hide(dataset)", "ui.hide_others(dataset)", "ui.remove("):
            assert verb in helpers
        assert "label_field=None" in helpers

    def test_grounding_guidance_present(self):
        """The agent must be told to report data failures and ask a follow-up
        rather than fabricate synthetic data. Regression guard: a real session
        responded to four failed fetches by inventing 'synthetic but realistic'
        city weather rows and reporting on them as fact."""
        p = render_chat_system_prompt()
        assert "NEVER fabricate data" in p
        assert "ask" in p.lower() and "follow-up" in p.lower()

    def test_no_stale_discover_tools_language(self):
        """The old MCP-mode meta-tool must not be advertised anymore."""
        p = render_chat_system_prompt()
        assert "discover_tools" not in p

    def test_sdk_preamble_teaches_capabilities_discovery(self):
        """The injected SDK reference must teach capabilities discovery.

        Capabilities are dynamically-registered tools with no first-class SDK
        method, so with no discovery surface a code-native agent invents tool
        names (``weather_predict``). The reference must name the ``capabilities``
        surface and forbid guessing, so the agent introspects the real set.
        """
        from fangorn.entmoot.application.executors.chat.executor import (
            _SDK_PROMPT_EPILOGUE,
            _SDK_PROMPT_PREAMBLE,
        )

        reference = _SDK_PROMPT_PREAMBLE + _SDK_PROMPT_EPILOGUE
        # The capabilities surface is named and shown as discoverable/callable.
        assert "capabilities" in _SDK_PROMPT_PREAMBLE
        assert "dir(capabilities)" in reference
        # It must steer away from inventing a capability tool name — both the
        # preamble ("do not invent one") and the epilogue ("never ... invent").
        assert "do not invent" in _SDK_PROMPT_PREAMBLE.lower()
        assert "never guess or invent" in _SDK_PROMPT_EPILOGUE.lower()
