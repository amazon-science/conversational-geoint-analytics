"""Keep each ``@pytest.mark.flaky`` marker's own rerun policy under ``--only-rerun``.

CI passes ``--only-rerun`` so an unmarked test retries only on a transport error.
pytest-rerunfailures applies that CLI filter to a ``flaky`` marker too, unless the
marker sets its own ``only_rerun``. Without this hook, a marked test that retries
on an assertion or a timeout (a scheduler tick, an LLM, an external service)
would stop retrying the moment the CLI flag is set.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["keep_flaky_filters"]


def keep_flaky_filters(items: Iterable[pytest.Item]) -> None:
    """Pin ``only_rerun=None`` on every ``flaky`` marker that leaves it unset.

    ``None`` in the marker's kwargs makes pytest-rerunfailures skip the CLI
    ``--only-rerun`` and rerun the test on any failure, as it did before the
    CLI flag existed. A marker that sets its own ``only_rerun`` is untouched.
    The pinned copy is prepended to the item, so it is the closest marker.

    Args:
        items: Collected test items.
    """
    for item in items:
        marker = item.get_closest_marker("flaky")
        if marker is None or "only_rerun" in marker.kwargs:
            continue
        pinned = pytest.mark.flaky(*marker.args, **marker.kwargs, only_rerun=None)
        item.add_marker(pinned, append=False)
