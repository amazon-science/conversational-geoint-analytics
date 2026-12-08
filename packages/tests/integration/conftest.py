"""Root pytest configuration for Fangorn integration tests.

This module provides shared fixtures and configuration for all integration tests.
All integration tests require real services running via Kubernetes (make dev).

IMPORTANT: Integration tests MUST NOT use mocks. They test against real services.
If you need to test with mocks, those are unit tests and belong in src/<package>/tests/.

Test Categories (markers):
    - canary: Fast health checks, no auth required. Run first to validate services.
    - component: Single-service tests with authentication.
    - capability: Cross-service workflow tests.
    - llm: Tests requiring AWS credentials for Bedrock. Exclude with -m "not llm";
      SKIP_LLM_TESTS=true is honoured by most of them via explicit skipif, but the
      marker is the complete switch.
    - failure_mode: Tests that explicitly verify error handling.

Run with:
    make dev
    make port-forward

    # Run canary tests first (fast, validates services are up)
    uv run pytest packages/tests/integration/canary/ -v

    # Run component tests (single-service, with auth)
    uv run pytest packages/tests/integration/components/ -v

    # Run all tests including LLM (requires AWS credentials)
    uv run pytest packages/tests/integration/ -v

Fixture Organization:
    Fixtures are organized in the fixtures/ package:
    - fixtures/services.py: Service configuration and health checking
    - fixtures/clients.py: HTTP client fixtures
    - fixtures/auth.py: Authentication and workspace fixtures
    - fixtures/data.py: Test data fixtures
    - fixtures/mcp.py: MCP session and timeout fixtures
    - fixtures/resources.py: Resource fixtures (test_agent, test_dataset)
"""

import pytest

# =============================================================================
# Import all fixtures from the fixtures package
# =============================================================================
# Note: Markers are defined in pyproject.toml [tool.pytest.ini_options]
# Services - configuration, URLs, and availability checks
# Auth provider (session-scoped, auto-detects Cognito vs Keycloak)
# Authentication and workspace
from fixtures.auth import (  # noqa: E402, F401
    TEST_ADMIN,
    TEST_NEW_USER,
    TEST_ROLE_MEMBER,
    TEST_ROLE_VIEWER,
    TEST_USER_WS1,
    TEST_USER_WS2,
    admin_client,
    admin_token,
    admin_workspace_id,
    auth_headers,
    auth_token,
    authenticated_client,
    authenticated_workspace_headers,
    execution_token,
    isolated_workspace_id,
    keycloak_token_url,
    new_user_token,
    role_member_client,
    role_member_token,
    role_member_user_id,
    role_viewer_client,
    role_viewer_token,
    role_viewer_user_id,
    service_client,
    session_cookie_secret,
    sign_session_cookie,
    workspace_headers,
    workspace_id,
    ws1_auth_token,
    ws1_client,
    ws1_workspace_id,
    ws2_auth_token,
    ws2_client,
    ws2_workspace_id,
)
from fixtures.auth_provider import auth_provider  # noqa: E402, F401

# HTTP clients
from fixtures.clients import http_client  # noqa: E402, F401

# Component enablement — single source of truth from components.yaml
from fixtures.components import components_config, features_config  # noqa: E402, F401

# Test data
from fixtures.data import (  # noqa: E402, F401
    sample_agent_data,
    sample_geojson,
    sample_tabular_data,
    unique_id,
)

# LLM-as-judge (binary pass/fail) — usable from any test layer
from fixtures.llm_judge import assert_llm  # noqa: E402, F401

