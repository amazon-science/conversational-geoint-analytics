"""Measure the token cost of the Bedrock ``toolConfig`` for chat tools.

Offline — measure a captured toolConfig dump (no cluster/auth needed)::

    uv run python packages/tests/eval/harness/measure_toolconfig.py \
        --from-json toolconfig.json

Accepts a Strands ``get_all_tools_config()`` dump, a Bedrock request JSON
(``{"toolConfig": {"tools": [...]}}``), or a bare list of specs.

The numbers are estimates (tiktoken if installed, else a heuristic). The
authoritative per-turn total is Strands' ``projected_input_tokens``,
which the ``ToolConfigSizeHook`` records live.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from fangorn.entmoot.infrastructure.observability.toolconfig import (  # noqa: E402
    measure_tool_specs,
)


def _measure_offline(path: str, window: int, top: int | None) -> int:
    """Measure a captured toolConfig JSON file and print the report."""
    file = Path(path)
    if not file.exists():
        print(f"error: no such file: {path}\n", file=sys.stderr)
        print(
            "Point --from-json at a Bedrock request JSON, a Strands "
            "get_all_tools_config() dump, or a bare list of tool specs.",
            file=sys.stderr,
        )
        return 2
    try:
        data = json.loads(file.read_text())
    except json.JSONDecodeError as exc:
        print(f"error: {path} is not valid JSON: {exc}", file=sys.stderr)
        return 2
    report = measure_tool_specs(data, context_window=window)
    print(f"\ntoolConfig from {path}\n")
    print(report.format_table(top=top))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--from-json",
        required=True,
        help="Measure a captured toolConfig JSON dump (offline, no auth).",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=200_000,
        help="Model context window for the fraction calc (default 200000).",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=None,
        help="Show only the N largest tools (default: all).",
    )
    args = parser.parse_args(argv)
    return _measure_offline(args.from_json, args.window, args.top)


if __name__ == "__main__":
    raise SystemExit(main())
