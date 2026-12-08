"""The SDK scope name lists in different packages must agree.

Raised in MR review: the same namespace strings are written out in several
places — ``NAMESPACE_REGISTRY`` (the real registry), ``EntmootConfig
.chat_sandbox_sdk_scopes`` (what chat exposes), and ``DEFAULT_SDK_SCOPES`` in
roots' ``save_script`` (what a saved script gets) — with nothing enforcing that
they line up. Rename a namespace in one place and the others silently rot: the
scope survives validation and the script dies at run time with a ``NameError``
for a namespace nobody realised had moved.

The duplication used to be structural: the script list lived in roots'
``save_script`` and ``roots`` deliberately does not depend on ``entmoot``, so no
shared constant was possible and this test was the only enforcement. Scripts moved
into entmoot, so both lists are now in ONE package — a same-package import, and
the check is cheap rather than a workaround.

Keeping the test is still worth it: co-location makes a shared constant possible
but does not make one exist, and the interesting assertion was never "these
strings are equal" but the third one below — that the two sets differ by exactly
the scopes a saved script is deliberately denied.

Each assertion below encodes a real relationship, not just equality:

* every advertised scope must EXIST in the registry — an unknown name is a
  run-time NameError, and it is the failure mode a rename produces;
* chat's set and the script's set must differ by exactly the scopes a saved
  script is deliberately DENIED — each one a decision, pinned so that adding a
  namespace to chat forces the same decision for scripts instead of silently
  granting or withholding it. This already caught a live case: mainline added
  ``ui`` to chat mid-review and this test failed until ``ui`` was classified.
"""

from __future__ import annotations

import pytest

from fangorn.entmoot.application.local_tools import DEFAULT_SDK_SCOPES
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
    ALL_SCOPES,
)


@pytest.fixture
def registry_names() -> set[str]:
    # ``notes`` is a real scope but sits outside the registry: it needs a shared
    # board and an author role, not just an invoker, so its owner wires it.
    return set(ALL_SCOPES)


def test_script_scopes_all_exist_in_the_registry(registry_names):
    """A saved script's scopes must name real namespaces.

    ``build_namespaces`` raises on an unknown scope, so a stale name here fails
    the run at ExecuteScript — after the script was saved and scheduled, which is
    the worst time to find out.
    """
    unknown = sorted(set(DEFAULT_SDK_SCOPES) - registry_names)
    assert not unknown, (
        f"local_tools.DEFAULT_SDK_SCOPES names namespaces that do not exist: "
        f"{unknown}. Registry has: {sorted(registry_names)}"
    )


def test_chat_scopes_all_exist_in_the_registry(registry_names):
    """Same contract for the chat sandbox's configured scopes."""
    chat = set(EntmootConfig().chat_sandbox_sdk_scopes)
    unknown = sorted(chat - registry_names)
    assert not unknown, (
        f"chat_sandbox_sdk_scopes names namespaces that do not exist: {unknown}. "
        f"Registry has: {sorted(registry_names)}"
    )


# Scopes chat has that a saved script must NOT get, each for its own reason:
#
#   scripts — no recursion guard exists, so a script able to call
#             ``scripts.invoke`` can invoke another script (and another),
#             self-DDOSing the worker pool, and could mint new scheduled work on
#             every run.
#   ui      — browser effects need a user watching. ``ui`` moves the user's map/
#             table, and chat itself treats it as LEAD-ONLY
#             (``_CHAT_LEAD_ONLY_SCOPES``) precisely because an ephemeral actor
#             must not drive the UI. A scheduled 3am run has no user at all, so
#             it is strictly less entitled than a spawned worker.
#   documents — citations annotate a chat answer a user is reading. They are
#             published as events persisted into that chat; a script run has no
#             answer to cite in and no one to read the sources. Lead-only in
#             chat for the same reason as ``ui``.
#   automl, builds — a build belongs to a chat conversation and mints a K8s Job
#             and a KServe pod, and a cron has nobody to notice endpoints piling
#             up. A script may still INVOKE a deployed model through
#             ``capabilities``, which is how a paired inference script scores raw
#             data. Their verbs are also denied to saved scripts at the invoker
#             (``denied_to_saved_scripts``).
_SCRIPT_DENIED_SCOPES = frozenset({"scripts", "ui", "documents", "automl", "builds"})

# Scopes neither chat nor a saved script is granted by default. ``ml`` trains and
# deploys directly and ``notes`` is a lead/worker research board; an operator can
# still list them for chat, but a script row carrying either is refused at the
# invoker (``_MODEL_AUTHORING_PATTERNS``) and never gets them from the defaults.
_UNGRANTED_SCOPES = frozenset({"ml", "notes"})


def test_a_saved_script_gets_chats_scopes_minus_denied():
    """The script/chat difference is exactly the denied set, by design.

    A script must run with the namespaces the agent authored it against, or a call
    verified interactively fails at ExecuteScript. So the two sets are deliberately
    coupled — except for ``_SCRIPT_DENIED_SCOPES`` above, where each exclusion is a
    recorded decision rather than an oversight.

    Asserting the EXACT difference is what makes this useful: adding a namespace to
    chat without deciding whether scripts should have it fails HERE, instead of
    silently granting it (a scheduled script gaining a capability nobody reviewed)
    or silently withholding it (a script dying at run time on a call the agent
    verified interactively).
    """
    chat = set(EntmootConfig().chat_sandbox_sdk_scopes)
    script = set(DEFAULT_SDK_SCOPES)
    assert chat - script == set(_SCRIPT_DENIED_SCOPES), (
        f"chat and script scopes must differ by exactly "
        f"{sorted(_SCRIPT_DENIED_SCOPES)}; got chat-only={sorted(chat - script)}, "
        f"script-only={sorted(script - chat)}. A new chat scope needs an explicit "
        "decision: grant it to scripts, or add it to _SCRIPT_DENIED_SCOPES with "
        "the reason."
    )
    assert not script - chat, (
        "a saved script must not get a namespace chat itself cannot use: "
        f"{sorted(script - chat)}"
    )


def test_neither_chat_nor_a_script_is_granted_ml_or_notes_by_default():
    """Chat builds through the model-builder, so the direct training namespace and
    the research board are granted to no one unless an operator lists them."""
    granted = set(EntmootConfig().chat_sandbox_sdk_scopes) | set(DEFAULT_SDK_SCOPES)
    assert not granted & _UNGRANTED_SCOPES


def test_scripts_namespace_is_withheld_from_saved_scripts():
    """The security boundary itself, stated directly.

    Kept separate from the set-difference test above so the intent survives even
    if the surrounding sets are refactored.
    """
    assert "scripts" not in DEFAULT_SDK_SCOPES, (
        "a saved script must not receive the 'scripts' scope — there is no "
        "recursion guard, so script-invokes-script can self-DDOS the workers"
    )
