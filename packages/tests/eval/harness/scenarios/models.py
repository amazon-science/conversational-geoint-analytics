"""Scenario data model for agent evaluation."""

from typing import Any

from pydantic import BaseModel, Field


class EvalScenario(BaseModel):
    """A single evaluation scenario loaded from a YAML dataset."""

    id: str = Field(description="Unique scenario identifier")
    name: str = Field(description="Human-readable name")
    query: str = Field(description="User query to send to the agent")
    turns: list[str] = Field(
        default_factory=list,
        description=(
            "Multi-turn conversation. When set, each string is a sequential user "
            "message in one session (history accumulates); the final turn is "
            "scored. When empty, the single `query` is used."
        ),
    )
    category: str = Field(default="general", description="Scenario category")
    difficulty: str = Field(default="medium", description="easy/medium/hard")
    tier: int = Field(default=1, description="Difficulty tier (1=basic, 4=hardest)")
    tags: list[str] = Field(default_factory=list)
    topology: str | None = Field(
        default=None,
        description=(
            "Agent-shape label carried onto results for grouping "
            "(e.g. single-ml). None = unlabelled."
        ),
    )
    prompt_level: str = Field(
        default="L1",
        description="Prompt detail level (L1=minimal, L2=detailed, L3=full guidance)",
    )
    expected_tools: list[str] = Field(
        default_factory=list, description="Tool names expected to be called"
    )
    expected_output_keywords: list[str] = Field(
        default_factory=list, description="Keywords expected in the answer"
    )
    expected_trajectory: list[str] = Field(
        default_factory=list, description="Ordered tool call sequence"
    )
    ground_truth: dict[str, Any] = Field(
        default_factory=dict,
        description="Ground truth for scoring (e.g. expected detections, correct answers)",
    )
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvalDataset(BaseModel):
    """A collection of scenarios loaded from a YAML file."""

    name: str = Field(description="Dataset identifier")
    description: str = Field(default="")
    version: str = Field(default="1.0")
    scenarios: list[EvalScenario] = Field(default_factory=list)
