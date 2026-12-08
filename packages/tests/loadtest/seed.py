"""Dataset seeding and cleanup for load tests.

Creates test datasets before load starts and cleans them up after.
Designed to be called from Locust lifecycle events.
"""

from __future__ import annotations

import logging
import random
import uuid

import requests

logger = logging.getLogger(__name__)

XYLEM_API = "/xylem/api/v1"


def seed_datasets(
    base_url: str,
    headers: dict[str, str],
    count: int = 3,
    row_counts: tuple[int, ...] = (2000, 5000, 8000),
) -> list[dict]:
    """Create test datasets and return their metadata.

    Datasets are wide (20 columns) and tall (2k-8k rows) so each
    DuckDB query holds a pool connection long enough to cause contention.

    Returns:
        List of {"id": str, "rows": int} dicts.
    """
    seeds = []
    for i in range(count):
        dataset_id = f"loadtest-{uuid.uuid4().hex[:8]}"
        row_count = random.choice(row_counts)
        rows = [
            {
                "id": j,
                "sensor_id": f"sensor-{j % 50}",
                "value_a": round(random.uniform(0, 100), 4),
                "value_b": round(random.uniform(-500, 500), 4),
                "value_c": round(random.uniform(0, 1), 6),
                "temperature": round(random.uniform(-40, 55), 2),
                "humidity": round(random.uniform(0, 100), 2),
                "pressure": round(random.uniform(950, 1050), 2),
                "wind_speed": round(random.uniform(0, 150), 1),
                "elevation": round(random.uniform(-100, 5000), 1),
                "latitude": round(random.uniform(-90, 90), 6),
                "longitude": round(random.uniform(-180, 180), 6),
                "category": random.choice(["alpha", "beta", "gamma", "delta"]),
                "region": random.choice(["north", "south", "east", "west", "central"]),
                "status": random.choice(["active", "inactive", "maintenance", "error"]),
                "priority": random.randint(1, 10),
                "score": round(random.gauss(50, 15), 2),
                "duration_ms": random.randint(1, 60000),
                "payload": f"record-{j}-{uuid.uuid4().hex[:16]}",
                "notes": f"Observation from sensor-{j % 50} at t={j}",
            }
            for j in range(row_count)
        ]
        resp = requests.post(
            f"{base_url}{XYLEM_API}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "loadtest",
                "title": f"Load Test Dataset {i}",
                "data": rows,
            },
            headers=headers,
            timeout=30,
        )
        if resp.status_code == 201:
            seeds.append({"id": dataset_id, "rows": row_count})
            logger.info(f"Seeded [{i + 1}/{count}] {dataset_id} ({row_count} rows)")
        else:
            logger.error(
                f"Seed [{i + 1}/{count}] FAILED: {resp.status_code} {resp.text[:200]}"
            )

    if not seeds:
        raise RuntimeError("No datasets seeded — cannot run load test")
    return seeds


def cleanup_datasets(
    base_url: str,
    headers: dict[str, str],
    seeds: list[dict],
) -> None:
    """Delete seeded datasets."""
    for seed in seeds:
        try:
            requests.delete(
                f"{base_url}{XYLEM_API}/datasets/{seed['id']}",
                headers=headers,
                timeout=10,
            )
        except Exception:
            pass
    logger.info(f"Cleaned up {len(seeds)} datasets")
