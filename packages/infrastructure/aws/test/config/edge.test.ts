/**
 * Tests for the edge derivation — the single place that turns one declaration
 * into one shape.
 *
 * Two invariants are pinned here:
 *
 *   1. Every TLS-terminating shape resolves to port 443, INCLUDING one with no
 *      hostname. An edge can terminate TLS without knowing a DNS name — a
 *      bring-your-own-certificate or bring-your-own-DNS environment must still
 *      answer on 443, so nothing may gate that port on a hostname.
 *   2. An incoherent declaration throws HERE, with the field to change named — not
 *      inside a Helm template render during the deploy.
 *
 * The derivation is also the reason the two config entry points (a deployment
 * config file, and cdk.json context) cannot disagree: both call it.
 */

import {
  assertEdgeIsCoherent,
  deriveEdge,
  describeEdge,
  edgeToJson,
  EdgeConfigError,
  EDGE_PLAINTEXT_PORT,
  EDGE_TLS_PORT,
  resolveEdge,
  type EdgeInput,
} from "../../lib/config/edge";

const ARN = "arn:aws:acm:us-east-1:123456789012:certificate/abc-123";
const SECRET = "fangorn-edge-tls"; // pragma: allowlist secret

describe("deriveEdge — termination", () => {
  it("is none when nothing is declared", () => {
    const edge = deriveEdge();
    expect(edge.termination).toBe("none");
    expect(edge.certificateSource).toBe("none");
    expect(edge.port).toBe(EDGE_PLAINTEXT_PORT);
  });

  it("is nlb when a hosted zone can issue a certificate", () => {
    expect(deriveEdge({ hostedZoneId: "Z123" }).termination).toBe("nlb");
  });

  it("is nlb when the operator brought a certificate ARN", () => {
    expect(deriveEdge({ certificateArn: ARN }).termination).toBe("nlb");
  });

  it("is envoy when a TLS secret is named", () => {
    expect(deriveEdge({ tlsSecretName: SECRET }).termination).toBe("envoy");
  });

  it("honours an explicit tls over every inference", () => {
    // An operator who states the termination point must be TOLD what is missing,
    // not handed a different shape.
    expect(deriveEdge({ tls: "none" }).termination).toBe("none");
    expect(deriveEdge({ tls: "envoy", hostedZoneId: "Z123" }).termination).toBe(
      "envoy"
    );
  });
});

describe("deriveEdge — port", () => {
  const terminating: [string, EdgeInput][] = [
    ["nlb with an issued certificate", { tls: "nlb", hostedZoneId: "Z123" }],
    ["nlb with a supplied certificate", { tls: "nlb", certificateArn: ARN }],
    ["nlb with no hostname", { tls: "nlb", certificateArn: ARN, hostname: "" }],
    ["envoy with a hostname", { tls: "envoy", tlsSecretName: SECRET, hostname: "h" }],
    ["envoy with NO hostname", { tls: "envoy", tlsSecretName: SECRET }],
  ];

  it.each(terminating)("%s is on 443", (_name, input) => {
    expect(deriveEdge(input).port).toBe(EDGE_TLS_PORT);
  });

  it("a non-terminating edge is on the plaintext port", () => {
    expect(deriveEdge({ tls: "none" }).port).toBe(EDGE_PLAINTEXT_PORT);
  });

  it("443 never depends on a hostname", () => {
    // The property behind the fix: identical declarations differing only in
    // hostname must produce the same port and termination point.
    const withHost = deriveEdge({ tls: "envoy", tlsSecretName: SECRET, hostname: "h" });
    const without = deriveEdge({ tls: "envoy", tlsSecretName: SECRET });
    expect(without.port).toBe(withHost.port);
    expect(without.termination).toBe(withHost.termination);
  });
});

describe("deriveEdge — certificate source", () => {
  it("is acm-issued when a zone is available and no ARN was given", () => {
    expect(deriveEdge({ hostedZoneId: "Z123" }).certificateSource).toBe(
      "acm-issued"
    );
  });

  it("is acm-imported when an ARN was given, even alongside a zone", () => {
    expect(
      deriveEdge({ certificateArn: ARN, hostedZoneId: "Z123" }).certificateSource
    ).toBe("acm-imported");
  });

  it("is in-cluster-secret for envoy termination", () => {
    expect(deriveEdge({ tlsSecretName: SECRET }).certificateSource).toBe(
      "in-cluster-secret"
    );
  });

  it("is none when nothing terminates", () => {
    expect(deriveEdge({}).certificateSource).toBe("none");
  });
});

