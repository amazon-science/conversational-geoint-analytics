"""Tests for Bedrock tool-use/result transcript integrity."""

from copy import deepcopy
from unittest.mock import MagicMock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
    INTERRUPTED_TOOL_RESULT_TEXT,
    UNPAIRED_TOOL_RESULT_PREFIX,
    BedrockTranscriptError,
    messages_to_bedrock,
    prepare_bedrock_transcript,
    validate_bedrock_transcript,
)
from fangorn.heartwood.models import Message


def _tool_use(tool_use_id: str) -> dict:
    return {
        "toolUse": {
            "toolUseId": tool_use_id,
            "name": "lookup",
            "input": {},
        }
    }


def _tool_result(tool_use_id: str, text: str = "ok") -> dict:
    return {
        "toolResult": {
            "toolUseId": tool_use_id,
            "content": [{"text": text}],
        }
    }


class TestTranscriptPreparation:
    @given(
        tool_numbers=st.lists(
            st.integers(min_value=0, max_value=1000),
            min_size=1,
            max_size=8,
            unique=True,
        ),
        data=st.data(),
    )
    def test_any_valid_result_subset_is_completed_once(self, tool_numbers, data):
        tool_use_ids = [f"call_{number}" for number in tool_numbers]
        returned_ids = data.draw(
            st.lists(st.sampled_from(tool_use_ids), unique=True),
            label="returned_ids",
        )
        messages = [
            {
                "role": "assistant",
                "content": [_tool_use(tool_use_id) for tool_use_id in tool_use_ids],
            },
            {
                "role": "user",
                "content": [_tool_result(tool_use_id) for tool_use_id in returned_ids],
            },
        ]
        original = deepcopy(messages)

        preparation = prepare_bedrock_transcript(messages)

        final_ids = [
            block["toolResult"]["toolUseId"]
            for block in preparation.messages[1]["content"]
        ]
        assert len(final_ids) == len(set(final_ids))
        assert set(final_ids) == set(tool_use_ids)
        assert preparation.repaired_tool_results == len(tool_use_ids) - len(
            returned_ids
        )
        assert messages == original
        validate_bedrock_transcript(preparation.messages)

    def test_valid_multi_call_pair_is_unchanged(self):
        messages = [
            {
                "role": "assistant",
                "content": [
                    {"text": "Checking both sources."},
                    _tool_use("call_a"),
                    _tool_use("call_b"),
                ],
            },
            {
                "role": "user",
                "content": [
                    _tool_result("call_b"),
                    _tool_result("call_a"),
                    {"text": "Continue."},
                ],
            },
        ]
        original = deepcopy(messages)

        preparation = prepare_bedrock_transcript(messages)

        assert isinstance(preparation, BaseModel)
        assert preparation.messages is messages
        assert preparation.repaired_tool_results == 0
        assert messages == original

    def test_missing_subset_is_repaired_without_mutating_input(self):
        messages = [
            {
                "role": "assistant",
                "content": [_tool_use("call_a"), _tool_use("call_b")],
            },
            {"role": "user", "content": [_tool_result("call_a")]},
        ]
        original = deepcopy(messages)

        preparation = prepare_bedrock_transcript(messages)

        assert preparation.repaired_tool_results == 1
        assert messages == original
        result_blocks = preparation.messages[1]["content"]
        assert [block["toolResult"]["toolUseId"] for block in result_blocks] == [
            "call_a",
            "call_b",
        ]
        assert (
            result_blocks[1]["toolResult"]["content"][0]["text"]
            == INTERRUPTED_TOOL_RESULT_TEXT
        )
        validate_bedrock_transcript(preparation.messages)

    def test_missing_results_precede_existing_user_text(self):
        messages = [
            {"role": "assistant", "content": [_tool_use("call_a")]},
            {"role": "user", "content": [{"text": "New question"}]},
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert preparation.messages[1]["content"] == [
            _tool_result("call_a", INTERRUPTED_TOOL_RESULT_TEXT),
            {"text": "New question"},
        ]

    def test_trailing_tool_use_gets_result_message(self):
        messages = [{"role": "assistant", "content": [_tool_use("call_a")]}]

        preparation = prepare_bedrock_transcript(messages)

        assert preparation.messages == [
            messages[0],
            {
                "role": "user",
                "content": [_tool_result("call_a", INTERRUPTED_TOOL_RESULT_TEXT)],
            },
        ]

    def test_result_is_inserted_between_consecutive_assistant_messages(self):
        messages = [
            {"role": "assistant", "content": [_tool_use("call_a")]},
            {"role": "assistant", "content": [{"text": "Continuing"}]},
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert [message["role"] for message in preparation.messages] == [
            "assistant",
            "user",
            "assistant",
        ]
        validate_bedrock_transcript(preparation.messages)

    def test_multiple_missing_turns_repair_at_stable_indices(self):
        messages = [
            {"role": "assistant", "content": [_tool_use("call_a")]},
            {"role": "assistant", "content": [_tool_use("call_b")]},
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert [message["role"] for message in preparation.messages] == [
            "assistant",
            "user",
            "assistant",
            "user",
        ]
        assert preparation.repaired_tool_results == 2
        validate_bedrock_transcript(preparation.messages)

    def test_preparation_is_idempotent(self):
        first = prepare_bedrock_transcript([
            {"role": "assistant", "content": [_tool_use("call_a")]}
        ])

        second = prepare_bedrock_transcript(first.messages)

        assert second.messages is first.messages
        assert second.repaired_tool_results == 0

    @pytest.mark.parametrize(
        ("messages", "reason"),
        [
            (
                [
                    {
                        "role": "assistant",
                        "content": [_tool_use("call_a"), _tool_use("call_a")],
                    }
                ],
                "duplicate_tool_use_id",
            ),
            (
                [
                    {"role": "assistant", "content": [_tool_use("call_a")]},
                    {
                        "role": "user",
                        "content": [
                            _tool_result("call_a"),
                            _tool_result("call_a"),
                        ],
                    },
                ],
                "duplicate_tool_result_id",
            ),
            (
                [
                    {"role": "assistant", "content": [_tool_use("call_a")]},
                    {
                        "role": "user",
                        "content": [
                            {"text": "out of order"},
                            _tool_result("call_a"),
                        ],
                    },
                ],
                "misplaced_tool_result",
            ),
            (
                [{"role": "user", "content": [_tool_use("call_a")]}],
                "tool_use_wrong_role",
            ),
            (
                [{"role": "assistant", "content": [_tool_result("call_a")]}],
                "tool_result_wrong_role",
            ),
            (
                [{"role": "assistant", "content": [_tool_use("not valid")]}],
                "invalid_tool_id",
            ),
            (
                [
                    {
                        "role": "assistant",
                        "content": [
                            {
                                **_tool_use("call_a"),
                                "text": "two union members",
                            }
                        ],
                    }
                ],
                "invalid_tool_block",
            ),
        ],
    )
    def test_ambiguous_or_malformed_history_is_rejected(self, messages, reason):
        original = deepcopy(messages)

        with pytest.raises(BedrockTranscriptError) as exc_info:
            prepare_bedrock_transcript(messages)

        assert exc_info.value.reason == reason
        assert messages == original

    @pytest.mark.parametrize(
        ("messages", "reason"),
        [
            (
                [{"role": "assistant", "content": [_tool_use("call_a")]}],
                "missing_tool_result",
            ),
            (
                [{"role": "user", "content": [_tool_result("call_a")]}],
                "orphan_tool_result",
            ),
            (
                [
                    {"role": "assistant", "content": [_tool_use("call_a")]},
                    {"role": "user", "content": [_tool_result("call_b")]},
                ],
                "unexpected_tool_result",
            ),
        ],
    )
    def test_strict_validation_repairs_nothing(self, messages, reason):
        """What ``prepare`` repairs, ``validate`` still calls a violation.

        The repairs exist so a defect costs context instead of the conversation;
        the invariants themselves are unchanged, and this is where they are
        asserted. ``validate`` also runs on the formatted provider request, after
        the last chance to repair anything.
        """
        with pytest.raises(BedrockTranscriptError) as exc_info:
            validate_bedrock_transcript(messages)

        assert exc_info.value.reason == reason


class TestUnpairedResultRepair:
    """A tool result with no call to attach to must not fail the request.

    Bedrock accepts a ``toolResult`` only directly after a ``toolUse`` with the
    same ID. A transcript is rebuilt and replayed on every later turn, so
    rejecting an unattachable result ends the conversation permanently (#834) —
    whereas reporting the result as text costs only its tool framing.
    """

    def test_orphan_result_is_demoted_with_its_output_preserved(self):
        messages = [
            {"role": "assistant", "content": [{"text": "Looking that up."}]},
            {"role": "user", "content": [_tool_result("call_a", "42 vessels")]},
        ]
        original = deepcopy(messages)

        preparation = prepare_bedrock_transcript(messages)

        assert messages == original
        assert preparation.demoted_tool_results == 1
        text = preparation.messages[1]["content"][0]["text"]
        assert text == UNPAIRED_TOOL_RESULT_PREFIX + "42 vessels"
        validate_bedrock_transcript(preparation.messages)

    def test_result_for_a_different_call_is_demoted_and_the_call_answered(self):
        """The call is unanswered and the result unattachable — repair both."""
        messages = [
            {"role": "assistant", "content": [_tool_use("call_a")]},
            {"role": "user", "content": [_tool_result("call_b", "stale")]},
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert preparation.demoted_tool_results == 1
        assert preparation.repaired_tool_results == 1
        # The interrupted result Bedrock requires precedes the demoted text.
        assert preparation.messages[1]["content"] == [
            _tool_result("call_a", INTERRUPTED_TOOL_RESULT_TEXT),
            {"text": UNPAIRED_TOOL_RESULT_PREFIX + "stale"},
        ]
        validate_bedrock_transcript(preparation.messages)

    def test_result_separated_from_its_call_is_demoted(self):
        """The evicted-turn shape: the pair survives but is no longer adjacent.

        Both repairs fire — the separated result can no longer answer the call,
        so it becomes text and the call gets an interrupted result of its own.
        """
        messages = [
            {"role": "assistant", "content": [_tool_use("call_a")]},
            {"role": "user", "content": [{"text": "intervening"}]},
            {"role": "user", "content": [_tool_result("call_a")]},
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert preparation.demoted_tool_results == 1
        assert preparation.repaired_tool_results == 1
        assert preparation.messages[1]["content"] == [
            _tool_result("call_a", INTERRUPTED_TOOL_RESULT_TEXT),
            {"text": "intervening"},
        ]
        assert preparation.messages[2]["content"] == [
            {"text": UNPAIRED_TOOL_RESULT_PREFIX + "ok"}
        ]
        validate_bedrock_transcript(preparation.messages)

    def test_unpaired_result_ahead_of_a_paired_one_keeps_results_contiguous(self):
        """Demoting must not strand a surviving result behind plain text.

        Bedrock requires every ``toolResult`` to precede other content in its
        turn, so demoting in place would move text in front of a live result and
        re-break exactly the shape this repair exists to fix.
        """
        messages = [
            {"role": "assistant", "content": [_tool_use("call_b")]},
            {
                "role": "user",
                "content": [
                    _tool_result("call_a", "stale"),
                    _tool_result("call_b", "fresh"),
                ],
            },
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert preparation.demoted_tool_results == 1
        assert preparation.messages[1]["content"] == [
            _tool_result("call_b", "fresh"),
            {"text": UNPAIRED_TOOL_RESULT_PREFIX + "stale"},
        ]
        validate_bedrock_transcript(preparation.messages)

    def test_json_result_content_survives_demotion(self):
        messages = [
            {"role": "user", "content": [{"text": "hello"}]},
            {
                "role": "assistant",
                "content": [{"text": "hi"}],
            },
            {
                "role": "user",
                "content": [
                    {
                        "toolResult": {
                            "toolUseId": "call_a",
                            "content": [{"json": {"rows": 3}}],
                        }
                    }
                ],
            },
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert '{"rows": 3}' in preparation.messages[2]["content"][0]["text"]
        validate_bedrock_transcript(preparation.messages)


class TestTurnOrderIsNotARule:
    """Same-role turns are legal, so nothing here may touch or reject them.

    A chat turn that fails before emitting any content (a throttle, an expired
    token) persists only an error part, which history replay has nothing to put
    between the user turns either side of it. Converse answers that transcript
    normally — verified against Claude Sonnet on Bedrock — so treating it as
    damage would invent a failure rather than prevent one.
    """

    def test_adjacent_user_turns_are_left_alone(self):
        messages = [
            {"role": "user", "content": [{"text": "first question"}]},
            {"role": "user", "content": [{"text": "second question"}]},
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert preparation.messages is messages
        assert preparation.repairs == {}
        validate_bedrock_transcript(messages)

    def test_adjacent_assistant_turns_are_left_alone(self):
        messages = [
            {"role": "assistant", "content": [{"text": "one"}]},
            {"role": "assistant", "content": [{"text": "two"}]},
        ]

        preparation = prepare_bedrock_transcript(messages)

        assert preparation.messages is messages
        validate_bedrock_transcript(messages)


class TestHeartwoodConversion:
    def test_aliases_and_following_user_text_form_one_result_turn(self):
        messages = [
            Message.assistant(
                "",
                tool_calls=[
                    {
                        "toolUseId": "call_a",
                        "name": "lookup",
                        "input": {"query": "value"},
                    }
                ],
            ),
            Message.tool("found", name="lookup", tool_call_id="call_a"),
            Message.user("Continue"),
        ]

        converted = messages_to_bedrock(messages)

        assert converted == [
            {
                "role": "assistant",
                "content": [
                    {
                        "toolUse": {
                            "toolUseId": "call_a",
                            "name": "lookup",
                            "input": {"query": "value"},
                        }
                    }
                ],
            },
            {
                "role": "user",
                "content": [
                    _tool_result("call_a", "found"),
                    {"text": "Continue"},
                ],
            },
        ]
        validate_bedrock_transcript(converted)

    def test_tool_message_without_id_is_rejected(self):
        message = Message(role="tool", content="result", name="lookup")

        with pytest.raises(BedrockTranscriptError) as exc_info:
            messages_to_bedrock([message])

        assert exc_info.value.reason == "invalid_tool_result_id"

    @pytest.mark.parametrize(
        ("tool_call", "reason"),
        [
            (
                {
                    "id": "call_a",
                    "toolUseId": "call_b",
                    "name": "lookup",
                    "arguments": {},
                },
                "conflicting_tool_use_id",
            ),
            (
                {
                    "id": "call_a",
                    "name": "lookup",
                    "arguments": {"query": "a"},
                    "input": {"query": "b"},
                },
                "conflicting_tool_input",
            ),
        ],
    )
    def test_conflicting_aliases_are_rejected(self, tool_call, reason):
        message = Message.assistant("", tool_calls=[tool_call])

        with pytest.raises(BedrockTranscriptError) as exc_info:
            messages_to_bedrock([message])

        assert exc_info.value.reason == reason


class TestProviderBoundaries:
    def test_strands_model_repairs_partial_multi_call_request(self):
        from fangorn.entmoot.infrastructure.llm.bedrock_runtime import (
            ValidatedBedrockModel,
        )

        session = MagicMock()
        session.region_name = "us-west-2"
        session.client.return_value.meta.region_name = "us-west-2"
        model = ValidatedBedrockModel(
            boto_session=session,
            model_id="us.anthropic.claude-sonnet-4-6",
        )
        messages = [
            {
                "role": "assistant",
                "content": [_tool_use("call_a"), _tool_use("call_b")],
            },
            {"role": "user", "content": [_tool_result("call_a")]},
        ]
        original = deepcopy(messages)

        request = model.format_request(messages)

        assert messages == original
        result_ids = [
            block["toolResult"]["toolUseId"]
            for block in request["messages"][1]["content"]
        ]
        assert result_ids == ["call_a", "call_b"]
        validate_bedrock_transcript(request["messages"])

    def test_strands_model_keeps_an_image_on_a_tool_result(self):
        """ui.snapshot()'s image reaches Bedrock beside the cell's text."""
        from fangorn.entmoot.infrastructure.llm.bedrock_runtime import (
            ValidatedBedrockModel,
        )

        session = MagicMock()
        session.region_name = "us-west-2"
        session.client.return_value.meta.region_name = "us-west-2"
        model = ValidatedBedrockModel(
            boto_session=session,
            model_id="us.anthropic.claude-sonnet-4-6",
        )
        jpeg = b"\xff\xd8\xff\xe0snapshot"
        messages = [
            {"role": "user", "content": [{"text": "map the ports"}]},
            {"role": "assistant", "content": [_tool_use("call_snap")]},
            {
                "role": "user",
                "content": [
                    {
                        "toolResult": {
                            "toolUseId": "call_snap",
                            "status": "success",
                            "content": [
                                {"text": "{'attached': True}"},
                                {
                                    "image": {
                                        "format": "jpeg",
                                        "source": {"bytes": jpeg},
                                    }
                                },
                            ],
                        }
                    }
                ],
            },
        ]

        request = model.format_request(messages)

        content = request["messages"][2]["content"][0]["toolResult"]["content"]
        assert content[1] == {"image": {"format": "jpeg", "source": {"bytes": jpeg}}}
        validate_bedrock_transcript(request["messages"])


class TestContextStatusReframe:
    """The #771 headline fix: a <context-status> block riding a toolResult
    carrier is relabeled as runtime output — not deleted — so the model stops
    reading a tool-continuation turn as an empty user message and collapsing."""

    def _status(self):
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            CONTEXT_STATUS_CLOSE,
            CONTEXT_STATUS_TAG,
        )

        return f"{CONTEXT_STATUS_TAG}tokens: 12000/200000{CONTEXT_STATUS_CLOSE}"

    def _paired(self, last_user_content):
        return [
            {"role": "user", "content": [{"text": "count the rows"}]},
            {
                "role": "assistant",
                "content": [
                    {"toolUse": {"toolUseId": "t1", "name": "sql", "input": {}}}
                ],
            },
            {"role": "user", "content": last_user_content},
        ]

    def test_block_on_a_tool_result_carrier_is_reframed_not_deleted(self):
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            _CONTEXT_STATUS_PREFIX,
            prepare_bedrock_transcript,
        )

        status = self._status()
        messages = self._paired([
            {
                "toolResult": {
                    "toolUseId": "t1",
                    "content": [{"text": "42"}],
                    "status": "success",
                }
            },
            {"text": status},
        ])

        prep = prepare_bedrock_transcript(messages)

        assert prep.reframed_context_status == 1
        reframed = prep.messages[2]["content"][1]["text"]
        assert reframed.startswith(_CONTEXT_STATUS_PREFIX)
        assert status.strip("\n") in reframed  # numbers preserved, not deleted
        assert messages[2]["content"][1]["text"] == status  # input never mutated

    def test_block_on_a_normal_user_turn_is_left_alone(self):
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            prepare_bedrock_transcript,
        )

        status = self._status()
        messages = [
            {"role": "user", "content": [{"text": "my question"}, {"text": status}]},
        ]

        prep = prepare_bedrock_transcript(messages)

        assert prep.reframed_context_status == 0
        assert prep.messages[0]["content"][1]["text"] == status

    def test_a_carrier_block_that_only_mentions_the_tag_is_not_reframed(self):
        """Anchored to the whole block: a user paste or demoted tool result that
        merely quotes the tag is content, not the middleware's own telemetry."""
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            prepare_bedrock_transcript,
        )

        status = self._status()
        messages = self._paired([
            {
                "toolResult": {
                    "toolUseId": "t1",
                    "content": [{"text": "42"}],
                    "status": "success",
                }
            },
            {"text": f"my earlier log quoted {status} verbatim"},
        ])

        prep = prepare_bedrock_transcript(messages)

        assert prep.reframed_context_status == 0

    def test_public_reframe_copies_and_counts_on_a_carrier(self):
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            reframe_context_status_on_tool_results,
        )

        status = self._status()
        messages = self._paired([
            {
                "toolResult": {
                    "toolUseId": "t1",
                    "content": [{"text": "42"}],
                    "status": "success",
                }
            },
            {"text": status},
        ])

        out, count = reframe_context_status_on_tool_results(messages)

        assert count == 1
        assert out is not messages  # copied, never mutated in place
        assert out[2]["content"][1]["text"] != status  # reframed in the copy
        assert messages[2]["content"][1]["text"] == status  # input untouched

    def test_public_reframe_is_a_noop_without_a_carrier(self):
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            reframe_context_status_on_tool_results,
        )

        messages = [{"role": "user", "content": [{"text": "just a question"}]}]

        out, count = reframe_context_status_on_tool_results(messages)

        assert count == 0
        assert out is messages  # unaffected transcript returned as-is, no copy

    @pytest.mark.asyncio
    async def test_recognizes_the_block_from_the_real_strands_middleware(self):
        """Drift guard: the reframe keys on Strands' private <context-status>
        markup, whose only in-repo description is the fixtures above. Build the
        block from the REAL middleware — a strands bump that renames or reshapes
        the tag fails CI here, instead of silently stopping the reframe and
        returning the 6/6 collapse to production.
        """
        from types import SimpleNamespace

        from strands._context_manager.modes.agentic.agentic_context import (
            create_token_usage_middleware,
        )
        from strands._middleware.stages import InvokeModelContext

        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            _CONTEXT_STATUS_PREFIX,
            reframe_context_status_on_tool_results,
        )

        carrier = {
            "role": "user",
            "content": [
                {
                    "toolResult": {
                        "toolUseId": "t1",
                        "content": [{"text": "42"}],
                        "status": "success",
                    }
                }
            ],
        }
        context = InvokeModelContext(
            agent=None,
            messages=[carrier],
            system_prompt="",
            tool_specs=[],
            tool_choice=None,
            invocation_state={},
            model=SimpleNamespace(context_window_limit=200_000),
            projected_input_tokens=180_000,
        )

        stamped = await create_token_usage_middleware()(context)
        out, count = reframe_context_status_on_tool_results(list(stamped.messages))

        assert count == 1  # the real middleware block is recognized and reframed
        assert out[-1]["content"][-1]["text"].startswith(_CONTEXT_STATUS_PREFIX)
