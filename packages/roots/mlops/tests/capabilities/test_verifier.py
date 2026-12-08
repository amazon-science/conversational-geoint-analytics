"""Tests for :class:`KServeEndpointVerifier`.

Covers cache semantics and the ``verify_belongs_to`` gate. Real K8s
API calls are mocked — all we care about here is that we:

    * cache label lookups per-endpoint for ``cache_ttl_s``
    * treat a missing / empty ``fangorn.mlops/workspace-id`` label as
      a verification failure (we only invoke against ISVCs whose owner
      is explicit)
    * treat a mismatched label as a verification failure
    * invalidate the cache when asked so a re-registered ISVC isn't
      served from a stale label
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from fangorn.roots.mlops.capabilities.clients.verifier import (
    EndpointVerificationError,
    KServeEndpointVerifier,
)


def _patch_client(verifier: KServeEndpointVerifier, body: dict, status: int = 200):
    """Install a mocked httpx client onto the verifier."""
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status
    resp.raise_for_status = MagicMock(
        side_effect=(
            httpx.HTTPStatusError(
                "err",
                request=httpx.Request("GET", "http://x"),
                response=httpx.Response(
                    status, request=httpx.Request("GET", "http://x")
                ),
            )
            if status >= 400
            else None
        )
    )
    resp.json.return_value = body
    client = MagicMock()
    client.get = AsyncMock(return_value=resp)
    verifier._client = client
    return client


class TestGetWorkspaceId:
    @pytest.mark.asyncio
    async def test_reads_fangorn_mlops_workspace_id_label(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(
            v,
            {
                "metadata": {
                    "name": "mlops-serve-classify-weather",
                    "labels": {"fangorn.mlops/workspace-id": "ws-abc"},
                }
            },
        )

        ws = await v.get_workspace_id("mlops-serve-classify-weather")
        assert ws == "ws-abc"

    @pytest.mark.asyncio
    async def test_missing_label_returns_none(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(v, {"metadata": {"name": "ep", "labels": {}}})
        assert await v.get_workspace_id("ep") is None

    @pytest.mark.asyncio
    async def test_empty_label_returns_none(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(
            v,
            {"metadata": {"labels": {"fangorn.mlops/workspace-id": ""}}},
        )
        assert await v.get_workspace_id("ep") is None

    @pytest.mark.asyncio
    async def test_404_propagates_after_retry(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        client = _patch_client(v, {}, status=404)
        with pytest.raises(httpx.HTTPStatusError):
            await v.get_workspace_id("ep")
        assert client.get.await_count == 2

    @pytest.mark.asyncio
    async def test_404_retry_succeeds_on_second_attempt(self):
        """Transient 404 (K8s reconciliation) resolves on retry."""
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        ok_resp = MagicMock(spec=httpx.Response)
        ok_resp.status_code = 200
        ok_resp.raise_for_status = MagicMock(return_value=None)
        ok_resp.json.return_value = {
            "metadata": {"labels": {"fangorn.mlops/workspace-id": "ws-X"}}
        }
        not_found_resp = MagicMock(spec=httpx.Response)
        not_found_resp.status_code = 404
        client = MagicMock()
        client.get = AsyncMock(side_effect=[not_found_resp, ok_resp])
        v._client = client

        ws = await v.get_workspace_id("ep")
        assert ws == "ws-X"
        assert client.get.await_count == 2

    @pytest.mark.asyncio
    async def test_cache_hits_do_not_call_k8s_again(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        client = _patch_client(
            v, {"metadata": {"labels": {"fangorn.mlops/workspace-id": "ws-A"}}}
        )

        await v.get_workspace_id("ep")
        await v.get_workspace_id("ep")
        await v.get_workspace_id("ep")

        assert client.get.await_count == 1

    @pytest.mark.asyncio
    async def test_invalidate_drops_the_cached_entry(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        client = _patch_client(
            v, {"metadata": {"labels": {"fangorn.mlops/workspace-id": "ws-A"}}}
        )

        await v.get_workspace_id("ep")
        v.invalidate("ep")
        await v.get_workspace_id("ep")

        assert client.get.await_count == 2


class TestVerifyBelongsTo:
    @pytest.mark.asyncio
    async def test_match_returns_silently(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(
            v, {"metadata": {"labels": {"fangorn.mlops/workspace-id": "ws-A"}}}
        )
        # No exception → pass.
        await v.verify_belongs_to("ep", "ws-A")

    @pytest.mark.asyncio
    async def test_mismatch_raises(self):
        """The serving infrastructure drifted from the registered
        capability — refuse to serve."""
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(
            v, {"metadata": {"labels": {"fangorn.mlops/workspace-id": "ws-B"}}}
        )
        with pytest.raises(EndpointVerificationError, match="ws-B"):
            await v.verify_belongs_to("ep", "ws-A")

    @pytest.mark.asyncio
    async def test_absent_label_raises(self):
        """No label → we don't know the owner → refuse. This is the
        fail-closed half of the gate; a silently unlabeled ISVC could
        come from anywhere."""
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(v, {"metadata": {"labels": {}}})
        with pytest.raises(EndpointVerificationError):
            await v.verify_belongs_to("ep", "ws-A")

    @pytest.mark.asyncio
    async def test_404_wraps_into_verification_error(self):
        """If the ISVC doesn't exist after retry, we surface the
        verification failure through our own exception type rather
        than leaking the raw K8s API error."""
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(v, {}, status=404)
        with pytest.raises(EndpointVerificationError, match="404"):
            await v.verify_belongs_to("ep", "ws-A")


class TestIsReady:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "body", "ready"),
        [
            (
                200,
                {"status": {"conditions": [{"type": "Ready", "status": "True"}]}},
                True,
            ),
            (
                200,
                {"status": {"conditions": [{"type": "Ready", "status": "False"}]}},
                False,
            ),
            (200, {"status": {}}, False),
            (404, {}, False),
        ],
        ids=["ready", "not-ready", "no-conditions", "gone"],
    )
    async def test_reads_the_ready_condition(self, status, body, ready):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(v, body, status=status)

        assert await v.is_ready("ep") is ready

    @pytest.mark.asyncio
    async def test_an_api_error_raises(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(v, {}, status=500)

        with pytest.raises(httpx.HTTPStatusError):
            await v.is_ready("ep")


class TestIsvcExists:
    @pytest.mark.asyncio
    async def test_present_isvc_returns_true(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(v, {"metadata": {"name": "ep"}}, status=200)
        assert await v.isvc_exists("ep") is True

    @pytest.mark.asyncio
    async def test_absent_isvc_returns_false(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(v, {}, status=404)
        assert await v.isvc_exists("ep") is False

    @pytest.mark.asyncio
    async def test_transport_error_assumes_present(self):
        # A K8s API hiccup must not mask a present-but-broken endpoint —
        # err on the side of "exists" so register fails loudly rather than
        # registering a possibly-CrashLooping capability.
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        client = MagicMock()
        client.get = AsyncMock(
            side_effect=httpx.ConnectError(
                "boom", request=httpx.Request("GET", "http://x")
            )
        )
        v._client = client
        assert await v.isvc_exists("ep") is True


class TestListings:
    """The endpoint reaper's two reads, each one paged listing."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method", "path", "selector"),
        [
            (
                "list_managed_inference_services",
                "/apis/serving.kserve.io/v1beta1/namespaces/fangorn-mlops"
                "/inferenceservices",
                "app.kubernetes.io/managed-by=fangorn-mlops",
            ),
            (
                "list_predictor_pods",
                "/api/v1/namespaces/fangorn-mlops/pods",
                "serving.kserve.io/inferenceservice",
            ),
        ],
        ids=["inference-services", "predictor-pods"],
    )
    async def test_lists_every_page_with_its_selector(self, method, path, selector):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        pages = [
            {"items": [{"metadata": {"name": "a"}}], "metadata": {"continue": "t"}},
            {"items": [{"metadata": {"name": "b"}}], "metadata": {}},
        ]
        client = _patch_client(v, {})
        client.get.return_value.json.side_effect = pages

        items = await getattr(v, method)()

        assert [i["metadata"]["name"] for i in items] == ["a", "b"]
        (url,), kwargs = client.get.call_args_list[0]
        assert url == path
        assert kwargs["params"]["labelSelector"] == selector


