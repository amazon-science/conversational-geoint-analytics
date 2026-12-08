"""Citation resolution use case.

The agent cites a block id, never coordinates. Page and bounding box are read
from the rows of a dataset a document text-extraction tool itself produced
(``AnalyzeDocument`` or ``GetDocumentAnalysis``), never from a dataset the agent
or a user wrote. The
dataset the agent names may be that extraction or a subset derived from it, so
the lineage is walked to the extraction(s) behind it and the geometry comes from
there: a derived subset can rewrite its own ``bbox_*`` columns, but it cannot
change what the extraction recorded. A citation can therefore only point at a
region that was actually extracted from a document in a workspace the caller may
open.

What this trusts: the provenance a registered tool server declares. Any
``WorkspaceObject`` a gateway-routed tool returns is registered with the
``transformation`` and ``parent_ids`` it declares, and declared parents win over
the ones Xylem would infer from the call's arguments. So a server could mint a
dataset tagged as an extraction with whatever parents it names, not only the
extraction tools. That is acceptable because registering a server
(``POST /servers``) requires platform admin: provenance is trusted because only
platform-admin-registered servers can declare it. If server registration is ever
opened to anyone else, this check stops being sufficient and needs its own anchor
(for example an allowlist of the servers whose output counts as an extraction).
The agent and users cannot set either field: neither ``SaveDataset`` nor
``/object/register`` accepts them.
"""

import asyncio

from fangorn.heartwood.enums import DatasetStatus
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    CHUNK_COLUMNS,
    CHUNK_DOCUMENT_ID_COLUMN,
    CHUNK_IDENTITY_COLUMN,
    CHUNK_REQUIRED_COLUMNS,
    TEXT_EXTRACTION_TRANSFORMATION,
    CitationResolution,
    RejectedCitation,
    ResolvedCitation,
)
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.exceptions import (
    CitationResolutionError,
    DatasetColumnsMissingException,
    ObjectLocationDeniedException,
)
from fangorn.xylem.domain.models import (
    CitationLimits,
    ExtractionTrace,
    WorkspaceObjectMeta,
)
from fangorn.xylem.domain.services import (
    ObjectCatalogueService,
    citation_for_block,
)


async def resolve_citations(
    datastore: ObjectCatalogueService,
    request_context: RequestContext,
    dataset_id: str,
    block_ids: list[str],
    *,
    limits: CitationLimits,
) -> CitationResolution:
    """Validate block ids against a document extraction and read their geometry.

    Args:
        datastore: Catalogue service used for access-checked metadata lookups
            and the DuckDB read
        request_context: Authenticated request context (workspace scoping)
        dataset_id: The chunk dataset the block ids were taken from, either the
            extraction itself or a dataset derived from it
        block_ids: Block ids the agent wants to cite
        limits: The deployment's caps on block ids, text length and lineage walk

    Returns:
        Resolved citations in request order, each naming the extraction dataset
        that holds the block, plus a reason for each id that could not be cited.

    Raises:
        CitationResolutionError: If the request itself is invalid, or the dataset
            is missing, unreadable, or neither a document extraction nor derived
            from one.
    """
    ids = list(dict.fromkeys(block_ids))
    if not ids:
        raise CitationResolutionError(
            "'block_ids' is empty — nothing to cite.", ErrorCode.VALIDATION_ERROR
        )
    if len(ids) > limits.max_citations_per_call:
        raise CitationResolutionError(
            f"Too many block ids ({len(ids)}); cite at most "
            f"{limits.max_citations_per_call} per call.",
            ErrorCode.VALIDATION_ERROR,
        )

    workspace_id = request_context.workspace_id
    try:
        meta = await datastore.get_meta_hydrated(workspace_id, dataset_id)
    except Exception as e:
        logger.warning(f"ResolveCitations lookup failed for {dataset_id}: {e}")
        raise CitationResolutionError(
            f"Failed to verify dataset '{dataset_id}': {e}",
            _code_of(e, ErrorCode.INVOCATION_ERROR),
        ) from e

    # Same answer for "absent" and "in another workspace", so a forged dataset
    # id learns nothing about other workspaces.
    if meta is None:
        raise CitationResolutionError(
            f"Dataset '{dataset_id}' was not found in the workspace. Pass the "
            "chunk dataset the block ids came from (find it with SearchDatasets).",
            ErrorCode.DATASET_NOT_FOUND,
        )

    trace = await _trace_to_extraction(datastore, workspace_id, meta, limits)
    roots = trace.roots
    if not roots:
        raise _no_extraction_error(dataset_id, trace, limits)

    pending = list(ids)
    found: dict[str, tuple[str, dict]] = {}
    for root in roots:
        if not pending:
            break
        for block_id, row in (await _read_blocks(datastore, root, pending)).items():
            found[block_id] = (root.id, row)
        pending = [b for b in pending if b not in found]

    titles = await _document_titles(
        datastore,
        workspace_id,
        {
            row[CHUNK_DOCUMENT_ID_COLUMN]
            for _, row in found.values()
            if row.get(CHUNK_DOCUMENT_ID_COLUMN)
        },
    )

    resolution = CitationResolution()
    for block_id in ids:
        if block_id not in found:
            resolution.rejected.append(
                RejectedCitation(
                    block_id=block_id,
                    reason=f"no block with this id in the document extraction "
                    f"behind dataset '{dataset_id}'. Cite only block_id values "
                    "returned by a query over it.",
                )
            )
            continue
        root_id, row = found[block_id]
        outcome = citation_for_block(
            root_id, row, titles, max_text_chars=limits.max_citation_text_chars
        )
        if isinstance(outcome, ResolvedCitation):
            resolution.citations.append(outcome)
        else:
            resolution.rejected.append(
                RejectedCitation(block_id=block_id, reason=outcome)
            )
    return resolution


