"""Tests for worker delegated auth resolution in script job processing."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fangorn.entmoot.application.job_handoff import JOB_STREAM
from fangorn.entmoot.application.worker import CONSUMER_GROUP, WorkerLoop
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.domain.models.script_job import ScriptJobPayload
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models.delegation import DelegatedRequestContext

_test_exporter: InMemorySpanExporter | None = None
_provider_initialized = False


@pytest.fixture
def span_exporter():
    """Provide InMemorySpanExporter, attaching to existing provider if needed."""
    global _test_exporter, _provider_initialized

    if not _provider_initialized:
        _test_exporter = InMemorySpanExporter()
        processor = SimpleSpanProcessor(_test_exporter)
        existing = trace.get_tracer_provider()
        if isinstance(existing, TracerProvider):
            existing.add_span_processor(processor)
        else:
            provider = TracerProvider()
            provider.add_span_processor(processor)
            trace.set_tracer_provider(provider)
        _provider_initialized = True

    _test_exporter.clear()
    yield _test_exporter
    _test_exporter.clear()


def _make_context(
    workspace_id: str = "ws-test",
    principal_id: str = "user-123",
    auth_token: str = "test-token",
) -> RequestContext:
    return RequestContext(
        workspace_id=workspace_id,
        principal_id=principal_id,
        auth_token=auth_token,
        scopes=["workspace:read"],
    )


def _make_delegated_context(
    principal_id: str = "user-123",
    workspace_id: str = "ws-test",
) -> DelegatedRequestContext:
    return DelegatedRequestContext(
        principal_id=principal_id,
        principal_type="user",
        workspace_id=workspace_id,
        scopes=["read", "execute"],
        delegate_id="entmoot-scheduler",
        resource_type="script",
        resource_id="script-abc",
    )


def _make_script_payload(
    execution_id: str = "exec-1",
    script_id: str = "script-abc",
    workspace_id: str = "ws-test",
    user_id: str = "user-123",
) -> ScriptJobPayload:
    return ScriptJobPayload(
        execution_id=execution_id,
        script_id=script_id,
        workspace_id=workspace_id,
        user_id=user_id,
    )


def _make_valkey() -> AsyncMock:
    """Create a mock ValkeyClient."""
    valkey = AsyncMock()
    valkey.ensure_consumer_group = AsyncMock()
    valkey.xreadgroup = AsyncMock(return_value=[])
    valkey.hset = AsyncMock()
    valkey.xadd = AsyncMock()
    valkey.xack = AsyncMock()
    valkey.expire = AsyncMock()
    valkey.xautoclaim = AsyncMock(return_value=("0-0", []))
    valkey.hgetall = AsyncMock(
        return_value={"status": "queued", "workspace_id": "ws-test"}
    )
    valkey.publish = AsyncMock()
    valkey.exists = AsyncMock(return_value=0)
    valkey.delete = AsyncMock()

    _store: dict[str, dict] = {}

    async def _zadd(key, mapping, **_kw):
        if key not in _store:
            _store[key] = {}
        _store[key].update(mapping)

    async def _zrangebyscore(key, _min, _max, **_kw):
        return list(_store.get(key, {}).keys())

    valkey.zadd = _zadd
    valkey.zrangebyscore = _zrangebyscore
    valkey.zremrangebyrank = AsyncMock()
    return valkey


def _make_warden_http(
    token: str = "fresh-jwt-token",
    status_code: int = 200,
    error: Exception | None = None,
) -> AsyncMock:
    """Create a mock httpx.AsyncClient for Warden."""
    warden_http = AsyncMock()
    if error:
        warden_http.post = AsyncMock(side_effect=error)
    else:
        mock_response = MagicMock()
        mock_response.status_code = status_code
        if status_code >= 400:
            mock_response.raise_for_status.side_effect = Exception(
                f"HTTP {status_code}"
            )
        else:
            mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {
            "token": token,
            "principal_id": "user-123",
            "workspace_id": "ws-test",
            "delegate_id": "entmoot-scheduler",
            "scopes": ["read", "execute"],
            "resource_type": "script",
            "resource_id": "script-abc",
            "execution_id": "exec-1",
        }
        warden_http.post = AsyncMock(return_value=mock_response)
    return warden_http


def _make_worker(
    valkey: AsyncMock | None = None,
    warden_http: AsyncMock | None = None,
    warden_client: AsyncMock | None = None,
    seed_service_token: bool = True,
) -> WorkerLoop:
    """Create a WorkerLoop with mocked dependencies.

    By default the worker's service token is pre-seeded (cached, unexpired) so
    delegated-context resolution does not attempt service-token acquisition —
    exercising the delegated call in isolation. Pass
    ``seed_service_token=False`` to test the acquisition path itself.
    """
    if valkey is None:
        valkey = _make_valkey()
    config = EntmootConfig()
    worker = WorkerLoop(
        valkey_client=valkey,
        agent_store=AsyncMock(),
        xylem_client=MagicMock(),
        config=config,
        consumer_name="test-worker",
        warden_http=warden_http,
        warden_client=warden_client,
    )
    if seed_service_token:
        import time as _time  # noqa: PLC0415

        worker._service_token = "service-token"
        worker._service_token_acquired_at = _time.time()
    return worker


class TestResolveDelegatedContext:
    """Test _resolve_delegated_context method."""

    @pytest.mark.asyncio
    async def test_successful_resolution(self):
        warden_http = _make_warden_http(token="fresh-jwt")
        worker = _make_worker(warden_http=warden_http)
        delegated = _make_delegated_context()

        result = await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is not None
        assert isinstance(result, RequestContext)
        assert result.auth_token == "fresh-jwt"
        assert result.principal_id == "user-123"
        assert result.workspace_id == "ws-test"
        assert result.is_delegated is True
        assert result.delegate_id == "entmoot-scheduler"
        assert result.principal_type == "user"
        assert "read" in result.scopes
        # The run's id rides on the context so it propagates downstream, where
        # Warden audits each decision under this run rather than a per-call id.
        assert result.execution_id == "exec-1"

    @pytest.mark.asyncio
    async def test_warden_403_returns_none(self):
        warden_http = _make_warden_http(status_code=403)
        worker = _make_worker(warden_http=warden_http)
        delegated = _make_delegated_context()

        result = await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_warden_connection_error_returns_none(self):
        warden_http = _make_warden_http(error=Exception("connection refused"))
        worker = _make_worker(warden_http=warden_http)
        delegated = _make_delegated_context()

        result = await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_invalid_json_returns_none(self):
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http)

        result = await worker._resolve_delegated_context(
            "exec-1",
            "not-valid-json",
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_no_warden_client_returns_none(self):
        worker = _make_worker(warden_http=None)
        delegated = _make_delegated_context()

        result = await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_posts_principal_and_workspace_to_warden(self):
        """The scheduled-execution call names the owner + workspace, not a grant.

        Authority is DERIVED at run time: Warden mints a token acting as the
        schedule's declared owner, authorized against that owner's current
        membership in the (active) workspace. There is no persisted grant to
        present, so the body carries principal_id + workspace_id (plus the scopes
        and the resource binding), never a grant.
        """
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http)
        delegated = _make_delegated_context()

        await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        warden_http.post.assert_awaited_once()
        call_args = warden_http.post.call_args
        assert call_args.args[0] == "/api/v1/executions/scheduled"
        body = call_args.kwargs["json"]
        assert not any("grant" in key for key in body)
        assert body["principal_id"] == "user-123"
        assert body["workspace_id"] == "ws-test"
        assert body["scopes"] == ["read", "execute"]
        assert body["resource_type"] == "script"
        assert body["resource_id"] == "script-abc"

    @pytest.mark.asyncio
    async def test_the_run_id_is_sent_with_the_mint_request(self):
        """The service credential and the run id arrive together.

        The worker authenticates this call as itself and gets back a token that
        acts as the OWNER. Sending the run id means Warden stamps it into that
        token, so every authorization decision the run makes is audited under
        one run, attributed to the owner, with the scheduler as the delegate.
        Without it each decision mints its own id and nothing joins the rows
        back to the run the service identity started.
        """
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http)
        delegated = _make_delegated_context()

        await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        body = warden_http.post.call_args.kwargs["json"]
        assert body["execution_id"] == "exec-1"

    @pytest.mark.asyncio
    async def test_a_token_bound_to_another_run_is_rejected(self):
        """A token minted for a different run would mis-attribute this one."""
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http)
        warden_http.post.return_value.json.return_value["execution_id"] = "exec-other"
        delegated = _make_delegated_context()

        result = await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_a_warden_that_does_not_echo_the_run_id_still_resolves(self):
        """Rolling-deploy tolerance: an absent echo is not a mismatch.

        A Warden from the previous release ignores the field, and the run then
        audits as it did before. Refusing to start would take every schedule
        down for the length of the deploy.
        """
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http)
        del warden_http.post.return_value.json.return_value["execution_id"]
        delegated = _make_delegated_context()

        result = await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is not None
        assert result.execution_id == "exec-1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "field,value",
        [
            ("resource_type", "dataset"),
            ("resource_id", "other-script"),
            ("workspace_id", "ws-other"),
            ("principal_id", "user-999"),
            ("delegate_id", "someone-else"),
            ("scopes", ["read", "execute", "write"]),
        ],
    )
    async def test_context_not_bound_to_payload_is_rejected(self, field, value):
        """A stored context that does not match its own job is never resolved.

        The context is the durable authority for an unattended run, so before
        Warden is ever called the worker checks it is bound to exactly this
        script/workspace/owner/delegate and the read+execute scopes. Any drift
        (a tampered or stale row) is refused without a network hop.
        """
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http)
        delegated = _make_delegated_context().model_copy(update={field: value})

        result = await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is None
        warden_http.post.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_warden_identity_mismatch_is_rejected(self):
        """A minted identity that disagrees with the stored context is refused.

        Even after a 200, the worker re-checks that Warden minted a token for the
        SAME owner/workspace/delegate/resource the context declares; a mismatch
        means the token would run as the wrong identity, so the run is dropped.
        """
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http)
        # Warden returns a token for a different principal than the context names.
        warden_http.post.return_value.json.return_value["principal_id"] = "user-999"
        delegated = _make_delegated_context()

        result = await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_delegated_call_carries_service_authorization(self):
        """The worker authenticates the delegated call as a service — without
        the Authorization header Warden rejects the request as missing-auth
        (HTTP 422). Regression for the scheduler→worker execution path."""
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http)
        delegated = _make_delegated_context()

        await worker._resolve_delegated_context(
            "exec-1",
            delegated.model_dump_json(),
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
        )

        headers = warden_http.post.call_args.kwargs["headers"]
        assert headers["Authorization"] == "Bearer service-token"

    @pytest.mark.asyncio
    async def test_missing_service_token_returns_none(self):
        """If the worker cannot acquire a service token, it skips the job
        rather than calling Warden unauthenticated."""
        warden_http = _make_warden_http()
        worker = _make_worker(warden_http=warden_http, seed_service_token=False)
        delegated = _make_delegated_context()

        with patch.object(
            worker, "_get_service_token", new_callable=AsyncMock, return_value=None
        ):
            result = await worker._resolve_delegated_context(
                "exec-1",
                delegated.model_dump_json(),
                script_id="script-abc",
                workspace_id="ws-test",
                user_id="user-123",
            )

        assert result is None
        warden_http.post.assert_not_awaited()


class TestGetServiceToken:
    """Test the worker's service-token acquisition + caching."""

    @pytest.mark.asyncio
    async def test_acquires_service_token_via_warden_sa(self):
        """Acquires a service token from Warden using the pod's ServiceAccount
        (no IdP client secret) — secret-free TokenReview-backed minting."""
        warden_client = AsyncMock()
        warden_client.acquire_service_token = AsyncMock(return_value="svc-exec-token")
        worker = _make_worker(warden_client=warden_client, seed_service_token=False)

        token = await worker._get_service_token()

        assert token == "svc-exec-token"
        warden_client.acquire_service_token.assert_awaited_once_with(
            scopes=["worker:execute"], workspace_id="system"
        )

    @pytest.mark.asyncio
    async def test_caches_token_across_calls(self):
        warden_client = AsyncMock()
        warden_client.acquire_service_token = AsyncMock(return_value="svc-exec-token")
        worker = _make_worker(warden_client=warden_client, seed_service_token=False)

        t1 = await worker._get_service_token()
        t2 = await worker._get_service_token()

        assert t1 == t2 == "svc-exec-token"
        # Second call served from cache — Warden is hit only once.
        warden_client.acquire_service_token.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_acquisition_failure_returns_none(self):
        warden_client = AsyncMock()
        warden_client.acquire_service_token = AsyncMock(
            side_effect=Exception("warden unreachable")
        )
        worker = _make_worker(warden_client=warden_client, seed_service_token=False)

        token = await worker._get_service_token()

        assert token is None

    @pytest.mark.asyncio
    async def test_no_warden_client_returns_none(self):
        """Without a WardenClient the worker cannot mint a token (fail closed)."""
        worker = _make_worker(warden_client=None, seed_service_token=False)
        assert await worker._get_service_token() is None


