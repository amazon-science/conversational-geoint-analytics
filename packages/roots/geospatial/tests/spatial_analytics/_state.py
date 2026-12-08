"""Shared fixture restoring the spatial-analytics app state between tests.

The tool handlers read their storage, settings and services off the module-level
``app.state``, so any test that invokes one has to assign it. Doing that without
restoring leaves the assignment visible to every later test in the session,
across files — a test that happens to run after another inherits its storage
mock rather than its own.

Nothing currently collides: both suites pass in reverse order and repeated runs
agree. The hazard is the next test that depends on a *specific* storage mock, or
that populates ``trajectory._transition_table_cache``, because the failure would
present as order-dependent flakiness rather than as a clear error.

This lives in a helper module rather than a ``conftest.py`` because the project
forbids adding those. Import the fixture into a test module and pytest will
discover it there::

    from ._state import restore_app_state  # noqa: F401

It is ``autouse``, so importing it is enough — no test needs to request it.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

_MANAGED_ATTRS = ("storage", "config", "correlation_service", "duckdb_pool")


@pytest.fixture(autouse=True)
def restore_app_state() -> Iterator[None]:
    """Snapshot the managed ``app.state`` attributes and put them back.

    Also clears ``trajectory._transition_table_cache``, a module-level global
    that would otherwise carry a cache built from one test's storage mock into
    the next test's call.
    """
    from fangorn.roots.geospatial.spatial_analytics.app import app
    from fangorn.roots.geospatial.spatial_analytics.tools import trajectory

    sentinel = object()
    saved = {name: getattr(app.state, name, sentinel) for name in _MANAGED_ATTRS}
    saved_cache = trajectory._transition_table_cache

    try:
        yield
    finally:
        for name, value in saved.items():
            if value is sentinel:
                # The attribute did not exist before this test; remove it again.
                if hasattr(app.state, name):
                    try:
                        delattr(app.state, name)
                    except AttributeError:
                        pass
            else:
                setattr(app.state, name, value)
        trajectory._transition_table_cache = saved_cache
