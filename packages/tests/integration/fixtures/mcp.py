"""MCP session and timeout fixtures for integration tests.

This module provides:
- MCP timeout constants and fixtures
- MCP content extraction utilities
- ``create_mcp_session`` context manager that owns the full MCP lifecycle
- ``PassthroughSession``, which scopes a gateway MCP session to one roots server
"""

import asyncio
import json
import logging
import re
import sys
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx
import pytest
from fixtures.services import GATEWAY_URL, ROOTS_PASSTHROUGH_SCHEME
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, ListToolsResult, TextContent

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.models.gateway import ToolInvocationResult

logger = logging.getLogger(__name__)

# Default timeouts for MCP operations
MCP_TIMEOUT_SHORT = TIMEOUTS.internal_standard  # Standard internal operations
MCP_TIMEOUT_STANDARD = TIMEOUTS.mcp_connection  # Standard MCP operations
MCP_TIMEOUT_EXTERNAL = TIMEOUTS.external_operation  # External service calls (ESRI, OGC)
MCP_TIMEOUT_LLM = TIMEOUTS.llm_invocation  # LLM operations with tool use

# The MCP SDK opens a background GET SSE listener after initialize().  When
# the server sends nothing (normal for tests), the httpx *read* timeout fires
# and handle_get_stream attempts a reconnect — racing with POST tool-call
# responses on the zero-buffer anyio channel.  The SDK default is read=300 s;
# we must match it.  Only the *read* component needs to be high;
# connect/write/pool stay at the caller's base value so real connection
# problems are still caught quickly.
MCP_SSE_READ_TIMEOUT = 300.0

# After helm deploys, services briefly return 503 while pods restart.
# Retry the entire MCP session establishment (not individual HTTP requests)
# to smooth over these transients.
MCP_SESSION_RETRY_ATTEMPTS = 3
MCP_SESSION_RETRY_DELAY = 2.0

# Envoy Gateway returns 503 during brief pod restarts.  Retrying at the
# httpx transport level is transparent to the MCP SDK — the SDK never sees
# the 503, so its internal task group stays healthy.
MCP_503_RETRIES = 2
MCP_503_RETRY_DELAY = 1.0


class Retry503Transport(httpx.AsyncBaseTransport):
    """httpx transport that retries requests receiving 503 from the gateway.

    During CI, helm deploys restart pods.  Envoy Gateway returns 503 for a
    few seconds while readiness probes recover.  Retrying at the transport
    layer is transparent to the MCP SDK — it never sees the 503, so its
    internal task group and zero-buffer channels stay healthy.

    Safe with ``json_response=True`` because POST responses are plain JSON,
    not SSE streams.  The previous concern about RetryTransport interfering
    with SSE streaming no longer applies.
    """

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport,
        retries: int = MCP_503_RETRIES,
        delay: float = MCP_503_RETRY_DELAY,
    ) -> None:
        self._transport = transport
        self._retries = retries
        self._delay = delay

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        for attempt in range(self._retries + 1):
            response = await self._transport.handle_async_request(request)
            if response.status_code != 503 or attempt >= self._retries:
                return response
            await response.aclose()
            logger.warning(
                "Got 503 from %s, retrying (%d/%d)",
                request.url,
                attempt + 1,
                self._retries,
            )
            await asyncio.sleep(self._delay)
        return response  # type: ignore[possibly-undefined]

    async def aclose(self) -> None:
        await self._transport.aclose()