class TestProcessScriptJobDelegated:
    """Test _process_script_job with delegated_context field."""

    def _make_script_fields(
        self,
        execution_id: str = "exec-1",
        delegated_context: DelegatedRequestContext | None = None,
        request_context: RequestContext | None = None,
    ) -> dict[str, str]:
        """Build Valkey stream fields for a script job."""
        payload = _make_script_payload(execution_id=execution_id)
        if request_context is not None:
            payload = ScriptJobPayload(
                execution_id=execution_id,
                script_id=payload.script_id,
                workspace_id=payload.workspace_id,
                user_id=payload.user_id,
                request_context=request_context.model_dump_json(),
            )
        fields: dict[str, str] = {
            "job_type": "script",
            "execution_id": execution_id,
            "payload": payload.model_dump_json(),
        }
        if delegated_context is not None:
            fields["delegated_context"] = delegated_context.model_dump_json()
        return fields

    @pytest.mark.asyncio
    async def test_delegated_context_resolves_and_executes(self):
        """Script job with delegated_context resolves via Warden and runs."""
        valkey = _make_valkey()
        warden_http = _make_warden_http(token="delegated-jwt")
        worker = _make_worker(valkey=valkey, warden_http=warden_http)
        delegated = _make_delegated_context()

        fields = self._make_script_fields(delegated_context=delegated)

        with (
            patch.object(
                worker, "_ensure_and_start", new_callable=AsyncMock
            ) as mock_ensure,
            patch.object(worker, "_create_executor") as mock_create_exec,
            patch.object(worker, "_finalize", new_callable=AsyncMock),
            patch(
                "fangorn.entmoot.application.worker.set_request_context"
            ) as mock_set_ctx,
        ):
            mock_lifecycle = AsyncMock()
            mock_lifecycle.cancellation_token = MagicMock()
            mock_ensure.return_value = mock_lifecycle

            mock_executor = AsyncMock()
            mock_executor.run = AsyncMock()
            mock_executor.close = MagicMock()  # close() is sync (per-job pool release)
            mock_create_exec.return_value = mock_executor

            # Scripts come from the local store now (no xylem hop). Raising here
            # short-circuits the job before execution, which is all these
            # delegation-auth assertions need.
            worker._script_store = AsyncMock()
            worker._script_store.get = AsyncMock(
                side_effect=Exception("skip script fetch for test")
            )

            await worker._process_script_job("msg-1", fields, fields["payload"])

        # Warden was called for delegation
        warden_http.post.assert_awaited_once()
        # set_request_context was called with the resolved context
        mock_set_ctx.assert_called()
        ctx_arg = mock_set_ctx.call_args.args[0]
        if ctx_arg is not None:
            assert ctx_arg.auth_token == "delegated-jwt"
            assert ctx_arg.is_delegated is True

    @pytest.mark.asyncio
    async def test_fallback_to_request_context(self):
        """Script job without delegated_context uses request_context."""
        valkey = _make_valkey()
        worker = _make_worker(valkey=valkey)
        ctx = _make_context(auth_token="interactive-jwt")

        fields = self._make_script_fields(request_context=ctx)

        with (
            patch.object(
                worker, "_ensure_and_start", new_callable=AsyncMock
            ) as mock_ensure,
            patch.object(worker, "_create_executor") as mock_create_exec,
            patch.object(worker, "_finalize", new_callable=AsyncMock),
            patch(
                "fangorn.entmoot.application.worker.set_request_context"
            ) as mock_set_ctx,
        ):
            mock_lifecycle = AsyncMock()
            mock_lifecycle.cancellation_token = MagicMock()
            mock_ensure.return_value = mock_lifecycle

            mock_executor = AsyncMock()
            mock_executor.run = AsyncMock()
            mock_executor.close = MagicMock()  # close() is sync (per-job pool release)
            mock_create_exec.return_value = mock_executor

            worker._script_store = AsyncMock()
            worker._script_store.get = AsyncMock(
                side_effect=Exception("skip script fetch for test")
            )

            await worker._process_script_job("msg-2", fields, fields["payload"])

        mock_set_ctx.assert_called()
        ctx_arg = mock_set_ctx.call_args.args[0]
        if ctx_arg is not None:
            assert ctx_arg.auth_token == "interactive-jwt"

    @pytest.mark.asyncio
    async def test_no_context_at_all_is_rejected(self):
        """Script job with neither delegated_context nor request_context is rejected."""
        valkey = _make_valkey()
        worker = _make_worker(valkey=valkey)

        payload = _make_script_payload()
        payload_json = payload.model_dump_json()
        fields = {
            "job_type": "script",
            "execution_id": "exec-no-ctx",
            "payload": payload_json,
        }

        await worker._process_script_job("msg-3", fields, payload_json)

        valkey.xack.assert_awaited_once_with(JOB_STREAM, CONSUMER_GROUP, "msg-3")

    @pytest.mark.asyncio
    async def test_failed_delegation_acks_message(self):
        """Failed Warden delegation still ACKs the message."""
        valkey = _make_valkey()
        warden_http = _make_warden_http(status_code=403)
        worker = _make_worker(valkey=valkey, warden_http=warden_http)
        delegated = _make_delegated_context()

        fields = self._make_script_fields(delegated_context=delegated)

        await worker._process_script_job("msg-4", fields, fields["payload"])

        valkey.xack.assert_awaited_once_with(JOB_STREAM, CONSUMER_GROUP, "msg-4")

    @pytest.mark.asyncio
    async def test_the_mint_runs_inside_the_job_span(self, span_exporter):
        """The call that decides the schedule's fate is traced with the run.

        The mint is an authorized call that can be refused, and the refusal is
        what triggers auto-suspend. Resolving the identity before the span
        opened put the two halves of that story in two traces: the httpx span
        for the deny landed as a separate root, and the error logs carried no
        execution_id or workspace_id.
        """
        valkey = _make_valkey()
        warden_http = _make_warden_http(status_code=403)
        observed: dict[str, str] = {}
        denied = warden_http.post.return_value

        async def _capture(*args, **kwargs):
            observed["span"] = trace.get_current_span().name
            return denied

        warden_http.post = AsyncMock(side_effect=_capture)
        worker = _make_worker(valkey=valkey, warden_http=warden_http)
        fields = self._make_script_fields(delegated_context=_make_delegated_context())

        await worker._process_script_job("msg-span", fields, fields["payload"])

        assert observed["span"] == "entmoot.worker.script"
        # And the deny plus the retirement it caused share that one span.
        spans = [
            s for s in span_exporter.get_finished_spans() if s.name.endswith("script")
        ]
        assert len(spans) == 1, [s.name for s in spans]
        assert spans[0].attributes["fangorn.execution_id"] == "exec-1"
        assert spans[0].attributes["fangorn.workspace_id"] == "ws-test"


