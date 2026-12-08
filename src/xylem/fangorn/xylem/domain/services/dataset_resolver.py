"""Dataset reference resolution.

Before a tool call reaches a roots server, dataset IDs in the arguments
must be resolved to full references (location, table, dimensions, columns)
so the tool can read data directly without calling back to xylem. This
service owns that single concern.

It recognizes the same argument shapes the gateway contract defines:

- ``dataset`` / ``*_dataset`` / ``dataset_*``: a string ID (or a ref dict
  carrying an ``id``) → resolved to a full reference dict
- ``datasets``: a list of IDs/refs → each element resolved
- ``*_location``: a legacy param → resolved to a bare S3 URI; a raw ``s3://``
  value is refused unless it is inside the caller's own workspace layouts

Resolution is also the AUTHORIZATION boundary. Storage is always read from the
catalogue for the caller's own workspace, never taken from the request, so a
caller-supplied ``location`` can never reach a roots worker. A reference that
names storage but carries no resolvable id is rejected rather than trusted,
because there is nothing to authorize it against — and so is any call naming
data that arrives without a workspace.
"""

from __future__ import annotations

from fangorn.heartwood.enums import DatasetStatus
from fangorn.heartwood.logging import logger
from fangorn.xylem.domain.exceptions import (
    DatasetEmptyError,
    DatasetReferenceNotFoundError,
    DataUnavailableError,
    ObjectLocationDeniedException,
)
from fangorn.xylem.domain.interfaces import WorkspaceMetadataStore
from fangorn.xylem.domain.models import ResolvedDatasetReference
from fangorn.xylem.domain.services.location_validation import (
    check_workspace_location,
    validate_stored_location,
)

# Storage-naming keys a caller must never be trusted to supply. Only the
# catalogue may say where a dataset lives, because only the catalogue lookup
# is authorized against the caller's workspace.
_STORAGE_KEYS = ("location", "table_name")


