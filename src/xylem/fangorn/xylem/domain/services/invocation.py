"""Tool invocation service.

Routes tool calls to MCP servers and composes ObjectCatalogueService
for the atomicity contract: resolve inputs → invoke → persist result.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

import jsonschema

from fangorn.heartwood.enums import ContentLabels
from fangorn.heartwood.exceptions import (
    ConfigurationError,
    ErrorCode,
    ToolTimeoutError,
    WorkspaceAccessDeniedError,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    INGEST_CURSOR_ARG,
    IngestCursor,
    InvalidCursorError,
    ToolCallMeta,
    ToolContent,
    ToolInvocationResult,
    ToolProgressEvent,
)
from fangorn.heartwood.models.delegation import WRITE_OUTPUT_ACTION
from fangorn.heartwood.utils import decode_qualified_name
from fangorn.heartwood.utils.constants import INTROSPECTION_SERVER_ID
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.exceptions import (
    InvocationError,
    ObjectOverwriteDeniedException,
    ResultRegistrationError,
    ServerNotFoundError,
    ServerUnreachableError,
    ToolNotFoundError,
)
from fangorn.xylem.domain.models import ToolResultPersistence
from fangorn.xylem.domain.models.lineage import INVOCATION_COMPLETE, INVOCATION_FAILED
from fangorn.xylem.domain.services.dataset_resolver import DatasetReferenceResolver
from fangorn.xylem.domain.services.result_persister import ToolResultPersister

if TYPE_CHECKING:
    from mcp import types
    from mcp.types import ContentBlock

    from fangorn.heartwood.models import ServerRegistration, ToolDefinition
    from fangorn.xylem.domain.interfaces import (
        DatasetGrantCheck,
        OverwriteCheck,
        ProgressCallback,
        ToolConnector,
    )
    from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService
    from fangorn.xylem.domain.services.lineage import LineageService
    from fangorn.xylem.domain.services.registry import RegistryService


# FastMCP reports an exception a tool raised as "Error executing tool <name>:
# <str(e)>", and heartwood's raise_tool_error makes str(e) a JSON object.
_FASTMCP_TOOL_ERROR = re.compile(r"Error executing tool [\w.-]+: ", re.ASCII)


def _structured_tool_error(text: str) -> tuple[str | None, str | None]:
    """The error code and message a failed tool raised, or ``(None, None)``.

    Args:
        text: The first content block of the failed result.

    Returns:
        ``(error_code, message)`` from the JSON object heartwood's
        ``raise_tool_error`` raises, with or without FastMCP's prefix. The
        message is None when the object has none.
    """
    if match := _FASTMCP_TOOL_ERROR.match(text):
        text = text[match.end() :]
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None, None
    if not isinstance(data, dict) or "error_code" not in data:
        return None, None
    return data["error_code"], data.get("message")


def _parse_inline_rows(content: ContentBlock) -> tuple[list[dict] | None, str | None]:
    """Parse a DATA block's rows.

    The wire contract is a JSON array of objects — consumers build a DataFrame
    straight from it, so a scalar or a bare string is dropped rather than handed
    on to become a frame of a shape no caller expects.

    Returns:
        ``(rows, problem)``. ``problem`` is a message for the caller to log with
        the invocation's identifying fields, which are not in scope here.
    """
    text = getattr(content, "text", None)
    if not text:
        return None, None
    try:
        records = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None, "Dropping unparseable DATA block from tool result"
    if not isinstance(records, list) or not all(
        isinstance(row, dict) for row in records
    ):
        return None, "Dropping DATA block that is not a list of records"
    return records, None


def _split_inline_data(
    content: list[ContentBlock],
) -> tuple[list[ToolContent], list[dict] | None, str | None]:
    """Separate what the model may see from the rows only the SDK gets.

    Every DATA block is dropped from the model-facing items whatever its payload
    turns out to be — that half is what contains the rows, so it cannot depend on
    the payload parsing, nor on the catalogue write that happens later. Only the
    first block contributes rows, so a trailing malformed one cannot discard rows
    already read.

    Returns:
        ``(items, rows, problem)``, where ``problem`` is a message for the caller
        to log with the invocation's identifying fields.
    """
    items: list[ToolContent] = []
    rows: list[dict] | None = None
    problem: str | None = None
    seen_data_block = False

    for c in content:
        if ContentLabels.of(c) is ContentLabels.DATA:
            if not seen_data_block:
                seen_data_block = True
                rows, problem = _parse_inline_rows(c)
            continue
        try:
            items.append(ToolContent.from_mcp_content(c.model_dump()))
        except Exception as e:
            logger.warning(f"Failed to convert MCP content: {e}")
            items.append(ToolContent.from_text(str(c)))

    return items, rows, problem


class InvocationService:
    """Tool invocation with atomicity guarantee.

    Orchestrates the contract:
    resolver.resolve_arguments() → MCP invoke → persister.persist()

    This ensures that a tool call returning means data is persisted
    and queryable — the atomic+consistent interface for entmoot.
    """

    def __init__(
        self,
        registry_service: "RegistryService",
        connector: "ToolConnector",
        catalogue: "ObjectCatalogueService",
        resolver: "DatasetReferenceResolver | None" = None,
        persister: "ToolResultPersister | None" = None,
        max_preview_chars: int | None = None,
        dataset_grant_check: DatasetGrantCheck | None = None,
    ):
        """Initialize the invocation service.

        Args:
            registry_service: For server lookup and health updates
            connector: MCP connector for server communication
            catalogue: Object catalogue for resolution and persistence
            resolver: Resolves dataset refs in arguments. Defaults to one
                built from the catalogue's metadata store; pass to inject.
            persister: Persists tool results to the catalogue. Defaults to
                one built from the catalogue; pass to inject.
            max_preview_chars: Backstop cap on a PREVIEW block kept with a
                receipt, forwarded to the default persister. Omit to use the
                persister's own default.
            dataset_grant_check: Checks a caller's grant on a dataset. Without
                it, no tool output may replace an existing object.
        """
        self.registry_service = registry_service
        self.connector = connector
        self.catalogue = catalogue
        if catalogue is not None:
            resolver = resolver or DatasetReferenceResolver(
                catalogue.metadata,
                expected_bucket=catalogue.handler.bucket,
                data_prefix=catalogue.handler.prefix,
            )
            if persister is None:
                persister_kwargs = (
                    {"max_preview_chars": max_preview_chars}
                    if max_preview_chars is not None
                    else {}
                )
                persister = ToolResultPersister(catalogue, **persister_kwargs)
        self.resolver = resolver
        self.persister = persister
        self.dataset_grant_check = dataset_grant_check
        self.lineage: LineageService | None = None

    async def _resolve_tool_for_invocation(
        self,
        qualified_name: str,
        context: RequestContext,
    ) -> tuple["ServerRegistration", "ToolDefinition", str, str]:
        """Decode qualified_name, fetch server + tool, enforce workspace guard."""
        try:
            server_id, tool_name = decode_qualified_name(qualified_name)
        except ValueError:
            raise ToolNotFoundError(qualified_name)

        registration = await self.registry_service.registry.get_server(server_id)
        if not registration:
            raise ServerNotFoundError(server_id)

        tools = await self.registry_service.registry.list_tools(server_id=server_id)
        tool = next((t for t in tools if t.name == tool_name), None)
        if not tool:
            # The cached catalogue is a snapshot taken at registration time, so a
            # server that hot-reloads with NEW tools (or whose introspection
            # raced its full tool set) 404s a valid call and the caller thrashes
            # retrying. Re-introspect this one server once before giving up — the
            # server, not our snapshot, is the authority on what it exposes.
            logger.info(
                f"Tool {qualified_name} not in cached catalogue — "
                "re-introspecting server before failing",
                server_id=server_id,
                tool_name=tool_name,
            )
            try:
                tools = await self.registry_service.refresh_server(server_id, context)
            except Exception as e:
                logger.warning(
                    f"Re-introspection of {server_id} failed: {e}",
                    server_id=server_id,
                )
                raise ToolNotFoundError(tool_name, server_id) from e
            tool = next((t for t in tools if t.name == tool_name), None)
            if not tool:
                raise ToolNotFoundError(tool_name, server_id)

        if tool.workspace_id is not None and tool.workspace_id != context.workspace_id:
            logger.warning(
                f"Workspace-scoped tool {qualified_name} invoked by "
                f"ws={context.workspace_id} but scoped to "
                f"ws={tool.workspace_id}",
                server_id=server_id,
                tool_name=tool_name,
                caller_workspace_id=context.workspace_id,
                tool_workspace_id=tool.workspace_id,
            )
            raise WorkspaceAccessDeniedError(
                f"Tool {qualified_name} is scoped to a different workspace"
            )

        return registration, tool, server_id, tool_name

    async def invoke_tool(
        self,
        qualified_name: str,
        arguments: dict,
        context: RequestContext,
        tool_call_meta: ToolCallMeta | None = None,
    ) -> ToolInvocationResult:
        """Invoke a tool and persist results atomically.

        The atomicity contract:
        0. _refuse_taken_output_id() — a taken ``tool_call_id`` the caller can't
           write is refused here: never dispatched, never recorded in lineage;
           _refuse_unwritable_continuation() does the same for a ``cursor``
           naming a dataset the caller can't append to
        1. resolver.resolve_arguments() — resolve dataset refs
        2. connector.invoke_tool() — call the MCP server
        3. persister.persist() — persist result
        4. lineage.record() — record the call, persisted or not
        """
        (
            registration,
            _tool,
            server_id,
            tool_name,
        ) = await self._resolve_tool_for_invocation(qualified_name, context)

        refusal = await self._refuse_taken_output_id(
            server_id, tool_name, context, tool_call_meta
        ) or await self._refuse_unwritable_continuation(
            server_id, tool_name, arguments, context
        )
        if refusal:
            return refusal

        logger.info(
            f"Invoking tool {tool_name} on server {server_id}",
            server_id=server_id,
            tool_name=tool_name,
            workspace_id=context.workspace_id,
        )

        resolved_arguments = (
            await self.resolver.resolve_arguments(arguments, context.workspace_id)
            if self.resolver
            else arguments
        )

        parent_dataset_ids = (
            self.resolver.extract_parent_ids(arguments) if self.resolver else []
        )

        progress_callback = self._create_progress_callback(
            workspace_id=context.workspace_id,
            dataset_id=(tool_call_meta.tool_call_id if tool_call_meta else None),
        )

        try:
            result = await self.connector.invoke_tool(
                registration=registration,
                tool_name=tool_name,
                arguments=resolved_arguments,
                context=context,
                tool_call_meta=tool_call_meta,
                progress_callback=progress_callback,
            )
            await self._mark_server_healthy(registration)
        except ServerUnreachableError as e:
            await self._degrade_server_health(registration, e)
            raise
        except (ToolTimeoutError, ConfigurationError, InvocationError):
            # The server was reached (or the request never left): not a
            # health signal, and the cause is already named.
            raise
        except Exception as e:
            raise InvocationError(tool_name, server_id, str(e)) from e

        return await self._finalize_invocation(
            result=result,
            tool=_tool,
            server_id=server_id,
            tool_name=tool_name,
            context=context,
            arguments=arguments,
            parent_dataset_ids=parent_dataset_ids,
            tool_call_meta=tool_call_meta,
        )

    async def _mark_server_healthy(self, registration: "ServerRegistration") -> None:
        """Reset a server's health after a reachable call."""
        registration.mark_reachable()
        await self.registry_service.registry.put_server(registration)

    async def _degrade_server_health(
        self, registration: "ServerRegistration", error: Exception
    ) -> None:
        """Count a failure to reach a server: DEGRADED, then UNREACHABLE at threshold.

        Mirrors refresh and heartbeat. Without this a dead server stays in
        rotation for every caller.
        """
        registration.mark_failed(error, self.registry_service.failure_threshold)
        await self.registry_service.registry.put_server(registration)

    async def _finalize_invocation(
        self,
        *,
        result: "types.CallToolResult",
        tool: "ToolDefinition",
        server_id: str,
        tool_name: str,
        context: RequestContext,
        arguments: dict,
        parent_dataset_ids: list[str],
        tool_call_meta: ToolCallMeta | None,
    ) -> ToolInvocationResult:
        """Turn a raw MCP result into the platform's result, with its side effects.

        Content conversion, error extraction, schema validation, persistence and
        lineage all belong to any tool call, so both entry points share this one
        body — the streaming path was a copy that had silently lost four of these
        rules.
        """
        error_message: str | None = None
        error_code: str | None = None
        error_traceback: str | None = None

        # Threaded for the block conversion, not the row parse: json.loads holds
        # the GIL in CPython's C scanner, so a multi-MB block still blocks this
        # loop, and nothing here bounds that block's size.
        content_items, inline_rows, problem = await asyncio.to_thread(
            _split_inline_data, result.content or []
        )
        self._log_inline_data(
            inline_rows,
            problem,
            server_id=server_id,
            tool_name=tool_name,
            workspace_id=context.workspace_id,
            tool_call_meta=tool_call_meta,
        )

        if result.isError and content_items:
            error_message = content_items[0].get_text()
            error_text = error_message or ""
            if "Traceback" in error_text or "Error:" in error_text:
                error_traceback = error_text

            error_code, structured_message = _structured_tool_error(error_text)
            if structured_message is not None:
                error_message = structured_message

        response = ToolInvocationResult(
            content=content_items,
            is_error=result.isError or False,
            error_message=error_message,
            error_code=error_code,
            error_traceback=error_traceback,
            datastore_ref=None,
            persisted=False,
            data=inline_rows,
        )

        if not response.is_error and tool.output_schema:
            self._validate_output_schema(
                response, tool.output_schema, server_id, tool_name
            )

        # xylem-workspace hosts Xylem's built-in tools; their output is never
        # persisted as a workspace object and their calls are not recorded.
        is_introspection = server_id == INTROSPECTION_SERVER_ID

        persisted: ToolResultPersistence | None = None
        if self.persister and not result.isError and not is_introspection:
            try:
                persisted = await self.persister.persist(
                    result=result,
                    tool_name=tool_name,
                    server_id=server_id,
                    workspace_id=context.workspace_id,
                    tool_call_meta=tool_call_meta,
                    parent_dataset_ids=parent_dataset_ids,
                    may_overwrite=self._may_overwrite(context),
                )
                if persisted:
                    self._apply_persistence(response, persisted)
            except ObjectOverwriteDeniedException as e:
                # The worker has already written its bytes, so the agent must
                # not read this as a success.
                logger.warning(
                    "Refused tool output over an object the caller cannot write",
                    server_id=server_id,
                    tool_name=tool_name,
                    workspace_id=context.workspace_id,
                    dataset_id=e.details.get("dataset_id"),
                )
                self._mark_persist_refused(response, e)
            except ResultRegistrationError as e:
                # The worker wrote its bytes but the catalogue has no record, so
                # the id in its output resolves to nothing.
                logger.warning(
                    "Tool output could not be registered in the catalogue",
                    server_id=server_id,
                    tool_name=tool_name,
                    workspace_id=context.workspace_id,
                    dataset_id=e.details.get("dataset_id"),
                )
                self._mark_persist_refused(response, e)
            except Exception:
                logger.opt(exception=True).error(
                    "Failed to persist tool result to datastore",
                    server_id=server_id,
                    tool_name=tool_name,
                    workspace_id=context.workspace_id,
                )

        # Record the call whether or not it produced a dataset. Recording only
        # persisted results left every failed and empty call out of the graph, so
        # a run that missed three sources and got nothing from a fourth read back
        # as a clean four-source analysis.
        if self.lineage and tool_call_meta and not is_introspection:
            await self._record_lineage(
                workspace_id=context.workspace_id,
                tool_call_meta=tool_call_meta,
                server_id=server_id,
                tool_name=tool_name,
                arguments=arguments,
                parent_dataset_ids=parent_dataset_ids,
                persisted=persisted,
                is_error=response.is_error,
                read_dataset_ids=self._reads_delivered(
                    tool=tool,
                    persisted=persisted,
                    delivered_rows=response.data is not None,
                    parent_dataset_ids=parent_dataset_ids,
                    is_error=response.is_error,
                ),
            )

        logger.info(
            f"Tool {tool_name} invocation completed",
            server_id=server_id,
            tool_name=tool_name,
            is_error=response.is_error,
            datastore_ref=response.datastore_ref,
            persisted=response.persisted,
        )

        return response

    @staticmethod
    def _mark_persist_refused(
        response: ToolInvocationResult,
        error: ObjectOverwriteDeniedException | ResultRegistrationError,
    ) -> None:
        """Turn a persistence refusal into an error result with no usable handle.

        Drops everything that would present the dataset as usable — its id, its
        artifact and its inline rows — so the agent cannot chain from it.
        """
        response.is_error = True
        response.error_code = error.error_code.value
        response.error_message = str(error)
        response.content = [ToolContent.from_text(str(error))]
        response.persisted = False
        response.datastore_ref = None
        response.artifact = None
        response.data = None

    @staticmethod
    def _log_inline_data(
        rows: list[dict] | None,
        problem: str | None,
        *,
        server_id: str,
        tool_name: str,
        workspace_id: str,
        tool_call_meta: ToolCallMeta | None,
    ) -> None:
        """Record a routed DATA block by row count, never by payload.

        ``execution_id`` is what joins this to the audit log, and is where an
        operator triaging an empty DataFrame starts.
        """
        if rows is None and problem is None:
            return
        fields = {
            "server_id": server_id,
            "tool_name": tool_name,
            "workspace_id": workspace_id,
            "execution_id": tool_call_meta.execution_id if tool_call_meta else None,
        }
        if problem:
            logger.warning(problem, **fields)
        else:
            logger.debug(
                "Routed inline DATA block away from LLM content",
                rows=len(rows or []),
                **fields,
            )

    @staticmethod
    def _reads_delivered(
        *,
        tool: "ToolDefinition",
        persisted: ToolResultPersistence | None,
        delivered_rows: bool,
        parent_dataset_ids: list[str],
        is_error: bool,
    ) -> list[str]:
        """Objects whose DATA this call handed back to its caller.

        This is the fact an authored document's provenance is built from, and it
        is deliberately not the call's dataflow: a query READS its own result,
        not the table it scanned, so crediting inputs hid every analytic step
        between a fetch and a report.

        Two shapes deliver data, both declared rather than guessed:
        the tool attached its rows inline (``delivered_rows``), in which case the
        object read is the one those rows belong to; or the tool declares itself
        read-only, in which case it returned an answer ABOUT the datasets it was
        given (``SummarizeDataset``) and those are what was read. A failed call
        delivers nothing.

        Rows can arrive without a catalogue record (a failed write does not
        invalidate them), so a read is credited only when there is also a
        ``datastore_ref`` to credit it to — otherwise there is no node to attach
        the provenance edge to.

        A zero-row delivery still counts: the tool handed its output back, and an
        empty result is an answer rather than an absence. ``delivered_rows`` is
        therefore whether rows were delivered at all, with ``[]`` among them —
        not whether there were any.
        """
        if is_error:
            return []
        if delivered_rows and persisted is not None and persisted.datastore_ref:
            return [persisted.datastore_ref]
        read_only = bool(tool.annotations and tool.annotations.read_only_hint)
        if read_only and persisted is None:
            return list(parent_dataset_ids)
        return []

    async def _record_lineage(
        self,
        *,
        workspace_id: str,
        tool_call_meta: ToolCallMeta,
        server_id: str,
        tool_name: str,
        arguments: dict,
        parent_dataset_ids: list[str],
        persisted: ToolResultPersistence | None,
        is_error: bool,
        read_dataset_ids: list[str] | None = None,
    ) -> None:
        """Record one tool call and its dataset edges (best-effort).

        A call with no persisted result records with no output edge — the node
        still shows the attempt and its status, which is how a failed or empty
        step stays visible in an execution's graph. Runs after the persister, so
        the output's catalogue row already exists for its edge to reference.
        """
        try:
            declared = persisted.declared_parents if persisted else None
            await self.lineage.record(
                workspace_id=workspace_id,
                invocation_id=tool_call_meta.tool_call_id,
                execution_id=tool_call_meta.execution_id,
                server_id=server_id,
                tool_name=tool_name,
                input_dataset_ids=declared or parent_dataset_ids or [],
                output_dataset_ids=[persisted.datastore_ref] if persisted else [],
                arguments=arguments,
                status=INVOCATION_FAILED if is_error else INVOCATION_COMPLETE,
                read_dataset_ids=read_dataset_ids,
            )
        except Exception as exc:
            # Lineage is best-effort: a recording failure must not break the tool
            # call. But it must stay *visible* — log the exception type and
            # message in the line itself (not just an attached traceback) at
            # ERROR, or a schema drift here goes unnoticed for weeks.
            logger.opt(exception=True).error(
                f"Failed to record lineage ({type(exc).__name__}: {exc})",
                invocation_id=tool_call_meta.tool_call_id,
                server_id=server_id,
                tool_name=tool_name,
                workspace_id=workspace_id,
            )

    @staticmethod
    def _validate_output_schema(
        response: ToolInvocationResult,
        output_schema: dict,
        server_id: str,
        tool_name: str,
    ) -> None:
        """Validate tool result against output_schema, logging a warning on mismatch."""
        text_content = response.get_text_content()
        if not text_content:
            return
        try:
            result_data = json.loads(text_content)
            jsonschema.validate(result_data, output_schema)
        except jsonschema.ValidationError as e:
            # Escape braces in the validator's message before passing it
            # to loguru. The message contains a dict repr (e.g.
            # ``[{'id': '...', ...}] is not of type 'object'``), and
            # loguru would interpret `{'id': ...}` as a format placeholder
            # → KeyError("'id'") inside the logger itself, surfacing as an
            # opaque 500 with detail ``"'id'"`` and no context.
            safe_msg = e.message.replace("{", "{{").replace("}", "}}")
            logger.warning(
                f"Tool {tool_name} output failed schema validation: {safe_msg}",
                server_id=server_id,
                tool_name=tool_name,
                schema_path=list(e.absolute_path),
            )
        except (json.JSONDecodeError, TypeError):
            pass

    async def invoke_tool_stream(
        self,
        qualified_name: str,
        arguments: dict,
        context: RequestContext,
        tool_call_meta: ToolCallMeta | None = None,
    ) -> AsyncGenerator[ToolProgressEvent | ToolInvocationResult, None]:
        """Invoke a tool and stream progress events followed by final result."""

        progress_queue: asyncio.Queue[ToolProgressEvent | None] = asyncio.Queue()

        original_callback = self._create_progress_callback(
            workspace_id=context.workspace_id,
            dataset_id=(tool_call_meta.tool_call_id if tool_call_meta else None),
        )

        async def streaming_progress_callback(
            progress: float,
            total: float | None,
            message: str | None,
        ) -> None:
            if original_callback:
                await original_callback(progress, total, message)

            if total and total > 0:
                progress_fraction = min(progress / total, 1.0)
            else:
                progress_fraction = min(progress, 1.0)

            event = ToolProgressEvent(
                progress=progress_fraction,
                message=message,
                current_count=(int(progress) if progress else None),
                expected_count=int(total) if total else None,
            )
            await progress_queue.put(event)

        result_future: asyncio.Future[ToolInvocationResult] = (
            asyncio.get_event_loop().create_future()
        )

        async def _run_invocation() -> None:
            try:
                (
                    registration,
                    _tool,
                    server_id,
                    tool_name,
                ) = await self._resolve_tool_for_invocation(qualified_name, context)

                refusal = await self._refuse_taken_output_id(
                    server_id, tool_name, context, tool_call_meta
                ) or await self._refuse_unwritable_continuation(
                    server_id, tool_name, arguments, context
                )
                if refusal:
                    result_future.set_result(refusal)
                    return

                resolved_arguments = (
                    await self.resolver.resolve_arguments(
                        arguments, context.workspace_id
                    )
                    if self.resolver
                    else arguments
                )

                parent_ids = (
                    self.resolver.extract_parent_ids(arguments) if self.resolver else []
                )

                try:
                    result = await self.connector.invoke_tool(
                        registration=registration,
                        tool_name=tool_name,
                        arguments=resolved_arguments,
                        context=context,
                        tool_call_meta=tool_call_meta,
                        progress_callback=streaming_progress_callback,
                    )
                    await self._mark_server_healthy(registration)
                except ServerUnreachableError as e:
                    await self._degrade_server_health(registration, e)
                    raise
                except (ToolTimeoutError, ConfigurationError, InvocationError):
                    raise
                except Exception as e:
                    raise InvocationError(tool_name, server_id, str(e)) from e

                response = await self._finalize_invocation(
                    result=result,
                    tool=_tool,
                    server_id=server_id,
                    tool_name=tool_name,
                    context=context,
                    arguments=arguments,
                    parent_dataset_ids=parent_ids,
                    tool_call_meta=tool_call_meta,
                )

                result_future.set_result(response)
            except Exception as e:
                result_future.set_exception(e)
            finally:
                await progress_queue.put(None)

        asyncio.ensure_future(_run_invocation())

        while True:
            event = await progress_queue.get()
            if event is None:
                break
            yield event

        yield await result_future

    def _create_progress_callback(
        self,
        workspace_id: str,
        dataset_id: str | None,
    ) -> "ProgressCallback | None":
        """Create a progress callback that updates dataset status."""
        from fangorn.heartwood.enums import DatasetStatus  # noqa: PLC0415
        from fangorn.heartwood.models import DatasetStatusUpdate  # noqa: PLC0415

        if not workspace_id or not dataset_id:
            return None

        async def on_progress(
            progress: float,
            total: float | None,
            message: str | None,
        ) -> None:
            if total and total > 0:
                progress_fraction = min(progress / total, 1.0)
            else:
                progress_fraction = min(progress, 1.0)

            if progress_fraction > 0:
                status = DatasetStatus.PROCESSING
            else:
                status = DatasetStatus.COLLECTING

            update = DatasetStatusUpdate(
                status=status,
                progress=progress_fraction,
                progress_message=message,
                current_count=(int(progress) if progress else None),
                expected_count=int(total) if total else None,
            )

            await self.catalogue.update_status(workspace_id, dataset_id, update)

        return on_progress

    async def _refuse_taken_output_id(
        self,
        server_id: str,
        tool_name: str,
        context: RequestContext,
        tool_call_meta: ToolCallMeta | None,
    ) -> ToolInvocationResult | None:
        """Refuse a call whose ``tool_call_id`` names an object the caller can't write.

        Roots servers key their output bytes on ``tool_call_id``, which the
        caller supplies. The ``register_output`` gate runs after the worker has
        written, so on its own it would keep the record but not the bytes.

        Returns:
            A ``PERMISSION_DENIED`` result to return instead of dispatching, or
            ``None`` if the call may proceed.
        """
        if (
            tool_call_meta is None
            or self.catalogue is None
            or server_id == INTROSPECTION_SERVER_ID
        ):
            return None
        try:
            await self.catalogue.ensure_may_overwrite(
                context.workspace_id,
                tool_call_meta.tool_call_id,
                self._may_overwrite(context),
            )
        except ObjectOverwriteDeniedException as e:
            logger.warning(
                "Refused tool call whose id names an object the caller cannot write",
                server_id=server_id,
                tool_name=tool_name,
                workspace_id=context.workspace_id,
                dataset_id=tool_call_meta.tool_call_id,
            )
            return ToolInvocationResult(
                content=[ToolContent.from_text(str(e))],
                is_error=True,
                error_message=str(e),
                error_code=e.error_code.value,
                datastore_ref=None,
                persisted=False,
            )
        return None

    async def _refuse_unwritable_continuation(
        self,
        server_id: str,
        tool_name: str,
        arguments: dict,
        context: RequestContext,
    ) -> ToolInvocationResult | None:
        """Refuse a continuation into a dataset the caller cannot append to.

        A connector resumes a query from the ``cursor`` argument by appending
        to the dataset the first call created, and it writes before the
        ``register_output`` gate runs. So the cursor is checked here, before
        dispatch: it must decode, name the caller's own workspace, and name a
        catalogued dataset the caller holds the write grant on. The cursor is
        unsigned and grants nothing, so all of this is checked on every call.

        Returns:
            An error result to return instead of dispatching, or ``None`` if
            the call carries no cursor or may proceed.
        """
        token = arguments.get(INGEST_CURSOR_ARG) if arguments else None
        if not token or not isinstance(token, str):
            return None
        if self.catalogue is None:
            # Fail closed: without the catalogue nothing can vouch for the
            # target, and the connector would append to it unchecked.
            return self._continuation_refusal(
                "Continuation cannot be authorized: the catalogue is unavailable.",
                ErrorCode.PERMISSION_DENIED,
                server_id,
                tool_name,
                context,
            )
        try:
            cursor = IngestCursor.decode(token)
        except InvalidCursorError as e:
            return self._continuation_refusal(
                str(e), ErrorCode.VALIDATION_ERROR, server_id, tool_name, context
            )
        if cursor.workspace_id != context.workspace_id:
            # Never echo the other workspace: the caller may not know it exists.
            return self._continuation_refusal(
                "This cursor belongs to a different workspace; re-run the query "
                "without a cursor.",
                ErrorCode.PERMISSION_DENIED,
                server_id,
                tool_name,
                context,
            )
        if (
            await self.catalogue.metadata.get_dataset(
                context.workspace_id, cursor.dataset_id
            )
            is None
        ):
            return self._continuation_refusal(
                f"The dataset this cursor continues ({cursor.dataset_id}) does "
                "not exist; re-run the query without a cursor.",
                ErrorCode.DATASET_NOT_FOUND,
                server_id,
                tool_name,
                context,
            )
        may_overwrite = self._may_overwrite(context)
        if may_overwrite is None or not await may_overwrite(cursor.dataset_id):
            return self._continuation_refusal(
                f"No write grant to continue into dataset {cursor.dataset_id}.",
                ErrorCode.PERMISSION_DENIED,
                server_id,
                tool_name,
                context,
            )
        return None

    @staticmethod
    def _continuation_refusal(
        message: str,
        error_code: ErrorCode,
        server_id: str,
        tool_name: str,
        context: RequestContext,
    ) -> ToolInvocationResult:
        """Build the undispatched error result for a refused continuation."""
        logger.warning(
            "Refused continuation cursor",
            server_id=server_id,
            tool_name=tool_name,
            workspace_id=context.workspace_id,
            error_code=error_code.value,
        )
        return ToolInvocationResult(
            content=[ToolContent.from_text(message)],
            is_error=True,
            error_message=message,
            error_code=error_code.value,
            datastore_ref=None,
            persisted=False,
        )

    def _may_overwrite(self, context: RequestContext) -> OverwriteCheck | None:
        """Bind the caller to the check that it may write its output there.

        A tool's output is running code's, so the check is ``write_output``: the
        object's ``write`` grant with the ``execute`` scope.
        """
        check = self.dataset_grant_check
        if check is None:
            return None

        async def may_overwrite(dataset_id: str) -> bool:
            return await check(context, dataset_id, WRITE_OUTPUT_ACTION)

        return may_overwrite

    @staticmethod
    def _apply_persistence(
        response: ToolInvocationResult,
        persisted: ToolResultPersistence,
    ) -> None:
        """Fold a persistence outcome into the tool response.

        Sets the datastore reference, marks the result persisted, attaches
        the artifact projection, and replaces the raw payload with the tool's
        bounded preview (if any) followed by the compact receipt — so the LLM
        sees the values it computed plus how to read more, but never the full
        dataset.

        Inline rows are NOT handled here: they are the tool's output, not part of
        the catalogue's record of it, and live on ``response.data``. Keeping them
        out of this method is what makes them survive a failed catalogue write.
        """
        response.datastore_ref = persisted.datastore_ref
        response.persisted = True
        if persisted.artifact:
            response.artifact = persisted.artifact
        if persisted.result_summary:
            composed = [*persisted.preview, *persisted.result_summary]
            response.content = [ToolContent.from_mcp_content(c) for c in composed]
