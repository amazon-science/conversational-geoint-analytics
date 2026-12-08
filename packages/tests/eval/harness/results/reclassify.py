"""Re-run diagnostics over exported run records with the current classifier.

Exported ``runs/`` objects keep every result's tool calls, so a classifier fix
can be applied to history without re-running (and re-paying for) the eval.
Only the deterministic diagnostics are recomputed — ``diagnostics``,
``failure_class`` and ``tool_failures``. Pass/fail and judge scores are kept
as recorded: re-judging would cost money and change what was measured.
"""

from typing import Any

from packages.tests.eval.harness.diagnostics import run_diagnostics
from packages.tests.eval.harness.results.export import (
    Provenance,
    _default_client,
    export_run_to_s3,
    load_run_records,
    parse_s3_uri,
)
from packages.tests.eval.harness.results.models import EvalResult, EvalRun

# AutomlScorer.name — a result it scored was a capability build, whose
# tool-vocabulary diagnostics are skipped (see run_diagnostics).
_BUILD_SCORER = "automl"


def _was_capability_build(result: EvalResult) -> bool:
    return any(score.judge_name == _BUILD_SCORER for score in result.scores)


def reclassify_run(run: EvalRun) -> EvalRun:
    """A copy of ``run`` with diagnostics recomputed by the current code.

    Uses the server inventory recorded on the run (``config.registered_servers``)
    when present, else the fallback heuristics.
    """
    recorded = run.config.get("registered_servers")
    known_servers = frozenset(recorded) if recorded is not None else None
    results = []
    for result in run.results:
        updated = result.model_copy(deep=True)
        run_diagnostics(
            updated,
            capability_build=_was_capability_build(updated),
            known_servers=known_servers,
        )
        results.append(updated)
    return run.model_copy(update={"results": results})


def reclassify_export(
    source_uri: str,
    dest_uri: str,
    *,
    datasets: list[str] | None = None,
    s3_client: Any = None,
) -> list[tuple[EvalRun, EvalRun]]:
    """Reclassify every exported run under ``source_uri`` into ``dest_uri``.

    The source is only read. Each run is written to the destination with the
    same key layout and its original git/CI provenance.

    Args:
        source_uri: Export root to read, ``s3://bucket[/prefix]``.
        dest_uri: Export root to write; must differ from the source.
        datasets: Only these datasets; all if None.
        s3_client: A boto3 S3 client; one is created when omitted.

    Returns:
        ``(original, reclassified)`` pairs, oldest first.

    Raises:
        ValueError: If source and destination are the same location.
    """
    if parse_s3_uri(source_uri) == parse_s3_uri(dest_uri):
        raise ValueError("reclassify must write to a different location")
    client = s3_client or _default_client()
    pairs = []
    for record in load_run_records(source_uri, datasets=datasets, s3_client=client):
        updated = reclassify_run(record.run)
        export_run_to_s3(
            updated,
            dest_uri,
            s3_client=client,
            provenance=Provenance.of(record.summary),
        )
        pairs.append((record.run, updated))
    return pairs
