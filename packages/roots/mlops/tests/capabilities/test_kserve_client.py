"""Tests for the thin KServe predict client.

Wire-shaping lives in :mod:`fangorn.roots.mlops.common.capability_transport`; the
client itself only constructs the predict URL and sends whatever
``(body, content_type)`` the transport produced. These tests cover
the URL formula and the body/content-type dispatch at the POST
boundary.
"""

from unittest.mock import AsyncMock, MagicMock

import httpcore
import httpx
import pytest

from fangorn.roots.mlops.capabilities.clients.kserve import KServePredictClient

_OK_RESPONSE = (
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: application/json\r\n"
    b"Content-Length: 27\r\n"
    b"\r\n"
    b'{"predictions": ["clear"]}\n'
)


class _FlakyConnectBackend(httpcore.AsyncNetworkBackend):
    """Refuses the first ``failures`` connects, then serves a canned 200.

    Sits under the client's real transport, so the behaviour under test is
    the production client's configuration — not a mock of it.
    """

    def __init__(self, failures: int) -> None:
        self._failures = failures
        self.connects = 0

    async def connect_tcp(self, host, port, timeout=None, **kwargs):
        self.connects += 1
        if self.connects <= self._failures:
            raise httpcore.ConnectError("All connection attempts failed")
        return await httpcore.AsyncMockBackend([_OK_RESPONSE]).connect_tcp(
            host, port, timeout, **kwargs
        )

    async def sleep(self, seconds: float) -> None:
        return None


def _with_backend(
    client: KServePredictClient, backend: httpcore.AsyncNetworkBackend
) -> KServePredictClient:
    client._client._transport._pool._network_backend = backend
    return client


class TestPredictURL:
    def test_formula_matches_raw_deployment_convention(self):
        """The predict URL uses the ISVC name (== endpoint_name) for both
        the Service hostname and the ``/v1/models/{name}`` path segment.

        KServe built-in runtimes default the served model name to the
        ISVC's ``metadata.name`` — passing the MLflow registered-model
        name (``ws-xxx__classifier``) would yield a 404.
        """
        client = KServePredictClient(namespace="fangorn-mlops")
        url = client.predict_url("mlops-serve-predict-x")
        assert url == (
            "http://mlops-serve-predict-x-predictor.fangorn-mlops"
            ".svc.cluster.local/v1/models/mlops-serve-predict-x:predict"
        )

    def test_namespace_is_interpolated(self):
        client = KServePredictClient(namespace="some-ns")
        url = client.predict_url("ep")
        assert "some-ns" in url


class TestPredict:
    @pytest.mark.asyncio
    async def test_json_body_goes_through_json_kwarg(self):
        """``application/json`` (the default) posts via ``json=`` so httpx
        serialises the dict. The body passed is what the transport
        produced — the client does not re-wrap."""
        client = KServePredictClient(namespace="fangorn-mlops")
        fake = MagicMock(spec=httpx.Response)
        fake.raise_for_status = MagicMock()
        fake.headers = {"content-type": "application/json"}
        fake.json.return_value = {"predictions": [0.8, 0.1, 0.1]}
        client._client.post = AsyncMock(return_value=fake)

        result = await client.predict(
            endpoint_name="mlops-serve-ship",
            body={"instances": [{"temp": [22.1]}]},
        )
        assert result == {"predictions": [0.8, 0.1, 0.1]}

        call = client._client.post.await_args
        assert call.args[0].endswith("/v1/models/mlops-serve-ship:predict")
        # The client forwards the transport-built body verbatim.
        assert call.kwargs["json"] == {"instances": [{"temp": [22.1]}]}

    @pytest.mark.asyncio
    async def test_non_json_content_type_goes_through_content_kwarg(self):
        """Non-JSON kinds (``bytes``) must POST raw via ``content=`` with
        an explicit ``Content-Type`` header — otherwise httpx would try
        to JSON-encode the bytes, which fails."""
        client = KServePredictClient(namespace="fangorn-mlops")
        fake = MagicMock(spec=httpx.Response)
        fake.raise_for_status = MagicMock()
        fake.headers = {"content-type": "application/json"}
        fake.json.return_value = {"predictions": ["cat"]}
        client._client.post = AsyncMock(return_value=fake)

        await client.predict(
            endpoint_name="ep",
            body=b"\x00\x01\x02",
            content_type="application/octet-stream",
        )

        call = client._client.post.await_args
        assert call.kwargs["content"] == b"\x00\x01\x02"
        assert call.kwargs["headers"] == {"Content-Type": "application/octet-stream"}

    @pytest.mark.asyncio
    async def test_non_json_response_returns_bytes(self):
        """When the runtime answers with binary, return raw bytes so the
        transport's ``from_wire`` can decide how to encode them for the
        MCP envelope."""
        client = KServePredictClient(namespace="fangorn-mlops")
        fake = MagicMock(spec=httpx.Response)
        fake.raise_for_status = MagicMock()
        fake.headers = {"content-type": "application/octet-stream"}
        fake.content = b"\x01\x02\x03"
        client._client.post = AsyncMock(return_value=fake)

        result = await client.predict(endpoint_name="ep", body={})
        assert result == b"\x01\x02\x03"

    @pytest.mark.asyncio
    async def test_predict_raises_on_http_error(self):
        client = KServePredictClient(namespace="fangorn-mlops")
        fake = MagicMock(spec=httpx.Response)
        fake.status_code = 500
        fake.raise_for_status = MagicMock(
            side_effect=httpx.HTTPStatusError(
                "boom", request=MagicMock(), response=fake
            )
        )
        client._client.post = AsyncMock(return_value=fake)

        with pytest.raises(httpx.HTTPStatusError):
            await client.predict(endpoint_name="ep", body={})


class TestConnectFailure:
    @pytest.mark.asyncio
    async def test_refused_connect_raises_without_retrying(self):
        """Retries belong to the caller's readiness deadline
        (``predict_until_ready``), so the client must not add its own."""
        backend = _FlakyConnectBackend(failures=1)
        client = _with_backend(KServePredictClient(namespace="ns"), backend)

        with pytest.raises(httpx.ConnectError):
            await client.predict(endpoint_name="ep", body={"instances": []})
        assert backend.connects == 1
