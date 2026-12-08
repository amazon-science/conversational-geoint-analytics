"""Static tests for the saved-script helpers in ``fixtures/scripts.py``. No cluster.

The parameter-override test reads ``output_dataset_ids(...)[-1]`` as the
dataset the run produced last, so the helper must keep the run's order.
"""

from __future__ import annotations

import pytest
from fixtures.scripts import output_dataset_ids

pytestmark = pytest.mark.static


def _response_end(*ids: str) -> dict:
    return {
        "type": "response_end",
        "metadata": {"output_refs": [{"id": dataset_id} for dataset_id in ids]},
    }


class TestOutputDatasetIds:
    def test_they_keep_the_order_the_run_created_them_in(self) -> None:
        created = [f"dataset-{index}" for index in range(20)]

        assert output_dataset_ids([_response_end(*created)]) == created

    def test_a_dataset_reported_twice_is_listed_once_where_it_first_came(
        self,
    ) -> None:
        events = [_response_end("seed", "output"), _response_end("seed", "summary")]

        assert output_dataset_ids(events) == ["seed", "output", "summary"]
