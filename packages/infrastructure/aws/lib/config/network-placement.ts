/**
 * Resolved network placement — the one answer to "which subnets does this
 * deployment put things in".
 *
 * Every stack that places a resource in a subnet reads this, and nothing
 * re-derives it. That matters because the two placement modes carry their
 * subnets very differently:
 *
 *   create — this deploy builds the VPC, so the subnet ids exist only as CDK
 *            tokens on the `ec2.Vpc` object.
 *   import — the OPERATOR states the subnet ids in the deployment config, and
 *            `ec2.Vpc.fromVpcAttributes` performs no lookup. Reading
 *            `vpc.privateSubnets` back out is therefore a round trip through a
 *            construct that only knows what it was told — and if the config's
 *            list was empty, it silently yields an empty list rather than an
 *            error. An empty list reaches CloudFormation as an empty subnet
 *            group, which fails the deploy with nothing pointing at the cause.
 *
 * So `import` reads the config directly and this module is the single place that
 * decides what "empty" means. A third mode (say, discovering subnets by tag)
 * adds one arm to {@link resolveNetworkPlacement} and nothing else changes.
 */

import * as ec2 from "aws-cdk-lib/aws-ec2";
import type { NetworkMode } from "./deployment-config";
import type { EdgeShape } from "./edge";
import type { EnvironmentConfig } from "./environments";

/** A subnet and the availability zone it is in. */
export interface PlacedSubnet {
  readonly subnetId: string;
  readonly availabilityZone: string;
}

/**
 * Where this deployment places things, resolved once.
 *
 * Subnets only. The load balancer's scheme and its pinned addresses are declared
 * on the EDGE (`edge.scheme` / `edge.privateIps`, see `edge.ts`) and read from
 * there — restating them here would give two answers to one question. The scheme
 * is an INPUT to this resolution, because it decides which tier the edge sits in.
 */
export interface NetworkPlacement {
  /** Which mode produced these subnets — `create` or `import`. */
  readonly source: NetworkMode;
  /**
   * Subnets that host in-VPC managed services: the cache subnet group, the
   * database subnet group, and the cluster's nodes. The private tier.
   */
  readonly workloadSubnets: readonly PlacedSubnet[];
  /**
   * Subnets the edge load balancer's addresses live in — the public tier for an
   * internet-facing scheme, the private tier for an internal one.
   */
  readonly edgeSubnets: readonly PlacedSubnet[];
}

/**
 * Resolve the placement for an environment.
 *
 * Validates the WORKLOAD subnets here, because every environment needs them —
 * a database, a cache, and cluster nodes are not optional. The edge subnets are
 * validated by {@link requireEdgeSubnets} instead, at the one stack that needs
 * them, so an environment with no edge (served on the load balancer's own
 * hostname) is not asked for subnets it will never use.
 *
 * @param envConfig Resolved environment config — the operator's stated intent.
 * @param vpc The VPC, created or imported.
 * @throws If the deployment has no usable workload subnets.
 */
export function resolveNetworkPlacement(
  envConfig: EnvironmentConfig,
  vpc: ec2.IVpc
): NetworkPlacement {
  const { workloadSubnets: rawWorkload, publicSubnets: rawPublic } =
    envConfig.networkMode === "import"
      ? importedSubnets(envConfig, vpc)
      : createdSubnets(vpc);

  const workloadSubnets = onePerZone(rawWorkload);
  const publicSubnets = onePerZone(rawPublic);

  // The scheme decides which tier the edge sits in; the mode decides only where
  // the subnets come from. Selecting the tier once here keeps that rule in one
  // place, so a new mode adds an arm above and a new scheme changes this line.
  const edgeSubnets =
    envConfig.edge.scheme === "internal" ? workloadSubnets : publicSubnets;

  if (workloadSubnets.length === 0) {
    throw new Error(
      envConfig.networkMode === "import"
        ? `network.mode is import but no private subnet ids were supplied for VPC ` +
          `${envConfig.vpcId}. Set network.privateSubnetIds to at least two ` +
          "subnets in different availability zones — they are where the cache, " +
          "the database, and the cluster nodes are placed, and the import path " +
          "cannot discover them from the VPC id."
        : "the created VPC produced no private subnets, so there is nowhere to " +
          "place the cache or the database. Check network.azCount and " +
          "network.cidr."
    );
  }

  return { source: envConfig.networkMode, workloadSubnets, edgeSubnets };
}

/**
 * The edge subnets, or a named failure.
 *
 * Called by the stack that allocates the load balancer's addresses. An
 * internet-facing scheme needs public subnets to hold Elastic IPs; an internal
 * one needs the private subnets. Either way, having none is a configuration
 * error and not something to paper over with an empty address list.
 */
