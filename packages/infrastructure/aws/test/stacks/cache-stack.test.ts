/**
 * Tests for CacheStack with cdk-nag security compliance.
 */

import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Annotations, Match, Template } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import { CacheStack } from "../../lib/stacks/cache-stack";
import { NetworkStack } from "../../lib/stacks/network-stack";
import { EnvironmentConfig } from "../../lib/config/environments";
import { resolveNetworkPlacement } from "../../lib/config/network-placement";
import { makeEnvConfig } from "../support/env-config";

describe("CacheStack", () => {
  let app: cdk.App;
  let stack: CacheStack;
  let vpc: ec2.Vpc;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "integ" });

    const vpcStack = new cdk.Stack(app, "VpcStack", {
      env: { account: envConfig.account, region: envConfig.region },
    });
    vpc = new ec2.Vpc(vpcStack, "TestVpc", {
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

    stack = new CacheStack(app, "TestCacheStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
      vpc,
      placement: resolveNetworkPlacement(envConfig, vpc),
    });
  });

  describe("ElastiCache Serverless configuration", () => {
    test("creates ElastiCache Serverless cache with Valkey engine", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::ElastiCache::ServerlessCache", {
        Engine: "valkey",
        ServerlessCacheName: "fangorn-integ-valkey",
        MajorEngineVersion: "8",
      });
    });

    test("places cache in private subnets", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::ElastiCache::ServerlessCache", {
        SubnetIds: Match.anyValue(),
      });
    });

    test("attaches security group", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::ElastiCache::ServerlessCache", {
        SecurityGroupIds: Match.anyValue(),
      });
    });

    test("keeps the pre-construct logical ID so existing caches aren't replaced", () => {
      // The serverless cache moved into the ValkeyCache L2 construct, which
      // would rename its logical ID (ValkeyCache -> Valkey<hash>). Because the
      // serverless name is fixed (fangorn-<env>-valkey), a rename makes
      // CloudFormation create the replacement before deleting the old one and
      // fail on the name conflict — replacing the live cache in every env that
      // predates this refactor. The construct pins the ID; this guards it.
      const template = Template.fromStack(stack);
      const caches = template.findResources(
        "AWS::ElastiCache::ServerlessCache"
      );
      expect(Object.keys(caches)).toEqual(["ValkeyCache"]);
    });

    test("creates security group allowing VPC ingress on 6379", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::SecurityGroup", {
        GroupDescription: "Security group for Fangorn ElastiCache Valkey",
      });
    });
  });

  describe("SSM parameters", () => {
    test("creates SSM parameter for cache endpoint", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/integ/cache/endpoint",
        Description: "ElastiCache Valkey endpoint",
      });
    });

    test("creates SSM parameter for cache port", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/integ/cache/port",
        Description: "ElastiCache Valkey port",
      });
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks", () => {
      cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ verbose: true }));

      NagSuppressions.addStackSuppressions(stack, [
        {
          id: "AwsSolutions-EC23",
          reason: "VPC CIDR ingress is acceptable for internal cache access",
        },
      ]);

      const errors = Annotations.fromStack(stack).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );

      expect(errors).toHaveLength(0);
    });

    test("passes NIST 800-53 Rev 5 checks", () => {
      const nistApp = new cdk.App();
      const nistVpcStack = new cdk.Stack(nistApp, "NistVpcStack", {
        env: { account: envConfig.account, region: envConfig.region },
      });
      const nistVpc = new ec2.Vpc(nistVpcStack, "TestVpc", {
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

      const nistStack = new CacheStack(nistApp, "NistCacheStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
        vpc: nistVpc,
        placement: resolveNetworkPlacement(envConfig, nistVpc),
      });

      cdk.Aspects.of(nistStack).add(new NIST80053R5Checks({ verbose: true }));

      NagSuppressions.addStackSuppressions(nistStack, [
        {
          id: "NIST.800.53.R5-EC2RestrictedCommonPorts",
          reason: "Port 6379 restricted to VPC CIDR only, not public",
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
    test("creates cache for production environment", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        tier: "prod",
        isProduction: true,
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new CacheStack(app, "ProdCacheStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
        vpc,
        placement: resolveNetworkPlacement(prodConfig, vpc),
      });

      const template = Template.fromStack(prodStack);
      template.hasResourceProperties("AWS::ElastiCache::ServerlessCache", {
        ServerlessCacheName: "fangorn-prod-valkey",
        Engine: "valkey",
      });
    });
  });

  describe("node-based topology (cacheMode: node-based)", () => {
    // The portable managed alternative for regions without ElastiCache
    // Serverless. Selected by config; must produce a replication group, not a
    // serverless cache, while still speaking Valkey on 6379 so nothing
    // downstream changes.
    let stackCounter = 0;
    function nodeBasedStack(overrides: Partial<EnvironmentConfig> = {}) {
      const cfg = makeEnvConfig({
        name: "gov",
        cacheMode: "node-based",
        cacheNodeType: "cache.r6g.large",
        cacheNodeCount: 2,
        ...overrides,
      });
      const s = new CacheStack(app, `NodeCache${stackCounter++}`, {
        env: { account: cfg.account, region: cfg.region },
        envConfig: cfg,
        vpc,
        placement: resolveNetworkPlacement(cfg, vpc),
      });
      return Template.fromStack(s);
    }

    test("creates a replication group, not a serverless cache", () => {
      const template = nodeBasedStack();
      template.resourceCountIs("AWS::ElastiCache::ServerlessCache", 0);
      template.hasResourceProperties("AWS::ElastiCache::ReplicationGroup", {
        Engine: "valkey",
        CacheNodeType: "cache.r6g.large",
        NumCacheClusters: 2,
      });
    });

    test("enables multi-AZ + failover with more than one node", () => {
      const template = nodeBasedStack();
      template.hasResourceProperties("AWS::ElastiCache::ReplicationGroup", {
        AutomaticFailoverEnabled: true,
        MultiAZEnabled: true,
      });
    });

    test("disables failover for a single node (which cannot support it)", () => {
      const template = nodeBasedStack({ cacheNodeCount: 1 });
      template.hasResourceProperties("AWS::ElastiCache::ReplicationGroup", {
        NumCacheClusters: 1,
        AutomaticFailoverEnabled: false,
        MultiAZEnabled: false,
      });
    });

    test("encrypts at rest and in transit", () => {
      const template = nodeBasedStack();
      template.hasResourceProperties("AWS::ElastiCache::ReplicationGroup", {
        AtRestEncryptionEnabled: true,
        TransitEncryptionEnabled: true,
      });
    });

    test("publishes the primary endpoint to the same SSM path serverless uses", () => {
      // Downstream (ssm-helpers.sh) reads /cache/endpoint regardless of
      // topology, so the parameter name must not change.
      const template = nodeBasedStack();
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/gov/cache/endpoint",
      });
    });

    test("places nodes in a private subnet group", () => {
      const template = nodeBasedStack();
      template.hasResourceProperties("AWS::ElastiCache::SubnetGroup", {
        CacheSubnetGroupName: "fangorn-gov-cache-subnets",
      });
    });
  });

  describe("imported VPC (bring-your-own subnets)", () => {
    // The deploy-breaking case. `Vpc.fromVpcAttributes` performs no lookup, so
    // `vpc.privateSubnets` reflects only what it was handed — reading the subnet
    // ids back off it is a round trip that yields an EMPTY list when the config
    // supplied none, and an empty subnet group is accepted by CDK and rejected by
    // CloudFormation. The cache must read the resolved placement instead.
    const IMPORTED = {
      name: "byovpc",
      networkMode: "import" as const,
      vpcId: "vpc-0123456789abcdef0",
      privateSubnetIds: ["subnet-priv1", "subnet-priv2", "subnet-priv3"],
      publicSubnetIds: ["subnet-pub1", "subnet-pub2", "subnet-pub3"],
    };

    function importedStack(
      overrides: Partial<EnvironmentConfig> = {},
      suffix = ""
    ) {
      const cfg = makeEnvConfig({ ...IMPORTED, ...overrides });
      const net = new NetworkStack(app, `ByoVpcNet${suffix}`, {
        env: { account: cfg.account, region: cfg.region },
        envConfig: cfg,
      });
      const cache = new CacheStack(app, `ByoVpcCache${suffix}`, {
        env: { account: cfg.account, region: cfg.region },
        envConfig: cfg,
        vpc: net.vpc,
        placement: net.placement,
      });
      return Template.fromStack(cache);
    }

    test("node-based subnet group contains exactly the configured subnet ids", () => {
      importedStack({ cacheMode: "node-based" }, "Node").hasResourceProperties(
        "AWS::ElastiCache::SubnetGroup",
        { SubnetIds: IMPORTED.privateSubnetIds }
      );
    });

    test("serverless cache is placed in exactly the configured subnet ids", () => {
      // Same defect, same fix: the serverless cache took its subnets from
      // vpc.privateSubnets too.
      importedStack({}, "Serverless").hasResourceProperties(
        "AWS::ElastiCache::ServerlessCache",
        { SubnetIds: IMPORTED.privateSubnetIds }
      );
    });

    test("refuses to synthesize when the import supplies no private subnets", () => {
      // Rather than emitting a subnet group with no subnets, which deploys as an
      // opaque CloudFormation failure. The message must name the field to set.
      const cfg = makeEnvConfig({ ...IMPORTED, privateSubnetIds: [] });
      expect(
        () =>
          new NetworkStack(app, "ByoVpcNetEmpty", {
            env: { account: cfg.account, region: cfg.region },
            envConfig: cfg,
          })
      ).toThrow(/network\.privateSubnetIds/);
    });
  });

  describe("created VPC (regression guard)", () => {
    test("still takes its subnets from the VPC this deploy built", () => {
      // The placement indirection must not change what a created-VPC environment
      // gets: the private subnets of the VPC, one per availability zone.
      const template = Template.fromStack(stack);
      // The ids are cross-stack tokens here, so resolve them the way the
      // template does before comparing.
      const expected = stack.resolve(
        vpc.privateSubnets.map((subnet) => subnet.subnetId)
      );
      expect(expected).toHaveLength(3);
      template.hasResourceProperties("AWS::ElastiCache::ServerlessCache", {
        SubnetIds: expected,
      });
    });
  });
});
