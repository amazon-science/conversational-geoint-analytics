"""Capability dimensional capability."""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import Field, field_validator

from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.models.dimensions.base import DimensionInfo, Hint

# MCP tool names allow letters, digits, underscore, hyphen. No dots
# (dots are the server_id/tool_name separator in qualified names).
_MCP_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


# Canonical instruction sections. Keep the set small and stable — every
# Fangorn-aware consumer (Aspen plan author, chat agent, the future
# steward) relies on these headings to locate the semantics they need.
# The shape is markdown-style H2 headings ("## Section name") so the
# instructions stay readable as plain text.
INSTRUCTION_SECTIONS: tuple[str, ...] = (
    "Data sources",
    "Preprocessing",
    "Invocation",
    "Caveats",
)

# Allow optional leading whitespace — LLM-authored markdown often
# carries a little indentation without semantic meaning.
_SECTION_HEADER_RE = re.compile(r"^[ \t]*##\s+(.+?)\s*$", re.MULTILINE)


def parse_instruction_sections(instructions: str) -> dict[str, str]:
    """Parse structured sections out of a capability's ``instructions``.

    Returns a dict mapping each recognised section heading to its body.
    Callers that want a specific section ask for it by name; callers
    that don't care about structure just read ``instructions`` as-is.
    Unknown headings are preserved (so agents can add extra sections
    without breaking parsing).

    Malformed or empty instructions produce an empty dict — never
    raises. The goal is "no friction on the read path"; the registration
    validator is what nudges the agent to include the canonical sections.
    """
    if not instructions:
        return {}
    sections: dict[str, str] = {}
    matches = list(_SECTION_HEADER_RE.finditer(instructions))
    if not matches:
        return {}
    for i, match in enumerate(matches):
        heading = match.group(1).strip()
        body_start = match.end()
        body_end = matches[i + 1].start() if i + 1 < len(matches) else len(instructions)
        body = instructions[body_start:body_end].strip()
        sections[heading] = body
    return sections


def missing_instruction_sections(instructions: str) -> list[str]:
    """Return canonical sections absent from ``instructions``.

    Used by :meth:`CapabilityInfo.model_post_init` to emit a soft
    deprecation warning (not a rejection) when agents skip structure.
    The full capability still registers — the missing-section list is
    advisory feedback so the agent can be nudged to do better.
    """
    present = set(parse_instruction_sections(instructions).keys())
    return [s for s in INSTRUCTION_SECTIONS if s not in present]


