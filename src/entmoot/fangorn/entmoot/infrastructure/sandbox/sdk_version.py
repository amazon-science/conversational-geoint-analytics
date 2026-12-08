"""The sandbox SDK's contract version, stamped onto every saved script.

A saved script is a DURABLE code artifact authored against a specific SDK surface.
Once scripts are schedulable, the platform is committing to run yesterday's code
tomorrow — so a script that used ``analytics.preview(...)`` keeps running on a cron
long after that verb is removed, and the only symptom is a 3am failure nobody is
watching.

Tagging the script at save time is the minimum needed to make that manageable: it
lets the scheduler and the viewport tell "this script predates a breaking SDK
change" from "this script has a bug", which is otherwise indistinguishable from the
outside. Nothing consumes the tag yet (version gating and health surfacing come
later) — so a stale script is currently found by running it and reading the
refusal, not by being told in advance.

Lives HERE, beside the namespace registry whose surface it versions — not in the
shared foundation, which has no business holding one service's contract version.

Once version gating reads the tag, BUMP IT when the SDK surface changes
incompatibly — a namespace or verb removed or renamed, or a return shape changed
such that existing script code breaks. Additive changes (a new verb, a new optional
argument) never need one: old scripts keep working, which is the whole point of the
distinction. Until then a bump distinguishes nothing, so the number stays put and
retired scopes are corrected in stored rows by migration instead.

MAJOR.MINOR.PATCH, deliberately coarse. This tracks the *contract*, not the
release: a per-commit version would change constantly without telling a reader
anything about compatibility. 0.x while the SDK is unreleased — the surface is not
yet something we promise to keep.
"""

SANDBOX_SDK_VERSION = "0.1.0"

__all__ = ["SANDBOX_SDK_VERSION"]
