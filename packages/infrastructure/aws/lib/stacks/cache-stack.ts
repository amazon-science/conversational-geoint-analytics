/**
 * Cache stack for Fangorn AWS infrastructure.
 *
 * Creates an ElastiCache Serverless cache (Valkey engine) for all AWS
 * environments. Dev environments use in-cluster Valkey via the Helm chart
 * (mode: "off" or "local"), so this stack's SSM outputs are unused there.
 */

import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import { ValkeyCache } from "../constructs/valkey-cache";
import {
  resourceName,
  getStandardTags,
  SSM_PATHS,
} from "../config/constants";
import { EnvironmentConfig } from "../config/environments";
import { NetworkPlacement } from "../config/network-placement";

export interface CacheStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
  /** Used for the security group and the in-VPC ingress CIDR only. */
  readonly vpc: ec2.IVpc;
  /** Resolved placement — its workload subnets host the cache. */
  readonly placement: NetworkPlacement;
  readonly eksSecurityGroup?: ec2.ISecurityGroup;
}

export class CacheStack extends cdk.Stack {
  public readonly securityGroup: ec2.ISecurityGroup;
  public readonly endpoint: string;

  constructor(scope: Construct, id: string, props: CacheStackProps) {
    super(scope, id, props);

    const { envConfig, vpc, placement } = props;

    const cacheSecurityGroup = new ec2.SecurityGroup(this, "CacheSecurityGroup", {
      vpc,
      securityGroupName: resourceName(envConfig.name, "cache", "sg"),
      description: "Security group for Fangorn ElastiCache Valkey",
      allowAllOutbound: false,
    });

    // Allow ingress from EKS pods (entire VPC private CIDR for simplicity;
    // EKS Auto Mode pods get IPs from the VPC)
    cacheSecurityGroup.addIngressRule(
      ec2.Peer.ipv4(vpc.vpcCidrBlock),
      ec2.Port.tcp(6379),
      "Allow Valkey access from VPC (EKS pods)"
    );

    // Topology (serverless vs node-based) is owned by the ValkeyCache construct;
    // either way it exposes one endpoint/port, so this stack does not branch.
    const cache = new ValkeyCache(this, "Valkey", {
      environment: envConfig.name,
      mode: envConfig.cacheMode,
      subnetIds: placement.workloadSubnets.map((subnet) => subnet.subnetId),
      securityGroup: cacheSecurityGroup,
      nodeType: envConfig.cacheNodeType,
      nodeCount: envConfig.cacheNodeCount,
    });
    const { endpoint, port } = cache;

    cdk.Tags.of(this).add("Component", "cache");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    this.securityGroup = cacheSecurityGroup;
    this.endpoint = endpoint;

    new ssm.StringParameter(this, "SsmCacheEndpoint", {
      parameterName: SSM_PATHS.cacheEndpoint(envConfig.name),
      stringValue: endpoint,
      description: "ElastiCache Valkey endpoint",
    });

    new ssm.StringParameter(this, "SsmCachePort", {
      parameterName: SSM_PATHS.cachePort(envConfig.name),
      stringValue: port,
      description: "ElastiCache Valkey port",
    });

    new cdk.CfnOutput(this, "CacheEndpoint", {
      value: endpoint,
      description: "ElastiCache Valkey endpoint",
      exportName: `${envConfig.name}-cache-endpoint`,
    });

    new cdk.CfnOutput(this, "CacheSecurityGroupId", {
      value: cacheSecurityGroup.securityGroupId,
      description: "Cache security group ID",
      exportName: `${envConfig.name}-cache-sg-id`,
    });
  }
}
