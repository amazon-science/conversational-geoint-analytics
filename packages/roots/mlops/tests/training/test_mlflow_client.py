"""Tests for MLflowClient's HTTP contract, via a mocked transport.

Most of this client is thin delegation to the MLflow REST API and is
covered through its consumers. Two methods are not, and both are load-
bearing for the deploy path's artifact resolution:

* ``get_model_version`` maps 404 to ``None`` rather than raising.
  ``model_resolver._version_source`` treats that ``None`` as a routine
  "no source recorded" and falls through to the artifact diagnostic. If
  a regression made this raise on 404 instead, the "download URI held no
  model, try ``source``" fallback would become a hard failure — and no
  test that mocks the client could notice, because the mock would still
  return ``None``.
* ``get_model_version_download_uri`` defaults a missing ``artifact_uri``
  to ``""``. The resolver drops empty candidates during ranking, so
  ``""`` is routine; ``None`` would not be.

Both are pinned here against real ``httpx`` responses so the contract is
checked, not assumed.
"""

import json
from unittest.mock import patch

import httpx
import pytest

from fangorn.roots.mlops.training.clients.mlflow_client import MLflowClient
from fangorn.roots.mlops.training.models.registry import ModelStage

TRACKING_URI = "http://fangorn-mlflow.fangorn-mlops.svc.cluster.local:5000"

MODEL_VERSION_BODY = {
    "name": "ws-abc__classify_weather",
    "version": "3",
    "creation_timestamp": 1770000000000,
    "last_updated_timestamp": 1770000001000,
    "current_stage": "Production",
    "source": "models:/m-6af1fc3369ee4264b121af6eddb24fa0",
    "run_id": "46b50d52e6d743b28406f59a502e763f",
    "status": "READY",
    "tags": [{"key": "framework", "value": "sklearn"}],
}


