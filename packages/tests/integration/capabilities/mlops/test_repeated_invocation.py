"""Nightly: each serving mode answers repeated calls through the gateway.

One capability per serving mode — trained model, model plus input-preparation
code, code only — each called ``CALLS_PER_MODE`` times, paced so the run spans
ordinary cluster churn. Each mode must answer at least 99% of its calls
correctly, and every failure is written to ``invocation-report.json`` with its
cause.

No call is retried here and the CI job runs without ``--reruns``: a retry would
hide exactly the failures this test counts.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/mlops/test_repeated_invocation.py -m nightly -s
"""

from __future__ import annotations

import asyncio
import io
import json
import math
import os
import statistics
import subprocess  # nosec B404
import time
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx
import pytest
from build_helpers_capability import (
    submit_training,
    wait_for_endpoint_ready,
    wait_for_training,
)
from conftest import (
    cleanup_error,
    create_mcp_session,
    extract_prediction_values,
    get_all_mcp_text,
    get_mcp_text,
    xylem_gateway_mcp_url,
)
from fixtures.resources import upload_parquet_dataset
from pydantic import BaseModel, ConfigDict
from seed_data_capabilities import (
    FEATURE_COLUMNS,
    SEED_DATASET_ROWS,
    sample_feature_payload,
)

CALLS_PER_MODE = 200
CALL_INTERVAL_S = 2.0
CALL_TIMEOUT_S = 30.0
# A mode this many failures in a row is down; its remaining calls are not made.
MAX_CONSECUTIVE_FAILURES = 10
# Calls left when this runs out are not made, so the report is always written.
CALL_PHASE_DEADLINE_S = 30 * 60
MIN_SUCCESS_RATE = 0.99
REPORT_PATH = Path(os.getenv("INVOCATION_REPORT", "invocation-report.json"))

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.capability,
    pytest.mark.nightly,
    pytest.mark.timeout(3300),
]

PREDICTORS = Path(__file__).parent / "predictors"
FFT_CODE = (PREDICTORS / "fft_predictor.py").read_text()
FAHRENHEIT_CODE = (PREDICTORS / "weather_fahrenheit_predictor.py").read_text()

TRAINING_SCRIPT = f"""\
import os

import mlflow
import mlflow.sklearn
import pandas as pd
from sklearn.tree import DecisionTreeClassifier

FEATURES = {list(FEATURE_COLUMNS)!r}

frame = pd.read_parquet(os.environ["FANGORN_INPUT_TRAIN_LOCATION"])
model = DecisionTreeClassifier(random_state=0).fit(frame[FEATURES], frame["weather"])

mlflow.set_experiment(os.environ["FANGORN_EXPERIMENT_NAME"])
with mlflow.start_run():
    mlflow.sklearn.log_model(
        model,
        name="model",
        registered_model_name=os.environ["FANGORN_MODEL_NAME"],
        serialization_format=mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE,
        input_example=frame[FEATURES].head(2),
    )
"""

# A training row, so the tree answers it exactly.
FEATURES = sample_feature_payload()
EXPECTED_WEATHER = SEED_DATASET_ROWS[0]["weather"]
FAHRENHEIT_INPUT = {
    "temperature_f": FEATURES["temperature"] * 9 / 5 + 32,
    "humidity": FEATURES["humidity"],
    "wind_speed": FEATURES["wind_speed"],
    "pressure": FEATURES["pressure"],
}
FFT_INPUT = {
    "signal": [math.sin(2 * math.pi * i / 8) for i in range(56)],
    "stride_hours": 3.0,
}

WEATHER_OUTPUT = {
    "type": "object",
    "properties": {"predictions": {"type": "array", "items": {"type": "string"}}},
}
FFT_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "signal": {"type": "array", "items": {"type": "number"}},
        "stride_hours": {"type": "number"},
    },
    "required": ["signal"],
}
FFT_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"predictions": {"type": "array", "items": {"type": "object"}}},
}
INSTRUCTIONS = (
    "## Data sources\nCaller-supplied values.\n\n## Preprocessing\nNone.\n\n"
    "## Invocation\nRealtime, single row.\n\n## Caveats\nNightly test fixture."
)


