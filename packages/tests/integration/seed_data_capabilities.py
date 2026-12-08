"""Shared seed data for capability-build integration tests.

Both the lifecycle test (``test_capability_build_lifecycle.py``) and the
workspace-isolation test (``test_capability_workspace_isolation.py``) need
the same classifiable tabular dataset and the same cleanup semantics.
Keeping the dataset contract in one module lets them stay in sync.
"""

from __future__ import annotations

import httpx

# Classifiable tabular dataset: numeric features (temperature, humidity,
# wind_speed, pressure) and a categorical target (weather). Enough rows
# to let the agent split into train/holdout and still see each class.
SEED_DATASET_ROWS = [
    {
        "temperature": 22.1,
        "humidity": 45,
        "wind_speed": 12.5,
        "pressure": 1013,
        "weather": "clear",
    },
    {
        "temperature": 18.3,
        "humidity": 78,
        "wind_speed": 25.0,
        "pressure": 1002,
        "weather": "rain",
    },
    {
        "temperature": 30.5,
        "humidity": 30,
        "wind_speed": 8.0,
        "pressure": 1018,
        "weather": "clear",
    },
    {
        "temperature": 15.0,
        "humidity": 85,
        "wind_speed": 30.2,
        "pressure": 998,
        "weather": "rain",
    },
    {
        "temperature": 25.8,
        "humidity": 55,
        "wind_speed": 15.0,
        "pressure": 1010,
        "weather": "clear",
    },
    {
        "temperature": 12.4,
        "humidity": 92,
        "wind_speed": 35.1,
        "pressure": 995,
        "weather": "storm",
    },
    {
        "temperature": 28.0,
        "humidity": 40,
        "wind_speed": 10.0,
        "pressure": 1015,
        "weather": "clear",
    },
    {
        "temperature": 16.7,
        "humidity": 80,
        "wind_speed": 22.0,
        "pressure": 1000,
        "weather": "rain",
    },
    {
        "temperature": 10.2,
        "humidity": 95,
        "wind_speed": 40.5,
        "pressure": 990,
        "weather": "storm",
    },
    {
        "temperature": 27.3,
        "humidity": 35,
        "wind_speed": 5.0,
        "pressure": 1020,
        "weather": "clear",
    },
    {
        "temperature": 19.5,
        "humidity": 70,
        "wind_speed": 20.0,
        "pressure": 1005,
        "weather": "rain",
    },
    {
        "temperature": 11.8,
        "humidity": 90,
        "wind_speed": 38.0,
        "pressure": 992,
        "weather": "storm",
    },
    {
        "temperature": 24.0,
        "humidity": 50,
        "wind_speed": 14.0,
        "pressure": 1012,
        "weather": "clear",
    },
    {
        "temperature": 17.2,
        "humidity": 82,
        "wind_speed": 28.0,
        "pressure": 999,
        "weather": "rain",
    },
    {
        "temperature": 9.5,
        "humidity": 97,
        "wind_speed": 45.0,
        "pressure": 988,
        "weather": "storm",
    },
    {
        "temperature": 26.0,
        "humidity": 42,
        "wind_speed": 9.0,
        "pressure": 1016,
        "weather": "clear",
    },
    {
        "temperature": 20.1,
        "humidity": 65,
        "wind_speed": 18.0,
        "pressure": 1008,
        "weather": "rain",
    },
    {
        "temperature": 13.5,
        "humidity": 88,
        "wind_speed": 32.0,
        "pressure": 996,
        "weather": "storm",
    },
    {
        "temperature": 29.0,
        "humidity": 38,
        "wind_speed": 7.0,
        "pressure": 1019,
        "weather": "clear",
    },
    {
        "temperature": 14.8,
        "humidity": 84,
        "wind_speed": 26.0,
        "pressure": 1001,
        "weather": "rain",
    },
]


# Feature columns for payload construction.
FEATURE_COLUMNS = ("temperature", "humidity", "wind_speed", "pressure")
TARGET_COLUMN = "weather"


def sample_feature_payload() -> dict:
    """One row's features (target dropped). Used for capability invocation."""
    row = SEED_DATASET_ROWS[0]
    return {col: row[col] for col in FEATURE_COLUMNS}


async def seed_dataset(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    dataset_id: str,
) -> None:
    """Create the seed tabular dataset in ``workspace_id``. Idempotent
    (409 means it already exists from a prior run)."""
    resp = await client.post(
        f"{xylem_url}/datasets",
        json={
            "dataset_id": dataset_id,
            "source": "capability-test",
            "title": "Weather Classification Training Data",
            "description": (
                "Tabular weather observations with numeric features "
                "(temperature, humidity, wind_speed, pressure) and a "
                "categorical target column (weather: clear/rain/storm)."
            ),
            "data": SEED_DATASET_ROWS,
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert resp.status_code in (201, 409), (
        f"Seeding dataset {dataset_id} in {workspace_id} failed: "
        f"{resp.status_code} {resp.text}"
    )


async def cleanup_dataset(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    dataset_id: str,
) -> None:
    """Delete the build's own seed dataset. Best-effort; a failure here
    should not mask a failure in the test itself.

    Deliberately scoped to this run's own dataset. A workspace-wide prefix
    sweep would delete a concurrent run's live sandbox datasets; each run now
    mints its own workspace, whose teardown GCs the agent's scratch datasets.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    try:
        await client.delete(f"{xylem_url}/datasets/{dataset_id}", headers=headers)
    except Exception:
        pass
