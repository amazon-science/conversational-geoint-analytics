"""JSON file store for eval results.

Stores runs locally at ~/.fangorn-eval/runs/ with an index for fast querying.
Falls back to /tmp/fangorn-eval/ when primary path is read-only (k8s jobs).
"""

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from packages.tests.eval.harness.config import BASELINES_DIR, EvalConfig
from packages.tests.eval.harness.results.models import (
    Baseline,
    EvalRun,
    RunIndexEntry,
)

_FALLBACK_DIR = Path("/tmp/fangorn-eval")


@lru_cache(maxsize=1)
def _resolve_paths() -> tuple[Path, Path]:
    """Resolve storage paths, falling back to /tmp if primary is read-only.

    Returns:
        Tuple of (runs_dir, index_file).
    """
    config = EvalConfig()
    runs_dir = config.eval_dir / "runs"
    index_file = config.eval_dir / "index.json"
    try:
        runs_dir.mkdir(parents=True, exist_ok=True)
        return runs_dir, index_file
    except OSError:
        fallback_runs = _FALLBACK_DIR / "runs"
        fallback_runs.mkdir(parents=True, exist_ok=True)
        return fallback_runs, _FALLBACK_DIR / "index.json"


def _run_filename(run: EvalRun) -> str:
    """Generate filename for a run."""
    ts = run.timestamp.replace(":", "-").replace("T", "_")[:19]
    safe_model = run.model_name.replace("/", "-").replace(":", "-")
    return f"{ts}_{safe_model}_{run.dataset}.json"


def save_run(run: EvalRun) -> Path:
    """Persist an eval run to disk and update the index.

    Returns:
        Path to the saved file.
    """

    filename = _run_filename(run)
    filepath = _resolve_paths()[0] / filename

    filepath.write_text(run.model_dump_json(indent=2))
    _update_index(run, filename)

    return filepath


def load_run(filepath: Path) -> EvalRun:
    """Load a run from a JSON file."""
    return EvalRun.model_validate_json(filepath.read_text())


def list_runs(
    model_name: str | None = None,
    dataset: str | None = None,
    limit: int = 50,
) -> list[RunIndexEntry]:
    """Query run index with optional filters.

    Returns most recent runs first.
    """
    index = _load_index()

    entries = index
    if model_name:
        entries = [e for e in entries if e.model_name == model_name]
    if dataset:
        entries = [e for e in entries if e.dataset == dataset]

    entries.sort(key=lambda e: e.timestamp, reverse=True)
    return entries[:limit]


def get_run(run_id: str) -> EvalRun | None:
    """Load a specific run by ID."""
    index = _load_index()
    for entry in index:
        if entry.run_id == run_id:
            filepath = _resolve_paths()[0] / entry.filename
            if filepath.exists():
                return load_run(filepath)
    return None


def save_baseline(name: str, run: EvalRun) -> Path:
    """Save a named baseline. Falls back to /tmp if repo path is read-only."""

    baseline = Baseline(
        name=name,
        created_at=datetime.now(timezone.utc).isoformat(),
        run=run,
    )
    filepath = BASELINES_DIR / f"{name}.json"
    try:
        filepath.parent.mkdir(parents=True, exist_ok=True)
        filepath.write_text(baseline.model_dump_json(indent=2))
    except OSError:
        filepath = _FALLBACK_DIR / "baselines" / f"{name}.json"
        filepath.parent.mkdir(parents=True, exist_ok=True)
        filepath.write_text(baseline.model_dump_json(indent=2))
    return filepath


def load_baseline(name: str) -> Baseline | None:
    """Load a named baseline."""
    filepath = BASELINES_DIR / f"{name}.json"
    if not filepath.exists():
        return None
    return Baseline.model_validate_json(filepath.read_text())


def list_baselines() -> list[str]:
    """List available baseline names."""
    if not BASELINES_DIR.exists():
        return []
    return sorted(f.stem for f in BASELINES_DIR.glob("*.json"))


def _load_index() -> list[RunIndexEntry]:
    """Load the run index file."""
    if not _resolve_paths()[1].exists():
        return []
    raw = json.loads(_resolve_paths()[1].read_text())
    return [RunIndexEntry.model_validate(entry) for entry in raw]


def _update_index(run: EvalRun, filename: str) -> None:
    """Append a new entry to the index."""
    index = _load_index()
    entry = RunIndexEntry(
        run_id=run.run_id,
        timestamp=run.timestamp,
        model_name=run.model_name,
        dataset=run.dataset,
        total_scenarios=run.total_scenarios,
        pass_rate=run.pass_rate,
        mean_score=run.mean_score,
        total_cost_usd=run.total_cost_usd,
        input_tokens=run.total_input_tokens,
        output_tokens=run.total_output_tokens,
        usage_rollups=run.effective_usage_rollups(),
        filename=filename,
    )
    index.append(entry)
    _resolve_paths()[1].write_text(
        json.dumps([e.model_dump() for e in index], indent=2)
    )
