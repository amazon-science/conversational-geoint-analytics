"""Xylem domain exceptions.

All xylem-specific exceptions extending heartwood base exceptions.
"""

from fangorn.heartwood.exceptions import ErrorCode, FangornError, NotFoundError


class ObjectNotFoundException(NotFoundError):
    """Object not found in xylem storage."""

    def __init__(self, message: str = "Object not found", details: dict | None = None):
        super().__init__(message, details, error_code=ErrorCode.DATASET_NOT_FOUND)


class ObjectExpiredException(FangornError):
    """Object has expired and is no longer available."""

    def __init__(
        self, message: str = "Object has expired", details: dict | None = None
    ):
        super().__init__(message, details, error_code=ErrorCode.DATA_UNAVAILABLE)


class ObjectNotDownloadableException(FangornError):
    """Object's storage layout has no single file to hand a client.

    Distinct from "not found": the bytes exist, but they are spread over a tree
    of files (an Iceberg table's manifests plus data files), so there is nothing
    one URL can address.
    """

    def __init__(
        self,
        message: str = "Object has no direct download",
        details: dict | None = None,
    ):
        super().__init__(message, details, error_code=ErrorCode.DATA_UNAVAILABLE)


class ObjectLocationDeniedException(FangornError):
    """Object's stored location escapes its workspace namespace.

    Raised at read time as defense-in-depth against malformed or tampered
    metadata — not as the access decision, which the caller already made.
    """

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message, details, error_code=ErrorCode.WORKSPACE_ACCESS_DENIED)


class ResultRegistrationError(FangornError):
    """A tool produced a dataset but the catalogue refused or lost its record.

    The dataset's bytes exist, but with no catalogue entry nothing downstream can
    resolve its id, so the result must not be handed on as a usable handle.

    ``error_code`` is ``SERVICE_UNAVAILABLE`` (retry can succeed) when the
    catalogue write failed, and ``INVOCATION_ERROR`` when the worker's payload
    was itself malformed (retrying reproduces it).
    """

    def __init__(
        self,
        dataset_id: str | None,
        cause: str,
        error_code: ErrorCode = ErrorCode.SERVICE_UNAVAILABLE,
    ):
        message = (
            f"Could not register dataset {dataset_id or '(unknown id)'} in the "
            f"catalogue: {cause}"
        )
        super().__init__(
            message,
            {"dataset_id": dataset_id},
            error_code=error_code,
        )


class ObjectOverwriteDeniedException(FangornError):
    """A tool output named an existing object the caller may not write.

    Registering an output is an upsert on ``(workspace_id, id)``, so an output
    whose id is already catalogued replaces that row. Doing so needs the same
    write grant as any other update to it.
    """

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message, details, error_code=ErrorCode.PERMISSION_DENIED)


class DatasetColumnsMissingException(FangornError):
    """A dataset lacks columns a read depends on.

    The data exists and is readable; it just is not the shape the caller needs.
    ``missing`` names the absent columns.
    """

    def __init__(self, dataset_id: str, missing: list[str]):
        self.dataset_id = dataset_id
        self.missing = sorted(missing)
        super().__init__(
            f"Dataset '{dataset_id}' is missing columns {self.missing}",
            {"dataset_id": dataset_id, "missing": self.missing},
            error_code=ErrorCode.SCHEMA_MISMATCH,
        )


class CitationResolutionError(FangornError):
    """A citation request as a whole cannot be resolved (not one block id).

    The message is agent-facing: it names what is wrong and the fix.
    ``error_code`` is required: it is the structured classification the tool
    raises with, so Entmoot and the UI can tell invalid input, not-found,
    unavailable data and access denial apart without parsing the message. It is
    taken from the cause where there is one.
    """

    def __init__(self, message: str, error_code: ErrorCode):
        super().__init__(message, error_code=error_code)


class ObjectNotPendingException(FangornError):
    """A lifecycle transition was asked for on an object that had moved on.

    Raised under the row lock, so the caller learns it lost a race rather than
    overwriting whoever won it: the object was completed, failed or expired
    between the caller's read and its write.
    """

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message, details, error_code=ErrorCode.VALIDATION_ERROR)


