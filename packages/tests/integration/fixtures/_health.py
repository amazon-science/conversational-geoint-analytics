"""Service-reachability helper — deliberately fixture-free.

This module must contain NO ``@pytest.fixture`` definitions. ``require_reachable``
is called from inside the async ``require_*`` fixtures in ``services.py``; if it
lived alongside fixtures, pytest-asyncio's auto mode misresolves the bare call as
a fixture request and raises "Fixture called directly". Keeping it in a
fixture-free module (like ``component_enabled`` in ``components.py``) avoids that.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable

import pytest

# Services whose gate probe already exhausted its full retry budget this
# session, keyed by probe key -> the failure message. A service that stayed
# down through one budget (50s-2min) is not re-probed: without this, every
# later test that requests the same ``require_*`` gate waited out the whole
# budget again, so one Warden outage early in the run cost ~55s per Warden
# test and pushed the components leg past its 45-minute job timeout with no
# summary. The verdict is unchanged — the tests still FAIL — they just fail in
# milliseconds. Process-local, so each pytest (or xdist worker) probes afresh.
_UNREACHABLE: dict[str, str] = {}


def require_reachable(is_healthy: bool, msg: str) -> None:
    """Fail when an expected service is unreachable.

    A green pipeline must not hide a service the deployment says should be
    running. ``FANGORN_ALLOW_MISSING=true`` downgrades the failure to a skip
    for a deliberately-partial local stack; CI must never set it.
    """
    if is_healthy:
        return
    allow_missing = os.getenv("FANGORN_ALLOW_MISSING", "").lower() in (
        "true",
        "1",
        "yes",
    )
    if allow_missing:
        pytest.skip(f"{msg} (FANGORN_ALLOW_MISSING set)")
    pytest.fail(
        f"{msg}. This service is expected to be running — a green pipeline must "
        f"not hide an unreachable service. Set FANGORN_ALLOW_MISSING=true only "
        f"for a deliberately-partial local stack."
    )


async def probe_once_per_session(
    key: str, probe: Callable[[], Awaitable[tuple[bool, str]]]
) -> tuple[bool, str]:
    """Run ``probe`` unless ``key`` already failed it earlier this session.

    Only failures are remembered; a healthy result is re-probed next time so a
    service that goes down mid-run is still caught.

    Args:
        key: Identifies the service being probed (one entry per service).
        probe: Coroutine factory returning ``(is_healthy, message)``.

    Returns:
        The probe's ``(is_healthy, message)``, or the remembered failure.
    """
    if key in _UNREACHABLE:
        return False, (
            f"{_UNREACHABLE[key]} (not re-probed: it already failed its full "
            f"retry budget earlier in this session)"
        )
    is_healthy, msg = await probe()
    if not is_healthy:
        _UNREACHABLE[key] = msg
    return is_healthy, msg