class DatasetReferenceResolver:
    """Resolves dataset references in tool arguments to full references.

    Depends only on the metadata store port — a pure domain service that
    turns the caller's lightweight dataset IDs into the rich references a
    roots tool needs.
    """

    def __init__(
        self,
        metadata_store: WorkspaceMetadataStore,
        *,
        expected_bucket: str,
        data_prefix: str,
    ):
        """Initialize the resolver.

        Args:
            metadata_store: Catalogue metadata port the references resolve from
            expected_bucket: Datastore bucket every resolved location must be in
            data_prefix: Prefix Xylem writes datasets under (``XYLEM_S3_PREFIX``)
        """
        self.metadata = metadata_store
        self.expected_bucket = expected_bucket
        self.data_prefix = data_prefix

    async def resolve_arguments(
        self,
        arguments: dict,
        workspace_id: str | None,
    ) -> dict:
        """Resolve every dataset reference in a tool's arguments.

        Returns a new arguments dict; the input is not mutated.

        Raises:
            DataUnavailableError: If a reference cannot be resolved, a raw
                ``s3://`` ``*_location`` is outside the caller's workspace, or
                the arguments name data but there is no workspace to authorize
                them against.
        """
        if not workspace_id:
            # Nothing to authorize against, so nothing that names data may pass;
            # a call that names none (a geocode) has nothing to resolve.
            if self._names_data(arguments):
                raise DataUnavailableError(
                    "This call references a dataset but carries no workspace, "
                    "so the reference cannot be authorized. Retry from a "
                    "workspace session."
                )
            return dict(arguments)

        resolved = dict(arguments)

        # Single-dataset params (dataset / *_dataset / dataset_*). EVERY
        # reference is resolved through the catalogue, which is the only lookup
        # authorized against the caller's own workspace — so a caller-supplied
        # location can never reach a roots worker. A bare id that won't resolve
        # raises DataUnavailableError rather than soft-failing and blowing up
        # downstream. Uses the SAME extractor as the ``datasets``
        # list, so identically-shaped refs resolve identically whichever param
        # carried them.
        for param in self._dataset_params(resolved):
            value = resolved[param]
            dataset_id = self._dataset_id_of(value)
            if dataset_id is None:
                # A ref naming storage but no id cannot be authorized: there is
                # nothing to look up, so honouring its location would hand a
                # worker an unchecked path. Fail loudly instead of silently
                # trusting it.
                if self._carries_storage(value):
                    raise DataUnavailableError(
                        f"Parameter '{param}' supplied a dataset location without "
                        "an id, so it cannot be authorized against this "
                        "workspace. Pass the dataset id instead — the platform "
                        "resolves its storage."
                    )
                continue
            ref = await self._resolve_single(dataset_id, workspace_id, param)
            resolved[param] = ref.as_tool_input()

        if "datasets" in resolved:
            resolved["datasets"] = await self._resolve_datasets_list(
                resolved["datasets"], workspace_id
            )

        # Legacy *_location params holding a bare id resolve to a bare S3 URI;
        # an unresolvable one raises here too (same contract as above).
        for param in self._location_params(resolved, arguments):
            value = arguments[param]
            ref = await self._resolve_single(value, workspace_id, param)
            resolved[param] = ref.location

        # A raw s3:// *_location is not a reference the catalogue can authorize,
        # so it passes only when it is inside the caller's own workspace.
        for param in self._raw_location_params(arguments):
            if not check_workspace_location(
                arguments[param],
                expected_bucket=self.expected_bucket,
                workspace_id=workspace_id,
                data_prefix=self.data_prefix,
            ):
                raise DataUnavailableError(
                    f"Parameter '{param}' names a storage location outside "
                    "this workspace. Pass a dataset id instead — the platform "
                    "resolves its storage."
                )

        return resolved

    @classmethod
    def extract_parent_ids(cls, arguments: dict) -> list[str]:
        """Extract dataset IDs referenced in arguments, for lineage edges.

        Looks at ``datasets``, ``dataset_id``, ``dataset_ids``, non-S3
        ``*_location`` params, and every single-reference param
        ``_dataset_params`` resolves (``dataset``, ``dataset_*``, ``*_dataset``,
        ``document``, ``document_*``), as a bare id or an ``{"id": ...}`` dict.
        Order-preserving and deduplicated.
        """
        parent_ids: list[str] = []

        datasets_arg = arguments.get("datasets")
        if isinstance(datasets_arg, str):
            parent_ids.append(datasets_arg)
        elif isinstance(datasets_arg, list):
            for item in datasets_arg:
                if isinstance(item, str):
                    parent_ids.append(item)
                elif isinstance(item, dict) and "id" in item:
                    parent_ids.append(item["id"])

        # The same names the resolver treats as object references, so a param
        # that is resolved is also recorded as a lineage parent.
        for param in cls._dataset_params(arguments):
            ref_id = cls._dataset_id_of(arguments[param])
            if ref_id is not None:
                parent_ids.append(ref_id)

        for key, value in arguments.items():
            if (
                key.endswith("_location")
                and isinstance(value, str)
                and not value.startswith("s3://")
            ):
                parent_ids.append(value)

        dataset_id = arguments.get("dataset_id")
        if isinstance(dataset_id, str):
            parent_ids.append(dataset_id)

        dataset_ids_arg = arguments.get("dataset_ids")
        if isinstance(dataset_ids_arg, list):
            parent_ids.extend(i for i in dataset_ids_arg if isinstance(i, str))

        return list(dict.fromkeys(parent_ids))

    @staticmethod
    def _dataset_params(arguments: dict) -> list[str]:
        """Param names holding a single workspace-object reference.

        ``document``/``document_*`` resolve alongside the ``dataset`` family.
        A tool taking a BLOB — roots-text-documents reads PDFs — names its
        parameter for what it accepts, and a name that reads wrong to an agent
        is not a good reason to make it uncallable. Without this the failure is
        badly placed: the gateway's schema flattens the ``$ref`` to a string,
        so a dict is rejected at the gateway, while a bare id passes through
        unresolved and is rejected by the worker's own ``WorkspaceObject``
        validation one hop later, with neither error naming the real cause.
        """
        return [
            k
            for k in arguments
            if (
                k == "dataset"
                or k.startswith("dataset_")
                or k.endswith("_dataset")
                or k == "document"
                or k.startswith("document_")
            )
            and not k.endswith("_location")
            and k != "dataset_id"
            and k != "document_id"
        ]

    @classmethod
    def _names_data(cls, arguments: dict) -> bool:
        """Whether any argument references a dataset or a storage location."""
        if arguments.get("datasets"):
            return True
        if any(arguments[k] is not None for k in cls._dataset_params(arguments)):
            return True
        return any(
            k.endswith("_location") and isinstance(v, str) and v
            for k, v in arguments.items()
        )

    @staticmethod
    def _raw_location_params(arguments: dict) -> list[str]:
        """Legacy ``*_location`` params holding a raw ``s3://`` URI."""
        return [
            k
            for k, v in arguments.items()
            if k.endswith("_location") and isinstance(v, str) and v.startswith("s3://")
        ]

    @staticmethod
    def _location_params(resolved: dict, arguments: dict) -> list[str]:
        """Legacy ``*_location`` params still holding a non-S3 dataset ID."""
        params = []
        for k in resolved:
            if not k.endswith("_location") or resolved[k] != arguments.get(k):
                continue
            value = arguments[k]
            if isinstance(value, str) and not value.startswith("s3://"):
                params.append(k)
        return params

    async def _resolve_single(
        self,
        dataset_id: str,
        workspace_id: str,
        param_name: str,
    ) -> ResolvedDatasetReference:
        """Resolve a single dataset ID to a full reference.

        Fails LOUDLY. The gateway contract is that a bare id becomes a full ref
        — carrying ``location`` — before a roots tool sees it. Leaving the bare
        id in the arguments instead defers the failure to a downstream
        ``read_parquet`` / S3 client / K8s Job, which reports it as an opaque
        FileNotFoundError one service hop away. Raise here, at the boundary that
        knows the cause, naming the id + workspace, and distinguish the two
        failure modes: no such dataset, vs a dataset with no storage location.

        Raises:
            DatasetReferenceNotFoundError: If the id resolves to no dataset in
                the caller's workspace.
            DatasetEmptyError: If the dataset is ``status=empty`` with no
                stored table (it matched no rows and recorded no columns).
            DataUnavailableError: If the dataset has no storage location, or
                its stored location escapes its workspace.
        """
        meta = await self.metadata.get_dataset(workspace_id, dataset_id)
        if not meta:
            logger.warning(
                f"Dataset {dataset_id} not found for {param_name}",
                dataset_id=dataset_id,
                param=param_name,
            )
            raise DatasetReferenceNotFoundError(
                f"Dataset '{dataset_id}' (parameter '{param_name}') was not found "
                f"in workspace '{workspace_id}'. It may have been deleted, or the "
                "id may be wrong. Pass a dataset that exists in this workspace."
            )
        if not meta.location and meta.status == DatasetStatus.EMPTY:
            # Empty by design, not a failed write: the producer matched no rows
            # and recorded no columns, so there is no table to hand over. (A
            # zero-row result WITH a schema is stored as a zero-row table and
            # never reaches this branch.)
            logger.info(
                f"Dataset {dataset_id} is empty with no table for {param_name}",
                dataset_id=dataset_id,
                param=param_name,
            )
            raise DatasetEmptyError(
                f"Dataset '{dataset_id}' (parameter '{param_name}') in workspace "
                f"'{workspace_id}' is empty: the step that produced it matched no "
                "rows and recorded no columns, so there is no table for a tool to "
                "read. This is a normal 'no results' outcome, not a failure; "
                "check the producing step's row count before passing its dataset "
                "on, and treat zero rows as nothing found."
            )
        if not meta.location:
            logger.warning(
                f"Dataset {dataset_id} has no storage location for {param_name}",
                dataset_id=dataset_id,
                param=param_name,
            )
            raise DataUnavailableError(
                f"Dataset '{dataset_id}' (parameter '{param_name}') exists in "
                f"workspace '{workspace_id}' but has no storage location, so it "
                "cannot be read by a tool. It may still be materializing or its "
                "prior write failed; re-create or re-run the step that produces it."
            )
        # The roots worker reads whatever location it is handed, so the stored
        # one is scope-checked here, the last point Xylem sees it.
        try:
            validate_stored_location(
                meta,
                expected_bucket=self.expected_bucket,
                data_prefix=self.data_prefix,
            )
        except ObjectLocationDeniedException as e:
            logger.warning(
                f"Dataset {dataset_id} has a stored location outside its workspace",
                dataset_id=dataset_id,
                param=param_name,
            )
            raise DataUnavailableError(
                f"Dataset '{dataset_id}' (parameter '{param_name}') cannot be read: {e}"
            ) from e

        ref = ResolvedDatasetReference.from_meta(meta, workspace_id)
        logger.debug(
            f"Resolved {param_name}: {dataset_id} -> {meta.location}",
            dataset_id=dataset_id,
            table_name=ref.table_name,
        )
        return ref

    async def _resolve_datasets_list(
        self,
        datasets_arg: object,
        workspace_id: str,
    ) -> list:
        """Resolve the ``datasets`` list param.

        Every element is resolved through the catalogue.

        Raises:
            DatasetReferenceNotFoundError: If any element names an id with no
                record in the caller's workspace. Running on the rest would
                hand back a result computed from a subset of the inputs.
            DataUnavailableError: If no element of a non-empty request resolves.
        """
        if not datasets_arg:
            return datasets_arg
        if isinstance(datasets_arg, str):
            dataset_refs = [datasets_arg]
        elif isinstance(datasets_arg, list):
            dataset_refs = datasets_arg
        else:
            return datasets_arg

        # No "already resolved, skip the lookup" shortcut: every element goes
        # through the catalogue so a caller-supplied location can never be
        # honoured. Re-resolving an id the caller already hydrated is cheap and
        # is what makes the location trustworthy.
        resolved_datasets: list = []
        missing: list[str] = []
        not_found: DatasetReferenceNotFoundError | None = None
        last_error: DataUnavailableError | None = None
        for ref in dataset_refs:
            dataset_id = self._dataset_id_of(ref)
            if not dataset_id:
                if self._carries_storage(ref):
                    raise DataUnavailableError(
                        "A 'datasets' element supplied a location without an id, "
                        "so it cannot be authorized against this workspace. Pass "
                        "dataset ids — the platform resolves their storage."
                    )
                logger.warning(f"Invalid dataset reference: {ref}")
                continue
            # A found element that cannot be read (no storage location yet, say)
            # is skipped, and the call fails below only if NOTHING resolved; the
            # last such error is kept so a total failure reports its real cause.
            # An id that is not found is different: it is collected and refuses
            # the whole call, since the caller cannot tell from the result that
            # one of its inputs was left out.
            try:
                resolved = await self._resolve_single(
                    dataset_id, workspace_id, "datasets"
                )
            except DatasetReferenceNotFoundError as e:
                missing.append(dataset_id)
                not_found = e
                continue
            except DataUnavailableError as e:
                last_error = e
                continue
            resolved_datasets.append(resolved.as_tool_input())

        if not_found is not None and len(missing) == 1:
            raise not_found
        if missing:
            ids = ", ".join(f"'{m}'" for m in missing)
            raise DatasetReferenceNotFoundError(
                f"Datasets {ids} (parameter 'datasets') were not found in "
                f"workspace '{workspace_id}'. They may have been deleted, or the "
                "ids may be wrong. Pass only datasets that exist in this workspace."
            )

        if not resolved_datasets:
            # A single unresolved element: surface its specific cause. Multiple:
            # the aggregate names them all.
            if last_error is not None and len(dataset_refs) == 1:
                raise last_error
            raise DataUnavailableError(self._unresolved_message(dataset_refs))

        return resolved_datasets

    @classmethod
    def _dataset_id_of(cls, ref: object) -> str | None:
        """The catalogue ID a reference must be resolved against.

        A bare string is the ID; a dict yields its ``id``/``dataset_id``. Any
        ``location`` or ``table_name`` the caller supplied is deliberately
        IGNORED — storage is read from the catalogue, never from the request.
        Returns None for a shape carrying no usable ID.
        """
        if isinstance(ref, str):
            return ref or None
        if not isinstance(ref, dict):
            return None
        dataset_id = ref.get("id") or ref.get("dataset_id")
        return dataset_id if isinstance(dataset_id, str) and dataset_id else None

    @staticmethod
    def _carries_storage(ref: object) -> bool:
        """Whether a ref names its own storage, which only the catalogue may."""
        return isinstance(ref, dict) and any(k in ref for k in _STORAGE_KEYS)

    @staticmethod
    def _unresolved_message(dataset_refs: list) -> str:
        missing = [
            ref.get("id", ref.get("dataset_id", str(ref)))
            if isinstance(ref, dict)
            else str(ref)
            for ref in dataset_refs
        ]
        return (
            f"No datasets could be resolved. Requested datasets "
            f"({', '.join(missing)}) are either not found or have no data "
            "(empty query results from source). Consider using different "
            "data sources or adjusting query parameters."
        )


__all__ = ["DatasetReferenceResolver"]
