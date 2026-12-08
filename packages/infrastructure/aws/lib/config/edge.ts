/**
 * The edge contract — one declared intent, one derivation, one shape.
 *
 * "Edge" is everything a caller meets before it reaches a Fangorn service: the
 * load balancer, where it sits and which addresses it answers on, the Envoy
 * proxy, the hostname, and the TLS certificate. Which network you deploy into
 * changes that shape, so it is declared once here rather than spread over
 * independent axes each consumer re-derives intent from. Independent axes give a
 * large cross-product, most of it meaningless, and they admit combinations no
 * consumer handles — a TLS-terminating environment with no DNS hostname being the
 * one that matters, since nothing forces the 443 listener to exist for it.
 *
 * So: an operator declares {@link EdgeInput} (where TLS terminates, the hostname
 * if there is one, where the certificate comes from, and which network the load
 * balancer faces), {@link deriveEdge} turns it into exactly one
 * {@link EdgeShape}, and every consumer — the CDK ingress stack, the SSM
 * parameter it publishes, the gateway Helm values, the preflight report — reads
 * that shape instead of re-deriving. Adding a fifth environment shape is a
 * change to the derivation here, not to five files.
 *
 * Two invariants this module exists to hold:
 *   - Every TLS-terminating edge is on 443, hostname or not.
 *   - An incoherent declaration fails at resolve/synth time with the exact fix,
 *     never inside a Helm template render or a live deploy.
 */

/**
 * Where edge TLS terminates.
 *
 * `none`  — no edge TLS. Plain HTTP on {@link EDGE_PLAINTEXT_PORT}. This is not
 *           a degenerate case: it is what local k3s and the ephemeral review
 *           environments run, reached on the load balancer's own hostname.
 * `nlb`   — the network load balancer terminates TLS and forwards plain HTTP to
 *           the Envoy proxy. The certificate lives in ACM, so the load balancer
 *           holds the private key.
 * `envoy` — the load balancer is a TCP passthrough and the Envoy proxy
 *           terminates TLS, presenting a Kubernetes secret. The private key
 *           never leaves the cluster, and no certificate is needed in ACM —
 *           the posture for a network where ACM is unavailable or the load
 *           balancer must not hold key material.
 */
export type EdgeTermination = "none" | "nlb" | "envoy";

/**
 * Where the certificate the edge presents comes from. Always DERIVED from what
 * the operator supplied — never configured, because it is not an independent
 * choice: given a termination point and a certificate source, only one of these
 * is possible.
 */
export type EdgeCertificateSource =
  | "none"
  | "acm-issued"
  | "acm-imported"
  | "in-cluster-secret";

/**
 * Who manages the DNS record pointing at the load balancer.
 *
 * `route53`  — external-dns writes records into the hosted zone.
 * `external` — DNS lives outside this deployment; the deploy prints the load
 *              balancer address to point a record at.
 */
export type EdgeDnsMode = "route53" | "external";

/**
 * Which network the edge load balancer faces — and therefore which subnets hold
 * its addresses, and what kind of address it gets.
 *
 * `internet-facing` — the load balancer lives in the PUBLIC subnets and the
 *                     deploy allocates one Elastic IP per subnet for it (today's
 *                     behavior). The addresses survive cluster rebuilds and can
 *                     be pre-registered with DNS or a firewall.
 * `internal`        — the load balancer lives in the PRIVATE subnets and is
 *                     reachable only from inside the network, so there is no
 *                     public address to allocate. Stable addresses instead come
 *                     from {@link EdgeInput.privateIps}: the load balancer's
 *                     interfaces take exactly those private IPv4 addresses,
 *                     which is what gives a private/air-gapped deployment
 *                     firewall-registerable addresses. Omit the list to let the
 *                     load balancer choose its own.
 */
export type EdgeScheme = "internet-facing" | "internal";

/** Port every TLS-terminating edge listens on. */
export const EDGE_TLS_PORT = 443;

/**
 * Port a non-TLS edge listens on. Mirrors the gateway chart's `gateway.port`
 * default; a Helm render test pins the two together.
 */
export const EDGE_PLAINTEXT_PORT = 3000;

/**
 * What an operator declares in the `edge:` block of a deployment config.
 *
 * Every field is optional. Omitting all of it is the no-TLS shape.
 */
