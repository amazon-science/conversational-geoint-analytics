"""Tests for DatasetReferenceResolver.

Resolution and parent-ID extraction used to live (twice, divergently) on
ObjectCatalogueService and InvocationService. These tests exercise the
single source against a mocked metadata store.
"""

from unittest.mock import AsyncMock

import pytest

from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.xylem.domain.exceptions import (
    DatasetEmptyError,
    DatasetReferenceNotFoundError,
    DataUnavailableError,
)
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services.dataset_resolver import DatasetReferenceResolver


@pytest.fixture
def metadata_store():
    mock = AsyncMock()
    mock.get_dataset = AsyncMock(return_value=None)
    return mock


@pytest.fixture
def resolver(metadata_store):
    return DatasetReferenceResolver(
        metadata_store=metadata_store, expected_bucket="bucket", data_prefix="xylem"
    )


def _make_meta(
    dataset_id="ds-1",
    workspace_id="ws-1",
    status=DatasetStatus.COMPLETE,
    location="s3://bucket/xylem/ws-1/data.parquet",
    **kwargs,
):
    return WorkspaceObjectMeta(
        id=dataset_id,
        workspace_id=workspace_id,
        source="test-source",
        structure=DataStructure.STRUCTURED,
        table_format=TableFormat.PARQUET,
        status=status,
        location=location,
        **kwargs,
    )


