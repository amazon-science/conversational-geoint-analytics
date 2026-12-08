"""The build suite: submit a capability build, report on it, cancel it.

Pairs with ``infrastructure/sandbox/sdk/automl.py``. The suite turns tool
arguments into ``BuildService`` calls; the service owns every rule about which
build a call may see or change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from fangorn.entmoot.application.local_tools.results import err, ok
from fangorn.entmoot.domain.models.build import BuildSpec

_INVALID_SPEC = "The build spec is incomplete or invalid: "

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fangorn.entmoot.application.builds import BuildService
    from fangorn.entmoot.domain.models.build import BuildStatus
    from fangorn.heartwood import RequestContext
    from fangorn.heartwood.models import ToolInvocationResult


class AutomlToolSuite:
    """Serves the build verbs against the build service."""

    def __init__(self, builds: BuildService | None) -> None:
        """Create the suite.

        Args:
            builds: Build service. When None every verb is refused with an
                actionable error rather than silently doing nothing.
        """
        self._builds = builds

    def bindings(
        self,
    ) -> dict[str, Callable[..., Awaitable[ToolInvocationResult]]]:
        """Tool name -> the method serving it."""
        return {
            "entmoot-local_SubmitBuild": self.submit,
            "entmoot-local_GetBuildStatus": self.status,
            "entmoot-local_CancelBuild": self.cancel,
        }

    async def submit(
        self,
        args: dict[str, Any],
        context: RequestContext,
        execution_id: str | None = None,
    ) -> ToolInvocationResult:
        """Validate a build spec and queue it for the worker."""
        if self._builds is None:
            return _unavailable()
        try:
            spec = BuildSpec.model_validate(args.get("spec") or {})
        except ValidationError as e:
            return err(f"{_INVALID_SPEC}{_describe(e)}")
        envelope = spec.recipe.output_envelope_problem()
        if envelope:
            return err(f"{_INVALID_SPEC}recipe.output_schema: {envelope}")
        status = await self._builds.submit(spec, context, execution_id=execution_id)
        return ok(_view(status))

    async def status(
        self,
        args: dict[str, Any],
        context: RequestContext,
        execution_id: str | None = None,
    ) -> ToolInvocationResult:
        """Report a build, waiting for it to finish up to the service's cap."""
        if self._builds is None:
            return _unavailable()
        status = await self._builds.status(
            context,
            execution_id=execution_id,
            build_id=args.get("build_id") or None,
            wait_s=float(args.get("wait_s") or 0.0),
        )
        return ok(_view(status))

    async def cancel(
        self,
        args: dict[str, Any],
        context: RequestContext,
        execution_id: str | None = None,
    ) -> ToolInvocationResult:
        """Stop a build."""
        if self._builds is None:
            return _unavailable()
        status = await self._builds.cancel(
            context,
            execution_id=execution_id,
            build_id=args.get("build_id") or None,
        )
        return ok(_view(status))


def _unavailable() -> ToolInvocationResult:
    return err(
        "Capability builds are unavailable: no build service is configured.",
        "SERVER_UNREACHABLE",
    )


def _describe(error: ValidationError) -> str:
    """One line per problem, addressed by field path."""
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'spec'}: {item['msg']}"
        for item in error.errors(include_url=False)
    )


def _view(status: BuildStatus) -> dict[str, Any]:
    # The recipe is most of the payload, and no reader of a status needs its code.
    return status.model_dump(mode="json", exclude={"spec": {"recipe"}})


__all__ = ["AutomlToolSuite"]
