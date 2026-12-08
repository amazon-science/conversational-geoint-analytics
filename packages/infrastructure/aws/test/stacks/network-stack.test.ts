/**
 * Tests for NetworkStack with cdk-nag security compliance.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import { NetworkStack } from "../../lib/stacks/network-stack";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig } from "../support/env-config";

describe("NetworkStack", () => {
  let app: cdk.App;
  let stack: NetworkStack;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "test" });

    stack = new NetworkStack(app, "TestNetworkStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
    });
  });

  describe("VPC configuration", () => {
    test("creates VPC with correct CIDR", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::VPC", {
        CidrBlock: "10.0.0.0/16",
        EnableDnsHostnames: true,
        EnableDnsSupport: true,
      });
    });

    test("creates public and private subnets across 3 AZs", () => {
      const template = cdk.assertions.Template.fromStack(stack);

      // Should have 3 public subnets
      template.resourceCountIs("AWS::EC2::Subnet", 6); // 3 public + 3 private
    });

    test("creates NAT Gateway for private subnet egress", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.resourceCountIs("AWS::EC2::NatGateway", 1);
    });

    test("creates VPC Flow Logs", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::FlowLog", {
        TrafficType: "REJECT",
      });
    });
  });

  describe("VPC Endpoints", () => {
    test("creates S3 gateway endpoint", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      const endpoints = template.findResources("AWS::EC2::VPCEndpoint");
      const s3Endpoints = Object.values(endpoints).filter(
        (e: Record<string, unknown>) => {
          const props = e.Properties as Record<string, unknown>;
          const serviceName = JSON.stringify(props.ServiceName);
          return (
            props.VpcEndpointType === "Gateway" && serviceName.includes("s3")
          );
        }
      );
      expect(s3Endpoints.length).toBe(1);
    });

    test("creates DynamoDB gateway endpoint", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      const endpoints = template.findResources("AWS::EC2::VPCEndpoint");
      const dynamoEndpoints = Object.values(endpoints).filter(
        (e: Record<string, unknown>) => {
          const props = e.Properties as Record<string, unknown>;
          const serviceName = JSON.stringify(props.ServiceName);
          return (
            props.VpcEndpointType === "Gateway" &&
            serviceName.includes("dynamodb")
          );
        }
      );
      expect(dynamoEndpoints.length).toBe(1);
    });

    test("creates ECR interface endpoints", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::VPCEndpoint", {
        ServiceName: Match.stringLikeRegexp(".*ecr\\.api$"),
        VpcEndpointType: "Interface",
        PrivateDnsEnabled: true,
      });
    });

    test("creates Secrets Manager interface endpoint", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::VPCEndpoint", {
        ServiceName: Match.stringLikeRegexp(".*secretsmanager$"),
        VpcEndpointType: "Interface",
        PrivateDnsEnabled: true,
      });
    });

    test("creates Bedrock Runtime interface endpoint", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::VPCEndpoint", {
        ServiceName: Match.stringLikeRegexp(".*bedrock-runtime$"),
        VpcEndpointType: "Interface",
        PrivateDnsEnabled: true,
      });
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks with suppressions", () => {
      cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ verbose: true }));

      NagSuppressions.addStackSuppressions(stack, [
        {
          id: "AwsSolutions-VPC7",
          reason: "VPC Flow Logs are enabled to CloudWatch Logs",
        },
      ]);

      const errors = Annotations.fromStack(stack).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );

      // Filter out suppressed errors
      const unsuppressedErrors = errors.filter(
        (e) => !(e.entry.data?.toString() ?? "").includes("VPC7")
      );

      expect(unsuppressedErrors).toHaveLength(0);
    });

    test("passes NIST 800-53 Rev 5 checks with suppressions", () => {
      const nistApp = new cdk.App();
      const nistStack = new NetworkStack(nistApp, "NistNetworkStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
      });

      cdk.Aspects.of(nistStack).add(new NIST80053R5Checks({ verbose: true }));

      NagSuppressions.addStackSuppressions(nistStack, [
        {
          id: "NIST.800.53.R5-VPCFlowLogsEnabled",
          reason: "VPC Flow Logs are enabled to CloudWatch Logs",
        },
        {
          id: "NIST.800.53.R5-VPCNoUnrestrictedRouteToIGW",
          reason: "Public subnets require IGW routes for NAT Gateway and ALB access",
        },
        {
          id: "NIST.800.53.R5-IAMNoInlinePolicy",
          reason: "Inline policy for VPC Flow Logs IAM role is CDK-generated",
        },
        {
          id: "NIST.800.53.R5-CloudWatchLogGroupEncrypted",
          reason: "Using default encryption for VPC Flow Logs in non-prod; KMS in production",
        },
      ]);

      const errors = Annotations.fromStack(nistStack).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );

      expect(errors).toHaveLength(0);
    });
  });

  describe("production configuration", () => {
    test("creates 3 NAT Gateways in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new NetworkStack(app, "ProdNetworkStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.resourceCountIs("AWS::EC2::NatGateway", 3);
    });
  });

  describe("configurable sizing (create mode)", () => {
    let counter = 0;
    function sizedStack(overrides: Partial<EnvironmentConfig>) {
      const cfg = makeEnvConfig({ name: "test", ...overrides });
      return cdk.assertions.Template.fromStack(
        new NetworkStack(app, `SizedNet${counter++}`, {
          env: { account: cfg.account, region: cfg.region },
          envConfig: cfg,
        })
      );
    }

    test("uses the configured CIDR", () => {
      const template = sizedStack({ vpcCidr: "172.16.0.0/16" });
      template.hasResourceProperties("AWS::EC2::VPC", {
        CidrBlock: "172.16.0.0/16",
      });
    });

    test("uses the configured AZ count (2 AZs -> 4 subnets)", () => {
      const template = sizedStack({ azCount: 2 });
      template.resourceCountIs("AWS::EC2::Subnet", 4); // 2 public + 2 private
    });

    test("uses the configured NAT gateway count", () => {
      const template = sizedStack({ natGateways: 2, azCount: 2 });
      template.resourceCountIs("AWS::EC2::NatGateway", 2);
    });
  });

  describe("optional VPC endpoints", () => {
    test("creates none when createVpcEndpoints is false", () => {
      const cfg = makeEnvConfig({ name: "test", createVpcEndpoints: false });
      const template = cdk.assertions.Template.fromStack(
        new NetworkStack(app, "NoEndpointsNet", {
          env: { account: cfg.account, region: cfg.region },
          envConfig: cfg,
        })
      );
      template.resourceCountIs("AWS::EC2::VPCEndpoint", 0);
    });

    test("still creates the VPC and subnets without endpoints", () => {
      // Turning endpoints off must not gut the network — pods still need subnets.
      const cfg = makeEnvConfig({ name: "test", createVpcEndpoints: false });
      const template = cdk.assertions.Template.fromStack(
        new NetworkStack(app, "NoEndpointsNet2", {
          env: { account: cfg.account, region: cfg.region },
          envConfig: cfg,
        })
      );
      template.resourceCountIs("AWS::EC2::VPC", 1);
      template.resourceCountIs("AWS::EC2::Subnet", 6);
    });
  });

  describe("bring-your-own VPC (import mode)", () => {
    // The portable path: deploy into a VPC the operator already has. Nothing
    // network-level is created; downstream stacks consume the imported subnets
    // via the same PRIVATE_WITH_EGRESS / PUBLIC selection.
    function importStack() {
      const cfg = makeEnvConfig({
        name: "byo",
        networkMode: "import",
        vpcId: "vpc-0abc123def456",
        privateSubnetIds: ["subnet-priv1", "subnet-priv2", "subnet-priv3"],
        publicSubnetIds: ["subnet-pub1", "subnet-pub2", "subnet-pub3"],
      });
      const s = new NetworkStack(app, "ImportedNet", {
        env: { account: cfg.account, region: cfg.region },
        envConfig: cfg,
      });
      return { stack: s, template: cdk.assertions.Template.fromStack(s) };
    }

    test("creates no VPC, subnets, NAT, or endpoints", () => {
      const { template } = importStack();
      template.resourceCountIs("AWS::EC2::VPC", 0);
      template.resourceCountIs("AWS::EC2::Subnet", 0);
      template.resourceCountIs("AWS::EC2::NatGateway", 0);
      template.resourceCountIs("AWS::EC2::VPCEndpoint", 0);
    });

    test("exposes the imported subnets for downstream stacks to consume", () => {
      const { stack } = importStack();
      expect(stack.vpc.vpcId).toBe("vpc-0abc123def456");
      expect(stack.privateSubnets.map((s) => s.subnetId)).toEqual([
        "subnet-priv1",
        "subnet-priv2",
        "subnet-priv3",
      ]);
      expect(stack.publicSubnets.map((s) => s.subnetId)).toEqual([
        "subnet-pub1",
        "subnet-pub2",
        "subnet-pub3",
      ]);
    });

    test("still exports the vpc-id output", () => {
      const { template } = importStack();
      template.hasOutput("VpcId", { Value: "vpc-0abc123def456" });
    });

    test("carries the CIDR so downstream SG rules can read vpcCidrBlock", () => {
      // Regression: database-stack and cache-stack build SG ingress rules from
      // vpc.vpcCidrBlock. An imported VPC does not know its CIDR unless the
      // import passes it, so without this a BYO-VPC + db/cache deploy fails at
      // synth with CannotPerformOperationVpcCidr. Reading .vpcCidrBlock here
      // must not throw and must return the configured CIDR.
      const cfg = makeEnvConfig({
        name: "byo",
        networkMode: "import",
        vpcId: "vpc-0abc123def456",
        vpcCidr: "10.42.0.0/16",
        privateSubnetIds: ["subnet-priv1", "subnet-priv2"],
        publicSubnetIds: ["subnet-pub1", "subnet-pub2"],
      });
      const stack = new NetworkStack(app, "ImportedNetCidr", {
        env: { account: cfg.account, region: cfg.region },
        envConfig: cfg,
      });
      expect(stack.vpc.vpcCidrBlock).toBe("10.42.0.0/16");
    });
  });
});
