"""SandboxFactory threads a per-call invoke timeout into every SDKToolInvoker.

CreateArtifact is reached only through the sandbox SDK now (not a native effect
tool), and its Bedrock generation runs for minutes. The chat executor raises the
invoker's per-call budget above the 120s default via ``invoke_timeout`` so a
valid generation is not truncated at the sync→async bridge. This verifies the
value actually reaches the invoker (and that omitting it preserves the default).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.sandbox import TurnStop
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory


def _factory(**kwargs) -> SandboxFactory:
    return SandboxFactory(
        gateway=MagicMock(),
        loop=MagicMock(),
        request_context=MagicMock(),
        **kwargs,
    )


def test_invoke_timeout_threads_to_invoker():
    factory = _factory(invoke_timeout=300.0)
    invoker = factory._new_invoker()
    assert invoker._timeout == 300.0


def test_omitted_invoke_timeout_keeps_invoker_default():
    """No override → the invoker keeps its own 120s default."""
    factory = _factory()
    invoker = factory._new_invoker()
    assert invoker._timeout == 120.0


def test_every_invoker_from_factory_gets_the_timeout():
    """build_namespaces creates a fresh invoker per call; all must inherit it."""
    factory = _factory(invoke_timeout=300.0)
    a = factory._new_invoker()
    b = factory._new_invoker()
    assert a is not b
    assert a._timeout == 300.0 and b._timeout == 300.0


class TestEmitEventsGating:
    """Only invokers built with emit_events=True get the publish sink.

    Lead chat agent opts in (its SDK calls surface on the stream); spawned
    workers share the factory but leave it off, so a fan-out turn doesn't flood
    the stream with every worker's tool calls.
    """

    async def _publish(self, event):  # pragma: no cover - never called here
        pass

    def test_emit_events_true_wires_publish(self):
        factory = _factory(publish=self._publish, response_id="r-1")
        inv = factory._new_invoker(emit_events=True)
        assert inv._publish is not None
        assert inv._response_id == "r-1"

    def test_emit_events_false_leaves_no_sink(self):
        factory = _factory(publish=self._publish, response_id="r-1")
        inv = factory._new_invoker(emit_events=False)
        assert inv._publish is None

    def test_a_silent_invoker_still_carries_the_turn_id(self):
        """A spawned worker's local-tool calls are attributed to the lead's turn."""
        factory = _factory(publish=self._publish, response_id="r-1")
        inv = factory._new_invoker(emit_events=False)
        assert inv._response_id == "r-1"

    def test_no_publish_configured_never_emits_even_if_asked(self):
        """A factory with no publish sink yields silent invokers even when
        emit_events=True is requested."""
        factory = _factory()  # no publish
        inv = factory._new_invoker(emit_events=True)
        assert inv._publish is None


class TestThrashCapThreading:
    """The #611 thrash caps thread from the factory into every invoker it builds
    (chat passes them; the script executor omits them and keeps the defaults)."""

    def test_caps_thread_to_invoker(self):
        factory = _factory(max_identical_calls=2, max_total_calls=40)
        inv = factory._new_invoker()
        assert inv._max_identical_calls == 2
        assert inv._max_total_calls == 40

    def test_omitted_caps_keep_invoker_defaults(self):
        """No override → the invoker keeps its own defaults; a caller that omits
        caps must not inherit chat's tighter budget."""
        factory = _factory()
        inv = factory._new_invoker()
        assert (
            inv._max_identical_calls
            == EntmootConfig.model_fields["sandbox_max_identical_calls"].default
        )
        assert (
            inv._max_total_calls
            == EntmootConfig.model_fields["sandbox_max_total_calls"].default
        )

    def test_every_invoker_gets_the_caps(self):
        factory = _factory(max_identical_calls=2, max_total_calls=40)
        a = factory._new_invoker()
        b = factory._new_invoker()
        assert a is not b
        assert (a._max_total_calls, b._max_total_calls) == (40, 40)