class TimeoutClientSession:
    """Thin wrapper around ClientSession that enforces per-call timeouts.

    The MCP httpx client needs ``read=300s`` for the background SSE listener,
    but tool calls should fail faster than that so pytest-timeout (120s)
    doesn't fire first with an unhelpful stack trace.  This wrapper applies
    ``asyncio.timeout(call_timeout)`` around every ``call_tool`` invocation.
    All other attributes are proxied to the underlying session.
    """

    def __init__(self, session: ClientSession, call_timeout: float) -> None:
        self._session = session
        self._call_timeout = call_timeout

    async def call_tool(
        self, name: str, arguments: dict | None = None, meta: dict | None = None
    ) -> CallToolResult:
        if meta is None:
            meta = {
                "client": {
                    "tool_call": {
                        "tool_call_id": str(uuid.uuid4()),
                        "tool_name": f"test.{name}",
                        "execution_id": f"test-{uuid.uuid4().hex[:8]}",
                        "workspace_id": "test",
                    }
                }
            }
        async with asyncio.timeout(self._call_timeout):
            return await self._session.call_tool(name, arguments, meta=meta)

    async def list_tools(self):
        async with asyncio.timeout(self._call_timeout):
            return await self._session.list_tools()

    def __getattr__(self, name: str):
        return getattr(self._session, name)


class PassthroughSession:
    """A gateway MCP session scoped to one roots server's passthrough tools.

    Xylem's gateway MCP serves every registered server's tools under qualified
    names (``roots-platform-analytics_RunSQLQuery``). This lets a test talk to one server
    as if connected to it: ``call_tool`` qualifies the server's own tool name on
    the way in, and ``list_tools`` shows only that server's tools under their
    own names, without the gateway's ``[Passthrough: <server>]`` description
    prefix. Results are the gateway's — resolved arguments in, persisted
    receipts out — which is what an agent sees.
    """

    def __init__(self, session: TimeoutClientSession, server_id: str) -> None:
        self._session = session
        self._server_id = server_id
        self._prefix = f"{server_id}_"

    @property
    def server_id(self) -> str:
        """The Xylem registry id of the server this session is scoped to."""
        return self._server_id

    def qualified_name(self, name: str) -> str:
        """The gateway's name for one of this server's tools."""
        return name if name.startswith(self._prefix) else f"{self._prefix}{name}"

    async def call_tool(
        self, name: str, arguments: dict | None = None, meta: dict | None = None
    ) -> CallToolResult:
        return await self._session.call_tool(
            self.qualified_name(name), arguments, meta=meta
        )

    async def list_tools(self) -> ListToolsResult:
        result = await self._session.list_tools()
        description_prefix = f"[Passthrough: {self._server_id}] "
        tools = [
            tool.model_copy(
                update={
                    "name": tool.name.removeprefix(self._prefix),
                    "description": (tool.description or "").removeprefix(
                        description_prefix
                    ),
                }
            )
            for tool in result.tools
            if tool.name.startswith(self._prefix)
        ]
        return result.model_copy(update={"tools": tools})

    def __getattr__(self, name: str):
        return getattr(self._session, name)


def passthrough_server_id(url: str) -> str | None:
    """The server a ``xylem-passthrough://<server-id>`` address names, if any.

    Args:
        url: An MCP endpoint URL or a passthrough address, with or without the
            ``/mcp`` suffix the old direct-route URLs carried.

    Returns:
        The server id, or ``None`` when ``url`` is an ordinary URL.

    Raises:
        ValueError: If a passthrough address has a path other than ``/mcp``.
    """
    parts = urlsplit(url)
    if parts.scheme != ROOTS_PASSTHROUGH_SCHEME:
        return None
    if parts.path.rstrip("/") not in ("", "/mcp") or not parts.netloc:
        raise ValueError(
            f"Not a passthrough MCP address: {url!r}. Use "
            f"{ROOTS_PASSTHROUGH_SCHEME}://<server-id>[/mcp]; anything else of "
            "the server's own HTTP surface has no gateway route."
        )
    return parts.netloc


def mcp_timeout(base: float) -> httpx.Timeout:
    """Build an httpx Timeout with the SSE-safe read component.

    The MCP SDK spawns a background GET SSE listener after initialize().
    If the read timeout is shorter than the SDK default (300s), the listener
    times out and reconnects — racing with POST tool-call responses on the
    zero-buffer anyio channel.  Keep connect/write/pool at the caller's
    base value so real connection problems surface quickly.
    """
    return httpx.Timeout(base, read=MCP_SSE_READ_TIMEOUT)


MCP_WARMUP_TIMEOUT = TIMEOUTS.internal_fast


