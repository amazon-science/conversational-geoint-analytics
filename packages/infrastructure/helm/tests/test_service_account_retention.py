"""The runtime ServiceAccounts outlive a helm rollback or uninstall.

The chart creates `fangorn-platform` in the release namespace and in
`fangorn-mlops`, and `fangorn-predictor` in `fangorn-mlops`. Training Jobs and
InferenceServices that roots-mlops-training creates at runtime run as them, and on EKS
the Pod Identity associations name them. Helm deletes a resource that the
target revision of a rollback lacks, and every resource on uninstall, unless
it carries `helm.sh/resource-policy: keep`. All three must carry it, on EKS
and on k3s.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import (
    TEST_NAMESPACE,
    deep_merge,
    render_aws_env,
    render_local_env,
    service_accounts,
)

MLOPS_ENABLED = {"features": {"mlops": {"enabled": True}}, "mlops": {"enabled": True}}
RUNTIME_ACCOUNTS = [
    (TEST_NAMESPACE, "fangorn-platform"),
    ("fangorn-mlops", "fangorn-platform"),
    ("fangorn-mlops", "fangorn-predictor"),
]
ACCOUNTS_WITH_OPERATOR_ANNOTATIONS = RUNTIME_ACCOUNTS[:2]
OPERATOR_ANNOTATION = {"example.com/owner": "platform-team"}


def _render(scenario: str, overrides: dict) -> list[dict]:
    if scenario == "aws":
        return render_aws_env("review", overrides=overrides)
    return render_local_env(overrides)


@pytest.fixture(scope="module", params=["aws", "local"])
def scenario(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture(scope="module")
def accounts(scenario: str) -> dict[tuple[str, str], dict]:
    return service_accounts(_render(scenario, MLOPS_ENABLED))


class TestRuntimeServiceAccountsAreKept:
    @pytest.mark.parametrize(
        "account", RUNTIME_ACCOUNTS, ids=["/".join(a) for a in RUNTIME_ACCOUNTS]
    )
    def test_it_carries_the_keep_policy(
        self, accounts: dict[tuple[str, str], dict], account: tuple[str, str]
    ) -> None:
        annotations = accounts[account]["metadata"].get("annotations", {})
        assert annotations.get("helm.sh/resource-policy") == "keep"

    def test_the_operator_annotations_sit_beside_it(self, scenario: str) -> None:
        overrides = deep_merge(
            MLOPS_ENABLED, {"serviceAccount": {"annotations": OPERATOR_ANNOTATION}}
        )
        annotated = service_accounts(_render(scenario, overrides))
        for account in ACCOUNTS_WITH_OPERATOR_ANNOTATIONS:
            annotations = annotated[account]["metadata"]["annotations"]
            assert annotations == {
                "helm.sh/resource-policy": "keep",
                **OPERATOR_ANNOTATION,
            }, account
