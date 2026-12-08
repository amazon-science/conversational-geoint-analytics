"""Workers the chat lead spawns by name.

A named role fixes a worker's sandbox and instructions, so the lead hands it a
goal and nothing else. Every other worker is described per call by the lead.
"""

from __future__ import annotations

from fangorn.entmoot.domain.models.spawn import SpawnRole

MODEL_BUILDER = SpawnRole(
    name="model-builder",
    scopes=("workspace", "data", "analytics", "automl"),
    description=(
        "designs and submits ONE capability build for the goal. The platform "
        "then trains, deploys and registers it; follow it with builds.status(). "
        "Use it only as the automl skill directs. It is refused for the rest of "
        "a turn in which builds.status() reported a failure the cluster caused."
    ),
    brief=(
        "Your job is to design ONE capability build for the goal and hand it to "
        "the platform with automl.submit(...). You do not train, deploy or "
        "register anything yourself: the platform runs your spec, and the lead "
        "follows it with builds.status().\n"
        "  1. Activate the model-building skill and follow it.\n"
        "  2. Inspect the dataset named in your goal before writing any code.\n"
        "  3. Submit. If the spec is refused, fix what the error names and "
        "submit again.\n"
        "  4. Return as soon as the build is queued; do not wait for it.\n"
        "Finish with the build id, the capability name, the task type, the "
        "primary metric, and two sentences on the model and its features. If "
        "you could not submit, say what stopped you."
    ),
)

SPAWN_ROLES: dict[str, SpawnRole] = {MODEL_BUILDER.name: MODEL_BUILDER}

ROLE_ONLY_SCOPES: frozenset[str] = frozenset({"automl"})
"""Scopes a named role's worker may receive but a free-form worker may not.

Only the model-builder submits builds; a free-form worker holding ``automl``
would let the lead skip the role.
"""

__all__ = ["MODEL_BUILDER", "ROLE_ONLY_SCOPES", "SPAWN_ROLES"]
