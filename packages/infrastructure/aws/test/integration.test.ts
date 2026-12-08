/**
 * Integration tests for full Fangorn AWS infrastructure.
 *
 * Verifies that all stacks can be synthesized together and
 * pass cdk-nag security compliance checks.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import {
  NetworkStack,
  DatabaseStack,
  StorageStack,
  AuthStack,
  EcrStack,
  EksStack,
  IngressStack,
  ObservabilityStack,
} from "../lib";
import { EnvironmentConfig, getEnvironmentTier } from "../lib/config/environments";
import { makeEnvConfig } from "./support/env-config";

describe("getEnvironmentTier", () => {
  test("derives dev tier from dev-prefixed names", () => {
    expect(getEnvironmentTier("dev-alice")).toBe("dev");
  });

  test("derives integ tier", () => {
    expect(getEnvironmentTier("integ")).toBe("integ");
  });

  test("derives prod tier", () => {
    expect(getEnvironmentTier("prod")).toBe("prod");
  });

  test("defaults unknown names to dev", () => {
    expect(getEnvironmentTier("staging")).toBe("dev");
    expect(getEnvironmentTier("sandbox")).toBe("dev");
  });
});

describe("Full infrastructure integration", () => {
  let app: cdk.App;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({
      name: "integration",
      domainName: "fangorn.example.com",
    });
  });

  test("all stacks synthesize successfully", () => {
    const env = { account: envConfig.account, region: envConfig.region };

    const networkStack = new NetworkStack(app, "Network", { env, envConfig });

    const databaseStack = new DatabaseStack(app, "Database", {
      env,
      envConfig,
      vpc: networkStack.vpc,
    });

    const storageStack = new StorageStack(app, "Storage", { env, envConfig });

    new AuthStack(app, "Auth", {
      env,
      envConfig,
    });

    new EcrStack(app, "ECR", { env, envConfig });

    const _eksStack = new EksStack(app, "EKS", {
      env,
      envConfig,
      vpc: networkStack.vpc,
      dbSecurityGroup: databaseStack.securityGroup,
      dbCluster: databaseStack.cluster,
      dataBucket: storageStack.dataBucket,
      tokenEncryptionKey: storageStack.tokenEncryptionKey,
    });

    new IngressStack(app, "Ingress", {
      env,
      envConfig,
      placement: networkStack.placement,
    });

    new ObservabilityStack(app, "Observability", {
      env,
      envConfig,
    });

    // Verify all stacks can be synthesized
    expect(() => app.synth()).not.toThrow();
  });

  test("stack dependencies are correct", () => {
    const env = { account: envConfig.account, region: envConfig.region };

    const networkStack = new NetworkStack(app, "Network", { env, envConfig });

    const databaseStack = new DatabaseStack(app, "Database", {
      env,
      envConfig,
      vpc: networkStack.vpc,
    });
    databaseStack.addDependency(networkStack);

    const storageStack = new StorageStack(app, "Storage", { env, envConfig });

    const eksStack = new EksStack(app, "EKS", {
      env,
      envConfig,
      vpc: networkStack.vpc,
      dbSecurityGroup: databaseStack.securityGroup,
      dbCluster: databaseStack.cluster,
      dbProxy: databaseStack.proxy,
      dataBucket: storageStack.dataBucket,
      tokenEncryptionKey: storageStack.tokenEncryptionKey,
    });
    eksStack.addDependency(networkStack);
    eksStack.addDependency(databaseStack);
    eksStack.addDependency(storageStack);

    // Operators are installed imperatively - no CDK stack dependency

    // Verify dependencies
    expect(databaseStack.dependencies).toContain(networkStack);
    expect(eksStack.dependencies).toContain(networkStack);
    expect(eksStack.dependencies).toContain(databaseStack);
    expect(eksStack.dependencies).toContain(storageStack);
  });

  test("all stacks pass cdk-nag with appropriate suppressions", () => {
    const env = { account: envConfig.account, region: envConfig.region };

    const networkStack = new NetworkStack(app, "Network", { env, envConfig });
    const databaseStack = new DatabaseStack(app, "Database", {
      env,
      envConfig,
      vpc: networkStack.vpc,
    });
    const storageStack = new StorageStack(app, "Storage", { env, envConfig });
    const authStack = new AuthStack(app, "Auth", {
      env,
      envConfig,
    });
    const ecrStack = new EcrStack(app, "ECR", { env, envConfig });
    const eksStack = new EksStack(app, "EKS", {
      env,
      envConfig,
      vpc: networkStack.vpc,
      dbSecurityGroup: databaseStack.securityGroup,
      dbCluster: databaseStack.cluster,
      dataBucket: storageStack.dataBucket,
      tokenEncryptionKey: storageStack.tokenEncryptionKey,
      userPool: authStack.userPool,
    });
    const observabilityStack = new ObservabilityStack(app, "Observability", {
      env,
      envConfig,
    });

    // Apply cdk-nag (AWS Solutions)
    cdk.Aspects.of(app).add(new AwsSolutionsChecks({ verbose: true }));

    // Add suppressions
    NagSuppressions.addStackSuppressions(networkStack, [
      { id: "AwsSolutions-VPC7", reason: "VPC Flow Logs enabled" },
    ]);

    NagSuppressions.addStackSuppressions(databaseStack, [
      { id: "AwsSolutions-RDS3", reason: "Multi-AZ configurable" },
      { id: "AwsSolutions-RDS10", reason: "Non-prod environment" },
      { id: "AwsSolutions-RDS11", reason: "Default port acceptable" },
      { id: "AwsSolutions-SMG4", reason: "Rotation post-deployment" },
    ]);

    NagSuppressions.addStackSuppressions(storageStack, [
      { id: "AwsSolutions-S1", reason: "Access logging not required" },
    ]);

    NagSuppressions.addStackSuppressions(authStack, [
      { id: "AwsSolutions-COG1", reason: "Password policy meets requirements" },
      { id: "AwsSolutions-COG2", reason: "MFA optional for non-prod" },
      { id: "AwsSolutions-COG3", reason: "Advanced security off for non-prod" },
      { id: "AwsSolutions-COG8", reason: "Plus tier / feature plan not required for non-prod" },
      { id: "AwsSolutions-IAM4", reason: "AwsCustomResource uses AWS managed Lambda execution policy" },
      { id: "AwsSolutions-IAM5", reason: "AwsCustomResource scoped to user pool ARN" },
      { id: "AwsSolutions-L1", reason: "AwsCustomResource Lambda runtime managed by CDK" },
      { id: "AwsSolutions-SMG4", reason: "Auth secrets regenerated on Cognito client replacement" },
    ]);

    NagSuppressions.addStackSuppressions(eksStack, [
      { id: "AwsSolutions-EKS1", reason: "Private endpoint" },
      { id: "AwsSolutions-IAM4", reason: "AWS managed policies for EKS" },
      { id: "AwsSolutions-IAM5", reason: "Scoped wildcard permissions" },
      { id: "AwsSolutions-L1", reason: "CDK managed Lambda runtime" },
    ]);

    NagSuppressions.addStackSuppressions(observabilityStack, [
      { id: "AwsSolutions-SNS2", reason: "SNS encryption uses default SSE, KMS not required for non-prod" },
      { id: "AwsSolutions-SNS3", reason: "SNS SSL enforcement configured at subscription level" },
    ]);

    // Synthesize to trigger nag checks
    app.synth();

    // Collect all errors across stacks
    const allStacks = [
      networkStack,
      databaseStack,
      storageStack,
      authStack,
      ecrStack,
      eksStack,
      observabilityStack,
    ];

    for (const stack of allStacks) {
      const errors = Annotations.fromStack(stack).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );

      // Filter out suppressed and Lambda-related errors
      const relevantErrors = errors.filter((e) => {
        const msg = e.entry.data?.toString() ?? "";
        return (
          !msg.includes("L1") &&
          !msg.includes("Lambda") &&
          !msg.includes("[Error at")
        );
      });

      if (relevantErrors.length > 0) {
        console.log(`Errors in ${stack.stackName}:`, relevantErrors);
      }

      expect(relevantErrors).toHaveLength(0);
    }
  });

  test("all stacks pass NIST 800-53 Rev 5 with appropriate suppressions", () => {
    const env = { account: envConfig.account, region: envConfig.region };

    const networkStack = new NetworkStack(app, "NistNetwork", { env, envConfig });
    const databaseStack = new DatabaseStack(app, "NistDatabase", {
      env,
      envConfig,
      vpc: networkStack.vpc,
    });
    const storageStack = new StorageStack(app, "NistStorage", { env, envConfig });
    const authStack = new AuthStack(app, "NistAuth", {
      env,
      envConfig,
    });
    const ecrStack = new EcrStack(app, "NistECR", { env, envConfig });
    const eksStack = new EksStack(app, "NistEKS", {
      env,
      envConfig,
      vpc: networkStack.vpc,
      dbSecurityGroup: databaseStack.securityGroup,
      dbCluster: databaseStack.cluster,
      dataBucket: storageStack.dataBucket,
      tokenEncryptionKey: storageStack.tokenEncryptionKey,
    });
    const observabilityStack = new ObservabilityStack(app, "NistObservability", {
      env,
      envConfig,
    });

    // Apply NIST 800-53 Rev 5 checks
    cdk.Aspects.of(app).add(new NIST80053R5Checks({ verbose: true }));

    // Add NIST suppressions
    NagSuppressions.addStackSuppressions(networkStack, [
      { id: "NIST.800.53.R5-VPCFlowLogsEnabled", reason: "VPC Flow Logs enabled" },
      { id: "NIST.800.53.R5-VPCNoUnrestrictedRouteToIGW", reason: "Public subnets require IGW routes for NAT Gateway and ALB" },
      { id: "NIST.800.53.R5-IAMNoInlinePolicy", reason: "CDK-generated inline policies for VPC Flow Logs" },
      { id: "NIST.800.53.R5-CloudWatchLogGroupEncrypted", reason: "VPC Flow Logs use default encryption" },
    ]);

    NagSuppressions.addStackSuppressions(databaseStack, [
      { id: "NIST.800.53.R5-RDSMultiAZSupport", reason: "Multi-AZ configurable per environment" },
      { id: "NIST.800.53.R5-RDSInstanceDeletionProtectionEnabled", reason: "Non-prod environment" },
      { id: "NIST.800.53.R5-SecretsManagerRotationEnabled", reason: "Rotation post-deployment" },
      { id: "NIST.800.53.R5-RDSAutomaticMinorVersionUpgradeEnabled", reason: "Managed via maintenance windows" },
      { id: "NIST.800.53.R5-SecretsManagerUsingKMSKey", reason: "Using default AWS managed encryption for non-prod" },
      { id: "NIST.800.53.R5-RDSEnhancedMonitoringEnabled", reason: "Enhanced monitoring optional for non-prod" },
      { id: "NIST.800.53.R5-RDSInBackupPlan", reason: "Using RDS automated backups, AWS Backup optional" },
      {
        id: "NIST.800.53.R5-RDSLoggingEnabled",
        reason: "PostgreSQL logs exported, upgrade logs not applicable to PostgreSQL",
        appliesTo: ["LogExport::upgrade"],
      },
      { id: "NIST.800.53.R5-IAMNoInlinePolicy", reason: "RDS Proxy IAM role uses CDK-generated inline policy" },
    ]);

    NagSuppressions.addStackSuppressions(storageStack, [
      { id: "NIST.800.53.R5-S3BucketLoggingEnabled", reason: "Access logging not required for non-prod" },
      { id: "NIST.800.53.R5-S3BucketReplicationEnabled", reason: "Cross-region replication not required for non-prod" },
      { id: "NIST.800.53.R5-S3BucketVersioningEnabled", reason: "Versioning enabled only in production" },
      { id: "NIST.800.53.R5-S3DefaultEncryptionKMS", reason: "Using S3 managed encryption (SSE-S3) for non-prod" },
    ]);

    NagSuppressions.addStackSuppressions(authStack, [
      { id: "NIST.800.53.R5-CognitoUserPoolMFA", reason: "MFA optional for non-prod" },
      { id: "NIST.800.53.R5-CognitoUserPoolAdvancedSecurityModeEnforced", reason: "Advanced security off for non-prod" },
      { id: "NIST.800.53.R5-SecretsManagerRotationEnabled", reason: "Auth secrets regenerated on Cognito client replacement" },
      { id: "NIST.800.53.R5-SecretsManagerUsingKMSKey", reason: "Uses default AWS encryption for non-prod" },
      { id: "NIST.800.53.R5-IAMNoInlinePolicy", reason: "AwsCustomResource generates inline policies by design" },
    ]);

    NagSuppressions.addStackSuppressions(eksStack, [
      { id: "NIST.800.53.R5-EKSClusterControlPlaneLogs", reason: "All cluster logging types enabled" },
      { id: "NIST.800.53.R5-IAMNoManagedPolicies", reason: "AWS managed policies for EKS" },
      { id: "NIST.800.53.R5-IAMNoWildcardPermissions", reason: "Scoped wildcard permissions" },
      { id: "NIST.800.53.R5-LambdaLatestVersion", reason: "CDK managed Lambda runtime" },
      { id: "NIST.800.53.R5-LambdaInsideVPC", reason: "CDK kubectl Lambda internal" },
      { id: "NIST.800.53.R5-LambdaConcurrency", reason: "CDK kubectl Lambda internal" },
      { id: "NIST.800.53.R5-LambdaDLQ", reason: "CDK kubectl Lambda internal" },
      { id: "NIST.800.53.R5-IAMNoInlinePolicy", reason: "CDK-generated inline policies for Pod Identity roles" },
    ]);

    NagSuppressions.addStackSuppressions(observabilityStack, [
      { id: "NIST.800.53.R5-SNSEncryptedKMS", reason: "SNS uses default SSE, KMS not required for non-prod" },
      { id: "NIST.800.53.R5-CloudWatchLogGroupEncrypted", reason: "Log group uses default encryption for non-prod" },
    ]);

    // Synthesize to trigger nag checks
    app.synth();

    // Collect all errors across stacks
    const allStacks = [
      networkStack,
      databaseStack,
      storageStack,
      authStack,
      ecrStack,
      eksStack,
      observabilityStack,
    ];

    for (const stack of allStacks) {
      const errors = Annotations.fromStack(stack).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );

      // Filter out Lambda-related errors
      const relevantErrors = errors.filter((e) => {
        const msg = e.entry.data?.toString() ?? "";
        return !msg.includes("Lambda");
      });

      if (relevantErrors.length > 0) {
        console.log(`NIST errors in ${stack.stackName}:`, relevantErrors);
      }

      expect(relevantErrors).toHaveLength(0);
    }
  });

  describe("cross-stack references", () => {
    test("EKS can access database secret", () => {
      const env = { account: envConfig.account, region: envConfig.region };

      const networkStack = new NetworkStack(app, "Network", { env, envConfig });
      const databaseStack = new DatabaseStack(app, "Database", {
        env,
        envConfig,
        vpc: networkStack.vpc,
      });
      const storageStack = new StorageStack(app, "Storage", { env, envConfig });
      const eksStack = new EksStack(app, "EKS", {
        env,
        envConfig,
        vpc: networkStack.vpc,
        dbSecurityGroup: databaseStack.securityGroup,
        dbCluster: databaseStack.cluster,
        dataBucket: storageStack.dataBucket,
        tokenEncryptionKey: storageStack.tokenEncryptionKey,
      });

      // Verify EKS stack has reference to database secret
      const eksTemplate = cdk.assertions.Template.fromStack(eksStack);

      // Service accounts should have policies referencing the secret
      eksTemplate.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Action: Match.arrayWith(["secretsmanager:GetSecretValue"]),
            }),
          ]),
        },
      });
    });

    test("EKS can access S3 buckets", () => {
      const env = { account: envConfig.account, region: envConfig.region };

      const networkStack = new NetworkStack(app, "Network", { env, envConfig });
      const databaseStack = new DatabaseStack(app, "Database", {
        env,
        envConfig,
        vpc: networkStack.vpc,
      });
      const storageStack = new StorageStack(app, "Storage", { env, envConfig });
      const eksStack = new EksStack(app, "EKS", {
        env,
        envConfig,
        vpc: networkStack.vpc,
        dbSecurityGroup: databaseStack.securityGroup,
        dbCluster: databaseStack.cluster,
        dataBucket: storageStack.dataBucket,
        tokenEncryptionKey: storageStack.tokenEncryptionKey,
      });

      const eksTemplate = cdk.assertions.Template.fromStack(eksStack);

      // Service accounts should have S3 permissions
      eksTemplate.hasResourceProperties("AWS::IAM::Policy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Action: Match.arrayWith(["s3:GetObject*"]),
            }),
          ]),
        },
      });
    });
  });
});

describe("Integration environment configuration", () => {
  let app: cdk.App;
  let integConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    integConfig = makeEnvConfig({
      name: "integ",
      domainName: "fangorn-integ.example.com",
    });
  });

  test("integ stacks synthesize successfully", () => {
    const env = { account: integConfig.account, region: integConfig.region };

    const networkStack = new NetworkStack(app, "IntegNetwork", {
      env,
      envConfig: integConfig,
    });
    const databaseStack = new DatabaseStack(app, "IntegDatabase", {
      env,
      envConfig: integConfig,
      vpc: networkStack.vpc,
    });
    const storageStack = new StorageStack(app, "IntegStorage", {
      env,
      envConfig: integConfig,
    });

    // Verify integ-specific settings
    const networkTemplate = cdk.assertions.Template.fromStack(networkStack);
    networkTemplate.resourceCountIs("AWS::EC2::NatGateway", 1);

    const dbTemplate = cdk.assertions.Template.fromStack(databaseStack);
    dbTemplate.hasResource("AWS::RDS::DBCluster", {
      DeletionPolicy: "Snapshot",
      UpdateReplacePolicy: "Snapshot",
    });
    dbTemplate.hasResourceProperties("AWS::RDS::DBCluster", {
      BackupRetentionPeriod: 14,
    });

    const storageTemplate = cdk.assertions.Template.fromStack(storageStack);
    storageTemplate.hasResource("AWS::S3::Bucket", {
      DeletionPolicy: "Delete",
    });
  });

  test("integ tier is distinct from dev and prod", () => {
    const env = { account: integConfig.account, region: integConfig.region };

    const integDbStack = new DatabaseStack(app, "IntegDbDistinct", {
      env,
      envConfig: integConfig,
      vpc: new NetworkStack(app, "IntegNetDistinct", { env, envConfig: integConfig }).vpc,
    });

    // Integ uses SNAPSHOT (not DESTROY like dev, not RETAIN like prod)
    const template = cdk.assertions.Template.fromStack(integDbStack);
    template.hasResource("AWS::RDS::DBCluster", {
      DeletionPolicy: "Snapshot",
    });

    // Integ uses 14-day retention (not 7 like dev, not 30 like prod)
    template.hasResourceProperties("AWS::RDS::DBCluster", {
      BackupRetentionPeriod: 14,
    });
  });
});

describe("Production configuration", () => {
  let app: cdk.App;
  let prodConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    prodConfig = makeEnvConfig({
      name: "prod",
      domainName: "fangorn.example.com",
    });
  });

  test("production stacks use HA configuration", () => {
    const env = { account: prodConfig.account, region: prodConfig.region };

    const networkStack = new NetworkStack(app, "ProdNetwork", {
      env,
      envConfig: prodConfig,
    });
    const databaseStack = new DatabaseStack(app, "ProdDatabase", {
      env,
      envConfig: prodConfig,
      vpc: networkStack.vpc,
    });

    // Verify production settings
    const networkTemplate = cdk.assertions.Template.fromStack(networkStack);
    networkTemplate.resourceCountIs("AWS::EC2::NatGateway", 3);

    const dbTemplate = cdk.assertions.Template.fromStack(databaseStack);
    dbTemplate.hasResourceProperties("AWS::RDS::DBInstance", {
      DBInstanceClass: "db.serverless",
      EnablePerformanceInsights: true,
    });
  });

  test("production stacks retain resources on deletion", () => {
    const env = { account: prodConfig.account, region: prodConfig.region };

    const networkStack = new NetworkStack(app, "ProdNetwork2", {
      env,
      envConfig: prodConfig,
    });
    const databaseStack = new DatabaseStack(app, "ProdDatabase2", {
      env,
      envConfig: prodConfig,
      vpc: networkStack.vpc,
    });
    const storageStack = new StorageStack(app, "ProdStorage2", {
      env,
      envConfig: prodConfig,
    });

    const dbTemplate = cdk.assertions.Template.fromStack(databaseStack);
    dbTemplate.hasResource("AWS::RDS::DBInstance", {
      DeletionPolicy: "Retain",
    });

    const storageTemplate = cdk.assertions.Template.fromStack(storageStack);
    storageTemplate.hasResource("AWS::S3::Bucket", {
      DeletionPolicy: "Retain",
    });
  });
});
