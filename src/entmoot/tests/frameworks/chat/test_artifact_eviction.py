"""Tests for authored-artifact HTML eviction (SDE context-eviction ask).

Chat authors a report's full HTML inline in an ``execute_python`` cell — an
assistant tool-use input nothing evicts. Once that cell has RUN (its toolResult
arrives) and the artifact is saved, its code is replaced with a stub so the HTML
never lingers in context across turns. Eviction is narrow: only artifact-
authoring cells, only oversized ones, only after execution, and idempotent.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from fangorn.entmoot.application.executors.chat.artifact_eviction import (
    _EVICTION_MARKER,
    ArtifactCodeEvictionHooks,
    _tool_result_id,
    evict_saved_artifact_code,
)

# Varied HTML so tiktoken can't BPE-collapse it — comfortably over the
# 1000-token threshold (a real report's markup).
_BIG_HTML = "".join(
    f"<tr><td>{i}</td><td>vessel-{i}</td><td>{i * 37} records</td></tr>\n"
    for i in range(1500)
)


def _assistant_cell(tool_use_id: str, code: str) -> dict:
    return {
        "role": "assistant",
        "content": [
            {
                "toolUse": {
                    "toolUseId": tool_use_id,
                    "name": "execute_python",
                    "input": {"code": code, "description": "build report"},
                }
            }
        ],
    }


def _tool_result(tool_use_id: str) -> dict:
    return {
        "role": "user",
        "content": [
            {"toolResult": {"toolUseId": tool_use_id, "content": [{"text": "ok"}]}}
        ],
    }


class TestToolResultId:
    def test_returns_id_for_tool_result_carrier(self):
        assert _tool_result_id(_tool_result("tc-1")) == "tc-1"

    def test_plain_user_text_is_none(self):
        msg = {"role": "user", "content": [{"text": "hello"}]}
        assert _tool_result_id(msg) is None

    def test_assistant_message_is_none(self):
        assert _tool_result_id(_assistant_cell("tc-1", "code")) is None


class TestEvictSavedArtifactCode:
    def test_evicts_oversized_authoring_cell_after_completion(self):
        code = f'html = "{_BIG_HTML}"\nartifacts.write("R", html)'
        messages = [_assistant_cell("tc-1", code), _tool_result("tc-1")]

        assert evict_saved_artifact_code(messages, "tc-1") is True
        new_code = messages[0]["content"][0]["toolUse"]["input"]["code"]
        assert new_code.startswith(_EVICTION_MARKER)
        assert _BIG_HTML not in new_code

    def test_update_artifact_verb_also_evicted(self):
        code = f'artifacts.update(doc, "{_BIG_HTML}")'
        messages = [_assistant_cell("tc-1", code), _tool_result("tc-1")]
        assert evict_saved_artifact_code(messages, "tc-1") is True

    def test_analysis_only_cell_is_left_inline(self):
        """A large NON-authoring cell is untouched — the agent may re-read it."""
        code = f'df = pd.read_parquet("x")\nprint("{_BIG_HTML}")'
        messages = [_assistant_cell("tc-1", code), _tool_result("tc-1")]
        assert evict_saved_artifact_code(messages, "tc-1") is False
        assert messages[0]["content"][0]["toolUse"]["input"]["code"] == code

    def test_small_authoring_cell_is_left_inline(self):
        code = 'artifacts.write("R", "<html>tiny</html>")'
        messages = [_assistant_cell("tc-1", code), _tool_result("tc-1")]
        assert evict_saved_artifact_code(messages, "tc-1") is False

    def test_idempotent_second_pass_is_noop(self):
        code = f'artifacts.write("R", "{_BIG_HTML}")'
        messages = [_assistant_cell("tc-1", code), _tool_result("tc-1")]
        assert evict_saved_artifact_code(messages, "tc-1") is True
        # Re-running (per-turn rebuild) must not re-evict the already-stubbed cell.
        assert evict_saved_artifact_code(messages, "tc-1") is False

    def test_no_match_for_unknown_tool_use_id(self):
        code = f'artifacts.write("R", "{_BIG_HTML}")'
        messages = [_assistant_cell("tc-1", code), _tool_result("tc-2")]
        assert evict_saved_artifact_code(messages, "tc-2") is False


class TestArtifactCodeEvictionHooks:
    def test_hook_evicts_on_tool_result_added(self):
        code = f'artifacts.write("R", "{_BIG_HTML}")'
        messages = [_assistant_cell("tc-1", code), _tool_result("tc-1")]

        agent = MagicMock()
        agent.messages = messages
        event = MagicMock()
        event.agent = agent
        event.message = messages[1]  # the tool-result carrier

        ArtifactCodeEvictionHooks()._on_message_added(event)
        new_code = messages[0]["content"][0]["toolUse"]["input"]["code"]
        assert new_code.startswith(_EVICTION_MARKER)

    def test_hook_ignores_non_tool_result_messages(self):
        code = f'artifacts.write("R", "{_BIG_HTML}")'
        messages = [_assistant_cell("tc-1", code)]

        agent = MagicMock()
        agent.messages = messages
        event = MagicMock()
        event.agent = agent
        event.message = messages[0]  # assistant tool-use, cell not yet run

        ArtifactCodeEvictionHooks()._on_message_added(event)
        # Untouched: evicting before the cell runs would save empty content.
        assert messages[0]["content"][0]["toolUse"]["input"]["code"] == code
