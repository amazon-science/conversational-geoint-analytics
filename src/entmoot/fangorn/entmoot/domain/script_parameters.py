"""Token-aware parameter placeholders for plans-as-code scripts.

``$params.<name>`` is deliberately not valid Python: it is a small authoring
syntax that is replaced with a lookup in the injected ``params`` mapping.
Tokenizing first keeps placeholder-looking text inside comments and ordinary
strings untouched while still supporting expressions inside f-strings.
"""

from __future__ import annotations

import io
import tokenize
from collections.abc import Iterator
from typing import Any


def _line_offsets(source: str) -> list[int]:
    """Return the absolute character offset for the start of each source line."""
    offsets = [0]
    for line in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def _placeholder_tokens(
    source: str,
) -> Iterator[tuple[str, tuple[int, int], tuple[int, int]]]:
    """Yield ``(name, start, end)`` for executable ``$params.name`` tokens."""
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    for index in range(len(tokens) - 3):
        dollar, params, dot, name = tokens[index : index + 4]
        if (
            dollar.string == "$"
            and params.type == tokenize.NAME
            and params.string == "params"
            and dot.string == "."
            and name.type == tokenize.NAME
        ):
            yield name.string, dollar.start, name.end


def referenced_parameter_names(source: str) -> set[str]:
    """Return parameter names referenced by executable placeholders."""
    try:
        return {name for name, _, _ in _placeholder_tokens(source)}
    except (IndentationError, tokenize.TokenError):
        # ``scripts.check`` reports the actual syntax error after substitution.
        # Tokenization can still fail first for an incomplete triple-quoted string.
        return set()


def substitute_parameters(source: str, params: dict[str, Any]) -> str:
    """Replace executable placeholders with safe ``params`` lookups.

    Raises:
        ValueError: If an executable placeholder has no matching parameter.
    """
    offsets = _line_offsets(source)
    replacements: list[tuple[int, int, str]] = []
    try:
        placeholders = list(_placeholder_tokens(source))
    except (IndentationError, tokenize.TokenError):
        # Leave malformed source intact so the normal Python parser/executor
        # reports the syntax problem instead of masking it as a parameter error.
        return source

    for name, start, end in placeholders:
        if name not in params:
            raise ValueError(f"Missing required script parameter: {name}")
        start_offset = offsets[start[0] - 1] + start[1]
        end_offset = offsets[end[0] - 1] + end[1]
        replacements.append((start_offset, end_offset, f"params[{name!r}]"))

    result = source
    for start, end, replacement in reversed(replacements):
        result = result[:start] + replacement + result[end:]
    return result


__all__ = ["referenced_parameter_names", "substitute_parameters"]
