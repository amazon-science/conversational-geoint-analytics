"""Boundary coverage for the builtin chat agent's tool reach.

Chat has NO per-server allow-list: it discovers and reaches every registered
server at runtime through the sandbox SDK. (The old hardcoded ``tool_groups``
allow-list silently hid newly registered servers — the roots-geospatial-stac gap — and was
removed along with tool-group enforcement.) What chat is denied is narrow: the
training and serving tools, because a model is built through a build the
model-builder submits. A saved script is denied more. Both lists are covered in
``tests/sandbox/test_invoker_deny.py``.
"""

from __future__ import annotations

from fangorn.entmoot.application.builtin_agents import build_builtin_agent


def test_chat_has_no_server_allow_list():
    """An empty tool_groups means unrestricted reach — a new roots server is
    usable by chat the moment it registers, with no code change here."""
    agent = build_builtin_agent("chat")
    assert agent.tool_groups == []


def test_chat_runs_the_base_prompt_in_force():
    """An admin override replaces the shipped prompt; without one, it ships."""
    assert build_builtin_agent("chat", system_prompt="Override").system_prompt == (
        "Override"
    )
    assert "<" in build_builtin_agent("chat").system_prompt
