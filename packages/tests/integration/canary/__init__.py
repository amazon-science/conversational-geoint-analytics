"""Canary tests for Fangorn platform health monitoring.

Canary tests are lightweight, fast tests that validate system health and
connectivity. They are designed to:

1. Run frequently (every few minutes in production)
2. Complete quickly (< 30 seconds total)
3. Validate critical paths without side effects
4. Provide clear pass/fail signals for alerting

Organization:
    - test_infrastructure.py: Database, storage, identity services
    - test_services.py: Core Fangorn services (Xylem, Warden, Entmoot)
    - test_integrations.py: External MCP servers (ESRI, OGC, Roots)
    - test_capabilities.py: End-to-end capability validation

Usage:
    # Run all canary tests
    uv run pytest packages/tests/integration/canary/ -v -m canary

    # Run infrastructure canaries only
    uv run pytest packages/tests/integration/canary/test_infrastructure.py -v -m canary

    # Run with timing information
    uv run pytest packages/tests/integration/canary/ -v -m canary --durations=0
"""