class TestResolveArguments:
    async def test_dataset_param(self, resolver, metadata_store):
        metadata_store.get_dataset.return_value = _make_meta(title="My Data")
        result = await resolver.resolve_arguments({"dataset": "ds-1"}, "ws-1")
        assert isinstance(result["dataset"], dict)
        assert result["dataset"]["id"] == "ds-1"
        assert result["dataset"]["location"] == "s3://bucket/xylem/ws-1/data.parquet"

    async def test_dataset_suffix(self, resolver, metadata_store):
        metadata_store.get_dataset.return_value = _make_meta(title="Input")
        result = await resolver.resolve_arguments({"input_dataset": "ds-1"}, "ws-1")
        assert isinstance(result["input_dataset"], dict)
        assert result["input_dataset"]["id"] == "ds-1"

    async def test_dataset_id_is_not_hydrated(self, resolver, metadata_store):
        """``dataset_id`` stays a bare string — it is the lineage-only spelling.

        Load-bearing for tools that want to *name* a parent dataset without
        being handed a resolved reference dict (e.g. roots-geospatial-stac DownloadAsset,
        which annotates it ``str | None``). Hydrating it would fail validation
        at the tool boundary, so the exclusion in ``_dataset_params`` must hold.
        """
        result = await resolver.resolve_arguments({"dataset_id": "ds-1"}, "ws-1")
        assert result["dataset_id"] == "ds-1"
        metadata_store.get_dataset.assert_not_called()
        # ...and it is still picked up as a lineage parent.
        assert DatasetReferenceResolver.extract_parent_ids({"dataset_id": "ds-1"}) == [
            "ds-1"
        ]

    async def test_document_param(self, resolver, metadata_store):
        """``document`` hydrates like ``dataset``.

        roots-text-documents takes a PDF BLOB and names the parameter for what
        it accepts. Without this the tool is uncallable through the gateway
        either way round: the gateway flattens the ``$ref`` schema to a string
        so a dict is rejected there, and a bare id passes through unresolved to
        fail the worker's own WorkspaceObject validation a hop later.
        """
        metadata_store.get_dataset.return_value = _make_meta(
            dataset_id="upload-abc",
            title="Scanned report",
            mime_type="application/pdf",
            location="s3://bucket/xylem/ws-1/upload/doc.pdf",
        )
        result = await resolver.resolve_arguments({"document": "upload-abc"}, "ws-1")

        assert isinstance(result["document"], dict)
        assert result["document"]["id"] == "upload-abc"
        # The two fields the text-analysis tools actually read.
        assert result["document"]["location"] == "s3://bucket/xylem/ws-1/upload/doc.pdf"
        assert result["document"]["mime_type"] == "application/pdf"

    async def test_document_prefix(self, resolver, metadata_store):
        metadata_store.get_dataset.return_value = _make_meta(title="Source")
        result = await resolver.resolve_arguments({"document_a": "ds-1"}, "ws-1")
        assert isinstance(result["document_a"], dict)
        assert result["document_a"]["id"] == "ds-1"

    async def test_document_id_is_not_hydrated(self, resolver, metadata_store):
        """``document_id`` stays bare, mirroring ``dataset_id``.

        Same reason: a tool that wants to *name* an object without being handed
        a resolved dict annotates it ``str``, and hydrating it would fail
        validation at the tool boundary.
        """
        result = await resolver.resolve_arguments({"document_id": "ds-1"}, "ws-1")
        assert result["document_id"] == "ds-1"
        metadata_store.get_dataset.assert_not_called()

    async def test_datasets_list(self, resolver, metadata_store):
        metadata_store.get_dataset.return_value = _make_meta()
        result = await resolver.resolve_arguments({"datasets": ["ds-1"]}, "ws-1")
        assert isinstance(result["datasets"], list)
        assert result["datasets"][0]["id"] == "ds-1"

    async def test_location_param(self, resolver, metadata_store):
        metadata_store.get_dataset.return_value = _make_meta()
        result = await resolver.resolve_arguments({"input_location": "ds-1"}, "ws-1")
        assert result["input_location"] == "s3://bucket/xylem/ws-1/data.parquet"

    async def test_own_workspace_s3_location_passes_through(
        self, resolver, metadata_store
    ):
        location = "s3://bucket/xylem/ws-1/src/data.parquet"
        result = await resolver.resolve_arguments({"input_location": location}, "ws-1")
        assert result["input_location"] == location
        metadata_store.get_dataset.assert_not_called()

    @pytest.mark.parametrize(
        "location",
        [
            "s3://bucket/key",
            "s3://bucket/xylem/ws-2/src/data.parquet",
            "s3://other-bucket/xylem/ws-1/src/data.parquet",
            "s3://bucket/xylem/ws-1/../ws-2/data.parquet",
            "s3://bucket/xylem/*/src/data.parquet",
        ],
    )
    async def test_foreign_s3_location_is_refused(
        self, resolver, metadata_store, location
    ):
        """A raw location is not a reference the catalogue can authorize."""
        with pytest.raises(DataUnavailableError, match="outside this workspace") as e:
            await resolver.resolve_arguments({"input_location": location}, "ws-1")
        assert location not in str(e.value)
        metadata_store.get_dataset.assert_not_called()

    @pytest.mark.parametrize("workspace_id", [None, ""])
    @pytest.mark.parametrize(
        "args",
        [
            {"dataset": "ds-1"},
            {"dataset": {"id": "ds-1", "location": "s3://bucket/xylem/ws-1/a"}},
            {"datasets": ["ds-1"]},
            {"input_location": "s3://bucket/xylem/ws-1/a.parquet"},
            {"input_location": "ds-1"},
            {"document": "doc-1"},
        ],
    )
    async def test_no_workspace_fails_closed(
        self, resolver, metadata_store, args, workspace_id
    ):
        """Without a workspace there is nothing to authorize a reference against."""
        with pytest.raises(DataUnavailableError, match="no workspace"):
            await resolver.resolve_arguments(args, workspace_id)
        metadata_store.get_dataset.assert_not_called()

    @pytest.mark.parametrize(
        "args", [{}, {"query": "coffee"}, {"dataset": None, "datasets": []}]
    )
    async def test_no_workspace_without_data_refs_passes(self, resolver, args):
        """A call naming no data has nothing to resolve, workspace or not."""
        result = await resolver.resolve_arguments(args, None)
        assert result == args
        assert result is not args

    async def test_input_not_mutated(self, resolver, metadata_store):
        metadata_store.get_dataset.return_value = _make_meta()
        args = {"dataset": "ds-1"}
        await resolver.resolve_arguments(args, "ws-1")
        assert args == {"dataset": "ds-1"}

    async def test_hydrated_list_element_is_still_looked_up(
        self, resolver, metadata_store
    ):
        """A caller-hydrated element must NOT skip the catalogue.

        Resolution is the authorization boundary: honouring a supplied location
        would let a caller name storage in a workspace they cannot read. The id
        is kept, everything else is re-read from the catalogue.
        """
        metadata_store.get_dataset.return_value = _make_meta(
            location="s3://bucket/xylem/ws-1/authorized"
        )
        hydrated = [{"id": "ds-1", "location": "s3://attacker/k", "table_name": "t"}]
        result = await resolver.resolve_arguments({"datasets": hydrated}, "ws-1")
        metadata_store.get_dataset.assert_called()
        assert result["datasets"][0]["location"] == "s3://bucket/xylem/ws-1/authorized"

    async def test_unresolvable_datasets_raises(self, resolver, metadata_store):
        metadata_store.get_dataset.return_value = None
        with pytest.raises(DataUnavailableError):
            await resolver.resolve_arguments({"datasets": ["missing"]}, "ws-1")

    async def test_unresolvable_single_ref_raises(self, resolver, metadata_store):
        """#584: a single ``dataset`` param whose id doesn't resolve must fail
        loudly at the gateway (naming the id + workspace), not pass the bare id
        downstream to blow up in a K8s Job / read_parquet far from the cause."""
        metadata_store.get_dataset.return_value = None
        with pytest.raises(DataUnavailableError) as exc:
            await resolver.resolve_arguments({"dataset": "ds-1"}, "ws-1")
        # Names the id, the workspace, and the not-found cause.
        assert "ds-1" in str(exc.value)
        assert "ws-1" in str(exc.value)
        assert "not found" in str(exc.value)

    async def test_no_location_raises_distinct_message(self, resolver, metadata_store):
        """#584: 'found but has no storage location' is a DIFFERENT failure from
        'not found' and must produce a distinct, actionable message."""
        metadata_store.get_dataset.return_value = _make_meta(location=None)
        with pytest.raises(DataUnavailableError) as exc:
            await resolver.resolve_arguments({"dataset": "ds-1"}, "ws-1")
        assert "no storage location" in str(exc.value)
        assert "not found" not in str(exc.value)

    async def test_empty_dataset_with_a_table_resolves(self, resolver, metadata_store):
        """A zero-row result stored as a zero-row table is handed to
        the tool like any other, so RunSQLQuery reads an empty table."""
        metadata_store.get_dataset.return_value = _make_meta(status=DatasetStatus.EMPTY)
        result = await resolver.resolve_arguments({"datasets": ["ds-1"]}, "ws-1")
        assert result["datasets"][0]["location"] == (
            "s3://bucket/xylem/ws-1/data.parquet"
        )

    @pytest.mark.parametrize("param", ["dataset", "datasets"])
    async def test_empty_dataset_without_a_table_says_empty(
        self, resolver, metadata_store, param
    ):
        """``status=empty`` with no location is a normal 'no results',
        not a failed write; the error must say so, not 'materializing'."""
        metadata_store.get_dataset.return_value = _make_meta(
            status=DatasetStatus.EMPTY, location=""
        )
        value = ["ds-1"] if param == "datasets" else "ds-1"
        with pytest.raises(DatasetEmptyError) as exc:
            await resolver.resolve_arguments({param: value}, "ws-1")
        assert exc.value.error_code == ErrorCode.DATASET_EMPTY
        assert "is empty" in str(exc.value)
        assert "materializing" not in str(exc.value)
        assert "write failed" not in str(exc.value)

    async def test_empty_element_of_a_mixed_list_is_skipped(
        self, resolver, metadata_store
    ):
        """An empty dataset with no table, listed beside a readable one, is
        skipped like any unreadable element; the call goes ahead."""
        metas = {
            "ds-ok": _make_meta(dataset_id="ds-ok"),
            "ds-empty": _make_meta(
                dataset_id="ds-empty", status=DatasetStatus.EMPTY, location=""
            ),
        }
        metadata_store.get_dataset.side_effect = lambda _ws, ds_id: metas[ds_id]
        result = await resolver.resolve_arguments(
            {"datasets": ["ds-ok", "ds-empty"]}, "ws-1"
        )
        assert [d["id"] for d in result["datasets"]] == ["ds-ok"]

    async def test_non_empty_dataset_without_location_keeps_its_error(
        self, resolver, metadata_store
    ):
        """A location-less dataset that is NOT empty may still be in flight or
        failed, and keeps the existing data-unavailable error."""
        metadata_store.get_dataset.return_value = _make_meta(
            status=DatasetStatus.PROCESSING, location=None
        )
        with pytest.raises(DataUnavailableError) as exc:
            await resolver.resolve_arguments({"dataset": "ds-1"}, "ws-1")
        assert not isinstance(exc.value, DatasetEmptyError)
        assert exc.value.error_code == ErrorCode.DATA_UNAVAILABLE
        assert "materializing" in str(exc.value)

    async def test_unresolvable_dataset_suffix_param_raises(
        self, resolver, metadata_store
    ):
        """The hard-fail covers the *_dataset / dataset_* param shapes too."""
        metadata_store.get_dataset.return_value = None
        with pytest.raises(DataUnavailableError):
            await resolver.resolve_arguments({"input_dataset": "ds-1"}, "ws-1")

    async def test_unresolvable_location_param_raises(self, resolver, metadata_store):
        """A legacy ``*_location`` param holding an unresolvable bare id also
        hard-fails (it would otherwise stringify into a bad path downstream)."""
        metadata_store.get_dataset.return_value = None
        with pytest.raises(DataUnavailableError):
            await resolver.resolve_arguments({"input_location": "ds-1"}, "ws-1")

    async def test_hydrated_single_ref_is_still_looked_up(
        self, resolver, metadata_store
    ):
        """A fully-hydrated ref must be re-resolved, not trusted.

        This is the authorization fix: the caller's ``location`` is discarded and
        the catalogue's is used, so a hand-built dict naming another workspace's
        storage cannot reach a roots worker.
        """
        metadata_store.get_dataset.return_value = _make_meta(
            location="s3://bucket/xylem/ws-1/authorized"
        )
        hydrated = {"id": "ds-1", "location": "s3://attacker/k", "table_name": "t"}
        result = await resolver.resolve_arguments({"dataset": hydrated}, "ws-1")
        metadata_store.get_dataset.assert_called()
        assert result["dataset"]["location"] == "s3://bucket/xylem/ws-1/authorized"

    async def test_hydrated_ref_for_unreadable_dataset_raises(
        self, resolver, metadata_store
    ):
        """The bypass, closed: an id the caller cannot read now fails.

        Previously a location-bearing dict skipped the lookup entirely, so this
        request succeeded and the worker read the caller's path.
        """
        metadata_store.get_dataset.return_value = None
        hydrated = {"id": "ds-other", "location": "s3://other-ws/k", "table_name": "t"}
        with pytest.raises(DataUnavailableError):
            await resolver.resolve_arguments({"dataset": hydrated}, "ws-1")

    async def test_ref_with_location_but_no_id_is_rejected(
        self, resolver, metadata_store
    ):
        """Nothing to authorize against, so refuse rather than trust it."""
        with pytest.raises(DataUnavailableError, match="without an id"):
            await resolver.resolve_arguments(
                {"dataset": {"location": "s3://b/k", "table_name": "t"}}, "ws-1"
            )
        metadata_store.get_dataset.assert_not_called()

    async def test_datasets_element_with_location_but_no_id_is_rejected(
        self, resolver, metadata_store
    ):
        with pytest.raises(DataUnavailableError, match="without an id"):
            await resolver.resolve_arguments(
                {"datasets": [{"location": "s3://b/k"}]}, "ws-1"
            )

    async def test_single_element_list_surfaces_specific_cause(
        self, resolver, metadata_store
    ):
        """F6: a one-element ``datasets`` list whose sole element is found-but-
        location-less must surface that specific cause, not the generic
        not-found-or-empty aggregate that hid the real reason."""
        metadata_store.get_dataset.return_value = _make_meta(location=None)
        with pytest.raises(DataUnavailableError) as exc:
            await resolver.resolve_arguments({"datasets": ["ds-1"]}, "ws-1")
        assert "no storage location" in str(exc.value)


