"""A seed is torn down with the datasets a run derived from it.

These run the teardown helpers against an in-process Xylem that answers the
lineage lookup and records each delete.
"""

from __future__ import annotations

import httpx
import pytest

from packages.tests.eval.harness import seed_fixtures
from packages.tests.eval.harness.seed_fixtures import delete_dataset, delete_object


class FakeXylem:
    """Answers ``GET /lineage/{id}`` with a seed's descendants; records deletes."""

    def __init__(self) -> None:
        self.descendants: dict[str, list[str]] = {}
        self.lineage_status = 200
        self.deleted: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        if request.method == "DELETE":
            self.deleted.append(path)
            return httpx.Response(200, json={"status": "deleted"})
        assert request.url.params["direction"] == "descendants"
        seed_id = path.removeprefix("lineage/")
        return httpx.Response(self.lineage_status, json=self._graph(seed_id))

    def _graph(self, seed_id: str) -> dict:
        derived = self.descendants.get(seed_id, [])
        nodes = [
            {"id": "d0", "type": "dataset", "label": "seed", "dataset_id": seed_id},
            {"id": "i0", "type": "invocation", "label": "AnalyzeDocument"},
            *(
                {"id": f"d{n}", "type": "dataset", "label": "out", "dataset_id": d}
                for n, d in enumerate(derived, start=1)
            ),
        ]
        return {"root_id": seed_id, "nodes": nodes, "edges": []}


@pytest.fixture
def xylem(monkeypatch: pytest.MonkeyPatch) -> FakeXylem:
    fake = FakeXylem()
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        seed_fixtures.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(fake), **kwargs),
    )
    return fake


class TestASeedsTeardown:
    @pytest.mark.asyncio
    async def test_a_dataset_goes_with_what_the_run_made_from_it(
        self, xylem: FakeXylem
    ) -> None:
        xylem.descendants["seed-1"] = ["joined-1", "summary-1"]

        await delete_dataset("http://xylem", "ws-1", "tok", "seed-1")

        assert sorted(xylem.deleted) == [
            "datasets/joined-1",
            "datasets/seed-1",
            "datasets/summary-1",
        ]

    @pytest.mark.asyncio
    async def test_a_document_goes_with_the_text_extracted_from_it(
        self, xylem: FakeXylem
    ) -> None:
        xylem.descendants["upload-1"] = ["text-1"]

        await delete_object("http://xylem", "ws-1", "tok", "upload-1")

        assert sorted(xylem.deleted) == ["datasets/text-1", "object/upload-1"]

    @pytest.mark.asyncio
    async def test_a_failed_lineage_lookup_still_deletes_the_seed(
        self, xylem: FakeXylem
    ) -> None:
        xylem.lineage_status = 500

        await delete_dataset("http://xylem", "ws-1", "tok", "seed-1")

        assert xylem.deleted == ["datasets/seed-1"]