# MCP utilities
from fixtures.mcp import (  # noqa: E402, F401
    ESRI_ASAM_SERVER_ID,
    ESRI_ASAM_TOOL,
    GEOSPATIAL_BUFFER_TOOL,
    GEOSPATIAL_SERVER_ID,
    MCP_TIMEOUT_EXTERNAL,
    MCP_TIMEOUT_LLM,
    MCP_TIMEOUT_SHORT,
    MCP_TIMEOUT_STANDARD,
    PassthroughSession,
    assert_invocation_success,
    assert_prediction_values_are_labels,
    assert_predictions_are_labels,
    assert_tool_success,
    buffer_dataset_args,
    buffer_point_args,
    check_transient_error,
    check_transient_invocation,
    cleanup_error,
    create_buffer_input,
    create_mcp_session,
    extract_error_code,
    extract_prediction_values,
    get_all_mcp_text,
    get_mcp_text,
    mcp_timeout,
    mcp_timeout_external,
    mcp_timeout_llm,
    mcp_timeout_short,
    mcp_timeout_standard,
    passthrough_server_id,
    persisted_dataset_id,
    prediction_values_from_body,
    resolve_buffer_tool,
    resolve_esri_asam_tool,
    resolve_passthrough_tool,
    xylem_gateway_mcp_url,
)

# Resource fixtures
from fixtures.resources import (  # noqa: E402, F401
    DatasetTracker,
    _persistent_dataset_registry,
    _sweep_persistent_datasets,
    catalogue_table_name,
    fetch_persisted_object,
    persistent_test_dataset,
    test_agent,
    test_dataset,
    tracked_datasets,
    uploaded_multi_page_pdf,
    uploaded_pdf,
)
from fixtures.scripts import alert_sweeper, script_sweeper  # noqa: E402, F401
from fixtures.services import (  # noqa: E402, F401
    GATEWAY_URL,
    KEYCLOAK_URL,
    SERVICES,
    ServiceConfig,
    check_registered_server_health,
    check_service_health,
    entmoot_url,
    esri_server_1_url,
    esri_server_2_url,
    gateway_url,
    get_service_url,
    grafana_url,
    keycloak_url,
    mlflow_url,
    ogc_noaa_url,
    ogc_usgs_url,
    require_component_module,
    require_core_stack,
    require_entmoot,
    require_full_stack,
    require_gateway,
    require_grafana,
    require_keycloak,
    require_mlflow,
    require_ogc_noaa,
    require_ogc_usgs,
    require_roots_connectors_openapi,
    require_roots_geospatial_esri_1,
    require_roots_geospatial_esri_2,
    require_roots_geospatial_geoprocessing,
    require_roots_geospatial_location,
    require_roots_geospatial_stac,
    require_roots_mlops_capabilities,
    require_roots_mlops_kserve,
    require_roots_mlops_training,
    require_roots_platform_analytics,
    require_roots_platform_artifacts,
    require_roots_text_documents,
    require_warden,
    require_xylem,
    roots_analytics_mcp_url,
    roots_analytics_url,
    roots_capabilities_mcp_url,
    roots_capabilities_url,
    roots_geospatial_url,
    roots_kserve_mcp_url,
    roots_kserve_url,
    roots_location_mcp_url,
    roots_location_url,
    roots_mlops_mcp_url,
    roots_mlops_url,
    roots_openapi_mcp_url,
    roots_openapi_url,
    roots_passthrough_url,
    roots_stac_mcp_url,
    roots_stac_url,
    roots_text_analysis_mcp_url,
    roots_text_analysis_url,
    s3_client,
    s3_object_exists,
    split_s3_uri,
    warden_url,
    xylem_mcp_url,
    xylem_s3_bucket,
    xylem_s3_prefix,
    xylem_storage_config,
    xylem_url,
)

# Name the call that timed out in a multi-call test
from fixtures.steps import StepTimeoutError, timed_step  # noqa: E402, F401

# =============================================================================
# Shared test utilities
# =============================================================================

POLL_INTERVAL_SECONDS = 2.0


