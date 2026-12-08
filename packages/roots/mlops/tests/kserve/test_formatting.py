"""Tests for KServe endpoint display formatting.

The detail view is what a caller sees when an endpoint will not come up — the
integration suite prints it verbatim on a READY timeout, and an agent reads it to
decide whether to retry or give up. So the load-bearing property is not that the
text is pretty: it is that a non-READY endpoint's output names the cause.
"""

import json

import pytest

from fangorn.roots.mlops.kserve.models.inference import (
    ContainerDiagnostic,
    EndpointCondition,
    InferenceEndpoint,
    PodDiagnostic,
)
from fangorn.roots.mlops.kserve.services.formatting import (
    MAX_CONDITION_MESSAGE_CHARS,
    MAX_LOG_CHARS,
    format_endpoint_detail,
)


def _endpoint(status: str, conditions: list[EndpointCondition]) -> InferenceEndpoint:
    return InferenceEndpoint(
        name="mlops-serve-vessel",
        model_name="vessel_behavior",
        status=status,
        framework="sklearn",
        conditions=conditions,
    )


class TestFailureIsDiagnosable:
    """A non-READY endpoint must explain itself."""

    def test_detail_names_the_reason_and_message(self):
        endpoint = _endpoint(
            "FAILED",
            [
                EndpointCondition(type="Ready", status="False"),
                EndpointCondition(
                    type="PredictorReady",
                    status="False",
                    reason="ModelLoadFailed",
                    message="storage-initializer: failed to fetch models:/vessel/1",
                ),
            ],
        )

        detail = format_endpoint_detail(endpoint)

        assert "**Status:** FAILED" in detail
        assert "## Conditions" in detail
        assert "ModelLoadFailed" in detail
        assert "failed to fetch models:/vessel/1" in detail

    def test_satisfied_conditions_are_not_listed(self):
        """Only the unsatisfied ones are the diagnosis; the rest are noise."""
        endpoint = _endpoint(
            "FAILED",
            [
                EndpointCondition(type="PredictorConfigurationReady", status="True"),
                EndpointCondition(
                    type="Ready", status="False", reason="PredictorNotReady"
                ),
            ],
        )

        detail = format_endpoint_detail(endpoint)

        assert "PredictorNotReady" in detail
        assert "PredictorConfigurationReady" not in detail

    def test_no_conditions_says_so_explicitly(self):
        """An unreconciled ISVC reads differently from a failed download.

        Printing nothing here would be the old behaviour — a status with no
        explanation — so the absence of conditions is stated rather than implied.
        """
        detail = format_endpoint_detail(_endpoint("UNKNOWN", []))

        assert "## Conditions" in detail
        assert "not been reconciled" in detail

    def test_a_long_message_is_truncated_and_marked(self):
        """A container log tail must not flood the response unsignalled."""
        endpoint = _endpoint(
            "FAILED",
            [
                EndpointCondition(
                    type="Ready",
                    status="False",
                    reason="CrashLoopBackOff",
                    message="Traceback " + "x" * 5000,
                )
            ],
        )

        detail = format_endpoint_detail(endpoint)

        assert "… (truncated)" in detail
        assert "CrashLoopBackOff" in detail, "the reason must survive truncation"
        # The clip applies per condition line, not to the whole document. The
        # budget covers the condition text; the "- " bullet is added after.
        condition_line = next(
            line for line in detail.splitlines() if line.startswith("- Ready:")
        )
        budget = len("- ") + MAX_CONDITION_MESSAGE_CHARS + len("… (truncated)")
        assert len(condition_line) <= budget