describe("deriveEdge — DNS", () => {
  it("derives route53 from a hosted zone", () => {
    expect(deriveEdge({ hostedZoneId: "Z123", hostname: "h" }).dnsMode).toBe(
      "route53"
    );
  });

  it("derives external without one", () => {
    expect(deriveEdge({ certificateArn: ARN }).dnsMode).toBe("external");
  });

  it("honours an explicit dns even with a zone present", () => {
    // A deployment may hold a zone and still manage records elsewhere.
    expect(
      deriveEdge({ dns: "external", hostedZoneId: "Z123", hostname: "h" }).dnsMode
    ).toBe("external");
  });
});

describe("deriveEdge — scheme and pinned addresses", () => {
  // Where the load balancer sits belongs to the edge, not to the network: it is
  // the same decision as the termination point and the hostname, and splitting it
  // across two config blocks is what made an operator hold a cross-product in
  // their head.
  it("defaults to internet-facing with nothing pinned", () => {
    const edge = deriveEdge();
    expect(edge.scheme).toBe("internet-facing");
    expect(edge.privateIps).toEqual([]);
  });

  it("carries an internal scheme and its addresses verbatim, in order", () => {
    const addresses = ["10.0.10.20", "10.0.11.20"];
    const edge = deriveEdge({ scheme: "internal", privateIps: addresses });
    expect(edge.scheme).toBe("internal");
    expect(edge.privateIps).toEqual(addresses);
  });

  it("is independent of where TLS terminates", () => {
    // A no-TLS environment can still be internal, and a TLS one internet-facing.
    expect(deriveEdge({ scheme: "internal" }).termination).toBe("none");
    expect(
      deriveEdge({ tls: "envoy", tlsSecretName: SECRET, scheme: "internal" })
        .scheme
    ).toBe("internal");
  });
});

describe("deriveEdge — source ranges", () => {
  it("defaults to no restriction", () => {
    expect(deriveEdge().sourceRanges).toEqual([]);
  });

  it("carries the declared CIDRs verbatim, in order", () => {
    const ranges = ["10.0.0.0/8", "203.0.113.7/32"];
    expect(deriveEdge({ sourceRanges: ranges }).sourceRanges).toEqual(ranges);
  });

  it("is independent of scheme and termination", () => {
    expect(deriveEdge({ sourceRanges: ["10.0.0.0/8"] }).termination).toBe("none");
    expect(
      deriveEdge({ scheme: "internal", sourceRanges: ["10.0.0.0/8"] }).sourceRanges
    ).toEqual(["10.0.0.0/8"]);
  });
});

