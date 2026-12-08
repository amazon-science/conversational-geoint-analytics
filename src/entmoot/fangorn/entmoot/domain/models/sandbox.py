"""Sandbox domain models.

Value-objects describing how code runs in the sandbox: config and allowed
modules. These are pure domain types — no infrastructure deps — so both the
application layer (executors) and the infrastructure layer (interpreter,
tool) depend on them without crossing layers the wrong way.
"""

from enum import Enum, StrEnum

from pydantic import BaseModel, Field


class SandboxMode(str, Enum):
    """Sandbox isolation mode for InProcessCodeExecutor."""

    UNRESTRICTED = "unrestricted"
    CONTAINER = "container"


class TurnStop(StrEnum):
    """Why an agent's sandbox ends its turn early; the turn's ``stop_reason``."""

    TOOL_BUDGET_EXHAUSTED = "tool_budget_exhausted"
    BUILD_STILL_RUNNING = "build_still_running"


class AllowedModule(BaseModel):
    """Configuration for an allowed Python module."""

    name: str = Field(description="Module name to allow")
    alias: str | None = Field(default=None, description="Import alias")


def _stdlib_sandbox_modules() -> list[AllowedModule]:
    """The stdlib module allow-list shared by every sandbox preset.

    One definition so the chat and data-science sandboxes cannot silently
    diverge; each entry is audited per the ``SandboxConfig`` rule.
    """
    return [
        AllowedModule(name="json"),
        AllowedModule(name="math"),
        AllowedModule(name="datetime"),
        AllowedModule(name="re"),
        AllowedModule(name="time"),
        AllowedModule(name="statistics"),
        AllowedModule(name="collections"),
        AllowedModule(name="traceback"),
        AllowedModule(name="pprint"),
        AllowedModule(name="itertools"),
    ]


class SandboxConfig(BaseModel):
    """Configuration for the code execution sandbox.

    The import guard screens only a module's top-level name, so allowing a
    module allows everything reachable from it. Each ``allowed_modules`` entry is
    audited for an I/O or eval handle, not just its own API — which is why ``io``
    and ``dataclasses`` are refused (see the sandbox module tests).
    """

    mode: SandboxMode = Field(
        default=SandboxMode.UNRESTRICTED,
        description="Sandbox isolation mode",
    )
    allowed_modules: list[AllowedModule] = Field(
        default_factory=_stdlib_sandbox_modules,
        description="Modules available for import",
    )
    max_execution_time_ms: int = Field(
        default=30000,
        ge=100,
        le=3600000,
        description="Maximum execution time in milliseconds (max 1 hour)",
    )
    max_output_size: int = Field(
        default=1024 * 1024,
        description="Maximum output size in bytes",
    )
    workspace_path: str | None = Field(
        default=None,
        description="Workspace directory path",
    )

    @classmethod
    def for_data_science(cls, max_execution_time_ms: int = 600_000) -> "SandboxConfig":
        """Sandbox preset for data-science workloads.

        Adds numpy/pandas/sklearn/shapely/geopandas to the stdlib
        defaults; the 10-minute execution budget covers full model training loops.
        Each is audited for the handles this guard cannot screen — a removed
        builtin handed back through a module attribute — which is what rules out
        ``io`` and ``dataclasses``. Note that module choice is not the egress
        boundary: ``geopandas`` reads remote URLs, and the worker NetworkPolicy
        allows outbound 443 to any host.
        """
        return cls(
            max_execution_time_ms=max_execution_time_ms,
            allowed_modules=[
                *_stdlib_sandbox_modules(),
                AllowedModule(name="numpy", alias="np"),
                AllowedModule(name="pandas", alias="pd"),
                AllowedModule(name="sklearn"),
                AllowedModule(name="shapely"),
                AllowedModule(name="geopandas", alias="gpd"),
            ],
        )
