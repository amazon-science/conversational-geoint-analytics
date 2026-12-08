"""Local eval history query interface."""

from __future__ import annotations

from packages.tests.eval.harness.results.models import RunIndexEntry
from packages.tests.eval.harness.results.store import list_runs


def format_history(
    model_name: str | None = None,
    dataset: str | None = None,
    limit: int = 20,
) -> str:
    """Format run history as a readable table."""
    entries = list_runs(model_name=model_name, dataset=dataset, limit=limit)

    if not entries:
        return "No eval runs found."

    lines = [
        "",
        f"{'Timestamp':<20} {'Model':<14} {'Dataset':<20} "
        f"{'Pass%':>6} {'Score':>6} {'Cost':>7}",
        "-" * 80,
    ]

    for entry in entries:
        lines.append(
            f"{entry.timestamp[:19]:<20} {entry.model_name:<14} "
            f"{entry.dataset:<20} {entry.pass_rate:>5.0%} "
            f"{entry.mean_score:>5.2f} ${entry.total_cost_usd:>5.3f}"
        )

    lines.append(f"\nTotal: {len(entries)} runs")
    return "\n".join(lines)


def get_last_n_runs(
    model_name: str | None = None,
    n: int = 2,
) -> list[RunIndexEntry]:
    """Get the last N runs, optionally filtered by model."""
    return list_runs(model_name=model_name, limit=n)
