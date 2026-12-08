"""Roots Capabilities — registered ML capabilities as MCP tools.

A deployed KServe endpoint is registered here to become callable. This
server exposes two static tools (``RegisterCapability``,
``DeleteCapability``) plus one dynamically-materialized MCP tool per
registered capability. Capability tool names, descriptions, and input
schemas come from the registered metadata; invocation forwards to the
KServe predictor as a thin HTTP POST.

Usage:
    roots-mlops-capabilities
"""
