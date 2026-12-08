/**
 * Tests for the resolved network placement.
 *
 * This module exists because "which subnets" had two answers that could
 * disagree: what the operator wrote in the deployment config, and what
 * `Vpc.fromVpcAttributes` reports back. The import path performs no lookup, so
 * the second is only ever a copy of the first — and a lossy one, since an empty
 * list reads as "no subnets" rather than as a configuration error. What follows
 * pins that the config wins, and that "empty" fails loudly instead of
 * propagating into a subnet group or an address list.
 */

import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import {
  assertEdgePrivateIpsFitPlacement,
  describeNetworkPlacement,
  requireEdgeSubnets,
  resolveNetworkPlacement,
} from "../../lib/config/network-placement";
import { deriveEdge } from "../../lib/config/edge";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig, type EnvConfigOverrides } from "../support/env-config";

const PRIVATE_IDS = ["subnet-priv1", "subnet-priv2", "subnet-priv3"];
const PUBLIC_IDS = ["subnet-pub1", "subnet-pub2", "subnet-pub3"];

/** An imported VPC, built exactly the way the network stack builds one. */
function importedVpc(cfg: EnvironmentConfig, scope: cdk.Stack): ec2.IVpc {
  return ec2.Vpc.fromVpcAttributes(scope, "Vpc", {
    vpcId: cfg.vpcId,
    availabilityZones: ["us-east-1a", "us-east-1b", "us-east-1c"],
    privateSubnetIds: [...cfg.privateSubnetIds],
    publicSubnetIds: [...cfg.publicSubnetIds],
    vpcCidrBlock: cfg.vpcCidr,
  });
}

function importedConfig(
  overrides: EnvConfigOverrides = {}
): EnvironmentConfig {
  return makeEnvConfig({
    name: "byovpc",
    networkMode: "import",
    vpcId: "vpc-0123456789abcdef0",
    privateSubnetIds: PRIVATE_IDS,
    publicSubnetIds: PUBLIC_IDS,
    ...overrides,
  });
}

function stack(): cdk.Stack {
  return new cdk.Stack(new cdk.App(), "S", {
    env: { account: "123456789012", region: "us-east-1" },
  });
}