class TestPodDiagnosticsSeparateTheAmbiguousCases:
    """``MinimumReplicasUnavailable`` covers three different failures.

    Every test here uses the same ISVC-level conditions — the ones a real
    model-backed deploy failure produced — and differs only in pod state, because
    that is exactly the information the conditions cannot carry.
    """

    MIN_REPLICAS = [
        EndpointCondition(
            type="Ready",
            status="False",
            reason="MinimumReplicasUnavailable",
            message="Deployment does not have minimum availability.",
        )
    ]

    def _with_pods(self, pods: list[PodDiagnostic]) -> InferenceEndpoint:
        endpoint = _endpoint("FAILED", self.MIN_REPLICAS)
        endpoint.pod_diagnostics = pods
        return endpoint

    def test_still_pulling_reads_as_progress(self):
        endpoint = self._with_pods([
            PodDiagnostic(
                name="mlops-serve-vessel-predictor-abc",
                phase="Pending",
                containers=[
                    ContainerDiagnostic(
                        name="kserve-container",
                        state="waiting",
                        reason="ContainerCreating",
                    )
                ],
            )
        ])

        detail = format_endpoint_detail(endpoint)

        assert "## Predictor Pods" in detail
        assert "ContainerCreating" in detail

    def test_failed_artifact_download_names_the_init_container(self):
        """A pod stuck in storage-initializer never reaches the predictor.

        Labelling it as an initContainer is what tells a reader the model URI is
        the problem and not the serving code.
        """
        endpoint = self._with_pods([
            PodDiagnostic(
                name="mlops-serve-vessel-predictor-abc",
                phase="Pending",
                containers=[
                    ContainerDiagnostic(
                        name="storage-initializer",
                        is_init=True,
                        state="terminated",
                        reason="Error",
                        exit_code=1,
                        message="Failed to fetch model: 403 Forbidden",
                    )
                ],
                logs="RuntimeError: Failed to fetch model",
            )
        ])

        detail = format_endpoint_detail(endpoint)

        assert "initContainer storage-initializer" in detail
        assert "403 Forbidden" in detail
        assert "RuntimeError: Failed to fetch model" in detail

    def test_crash_loop_reports_the_exit_code_and_its_meaning(self):
        """139 is the failure the predictor image's Python pin exists to prevent.

        Naming it is the difference between "the pod restarted" and "the
        cloudpickled model was built by a different CPython minor".
        """
        endpoint = self._with_pods([
            PodDiagnostic(
                name="mlops-serve-vessel-predictor-abc",
                phase="Running",
                containers=[
                    ContainerDiagnostic(
                        name="kserve-container",
                        state="waiting",
                        reason="CrashLoopBackOff",
                        restart_count=4,
                        exit_code=139,
                    )
                ],
            )
        ])

        detail = format_endpoint_detail(endpoint)

        assert "CrashLoopBackOff" in detail
        assert "exit=139" in detail
        assert "SIGSEGV" in detail
        assert "restarts=4" in detail

    def test_unschedulable_pod_says_it_has_no_containers(self):
        """A pod with no container statuses is a scheduling failure, not a crash."""
        endpoint = self._with_pods([
            PodDiagnostic(name="mlops-serve-vessel-predictor-abc", phase="Pending")
        ])

        detail = format_endpoint_detail(endpoint)

        assert "not scheduled onto a node" in detail

    def test_a_long_log_keeps_the_end(self):
        """A traceback is at the tail. Clipping the tail loses the exception."""
        endpoint = self._with_pods([
            PodDiagnostic(
                name="mlops-serve-vessel-predictor-abc",
                phase="Running",
                logs="boot\n" * 5000 + "ValueError: the actual problem",
            )
        ])

        detail = format_endpoint_detail(endpoint)

        assert "ValueError: the actual problem" in detail
        assert "earlier output truncated" in detail
        log_block = detail.split("```")[1]
        assert len(log_block) <= MAX_LOG_CHARS + len(
            "\n… (earlier output truncated)\n\n"
        )

    def test_a_diagnostics_failure_is_reported_not_hidden(self):
        """Silence would read as "pods are fine", which is a different answer."""
        endpoint = _endpoint("FAILED", self.MIN_REPLICAS)
        endpoint.diagnostics_error = "HTTPStatusError: 403 Forbidden"

        detail = format_endpoint_detail(endpoint)

        assert "## Predictor Pods" in detail
        assert "Could not read: HTTPStatusError: 403 Forbidden" in detail

    def test_no_pod_section_when_diagnostics_were_not_collected(self):
        """An empty list means "not collected", so nothing is claimed about pods."""
        detail = format_endpoint_detail(_endpoint("FAILED", self.MIN_REPLICAS))
        assert "## Predictor Pods" not in detail

    @pytest.mark.parametrize(
        ("containers", "cause"),
        [
            ([], "unscheduled"),
            (
                [
                    ContainerDiagnostic(
                        name="kserve-container",
                        state="waiting",
                        reason="CrashLoopBackOff",
                        restart_count=4,
                    )
                ],
                "crashed",
            ),
            (
                [
                    ContainerDiagnostic(
                        name="storage-initializer",
                        is_init=True,
                        state="terminated",
                        reason="Error",
                        restart_count=2,
                    ),
                    ContainerDiagnostic(
                        name="kserve-container", state="waiting", reason="PodInit"
                    ),
                ],
                "starting",
            ),
            (
                [
                    ContainerDiagnostic(
                        name="kserve-container",
                        state="waiting",
                        reason="ContainerCreating",
                    )
                ],
                "starting",
            ),
        ],
        ids=["no-node", "crash-loop", "artifact-download-failing", "pulling"],
    )
    def test_the_head_says_whether_the_predictor_ran(self, containers, cause):
        """The conditions are identical, so only this tells code from capacity."""
        endpoint = self._with_pods([
            PodDiagnostic(
                name="mlops-serve-vessel-predictor-abc",
                phase="Pending" if not containers else "Running",
                containers=containers,
            )
        ])

        head = json.loads(format_endpoint_detail(endpoint).split("\n", 1)[0])

        assert head["not_ready_cause"] == cause

    def test_the_head_claims_no_cause_without_pod_states(self):
        endpoint = _endpoint("FAILED", self.MIN_REPLICAS)

        head = json.loads(format_endpoint_detail(endpoint).split("\n", 1)[0])

        assert head["not_ready_cause"] is None


