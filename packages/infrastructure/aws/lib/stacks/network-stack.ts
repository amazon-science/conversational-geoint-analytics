/**
 * Network stack for Fangorn AWS infrastructure.
 *
 * Two modes, chosen by config (the deployment config -> networkMode):
 *
 *   create (default) — builds a 2-tier VPC (public + private) across the
 *                      configured number of AZs, with VPC endpoints for AWS
 *                      services to reduce NAT cost and keep traffic private.
 *   import           — deploys into a VPC the operator already has, given its
 *                      id and subnet ids. Nothing network-level is created;
 *                      this is for environments where the operator does not own
 *                      VPC creation or must use shared/pre-provisioned subnets.
 *
 * Either way the stack exposes the same `vpc` / `privateSubnets` /
 * `publicSubnets`, so every downstream stack consumes it identically — plus a
 * resolved {@link NetworkPlacement}, which is what any stack PLACING a resource
 * in a subnet should read. See `config/network-placement.ts` for why the two are
 * not the same thing under an imported VPC.
 */

import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Construct } from "constructs";
import { resourceName, getStandardTags } from "../config/constants";
import { EnvironmentConfig } from "../config/environments";
import {
  NetworkPlacement,
  describeNetworkPlacement,
  resolveNetworkPlacement,
} from "../config/network-placement";

export interface NetworkStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
}

export class NetworkStack extends cdk.Stack {
  public readonly vpc: ec2.IVpc;
  public readonly privateSubnets: ec2.ISubnet[];
  public readonly publicSubnets: ec2.ISubnet[];
  /** Where downstream stacks place resources; resolved once, read everywhere. */
  public readonly placement: NetworkPlacement;

  constructor(scope: Construct, id: string, props: NetworkStackProps) {
    super(scope, id, props);

    const { envConfig } = props;

    const vpc =
      envConfig.networkMode === "import"
        ? this.importVpc(envConfig)
        : this.createVpc(envConfig);

    cdk.Tags.of(this).add("Component", "network");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    this.vpc = vpc;
    this.privateSubnets = vpc.privateSubnets;
    this.publicSubnets = vpc.publicSubnets;
    this.placement = resolveNetworkPlacement(envConfig, vpc);

    new cdk.CfnOutput(this, "VpcId", {
      value: vpc.vpcId,
      description: "VPC ID",
      exportName: `${envConfig.name}-vpc-id`,
    });

    new cdk.CfnOutput(this, "PrivateSubnetIds", {
      value: this.placement.workloadSubnets.map((s) => s.subnetId).join(","),
      description: "Private subnet IDs",
      exportName: `${envConfig.name}-private-subnet-ids`,
    });

    new cdk.CfnOutput(this, "NetworkPlacement", {
      value: describeNetworkPlacement(this.placement),
      description: "Resolved subnet placement and edge address allocation",
    });
  }

  /**
   * Import an existing VPC by id + subnet ids.
   *
   * `fromVpcAttributes` maps the supplied private/public subnet ids onto the
   * PRIVATE_WITH_EGRESS / PUBLIC selection every downstream stack uses, so no
   * other stack needs a special import path. The operator is responsible for
   * the imported subnets having outbound routing (a NAT or equivalent) and
   * carrying the load-balancer discovery tags — this stack cannot add tags to
   * subnets it did not create, so those must already be present.
   */
  private importVpc(envConfig: EnvironmentConfig): ec2.IVpc {
    // Derive the AZ list from the subnets. fromVpcAttributes requires
    // availabilityZones to be the same length as the subnet id arrays; the
    // real AZ names are only needed for lookups this deploy does not do, so
    // synthetic per-index AZs in the region are sufficient and avoid asking the
    // operator for information CDK does not actually use here.
    const azCount = Math.max(
      envConfig.privateSubnetIds.length,
      envConfig.publicSubnetIds.length,
      1
    );
    const availabilityZones = Array.from(
      { length: azCount },
      (_unused, i) => cdk.Stack.of(this).availabilityZones[i] ?? `${envConfig.region}${"abcdefgh"[i]}`
    );

    // Pass the VPC CIDR through. Downstream stacks build security-group ingress
    // rules from `vpc.vpcCidrBlock` ("allow pods in this VPC"), and an imported
    // VPC does not know its own CIDR unless we supply it — without this,
    // synth fails with CannotPerformOperationVpcCidr. The operator sets
    // `network.cidr` to their VPC's actual range; it defaults to the standard
    // /16 the create path uses.
    return ec2.Vpc.fromVpcAttributes(this, "Vpc", {
      vpcId: envConfig.vpcId,
      availabilityZones,
      privateSubnetIds: [...envConfig.privateSubnetIds],
      publicSubnetIds: [...envConfig.publicSubnetIds],
      vpcCidrBlock: envConfig.vpcCidr,
    });
  }

