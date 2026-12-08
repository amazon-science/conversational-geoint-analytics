"""Canary for the cluster API surface the tests and deploy scripts lean on.

kubectl validates a manifest client-side against the API server's OpenAPI v2
spec, fetched as protobuf. The server aggregates that spec from every
APIService; one serving a malformed spec (metrics-server built by the wrong Go,
see ``docker/third-party/metrics-server/Dockerfile``) turns the protobuf
endpoint into a bare 503, and every ``kubectl create -f`` of a List fails with
"the server is currently unable to handle the request" while everything else
keeps working. Checking it here names the cause before component tests fail on
it one by one.

Run with:
    uv run pytest packages/tests/integration/canary/test_cluster_api.py -v -m canary
"""

import json

import pytest
from fixtures._cluster import run

pytestmark = pytest.mark.canary

_PROBE = {
    "apiVersion": "v1",
    "kind": "List",
    "items": [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "canary-openapi-probe", "namespace": "default"},
            "data": {"probe": "client-side validation only"},
        }
    ],
}


class TestKubectlValidation:
    """kubectl can validate manifests against the cluster's OpenAPI spec."""

    def test_list_manifest_validates_client_side(self) -> None:
        """A List validates against the aggregated OpenAPI v2 spec.

        ``--dry-run=client`` sends nothing to the cluster; it only fetches the
        spec the way every real ``kubectl create -f`` does.
        """
        out = run(
            "kubectl",
            "create",
            "--dry-run=client",
            "-o",
            "name",
            "-f",
            "-",
            stdin=json.dumps(_PROBE),
        )
        assert "configmap/canary-openapi-probe" in out