class TestHealthyEndpointStaysQuiet:
    """A READY endpoint has nothing to explain."""

    def test_no_conditions_section_when_ready(self):
        endpoint = _endpoint("READY", [EndpointCondition(type="Ready", status="True")])
        assert "## Conditions" not in format_endpoint_detail(endpoint)

    def test_ready_with_an_unsatisfied_condition_stays_quiet(self):
        """In RawDeployment mode a READY ISVC can carry an unsatisfied
        ``IngressReady``. Reporting it would flag a scary non-problem on a working
        endpoint, which is how a diagnostic becomes noise people learn to skip."""
        endpoint = _endpoint(
            "READY",
            [
                EndpointCondition(type="Ready", status="True"),
                EndpointCondition(
                    type="IngressReady", status="False", reason="NotConfigured"
                ),
            ],
        )

        detail = format_endpoint_detail(endpoint)

        assert "## Conditions" not in detail
        assert "NotConfigured" not in detail


class TestFormatEndpointDetail:
    """The detail view leads with a machine-readable JSON line.

    The SDK's deploy-readiness wait parses that first line for
    ``ready``/``status``/``url`` instead of scraping Markdown.
    """

    def test_first_line_is_json_with_readiness(self):
        ep = InferenceEndpoint(
            name="mlops-serve-quake",
            model_name="quake",
            status="READY",
            url="http://quake.svc",
            framework="sklearn",
        )
        out = format_endpoint_detail(ep)
        head = json.loads(out.split("\n", 1)[0])
        assert head["endpoint_name"] == "mlops-serve-quake"
        assert head["status"] == "READY"
        assert head["ready"] is True
        assert head["url"] == "http://quake.svc"

    def test_not_ready_endpoint_carries_cause(self):
        ep = InferenceEndpoint(
            name="mlops-serve-quake",
            model_name="quake",
            status="FAILED",
            url=None,
            status_reason="PredictorConfigurationReady",
            status_message="model artifact failed to load",
        )
        out = format_endpoint_detail(ep)
        head = json.loads(out.split("\n", 1)[0])
        assert head["ready"] is False
        assert head["status_message"] == "model artifact failed to load"
        # And it's surfaced in the human-readable body too.
        assert "Not ready:" in out
        assert "failed to load" in out


class TestServingImages:
    """The head names the image digest every predictor container serves from."""

    def test_the_head_lists_each_predictor_container_but_no_init_container(self):
        """A serving replica and one still starting: READY needs only one."""
        endpoint = _endpoint("READY", [EndpointCondition(type="Ready", status="True")])
        endpoint.pod_diagnostics = [
            PodDiagnostic(
                name=f"mlops-serve-vessel-predictor-{n}",
                phase="Running" if started else "Pending",
                containers=[
                    ContainerDiagnostic(
                        name="storage-initializer",
                        is_init=True,
                        image="kserve/storage-initializer:v0.21.0",
                        image_id="sha256:init",
                    ),
                    ContainerDiagnostic(
                        name="kserve-container",
                        ready=started,
                        image="fangorn-predictor:dev",
                        image_id=f"sha256:{n}" if started else "",
                    ),
                ],
            )
            for n, started in (("a", True), ("b", False))
        ]

        out = format_endpoint_detail(endpoint)
        head = json.loads(out.split("\n", 1)[0])

        assert head["serving_images"] == [
            {
                "pod": "mlops-serve-vessel-predictor-a",
                "container": "kserve-container",
                "image": "fangorn-predictor:dev",
                "image_id": "sha256:a",
                "ready": True,
            },
            {
                "pod": "mlops-serve-vessel-predictor-b",
                "container": "kserve-container",
                "image": "fangorn-predictor:dev",
                "image_id": "",
                "ready": False,
            },
        ]
        assert "diagnostics_error" not in head
        assert (
            "- mlops-serve-vessel-predictor-a/kserve-container: "
            "fangorn-predictor:dev (sha256:a; serving)"
        ) in out
        assert (
            "- mlops-serve-vessel-predictor-b/kserve-container: "
            "fangorn-predictor:dev (not started yet; not serving)"
        ) in out

    def test_the_head_says_why_there_are_none(self):
        endpoint = _endpoint("READY", [EndpointCondition(type="Ready", status="True")])
        endpoint.diagnostics_error = "HTTPStatusError: 403 Forbidden"

        head = json.loads(format_endpoint_detail(endpoint).split("\n", 1)[0])

        assert head["serving_images"] == []
        assert head["diagnostics_error"] == "HTTPStatusError: 403 Forbidden"