class TestFailedRunTerminalBranch:
    """A failed script run must not be recorded as a completed run.

    Guards the worker terminal-status branch: a regression that reported a
    failed run as completed would stamp a false last-run on the script (and,
    pre-cutover, fired alerts), and every helper-level test would still pass.
    Alerts are no longer evaluated here — a script declares its own state during
    the run — so this asserts the run-telemetry gate that remains.
    """

    def _script_fields(self, execution_id: str = "exec-failed") -> dict[str, str]:
        ctx = _make_context(auth_token="jwt")
        payload = ScriptJobPayload(
            execution_id=execution_id,
            script_id="script-abc",
            workspace_id="ws-test",
            user_id="user-123",
            request_context=ctx.model_dump_json(),
        )
        return {
            "job_type": "script",
            "execution_id": execution_id,
            "payload": payload.model_dump_json(),
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "terminal_status,run_recorded",
        [("failed", False), ("completed", True)],
    )
    async def test_mark_run_gated_on_terminal_status(
        self, terminal_status: str, run_recorded: bool
    ) -> None:
        valkey = _make_valkey()
        worker = _make_worker(valkey=valkey)
        fields = self._script_fields()

        # A persistence whose terminal status is the parametrized value, as if
        # the executor had finished with that outcome.
        fake_persistence = MagicMock()
        fake_persistence.terminal_status = terminal_status
        fake_persistence.terminal_metadata = {}
        fake_persistence.handle = MagicMock()

        with (
            patch.object(worker, "_ensure_and_start", new_callable=AsyncMock) as ens,
            patch.object(worker, "_create_executor") as mk_exec,
            patch.object(worker, "_finalize", new_callable=AsyncMock),
            patch(
                "fangorn.entmoot.application.worker.EventPersistence",
                return_value=fake_persistence,
            ),
            patch("fangorn.entmoot.application.worker.EventBuffer") as mk_buffer,
            patch("fangorn.entmoot.application.worker.set_request_context"),
        ):
            lifecycle = AsyncMock()
            lifecycle.cancellation_token = MagicMock()
            ens.return_value = lifecycle

            executor = AsyncMock()
            executor.run = AsyncMock()
            executor.close = MagicMock()  # close() is sync (per-job pool release)
            mk_exec.return_value = executor

            buffer = AsyncMock()
            buffer.initialize = AsyncMock()
            mk_buffer.return_value = buffer

            # The store returns a Script so the job reaches the executor +
            # terminal-status branch under test.
            worker._script_store = AsyncMock()
            worker._script_store.get = AsyncMock(
                return_value=Script(
                    id="script-abc",
                    workspace_id="ws-test",
                    name="p",
                    code="pass",
                    sdk_scopes=["data"],
                )
            )

            await worker._process_script_job("msg-p", fields, fields["payload"])

        if run_recorded:
            # Local write — no service token, because there is no service to
            # authenticate to. A token-mint failure used to skip the stamp
            # silently and leave the viewport showing a stale "last run".
            worker._script_store.mark_run.assert_awaited_once_with(
                "ws-test", "script-abc", "exec-failed"
            )
        else:
            worker._script_store.mark_run.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "terminal_status,expect_failed",
        [("completed", False), ("failed", True), ("error", True)],
    )
    async def test_clean_run_is_not_reported_as_failed(
        self, terminal_status: str, expect_failed: bool
    ) -> None:
        """A successful scheduled run must NOT be flagged failed.

        Regression: the "Script run FAILED" log + failed activity event lived in
        the ``else`` of ``if error_msg is None and is_failure_status(...)``. That
        compound is False for a clean run (no exception, terminal_status
        "completed"), so the else fired on EVERY success — spamming a bogus
        failure warning and publishing a failed ScheduledExecutionCompletedEvent,
        which surfaced working monitors as failing on every cron tick. The
        failure signal must be gated on error_msg being set, i.e. the run either
        raised or reported a failing terminal status.

        We assert on the error_msg _finalize receives (4th positional arg) and on
        the status of the published ScheduledExecutionCompletedEvent, since those
        are what the record, the UI, and the notification feed read.
        """
        valkey = _make_valkey()
        worker = _make_worker(valkey=valkey)
        fields = self._script_fields()

        fake_persistence = MagicMock()
        fake_persistence.terminal_status = terminal_status
        fake_persistence.terminal_metadata = {}
        fake_persistence.handle = MagicMock()

        with (
            patch.object(worker, "_ensure_and_start", new_callable=AsyncMock) as ens,
            patch.object(worker, "_create_executor") as mk_exec,
            patch.object(worker, "_finalize", new_callable=AsyncMock) as fin,
            patch(
                "fangorn.entmoot.application.worker.EventPersistence",
                return_value=fake_persistence,
            ),
            patch("fangorn.entmoot.application.worker.EventBuffer") as mk_buffer,
            patch("fangorn.entmoot.application.worker.set_request_context"),
        ):
            lifecycle = AsyncMock()
            lifecycle.cancellation_token = MagicMock()
            ens.return_value = lifecycle

            executor = AsyncMock()
            executor.run = AsyncMock()
            executor.close = MagicMock()
            mk_exec.return_value = executor

            buffer = AsyncMock()
            buffer.initialize = AsyncMock()
            mk_buffer.return_value = buffer

            worker._script_store = AsyncMock()
            worker._script_store.get = AsyncMock(
                return_value=Script(
                    id="script-abc",
                    workspace_id="ws-test",
                    name="p",
                    code="pass",
                    sdk_scopes=["data"],
                )
            )

            await worker._process_script_job("msg-p", fields, fields["payload"])

        # _finalize's 4th positional arg is error_msg — None iff the run was clean.
        assert fin.await_count == 1
        error_msg_arg = fin.await_args.args[3]
        if expect_failed:
            assert error_msg_arg is not None, (
                f"a {terminal_status} run must reach _finalize with an error_msg"
            )
        else:
            assert error_msg_arg is None, (
                "a completed run must reach _finalize with error_msg=None — not be "
                "reported as failed"
            )

    @pytest.mark.asyncio
    async def test_finalize_receives_the_run_duration(self) -> None:
        """The script job must pass its wall-clock into _finalize.

        Without it _finalize took its ``duration_ms=0`` default, so the lifecycle
        hash said "0ms" and every reader of it — GET /executions/{id}/status,
        scripts.invoke's ScriptRunResult, and the viewport's run detail — showed
        0ms while the execution RECORD (built from the terminal event metadata)
        had the real duration. Two sources, two answers.
        """
        valkey = _make_valkey()
        worker = _make_worker(valkey=valkey)
        fields = self._script_fields(execution_id="exec-dur")

        fake_persistence = MagicMock()
        fake_persistence.terminal_status = "completed"
        fake_persistence.terminal_metadata = {}
        fake_persistence.handle = MagicMock()

        with (
            patch.object(worker, "_ensure_and_start", new_callable=AsyncMock) as ens,
            patch.object(worker, "_create_executor") as mk_exec,
            patch.object(worker, "_finalize", new_callable=AsyncMock) as fin,
            patch(
                "fangorn.entmoot.application.worker.EventPersistence",
                return_value=fake_persistence,
            ),
            patch("fangorn.entmoot.application.worker.EventBuffer") as mk_buffer,
            patch("fangorn.entmoot.application.worker.set_request_context"),
        ):
            lifecycle = AsyncMock()
            lifecycle.cancellation_token = MagicMock()
            ens.return_value = lifecycle

            executor = AsyncMock()
            executor.run = AsyncMock()
            executor.close = MagicMock()
            mk_exec.return_value = executor

            buffer = AsyncMock()
            buffer.initialize = AsyncMock()
            mk_buffer.return_value = buffer

            worker._script_store = AsyncMock()
            worker._script_store.get = AsyncMock(
                return_value=Script(
                    id="script-abc",
                    workspace_id="ws-test",
                    name="p",
                    code="pass",
                    sdk_scopes=["data"],
                )
            )

            await worker._process_script_job("msg-dur", fields, fields["payload"])

        fin.assert_awaited_once()
        duration = fin.await_args.kwargs.get("duration_ms")
        assert isinstance(duration, int), (
            f"_finalize must receive an int duration_ms, got {duration!r}"
        )
