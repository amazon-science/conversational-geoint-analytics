/**
 * Valkey cache — an L2 construct that hides the ElastiCache topology choice.
 *
 * A region either offers ElastiCache Serverless or it does not. Where it does,
 * we run the serverless variant (no node sizing to choose); where it does not,
 * we run a node-based replication group sized from config. Both speak the
 * Valkey protocol on 6379, so every consumer sees the same thing: an
 * {@link endpoint} and a {@link port}. The stack that composes this construct
 * does not branch on topology — it reads those two properties.
 */

import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as elasticache from "aws-cdk-lib/aws-elasticache";
import { Construct } from "constructs";
import { resourceName } from "../config/constants";
import { CacheMode } from "../config/deployment-config";

/** Port every Valkey topology listens on; consumers never see anything else. */
const VALKEY_PORT = 6379;

export interface ValkeyCacheProps {
  /** Environment name — drives resource naming. */
  readonly environment: string;
  /**
   * Topology. `node-based` builds a replication group; anything else builds the
   * serverless cache. Gated upstream by the deployment-config capability matrix,
   * so only `serverless`/`node-based` reach here.
   */
  readonly mode: CacheMode;
  /**
   * Subnets the cache is placed in — the resolved workload placement, NOT
   * `vpc.privateSubnets`. Under an imported VPC the latter reflects only what
   * `fromVpcAttributes` was told, so it can be empty and would produce a subnet
   * group with no subnets: valid CloudFormation, failed deploy.
   */
  readonly subnetIds: readonly string[];
  readonly securityGroup: ec2.ISecurityGroup;
  /** Node instance type — node-based mode only. */
  readonly nodeType: string;
  /** Node count — node-based mode only; > 1 enables Multi-AZ failover. */
  readonly nodeCount: number;
}

export class ValkeyCache extends Construct {
  /** Primary endpoint address; consumers connect here regardless of topology. */
  public readonly endpoint: string;
  /** Endpoint port (always {@link VALKEY_PORT}, surfaced as a string for SSM). */
  public readonly port: string;

  constructor(scope: Construct, id: string, props: ValkeyCacheProps) {
    super(scope, id);

    const { endpoint, port } =
      props.mode === "node-based"
        ? this.buildNodeBased(props)
        : this.buildServerless(props);

    this.endpoint = endpoint;
    this.port = port;
  }

  /**
   * ElastiCache Serverless (Valkey) — the default. Scales capacity
   * automatically; no node sizing to choose.
   */
  private buildServerless(props: ValkeyCacheProps): {
    endpoint: string;
    port: string;
  } {
    const cache = new elasticache.CfnServerlessCache(this, "Resource", {
      serverlessCacheName: resourceName(props.environment, "valkey"),
      engine: "valkey",
      majorEngineVersion: "8",
      subnetIds: [...props.subnetIds],
      securityGroupIds: [props.securityGroup.securityGroupId],
      description: `Fangorn ${props.environment} Valkey cache`,
    });
    // Preserve the pre-refactor logical ID. Nesting this in the construct would
    // otherwise rename it (ValkeyCache -> Valkey<hash>), and since the
    // serverless cache name is fixed (fangorn-<env>-valkey), CloudFormation
    // would try to create the replacement before deleting the old one and fail
    // on the name conflict — replacing the live cache in every existing env.
    cache.overrideLogicalId("ValkeyCache");
    return { endpoint: cache.attrEndpointAddress, port: cache.attrEndpointPort };
  }

  /**
   * Node-based ElastiCache replication group (Valkey) — the portable managed
   * alternative for regions without the serverless variant.
   *
   * Multi-AZ + automatic failover are enabled whenever there is more than one
   * node, so a node loss does not take the cache down; encryption in
   * transit/at rest match the security posture the serverless cache provides by
   * default. Clients connect to the primary endpoint, which failover re-points,
   * so services need no reconnection logic.
   */
  private buildNodeBased(props: ValkeyCacheProps): {
    endpoint: string;
    port: string;
  } {
    const subnetGroup = new elasticache.CfnSubnetGroup(this, "SubnetGroup", {
      description: `Fangorn ${props.environment} cache subnet group`,
      subnetIds: [...props.subnetIds],
      cacheSubnetGroupName: resourceName(props.environment, "cache", "subnets"),
    });

    // Failover requires >= 2 nodes; a single-node group cannot enable it.
    const multiAz = props.nodeCount > 1;

    const group = new elasticache.CfnReplicationGroup(this, "Resource", {
      replicationGroupId: resourceName(props.environment, "valkey"),
      replicationGroupDescription: `Fangorn ${props.environment} Valkey cache`,
      engine: "valkey",
      engineVersion: "8.0",
      cacheNodeType: props.nodeType,
      numCacheClusters: props.nodeCount,
      automaticFailoverEnabled: multiAz,
      multiAzEnabled: multiAz,
      cacheSubnetGroupName: subnetGroup.ref,
      securityGroupIds: [props.securityGroup.securityGroupId],
      port: VALKEY_PORT,
      atRestEncryptionEnabled: true,
      transitEncryptionEnabled: true,
    });

    return {
      endpoint: group.attrPrimaryEndPointAddress,
      port: group.attrPrimaryEndPointPort,
    };
  }
}