describe("resolveNetworkPlacement", () => {
  describe("imported VPC", () => {
    it("takes the workload subnets from the config, in order", () => {
      const cfg = importedConfig();
      const scope = stack();
      const placement = resolveNetworkPlacement(cfg, importedVpc(cfg, scope));

      expect(placement.source).toBe("import");
      expect(placement.workloadSubnets.map((s) => s.subnetId)).toEqual(
        PRIVATE_IDS
      );
    });

    it("puts an internet-facing edge in the public subnets", () => {
      const cfg = importedConfig({ edge: { scheme: "internet-facing" } });
      const scope = stack();
      const placement = resolveNetworkPlacement(cfg, importedVpc(cfg, scope));

      expect(placement.edgeSubnets.map((s) => s.subnetId)).toEqual(PUBLIC_IDS);
    });

    it("puts an internal edge in the private subnets", () => {
      const cfg = importedConfig({ edge: { scheme: "internal" } });
      const scope = stack();
      const placement = resolveNetworkPlacement(cfg, importedVpc(cfg, scope));

      expect(placement.edgeSubnets.map((s) => s.subnetId)).toEqual(PRIVATE_IDS);
    });

    it("deduplicates imported workload subnets that share an availability zone", () => {
      // An NLB takes one address per zone, but the import arm maps declared ids
      // one-to-one — so two private subnets in one AZ with scheme: internal would
      // place two edge interfaces in that zone. fromVpcAttributes assigns AZs by
      // index (subnet[i] -> availabilityZones[i % len]), so this list puts a1 and
      // a2 in us-east-1a and b1 in us-east-1b.
      const cfg = importedConfig({
        privateSubnetIds: ["subnet-a1", "subnet-a2", "subnet-b1"],
        publicSubnetIds: [],
        edge: { scheme: "internal" },
      });
      const scope = stack();
      const vpc = ec2.Vpc.fromVpcAttributes(scope, "Vpc", {
        vpcId: cfg.vpcId,
        availabilityZones: ["us-east-1a", "us-east-1a", "us-east-1b"],
        privateSubnetIds: [...cfg.privateSubnetIds],
        publicSubnetIds: [...cfg.publicSubnetIds],
        vpcCidrBlock: cfg.vpcCidr,
      });

      const placement = resolveNetworkPlacement(cfg, vpc);

      expect(placement.workloadSubnets.map((s) => s.subnetId)).toEqual([
        "subnet-a1",
        "subnet-b1",
      ]);
      // scheme: internal, so the edge lands in the (now deduplicated) workload
      // tier — one subnet per zone, as an NLB requires.
      expect(placement.edgeSubnets.map((s) => s.subnetId)).toEqual([
        "subnet-a1",
        "subnet-b1",
      ]);
    });

    it("carries the availability zone the import assigned each subnet", () => {
      const cfg = importedConfig();
      const scope = stack();
      const placement = resolveNetworkPlacement(cfg, importedVpc(cfg, scope));

      expect(placement.workloadSubnets.map((s) => s.availabilityZone)).toEqual([
        "us-east-1a",
        "us-east-1b",
        "us-east-1c",
      ]);
    });

    it("fails with an actionable message when no private subnets are supplied", () => {
      // The deploy-breaking case: fromVpcAttributes accepts an empty list, and
      // the empty subnet group only fails once CloudFormation is running.
      const cfg = importedConfig({ privateSubnetIds: [] });
      const scope = stack();
      const vpc = importedVpc(cfg, scope);

      expect(() => resolveNetworkPlacement(cfg, vpc)).toThrow(
        /network\.privateSubnetIds/
      );
      expect(() => resolveNetworkPlacement(cfg, vpc)).toThrow(
        new RegExp(cfg.vpcId)
      );
      // It must say what those subnets are FOR, so the operator knows what to
      // supply rather than just which key is missing.
      expect(() => resolveNetworkPlacement(cfg, vpc)).toThrow(
        /cache.*database.*nodes/
      );
    });

    it("does not require public subnets when nothing needs an edge", () => {
      // An environment served on the load balancer's own hostname has no ingress
      // stack, so demanding public subnets would reject a valid config.
      const cfg = importedConfig({ publicSubnetIds: [] });
      const scope = stack();

      const placement = resolveNetworkPlacement(cfg, importedVpc(cfg, scope));
      expect(placement.edgeSubnets).toEqual([]);
      expect(placement.workloadSubnets).toHaveLength(3);
    });
  });

  describe("created VPC", () => {
    /** A VPC shaped like the one the network stack creates. */
    function createdVpc(scope: cdk.Stack): ec2.Vpc {
      return new ec2.Vpc(scope, "Created", {
        maxAzs: 3,
        subnetConfiguration: [
          { name: "public", subnetType: ec2.SubnetType.PUBLIC, cidrMask: 24 },
          {
            name: "private",
            subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS,
            cidrMask: 20,
          },
        ],
      });
    }

    it("reads both tiers off the VPC it built, one subnet per zone", () => {
      const cfg = makeEnvConfig({ name: "created" });
      const scope = stack();
      const vpc = createdVpc(scope);

      const placement = resolveNetworkPlacement(cfg, vpc);

      expect(placement.source).toBe("create");
      expect(placement.workloadSubnets.map((s) => s.subnetId)).toEqual(
        vpc.privateSubnets.map((s) => s.subnetId)
      );
      expect(placement.edgeSubnets.map((s) => s.subnetId)).toEqual(
        vpc.publicSubnets.map((s) => s.subnetId)
      );
    });

    it("can place an internal edge in a created VPC's private subnets", () => {
      const cfg = makeEnvConfig({
        name: "created",
        edge: { scheme: "internal" },
      });
      const scope = stack();
      const vpc = createdVpc(scope);

      const placement = resolveNetworkPlacement(cfg, vpc);
      expect(placement.edgeSubnets.map((s) => s.subnetId)).toEqual(
        vpc.privateSubnets.map((s) => s.subnetId)
      );
    });
  });
});