class TestServedModelUri:
    @pytest.mark.parametrize(
        "body, status, expected",
        [
            (
                {
                    "metadata": {
                        "annotations": {"fangorn.deploy/model-uri": "models:/m/3"}
                    }
                },
                200,
                "models:/m/3",
            ),
            ({"metadata": {"annotations": {}}}, 200, None),
            ({}, 404, None),
        ],
        ids=["stamped", "unstamped", "absent"],
    )
    async def test_reads_the_model_deploy_stamped(self, body, status, expected):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        _patch_client(v, body, status)

        assert await v.served_model_uri("ep-1") == expected


class TestServingImages:
    async def test_lists_each_ready_containers_digest_once(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")

        def pod(ready: bool, image_id: str) -> dict:
            return {
                "status": {
                    "containerStatuses": [
                        {
                            "name": "kserve-container",
                            "image": "sklearn:1",
                            "imageID": image_id,
                            "ready": ready,
                        }
                    ]
                }
            }

        client = _patch_client(v, {})
        client.get.return_value.json.side_effect = [
            {
                "items": [
                    pod(True, "sha256:a"),
                    pod(True, "sha256:a"),
                    pod(False, "sha256:b"),
                    pod(True, ""),
                ],
                "metadata": {},
            }
        ]

        images = await v.serving_images("ep-1")

        assert images == [
            {
                "container": "kserve-container",
                "image": "sklearn:1",
                "image_id": "sha256:a",
            }
        ]
        (_,), kwargs = client.get.call_args_list[0]
        assert kwargs["params"]["labelSelector"] == (
            "serving.kserve.io/inferenceservice=ep-1"
        )


class TestDeleteInferenceService:
    """delete_inference_service tears down an ISVC, guarded by workspace label."""

    def _patch_get_and_delete(self, verifier, *, label_ws, delete_status=200):
        """Mock the verifier's client: GET returns the workspace label; DELETE
        returns delete_status."""
        get_resp = MagicMock(spec=httpx.Response)
        get_resp.status_code = 200
        get_resp.raise_for_status = MagicMock(return_value=None)
        get_resp.json.return_value = {
            "metadata": {"labels": {"fangorn.mlops/workspace-id": label_ws}}
        }
        del_resp = MagicMock(spec=httpx.Response)
        del_resp.status_code = delete_status
        del_resp.raise_for_status = MagicMock(
            side_effect=(
                httpx.HTTPStatusError(
                    "err",
                    request=httpx.Request("DELETE", "http://x"),
                    response=httpx.Response(
                        delete_status, request=httpx.Request("DELETE", "http://x")
                    ),
                )
                if delete_status >= 400
                else None
            )
        )
        client = MagicMock()
        client.get = AsyncMock(return_value=get_resp)
        client.delete = AsyncMock(return_value=del_resp)
        verifier._client = client
        return client

    @pytest.mark.asyncio
    async def test_deletes_when_workspace_matches(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        client = self._patch_get_and_delete(v, label_ws="ws-A")
        deleted = await v.delete_inference_service("ep-1", "ws-A")
        assert deleted is True
        client.delete.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_refuses_on_workspace_mismatch(self):
        from fangorn.roots.mlops.capabilities.clients.verifier import (
            EndpointVerificationError,
        )

        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        client = self._patch_get_and_delete(v, label_ws="ws-OTHER")
        with pytest.raises(EndpointVerificationError):
            await v.delete_inference_service("ep-1", "ws-A")
        # Never issued the DELETE against another workspace's endpoint.
        client.delete.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_already_absent_returns_false(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        self._patch_get_and_delete(v, label_ws="ws-A", delete_status=404)
        # 404 on delete is idempotent success (already gone) → False, no raise.
        assert await v.delete_inference_service("ep-1", "ws-A") is False

    @pytest.mark.asyncio
    async def test_the_reaper_deletes_another_workspaces_endpoint(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        client = self._patch_get_and_delete(v, label_ws="ws-OTHER")

        assert await v.reap_inference_service("ep-1") is True
        client.delete.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_delete_a_finalizer_wedges_is_unblocked(self):
        v = KServeEndpointVerifier(namespace="fangorn-mlops")
        client = self._patch_get_and_delete(v, label_ws="ws-A")
        client.get.return_value.json.return_value["metadata"].update(
            finalizers=["inferenceservice.finalizers"],
            deletionTimestamp="2026-01-01T00:00:00Z",
        )
        client.patch = AsyncMock(return_value=MagicMock(status_code=200))

        assert await v.delete_inference_service("ep-1", "ws-A") is True

        _, kwargs = client.patch.await_args
        assert b'"finalizers":[]' in kwargs["content"]
