"""Endpoint display formatting.

Pure formatting — no MCP, no IO. Lives in ``services/`` so unit tests
don't need to import the server module or its lifespan machinery.
"""

from __future__ import annotations

import json

from fangorn.roots.mlops.kserve.models.inference import InferenceEndpoint

# Metadata keys hidden from endpoint display (internal plumbing).
HIDDEN_METADATA_KEYS = frozenset({"fangorn.execution_id"})

# Cap on a single condition message. Kubernetes messages are usually one line but
# can carry a whole container log tail; the point is to name the failure, not to
# flood a tool response an LLM has to read.
MAX_CONDITION_MESSAGE_CHARS = 600

# Cap on a pod's log tail. Generous compared to a condition message because this
# is where a Python traceback lands, and a traceback cut in half names the wrong
# frame.
MAX_LOG_CHARS = 4000


def format_metadata_key(key: str) -> str:
    """Format a ``fangorn.*`` metadata key for display."""
    return key.removeprefix("fangorn.").replace("_", " ").title()


def format_endpoint_list(endpoints: list[InferenceEndpoint]) -> str:
    """Render a list of endpoints as a Markdown summary."""
    status_icons = {"READY": "+", "PENDING": "~", "FAILED": "x", "UNKNOWN": "?"}
    lines = [f"# Model Endpoints ({len(endpoints)})\n"]
    for ep in endpoints:
        icon = status_icons.get(ep.status, "?")
        lines.append(f"[{icon}] **{ep.name}** — {ep.model_name}")
        lines.append(f"    Status: {ep.status} | Framework: {ep.framework}")
        if ep.model_version:
            lines.append(f"    Version: {ep.model_version}")
        if ep.url:
            lines.append(f"    URL: {ep.url}")
        for key, value in ep.model_metadata.items():
            if key in HIDDEN_METADATA_KEYS:
                continue
            lines.append(f"    {format_metadata_key(key)}: {value}")
        lines.append("")
    return "\n".join(lines)


def format_endpoint_detail(endpoint: InferenceEndpoint) -> str:
    """Render one endpoint's detailed view.

    The first line is a compact JSON object so machine callers (the SDK's
    deploy-readiness wait) can read ``ready``/``status``/``status_message``
    without scraping Markdown; the human-readable detail follows.
    """
    head = json.dumps({
        "endpoint_name": endpoint.name,
        "status": endpoint.status,
        "ready": endpoint.is_ready,
        "url": endpoint.url or "",
        "framework": endpoint.framework,
        "status_reason": endpoint.status_reason,
        "status_message": endpoint.status_message,
        "not_ready_cause": endpoint.not_ready_cause,
        "serving_images": endpoint.serving_images,
        **(
            {"diagnostics_error": endpoint.diagnostics_error}
            if endpoint.diagnostics_error
            else {}
        ),
    })
    lines = [head, "", f"# Endpoint: {endpoint.name}\n"]
    lines.append(f"**Status:** {endpoint.status}")
    lines.append(f"**Model:** {endpoint.model_name}")
    if endpoint.model_version:
        lines.append(f"**Version:** {endpoint.model_version}")
    lines.append(f"**Framework:** {endpoint.framework}")
    if endpoint.url:
        lines.append(f"**URL:** {endpoint.url}")
    if not endpoint.is_ready and (endpoint.status_reason or endpoint.status_message):
        detail = " — ".join(
            p for p in (endpoint.status_reason, endpoint.status_message) if p
        )
        lines.append(f"**Not ready:** {detail}")
    if endpoint.created_at:
        lines.append(f"**Created:** {endpoint.created_at.isoformat()}")
    if endpoint.model_metadata:
        lines.append("\n## Model Metadata")
        for key, value in endpoint.model_metadata.items():
            if key in HIDDEN_METADATA_KEYS:
                continue
            lines.append(f"**{format_metadata_key(key)}:** {value}")
    if endpoint.serving_images:
        lines.append("\n## Serving Images")
        for served in endpoint.serving_images:
            digest = served["image_id"] or "not started yet"
            serving = "serving" if served["ready"] else "not serving"
            lines.append(
                f"- {served['pod']}/{served['container']}: {served['image']} "
                f"({digest}; {serving})"
            )
    # Why it is not up, when it is not up. Only for a non-READY endpoint: a
    # healthy one has nothing to explain, and a READY InferenceService can still
    # carry an unsatisfied condition (e.g. IngressReady in RawDeployment mode)
    # that would read as a scary non-problem.
    if endpoint.status != "READY":
        unsatisfied = endpoint.unsatisfied_conditions
        lines.append("\n## Conditions")
        if unsatisfied:
            for condition in unsatisfied:
                lines.append(f"- {_truncate(condition.summary())}")
        else:
            # No conditions at all is itself the diagnosis: the controller has
            # not reconciled the ISVC yet, which reads very differently from a
            # condition that says the artifact download failed.
            lines.append(
                "- No status conditions reported — the InferenceService has not "
                "been reconciled by the KServe controller yet."
            )
        lines.extend(_pod_lines(endpoint))
    return "\n".join(lines)


def _pod_lines(endpoint: InferenceEndpoint) -> list[str]:
    """Render the predictor pods, one level below the conditions.

    Conditions collapse every pod-level problem into
    ``MinimumReplicasUnavailable``. This section is where the three cases that
    hides — still pulling, artifact download failed, crash-looping — become
    distinguishable, so it is written even when every container looks fine
    (a pod in ``Pending`` with no containers at all means unschedulable).
    """
    if endpoint.diagnostics_error:
        return [
            "\n## Predictor Pods",
            f"- Could not read: {endpoint.diagnostics_error}",
        ]
    if not endpoint.pod_diagnostics:
        return []

    lines = ["\n## Predictor Pods"]
    for pod in endpoint.pod_diagnostics:
        lines.append(f"- **{pod.name}** ({pod.phase})")
        if not pod.containers:
            # No container statuses on a pod that exists means the kubelet has
            # not accepted it — unschedulable, or still being admitted.
            lines.append("  - No container statuses yet (not scheduled onto a node)")
        for container in pod.containers:
            lines.append(f"  - {_truncate(container.summary())}")
        if pod.logs:
            lines.append(f"  - Log tail:\n```\n{_truncate_logs(pod.logs)}\n```")
    return lines


def _truncate(text: str) -> str:
    """Clip a condition line to :data:`MAX_CONDITION_MESSAGE_CHARS`, marking it."""
    if len(text) <= MAX_CONDITION_MESSAGE_CHARS:
        return text
    return text[:MAX_CONDITION_MESSAGE_CHARS] + "… (truncated)"


def _truncate_logs(text: str) -> str:
    """Clip a log tail to :data:`MAX_LOG_CHARS`, keeping the END.

    The opposite of :func:`_truncate`: a condition message leads with its point,
    a log ends with it. Dropping the head loses startup banners; dropping the
    tail loses the exception that killed the process.
    """
    if len(text) <= MAX_LOG_CHARS:
        return text
    return "… (earlier output truncated)\n" + text[-MAX_LOG_CHARS:]
