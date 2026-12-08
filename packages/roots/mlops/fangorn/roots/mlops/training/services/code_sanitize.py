"""Defensive repair of agent-generated training code.

The agent intermittently emits scikit-learn calls with kwargs that newer
sklearn removed — most notably ``LogisticRegression(multi_class=...)``, dropped
in sklearn 1.7 (deprecated 1.5). On the training image that raises ``TypeError``
and crashes the K8s Job, and the agent tends to re-submit the same broken code
until it exhausts its retry budget.

Sanitizing the known-removed kwargs out of the source string before submission
turns that crash-and-retry into a clean run. This is a narrow, conservative
repair — it only strips kwargs that are *unconditionally removed* and whose
removal is behavior-preserving (``multi_class`` defaulted to the same
``multinomial`` behavior it now always uses), never a general code rewrite.
"""

from __future__ import annotations

import re

from fangorn.heartwood.logging import logger

# Kwargs that current sklearn has REMOVED (not merely deprecated) and whose
# removal preserves prior default behavior, so stripping an agent-supplied value
# is safe. Keep this list tiny and evidence-backed — each entry is a kwarg that
# would otherwise raise TypeError on the pinned training sklearn.
#
#   multi_class= : removed in sklearn 1.7 for LogisticRegression / *CV. The old
#       default resolved to 'multinomial' for the solvers we use, which is now
#       the only behavior, so dropping the kwarg is a no-op semantically.
_REMOVED_KWARGS: tuple[str, ...] = ("multi_class",)


# Match ``<kwarg>=<value>,`` or ``<kwarg>=<value>`` inside a call arg list.
# Value is a non-greedy run up to the next top-level comma or the closing paren;
# we intentionally handle only simple literals/identifiers (e.g.
# ``multi_class="ovr"`` / ``multi_class='multinomial'`` / ``multi_class=foo``),
# which is the shape the agent emits. A trailing comma (with optional spaces) is
# consumed so we don't leave ``(, other=...)`` or ``(foo, )``.
def _kwarg_pattern(name: str) -> re.Pattern[str]:
    return re.compile(
        rf"""
        \b{name}\s*=\s*        # the kwarg and =
        (?:                    # its value:
            "[^"]*" | '[^']*'  #   quoted string
            | [^,()]+          #   or a bare literal/identifier up to , or )
        )
        \s*,?\s*               # optional trailing comma + surrounding space
        """,
        re.VERBOSE,
    )


def sanitize_training_code(code: str) -> tuple[str, list[str]]:
    """Strip known-removed sklearn kwargs from a training script.

    Args:
        code: The agent-generated Python training source.

    Returns:
        ``(sanitized_code, stripped)`` where ``stripped`` is the list of kwarg
        names that were removed (empty if the code was already clean). Callers
        should log ``stripped`` so the repair is observable rather than silent.
    """
    if not code:
        return code, []

    stripped: list[str] = []
    out = code
    for name in _REMOVED_KWARGS:
        pattern = _kwarg_pattern(name)
        if pattern.search(out):
            out = pattern.sub("", out)
            stripped.append(name)

    # Normalize any dangling ``( ,`` / ``, )`` a stripped kwarg left behind.
    if stripped:
        out = re.sub(r"\(\s*,", "(", out)
        out = re.sub(r",\s*\)", ")", out)
        logger.warning(
            "Sanitized agent training code: stripped removed sklearn kwarg(s) "
            f"{stripped} before Job submission (would TypeError on current "
            "sklearn). This is a defensive repair — the model behavior is "
            "unchanged (removed kwargs preserved their prior default)."
        )
    return out, stripped