class UploadNotCompletableException(FangornError):
    """The id names an object that is not a pending upload.

    Either it was never a user upload, it has already left PENDING — been
    completed or expired — or it is past its completion deadline. Refused
    without touching the row: completion is a one-way transition, and applying
    it to any other object would overwrite that object's metadata.
    """

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message, details, error_code=ErrorCode.VALIDATION_ERROR)


class UploadNotReceivedException(FangornError):
    """A pending upload's bytes are not in storage yet.

    Distinct from ``UploadNotCompletableException``: the upload is still valid
    and completable, the client just has not PUT the file (or the PUT has not
    landed). The row stays PENDING, so the caller can upload and retry.
    """

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message, details, error_code=ErrorCode.DATA_UNAVAILABLE)


class ReferenceError(Exception):
    """Base class for reference system errors."""

    pass


class InvalidAccessorError(ReferenceError):
    """Invalid accessor for dataset type."""

    pass


class InvalidFormatError(ReferenceError):
    """Invalid format for accessor."""

    pass


class ReferenceParseError(ReferenceError):
    """Error parsing reference string."""

    pass


class LineageBusyError(FangornError):
    """Every lineage-traversal slot is taken; the caller should retry shortly.

    Traversals share the xylem pool with the gateway registry and the metadata
    store, and a deep one can hold a connection for its whole command timeout.
    The store caps how many run at once so they cannot take every connection,
    and refuses rather than queues once a short wait for a slot runs out.
    """

    def __init__(
        self,
        message: str = "Too many lineage traversals in progress",
        details: dict | None = None,
    ):
        super().__init__(message, details, error_code=ErrorCode.SERVICE_UNAVAILABLE)


class RegistryError(FangornError):
    """Base exception for registry errors."""

    pass


class ServerNotFoundError(RegistryError):
    """Server not found in registry."""

    def __init__(self, server_id: str):
        self.server_id = server_id
        super().__init__(
            f"Server not found: {server_id}",
            details={"server_id": server_id},
            error_code=ErrorCode.SERVER_NOT_FOUND,
        )


class ServerUnreachableError(RegistryError):
    """Cannot connect to MCP server."""

    def __init__(self, server_id: str, reason: str | None = None):
        self.server_id = server_id
        self.reason = reason
        message = f"Server unreachable: {server_id}"
        if reason:
            message += f" - {reason}"
        super().__init__(
            message,
            details={"server_id": server_id, "reason": reason},
            error_code=ErrorCode.SERVER_UNREACHABLE,
        )


class ToolNotFoundError(RegistryError):
    """Tool not found in registry."""

    def __init__(self, tool_name: str, server_id: str | None = None):
        self.tool_name = tool_name
        self.server_id = server_id
        if server_id:
            message = f"Tool not found: {tool_name} on server {server_id}"
        else:
            message = f"Tool not found: {tool_name}"
        super().__init__(
            message,
            details={"tool_name": tool_name, "server_id": server_id},
            error_code=ErrorCode.TOOL_NOT_FOUND,
        )


class InvocationError(RegistryError):
    """Error invoking tool on target server."""

    def __init__(self, tool_name: str, server_id: str, reason: str | None = None):
        self.tool_name = tool_name
        self.server_id = server_id
        self.reason = reason
        message = f"Failed to invoke tool {tool_name} on server {server_id}"
        if reason:
            message += f": {reason}"
        super().__init__(
            message,
            details={"tool_name": tool_name, "server_id": server_id, "reason": reason},
            error_code=ErrorCode.INVOCATION_ERROR,
        )


class DataUnavailableError(RegistryError):
    """Data is unavailable or cannot be accessed."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        error_code: ErrorCode = ErrorCode.DATA_UNAVAILABLE,
    ):
        super().__init__(message, details, error_code=error_code)


class DatasetEmptyError(DataUnavailableError):
    """A tool argument names a dataset that matched no rows and has no table.

    A zero-row result with a known column schema is stored as a zero-row table
    and resolves like any other. This is the case with nothing to store: the
    producer found no rows and learned no columns, so there is no table for a
    tool to read. It is a normal outcome, not a failed write.
    """

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message, details, error_code=ErrorCode.DATASET_EMPTY)


class DatasetReferenceNotFoundError(DataUnavailableError):
    """A tool argument names a dataset id with no record in the caller's workspace.

    Another workspace's id is indistinguishable from a wrong or deleted one, so
    the refusal names only the caller's workspace.
    """
