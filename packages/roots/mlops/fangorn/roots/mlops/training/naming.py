"""Unique KServe endpoint naming.

Each deploy creates a fresh InferenceService with a unique name
(prefix + kebab-cased capability name + 6-char uuid suffix). The stable
identity is the capability row in Postgres — endpoints are disposable
infrastructure, reclaimed on teardown.

This avoids 409 conflicts on concurrent deploys and eliminates the need
to PUT-update existing ISVCs when retraining.
"""

from __future__ import annotations

import re
import uuid

_PREFIX = "mlops-serve-"
_SUFFIX_LEN = 7  # hyphen + 6 hex chars
# KServe appends ``-predictor-xxxxxxxxxx`` (roughly 20 chars of suffix)
# when generating the predictor Deployment label. 63 (K8s label cap) -
# ~20 suffix chars leaves 43 for the ISVC name. 39 is the conservative
# cap we've been using; keep it.
_MAX_ISVC_NAME_LEN = 39

# Capability names allow ``[A-Za-z0-9_.-]`` (matches the DB constraint
# on ``xylem.mcp_tools.name``). K8s resource names are restricted to
# ``[a-z0-9-]`` plus start-with-letter, end-with-alphanumeric.
_KEBAB_ALLOWED = re.compile(r"[^a-z0-9-]")


def endpoint_name_for(capability_name: str) -> str:
    """Return a unique KServe InferenceService name for a deployment.

    Rules:
        - Prefix is always ``mlops-serve-`` (this is how roots-mlops-kserve
          and the teardown helpers identify platform-owned endpoints).
        - The capability name is kebab-cased (underscores and dots →
          hyphens; uppercase → lowercase).
        - A 6-char hex suffix ensures uniqueness.
        - Result is capped at :data:`_MAX_ISVC_NAME_LEN`.

    Raises:
        ValueError: If ``capability_name`` is empty or produces an
            empty kebab name after sanitization.
    """
    if not capability_name or not capability_name.strip():
        raise ValueError("capability_name must be non-empty")

    lowered = capability_name.strip().lower()
    kebab = _KEBAB_ALLOWED.sub("-", lowered.replace("_", "-").replace(".", "-"))
    kebab = re.sub(r"-+", "-", kebab).strip("-")
    if not kebab:
        raise ValueError(
            f"capability_name {capability_name!r} produces no valid "
            "kebab-case characters"
        )

    suffix = uuid.uuid4().hex[:6]
    budget = _MAX_ISVC_NAME_LEN - len(_PREFIX) - _SUFFIX_LEN
    return f"{_PREFIX}{kebab[:budget]}-{suffix}".rstrip("-")


def is_platform_owned_endpoint(endpoint_name: str) -> bool:
    """Return True if ``endpoint_name`` follows the platform convention.

    Teardown uses this to distinguish platform-produced endpoints from
    hand-deployed ones, which it must not touch.
    """
    return endpoint_name.startswith(_PREFIX)
