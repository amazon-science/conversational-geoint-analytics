"""Content labels for MCP tool output classification."""

from __future__ import annotations

from enum import Enum
from typing import Any


class ContentLabels(str, Enum):
    """Standard labels for MCP tool output content.

    Used in MCP TextContent annotations to signal output type to the gateway.
    The gateway uses these labels to determine how to handle tool results:
    - DATASET: Register as a workspace object (datasets, plans, any persistent artifact)
    - PREVIEW: A bounded, assistant-facing preview of a result (e.g. a few
      sample rows). When the gateway persists a dataset it replaces the raw
      payload with a compact receipt; PREVIEW-labeled blocks are the one part
      of the original output it keeps, so the agent sees the values it
      produced instead of only a reference. This is opt-in by construction:
      the gateway keeps a block iff it carries this label, so an unlabeled
      raw dump is always stripped regardless of size.
    - DATA: The tool's FULL result rows as a JSON array of TABULAR records
      (``[{column: value, ...}, ...]``), for the code-native SDK to build a
      DataFrame from directly — so ``analytics.sql`` hands back a real DataFrame
      in ONE call instead of a second read-back. The tabular shape is the wire
      contract, not just a convention: consumers do ``pd.DataFrame(records)``.
      A future non-tabular producer needs a shape discriminator on the block,
      NOT this same label — nothing here declares the payload's shape.
      Machine-facing, not assistant-facing: the gateway carries the rows on
      ``ToolInvocationResult.data``, which ``to_serializable()`` merges onto what
      the SDK reads, and STRIPS the block from the content sent to the LLM and
      from the persisted catalogue record — so the rows reach the sandbox
      variable, never the model's context or the DAG store. Distinct from
      PREVIEW (a small, human-readable sample kept in context).
    - STATUS: Status/progress message (pass through, no persistence)
    - ERROR: Error information (pass through, no persistence)
    """

    DATASET = "dataset"
    PREVIEW = "preview"
    DATA = "data"
    STATUS = "status"
    ERROR = "error"

    @classmethod
    def of(cls, content: Any) -> ContentLabels | None:
        """Read the label a content block carries, if it carries a known one.

        Both the gateway's persistence routing and its content conversion
        dispatch on this, so it is a factory on the labels themselves rather
        than a helper beside either consumer. A block with no annotations, no
        label, or a label outside this enum is unlabeled as far as the gateway
        is concerned, so all three answer ``None``.
        """
        annotations = getattr(content, "annotations", None)
        label = getattr(annotations, "label", None) if annotations else None
        try:
            return cls(label)
        except ValueError:
            return None