export interface EdgeInput {
  /** Where TLS terminates. Omit to derive from what else is supplied. */
  readonly tls?: EdgeTermination;
  /** The host the edge serves. Optional: a TLS edge does not need a hostname. */
  readonly hostname?: string;
  /** Route 53 zone. Its presence lets a certificate be issued and DNS managed here. */
  readonly hostedZoneId?: string;
  /** Who manages DNS. Omit to derive from whether a hosted zone is set. */
  readonly dns?: EdgeDnsMode;
  /** An existing ACM certificate ARN, instead of having one issued (`nlb` only). */
  readonly certificateArn?: string;
  /** Kubernetes TLS secret (cert + key) Envoy presents (`envoy` only). */
  readonly tlsSecretName?: string;
  /** Load balancer TLS policy name; empty for the AWS default (`nlb` only). */
  readonly tlsPolicy?: string;
  /** Which network the load balancer faces. Omit for `internet-facing`. */
  readonly scheme?: EdgeScheme;
  /**
   * Private IPv4 addresses the internal load balancer's interfaces take — one
   * per edge subnet, in the same order (`internal` only). These are the static
   * addresses to pre-register with a firewall: the internal counterpart of the
   * Elastic IPs an internet-facing scheme allocates. Omit to let the load
   * balancer pick its own.
   *
   * Declared rather than allocated so the load balancer can be modified or
   * replaced without reissuing addresses to whoever holds the allowlist. That
   * only holds while the addresses stay claimable: nothing reserves them, so the
   * edge subnets must be DEDICATED to the load balancer rather than shared with
   * pod or node interfaces. Preflight verifies it before each deploy.
   */
  readonly privateIps?: readonly string[];
  /**
   * CIDR blocks allowed to reach the edge load balancer, rendered to the Envoy
   * Service's `loadBalancerSourceRanges`. Empty (the default) is no restriction
   * and the chart omits the field. The ACL belongs to the declared edge, not to
   * the partition or a per-environment values file — no partition default is
   * inferred; declare `0.0.0.0/0` (or nothing) to leave it open.
   */
  readonly sourceRanges?: readonly string[];
}

/**
 * The resolved edge. Every consumer reads this; nothing re-derives it.
 *
 * Serialised as-is to SSM and to the deploy env contract, so a deployed
 * environment's edge is inspectable without the repo.
 */
export interface EdgeShape {
  readonly termination: EdgeTermination;
  /** 443 for every TLS-terminating shape; the plaintext port otherwise. */
  readonly port: number;
  readonly hostname: string;
  readonly hostedZoneId: string;
  readonly dnsMode: EdgeDnsMode;
  readonly certificateSource: EdgeCertificateSource;
  readonly certificateArn: string;
  readonly tlsSecretName: string;
  readonly tlsPolicy: string;
  readonly scheme: EdgeScheme;
  /** Empty means "let the internal load balancer choose its own addresses". */
  readonly privateIps: readonly string[];
  /** Empty means "no restriction"; the chart then omits loadBalancerSourceRanges. */
  readonly sourceRanges: readonly string[];
}

/** Raised when an edge declaration cannot describe a working edge. */
export class EdgeConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "EdgeConfigError";
  }
}

/** Termination values an operator may write, for error messages. */
const TERMINATIONS: readonly EdgeTermination[] = ["none", "nlb", "envoy"];

/** Scheme values an operator may write, for error messages. */
const SCHEMES: readonly EdgeScheme[] = ["internet-facing", "internal"];

/** Whether a string is a dotted-quad IPv4 address. */
function isIpv4Address(value: string): boolean {
  const octets = value.split(".");
  return (
    octets.length === 4 &&
    octets.every((octet) => /^\d{1,3}$/.test(octet) && Number(octet) <= 255)
  );
}

/** Whether a string is an IPv4 CIDR block: a dotted-quad address and a 0–32 prefix. */
function isIpv4Cidr(value: string): boolean {
  const parts = value.split("/");
  if (parts.length !== 2) {
    return false;
  }
  const [address, prefix] = parts;
  return isIpv4Address(address) && /^\d{1,2}$/.test(prefix) && Number(prefix) <= 32;
}

/**
 * Derive the one edge shape a declaration means.
 *
 * The derivation reads only what the operator has: a TLS secret means Envoy is
 * presenting it; an ACM certificate or a hosted zone means the load balancer
 * can terminate; nothing means no TLS. An explicit `tls` always wins, so an
 * operator can state the termination point and be told what is missing rather
 * than having a different shape inferred.
 *
 * Does not validate — call {@link assertEdgeIsCoherent} for that, so a caller
 * can render a shape for diagnostics even when it is unusable.
 */
