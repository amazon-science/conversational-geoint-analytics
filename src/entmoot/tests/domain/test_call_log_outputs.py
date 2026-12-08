"""The bounded, validated hand-back of the datasets a spawned worker made."""

from __future__ import annotations

from typing import Any

from fangorn.entmoot.domain.call_log_outputs import harvest_worker_datasets
from fangorn.entmoot.domain.models.call_log import CallLogEntry

_SAVE_TOOL = "xylem-workspace_SaveDataset"
_SCHEMA_TOOL = "xylem-workspace_GetDatasetSchema"


def _receipt(dataset_id: str, title: str) -> dict[str, Any]:
    """A workspace-object receipt, shaped as the gateway returns one."""
    return {
        "id": dataset_id,
        "title": title,
        "table_name": f"t_{dataset_id.replace('-', '_')}",
        "structure": "structured",
        "mime_type": "application/vnd.apache.parquet",
        "location": f"s3://bucket/{dataset_id}.parquet",
        "size": 12,
    }


def _made(dataset_id: str, title: str = "made") -> CallLogEntry:
    """A call that persisted a dataset: the gateway set ``datastore_ref``."""
    return CallLogEntry(
        id="cedar-made",
        tool_name=_SAVE_TOOL,
        result=_receipt(dataset_id, title),
        datastore_ref=dataset_id,
    )


class TestHarvestWorkerDatasets:
    def test_a_persisted_output_becomes_a_workspace_ref(self) -> None:
        refs, omitted = harvest_worker_datasets([_made("ds-1", "Airports")], 10)

        assert omitted == 0
        assert [(r.id, r.title, r.table_name, r.size) for r in refs] == [
            ("ds-1", "Airports", "t_ds_1", 12)
        ]

    def test_a_dataset_the_worker_only_read_is_not_handed_back(self) -> None:
        """A schema lookup echoes an existing dataset; it is an input."""
        read = CallLogEntry(
            id="cedar-read", tool_name=_SCHEMA_TOOL, result=_receipt("ds-in", "in")
        )

        refs, omitted = harvest_worker_datasets([read, _made("ds-out")], 10)

        assert [r.id for r in refs] == ["ds-out"]
        assert omitted == 0

    def test_only_the_newest_are_kept_and_the_rest_counted(self) -> None:
        entries = [_made(f"ds-{i}") for i in range(13)]

        refs, omitted = harvest_worker_datasets(entries, 10)

        assert omitted == 3
        assert [r.id for r in refs] == [f"ds-{i}" for i in range(3, 13)]

    def test_an_unreadable_receipt_is_counted_not_handed_back(self) -> None:
        bare = CallLogEntry(
            id="cedar-bare", tool_name=_SAVE_TOOL, result="saved", datastore_ref="x"
        )

        refs, omitted = harvest_worker_datasets([bare, _made("ds-ok")], 10)

        assert [r.id for r in refs] == ["ds-ok"]
        assert omitted == 1