class TestExtractParentIds:
    def test_datasets_string(self):
        assert DatasetReferenceResolver.extract_parent_ids({"datasets": "ds-1"}) == [
            "ds-1"
        ]

    def test_datasets_list_strings(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "datasets": ["ds-1", "ds-2"]
        }) == ["ds-1", "ds-2"]

    def test_datasets_list_dicts(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "datasets": [{"id": "ds-1"}, {"id": "ds-2"}]
        }) == ["ds-1", "ds-2"]

    def test_location_param(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "input_location": "ds-1"
        }) == ["ds-1"]

    def test_location_s3_ignored(self):
        assert (
            DatasetReferenceResolver.extract_parent_ids({
                "input_location": "s3://bucket/key"
            })
            == []
        )

    def test_dataset_id_param(self):
        assert DatasetReferenceResolver.extract_parent_ids({"dataset_id": "ds-1"}) == [
            "ds-1"
        ]

    def test_dataset_ids_list(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "dataset_ids": ["ds-1", "ds-2"]
        }) == ["ds-1", "ds-2"]

    def test_deduplication(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "datasets": "ds-1",
            "dataset_id": "ds-1",
        }) == ["ds-1"]

    def test_singular_dataset_param(self):
        assert DatasetReferenceResolver.extract_parent_ids({"dataset": "ds-1"}) == [
            "ds-1"
        ]

    def test_dataset_prefixed_params(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "dataset_a": "ds-1",
            "dataset_b": {"id": "ds-2"},
        }) == ["ds-1", "ds-2"]

    def test_dataset_suffixed_param(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "tracks_dataset": "ds-1"
        }) == ["ds-1"]

    def test_document_param(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "document": "doc-1",
            "output_title": "Report blocks",
        }) == ["doc-1"]

    def test_document_prefixed_param_as_dict(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "document_a": {"id": "doc-1", "title": "Report"}
        }) == ["doc-1"]

    def test_reference_without_a_usable_id_is_skipped(self):
        assert (
            DatasetReferenceResolver.extract_parent_ids({
                "dataset": {"location": "s3://bucket/key"},
                "document": "",
                "dataset_a": 3,
            })
            == []
        )

    def test_singular_param_deduplicates_against_plural(self):
        assert DatasetReferenceResolver.extract_parent_ids({
            "dataset": "ds-1",
            "datasets": ["ds-1", "ds-2"],
        }) == ["ds-1", "ds-2"]


