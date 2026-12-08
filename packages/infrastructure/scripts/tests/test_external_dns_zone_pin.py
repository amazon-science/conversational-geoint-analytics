"""external-dns is pinned to its hosted zone by the controller, not per record.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

A per-record `aws-hosted-zone-id` annotation becomes the provider-specific
property `aws/hosted-zone-id` on the desired endpoint. The AWS provider never
sets that property on records it reads back from Route 53, and the planner
treats a desired property the current record lacks as a change — so a pinned
record is UPSERTed, identically, on every interval for as long as it exists.

`--zone-id-filter` gives the same guarantee (only that zone is written, even if
another zone with the same name appears in the account) by limiting the zones
external-dns lists, which leaves nothing per record to compare. The zone comes
from the deployment config's edge contract — the declaration the ACM
certificate's DNS validation reads too — via `external_dns_zone`, which these
tests run against the documents it can be handed.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._deployment_edges import route53_edges
from packages.infrastructure.scripts.tests._script_scan import extract_function

_INFRA_DIR = Path(__file__).resolve().parents[2]
_INSTALL_OPERATORS = _INFRA_DIR / "scripts" / "install-operators.sh"
_GATEWAY_CHART = _INFRA_DIR / "helm" / "gateway"

_ZONE_ANNOTATION = "aws-hosted-zone-id"


def _zone(edge: dict | str | None):
    """Run external_dns_zone with FANGORN_EDGE set to `edge` (unset when None)."""
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "TARGET": "t"}
    if edge is not None:
        env["FANGORN_EDGE"] = edge if isinstance(edge, str) else json.dumps(edge)
    script = (
        "set -euo pipefail\n"
        + extract_function(_INSTALL_OPERATORS, "external_dns_zone")
        + "\nexternal_dns_zone\n"
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30
    )


class TestTheZoneComesFromTheEdgeContract:
    def test_a_route53_edge_yields_its_hostname_and_zone(self):
        result = _zone({
            "dnsMode": "route53",
            "hostname": "h.example.com",
            "hostedZoneId": "Z1",
        })
        assert result.returncode == 0, result.stderr
        assert result.stdout.split() == ["h.example.com", "Z1"]

    def test_an_externally_managed_edge_installs_nothing(self):
        result = _zone({"dnsMode": "external", "hostname": "h.example.com"})
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""

    def test_no_edge_contract_installs_nothing(self):
        result = _zone(None)
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""

    def test_a_route53_edge_without_a_zone_is_refused(self):
        """An empty filter would render `--zone-id-filter=` and pin nothing."""
        result = _zone({"dnsMode": "route53", "hostname": "h.example.com"})
        assert result.returncode == 1
        assert "hostedZoneId" in result.stderr

    def test_a_route53_edge_without_a_hostname_is_refused(self):
        result = _zone({"dnsMode": "route53", "hostedZoneId": "Z1"})
        assert result.returncode == 1
        assert "hostname" in result.stderr

    def test_a_malformed_contract_is_refused(self):
        result = _zone("{not json")
        assert result.returncode == 1
        assert "not a valid edge document" in result.stderr

    def test_every_declared_route53_edge_resolves(self):
        """The shipped deployment configs, run through the same function."""
        edges = route53_edges()
        assert edges, "no deployment config declares a Route 53 edge"
        for env, edge in edges.items():
            result = _zone({
                "dnsMode": "route53",
                "hostname": edge.hostname,
                "hostedZoneId": edge.hosted_zone_id,
            })
            assert result.returncode == 0, f"{env}: {result.stderr}"
            assert result.stdout.split() == [edge.hostname, edge.hosted_zone_id]


class TestTheControllerIsPinned:
    def test_the_install_passes_the_zone_filter(self) -> None:
        script = _INSTALL_OPERATORS.read_text()
        assert '"extraArgs[1]=--zone-id-filter=${zone_id}"' in script

    def test_the_install_asserts_the_filter_reached_the_container(self) -> None:
        script = _INSTALL_OPERATORS.read_text()
        call = script[script.index("assert_container_args external-dns") :]
        call = call[: call.index("; then")]
        assert '"--zone-id-filter=${zone_id}"' in call

    def test_the_install_reads_no_second_source_for_the_zone(self) -> None:
        """cdk.json is not consulted: two declarations of one zone can drift."""
        script = _INSTALL_OPERATORS.read_text()
        section = script[script.index("# 7. External-DNS") :]
        assert "cdk.json" not in section
        assert "hostedZoneId // empty" not in section


class TestNoRecordCarriesAZonePin:
    def test_the_gateway_chart_writes_no_hosted_zone_annotation(self) -> None:
        offenders = [
            f"{path.relative_to(_GATEWAY_CHART)}:{number}"
            for path in sorted(_GATEWAY_CHART.rglob("*"))
            if path.is_file() and path.suffix in {".yaml", ".tpl", ".txt"}
            for number, line in enumerate(path.read_text().splitlines(), 1)
            if _ZONE_ANNOTATION in line
        ]
        assert not offenders, (
            f"{_ZONE_ANNOTATION} pins records one by one, which external-dns reads "
            f"as a permanent diff and re-UPSERTs every interval; pin the zone with "
            f"--zone-id-filter instead: {offenders}"
        )