class Gateway(BaseModel):
    """Opens a gateway MCP session with a token fetched at open time."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    mcp_url: str
    xylem_url: str
    auth_provider: Any
    workspace_id: str

    async def headers(self) -> dict[str, str]:
        token = await self.auth_provider.get_token("analyst")
        return {
            "Authorization": f"Bearer {token}",
            "X-Fangorn-Workspace": self.workspace_id,
        }

    @asynccontextmanager
    async def session(self) -> AsyncIterator[Any]:
        async with create_mcp_session(self.mcp_url, await self.headers()) as s:
            yield s


class ServedMode(BaseModel):
    mode: str
    tool: str
    arguments: dict[str, Any]
    is_correct: Callable[[Any], bool]


class Created(BaseModel):
    """Everything setup made, recorded as it is made so teardown sees partials."""

    capabilities: list[str] = []
    endpoints: list[str] = []
    job_id: str | None = None
    dataset_id: str | None = None


class Failure(BaseModel):
    mode: str
    call: int
    # Session open plus the tool call, as an agent pays it.
    call_ms: int
    cause: str
    detail: str


def _number_schema(names: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {name: {"type": "number"} for name in names},
        "required": names,
    }


def _weather_correct(result: Any) -> bool:
    return extract_prediction_values(result) == [EXPECTED_WEATHER]


def _fft_correct(result: Any) -> bool:
    (first,) = extract_prediction_values(result)
    # sin(2πi/8) sampled every 3h has a 24h period.
    return abs(float(first["dominant_period"]) - 24.0) < 1.0


def _training_parquet() -> bytes:
    import pandas as pd

    buf = io.BytesIO()
    pd.DataFrame(SEED_DATASET_ROWS).to_parquet(buf, index=False)
    return buf.getvalue()


def _first_line_json(result: Any) -> dict:
    return json.loads(get_mcp_text(result).split("\n")[0])


async def _gather_all(*steps: Awaitable[Any]) -> list[Any]:
    """Await every step to completion, then raise all their errors together.

    Nothing is cancelled: a deploy cut off mid-call could leave an endpoint
    whose name teardown never learned.
    """
    outcomes = await asyncio.gather(*steps, return_exceptions=True)
    errors = [o for o in outcomes if isinstance(o, BaseException)]
    if errors:
        raise BaseExceptionGroup("capability setup failed", errors)
    return outcomes


@pytest.fixture(scope="module")
async def gateway(auth_provider) -> Gateway:
    from fixtures.auth import _resolve_workspace
    from fixtures.services import GATEWAY_URL

    xylem_url = f"{GATEWAY_URL}/xylem/api/v1"
    token = await auth_provider.get_token("analyst")
    async with httpx.AsyncClient(timeout=30.0) as client:
        workspace_id = await _resolve_workspace(client, token, "analyst")
    return Gateway(
        mcp_url=xylem_gateway_mcp_url(xylem_url),
        xylem_url=xylem_url,
        auth_provider=auth_provider,
        workspace_id=workspace_id,
    )


async def _register(
    gw: Gateway,
    created: Created,
    *,
    name: str,
    endpoint: str,
    kind: str,
    input_schema: dict,
    output_schema: dict,
    sample_input: dict,
) -> str:
    async with gw.session() as session:
        result = await session.call_tool(
            "roots-mlops-capabilities_RegisterCapability",
            {
                "name": name,
                "endpoint_name": endpoint,
                "model_name": endpoint,
                "description": f"Nightly repeated-call fixture ({kind}).",
                "instructions": INSTRUCTIONS,
                "input_schema": input_schema,
                "output_schema": output_schema,
                "kind": kind,
                "sample_input": sample_input,
            },
        )
    assert not result.isError, f"Registering {name} failed: {get_mcp_text(result)}"
    stored = _first_line_json(result)["name"]
    created.capabilities.append(stored)
    return f"roots-mlops-capabilities_{stored}"


async def _deploy(gw: Gateway, created: Created, **arguments: Any) -> str:
    async with gw.session() as session:
        result = await session.call_tool("roots-mlops-training_Deploy", arguments)
        assert not result.isError, f"Deploy failed: {get_mcp_text(result)}"
        endpoint = _first_line_json(result)["endpoint_name"]
        created.endpoints.append(endpoint)
        await wait_for_endpoint_ready(session, endpoint)
    return endpoint


async def _code_only(gw: Gateway, created: Created, suffix: str) -> ServedMode:
    # Not "fft_compute_": test_deploy_compute's pre-cleanup deletes every
    # capability with that prefix.
    name = f"soak_periodic_signal_{suffix}"
    endpoint = await _deploy(
        gw,
        created,
        capability_name=name,
        code=FFT_CODE,
        kind="compute",
        input_schema=FFT_INPUT_SCHEMA,
        output_schema=FFT_OUTPUT_SCHEMA,
        sample_input=FFT_INPUT,
    )
    tool = await _register(
        gw,
        created,
        name=name,
        endpoint=endpoint,
        kind="compute",
        input_schema=FFT_INPUT_SCHEMA,
        output_schema=FFT_OUTPUT_SCHEMA,
        sample_input=FFT_INPUT,
    )
    return ServedMode(
        mode="code only", tool=tool, arguments=FFT_INPUT, is_correct=_fft_correct
    )


async def _train(gw: Gateway, created: Created, name: str, dataset: dict) -> str:
    async with gw.session() as session:
        submission = await submit_training(
            session, code=TRAINING_SCRIPT, capability_name=name, dataset=dataset
        )
        created.job_id = submission["job_id"]
        return (await wait_for_training(session, submission))["model_uri"]


async def _model_modes(
    gw: Gateway, created: Created, suffix: str, dataset: dict
) -> list[ServedMode]:
    trained_name, prepared_name = f"soak_weather_{suffix}", f"soak_weather_f_{suffix}"
    model_uri = await _train(gw, created, trained_name, dataset)
    feature_schema = _number_schema(list(FEATURE_COLUMNS))
    raw_schema = _number_schema(list(FAHRENHEIT_INPUT))

    trained, prepared = await _gather_all(
        _deploy(
            gw,
            created,
            capability_name=trained_name,
            model_uri=model_uri,
            framework="sklearn",
            kind="tabular",
            input_schema=feature_schema,
            output_schema=WEATHER_OUTPUT,
        ),
        _deploy(
            gw,
            created,
            capability_name=prepared_name,
            code=FAHRENHEIT_CODE,
            model_uri=model_uri,
            framework="sklearn",
            kind="compute",
            input_schema=raw_schema,
            output_schema=WEATHER_OUTPUT,
            sample_input=FAHRENHEIT_INPUT,
        ),
    )
    trained_tool = await _register(
        gw,
        created,
        name=trained_name,
        endpoint=trained,
        kind="tabular",
        input_schema=feature_schema,
        output_schema=WEATHER_OUTPUT,
        sample_input=FEATURES,
    )
    prepared_tool = await _register(
        gw,
        created,
        name=prepared_name,
        endpoint=prepared,
        kind="compute",
        input_schema=raw_schema,
        output_schema=WEATHER_OUTPUT,
        sample_input=FAHRENHEIT_INPUT,
    )
    return [
        ServedMode(
            mode="trained model",
            tool=trained_tool,
            arguments=FEATURES,
            is_correct=_weather_correct,
        ),
        ServedMode(
            mode="model + input prep",
            tool=prepared_tool,
            arguments=FAHRENHEIT_INPUT,
            is_correct=_weather_correct,
        ),
    ]


async def _wait_until_listed(gw: Gateway, modes: list[ServedMode]) -> None:
    wanted = {m.tool for m in modes}
    listed: set[str] = set()
    for _ in range(12):
        async with gw.session() as session:
            listed = {t.name for t in (await session.list_tools()).tools}
        if wanted <= listed:
            return
        await asyncio.sleep(5)
    pytest.fail(f"Gateway never listed {sorted(wanted - listed)} after 60s")


async def _teardown(gw: Gateway, created: Created) -> list[str]:
    steps = [
        ("roots-mlops-capabilities_DeleteCapability", {"name": name})
        for name in created.capabilities
    ]
    if created.job_id:
        steps.append((
            "roots-mlops-training_CancelTrainingJob",
            {"job_id": created.job_id},
        ))
    steps += [
        ("roots-mlops-capabilities_DeleteEndpoint", {"endpoint_name": endpoint})
        for endpoint in dict.fromkeys(created.endpoints)
    ]
    errors: list[str] = []
    for tool, arguments in steps:
        try:
            async with gw.session() as session:
                note = cleanup_error(
                    await session.call_tool(tool, arguments), f"{tool} {arguments}"
                )
            if note:
                errors.append(note)
        except Exception as e:
            errors.append(f"{tool} {arguments}: {type(e).__name__}: {e}")
    if created.dataset_id:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                gone = await client.delete(
                    f"{gw.xylem_url}/datasets/{created.dataset_id}",
                    headers=await gw.headers(),
                )
            if gone.status_code not in (200, 202, 204, 404):
                errors.append(f"dataset {created.dataset_id}: {gone.status_code}")
        except Exception as e:
            errors.append(f"dataset {created.dataset_id}: {type(e).__name__}: {e}")
    return errors


@pytest.fixture(scope="module")
async def served_modes(
    require_component_module, gateway: Gateway
) -> AsyncIterator[list[ServedMode]]:
    """Deploy and register one capability per serving mode; tear all down."""
    await require_component_module(
        "roots_mlops_training", "roots_mlops_kserve", "roots_mlops_capabilities"
    )
    suffix = uuid.uuid4().hex[:6]
    created = Created()
    try:
        dataset = await upload_parquet_dataset(
            gateway.xylem_url,
            await gateway.auth_provider.get_token("analyst"),
            gateway.workspace_id,
            body=_training_parquet(),
            title=f"soak-weather-{suffix}",
            description="Weather rows for the nightly repeated-call test.",
        )
        created.dataset_id = dataset["id"]
        model_modes, code_only = await _gather_all(
            _model_modes(gateway, created, suffix, dataset),
            _code_only(gateway, created, suffix),
        )
        modes = [*model_modes, code_only]
        await _wait_until_listed(gateway, modes)
        yield modes
    finally:
        errors = await _teardown(gateway, created)
        if errors:
            pytest.fail("Resource cleanup failed: " + "; ".join(errors))


def _cause(result: Any) -> str:
    for text in get_all_mcp_text(result):
        try:
            body = json.loads(text)
        except (TypeError, ValueError):
            continue
        if isinstance(body, dict) and body.get("error_code"):
            return str(body["error_code"])
    return "UNSTRUCTURED_ERROR"


def _wrong_result(mode: ServedMode, result: Any) -> bool:
    try:
        return not mode.is_correct(result)
    except Exception:
        return True


async def _call_once(gw: Gateway, mode: ServedMode) -> tuple[str, str]:
    """One call; returns ``("", "")`` on success, else ``(cause, detail)``."""
    try:
        async with asyncio.timeout(CALL_TIMEOUT_S):
            async with gw.session() as session:
                result = await session.call_tool(mode.tool, mode.arguments)
    except TimeoutError:
        return "CALL_TIMEOUT", f"no answer within {CALL_TIMEOUT_S:.0f}s"
    except Exception as e:
        return type(e).__name__, str(e)
    if result.isError:
        return _cause(result), get_mcp_text(result)
    if _wrong_result(mode, result):
        return "WRONG_RESULT", get_mcp_text(result)
    return "", ""


async def _call_repeatedly(
    gw: Gateway, mode: ServedMode, deadline: float
) -> tuple[list[float], list[Failure]]:
    latencies: list[float] = []
    failures: list[Failure] = []
    consecutive = 0
    for call in range(CALLS_PER_MODE):
        stopped = ""
        if consecutive >= MAX_CONSECUTIVE_FAILURES:
            stopped = f"stopped after {consecutive} consecutive failures"
        elif time.monotonic() >= deadline:
            stopped = "call phase deadline reached"
        if stopped:
            failures += [
                Failure(
                    mode=mode.mode,
                    call=skipped,
                    call_ms=0,
                    cause="NOT_ATTEMPTED",
                    detail=stopped,
                )
                for skipped in range(call, CALLS_PER_MODE)
            ]
            break
        started = time.monotonic()
        cause, detail = await _call_once(gw, mode)
        call_ms = (time.monotonic() - started) * 1000
        latencies.append(call_ms)
        consecutive = consecutive + 1 if cause else 0
        if cause:
            failures.append(
                Failure(
                    mode=mode.mode,
                    call=call,
                    call_ms=round(call_ms),
                    cause=cause,
                    detail=detail[:500],
                )
            )
        await asyncio.sleep(CALL_INTERVAL_S)
    return latencies, failures


def _deploy_revision() -> dict[str, Any]:
    """The platform's current Helm revision, so a bad night can be lined up with
    a deploy. Context only: a failed lookup is recorded, never fatal."""
    try:
        done = subprocess.run(  # nosec B603 B607
            ["helm", "history", "fangorn", "-n", "fangorn-platform", "--max", "1"]
            + ["-o", "json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"unavailable": f"{type(e).__name__}: {e}"[:200]}
    if done.returncode != 0:
        return {"unavailable": done.stderr.strip()[:200]}
    try:
        (latest,) = json.loads(done.stdout)
    except ValueError as e:
        return {"unavailable": f"unreadable helm history: {e}"[:200]}
    return {
        key: latest.get(key)
        for key in ("revision", "updated", "status", "chart", "app_version")
    }


def _report(
    modes: list[ServedMode], runs: list[tuple[list[float], list[Failure]]]
) -> dict:
    per_mode = {}
    for mode, (latencies, failures) in zip(modes, runs, strict=True):
        per_mode[mode.mode] = {
            "calls": CALLS_PER_MODE,
            "attempted": len(latencies),
            "failures": len(failures),
            "success_rate": (CALLS_PER_MODE - len(failures)) / CALLS_PER_MODE,
            "causes": dict(Counter(f.cause for f in failures)),
            "p50_call_ms": round(statistics.median(latencies)),
            "p95_call_ms": round(statistics.quantiles(latencies, n=20)[18]),
        }
    failures = [f for _, mode_failures in runs for f in mode_failures]
    calls = CALLS_PER_MODE * len(modes)
    return {
        "calls": calls,
        "pooled_success_rate": (calls - len(failures)) / calls,
        "threshold_per_mode": MIN_SUCCESS_RATE,
        "interval_s": CALL_INTERVAL_S,
        "modes": per_mode,
        "causes": dict(Counter(f.cause for f in failures)),
        "failures": [f.model_dump() for f in failures],
    }


class TestRepeatedInvocation:
    async def test_every_serving_mode_answers_repeated_calls(
        self, served_modes: list[ServedMode], gateway: Gateway
    ):
        started_at, revision_at_start = datetime.now(UTC), _deploy_revision()
        deadline = time.monotonic() + CALL_PHASE_DEADLINE_S
        runs = await asyncio.gather(
            *(_call_repeatedly(gateway, mode, deadline) for mode in served_modes)
        )
        report = _report(served_modes, runs)
        report["run"] = {
            "started_at": started_at.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
            "deploy_revision_at_start": revision_at_start,
            "deploy_revision_at_end": _deploy_revision(),
        }
        REPORT_PATH.write_text(json.dumps(report, indent=2))
        print(json.dumps({k: v for k, v in report.items() if k != "failures"}))
        for f in report["failures"]:
            print(f"FAILED {f['mode']} #{f['call']} {f['cause']}: {f['detail'][:200]}")

        below = {
            name: mode
            for name, mode in report["modes"].items()
            if mode["success_rate"] < MIN_SUCCESS_RATE
        }
        assert not below, (
            f"Modes under {MIN_SUCCESS_RATE:.0%}: "
            + "; ".join(
                f"{name} {mode['success_rate']:.1%} "
                f"({mode['failures']}/{mode['calls']} failed, causes {mode['causes']})"
                for name, mode in below.items()
            )
            + f". Every failure: {REPORT_PATH}"
        )