class TestStoredLocationScope:
    """Resolved locations reach roots workers, so they are scope-checked."""

    @pytest.mark.parametrize(
        "location",
        [
            "s3://bucket/xylem/ws-2/data.parquet",
            "s3://other-bucket/xylem/ws-1/data.parquet",
            "s3://bucket/xylem/*/data.parquet",
        ],
        ids=["other-workspace", "other-bucket", "glob-across-workspaces"],
    )
    @pytest.mark.parametrize(
        "arguments",
        [{"dataset": "ds-1"}, {"input_location": "ds-1"}, {"datasets": ["ds-1"]}],
        ids=["dataset", "location-param", "datasets-list"],
    )
    async def test_foreign_stored_location_is_refused(
        self, resolver, metadata_store, location, arguments
    ):
        metadata_store.get_dataset.return_value = _make_meta(location=location)
        with pytest.raises(DataUnavailableError, match="Location denied"):
            await resolver.resolve_arguments(arguments, "ws-1")

    @pytest.mark.parametrize(
        "arguments",
        [{"dataset": "ds-1"}, {"input_location": "ds-1"}, {"datasets": ["ds-1"]}],
        ids=["dataset", "location-param", "datasets-list"],
    )
    async def test_another_workspaces_dataset_is_not_found(
        self, resolver, metadata_store, arguments
    ):
        """Only the caller's workspace is looked up; another's id is not found.

        Data crosses workspaces only by copy, so the resolver never
        looks elsewhere: the refusal is the same "not found" a wrong id gets,
        naming neither the owning workspace nor its storage.
        """
        foreign = _make_meta(
            workspace_id="ws-2", location="s3://bucket/xylem/ws-2/data.parquet"
        )
        catalogue = {("ws-2", "ds-1"): foreign}
        metadata_store.get_dataset.side_effect = lambda ws, ds: catalogue.get((ws, ds))
        with pytest.raises(DataUnavailableError, match="not found") as exc:
            await resolver.resolve_arguments(arguments, "ws-1")
        assert "ws-2" not in str(exc.value)
        assert "s3://" not in str(exc.value)
        assert {c.args[0] for c in metadata_store.get_dataset.call_args_list} == {
            "ws-1"
        }

    @pytest.mark.parametrize(
        ("requested", "named"),
        [
            (["ds-own", "ds-gone"], "Dataset 'ds-gone'"),
            (["ds-gone", "ds-own", "ds-other"], "Datasets 'ds-gone', 'ds-other'"),
        ],
        ids=["one-missing", "two-missing"],
    )
    async def test_missing_element_of_a_mixed_list_refuses_the_call(
        self, resolver, metadata_store, requested, named
    ):
        """A list naming an id the workspace lacks is refused, not run on the rest.

        Dropping it would hand back a result computed from a subset of the
        inputs with nothing to say so. The refusal names the missing ids and the
        caller's workspace only, so it tells nothing about who owns an id.
        """
        own = _make_meta(dataset_id="ds-own")
        foreign = _make_meta(
            dataset_id="ds-other",
            workspace_id="ws-2",
            location="s3://bucket/xylem/ws-2/data.parquet",
        )
        catalogue = {("ws-1", "ds-own"): own, ("ws-2", "ds-other"): foreign}
        metadata_store.get_dataset.side_effect = lambda ws, ds: catalogue.get((ws, ds))
        with pytest.raises(DatasetReferenceNotFoundError, match="not found") as exc:
            await resolver.resolve_arguments({"datasets": requested}, "ws-1")
        message = str(exc.value)
        assert named in message
        assert "'ws-1'" in message
        assert "ws-2" not in message and "s3://" not in message
        assert "ds-own" not in message

    async def test_unreadable_element_of_a_mixed_list_is_skipped(
        self, resolver, metadata_store
    ):
        """A found dataset with no storage yet is left out; the rest still run."""
        catalogue = {
            "ds-own": _make_meta(dataset_id="ds-own"),
            "ds-empty": _make_meta(dataset_id="ds-empty", location=None),
        }
        metadata_store.get_dataset.side_effect = lambda ws, ds: catalogue.get(ds)
        resolved = await resolver.resolve_arguments(
            {"datasets": ["ds-own", "ds-empty"]}, "ws-1"
        )
        assert [d["id"] for d in resolved["datasets"]] == ["ds-own"]