  /** Create a new 2-tier VPC sized from config. */
  private createVpc(envConfig: EnvironmentConfig): ec2.Vpc {
    const vpc = new ec2.Vpc(this, "Vpc", {
      vpcName: resourceName(envConfig.name, "vpc"),
      ipAddresses: ec2.IpAddresses.cidr(envConfig.vpcCidr),
      maxAzs: envConfig.azCount,
      natGateways: envConfig.natGateways,
      subnetConfiguration: [
        {
          name: "public",
          subnetType: ec2.SubnetType.PUBLIC,
          cidrMask: 24,
          mapPublicIpOnLaunch: false,
        },
        {
          name: "private",
          subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS,
          cidrMask: 20,
        },
      ],
      enableDnsHostnames: true,
      enableDnsSupport: true,
    });

    vpc.addFlowLog("FlowLog", {
      destination: ec2.FlowLogDestination.toCloudWatchLogs(),
      trafficType: ec2.FlowLogTrafficType.REJECT,
    });

    // Tag subnets for AWS Load Balancer Controller discovery
    for (const subnet of vpc.publicSubnets) {
      cdk.Tags.of(subnet).add("kubernetes.io/role/elb", "1");
    }
    for (const subnet of vpc.privateSubnets) {
      cdk.Tags.of(subnet).add("kubernetes.io/role/internal-elb", "1");
    }

    // VPC endpoints are optional: an environment whose VPC already provides
    // private routing to in-region services (or that forbids endpoint
    // creation) sets createVpcEndpoints=false and creates none of them.
    if (envConfig.createVpcEndpoints) {
      this.addVpcEndpoints(vpc);
    }

    return vpc;
  }

  private addVpcEndpoints(vpc: ec2.Vpc): void {
    // Gateway endpoints (free)
    vpc.addGatewayEndpoint("S3Endpoint", {
      service: ec2.GatewayVpcEndpointAwsService.S3,
    });

    vpc.addGatewayEndpoint("DynamoDbEndpoint", {
      service: ec2.GatewayVpcEndpointAwsService.DYNAMODB,
    });

    // Interface endpoints (cost per hour + data transfer)
    const interfaceEndpoints = [
      { id: "EcrApi", service: ec2.InterfaceVpcEndpointAwsService.ECR },
      { id: "EcrDkr", service: ec2.InterfaceVpcEndpointAwsService.ECR_DOCKER },
      {
        id: "SecretsManager",
        service: ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER,
      },
      { id: "Sts", service: ec2.InterfaceVpcEndpointAwsService.STS },
      {
        id: "CloudWatchLogs",
        service: ec2.InterfaceVpcEndpointAwsService.CLOUDWATCH_LOGS,
      },
      {
        id: "CloudWatch",
        service: ec2.InterfaceVpcEndpointAwsService.CLOUDWATCH_MONITORING,
      },
      { id: "Ssm", service: ec2.InterfaceVpcEndpointAwsService.SSM },
      {
        id: "SsmMessages",
        service: ec2.InterfaceVpcEndpointAwsService.SSM_MESSAGES,
      },
      {
        id: "Ec2Messages",
        service: ec2.InterfaceVpcEndpointAwsService.EC2_MESSAGES,
      },
      {
        id: "ElasticLoadBalancing",
        service: ec2.InterfaceVpcEndpointAwsService.ELASTIC_LOAD_BALANCING,
      },
      {
        id: "Bedrock",
        service: ec2.InterfaceVpcEndpointAwsService.BEDROCK_RUNTIME,
      },
    ];

    for (const endpoint of interfaceEndpoints) {
      vpc.addInterfaceEndpoint(endpoint.id, {
        service: endpoint.service,
        privateDnsEnabled: true,
        subnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS },
      });
    }
  }
}
