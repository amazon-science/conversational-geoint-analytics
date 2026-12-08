"""Object-level annotations for filtering and faceting (open set).

Annotations are distinct from FieldHints: annotations describe the
*object* ("this PDF mentions 12 vessels"), field hints describe
*columns* ("column mmsi is an entity identifier").
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class AnnotationNamespace(StrEnum):
    """Annotation key namespaces.

    Keys are namespaced by convention: ``tag``, ``label``,
    ``user:preference``.  The namespace is the part before the first
    ``:``, or the entire key if there's no ``:``.

    Mutable namespaces can be updated via the annotation PATCH endpoint.
    Immutable namespaces are managed internally and protected from mutation.

    Only namespaces with active producers belong here.
    """

    # --- Mutable (callers can set via PATCH) ---
    TAG = "tag"
    LABEL = "label"
    USER = "user"

    # --- Immutable (protected, managed internally) ---
    SYSTEM = "system"

    @classmethod
    def mutable(cls) -> set[AnnotationNamespace]:
        """Namespaces that callers can update via PATCH."""
        return {cls.TAG, cls.LABEL, cls.USER}

    @classmethod
    def is_mutable(cls, key: str) -> bool:
        """Check if an annotation key is in a mutable namespace."""
        ns = key.split(":")[0] if ":" in key else key
        try:
            return cls(ns) in cls.mutable()
        except ValueError:
            return False


class Annotation(BaseModel):
    """Object-level metadata for filtering and faceting.

    Open-ended key-value pairs that describe what the system knows
    about an object's content.  New keys appear when new enrichment
    agents are written — no code changes required.

    Keys are namespaced by convention: ``tag``, ``label``,
    ``user:preference``.  The UI builds faceted navigation from these.
    """

    key: str = Field(description="Namespaced key: tag, label, user:preference")
    value: str = Field(description="Label, count, or category")
    metadata: dict | None = Field(
        default=None,
        description="Optional provenance/quality context",
    )


class AnnotationPatch(BaseModel):
    """Single annotation upsert or deletion operation.

    Used by PATCH endpoints and ``merge_annotations`` to express intent:
    - ``value`` set → upsert the annotation
    - ``value`` is None → delete all annotations matching ``key``
    """

    key: str = Field(description="Namespaced key: tag, label, user:preference")
    value: str | None = Field(
        description="Value to set, or null to remove all annotations with this key"
    )


__all__ = ["Annotation", "AnnotationNamespace", "AnnotationPatch"]