export function requireEdgeSubnets(
  placement: NetworkPlacement,
  edge: EdgeShape
): readonly PlacedSubnet[] {
  if (placement.edgeSubnets.length > 0) return placement.edgeSubnets;

  throw new Error(
    edge.scheme === "internet-facing"
      ? "edge.scheme is internet-facing but this deployment has no public " +
        "subnets, so no Elastic IP can be allocated for the load balancer. " +
        "Supply network.publicSubnetIds, or set edge.scheme: internal to place " +
        "the load balancer in the private subnets."
      : "edge.scheme is internal but this deployment has no private subnets to " +
        "place the load balancer in. Set network.privateSubnetIds."
  );
}

/**
 * Reject pinned addresses that do not fit where the edge is actually placed.
 *
 * An internal load balancer takes one address per edge subnet. A partial list
 * would leave some interfaces dynamic, defeating the point of pinning them. The
 * config resolver holds the same rule for an imported VPC, whose declared subnet
 * ids it can count without synthesizing; this is where a CREATED VPC's subnets
 * first become countable, so both are needed.
 *
 * @throws If the address count and the edge subnet count disagree.
 */
export function assertEdgePrivateIpsFitPlacement(
  placement: NetworkPlacement,
  edge: EdgeShape
): void {
  if (edge.privateIps.length === 0) return;

  if (edge.privateIps.length !== placement.edgeSubnets.length) {
    throw new Error(
      `edge.privateIps has ${edge.privateIps.length} address(es) but the load ` +
        `balancer is placed in ${placement.edgeSubnets.length} subnet(s). ` +
        "Supply one address per subnet, each inside that subnet's CIDR, in the " +
        "same order."
    );
  }
}

/**
 * One line naming which subnets this deployment resolved, for a stack output.
 *
 * The edge's own shape — scheme, addresses, TLS — is described by
 * {@link describeEdge} and output by the ingress stack; this covers only what
 * placement decides.
 */
export function describeNetworkPlacement(placement: NetworkPlacement): string {
  return (
    `${placement.source} VPC; ${placement.workloadSubnets.length} workload ` +
    `subnet(s); ${placement.edgeSubnets.length} edge subnet(s)`
  );
}

/**
 * Subnets for an imported VPC, taken from the config rather than from the VPC.
 *
 * The availability zones are the only thing the operator does not state, and
 * `fromVpcAttributes` assigns them to the supplied ids by index — so reading
 * them back off the construct is the one round trip that is still correct, and
 * it keeps a single definition of that mapping.
 */
function importedSubnets(
  envConfig: EnvironmentConfig,
  vpc: ec2.IVpc
): { workloadSubnets: PlacedSubnet[]; publicSubnets: PlacedSubnet[] } {
  const azFor = (subnets: readonly ec2.ISubnet[], index: number): string =>
    subnets[index]?.availabilityZone ?? vpc.availabilityZones[index] ?? "";

  return {
    workloadSubnets: envConfig.privateSubnetIds.map((subnetId, index) => ({
      subnetId,
      availabilityZone: azFor(vpc.privateSubnets, index),
    })),
    publicSubnets: envConfig.publicSubnetIds.map((subnetId, index) => ({
      subnetId,
      availabilityZone: azFor(vpc.publicSubnets, index),
    })),
  };
}

/** Subnets for a VPC this deploy created, read off the constructed VPC. */
function createdSubnets(vpc: ec2.IVpc): {
  workloadSubnets: PlacedSubnet[];
  publicSubnets: PlacedSubnet[];
} {
  const place = (subnets: readonly ec2.ISubnet[]): PlacedSubnet[] =>
    subnets.map((subnet) => ({
      subnetId: subnet.subnetId,
      availabilityZone: subnet.availabilityZone,
    }));
  return {
    workloadSubnets: place(vpc.privateSubnets),
    publicSubnets: place(vpc.publicSubnets),
  };
}

/**
 * One subnet per availability zone.
 *
 * A load balancer takes one address per zone, and a subnet group gains nothing
 * from two subnets in the same zone. Applied by {@link resolveNetworkPlacement}
 * to both arms' output, so the imported arm — which maps declared ids one-to-one
 * — is deduplicated the same as the created one.
 */
function onePerZone(subnets: readonly PlacedSubnet[]): PlacedSubnet[] {
  const seen = new Set<string>();
  const placed: PlacedSubnet[] = [];
  for (const subnet of subnets) {
    if (seen.has(subnet.availabilityZone)) continue;
    seen.add(subnet.availabilityZone);
    placed.push(subnet);
  }
  return placed;
}