class CapabilityInfo(DimensionInfo):
    """Capability dimension — a deployed KServe endpoint registered as an MCP tool.

    A capability is what an analyst (or downstream agent, or scheduled script)
    sees in their tool menu: a named, schema-typed inference endpoint.
    The weights live in MLflow and the endpoint lives in KServe; what's
    catalogued here is the public interface — name, schemas, description,
    instructions — plus the pointers needed to route an invocation.

    Fields split along the standard dimension pattern (same as
    :class:`ModelInfo`):

    - **``Hint`` (structural identifiers).** ``name``, ``endpoint_name``,
      ``model_name``, ``model_ref``. Persisted to Xylem's JSONB so
      catalogue queries can filter capabilities without reaching into
      MLflow or KServe. ``name`` is the lineage identifier that binds
      successive re-registrations of the same capability.
    - **Dense (data-derived).** ``description``, ``instructions``,
      ``input_schema``, ``output_schema``, ``dataset_ids``. The agent
      writes these once at registration; they travel with the full
      ``WorkspaceObject`` and are fetched by the roots-mlops-capabilities
      server when it materializes the MCP tool definition.

    Correlation on the capability axis is by lineage — see
    :meth:`overlaps`. Cross-axis correlation (e.g. a capability trained
    on California data) travels through companion dimensions on the
    same ``WorkspaceObject`` (attach ``SpatialInfo``).

    Dense fields default to empty so :meth:`to_hint` can round-trip
    the model using only ``Hint``-annotated values (see
    :class:`ModelInfo` for the same pattern). Populating the dense
    fields is enforced at the registration-tool boundary, not on the
    Pydantic model itself.
    """

    name: Annotated[str, Hint] = Field(
        description=(
            "Short identifier. Becomes the MCP tool name "
            "(``roots-mlops-capabilities_{name}``) and the lineage identifier "
            "across re-registrations."
        ),
    )
    endpoint_name: Annotated[str, Hint] = Field(
        description="KServe InferenceService name (e.g. ``mlops-serve-abc``).",
    )
    model_name: Annotated[str, Hint] = Field(
        description="KServe model name used in the inference URL path.",
    )
    model_ref: Annotated[str | None, Hint] = Field(
        default=None,
        description=(
            "WorkspaceObject ID of the underlying ``ModelInfo``-bearing "
            "object (the training artifact)."
        ),
    )
    description: str = Field(
        default="",
        description="Plain-text: what the capability predicts, strengths, caveats.",
    )
    instructions: str = Field(
        default="",
        description=(
            "Plain-text usage guide for callers. Stays human-readable, but "
            "follows a structured convention so Fangorn-aware consumers "
            "(script authors, chat agents, the steward) can parse "
            "semantics out of it without a separate schema.\n\n"
            "Canonical sections (H2 markdown headings):\n"
            "  ## Data sources  — which registered datasets feed which "
            "features, by dataset_id.\n"
            "  ## Preprocessing — transforms per feature "
            "(NULL handling, encoding, scaling).\n"
            "  ## Invocation    — realtime vs. batch guidance "
            "(Spark UDF, DuckDB, chat-agent single-row).\n"
            "  ## Caveats       — training window, input-range "
            "expectations, known failure modes.\n\n"
            "``input_schema`` declares shape; this field declares "
            "provenance, transforms, and consumption patterns. Together "
            "they are the full contract a caller needs."
        ),
    )
    input_schema: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON Schema for endpoint inputs (dense, sourced at registration).",
    )
    output_schema: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON Schema for the prediction response (dense).",
    )
    dataset_ids: list[str] = Field(
        default_factory=list,
        description="WorkspaceObject IDs of datasets used to train the model.",
    )
    # ``kind`` picks the adapter that turns an MCP tool invocation into the wire
    # payload the underlying KServe runtime expects (and back). See
    # :mod:`fangorn.roots.mlops.common.capability_transport` for the adapter registry and
    # per-kind contracts.
    kind: Annotated[CapabilityKind, Hint] = Field(
        default=CapabilityKind.TABULAR,
        description=(
            "Transport kind — selects the wire adapter between the MCP "
            "tool surface and the KServe predictor. See "
            ":class:`fangorn.heartwood.enums.CapabilityKind`."
        ),
    )
    # The transport synthesises a type-correct placeholder from the schema by
    # default: zeros for numerics, first enum value for strings, a zero-filled
    # array of the declared tensor rank, a 16-byte blob for bytes. Override when
    # the endpoint enforces a value constraint the signature can't express (a
    # fixed string vocabulary typed as plain ``string``, a tensor rank absent
    # from the ColSpec/TensorSpec shape, a preprocessor that rejects zeros).
    sample_input: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional override for the register-time smoke-test "
            "placeholder. The transport synthesises a default from "
            "``input_schema``; supply this to pin realistic values when "
            "the signature can't express a value constraint."
        ),
    )
    eval_metrics: dict[str, float] | None = Field(
        default=None,
        description=(
            "Post-deployment holdout metrics the agent measured after "
            "registering the capability (``accuracy``, ``f1``, "
            "``mean_anomaly_score``, etc.). Distinct from "
            ":attr:`ModelInfo.metrics`, which are training metrics "
            "captured by MLflow. ``None`` when evaluation was skipped."
        ),
    )

    @field_validator("name")
    @classmethod
    def _mcp_tool_name_safe(cls, v: str) -> str:
        """Reject names that would break MCP tool-name constraints."""
        if not v:
            raise ValueError("name must not be empty")
        if not _MCP_TOOL_NAME_RE.fullmatch(v):
            raise ValueError(
                "name must contain only letters, digits, underscores, and hyphens "
                f"(got {v!r})"
            )
        return v

    # No propagate() override: the capability axis has no ColumnBound
    # fields — its hints (name, endpoint) are identifiers, not column
    # bindings — so the base propagate() correctly drops it. A transform
    # of an endpoint's output is a table, not the registered capability.

    def overlaps(self, other: DimensionInfo) -> bool:
        """Two capabilities overlap when they share a name.

        A ``CapabilityInfo`` describes a single registered version of
        a deployed endpoint. Re-registration with the same name is how
        capabilities version — each registration produces a new
        ``WorkspaceObject`` pointing at a new ``ModelInfo``. They
        correlate along this axis by the registered ``name``: same
        name means the same capability in evolution.

        Mirrors :meth:`ModelInfo.overlaps` (lineage on
        ``registered_model_name``).
        """
        if not isinstance(other, CapabilityInfo):
            return False
        if not self.name or not other.name:
            return False
        return self.name == other.name

    @property
    def summary(self) -> str:
        return f"capability({self.name})"

    @property
    def instructions_sections(self) -> dict[str, str]:
        """Structured view of ``instructions`` keyed by section heading.

        Uses the canonical H2-markdown convention documented on the
        ``instructions`` field. A caller that wants the preprocessing
        guidance specifically does
        ``capability.instructions_sections.get("Preprocessing", "")`` —
        plain text inside, but retrievable without re-scanning the full
        free-form field.
        """
        return parse_instruction_sections(self.instructions)