describe("requireEdgeSubnets", () => {
  it("returns the edge subnets when there are any", () => {
    const cfg = importedConfig();
    const scope = stack();
    const placement = resolveNetworkPlacement(cfg, importedVpc(cfg, scope));

    expect(requireEdgeSubnets(placement, cfg.edge)).toHaveLength(3);
  });

  it("names the private subnets when an internal edge has none", () => {
    // Reachable through the raw CDK context path, which bypasses the deployment
    // config's own checks — so the message still has to stand on its own.
    expect(() =>
      requireEdgeSubnets(
        { source: "import", workloadSubnets: [], edgeSubnets: [] },
        deriveEdge({ scheme: "internal" })
      )
    ).toThrow(/internal but this deployment has no private subnets/);
  });

  it("names the two ways out when an internet-facing edge has no public subnets", () => {
    const cfg = importedConfig({ publicSubnetIds: [] });
    const scope = stack();
    const placement = resolveNetworkPlacement(cfg, importedVpc(cfg, scope));

    expect(() => requireEdgeSubnets(placement, cfg.edge)).toThrow(
      /no public subnets/
    );
    expect(() => requireEdgeSubnets(placement, cfg.edge)).toThrow(
      /network\.publicSubnetIds/
    );
    expect(() => requireEdgeSubnets(placement, cfg.edge)).toThrow(
      /edge\.scheme: internal/
    );
  });
});

describe("assertEdgePrivateIpsFitPlacement", () => {
  const withIps = (ips: string[]) => {
    const cfg = importedConfig({
      edge: { scheme: "internal", privateIps: ips },
    });
    const scope = stack();
    return {
      placement: resolveNetworkPlacement(cfg, importedVpc(cfg, scope)),
      edge: cfg.edge,
    };
  };

  it("accepts an edge that pins nothing", () => {
    const { placement, edge } = withIps([]);
    expect(() =>
      assertEdgePrivateIpsFitPlacement(placement, edge)
    ).not.toThrow();
  });

  it("accepts one address per edge subnet", () => {
    const { placement, edge } = withIps([
      "10.0.10.20",
      "10.0.11.20",
      "10.0.12.20",
    ]);
    expect(() =>
      assertEdgePrivateIpsFitPlacement(placement, edge)
    ).not.toThrow();
  });

  it("refuses a partial list, since the rest would be dynamic anyway", () => {
    const { placement, edge } = withIps(["10.0.10.20"]);
    expect(() => assertEdgePrivateIpsFitPlacement(placement, edge)).toThrow(
      /1 address\(es\).*3 subnet\(s\)/
    );
  });
});

describe("describeNetworkPlacement", () => {
  // Subnets only. What the load balancer DOES with them — allocate Elastic IPs,
  // or take the addresses it was pinned to — is the edge's own shape, and
  // describeEdge says it. Describing one decision in two places is how the two
  // drift apart.
  it("names the source and both subnet tiers", () => {
    const cfg = importedConfig();
    const scope = stack();
    const summary = describeNetworkPlacement(
      resolveNetworkPlacement(cfg, importedVpc(cfg, scope))
    );

    expect(summary).toMatch(/import VPC/);
    expect(summary).toMatch(/3 workload subnet\(s\)/);
    expect(summary).toMatch(/3 edge subnet\(s\)/);
  });

  it("reports no edge subnets when there is nowhere to put a load balancer", () => {
    const cfg = importedConfig({ publicSubnetIds: [] });
    const scope = stack();
    const summary = describeNetworkPlacement(
      resolveNetworkPlacement(cfg, importedVpc(cfg, scope))
    );

    expect(summary).toMatch(/0 edge subnet\(s\)/);
  });
});
