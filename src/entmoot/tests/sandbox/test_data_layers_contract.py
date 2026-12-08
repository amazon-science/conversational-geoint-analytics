"""Unit contract for the SDK's tool_group constants.

``data.sources`` / ``capabilities`` enumeration filters tools on a structural
``tool_group`` literal (``_DATA_SOURCE_TOOL_GROUP`` / ``_CAPABILITY_TOOL_GROUP``).
Those literals must match the ``tool_group`` the platform stamps on the servers;
if either side drifts, enumeration SILENTLY returns empty and the agent can't
find any external sources / capabilities.

This is the UNIT half of that contract: the SDK constants exist and hold the
expected, distinct values. The RUNTIME half — that the deployed servers are
actually tagged with these groups — is verified against the live gateway in
``packages/tests/integration/components/xylem/test_tool_group_contract.py``
(enumerating ``GET /gateway/tools?tool_group=...``), rather than by parsing the
helm chart's configmap file from here. Reaching across the repo into the
infrastructure chart from the SDK's own unit suite coupled these tests to the
chart's template layout; the value the constants must match is a *runtime*
property, so it's asserted at runtime. See #593 and the MR-376 review.
"""

from __future__ import annotations

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    _CAPABILITY_TOOL_GROUP,
    _DATA_SOURCE_TOOL_GROUP,
)


def test_tool_group_constants_have_expected_values():
    """The SDK filters on these exact literals — the integration test asserts
    the deployed servers carry the same ones. Pin the values so a rename here
    can't silently diverge from the chart without a test change."""
    assert _DATA_SOURCE_TOOL_GROUP == "data-layers"
    assert _CAPABILITY_TOOL_GROUP == "capabilities"


def test_tool_group_constants_are_distinct():
    """data.sources and capabilities must enumerate disjoint sets — a shared
    literal would cross-contaminate the two namespaces."""
    assert _DATA_SOURCE_TOOL_GROUP != _CAPABILITY_TOOL_GROUP