async def poll_for_dataset_completion(
    authenticated_client,  # noqa: F811
    xylem_url: str,  # noqa: F811
    dataset_id: str,
    workspace_id: str,  # noqa: F811
    max_attempts: int = 60,
) -> tuple[str | None, str | None, float]:
    """Poll dataset REST endpoint until status is complete.

    Args:
        authenticated_client: httpx client with auth headers
        xylem_url: Xylem REST base URL
        dataset_id: Dataset ID to wait for
        workspace_id: Workspace ID for the request header
        max_attempts: Maximum polling attempts (each sleeps 2s)

    Returns:
        Tuple of (dataset_id, s3_location, elapsed_seconds).
        Returns (None, None, elapsed) if timeout.
    """
    import asyncio
    import time

    start_time = time.monotonic()

    for _ in range(max_attempts):
        response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        if response.status_code == 200:
            data = response.json()
            if data.get("status") == "complete" and data.get("location"):
                elapsed = time.monotonic() - start_time
                return dataset_id, data["location"], elapsed

        await asyncio.sleep(POLL_INTERVAL_SECONDS)

    elapsed = time.monotonic() - start_time
    return None, None, elapsed


# =============================================================================
# Auto-skip markers
# =============================================================================


def pytest_collection_modifyitems(items: list) -> None:
    """Auto-skip tests based on environment markers; keep @flaky rerun policy."""
    import pytest
    from fixtures._reruns import keep_flaky_filters
    from fixtures.auth_provider import _is_cognito_env

    keep_flaky_filters(items)

    if _is_cognito_env():
        skip_keycloak = pytest.mark.skip(
            reason="Requires Keycloak (Cognito has no service account equivalent)"
        )
        for item in items:
            if "requires_keycloak" in item.keywords:
                item.add_marker(skip_keycloak)


# =============================================================================
# ESRI/OGC upstream triage label
# =============================================================================


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Label ESRI/OGC-gated failures with the upstream probe result."""
    from fixtures._upstream_probe import annotate_report

    outcome = yield
    annotate_report(item, outcome.get_result())


def pytest_terminal_summary(terminalreporter) -> None:
    """List ESRI/OGC-gated failures that coincided with an upstream outage."""
    from fixtures._upstream_probe import write_summary

    write_summary(terminalreporter)


# =============================================================================
# All-skip guard
# =============================================================================
#
# Integration tests gate on ``require_*`` fixtures that ``pytest.skip()`` when a
# service is unavailable. That is the right behaviour for a component that is
# intentionally disabled in components.yaml — but it is also exactly how a
# fully-broken cluster reports GREEN: every test skips, zero run, exit code 0.
# A suite that proves nothing must not look like a suite that proved everything.
#
# This guard fails the session when tests were collected but none actually ran
# (all skipped/deselected and zero passed or failed). Set
# ``FANGORN_ALLOW_ALL_SKIP=true`` for the legitimate narrow-run case (e.g. a
# single disabled-component subdirectory).


def pytest_sessionfinish(session, exitstatus) -> None:
    """Fail the run if everything skipped — the cluster is likely down."""
    import os

    if os.getenv("FANGORN_ALLOW_ALL_SKIP", "").lower() in ("true", "1", "yes"):
        return

    # --collect-only intentionally runs nothing; don't treat it as all-skipped.
    if session.config.getoption("collectonly", False):
        return

    # Nothing collected (e.g. -k/-m matched nothing, or a collection error
    # already set a non-zero exit) — leave the existing exit status untouched.
    collected = getattr(session, "testscollected", 0)
    if not collected:
        return

    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return

    ran = sum(
        len(reporter.stats.get(outcome, []))
        for outcome in ("passed", "failed", "error", "xfailed", "xpassed")
    )
    deselected = len(reporter.stats.get("deselected", []))
    # If -m/-k deselected everything, that's an intentional narrow run, not a
    # dead cluster — only the "collected but all skipped" case is the alarm.
    if ran == 0 and deselected == 0:
        import pytest

        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        reporter.write_sep(
            "=",
            "ALL TESTS SKIPPED — no service ran a single assertion. The cluster "
            "is likely down or unreachable. A green run here would be a false "
            "positive. Run `make dev && make port-forward`, or set "
            "FANGORN_ALLOW_ALL_SKIP=true for an intentionally narrow run.",
            red=True,
            bold=True,
        )