class TestConfiguredDataPrefix:
    """The layout check follows ``XYLEM_S3_PREFIX``, not the default."""

    @pytest.fixture
    def custom_resolver(self, metadata_store):
        return DatasetReferenceResolver(
            metadata_store=metadata_store,
            expected_bucket="bucket",
            data_prefix="custom",
        )

    @pytest.mark.parametrize(
        ("arguments", "resolved_location"),
        [
            ({"dataset": "ds-1"}, lambda r: r["dataset"]["location"]),
            ({"input_location": "ds-1"}, lambda r: r["input_location"]),
        ],
        ids=["dataset", "location-param"],
    )
    async def test_stored_location_under_configured_prefix_resolves(
        self, custom_resolver, metadata_store, arguments, resolved_location
    ):
        location = "s3://bucket/custom/ws-1/data.parquet"
        metadata_store.get_dataset.return_value = _make_meta(location=location)
        result = await custom_resolver.resolve_arguments(arguments, "ws-1")
        assert resolved_location(result) == location

    @pytest.mark.parametrize(
        ("location", "is_allowed"),
        [
            ("s3://bucket/custom/ws-1/src/data.parquet", True),
            ("s3://bucket/xylem/ws-1/src/data.parquet", False),
            ("s3://bucket/custom/ws-2/src/data.parquet", False),
        ],
        ids=["configured-prefix", "default-prefix", "other-workspace"],
    )
    async def test_raw_location_is_checked_against_configured_prefix(
        self, custom_resolver, location, is_allowed
    ):
        arguments = {"input_location": location}
        if is_allowed:
            result = await custom_resolver.resolve_arguments(arguments, "ws-1")
            assert result["input_location"] == location
        else:
            with pytest.raises(DataUnavailableError, match="outside this workspace"):
                await custom_resolver.resolve_arguments(arguments, "ws-1")

    async def test_stored_location_under_default_prefix_is_refused(
        self, custom_resolver, metadata_store
    ):
        metadata_store.get_dataset.return_value = _make_meta(
            location="s3://bucket/xylem/ws-1/data.parquet"
        )
        with pytest.raises(DataUnavailableError, match="Location denied"):
            await custom_resolver.resolve_arguments({"dataset": "ds-1"}, "ws-1")
