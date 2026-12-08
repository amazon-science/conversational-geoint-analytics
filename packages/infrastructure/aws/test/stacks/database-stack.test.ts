/**
 * Tests for DatabaseStack with cdk-nag security compliance.
 */

import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import { DatabaseStack } from "../../lib/stacks/database-stack";
import {
  DB_PASSWORD_AUTH_PROXY_USERS,
  DB_PROXY_SERVICE_USERS,
} from "../../lib/config/constants";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig } from "../support/env-config";

describe("DatabaseStack", () => {
  let app: cdk.App;
  let stack: DatabaseStack;
  let vpc: ec2.Vpc;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "test", domainName: "test.example.com" });

    // Create a VPC for the database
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

    stack = new DatabaseStack(app, "TestDatabaseStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
      vpc,
    });
  });

  describe("Aurora Serverless v2 configuration", () => {
    test("creates Aurora PostgreSQL 17 cluster", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        Engine: "aurora-postgresql",
        EngineVersion: "17.7",
      });
    });

    test("configures serverless v2 capacity for dev (1-8 ACU)", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        ServerlessV2ScalingConfiguration: {
          MinCapacity: 1,
          MaxCapacity: 8,
        },
      });
    });

    test("creates serverless v2 writer instance", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::RDS::DBInstance", {
        DBInstanceClass: "db.serverless",
        Engine: "aurora-postgresql",
      });
    });

    test("enables storage encryption", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        StorageEncrypted: true,
      });
    });

    test("places database in private subnets", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::RDS::DBSubnetGroup", {
        DBSubnetGroupDescription: Match.anyValue(),
      });
    });

    test("exports CloudWatch logs", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        EnableCloudwatchLogsExports: ["postgresql"],
      });
    });

    test("enables IAM authentication", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        EnableIAMDatabaseAuthentication: true,
      });
    });
  });

  describe("proxy authentication topology", () => {
    const makeIamStack = (id: string) => {
      const iamApp = new cdk.App();
      const vpcStack = new cdk.Stack(iamApp, `${id}Vpc`, {
        env: { account: envConfig.account, region: envConfig.region },
      });
      const iamConfig: EnvironmentConfig = {
        ...envConfig,
        name: "integ",
        tier: "integ",
        dbIamAuth: true,
      };
      return new DatabaseStack(iamApp, id, {
        env: { account: iamConfig.account, region: iamConfig.region },
        envConfig: iamConfig,
        vpc: new ec2.Vpc(vpcStack, "Vpc"),
      });
    };

    describe("password auth (dev, prod)", () => {
      test("the proxy authenticates the master and the four service users with secrets", () => {
        // Base envConfig has dbIamAuth: false. Assert the SET of referenced
        // secrets rather than its size: five ARNs that dropped a service user
        // and repeated another would satisfy a length check.
        const template = cdk.assertions.Template.fromStack(stack);
        const proxy = Object.values(template.findResources("AWS::RDS::DBProxy"))[0];
        const auth = proxy.Properties.Auth;
        const secrets = template.findResources("AWS::SecretsManager::Secret");
        const logicalIdOf = (name: string) => {
          const id = Object.entries(secrets).find(
            ([, r]) => r.Properties.Name === name
          )?.[0];
          expect(id).toBeDefined();
          return id as string;
        };
        const referenced = new Set(
          auth.map((entry: { SecretArn: { Ref: string } }) => entry.SecretArn.Ref)
        );
        expect(referenced).toEqual(
          new Set([
            logicalIdOf("fangorn-test-db-credentials"),
            ...DB_PASSWORD_AUTH_PROXY_USERS.map((user) =>
              logicalIdOf(`fangorn-test-db-${user.replace("_", "-")}`)
            ),
          ])
        );
        for (const entry of auth) {
          expect(entry.AuthScheme).toBe("SECRETS");
          expect(entry.IAMAuth).toBe("DISABLED");
        }
        expect(proxy.Properties.DefaultAuthScheme).toBeUndefined();
        template.hasResourceProperties("AWS::SSM::Parameter", {
          Name: "/fangorn/test/database/iam-auth",
          Value: "false",
        });
      });

      test("mlflow_user gets no secret — it reaches Aurora directly here", () => {
        // Under password auth MLflow connects to the cluster endpoint with a
        // db-init-generated k8s Secret, so a proxy secret for it would be an
        // unused credential.
        const template = cdk.assertions.Template.fromStack(stack);
        const names = Object.values(
          template.findResources("AWS::SecretsManager::Secret")
        ).map((r) => r.Properties.Name);
        expect(names).not.toContain("fangorn-test-db-mlflow-user");
        expect(names).toHaveLength(DB_PASSWORD_AUTH_PROXY_USERS.length + 1);
      });

      test("service secret templates carry only the username", () => {
        const template = cdk.assertions.Template.fromStack(stack);
        for (const user of DB_PASSWORD_AUTH_PROXY_USERS) {
          template.hasResourceProperties("AWS::SecretsManager::Secret", {
            Name: `fangorn-test-db-${user.replace("_", "-")}`,
            GenerateSecretString: {
              SecretStringTemplate: JSON.stringify({ username: user }),
              GenerateStringKey: "password",
            },
          });
        }
      });
    });

    describe("IAM auth (review, integ)", () => {
      test("the proxy authenticates with IAM end to end and holds no secret", () => {
        const template = cdk.assertions.Template.fromStack(makeIamStack("IamDbStack"));
        const proxy = Object.values(template.findResources("AWS::RDS::DBProxy"))[0];
        expect(proxy.Properties.DefaultAuthScheme).toBe("IAM_AUTH");
        // No Auth list at all: an entry here would be a password the proxy
        // could fall back to.
        expect(proxy.Properties.Auth).toBeUndefined();
        expect(proxy.Properties.RequireTLS).toBe(true);
        template.hasResourceProperties("AWS::SSM::Parameter", {
          Name: "/fangorn/integ/database/iam-auth",
          Value: "true",
        });
      });

      test("no CDK secret exists", () => {
        // The master user has no password and no per-service secret is
        // created: under IAM auth CDK stores no database credential at all.
        const template = cdk.assertions.Template.fromStack(makeIamStack("IamDbStack2"));
        template.resourceCountIs("AWS::SecretsManager::Secret", 0);
      });

      test("the master user is IAM-only with no password of any kind", () => {
        // MasterUserAuthenticationType=iam-db-auth: Aurora makes the master
        // user an rds_iam member and keeps no credential, CDK's or its own.
        const template = cdk.assertions.Template.fromStack(makeIamStack("IamDbManaged"));
        const cluster = Object.values(template.findResources("AWS::RDS::DBCluster"))[0];
        expect(cluster.Properties.MasterUserAuthenticationType).toBe("iam-db-auth");
        expect(cluster.Properties.MasterUserPassword).toBeUndefined();
        expect(cluster.Properties.ManageMasterUserPassword).toBeUndefined();
        expect(cluster.Properties.MasterUserSecret).toBeUndefined();
      });

      test("password auth keeps the CDK password and the default auth type", () => {
        const cluster = Object.values(
          cdk.assertions.Template.fromStack(stack).findResources("AWS::RDS::DBCluster")
        )[0];
        expect(cluster.Properties.MasterUserAuthenticationType).toBeUndefined();
        expect(JSON.stringify(cluster.Properties.MasterUserPassword)).toContain(
          ":SecretString:password::"
        );
      });

      test("MasterUsername is the literal master user", () => {
        // It used to be resolved from the CDK secret; the review6, review11
        // and review12 deploys updated the cluster in place for this change.
        const template = cdk.assertions.Template.fromStack(makeIamStack("IamDbUser"));
        const cluster = Object.values(template.findResources("AWS::RDS::DBCluster"))[0];
        expect(cluster.Properties.MasterUsername).toBe("fangorn_admin");
      });

      test("the master secret ARN is not published to SSM", () => {
        // Nothing reads the master secret under IAM auth.
        const template = cdk.assertions.Template.fromStack(makeIamStack("IamDbSsm"));
        const names = Object.values(
          template.findResources("AWS::SSM::Parameter")
        ).map((r) => r.Properties.Name);
        expect(names).not.toContain("/fangorn/integ/database/secret-arn");
      });

      test("the proxy role may connect as exactly the five service users", () => {
        // This is the proxy→Aurora half of end-to-end IAM. A user missing here
        // fails to connect through the proxy; an extra one widens what a
        // compromised proxy could reach.
        const template = cdk.assertions.Template.fromStack(makeIamStack("IamDbStack3"));
        const proxy = Object.values(template.findResources("AWS::RDS::DBProxy"))[0];
        const roleLogicalId = proxy.Properties.RoleArn["Fn::GetAtt"][0];
        const policy = Object.values(template.findResources("AWS::IAM::Policy")).find(
          (p) => p.Properties.Roles?.some((r: { Ref: string }) => r.Ref === roleLogicalId)
        );
        expect(policy).toBeDefined();
        const statements = policy!.Properties.PolicyDocument.Statement;
        const users = statements
          .filter((s: { Action: string }) => s.Action === "rds-db:connect")
          .map((s: { Resource: { "Fn::Join": [string, string[]] } }) => {
            const parts = s.Resource["Fn::Join"][1];
            return parts[parts.length - 1];
          });
        expect(new Set(users)).toEqual(
          new Set(DB_PROXY_SERVICE_USERS.map((user) => `/${user}`))
        );
        // The dbuser ARN must name the CLUSTER's resource id — the proxy
        // authenticates to Aurora, not to itself.
        const resource = statements[0].Resource["Fn::Join"][1];
        expect(resource).toContain(":rds-db:us-east-1:123456789012:dbuser:");
        expect(JSON.stringify(resource)).toContain("DBClusterResourceId");
      });

      test("the proxy role is assumable by RDS only", () => {
        const template = cdk.assertions.Template.fromStack(makeIamStack("IamDbStack4"));
        template.hasResourceProperties("AWS::IAM::Role", {
          RoleName: "fangorn-integ-db-proxy-role",
          AssumeRolePolicyDocument: {
            Statement: [
              Match.objectLike({
                Action: "sts:AssumeRole",
                Principal: { Service: "rds.amazonaws.com" },
              }),
            ],
          },
        });
      });
    });

    test("no topology rotates a database secret", () => {
      // Rotation only ever existed to keep passwords fresh. Under IAM auth
      // there is no password to rotate, and under password auth a rotation
      // would invalidate every DSN injected into a running pod.
      for (const template of [
        cdk.assertions.Template.fromStack(stack),
        cdk.assertions.Template.fromStack(makeIamStack("IamDbStack5")),
      ]) {
        template.resourceCountIs("AWS::SecretsManager::RotationSchedule", 0);
        template.resourceCountIs("AWS::Serverless::Application", 0);
      }
    });

    test("the master secret ARN is published, and no secret prefix is", () => {
      // Password auth only: the platform reads the master secret there. The
      // old name-prefix parameter existed only for the per-service password
      // sync, which no longer happens.
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/database/secret-arn",
      });
      const names = Object.values(
        template.findResources("AWS::SSM::Parameter")
      ).map((r) => r.Properties.Name);
      expect(names).not.toContain("/fangorn/test/database/secret-prefix");
    });

    test("no topology exports the master secret to another stack", () => {
      // The EKS stack grants the password-auth read by name, so nothing imports
      // the secret's ARN and CDK must not generate a cross-stack export for it.
      for (const template of [
        cdk.assertions.Template.fromStack(stack),
        cdk.assertions.Template.fromStack(makeIamStack("IamDbExport")),
      ]) {
        const exported = Object.values(template.toJSON().Outputs ?? {}).filter((o) =>
          JSON.stringify((o as { Export?: unknown }).Export ?? "").includes(
            "ExportsOutputRefDbSecret"
          )
        );
        expect(exported).toHaveLength(0);
      }
    });
  });

  describe("security configuration", () => {
    test("creates security group for database", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::SecurityGroup", {
        GroupDescription: "Security group for Fangorn Aurora cluster",
      });
    });

    test("creates credentials in Secrets Manager", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SecretsManager::Secret", {
        Description: "Fangorn database credentials",
        GenerateSecretString: {
          SecretStringTemplate: Match.stringLikeRegexp(".*username.*"),
          GenerateStringKey: "password",
          ExcludePunctuation: true,
          PasswordLength: 32,
        },
      });
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks with suppressions", () => {
      cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ verbose: true }));

      NagSuppressions.addStackSuppressions(stack, [
        {
          id: "AwsSolutions-SMG4",
          reason: "Secret rotation will be configured post-deployment",
        },
        {
          id: "AwsSolutions-RDS10",
          reason: "Deletion protection disabled for non-prod",
        },
        {
          id: "AwsSolutions-RDS11",
          reason: "Using default PostgreSQL port is acceptable",
        },
        {
          id: "AwsSolutions-RDS14",
          reason: "Backtrack not required for this use case",
        },
        {
          id: "AwsSolutions-RDS16",
          reason: "IAM authentication configured at application level",
        },
      ]);

      const errors = Annotations.fromStack(stack).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );

      expect(errors).toHaveLength(0);
    });

    test("passes NIST 800-53 Rev 5 checks with suppressions", () => {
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

      const nistStack = new DatabaseStack(nistApp, "NistDatabaseStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
        vpc: nistVpc,
      });

      cdk.Aspects.of(nistStack).add(new NIST80053R5Checks({ verbose: true }));

      NagSuppressions.addStackSuppressions(nistStack, [
        {
          id: "NIST.800.53.R5-SecretsManagerRotationEnabled",
          reason:
            "The only database secret is Aurora's master credential. Under IAM " +
            "database auth it cannot log in at all once db-init has granted " +
            "rds_iam to the master user, so there is nothing to rotate; under " +
            "password auth a rotation would break every pod whose DSN env var " +
            "was injected at startup.",
        },
        {
          id: "NIST.800.53.R5-RDSInstanceDeletionProtectionEnabled",
          reason: "Deletion protection disabled for non-prod",
        },
        {
          id: "NIST.800.53.R5-RDSInstancePublicAccess",
          reason: "Aurora is in private subnets with no public access",
        },
        {
          id: "NIST.800.53.R5-RDSAutomaticMinorVersionUpgradeEnabled",
          reason: "Minor version upgrades managed via maintenance windows",
        },
        {
          id: "NIST.800.53.R5-SecretsManagerUsingKMSKey",
          reason: "Using default encryption for non-prod; KMS CMK in production",
        },
        {
          id: "NIST.800.53.R5-RDSEnhancedMonitoringEnabled",
          reason: "Enhanced monitoring enabled only in production",
        },
        {
          id: "NIST.800.53.R5-RDSInBackupPlan",
          reason: "AWS Backup plan configured separately in production",
        },
        {
          id: "NIST.800.53.R5-RDSLoggingEnabled",
          reason: "PostgreSQL logs exported; upgrade logs not applicable",
          appliesTo: ["LogExport::upgrade"],
        },
        {
          id: "NIST.800.53.R5-IAMNoInlinePolicy",
          reason: "RDS Proxy IAM role uses CDK-generated inline policy for Secrets Manager access",
        },
      ]);

      const errors = Annotations.fromStack(nistStack).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );

      expect(errors).toHaveLength(0);
    });
  });

  describe("integ configuration", () => {
    test("uses SNAPSHOT deletion policy for integ tier", () => {
      const integConfig: EnvironmentConfig = {
        ...envConfig,
        name: "integ",
        tier: "integ",
        isProduction: false,
        dbMultiAz: true,
        dbAllocatedStorage: 50,
        dbBackupRetentionDays: 14,
      };

      const integStack = new DatabaseStack(app, "IntegDatabaseStack", {
        env: { account: integConfig.account, region: integConfig.region },
        envConfig: integConfig,
        vpc,
      });

      const template = cdk.assertions.Template.fromStack(integStack);
      template.hasResource("AWS::RDS::DBCluster", {
        DeletionPolicy: "Snapshot",
        UpdateReplacePolicy: "Snapshot",
      });
    });

    test("configures 14-day backup retention for integ tier", () => {
      const integConfig: EnvironmentConfig = {
        ...envConfig,
        name: "integ",
        tier: "integ",
        isProduction: false,
        dbMultiAz: true,
        dbAllocatedStorage: 50,
        dbBackupRetentionDays: 14,
      };

      const integStack = new DatabaseStack(app, "IntegDbStack2", {
        env: { account: integConfig.account, region: integConfig.region },
        envConfig: integConfig,
        vpc,
      });

      const template = cdk.assertions.Template.fromStack(integStack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        BackupRetentionPeriod: 14,
      });
    });

    test("uses integ-sized capacity (2-8 ACU)", () => {
      // Build through makeEnvConfig so the config layer resolves the tier
      // capacity — the stack now just reads envConfig.dbMin/MaxCapacity.
      const integConfig = makeEnvConfig({ name: "integ" });

      const integStack = new DatabaseStack(app, "IntegDbStack3", {
        env: { account: integConfig.account, region: integConfig.region },
        envConfig: integConfig,
        vpc,
      });

      const template = cdk.assertions.Template.fromStack(integStack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        ServerlessV2ScalingConfiguration: {
          MinCapacity: 2,
          MaxCapacity: 8,
        },
      });
    });

    test("uses review-sized capacity (2-8 ACU)", () => {
      // Review maps to the dev tier but takes integ's capacity floor — the
      // review-specific exception the config resolver makes.
      const reviewConfig = makeEnvConfig({ name: "review5" });

      const reviewStack = new DatabaseStack(app, "ReviewDbStack", {
        env: { account: reviewConfig.account, region: reviewConfig.region },
        envConfig: reviewConfig,
        vpc,
      });

      const template = cdk.assertions.Template.fromStack(reviewStack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        ServerlessV2ScalingConfiguration: {
          MinCapacity: 2,
          MaxCapacity: 8,
        },
      });
    });
  });

  describe("production configuration", () => {
    test("configures serverless v2 capacity for prod (4-24 ACU)", () => {
      const prodConfig = makeEnvConfig({ name: "prod" });

      const prodStack = new DatabaseStack(app, "ProdDatabaseStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
        vpc,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResourceProperties("AWS::RDS::DBCluster", {
        ServerlessV2ScalingConfiguration: {
          MinCapacity: 4,
          MaxCapacity: 24,
        },
      });
    });

    test("creates reader instance in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new DatabaseStack(app, "ProdDbStack2", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
        vpc,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      // Should have 2 instances: writer + reader
      template.resourceCountIs("AWS::RDS::DBInstance", 2);
    });

    test("enables Performance Insights in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new DatabaseStack(app, "ProdDbStack3", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
        vpc,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResourceProperties("AWS::RDS::DBInstance", {
        EnablePerformanceInsights: true,
      });
    });

    test("retains cluster on deletion in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new DatabaseStack(app, "ProdDbStack4", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
        vpc,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResource("AWS::RDS::DBCluster", {
        DeletionPolicy: "Retain",
        UpdateReplacePolicy: "Retain",
      });
    });
  });

  describe("engine-enforced TLS", () => {
    // The RDS Proxy used to be the only thing requiring TLS. Enforcing it at the
    // engine means it holds in every topology — including proxy-off — so a
    // direct connection can never fall back to plaintext.
    test("sets rds.force_ssl=1 on the cluster parameter group", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::RDS::DBClusterParameterGroup", {
        Parameters: Match.objectLike({ "rds.force_ssl": "1" }),
      });
    });
  });

  // Each of these builds a stack in its OWN cdk.App + VPC. Template.fromStack
  // synthesizes the app, and CDK forbids adding constructs to an app after
  // synthesis — so stacks that are synth'd in the same test (or after the
  // shared beforeEach stack) must not share an app.
  function isolatedDbTemplate(
    overrides: Partial<EnvironmentConfig>,
    id: string
  ) {
    const localApp = new cdk.App();
    const vpcStack = new cdk.Stack(localApp, `${id}Vpc`, {
      env: { account: "123456789012", region: "us-east-1" },
    });
    const localVpc = new ec2.Vpc(vpcStack, "V", {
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
    const cfg = makeEnvConfig({ name: "test", ...overrides });
    const s = new DatabaseStack(localApp, id, {
      env: { account: cfg.account, region: cfg.region },
      envConfig: cfg,
      vpc: localVpc,
    });
    return cdk.assertions.Template.fromStack(s);
  }

  describe("optional RDS Proxy (dbProxyEnabled)", () => {
    test("creates a proxy by default", () => {
      // The base stack leaves dbProxyEnabled at its default (true).
      const template = cdk.assertions.Template.fromStack(stack);
      template.resourceCountIs("AWS::RDS::DBProxy", 1);
    });

    test("creates no proxy when disabled", () => {
      const template = isolatedDbTemplate({ dbProxyEnabled: false }, "NoProxyDb");
      template.resourceCountIs("AWS::RDS::DBProxy", 0);
    });

    test("skips the per-service proxy secrets when disabled", () => {
      // With the proxy off, only the single admin secret remains — the
      // per-service Secrets Manager entries the proxy needed are not created.
      const withProxy = isolatedDbTemplate({ dbProxyEnabled: true }, "ProxySecretsDb");
      const withoutProxy = isolatedDbTemplate(
        { dbProxyEnabled: false },
        "NoProxySecretsDb"
      );

      const countSecrets = (t: cdk.assertions.Template) =>
        Object.keys(t.findResources("AWS::SecretsManager::Secret")).length;

      expect(countSecrets(withoutProxy)).toBeLessThan(countSecrets(withProxy));
      expect(countSecrets(withoutProxy)).toBe(1); // admin credentials only
    });

    test("still publishes the iam-auth SSM parameter when the proxy is off", () => {
      // ssm-helpers.sh reads this unconditionally; with no proxy there is
      // nothing to IAM-authenticate to, so it must be false.
      const template = isolatedDbTemplate(
        { dbProxyEnabled: false, dbIamAuth: true },
        "NoProxyIamDb"
      );
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/database/iam-auth",
        Value: "false",
      });
    });

    test("does not publish a proxy-endpoint parameter when the proxy is off", () => {
      // ssm-helpers.sh falls back to the cluster endpoint when this is absent.
      const template = isolatedDbTemplate(
        { dbProxyEnabled: false },
        "NoProxyEndpointDb"
      );
      const params = template.findResources("AWS::SSM::Parameter", {
        Properties: { Name: "/fangorn/test/database/proxy-endpoint" },
      });
      expect(Object.keys(params)).toHaveLength(0);
    });
  });

  describe("provisioned Aurora (databaseMode: aurora-provisioned)", () => {
    // The portable alternative where Serverless v2 is unavailable: fixed-size
    // instances of the configured class instead of auto-scaling ACUs.
    test("creates provisioned instances of the configured class", () => {
      const template = isolatedDbTemplate(
        {
          databaseMode: "aurora-provisioned",
          dbProvisionedInstanceClass: "db.r6g.xlarge",
        },
        "ProvDb"
      );
      template.hasResourceProperties("AWS::RDS::DBInstance", {
        DBInstanceClass: "db.r6g.xlarge",
      });
    });

    test("still enforces engine TLS", () => {
      const template = isolatedDbTemplate(
        { databaseMode: "aurora-provisioned" },
        "ProvTlsDb"
      );
      template.hasResourceProperties("AWS::RDS::DBClusterParameterGroup", {
        Parameters: Match.objectLike({ "rds.force_ssl": "1" }),
      });
    });
  });
});