describe("assertEdgeIsCoherent", () => {
  /** Every message must name the field to change; a bare complaint is not enough. */
  function expectRejection(input: EdgeInput, pattern: RegExp) {
    expect(() => resolveEdge(input)).toThrow(EdgeConfigError);
    expect(() => resolveEdge(input)).toThrow(pattern);
  }

  it("rejects envoy termination with no secret, naming the field", () => {
    expectRejection({ tls: "envoy" }, /requires edge\.tlsSecretName/);
  });

  it("rejects envoy termination with an ACM certificate", () => {
    // The load balancer is a passthrough, so the ACM certificate would never be
    // presented — a silent "TLS is configured" that serves nothing.
    expectRejection(
      { tls: "envoy", tlsSecretName: SECRET, certificateArn: ARN },
      /cannot be used with edge\.tls: envoy/
    );
  });

  it("rejects nlb termination with nothing to terminate with", () => {
    expectRejection({ tls: "nlb" }, /edge\.certificateArn|edge\.hostedZoneId/);
  });

  it("rejects nlb with a zone to issue from but no hostname to issue for", () => {
    // An ACM-issued certificate is issued FOR A NAME: a hosted zone with no
    // hostname has nothing to put on the certificate, and ingress-stack would
    // request one with an empty domainName that CloudFormation rejects. An
    // imported ARN needs no hostname, so this fires only for the issued case.
    expectRejection({ tls: "nlb", hostedZoneId: "Z123" }, /edge\.hostname is required/);
  });

  it("rejects an ACM-issued cert with dns: external and no hostname", () => {
    // dns: external switches off the route53-hostname rule, so this shape reaches
    // the issued-certificate check alone. It still derives certificateSource
    // acm-issued and would request acm.Certificate({ domainName: "" }) — clean
    // config that only fails at CloudFormation — so the guard must catch it here.
    expect(
      deriveEdge({ tls: "nlb", hostedZoneId: "Z123", dns: "external" })
        .certificateSource
    ).toBe("acm-issued");
    expectRejection(
      { tls: "nlb", hostedZoneId: "Z123", dns: "external" },
      /edge\.hostname is required/
    );
  });

  it("rejects nlb termination with an in-cluster secret", () => {
    expectRejection(
      { tls: "nlb", certificateArn: ARN, tlsSecretName: SECRET },
      /cannot be used with edge\.tls: nlb/
    );
  });

  it("rejects a certificate with no termination point", () => {
    expectRejection({ tls: "none", certificateArn: ARN }, /edge\.tls is none/);
    expectRejection({ tls: "none", tlsSecretName: SECRET }, /edge\.tls is none/);
  });

  it("names both unused certificate fields at once", () => {
    expect(() =>
      resolveEdge({ tls: "none", certificateArn: ARN, tlsSecretName: SECRET })
    ).toThrow(/edge\.certificateArn and edge\.tlsSecretName are set/);
  });

  it("rejects a TLS policy where no load balancer terminates", () => {
    // tlsPolicy configures the load balancer; anywhere else it is inert, and an
    // inert security setting reads as an applied one.
    expectRejection(
      { tls: "envoy", tlsSecretName: SECRET, tlsPolicy: "ELBSecurityPolicy-X" },
      /only.*edge\.tls: nlb/
    );
  });

  it("rejects route53 DNS with no zone", () => {
    expectRejection(
      { dns: "route53", certificateArn: ARN, hostname: "h" },
      /requires edge\.hostedZoneId/
    );
  });

  it("rejects route53 DNS with no hostname to write", () => {
    // An imported certificate needs no hostname of its own, so this reaches the
    // route53 rule rather than the issued-certificate one above — external-dns
    // still has no record to write without a name.
    expectRejection(
      { dns: "route53", certificateArn: ARN, hostedZoneId: "Z123" },
      /requires edge\.hostname/
    );
  });

  it("rejects an unrecognised termination point", () => {
    expectRejection(
      { tls: "alb" as never },
      /not a recognised termination point/
    );
  });

  it("rejects an unrecognised scheme, listing the two that exist", () => {
    expectRejection(
      { scheme: "public" as never },
      /edge\.scheme: "public" is not a recognised scheme/
    );
  });

  it("rejects pinned addresses on an internet-facing edge that ignores them", () => {
    // Silently ignoring them is the "config says one thing, deploy does another"
    // failure this whole surface exists to prevent.
    expectRejection(
      { scheme: "internet-facing", privateIps: ["10.0.10.20"] },
      /edge\.privateIps only applies to edge\.scheme: internal/
    );
  });

  it("rejects an address that is not an IPv4 address, naming it", () => {
    expectRejection(
      { scheme: "internal", privateIps: ["10.0.10.20", "10.0.300.1"] },
      /not IPv4 addresses: 10\.0\.300\.1/
    );
  });

  it("rejects a source range that is not an IPv4 CIDR, naming it", () => {
    expectRejection(
      { sourceRanges: ["10.0.0.0/8", "10.0.0.0"] },
      /not IPv4 CIDR blocks: 10\.0\.0\.0/
    );
  });

  it("accepts valid CIDRs, including 0.0.0.0/0, on any scheme", () => {
    expect(() =>
      resolveEdge({ sourceRanges: ["0.0.0.0/0"] })
    ).not.toThrow();
    expect(() =>
      resolveEdge({
        scheme: "internal",
        sourceRanges: ["10.0.0.0/8", "203.0.113.7/32"],
      })
    ).not.toThrow();
  });

  it("accepts every shape the platform deploys", () => {
    const shapes: EdgeInput[] = [
      {}, // local / review: no TLS
      { hostname: "review1.internal" }, // a name with no TLS (CORS/callback origins)
      { tls: "nlb", hostname: "h.example.com", hostedZoneId: "Z123" }, // integ
      { tls: "nlb", certificateArn: ARN }, // imported cert, no DNS of its own
      { tls: "nlb", hostname: "h", certificateArn: ARN, hostedZoneId: "Z1" },
      { tls: "envoy", tlsSecretName: SECRET }, // air-gapped, no hostname
      { tls: "envoy", hostname: "h", tlsSecretName: SECRET },
      // Private network: internal load balancer on addresses the operator chose.
      {
        tls: "envoy",
        tlsSecretName: SECRET,
        scheme: "internal",
        privateIps: ["10.0.10.20", "10.0.11.20"],
      },
      { scheme: "internal" }, // internal with no TLS and no pinned addresses
    ];
    for (const shape of shapes) {
      expect(() => resolveEdge(shape)).not.toThrow();
    }
  });

  it("derives a shape even when it is unusable, so it can be reported", () => {
    // deriveEdge must not validate: preflight renders the shape it found before
    // saying what is wrong with it.
    expect(() => deriveEdge({ tls: "envoy" })).not.toThrow();
    expect(() => assertEdgeIsCoherent(deriveEdge({ tls: "envoy" }))).toThrow();
  });
});

