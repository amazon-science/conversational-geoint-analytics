"""SDK ``builds`` namespace — follow and stop this conversation's capability build.

The chat lead holds this; the model-builder it spawns holds ``automl``, which adds
``submit``. A build belongs to the conversation, so the lead sees the one its
subagent submitted without being handed an id:

    build = builds.status()   # waits a few seconds, then reports

Maps to (the agent never types these):
    builds.status(...) → entmoot-local_GetBuildStatus
    builds.cancel(...) → entmoot-local_CancelBuild

Both are served in-process by ``LocalToolHandler``.
"""

from __future__ import annotations

from typing import Any

from fangorn.entmoot.domain.local_tool_suites import (
    AUTOML_STATUS_INVOKE_TIMEOUT,
    tool_for,
)
from fangorn.entmoot.domain.models.build import BUILD_STATUS_DEFAULT_WAIT_S, BuildFailed
from fangorn.entmoot.domain.models.sandbox import TurnStop
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.results import BuildStatusResult

_STATUS_TOOL = tool_for("automl.status")
_CANCEL_TOOL = tool_for("automl.cancel")


class BuildsNamespace(SandboxNamespace):
    """SDK builds.* namespace — follow and cancel capability builds."""

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker
        # The build this agent found not done. Namespaces are built for one
        # turn, so a later turn can check it again.
        self._unfinished: str | None = None
        self._refused = False
        self._cluster_failure: str | None = None

    @property
    def cluster_failure(self) -> str | None:
        """The build this turn found failed because of the cluster, if any."""
        return self._cluster_failure

    def status(
        self,
        build_id: str | None = None,
        *,
        wait_s: float = BUILD_STATUS_DEFAULT_WAIT_S,
    ) -> BuildStatusResult:
        """Report a build, waiting up to ``wait_s`` seconds for it to finish.

        The default wait is 10 seconds. A build usually takes minutes, so it
        comes back not ``done``: tell the user what is running and end your
        turn. Checking that build again in the same turn raises, because a
        waiting turn holds a worker slot that a queued build may need, and
        checking it once more ends the turn. Pass ``wait_s=0`` for an
        immediate check.

        Args:
            build_id: The build to report. Defaults to this conversation's latest.
            wait_s: Seconds to wait for the build to finish.

        Raises:
            RuntimeError: This turn already found the build not done.
        """
        if self._unfinished and build_id in (None, self._unfinished):
            if self._refused:
                # The refusal did not end the turn, and each retry costs a
                # model round-trip, so the executor ends it.
                self._invoker.end_turn(TurnStop.BUILD_STILL_RUNNING)
            self._refused = True
            raise RuntimeError(
                f"Build {self._unfinished} was not done when this turn checked it, "
                "and checking again in the same turn only holds a worker slot. "
                "Tell the user where it stands and end your turn; a later turn "
                "can check it."
            )
        arguments: dict[str, Any] = {"wait_s": wait_s}
        if build_id:
            arguments["build_id"] = build_id
        result = BuildStatusResult.model_validate(
            self._invoker.invoke(
                _STATUS_TOOL, arguments, timeout=AUTOML_STATUS_INVOKE_TIMEOUT
            )
        )
        if not result.done:
            self._unfinished = result.build_id
        if isinstance(result.result, BuildFailed) and result.result.cluster:
            self._cluster_failure = result.build_id
        return result

    def cancel(self, build_id: str | None = None) -> BuildStatusResult:
        """Stop a build. A queued build ends at once; a running one at its next check.

        A running build cancels its training job and removes any endpoint it
        deployed. A build that has already registered its capability, or has
        otherwise finished, is left as it ended and reported that way.

        Args:
            build_id: The build to stop. Defaults to this conversation's latest.
        """
        arguments = {"build_id": build_id} if build_id else {}
        result = self._invoker.invoke(_CANCEL_TOOL, arguments)
        return BuildStatusResult.model_validate(result)


__all__ = ["BuildsNamespace"]