def _client_with(handler) -> MLflowClient:
    """Build an ``MLflowClient`` whose transport is ``handler``.

    Patches ``httpx.AsyncClient`` for the duration of construction only —
    the client caches the instance it builds in ``__init__``, so the
    mocked transport survives past the ``with`` block while nothing else
    in the process is affected.
    """
    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def _with_transport(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with patch(
        "fangorn.roots.mlops.training.clients.mlflow_client.httpx.AsyncClient",
        side_effect=_with_transport,
    ):
        return MLflowClient(tracking_uri=TRACKING_URI)


class TestEnsureRegisteredModel:
    """Pre-creating the registered model so training-side registration can't 404.

    A bake-off that registers its winner via the low-level create-version API
    404s (RESOURCE_DOES_NOT_EXIST) when the registered model doesn't exist yet.
    ensure_registered_model creates it up front and is idempotent across runs.
    """

    async def test_creates_the_registered_model(self):
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["body"] = request.content
            return httpx.Response(200, json={"registered_model": {"name": "x"}})

        client = _client_with(handler)
        await client.ensure_registered_model("ws-abc__quake")
        assert seen["path"] == "/api/2.0/mlflow/registered-models/create"
        assert b"ws-abc__quake" in seen["body"]
        await client.close()

    async def test_already_exists_is_idempotent(self):
        client = _client_with(
            lambda r: httpx.Response(
                400, json={"error_code": "RESOURCE_ALREADY_EXISTS"}
            )
        )
        await client.ensure_registered_model("ws-abc__quake")  # must not raise
        await client.close()

    @pytest.mark.parametrize("status", [401, 500, 503])
    async def test_other_errors_raise(self, status: int):
        client = _client_with(lambda r: httpx.Response(status, json={}))
        with pytest.raises(httpx.HTTPStatusError):
            await client.ensure_registered_model("ws-abc__quake")
        await client.close()


class TestGetModelVersion:
    """The 404 → None branch the resolver's fallback depends on."""

    async def test_404_returns_none_rather_than_raising(self):
        client = _client_with(lambda request: httpx.Response(404, json={}))

        assert await client.get_model_version("ws-abc__missing", "1") is None

        await client.close()

    async def test_200_parses_into_model_version(self):
        seen: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["name"] = request.url.params["name"]
            seen["version"] = request.url.params["version"]
            return httpx.Response(200, json={"model_version": MODEL_VERSION_BODY})

        client = _client_with(handler)
        version = await client.get_model_version("ws-abc__classify_weather", "3")

        assert version is not None
        assert version.name == "ws-abc__classify_weather"
        assert version.version == "3"
        assert version.current_stage == ModelStage.PRODUCTION
        assert version.run_id == "46b50d52e6d743b28406f59a502e763f"
        assert version.tags == {"framework": "sklearn"}
        # The measured mlflow==3.13 shape: a logged-model reference, not a
        # storage path. Carried through verbatim so the resolver can
        # discard it as non-S3 rather than hand it to KServe.
        assert version.source == "models:/m-6af1fc3369ee4264b121af6eddb24fa0"

        assert seen["path"] == "/api/2.0/mlflow/model-versions/get"
        assert seen["name"] == "ws-abc__classify_weather"
        assert seen["version"] == "3"

        await client.close()

    @pytest.mark.parametrize("status", [400, 401, 500, 503])
    async def test_non_404_error_raises(self, status: int):
        """Only 404 is "absent" — every other error must surface.

        Swallowing a 500 or a 401 here would let a broken or unauthorized
        registry masquerade as "this version has no source", sending the
        resolver down its fallback path with a misleading diagnostic.
        """
        client = _client_with(lambda request: httpx.Response(status, json={}))

        with pytest.raises(httpx.HTTPStatusError):
            await client.get_model_version("ws-abc__classify_weather", "3")

        await client.close()


class TestGetModelVersionDownloadUri:
    """The empty-string default the resolver's candidate ranking assumes."""

    async def test_returns_artifact_uri(self):
        uri = "s3://bucket/mlflow/1/models/m-6af1fc/artifacts"
        client = _client_with(
            lambda request: httpx.Response(200, json={"artifact_uri": uri})
        )

        assert await client.get_model_version_download_uri("ws-abc__m", "1") == uri

        await client.close()

    async def test_missing_artifact_uri_defaults_to_empty_string(self):
        client = _client_with(lambda request: httpx.Response(200, json={}))

        assert await client.get_model_version_download_uri("ws-abc__m", "1") == ""

        await client.close()

    async def test_error_status_raises(self):
        """No 404 → None branch here: a missing version is a real error.

        Unlike ``get_model_version``, this method has no "absent" case to
        model — the resolver only calls it for a version it has already
        resolved, so a 404 means something is genuinely wrong.
        """
        client = _client_with(lambda request: httpx.Response(404, json={}))

        with pytest.raises(httpx.HTTPStatusError):
            await client.get_model_version_download_uri("ws-abc__m", "1")

        await client.close()


class TestSearchModelVersions:
    async def test_sends_the_filter_and_order_and_parses_versions(self):
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["params"] = request.url.params
            return httpx.Response(200, json={"model_versions": [MODEL_VERSION_BODY]})

        client = _client_with(handler)
        versions = await client.search_model_versions(
            "name = 'ws-abc__classify_weather'",
            max_results=20,
            order_by=["version_number DESC"],
        )
        await client.close()

        assert seen["path"] == "/api/2.0/mlflow/model-versions/search"
        assert seen["params"]["filter"] == "name = 'ws-abc__classify_weather'"
        assert seen["params"]["max_results"] == "20"
        assert seen["params"].get_list("order_by") == ["version_number DESC"]
        assert [(v.version, v.run_id) for v in versions] == [
            ("3", "46b50d52e6d743b28406f59a502e763f")
        ]


class TestSetRunTags:
    async def test_sends_every_tag_in_one_batch(self):
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={})

        client = _client_with(handler)
        await client.set_run_tags("run-4", {"a": "1", "b": "2"})
        await client.close()

        assert seen["path"] == "/api/2.0/mlflow/runs/log-batch"
        assert seen["body"] == {
            "run_id": "run-4",
            "tags": [{"key": "a", "value": "1"}, {"key": "b", "value": "2"}],
        }

    async def test_an_error_status_raises(self):
        client = _client_with(lambda request: httpx.Response(500, json={}))
        with pytest.raises(httpx.HTTPStatusError):
            await client.set_run_tags("run-4", {"a": "1"})
        await client.close()