def _code_of(cause: Exception, fallback: ErrorCode) -> ErrorCode:
    """The structured code a Fangorn exception carries, else ``fallback``."""
    return getattr(cause, "error_code", None) or fallback


def _no_extraction_error(
    dataset_id: str, trace: ExtractionTrace, limits: CitationLimits
) -> CitationResolutionError:
    """Say why no extraction was found, so the agent knows what to try next."""
    if trace.truncated:
        return CitationResolutionError(
            f"Dataset '{dataset_id}' could not be traced to a document extraction "
            f"within {limits.max_lineage_depth} derivation steps (or "
            f"{limits.max_lineage_nodes} datasets). It may be derived from one "
            "through too many steps: cite from the extraction itself, or from a "
            "dataset queried directly from it.",
            ErrorCode.VALIDATION_ERROR,
        )
    if trace.unreadable:
        return CitationResolutionError(
            f"Dataset '{dataset_id}' is derived from datasets that could not be "
            "read here (deleted, or in a workspace you cannot read), so it could "
            "not be traced to a document extraction. Cite from the extraction "
            "itself.",
            ErrorCode.DATA_UNAVAILABLE,
        )
    return CitationResolutionError(
        f"Dataset '{dataset_id}' is not a document extraction and is not "
        "derived from one, so its rows cannot be cited. Cite blocks from a "
        "text-extraction dataset, or a dataset queried from one.",
        ErrorCode.VALIDATION_ERROR,
    )


