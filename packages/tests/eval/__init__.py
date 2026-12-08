"""Evaluation tests for LLM behavior validation.

These tests hit real LLM endpoints and validate output quality.
They are NOT run in CI - they're for R&D iteration on prompts and behavior.

Run with: uv run pytest packages/tests/eval/ -v -m eval
"""