export function deriveEdge(input: EdgeInput = {}): EdgeShape {
  const hostname = input.hostname ?? "";
  const hostedZoneId = input.hostedZoneId ?? "";
  const certificateArn = input.certificateArn ?? "";
  const tlsSecretName = input.tlsSecretName ?? "";
  const tlsPolicy = input.tlsPolicy ?? "";

  const termination: EdgeTermination =
    input.tls ??
    (tlsSecretName
      ? "envoy"
      : certificateArn || hostedZoneId
        ? "nlb"
        : "none");

  const dnsMode: EdgeDnsMode =
    input.dns ?? (hostedZoneId ? "route53" : "external");

  const certificateSource: EdgeCertificateSource =
    termination === "none"
      ? "none"
      : termination === "envoy"
        ? "in-cluster-secret"
        : certificateArn
          ? "acm-imported"
          : "acm-issued";

  return {
    termination,
    port: termination === "none" ? EDGE_PLAINTEXT_PORT : EDGE_TLS_PORT,
    hostname,
    hostedZoneId,
    dnsMode,
    certificateSource,
    certificateArn,
    tlsSecretName,
    tlsPolicy,
    scheme: input.scheme ?? "internet-facing",
    privateIps: input.privateIps ?? [],
    sourceRanges: input.sourceRanges ?? [],
  };
}

/**
 * Reject an edge that cannot work, naming the exact fix.
 *
 * Every message says which field to set or remove, because these fire in
 * environments where the reader cannot read this source — and because the
 * alternative is discovering the same problem from a Helm template render or a
 * load balancer that answers on the wrong port.
 *
 * @throws {EdgeConfigError}
 */
export function assertEdgeIsCoherent(edge: EdgeShape): void {
  if (!TERMINATIONS.includes(edge.termination)) {
    throw new EdgeConfigError(
      `edge.tls: "${edge.termination}" is not a recognised termination point. ` +
        `Choose one of: ${TERMINATIONS.join(", ")}.`
    );
  }

  if (edge.termination === "envoy") {
    if (!edge.tlsSecretName) {
      throw new EdgeConfigError(
        "edge.tls: envoy requires edge.tlsSecretName — the name of the " +
          "Kubernetes TLS secret (cert + key) Envoy presents. Create it in the " +
          "gateway namespace and name it here; the private key never leaves the " +
          "cluster, so only its name is configuration."
      );
    }
    if (edge.certificateArn) {
      throw new EdgeConfigError(
        "edge.certificateArn cannot be used with edge.tls: envoy — the load " +
          "balancer is a TCP passthrough and terminates nothing, so an ACM " +
          "certificate would never be presented. Remove edge.certificateArn, or " +
          "set edge.tls: nlb to terminate at the load balancer instead."
      );
    }
  }

  if (edge.termination === "nlb") {
    if (!edge.certificateArn && !edge.hostedZoneId) {
      throw new EdgeConfigError(
        "edge.tls: nlb needs a certificate for the load balancer to terminate " +
          "with. Set edge.certificateArn to one you already have, or " +
          "edge.hostedZoneId to have one issued and DNS-validated here. To " +
          "terminate in the cluster instead, set edge.tls: envoy with " +
          "edge.tlsSecretName."
      );
    }
    if (!edge.certificateArn && !edge.hostname) {
      throw new EdgeConfigError(
        "edge.tls: nlb with edge.hostedZoneId has a certificate ISSUED for a " +
          "name, so edge.hostname is required. Set it, or supply " +
          "edge.certificateArn for a certificate you already have — that one " +
          "needs no hostname."
      );
    }
    if (edge.tlsSecretName) {
      throw new EdgeConfigError(
        "edge.tlsSecretName cannot be used with edge.tls: nlb — the load " +
          "balancer presents the ACM certificate and never reads an in-cluster " +
          "secret. Remove edge.tlsSecretName, or set edge.tls: envoy to " +
          "terminate at the Envoy proxy."
      );
    }
  }

  if (edge.termination === "none") {
    const supplied = [
      edge.certificateArn ? "edge.certificateArn" : "",
      edge.tlsSecretName ? "edge.tlsSecretName" : "",
    ].filter(Boolean);
    if (supplied.length > 0) {
      throw new EdgeConfigError(
        `${supplied.join(" and ")} ${supplied.length > 1 ? "are" : "is"} set ` +
          "but edge.tls is none, so nothing terminates TLS and the certificate " +
          "would be unused. Set edge.tls to nlb (load balancer) or envoy " +
          "(in-cluster), or remove the certificate."
      );
    }
  }

  if (edge.tlsPolicy && edge.termination !== "nlb") {
    throw new EdgeConfigError(
      "edge.tlsPolicy configures the load balancer's TLS policy, so it only " +
        `applies with edge.tls: nlb (this edge is "${edge.termination}"). ` +
        "Remove it, or set edge.tls: nlb."
    );
  }

  if (!SCHEMES.includes(edge.scheme)) {
    throw new EdgeConfigError(
      `edge.scheme: "${edge.scheme}" is not a recognised scheme. ` +
        `Choose one of: ${SCHEMES.join(", ")}.`
    );
  }

  if (edge.privateIps.length > 0) {
    if (edge.scheme !== "internal") {
      throw new EdgeConfigError(
        "edge.privateIps only applies to edge.scheme: internal — an " +
          "internet-facing load balancer answers on the Elastic IPs the deploy " +
          "allocates, so these addresses would be silently ignored. Set " +
          "edge.scheme: internal, or drop the addresses."
      );
    }
    const malformed = edge.privateIps.filter(
      (address) => !isIpv4Address(address)
    );
    if (malformed.length > 0) {
      throw new EdgeConfigError(
        `edge.privateIps contains ${malformed.length} value(s) that are not ` +
          `IPv4 addresses: ${malformed.join(", ")}.`
      );
    }
  }

  const malformedRanges = edge.sourceRanges.filter(
    (range) => !isIpv4Cidr(range)
  );
  if (malformedRanges.length > 0) {
    throw new EdgeConfigError(
      `edge.sourceRanges contains ${malformedRanges.length} value(s) that are ` +
        `not IPv4 CIDR blocks: ${malformedRanges.join(", ")}. Each entry is an ` +
        "address and a prefix, e.g. 10.0.0.0/8 or 203.0.113.7/32. A malformed " +
        "entry would admit no traffic while every health check still reports " +
        "green, so it is refused here rather than at the load balancer."
    );
  }

  if (edge.dnsMode === "route53") {
    if (!edge.hostedZoneId) {
      throw new EdgeConfigError(
        "edge.dns: route53 requires edge.hostedZoneId — external-dns needs a " +
          "zone to write records into. Use edge.dns: external to manage the DNS " +
          "record yourself."
      );
    }
    if (!edge.hostname) {
      throw new EdgeConfigError(
        "edge.dns: route53 requires edge.hostname — external-dns writes a " +
          "record for a name, and there is none. Set edge.hostname, or use " +
          "edge.dns: external."
      );
    }
  }
}

