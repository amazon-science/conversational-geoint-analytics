"""The edge network ACL — one source (the edge contract), one render path.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_gateway_source_ranges.py

`spec.loadBalancerSourceRanges` decides who can reach an environment at all, and
getting it wrong is invisible: the Service is created, the load balancer and its
target group report healthy, and every caller is dropped. A Helm values file is
the wrong home for it: values files are copied and inherited between
environments, which applies one environment's network ACL to another.

So there is exactly ONE place it can be set — `edge.sourceRanges` in the `edge:`
block of `config/deployments/<env>.yaml` — and three things have to hold:

  1. The chart renders exactly the ranges it is given, and omits the field when
     given none. (`TestRenderContract`)
  2. No Helm values file declares ranges, so nothing is inheritable.
     (`TestConfigIsTheOnlySource` — a property over every gateway values file, so
     a reintroduced allowlist fails here rather than in a region.)
  3. The ACL is whatever the edge declares and nothing else — no partition
     infers a default — resolved end to end from a real config file through the
     generator into the rendered manifest. (`TestEdgeSourceRangesReachTheRender`)

(3) deliberately runs the real resolver rather than restating the rule: the ACL
is a plain field of the declared edge, so an isolated partition that wants its
network boundary to be the only gate declares nothing (or `0.0.0.0/0`) exactly
like any other environment — there is no partition-name heuristic to drift from.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
import textwrap
from pathlib import Path

import pytest
import yaml
from render_invariants import (
    COMPONENTS_FILE,
    GATEWAY_CHART,
    INFRA_ROOT,
    effective_source_ranges,
    envoy_service,
    gateway_values_file,
    render,
    render_gateway,
)

_GATEWAY_BASE = GATEWAY_CHART / "values.yaml"
_DEPLOYMENTS_DIR = INFRA_ROOT / "config" / "deployments"
_CDK_DIR = INFRA_ROOT / "aws"

_OPEN = ["0.0.0.0/0"]
_PINNED = ["3.13.153.44/32", "3.139.152.90/32", "18.219.150.194/32"]


def _render_gateway(ranges: list[str] | None) -> list[dict]:
    """Render the review gateway the way the deploy script passes source ranges.

    Uses the module's own `render_gateway` (one definition, two callers) rather
    than re-deriving the compose path here — the only thing this shapes is the
    `--set` list literal the deploy builds from the edge contract.
    """
    if ranges is None:
        return render_gateway("review")
    return render_gateway(
        "review",
        {"envoyService.loadBalancerSourceRanges": "{" + ",".join(ranges) + "}"},
    )


class TestRenderContract:
    @pytest.mark.parametrize("ranges", [_OPEN, _PINNED])
    def test_given_ranges_render_verbatim(self, ranges: list[str]) -> None:
        assert effective_source_ranges(_render_gateway(ranges)) == ranges

    def test_no_ranges_omits_the_field_entirely(self) -> None:
        """Absent, not empty: an empty list on the Service is not the same thing.

        The chart's `if` is what keeps "no restriction configured" from rendering
        a key at all, so the load balancer's own reachability governs.
        """
        service = envoy_service(_render_gateway(None))
        assert "loadBalancerSourceRanges" not in service
        assert service["type"] == "LoadBalancer"

    def test_set_replaces_rather_than_appends(self, tmp_path: Path) -> None:
        """One flag must fully own the list.

        Helm merges maps but replaces lists; if that ever changed, a deploy would
        UNION the configured ranges with whatever a values file carried, and an
        operator narrowing the ACL would silently keep the wider entries. No
        SHIPPED values file may declare ranges (see TestConfigIsTheOnlySource), so
        this discriminates against a scratch file that does: render a wider list
        from a file, `--set` a narrower one, and assert only the narrow one wins.
        """
        wider = tmp_path / "wide.yaml"
        wider.write_text(
            "envoyService:\n"
            "  type: LoadBalancer\n"
            "  loadBalancerSourceRanges:\n"
            "    - 0.0.0.0/0\n"
        )
        docs = render(
            GATEWAY_CHART,
            [_GATEWAY_BASE, COMPONENTS_FILE, wider],
            {"envoyService.loadBalancerSourceRanges": "{10.0.0.0/8}"},
            namespace="fangorn-gateway",
            release="fangorn-gateway",
        )
        assert effective_source_ranges(docs) == ["10.0.0.0/8"]


class TestConfigIsTheOnlySource:
    def test_no_gateway_values_file_declares_source_ranges(self) -> None:
        """A property, not a list: any NEW values file is covered for free.

        A values file is copyable between environments, by hand or by a fallback
        path. The edge ACL belongs to the edge contract, so its presence in any of
        these files is the defect — regardless of which file.
        """
        offenders = []
        for path in sorted(GATEWAY_CHART.glob("values-*.yaml*")):
            document = yaml.safe_load(path.read_text()) or {}
            envoy = document.get("envoyService") or {}
            if envoy.get("loadBalancerSourceRanges"):
                offenders.append(path.name)
        assert not offenders, (
            "these gateway values files declare loadBalancerSourceRanges, which "
            "makes the edge network ACL copyable between environments: "
            f"{offenders}. Move it to edge.sourceRanges in "
            "config/deployments/<env>.yaml."
        )

    def test_chart_default_is_no_restriction(self) -> None:
        document = yaml.safe_load(_GATEWAY_BASE.read_text())
        assert document["envoyService"]["loadBalancerSourceRanges"] == []


def _placeholder_identity(env: str) -> dict[str, str]:
    """A stand-in for every ``${NAME}`` the env's config reads from CI.

    A real environment's account, hostname and zone are CI/CD variables, not
    file contents; the property under test is the edge shape, which they do
    not change.
    """
    config = (_DEPLOYMENTS_DIR / f"{env}.yaml").read_text()
    names = re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", config)
    return {
        name: "123456789012" if "ACCOUNT" in name else f"placeholder-{name.lower()}"
        for name in names
    }


def _resolve_contract(env: str) -> dict[str, str]:
    """Run the real values-generator and return its env-var contract."""
    result = subprocess.run(  # nosec B603 B607
        [
            "npx",
            "--no-install",
            "tsx",
            "lib/outputs/values-generator.ts",
            "--env",
            env,
            "--env-contract",
        ],
        capture_output=True,
        text=True,
        cwd=str(_CDK_DIR),
        timeout=180,
        env={
            **os.environ,
            "AWS_ACCOUNT": "123456789012",
            "AWS_DEFAULT_REGION": "us-east-1",
            **_placeholder_identity(env),
        },
    )
    if result.returncode != 0:
        pytest.fail(f"values-generator failed for {env}:\n{result.stderr[-1500:]}")
    contract = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            contract[key] = value.strip().strip("'")
    return contract


def _edge_source_ranges(contract: dict[str, str]) -> list[str]:
    """The sourceRanges the resolved edge carries, read out of FANGORN_EDGE."""
    return list(json.loads(contract["FANGORN_EDGE"]).get("sourceRanges", []))


class TestEdgeSourceRangesReachTheRender:
    """config/deployments/<env>.yaml -> generator -> --set -> rendered manifest.

    The whole path, with the real resolver, so the rule is asserted where it
    actually takes effect. Each case writes a throwaway config (the loader
    requires the filename to match `environment:`) and removes it again.
    """

    @staticmethod
    def _write_config(name: str, body: str) -> Path:
        path = _DEPLOYMENTS_DIR / f"{name}.yaml"
        path.write_text(textwrap.dedent(body).lstrip())
        return path

    @pytest.fixture(autouse=True)
    def _requires_tsx(self) -> None:
        if (
            not shutil.which("npx")
            or not (INFRA_ROOT.parent.parent / "node_modules").exists()
        ):
            pytest.skip("npx/node_modules unavailable — cannot run the real resolver")

    @pytest.mark.parametrize(
        ("region", "partition"),
        [
            ("us-east-1", "aws"),
            ("us-gov-west-1", "aws-us-gov"),
            ("us-iso-east-1", "aws-iso"),
        ],
    )
    def test_absent_source_ranges_are_no_restriction(
        self, region: str, partition: str
    ) -> None:
        """No partition infers a default — not even an isolated one.

        The ACL is a field of the declared edge; declaring nothing means no
        restriction everywhere, and the chart omits the field. An isolated
        partition that wants its own network boundary to be the only gate is one
        of these no-restriction cases, not a special heuristic.
        """
        name = f"srctest-{partition}"
        path = self._write_config(
            name,
            f"""
            profile: managed-aws
            environment: {name}
            account: "123456789012"
            region: {region}
            """,
        )
        try:
            contract = _resolve_contract(name)
            assert contract["AWS_PARTITION"] == partition
            assert _edge_source_ranges(contract) == []
            service = envoy_service(_render_gateway(None))
            assert "loadBalancerSourceRanges" not in service
        finally:
            path.unlink(missing_ok=True)

    def test_explicit_edge_source_ranges_resolve_verbatim(self) -> None:
        """An operator who names ranges gets exactly those, in any partition.

        Runs in the isolated partition specifically: there is no wider default to
        override it with, so the declared list is the only thing that can win.
        """
        name = "srctest-iso-explicit"
        path = self._write_config(
            name,
            """
            profile: managed-aws
            environment: srctest-iso-explicit
            account: "123456789012"
            region: us-iso-east-1
            edge:
              sourceRanges:
                - 10.0.0.0/8
                - 192.0.2.10/32
            """,
        )
        try:
            contract = _resolve_contract(name)
            assert contract["AWS_PARTITION"] == "aws-iso"
            ranges = _edge_source_ranges(contract)
            assert ranges == ["10.0.0.0/8", "192.0.2.10/32"]
            assert effective_source_ranges(_render_gateway(ranges)) == ranges
        finally:
            path.unlink(missing_ok=True)

    def test_review_resolves_its_pinned_allowlist(self) -> None:
        """The one shipped environment that pins an allowlist.

        These are the only addresses that may reach the review fleet, so any
        drift here either opens it or locks its operators out.
        """
        contract = _resolve_contract("review")
        assert _edge_source_ranges(contract) == _PINNED
        assert effective_source_ranges(_render_gateway(_PINNED)) == _PINNED

    def test_malformed_range_is_refused_before_anything_is_created(self) -> None:
        name = "srctest-malformed"
        path = self._write_config(
            name,
            """
            profile: managed-aws
            environment: srctest-malformed
            account: "123456789012"
            region: us-east-1
            edge:
              sourceRanges:
                - 10.0.0.0
            """,
        )
        try:
            result = subprocess.run(  # nosec B603 B607
                [
                    "npx",
                    "--no-install",
                    "tsx",
                    "lib/outputs/values-generator.ts",
                    "--env",
                    name,
                    "--env-contract",
                ],
                capture_output=True,
                text=True,
                cwd=str(_CDK_DIR),
                timeout=180,
            )
            assert result.returncode != 0, result.stdout
            assert "IPv4 CIDR" in result.stderr, result.stderr
        finally:
            path.unlink(missing_ok=True)


def test_effective_source_ranges_reads_the_crd_not_a_service() -> None:
    """The ranges live on the EnvoyProxy CR, which the operator turns into a Service.

    A reader that looked for `kind: Service` would find nothing and report "no
    restriction" for every environment, including one that admits nobody.
    """
    docs = _render_gateway(_PINNED)
    kinds = {doc.get("kind") for doc in docs}
    assert "EnvoyProxy" in kinds
    assert json.dumps(_PINNED) == json.dumps(effective_source_ranges(docs))


def test_every_terminating_env_declares_its_termination() -> None:
    """A terminating env must state tlsTermination in its own gateway values file.

    Otherwise a `helm upgrade` run outside helm-deploy-gateway.sh (or a rollback)
    falls back to the chart default (none) and drops the 443 listener, pods
    healthy. A property over every shipped environment, not a check on one file.
    """
    if (
        not shutil.which("npx")
        or not (INFRA_ROOT.parent.parent / "node_modules").exists()
    ):
        pytest.skip("npx/node_modules unavailable — cannot run the real resolver")
    for cfg in sorted(_DEPLOYMENTS_DIR.glob("*.yaml")):
        # template + *.example are scaffolding/docs, not deployable envs.
        if cfg.stem == "template" or cfg.stem.endswith(".example"):
            continue
        edge = json.loads(_resolve_contract(cfg.stem)["FANGORN_EDGE"])
        if edge["termination"] == "none":
            continue
        values = gateway_values_file(cfg.stem)
        text = values.read_text()
        assert f"tlsTermination: {edge['termination']}" in text, (
            f"{values.name} does not declare its termination, so a helm upgrade "
            f"outside helm-deploy-gateway.sh would drop {cfg.stem}'s 443 listener"
        )
        if edge["tlsPolicy"]:
            assert edge["tlsPolicy"] in text, (
                f"{values.name} does not declare its tlsPolicy, so a values-only "
                f"helm upgrade or rollback would revert {cfg.stem}'s NLB to the "
                "default TLS policy"
            )