class TestStopReasonForNamespace:
    """``stop_reason_for(namespaces)`` is the crux of the #611 per-worker
    isolation fix: it scopes the sandbox hard-stop to ONE worker's own invoker
    (keyed by ``id(namespaces)``), so a stopped worker can't stop its healthy
    siblings. Every spawn test mocks this out, so pin the real implementation
    here.

    It is deliberately per-namespace and there is no factory-wide aggregate: a
    single sprawling worker must not hard-stop its healthy siblings."""

    def test_scopes_stop_to_the_exhausted_worker_only(self):
        factory = _factory()
        # Two workers, each with its own namespaces + backing invoker (as
        # build_worker does at runtime — build_namespaces registers the invoker
        # under id(namespaces) in _invoker_by_namespaces).
        ns_a = factory.build_namespaces(["workspace"])
        ns_b = factory.build_namespaces(["workspace"])
        inv_a = factory._invoker_by_namespaces[id(ns_a)]
        # Worker A spends its budget; B stays healthy.
        inv_a._budget_exhausted = True
        assert factory.stop_reason_for(ns_a) is TurnStop.TOOL_BUDGET_EXHAUSTED
        assert factory.stop_reason_for(ns_b) is None

    def test_an_invoker_asked_to_end_the_turn_reports_why(self):
        factory = _factory()
        namespaces = factory.build_namespaces(["workspace"])

        factory._invoker_by_namespaces[id(namespaces)].end_turn(
            TurnStop.BUILD_STILL_RUNNING
        )

        assert factory.stop_reason_for(namespaces) is TurnStop.BUILD_STILL_RUNNING

    @pytest.mark.parametrize(
        ("scopes", "denied"), [(["tools"], True), (["automl"], False)]
    )
    def test_only_the_automl_namespace_can_submit_a_build(self, scopes, denied):
        """Without ``automl`` an agent can't submit through ``tools.call`` either."""
        factory = _factory(denied_patterns=("roots-mlops-training_",))
        namespaces = factory.build_namespaces(scopes)
        invoker = factory._invoker_by_namespaces[id(namespaces)]

        assert invoker._is_denied("entmoot-local_SubmitBuild") is denied
        assert invoker._is_denied("roots-mlops-training_Train")

    def test_untracked_namespaces_is_none(self):
        """A scope-less agent (no SDK namespaces registered) has no invoker, so
        there's nothing to stop for — the predicate is a safe None."""
        factory = _factory()
        assert factory.stop_reason_for({}) is None
        assert factory.stop_reason_for({"not": "tracked"}) is None


class TestDatasetSurfacingTracking:
    def test_lead_surfacing_is_tracked(self):
        factory = _factory()
        lead = factory.build_namespaces(["ui"], emit_events=True)
        invoker = factory._invoker_by_namespaces[id(lead)]

        invoker.emit_ui_action(
            "set_active_dataset",
            {"dataset_id": "dataset-real"},
        )

        assert factory.lead_has_surfaced_dataset() is True

    def test_non_lead_surfacing_does_not_mark_lead(self):
        """Tracking is keyed on the event-emitting lead's invoker. A spawned
        worker's UI action never reaches the client, so it must not count as the
        lead having surfaced a dataset."""
        factory = _factory()
        # Hold the lead: tracking is keyed on id(namespaces), so a freed dict's
        # address can be handed straight back to the next build.
        lead = factory.build_namespaces(["ui"], emit_events=True)
        worker = factory.build_namespaces(["ui"])
        assert id(worker) != id(lead)
        invoker = factory._invoker_by_namespaces[id(worker)]

        invoker.emit_ui_action(
            "set_active_dataset",
            {"dataset_id": "dataset-real"},
        )

        assert factory.lead_has_surfaced_dataset() is False

    def test_non_dataset_action_does_not_mark_surfaced(self):
        factory = _factory()
        namespaces = factory.build_namespaces(["ui"], emit_events=True)
        invoker = factory._invoker_by_namespaces[id(namespaces)]

        invoker.emit_ui_action("open_viewport", {"viewport_type": "map"})

        assert factory.lead_has_surfaced_dataset() is False


class TestAlertIdentityThreading:
    """The running script's identity must reach the alerts scope, or a saved
    script's declarations silently become previews (persist nothing).

    With the in-process executor (mainline #792) there is no child process: the
    identity is bound onto the alerts namespace object at build time, and that
    same object is handed straight to the executor — so binding it correctly at
    build_namespaces IS the whole mechanism. (The old child ProcessCodeExecutor
    re-threaded the id as plain data across a JSON boundary; that path is gone.)
    """

    def test_build_namespaces_binds_the_identity_into_the_alerts_scope(self):
        factory = _factory()
        ns = factory.build_namespaces(
            ["alerts"],
            alert_script_id="script-7",
            alert_execution_id="exec-7",
        )
        assert ns["alerts"]._script_id == "script-7"
        assert ns["alerts"]._execution_id == "exec-7"

    def test_create_code_executor_receives_the_alerts_bound_namespace(self):
        # In-process: the executor gets the namespace dict directly, and its
        # alerts scope already closes over the script id — no re-threading.
        from fangorn.entmoot.domain.models.sandbox import SandboxConfig

        factory = _factory()
        ns = factory.build_namespaces(
            ["alerts"],
            alert_script_id="script-7",
            alert_execution_id="exec-7",
        )
        executor = factory.create_code_executor(SandboxConfig.for_data_science(), ns)
        # The SDK namespaces are merged into the executor's exec globals, so the
        # alerts scope it will call carries the bound identity.
        assert executor._namespace["alerts"]._script_id == "script-7"
        assert executor._namespace["alerts"]._execution_id == "exec-7"

    def test_chat_build_leaves_no_identity_so_declarations_preview(self):
        # Chat calls build_namespaces without the alert args → nothing bound →
        # any alerts.alarm() in an interactive cell previews.
        factory = _factory()
        ns = factory.build_namespaces(["alerts"])
        assert ns["alerts"]._script_id is None
        assert ns["alerts"]._execution_id is None