describe("serialisation", () => {
  it("carries every field as plain JSON, an unset one as an empty string", () => {
    // The whole reason for one JSON parameter instead of five scalars: SSM
    // PutParameter rejects an empty string, so a scalar layout needed a "none"
    // sentinel that consumers had to decode — and mostly did not. JSON carries
    // empty strings and the pinned-address list verbatim, so the deploy side
    // reads the fields with `jq` and nothing has to encode or decode a sentinel.
    const edge = resolveEdge({
      tls: "envoy",
      tlsSecretName: SECRET,
      scheme: "internal",
      privateIps: ["10.0.10.20", "10.0.11.20"],
      sourceRanges: ["10.0.0.0/8"],
    });
    const parsed = JSON.parse(edgeToJson(edge));
    expect(parsed.hostname).toBe("");
    expect(parsed.privateIps).toEqual(["10.0.10.20", "10.0.11.20"]);
    expect(parsed.sourceRanges).toEqual(["10.0.0.0/8"]);
    expect(edgeToJson(edge)).not.toContain("none");
  });
});

describe("describeEdge", () => {
  it("states the termination point, port, host and certificate", () => {
    const line = describeEdge(
      resolveEdge({ tls: "envoy", tlsSecretName: SECRET })
    );
    expect(line).toContain("TLS terminates at the Envoy proxy");
    expect(line).toContain("port 443");
    // No hostname must read as an explanation, not as a blank.
    expect(line).toContain("(load balancer address)");
    expect(line).toContain(SECRET);
  });

  it("says plainly when there is no TLS", () => {
    expect(describeEdge(resolveEdge({}))).toContain("no TLS (plain HTTP)");
  });

  it("names the zone when Route 53 manages DNS", () => {
    const line = describeEdge(
      resolveEdge({ tls: "nlb", hostname: "h", hostedZoneId: "Z999" })
    );
    expect(line).toContain("Route 53 Z999");
  });

  it("names the Elastic IPs an internet-facing edge will get", () => {
    expect(describeEdge(resolveEdge({}))).toContain(
      "internet-facing load balancer with Elastic IPs"
    );
  });

  it("names the addresses an internal edge is pinned to", () => {
    const line = describeEdge(
      resolveEdge({ scheme: "internal", privateIps: ["10.0.10.20", "10.0.11.20"] })
    );
    expect(line).toContain("internal load balancer pinned to 10.0.10.20");
  });

  it("says so when an internal edge pins nothing", () => {
    expect(describeEdge(resolveEdge({ scheme: "internal" }))).toContain(
      "addresses it chooses itself"
    );
  });
});
