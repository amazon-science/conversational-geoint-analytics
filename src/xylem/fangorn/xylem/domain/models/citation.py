"""Citation resolution value objects.

The deploy-tunable caps on a ResolveCitations call and the result of tracing a
dataset's lineage back to a document extraction. The rules that use them live in
``fangorn.xylem.application.use_cases.citations``.
"""

from pydantic import BaseModel, Field

from fangorn.heartwood.models import XylemConfig
from fangorn.xylem.domain.models.dataset import WorkspaceObjectMeta


def _config_default(name: str) -> int:
    """A ``XylemConfig`` field's default, so the two cannot drift."""
    return XylemConfig.model_fields[name].default


class CitationLimits(BaseModel, frozen=True):
    """The deploy-tunable caps on one ResolveCitations call.

    Each mirrors a ``XylemConfig`` field; ``XylemResources`` builds this from the
    deployment's config, and the defaults are the config's own.
    """

    max_citations_per_call: int = Field(
        default_factory=lambda: _config_default("max_citations_per_call"),
        gt=0,
        description="Most block ids one call accepts",
    )
    max_citation_text_chars: int = Field(
        default_factory=lambda: _config_default("max_citation_text_chars"),
        gt=0,
        description="Longest block text kept on a citation",
    )
    max_lineage_depth: int = Field(
        default_factory=lambda: _config_default("max_citation_lineage_depth"),
        gt=0,
        description="Derivation steps followed to find the extraction",
    )
    max_lineage_nodes: int = Field(
        default_factory=lambda: _config_default("max_citation_lineage_nodes"),
        gt=0,
        description="Datasets looked at while tracing to the extraction",
    )

    @classmethod
    def from_config(cls, config: XylemConfig) -> "CitationLimits":
        """The limits a deployment's ``XylemConfig`` sets."""
        return cls(
            max_citations_per_call=config.max_citations_per_call,
            max_citation_text_chars=config.max_citation_text_chars,
            max_lineage_depth=config.max_citation_lineage_depth,
            max_lineage_nodes=config.max_citation_lineage_nodes,
        )


class ExtractionTrace(BaseModel):
    """What walking a dataset's lineage toward a document extraction found.

    ``roots`` empty has three different causes, and the agent needs to be told
    which: there is no extraction behind the dataset, the walk stopped at a cap
    before it could tell, or parents could not be read.
    """

    roots: list[WorkspaceObjectMeta] = Field(default_factory=list)
    truncated: bool = Field(
        default=False,
        description="A depth or node cap stopped the walk with parents unexplored",
    )
    unreadable: bool = Field(
        default=False,
        description="Some parents could not be read (deleted, or not readable here)",
    )


__all__ = ["CitationLimits", "ExtractionTrace"]
