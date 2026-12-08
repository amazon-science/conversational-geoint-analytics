"""Chat system prompt rendering.

The base prompt (``prompts/system.xml.j2``) carries the always-relevant
instructions: how the agent works (code-native), output priorities, and the
artifact/UIAction rules that apply to every turn. A platform admin can replace
it with an override template (``application/system_prompt``), which renders
with the same variables.

Domain playbooks that are NOT relevant every turn (spatial-temporal analytics,
script authoring) are *skills*, platform-managed and loaded on demand by the
Strands ``AgentSkills`` plugin (see ``skills_util``): only their name +
description sit in the prompt until the agent activates one.

At agent-build time the executor appends the platform's always-on context
blocks (``context_util``) and the live SDK catalogue (it introspects the
session's namespaces via ``sdk_registry.describe_namespaces``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from jinja2 import Template

_TEMPLATE_PATH = Path(__file__).parent / "prompts" / "system.xml.j2"


def shipped_chat_prompt_template() -> str:
    """The chat base prompt template as shipped."""
    return _TEMPLATE_PATH.read_text()


# Appended to the lead's prompt only when the submitting client declared the
# ``map_snapshot`` capability (a browser showing the chat's map). Static text
# would send other clients, where the call can only fail, at it after every map.
MAP_SNAPSHOT_GUIDANCE = """

<map_snapshot_rules>
`ui.snapshot(max_size=800)` captures the map as the user sees it (basemap and
data layers). The image is attached to that execute_python result for you to
look at.

Check the map you drew. After you show results on the map, call
`ui.snapshot()` and look at the picture. A later cell than the
`ui.show`/`ui.style` calls is fine. If the picture is cluttered or misses the
data, fix the view. Cluttered means points piled into one blob, many
overlapping layers, or colors you cannot tell apart. Missing the data means it
is off-screen, or a tiny speck in a huge frame. To fix it:
- frame the relevant extent with `ui.fit_bounds`
- switch a dense point layer to `ui.style(d, "heatmap")`
- color by the column that matters
- drop a leftover layer

Then snapshot once more to confirm. Take one snapshot per check, not one per
step, because each image costs context for the rest of the turn. In your
reply, say what you saw and what you changed.

`ui.snapshot()` raises `MapSnapshotUnavailable` when the user closed the tab
or no map is open. If it does, carry on without the picture, and never
describe a map you did not see.
</map_snapshot_rules>
"""

# Appended to the lead's prompt only when the submitting client declared the
# ``map_state`` capability (it reports what its maps show). Without it there is
# no <map_state> to read and ui.state() is not offered, so the rules would only
# tell the agent to wait on state that never arrives.
MAP_STATE_GUIDANCE = """

<map_state_rules>
`ui.state()` returns what the maps show after your actions, as the browser drew
them.

Seeing the map: when the user's maps show layers, the turn ends with a
`<map_state>` block — each open map's layers bottom to top (dataset id, title,
style, color, features loaded and drawn), camera and visible bounds, as the
user saw it when they sent the turn. Fewer drawn than loaded means the map did
not show them all; drawn is counted before the time filter. Read it before you
draw: layers from earlier questions may still be on the map, so name them, and
do not call a new layer distinctive against layers you have not checked. To see the result of your own map
actions, call `ui.state()` after them; it waits for the browser to apply them
and returns `text` (a fresh `<map_state>`) and `current` (False = not confirmed
yet). Describe the map only from these; with no `<map_state>`, either no map
shows layers or the map is unknown — call `ui.state()` before describing it,
and before using the user's current view ("here", "this area", "what I'm
looking at"): it returns each open map's camera and visible bounds even when
no layer is drawn.
</map_state_rules>
"""


def chat_prompt_variables() -> dict[str, str]:
    """The variables every chat base prompt template renders with."""
    now = datetime.now(UTC)
    return {"current_date": now.strftime("%Y-%m-%d"), "current_year": str(now.year)}


def render_chat_system_prompt() -> str:
    """Render the shipped chat base system prompt.

    Returns:
        The rendered base prompt. The executor appends platform context and the
        live SDK catalogue, and the AgentSkills plugin appends skill metadata.
    """
    template = Template(shipped_chat_prompt_template())
    return template.render(  # nosemgrep: python.flask.security.xss.audit.direct-use-of-jinja2.direct-use-of-jinja2
        **chat_prompt_variables()
    )


_NOT_CARRIED_LISTED = 20


def not_carried_note(names: list[str]) -> str:
    """Prompt note naming variables the prior turn could not carry over.

    Args:
        names: Variable names left out of the stored notebook snapshot.

    Returns:
        A prompt block telling the agent those names are undefined and must be
        rebuilt, or ``""`` when every variable was carried over.
    """
    if not names:
        return ""
    listed = ", ".join(f"`{n}`" for n in names[:_NOT_CARRIED_LISTED])
    extra = len(names) - _NOT_CARRIED_LISTED
    if extra > 0:
        listed += f" and {extra} more"
    return (
        "\n\n<notebook_restore>\n"
        "Not restored from the earlier turn (too large or not serialisable): "
        f"{listed}. These names are undefined now; rebuild them before use.\n"
        "</notebook_restore>\n"
    )