/** Derive and validate in one step — the normal entry point. */
export function resolveEdge(input: EdgeInput = {}): EdgeShape {
  const edge = deriveEdge(input);
  assertEdgeIsCoherent(edge);
  return edge;
}

/**
 * One human-readable line describing what the edge will look like.
 *
 * Read by the CDK ingress stack — as a stack output and as the description of the
 * edge-contract SSM parameter it publishes — so an operator can eyeball the
 * effective shape instead of inferring it from the config fields.
 */
export function describeEdge(edge: EdgeShape): string {
  const where = {
    none: "no TLS (plain HTTP)",
    nlb: "TLS terminates at the load balancer",
    envoy: "TLS terminates at the Envoy proxy",
  }[edge.termination];
  const cert = {
    none: "no certificate",
    "acm-issued": "cert issued in ACM",
    "acm-imported": `cert ${edge.certificateArn}`,
    "in-cluster-secret": `cert from secret ${edge.tlsSecretName}`,
  }[edge.certificateSource];
  const host = edge.hostname || "(load balancer address)";
  const dns = edge.dnsMode === "route53" ? `Route 53 ${edge.hostedZoneId}` : "external DNS";
  const loadBalancer =
    edge.scheme === "internet-facing"
      ? "internet-facing load balancer with Elastic IPs"
      : edge.privateIps.length > 0
        ? `internal load balancer pinned to ${edge.privateIps.join(", ")}`
        : "internal load balancer with addresses it chooses itself";
  const reach =
    edge.sourceRanges.length > 0
      ? `reachable from ${edge.sourceRanges.join(", ")}`
      : "reachable from any admitted source";
  return (
    `${where} on port ${edge.port}; host ${host}; ${cert}; DNS ${dns}; ` +
    `${loadBalancer}; ${reach}`
  );
}

/**
 * Serialise the shape for SSM and the deploy env contract.
 *
 * One parameter rather than a scalar per field: SSM rejects an empty string, so
 * a per-field layout forced every optional value through a `"none"` sentinel
 * that each consumer had to remember to decode (and mostly did not — a literal
 * "none" reached a rendered manifest more than once). JSON carries empty
 * strings, so there is nothing to encode and nothing to decode.
 */
export function edgeToJson(edge: EdgeShape): string {
  return JSON.stringify(edge);
}
