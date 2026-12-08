"""Xylem workspace object models.

WorkspaceObjectMeta is a thin extension of heartwood's DatasetMetadata
that adds tool invocation context and LLM-readable info generation.
All capability properties (is_spatial, is_temporal, is_queryable,
table_name) live on the heartwood base.

"""

from textwrap import dedent

from pydantic import model_validator

from fangorn.heartwood.enums import DatasetStatus
from fangorn.heartwood.models import DatasetMetadata, ToolCall

__all__ = [
    "WorkspaceObjectMeta",
]


class WorkspaceObjectMeta(DatasetMetadata):
    """Xylem catalogue entry for a workspace object.

    Adds tool invocation context and LLM-readable info to the
    heartwood DatasetMetadata base. Capability properties live on
    the base — this class only carries xylem-specific concerns.
    """

    tool_call: ToolCall | None = None
    info: str | None = None

    def _generate_info(self) -> str:
        info = dedent(
            f"""
        <id>{self.id}</id>
        <structure>{self.structure.value}</structure>
        <title>{self.title}</title>
        <status>{self.status.value}</status>
        """.strip()
        )
        if self.description:
            info += f"\n<description>{self.description}</description>"
        if self.status == DatasetStatus.FAILED and self.error_message:
            info += f"\n<error>{self.error_message}</error>"
        if self.mime_type:
            info += f"\n<mime_type>{self.mime_type}</mime_type>"
        if self.language:
            info += f"\n<language>{self.language}</language>"
        return info

    @model_validator(mode="after")
    def fill_info(self) -> "WorkspaceObjectMeta":
        if not self.info:
            self.info = self._generate_info()
        return self
