"""Tests for roots package.

Hypothesis Profiles for Property-Based Testing
-----------------------------------------------
Hypothesis provides built-in profiles for different environments:

- default: Standard settings for local development
- ci: Deterministic mode (derandomize=True) for reproducible CI builds

Usage:
    pytest                           # Uses default profile
    pytest --hypothesis-profile=ci   # Uses CI profile (deterministic)

The CI profile ensures:
- Same test function always generates same examples
- Failures are reproducible across machines
- No dependency on .hypothesis directory state
"""
