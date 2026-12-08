"""Tool-denial enforcement at the SDK invoker.

The invoker is the single chokepoint every sandbox tool call passes through —
curated namespaces AND the generic tools.call bridge — so denial is enforced
here. It is opt-in per invoker: a saved script passes
SCRIPT_DENIED_TOOL_PATTERNS, and chat passes CHAT_DENIED_TOOL_PATTERNS.

A script may INVOKE a deployed capability but never create, retrain, or tear one
down, and may never mint new scheduled work: nobody is watching a cron firing at
3am. Chat is attended, but it still builds a model only through a build the
model-builder submits, so the training and serving tools are closed to it too.
It keeps DeleteCapability, so a user can remove a capability from chat.
Discovery (``describe``) screens the same patterns so a denied tool is never
advertised and then refused at call time.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.domain.local_tool_suites import SCRIPT_DENIED_TOOLS
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    CHAT_DENIAL_REASON,
    CHAT_DENIED_TOOL_PATTERNS,
    SCRIPT_DENIED_TOOL_PATTERNS,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.tools import ToolsNamespace


def _invoker(denied: tuple[str, ...] = ()) -> SDKToolInvoker:
    return SDKToolInvoker(
        gateway=MagicMock(),
        loop=MagicMock(),
        denied_patterns=denied,
    )


class TestScriptDenial:
    @pytest.mark.parametrize(
        "tool",
        [
            # Script lifecycle: a script that can save/run/schedule another can
            # recurse (there is no recursion guard) or multiply cron work.
            "entmoot-local_SaveScript",
            "entmoot-local_ExecuteScript",
            "entmoot-local_ScheduleScript",
            "entmoot-local_UnscheduleScript",
            "entmoot-local_DeleteScript",
            # Model authoring. Server-prefix patterns deny EVERY tool on those
            # servers, not just the destructive ones, so a scheduled run cannot
            # provision a training Job or a serving pod.
            "roots-mlops-training_Train",
            "roots-mlops-training_Deploy",
            "roots-mlops-capabilities_DeleteEndpoint",
            "roots-mlops-training_ListExperiments",
            "roots-mlops-kserve_CreateInferenceService",
            "roots-mlops-capabilities_RegisterCapability",
            "roots-mlops-capabilities_EvaluateCapabilityVersion",
            "roots-mlops-capabilities_PublishCapabilityVersion",
            "roots-mlops-capabilities_DeleteCapability",
        ],
    )
    def test_denied_tool_blocked_before_gateway(self, tool: str):
        inv = _invoker(SCRIPT_DENIED_TOOL_PATTERNS)
        with pytest.raises(PermissionError, match="not permitted"):
            inv.invoke(tool, {})

    @pytest.mark.parametrize(
        "tool",
        [
            # Reading the script catalogue is harmless.
            "entmoot-local_ListScripts",
            "entmoot-local_GetScript",
            # A script declaring its own monitor state is the alerts model.
            "entmoot-local_SetAlertState",
            # Scoring raw data through a deployed model is the paired-inference
            # -script pattern, so the capability call itself must stay open.
            "roots-mlops-capabilities_vessel_type_classifier",
            "roots-mlops-capabilities_ListCapabilities",
            "roots-platform-analytics_RunSQLQuery",
        ],
    )
    def test_allowed_tool_passes_guard(self, tool: str):
        inv = _invoker(SCRIPT_DENIED_TOOL_PATTERNS)
        inv._guard_denied(tool)

    def test_denied_via_generic_tools_call(self):
        """The generic bridge is screened too — not just curated namespaces."""
        inv = _invoker(SCRIPT_DENIED_TOOL_PATTERNS)
        tools = ToolsNamespace(inv)
        with pytest.raises(PermissionError):
            tools.call("roots-mlops-training_Train", code="x")

    def test_denied_via_describe(self):
        """describe() refuses a denied tool instead of fetching its schema —
        discovery must not advertise what invoke will refuse."""
        inv = _invoker(SCRIPT_DENIED_TOOL_PATTERNS)
        with pytest.raises(PermissionError):
            inv.describe("roots-mlops-kserve_CreateInferenceService")


class TestBareInvoker:
    def test_an_invoker_given_no_patterns_denies_nothing(self):
        """Denial is opt-in per invoker; each surface passes its own list."""
        inv = _invoker()
        inv._guard_denied("roots-mlops-training_Train")
        inv._guard_denied("roots-mlops-capabilities_DeleteCapability")
        inv._guard_denied("entmoot-local_SaveScript")


class TestChatDenial:
    """Chat builds models only through a build, so the training and serving tools
    are closed to the lead and every worker; deleting a capability is not."""

    @pytest.mark.parametrize(
        "tool",
        [
            "roots-mlops-training_Train",
            "roots-mlops-training_Deploy",
            "roots-mlops-capabilities_DeleteEndpoint",
            "roots-mlops-training_GetTrainingJobStatus",
            "roots-mlops-kserve_CreateInferenceService",
            "roots-mlops-kserve_GetEndpoint",
            "roots-mlops-capabilities_RegisterCapability",
            "roots-mlops-capabilities_EvaluateCapabilityVersion",
            "roots-mlops-capabilities_PublishCapabilityVersion",
        ],
    )
    def test_model_authoring_is_denied_with_chats_reason(self, tool: str):
        inv = SDKToolInvoker(
            gateway=MagicMock(),
            loop=MagicMock(),
            denied_patterns=CHAT_DENIED_TOOL_PATTERNS,
            denial_reason=CHAT_DENIAL_REASON,
        )

        with pytest.raises(PermissionError) as refused:
            inv.invoke(tool, {})

        assert "automl skill" in str(refused.value)
        assert "unattended" not in str(refused.value)

    @pytest.mark.parametrize(
        "tool",
        [
            # The one model-authoring verb chat keeps: a user can remove a
            # capability from the conversation that built it.
            "roots-mlops-capabilities_DeleteCapability",
            "roots-mlops-capabilities_ListCapabilities",
            # Calling a deployed model is the point of having one.
            "roots-mlops-capabilities_vessel_type_classifier",
            # Chat still saves and runs scripts, and follows a build.
            "entmoot-local_SaveScript",
            "entmoot-local_ExecuteScript",
            "entmoot-local_SubmitBuild",
            "entmoot-local_GetBuildStatus",
        ],
    )
    def test_everything_else_passes_the_guard(self, tool: str):
        inv = _invoker(CHAT_DENIED_TOOL_PATTERNS)
        inv._guard_denied(tool)

    def test_the_factory_gives_every_invoker_chats_patterns_and_reason(self):
        """Chat's lead and workers get their invokers from one factory, so the
        reason a refusal quotes has to travel with the patterns."""
        factory = SandboxFactory(
            gateway=MagicMock(),
            loop=MagicMock(),
            request_context=MagicMock(),
            denied_patterns=CHAT_DENIED_TOOL_PATTERNS,
            denial_reason=CHAT_DENIAL_REASON,
        )

        invoker = factory._new_invoker()

        with pytest.raises(PermissionError, match="automl skill"):
            invoker.invoke("roots-mlops-training_Train", {})

    def test_denied_via_the_generic_tools_bridge(self):
        """tools.call must not route around the list."""
        inv = _invoker(CHAT_DENIED_TOOL_PATTERNS)
        with pytest.raises(PermissionError):
            ToolsNamespace(inv).call("roots-mlops-training_Train", code="x")

    def test_chat_denies_what_scripts_deny_except_delete_capability(self):
        """Derived from the script list, so a pattern added there reaches chat
        unless it is deliberately left out."""
        only_scripts = set(SCRIPT_DENIED_TOOL_PATTERNS) - set(CHAT_DENIED_TOOL_PATTERNS)
        assert only_scripts == {*SCRIPT_DENIED_TOOLS, "DeleteCapability"}