@asynccontextmanager
async def _open_mcp_session(
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> AsyncGenerator[TimeoutClientSession, None]:
    """Open a single MCP session (no retry).

    Uses Retry503Transport to absorb brief 503s from Envoy Gateway during
    pod restarts.  This is safe with ``json_response=True`` because POST
    responses are plain JSON — no SSE streaming complications.

    Session-level retry (for connection failures and warm-up timeouts) is
    handled by create_mcp_session.
    """
    transport = Retry503Transport(httpx.AsyncHTTPTransport())
    client = httpx.AsyncClient(
        transport=transport,
        headers=headers,
        timeout=mcp_timeout(timeout),
    )
    async with (
        client,
        streamable_http_client(url, http_client=client) as (
            read_stream,
            write_stream,
            _,
        ),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        wrapped = TimeoutClientSession(session, call_timeout=timeout)
        async with asyncio.timeout(MCP_WARMUP_TIMEOUT):
            await session.list_tools()
        yield wrapped


@asynccontextmanager
async def create_mcp_session(
    url: str,
    headers: dict[str, str],
    timeout: float = MCP_TIMEOUT_STANDARD,
) -> AsyncGenerator[TimeoutClientSession, None]:
    """Create a fully-managed MCP client session with retry.

    Owns the complete lifecycle: httpx client → streamable_http_client →
    ClientSession.  Callers get a ready-to-use session after initialize().

    Session establishment is retried on transient errors: HTTP 503 (post-deploy
    pod restarts), ConnectError (pod not yet listening), and TimeoutError (the
    MCP SDK's zero-buffer anyio channels can deadlock on the first POST→SSE
    round-trip under concurrent load).  A list_tools() warm-up call in
    _open_mcp_session detects the deadlock early; if it times out the session
    is torn down and a fresh one is created.

    Individual tool-call 503s are handled at the httpx transport level by
    Retry503Transport, which retries the HTTP request before the MCP SDK
    sees the error.

    A ``xylem-passthrough://<server-id>`` address (the roots URL fixtures)
    opens Xylem's gateway MCP and yields a ``PassthroughSession`` scoped to
    that server.

    Args:
        url: MCP endpoint URL, or a roots server's passthrough address.
        headers: HTTP headers (must include Authorization, and
            X-Fangorn-Workspace for a passthrough address).
        timeout: Base timeout for connect/write/pool (read is always 300s).
    """
    server_id = passthrough_server_id(url)
    if server_id is not None:
        url = xylem_gateway_mcp_url(f"{GATEWAY_URL}/xylem/api/v1")

    last_error: Exception | None = None
    ctx: AsyncGenerator[TimeoutClientSession, None] | None = None
    session: TimeoutClientSession | None = None

    for attempt in range(MCP_SESSION_RETRY_ATTEMPTS):
        try:
            ctx = _open_mcp_session(url, headers, timeout)
            session = await ctx.__aenter__()
            break
        except httpx.HTTPStatusError as exc:
            last_error = exc
            if exc.response.status_code != 503:
                raise
            if attempt < MCP_SESSION_RETRY_ATTEMPTS - 1:
                logger.warning(
                    "MCP session got 503, retrying (%d/%d)...",
                    attempt + 1,
                    MCP_SESSION_RETRY_ATTEMPTS,
                )
                await asyncio.sleep(MCP_SESSION_RETRY_DELAY)
        except httpx.ConnectError as exc:
            last_error = exc
            if attempt < MCP_SESSION_RETRY_ATTEMPTS - 1:
                logger.warning(
                    "MCP session connect failed, retrying (%d/%d): %s",
                    attempt + 1,
                    MCP_SESSION_RETRY_ATTEMPTS,
                    exc,
                )
                await asyncio.sleep(MCP_SESSION_RETRY_DELAY)
        except (TimeoutError, ExceptionGroup) as exc:
            last_error = exc
            if attempt < MCP_SESSION_RETRY_ATTEMPTS - 1:
                logger.warning(
                    "MCP session warm-up timed out, retrying (%d/%d)",
                    attempt + 1,
                    MCP_SESSION_RETRY_ATTEMPTS,
                )
                await asyncio.sleep(MCP_SESSION_RETRY_DELAY)
    else:
        raise last_error  # type: ignore[misc]

    assert ctx is not None and session is not None
    # Not ``finally: __aexit__(*sys.exc_info())``. When the body exits cleanly
    # this generator has no exception of its own, so sys.exc_info() walks up to
    # the *caller's* in-flight one — and a session opened inside a ``finally``
    # during a failure (every teardown here) would have that failure thrown
    # into it on a clean exit, re-raised as a BaseExceptionGroup that escapes
    # an ``except Exception`` and silently aborts the rest of that teardown.
    try:
        yield session if server_id is None else PassthroughSession(session, server_id)
    except BaseException:
        await ctx.__aexit__(*sys.exc_info())
        raise
    else:
        await ctx.__aexit__(None, None, None)


@pytest.fixture
def mcp_timeout_short() -> float:
    """Short timeout for health checks and simple operations."""
    return MCP_TIMEOUT_SHORT


@pytest.fixture
def mcp_timeout_standard() -> float:
    """Standard timeout for MCP operations."""
    return MCP_TIMEOUT_STANDARD


@pytest.fixture
def mcp_timeout_external() -> float:
    """Timeout for external service MCP calls (ESRI, OGC)."""
    return MCP_TIMEOUT_EXTERNAL


@pytest.fixture
def mcp_timeout_llm() -> float:
    """Timeout for LLM operations with tool use."""
    return MCP_TIMEOUT_LLM


def get_mcp_text(result) -> str:
    """Extract text from the first MCP CallToolResult content item."""
    if not result.content:
        return ""
    return getattr(result.content[0], "text", "") or ""


def get_all_mcp_text(result) -> list[str]:
    """Extract text from ALL MCP CallToolResult content items."""
    if not result.content:
        return []
    return [getattr(item, "text", "") or "" for item in result.content]


# The line Xylem's passthrough appends when it registered a tool's output in the
# catalogue (``PassthroughToolManager`` in xylem/infrastructure/mcp/passthrough.py).
_PERSISTED_LINE = re.compile(r"^Result persisted to datastore: (\S+)$", re.MULTILINE)


def persisted_dataset_id(result) -> str | None:
    """The catalogue id Xylem registered a passthrough tool's output under.

    Through Xylem a tool's WorkspaceObject JSON never reaches the caller: the
    gateway registers it and returns the tool's PREVIEW block plus a receipt.

    Returns:
        The dataset id, or ``None`` when the call persisted nothing.
    """
    for text in get_all_mcp_text(result):
        match = _PERSISTED_LINE.search(text)
        if match:
            return match.group(1)
    return None


def prediction_values_from_body(obj: object) -> list:
    """The predicted values in one parsed capability return body.

    The body is the predictor's return value, e.g. ``{"predictions": ["rain"]}``.
    Element dicts (``{"prediction": "rain", ...}``) are unwrapped to their label
    field. A body that is not a dict, or carries no ``prediction(s)`` key, yields
    nothing; callers assert on emptiness themselves.

    Args:
        obj: The parsed JSON body (an MCP text item, a sandbox SDK handle's
            return value, or a chat call-log result).

    Returns:
        The flat list of predicted values.
    """
    if not isinstance(obj, dict):
        return []
    preds = obj.get("predictions", obj.get("prediction"))
    if preds is None:
        return []
    if not isinstance(preds, list):
        preds = [preds]
    values: list = []
    for pred in preds:
        if isinstance(pred, dict):
            for key in ("prediction", "label", "class", "value"):
                if key in pred:
                    pred = pred[key]
                    break
        values.append(pred)
    return values


def extract_prediction_values(result) -> list:
    """Parse predicted values out of a capability invocation response.

    The capability transport JSON-dumps the predictor's return value verbatim
    (``TabularTransport.from_wire`` is identity), so the MCP text is a JSON body
    like ``{"predictions": ["rain"]}``. Returns the flat list of predicted
    values — unlike substring-matching the body, this sees the actual value
    (``"rain"`` vs the integer ``1``), which is what distinguishes a served
    label from an encoded class index.

    Text items that are not JSON are skipped; each JSON item is unwrapped by
    ``prediction_values_from_body``.
    """
    values: list = []
    for text in get_all_mcp_text(result):
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            continue
        values.extend(prediction_values_from_body(obj))
    return values


def assert_predictions_are_labels(result, allowed, where: str) -> None:
    """Assert every predicted value in an MCP result is one of the class labels.

    Args:
        result: The MCP ``CallToolResult`` from a capability invocation.
        allowed: The set of valid label values (the target column's classes).
        where: A short label for the assertion site, used in failure messages.
    """
    assert_prediction_values_are_labels(
        extract_prediction_values(result),
        allowed,
        where,
        body_preview=" ".join(get_all_mcp_text(result)),
    )


def assert_prediction_values_are_labels(
    values: list, allowed, where: str, body_preview: str
) -> None:
    """Assert there are predicted values and each is one of the class labels.

    Catches the SEADS regression where a classifier trained on LabelEncoded
    targets serves the encoded INTEGER (e.g. ``1``) instead of mapping it back
    to the original label (``"rain"``). Substring presence tests miss this — the
    integer output has no label string at all — and the better-than-chance test
    only reports it as a low accuracy number, which is why it cost a diagnosis.
    This names the cause directly.

    Args:
        values: The predicted values, e.g. from ``prediction_values_from_body``.
        allowed: The set of valid label values (the target column's classes).
        where: A short label for the assertion site, used in failure messages.
        body_preview: The raw response, quoted (truncated) when no value parsed.
    """
    allowed_lower = {str(a).lower() for a in allowed}
    assert values, (
        f"{where}: could not parse any prediction value from the capability "
        f"response; expected a JSON body like {{'predictions': [<label>]}}. "
        f"Got: {body_preview[:300]!r}"
    )
    offenders = [v for v in values if str(v).lower() not in allowed_lower]
    assert not offenders, (
        f"{where}: capability returned prediction value(s) {offenders!r} that "
        f"are not a label — an encoded class index or a raw score vector — "
        f"rather than one of the target labels {sorted(allowed_lower)}. The "
        f"served model was trained on LabelEncoded targets (or emits raw "
        f"scores) and never mapped its output back to the original class "
        f"labels. The endpoint must return the label strings its target column "
        f"held (see the model-building skill: an sklearn estimator trained on "
        f"the string labels predicts them back)."
    )


def xylem_gateway_mcp_url(xylem_url: str) -> str:
    """Build the Xylem gateway-MCP endpoint URL from a service API base.

    Encodes three load-bearing rules so callers never re-derive this path
    (and never re-introduce the bug that silently starved KServe):

    1. The gateway MCP is mounted at ``/api/v1/gateway/mcp`` on the xylem
       app (see ``src/xylem/fangorn/xylem/api/rest/main.py``).  ``xylem_url`` is
       already the service API base (``…/xylem/api/v1``), so the suffix
       appended here is just ``/gateway/mcp/`` — NOT ``/api/v1/gateway/mcp``.
       Passing ``…/xylem/api/v1`` plus ``/api/v1/gateway/mcp`` produces
       ``…/xylem/api/v1/api/v1/gateway/mcp`` which 404s forever.
    2. The trailing slash is REQUIRED.  FastAPI's mount returns a 307
       redirect without it, and MCP clients don't follow redirects — the
       session fails to initialize with an opaque error.
    3. ``xylem_url`` must NOT already contain ``/gateway/mcp`` — this helper
       owns the full suffix.  Any duplicate is asserted against so the bug
       surfaces at call time instead of hiding behind ``except Exception:
       pass`` in teardown.

    Args:
        xylem_url: The xylem service API base, e.g. ``http://.../xylem/api/v1``.

    Returns:
        Fully-qualified gateway-MCP endpoint, e.g.
        ``http://.../xylem/api/v1/gateway/mcp/``.

    Raises:
        ValueError: If ``xylem_url`` already contains ``/gateway/mcp`` or
            ends with ``/api/v1/api/v1`` (signs the caller is about to
            construct a doubled path).
    """
    if "/gateway/mcp" in xylem_url:
        raise ValueError(
            f"xylem_url already contains '/gateway/mcp': {xylem_url!r}. "
            "Pass the service API base (…/xylem/api/v1), not the MCP URL."
        )
    if xylem_url.rstrip("/").endswith("/api/v1/api/v1"):
        raise ValueError(
            f"xylem_url has a doubled '/api/v1' segment: {xylem_url!r}. "
            "Pass the service API base exactly once."
        )
    return f"{xylem_url.rstrip('/')}/gateway/mcp/"


# Transient error codes — retry with backoff, not code bugs.
_TRANSIENT_ERROR_CODES = {
    ErrorCode.TIMEOUT,
    ErrorCode.RATE_LIMITED,
    ErrorCode.SERVICE_UNAVAILABLE,
    ErrorCode.CONNECTION_ERROR,
    ErrorCode.CAPABILITY_NOT_READY,
}


def check_transient_error(result: CallToolResult) -> str | None:
    """Detect transient external errors in an MCP tool result.

    Primary signal is ``result.isError`` with structured error_code in content
    JSON. Falls back to text scanning for unstructured errors or legacy
    responses that embed error JSON without setting isError.

    Returns:
        Error description if a transient error was detected, None otherwise.
    """
    if result.isError:
        texts = get_all_mcp_text(result)
        for text in texts:
            try:
                data = json.loads(text)
                if (
                    isinstance(data, dict)
                    and data.get("error_code") in _TRANSIENT_ERROR_CODES
                ):
                    return f"Transient external error: {data['error_code']}"
            except (json.JSONDecodeError, TypeError):
                pass
        joined = " ".join(texts).lower()
        if any(
            s in joined
            for s in (
                "timeout",
                "connection reset",
                "connection refused",
                "service unavailable",
            )
        ):
            return "Transient external error in isError response"

    # Legacy fallback: scan for embedded error JSON in non-isError responses
    texts = get_all_mcp_text(result)
    joined = " ".join(texts)
    for code in _TRANSIENT_ERROR_CODES:
        if f'"error_code": "{code}"' in joined or f'"error_code":"{code}"' in joined:
            return f"Transient external error: {code}"

    lower = joined.lower()
    if "http 502" in lower or "http 503" in lower or "http 504" in lower:
        return "Transient external HTTP 5xx error"

    return None


def cleanup_error(result: CallToolResult, target: str) -> str | None:
    """Classify a teardown delete: ``None`` when the resource is gone.

    A delete whose target is already absent has achieved what teardown wanted,
    so it is success — not a cleanup failure. Treating it as one fails tests
    whose every assertion passed, which is how a green ``TestFFTCorrectness``
    run ended in ``Resource cleanup failed: ... Endpoint not found``.

    The tolerance belongs here rather than in ``DeleteEndpoint``: that tool
    resolves the InferenceService first to check its workspace label, and it
    cannot authorize a name that no longer exists, so returning "deleted" for
    an unknown endpoint would mean answering a question it never verified.
    ``CancelTrainingJob`` reports absence as success because a K8s Job carries
    the workspace in its own name.

    Args:
        result: The tool result from the delete call.
        target: What was being deleted, for the error message.

    Returns:
        ``None`` when the resource was deleted or was already absent;
        otherwise the error text, for the caller's ``cleanup_errors`` list.
    """
    if not result.isError:
        return None
    text = get_mcp_text(result)
    lowered = text.lower()
    if "not found" in lowered or "404" in lowered:
        return None
    return f"{target}: {text}"


def assert_tool_success(result: CallToolResult, tool_name: str = "tool") -> None:
    """Assert an MCP tool call succeeded, skipping on transient external errors.

    Use this instead of ``assert not result.isError`` for external service calls.
    Transient failures (timeout, rate-limit, connection error) skip the test
    rather than failing it — they indicate external service issues, not code bugs.

    Raises:
        pytest.skip: If a transient external error is detected.
        AssertionError: If the tool failed with a non-transient error.
    """
    transient = check_transient_error(result)
    if transient:
        pytest.skip(f"{tool_name}: {transient}")

    assert not result.isError, f"{tool_name} failed: {get_mcp_text(result)}"


def check_transient_invocation(data: dict) -> str | None:
    """Detect transient external errors in a gateway REST invocation result.

    The REST counterpart of ``check_transient_error``: ``POST .../invoke``
    returns a ``ToolInvocationResult`` body, not an MCP ``CallToolResult``. A
    structured transient ``error_code`` is decided directly; anything else is
    classified by ``check_transient_error`` over the same content, so both
    surfaces agree on what counts as transient.

    Args:
        data: The parsed JSON body of a gateway ``/invoke`` response.

    Returns:
        Error description if a transient error was detected, None otherwise.

    Raises:
        ValueError: If ``data`` is not a valid ``ToolInvocationResult``.
    """
    result = ToolInvocationResult.model_validate(data)
    if result.is_error and result.error_code in _TRANSIENT_ERROR_CODES:
        return f"Transient external error: {result.error_code}"
    return check_transient_error(
        CallToolResult(
            isError=result.is_error,
            content=[
                TextContent(type="text", text=item.get_text())
                for item in result.content
                if item.get_text()
            ],
        )
    )


def assert_invocation_success(data: dict, tool_name: str = "tool") -> None:
    """Assert a gateway REST invocation succeeded, skipping on transient errors.

    The REST counterpart of ``assert_tool_success``, with the same policy:
    a transient external failure skips, any other error fails.

    Args:
        data: The parsed JSON body of a gateway ``/invoke`` response.
        tool_name: Tool name for the skip/failure message.

    Raises:
        pytest.skip.Exception: If a transient external error is detected.
        AssertionError: If the tool failed with a non-transient error.
        ValueError: If ``data`` is not a valid ``ToolInvocationResult``.
    """
    transient = check_transient_invocation(data)
    if transient:
        pytest.skip(f"{tool_name}: {transient}")

    result = ToolInvocationResult.model_validate(data)
    assert not result.is_error, f"{tool_name} failed: {result.get_error_text()}"


def extract_error_code(result) -> str | None:
    """Extract error_code from MCP tool result.

    Roots servers return errors as JSON with error_code field. When using
    McpError, the message may be wrapped with "Error executing tool X: " prefix.

    Args:
        result: MCP CallToolResult from session.call_tool()

    Returns:
        Error code string if present, None otherwise
    """
    if not result.content:
        return None

    for content_item in result.content:
        text = getattr(content_item, "text", "") or ""
        if not text:
            continue

        # Try direct JSON parse first
        try:
            data = json.loads(text)
            if isinstance(data, dict) and "error_code" in data:
                return data["error_code"]
        except json.JSONDecodeError:
            pass

        # Try to extract JSON from wrapped error message
        # Format: "Error executing tool X: {json}"
        if "error_code" in text:
            # Find the JSON object in the text
            start = text.find("{")
            end = text.rfind("}") + 1
            if start != -1 and end > start:
                try:
                    data = json.loads(text[start:end])
                    if isinstance(data, dict) and "error_code" in data:
                        return data["error_code"]
                except json.JSONDecodeError:
                    pass

    return None


# The ESRI tool the ESRI component tests invoke. ``ASAMeventsV1`` is a
# stable, globally-populated layer on roots-geospatial-esri-1 (also targeted directly by
# test_arcgis / test_error_codes), and it takes the
# {layer, location(WKT), where_clause} argument shape these tests send.
ESRI_ASAM_SERVER_ID = "roots-geospatial-esri-1"
ESRI_ASAM_TOOL = "ASAMeventsV1"


async def resolve_passthrough_tool(session, server_id: str, tool: str) -> str:
    """Resolve ``server_id``'s ``tool`` to its qualified passthrough name.

    Returns ``<server_id>_<tool>`` once SearchTools, scoped to ``server_id``,
    confirms the gateway has it registered — so the caller invokes a tool the
    registry really exposes rather than a hard-coded name.

    Why not just grab the first ``SearchTools`` hit: an unscoped full-text
    search also matches unrelated tools whose *name/description* contains the
    query — e.g. a leaked capability ``roots-mlops-capabilities_asam_risk_scorer`` —
    which can out-rank the intended tool and get invoked with the wrong
    argument shape, failing the test for reasons that have nothing to do with
    the gateway. Scoping the search removes that coupling.

    Raises:
        pytest.fail: If the server is registered but does not expose the tool
            (a real registration/introspection regression).
    """
    search_result = await session.call_tool(
        name="SearchTools",
        arguments={"query": tool, "server_id": server_id, "limit": 5},
    )

    result_text = get_mcp_text(search_result)
    if "No tools found" in result_text or not result_text.strip():
        pytest.fail(
            f"{server_id} is running but SearchTools returned no {tool} tool — "
            "check server registration with introspect=true."
        )

    # Qualified names are ``server-id_ToolName``; the presenter bolds them.
    match = re.search(
        rf"\*\*({re.escape(server_id)}_{re.escape(tool)})\*\*", result_text
    )
    if not match:
        pytest.fail(
            f"Expected {server_id}_{tool} in scoped SearchTools results; "
            f"got: {result_text[:300]}"
        )

    return match.group(1).strip()


async def resolve_esri_asam_tool(session) -> str:
    """Resolve ``roots-geospatial-esri-1_ASAMeventsV1`` (see ``resolve_passthrough_tool``)."""
    return await resolve_passthrough_tool(session, ESRI_ASAM_SERVER_ID, ESRI_ASAM_TOOL)


# The in-cluster producer for gateway tests whose subject is Xylem, not a
# connector. ``Buffer`` with a ``point`` needs no input dataset and no external
# host, and Xylem persists its output like any passthrough result — so these
# tests don't go red when a public upstream (ArcGIS) is down.
GEOSPATIAL_SERVER_ID = "roots-geospatial-geoprocessing"
GEOSPATIAL_BUFFER_TOOL = "Buffer"


async def resolve_buffer_tool(session) -> str:
    """Resolve ``roots-geospatial-geoprocessing_Buffer`` (see ``resolve_passthrough_tool``)."""
    return await resolve_passthrough_tool(
        session, GEOSPATIAL_SERVER_ID, GEOSPATIAL_BUFFER_TOOL
    )


def buffer_point_args(output_title: str, distance_meters: float = 1000.0) -> dict:
    """Arguments for ``roots-geospatial-geoprocessing_Buffer`` around a fixed lon/lat point.

    REST invoke (``/gateway/tools/{server}/{tool}/invoke``) only. The MCP
    passthrough types ``$ref`` params like ``point`` as strings and rejects
    the dict — over MCP, use ``create_buffer_input`` + ``buffer_dataset_args``.
    """
    return {
        "point": {"lon": -77.0365, "lat": 38.8977},
        "distance_meters": distance_meters,
        "output_title": output_title,
    }


async def create_buffer_input(
    client, xylem_url: str, workspace_id: str, dataset_id: str
) -> str:
    """Create a one-point GeoJSON dataset for Buffer to read; returns its id.

    Track the id with ``DatasetTracker.track`` so it is deleted after the test.
    """
    response = await client.post(
        f"{xylem_url}/datasets",
        json={
            "dataset_id": dataset_id,
            "source": "buffer-input",
            "title": "Buffer input point",
            "data": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "input"},
                        "geometry": {
                            "type": "Point",
                            "coordinates": [-77.0365, 38.8977],
                        },
                    }
                ],
            },
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code in (201, 409), (
        f"Failed to create Buffer input dataset: {response.status_code} {response.text}"
    )
    return dataset_id


def buffer_dataset_args(
    dataset_id: str, output_title: str, distance_meters: float = 1000.0
) -> dict:
    """Arguments for ``roots-geospatial-geoprocessing_Buffer`` over a dataset id (MCP-safe).

    A bare id, not a dict: the gateway resolves ``dataset`` params against the
    caller's workspace.
    """
    return {
        "dataset": dataset_id,
        "distance_meters": distance_meters,
        "output_title": output_title,
    }
