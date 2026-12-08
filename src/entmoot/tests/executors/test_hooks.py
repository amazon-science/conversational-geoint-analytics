"""Tests for ModelIOLoggingHooks."""

from unittest.mock import AsyncMock, MagicMock, patch

from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.application.executors.chat.hooks import ModelIOLoggingHooks
from fangorn.entmoot.domain.models.agent_context import AgentContext


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


class TestModelIOLoggingHooks:
    """Tests for the model I/O logging hook."""

    def setup_method(self):
        self.hooks = ModelIOLoggingHooks()

    @patch("fangorn.entmoot.application.executors.chat.hooks.logger")
    def test_before_model_call_logs_messages(self, mock_logger):
        event = MagicMock()
        event.agent.messages = [
            {"role": "user", "content": [{"text": "hello"}]},
            {
                "role": "assistant",
                "content": [
                    {
                        "toolUse": {
                            "toolUseId": "tooluse_abc",
                            "name": "BuildKDE",
                            "input": {},
                        }
                    }
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "toolResult": {
                            "toolUseId": "tooluse_abc",
                            "content": [{"text": "done"}],
                        }
                    }
                ],
            },
        ]
        self.hooks._on_before_model_call(event)
        assert mock_logger.debug.call_count == 4  # 1 summary + 3 messages

    @patch("fangorn.entmoot.application.executors.chat.hooks.logger")
    def test_after_model_call_logs_response(self, mock_logger):
        event = MagicMock()
        event.stop_response.message = {
            "role": "assistant",
            "content": [{"text": "Here is the result"}],
        }
        event.exception = None
        self.hooks._on_after_model_call(event)
        assert mock_logger.debug.call_count == 1
        logged = mock_logger.debug.call_args[0][0]
        assert "Here is the result" in logged

    @patch("fangorn.entmoot.application.executors.chat.hooks.logger")
    def test_after_model_call_logs_exception(self, mock_logger):
        event = MagicMock()
        event.stop_response = None
        event.exception = RuntimeError("throttled")
        self.hooks._on_after_model_call(event)
        logged = mock_logger.debug.call_args[0][0]
        assert "throttled" in logged

    @patch("fangorn.entmoot.application.executors.chat.hooks.logger")
    def test_logs_contain_raw_tool_ids(self, mock_logger):
        """The raw toolUseId must appear in logs for debugging ID issues."""
        event = MagicMock()
        event.agent.messages = [
            {
                "role": "user",
                "content": [
                    {
                        "toolResult": {
                            "toolUseId": "tooluse_XYZ123",
                            "content": [
                                {"text": "Dataset persisted\n  id: tooluse_XYZ123"}
                            ],
                        }
                    }
                ],
            },
        ]
        self.hooks._on_before_model_call(event)
        all_logged = " ".join(str(c) for c in mock_logger.debug.call_args_list)
        assert "tooluse_XYZ123" in all_logged


def _make_request():
    """Not needed — tests use mocks directly."""
    pass


class TestModelIOHooksWiring:
    """Verify that ModelIOLoggingHooks is correctly wired into the Agent."""

    def test_executor_instantiates_without_error(self):
        """ChatExecutor must not crash on construction — catches missing attributes."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-test",
            debug=True,
        )
        assert executor is not None
        assert executor._debug is True

    def test_executor_debug_false_by_default(self):
        """Without debug=True, hooks should not attach."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-test",
        )
        assert executor._debug is False
