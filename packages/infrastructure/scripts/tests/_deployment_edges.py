"""The Route 53 edges declared in config/deployments/, for the external-dns suites.

external-dns manages DNS only for an edge whose DNS mode is `route53`. The CDK
edge resolver (`aws/lib/config/edge.ts`, `resolveEdge`) decides that mode: an
explicit `edge.dns` wins, otherwise a `hostedZoneId` means `route53`. This
reads the same declarations so the suites check the zones external-dns will
actually be given, from the source the deploy reads them from.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import yaml

_DEPLOYMENTS = Path(__file__).resolve().parents[2] / "config" / "deployments"


class Route53Edge(NamedTuple):
    """One environment's edge, as external-dns receives it."""

    hostname: str
    hosted_zone_id: str


def route53_edges() -> dict[str, Route53Edge]:
    """Every deployment config whose edge resolves to Route 53 DNS, by environment."""
    edges: dict[str, Route53Edge] = {}
    for path in sorted(_DEPLOYMENTS.glob("*.yaml")):
        config = yaml.safe_load(path.read_text()) or {}
        edge = config.get("edge") or {}
        zone = edge.get("hostedZoneId") or ""
        mode = edge.get("dns") or ("route53" if zone else "external")
        if mode != "route53":
            continue
        edges[config.get("environment") or path.stem] = Route53Edge(
            hostname=edge.get("hostname") or "",
            hosted_zone_id=zone,
        )
    return edges