async def _trace_to_extraction(
    datastore: ObjectCatalogueService,
    workspace_id: str,
    meta: WorkspaceObjectMeta,
    limits: CitationLimits,
) -> ExtractionTrace:
    """Find the document extractions that ``meta`` is, or was derived from.

    Follows ``parent_dataset_ids`` breadth-first and stops descending at an
    extraction (its parent is the source document). A cycle, a depth beyond
    ``max_lineage_depth`` and an ancestry wider than ``max_lineage_nodes`` are
    cut, so this always terminates; the trace records that it was cut, and that
    a parent could not be read, so an empty result is not mistaken for "there is
    no extraction".
    """
    trace = ExtractionTrace()
    seen = {meta.id}
    frontier = [meta]
    for depth in range(limits.max_lineage_depth + 1):
        parents: list[str] = []
        for node in frontier:
            if node.transformation == TEXT_EXTRACTION_TRANSFORMATION:
                trace.roots.append(node)
                continue
            parents.extend(p for p in node.parent_dataset_ids if p not in seen)
        parents = list(dict.fromkeys(parents))
        if not parents:
            break
        if depth == limits.max_lineage_depth:
            trace.truncated = True
            break
        room = max(limits.max_lineage_nodes - len(seen), 0)
        if len(parents) > room:
            trace.truncated = True
            parents = parents[:room]
        if not parents:
            break
        seen.update(parents)
        try:
            found = await asyncio.gather(
                *(datastore.get_meta(workspace_id, parent) for parent in parents)
            )
        except Exception as e:
            # A failed lookup is not "this parent is gone": only a clean None
            # means that. Anything else is a real error to surface.
            logger.warning(f"Citation lineage lookup failed for {meta.id}: {e}")
            raise CitationResolutionError(
                f"Failed to trace dataset '{meta.id}' to a document extraction: {e}",
                _code_of(e, ErrorCode.INVOCATION_ERROR),
            ) from e
        frontier = []
        for parent_meta in found:
            if parent_meta is None:
                trace.unreadable = True
            else:
                frontier.append(parent_meta)
    return trace


async def _read_blocks(
    datastore: ObjectCatalogueService,
    root: WorkspaceObjectMeta,
    block_ids: list[str],
) -> dict[str, dict]:
    """Read the requested blocks' rows from one extraction dataset."""
    if root.status != DatasetStatus.COMPLETE or not (root.location or "").strip():
        raise CitationResolutionError(
            f"Dataset '{root.id}' has no readable data yet "
            f"(status: {root.status.value}).",
            ErrorCode.DATA_UNAVAILABLE,
        )
    try:
        rows = await datastore.read_rows_by_key(
            root,
            key_column=CHUNK_IDENTITY_COLUMN,
            keys=block_ids,
            columns=list(CHUNK_COLUMNS),
            required=CHUNK_REQUIRED_COLUMNS,
        )
    except ObjectLocationDeniedException as e:
        logger.warning(f"Refused citation read for {root.id}: {e}")
        raise CitationResolutionError(
            f"Dataset '{root.id}' cannot be read: {e}",
            _code_of(e, ErrorCode.WORKSPACE_ACCESS_DENIED),
        ) from e
    except DatasetColumnsMissingException as e:
        raise CitationResolutionError(
            f"Extraction dataset '{root.id}' is missing columns {e.missing}, so "
            "its blocks cannot be cited.",
            _code_of(e, ErrorCode.SCHEMA_MISMATCH),
        ) from e
    except Exception as e:
        logger.error(f"ResolveCitations read failed for {root.id}: {e}")
        raise CitationResolutionError(
            f"Failed to read blocks from dataset '{root.id}': {e}",
            _code_of(e, ErrorCode.QUERY_ERROR),
        ) from e
    return {row[CHUNK_IDENTITY_COLUMN]: row for row in rows}


async def _document_titles(
    datastore: ObjectCatalogueService,
    workspace_id: str,
    document_ids: set[str],
) -> dict[str, str | None]:
    """Look up source-document titles; a missing document maps to ``None``.

    A deleted or unreadable source (the lookup answered ``None``) does not
    invalidate the citation — the extracted text is still the evidence — so the
    UI can show it as unavailable. A lookup that *fails* is a real error and is
    raised, not folded into "unavailable".

    Raises:
        CitationResolutionError: If a title lookup fails.
    """

    async def title_of(document_id: str) -> str | None:
        try:
            meta = await datastore.get_meta(workspace_id, document_id)
        except Exception as e:
            logger.warning(f"Citation title lookup failed for {document_id}: {e}")
            raise CitationResolutionError(
                f"Failed to look up source document '{document_id}': {e}",
                _code_of(e, ErrorCode.INVOCATION_ERROR),
            ) from e
        return (meta.title or None) if meta else None

    ordered = sorted(document_ids)
    return dict(zip(ordered, await asyncio.gather(*(title_of(d) for d in ordered))))
