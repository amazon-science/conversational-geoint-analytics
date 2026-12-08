/**
 * Tests for StorageStack with cdk-nag security compliance.
 */

import * as cdk from "aws-cdk-lib";
import { IConstruct } from "constructs";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import { StorageStack, dataBucketCorsOrigins } from "../../lib/stacks/storage-stack";
import { hasEvalHistoryBucket } from "../../lib/config/eval-history";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig } from "../support/env-config";

describe("StorageStack", () => {
  let app: cdk.App;
  let stack: StorageStack;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "test", domainName: "test.example.com" });

    stack = new StorageStack(app, "TestStorageStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
    });
  });

  describe("data bucket configuration", () => {
    test("creates data bucket with correct name", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        BucketName: "fangorn-test-data",
      });
    });

    test("enables S3-managed encryption", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        BucketEncryption: {
          ServerSideEncryptionConfiguration: [
            {
              ServerSideEncryptionByDefault: {
                SSEAlgorithm: "AES256",
              },
            },
          ],
        },
      });
    });

    test("blocks public access", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        PublicAccessBlockConfiguration: {
          BlockPublicAcls: true,
          BlockPublicPolicy: true,
          IgnorePublicAcls: true,
          RestrictPublicBuckets: true,
        },
      });
    });

    test("enforces SSL", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::S3::BucketPolicy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: "Deny",
              Condition: {
                Bool: {
                  "aws:SecureTransport": "false",
                },
              },
            }),
          ]),
        },
      });
    });

    test("configures lifecycle rules", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        LifecycleConfiguration: {
          Rules: Match.arrayWith([
            Match.objectLike({
              Id: "cleanup-incomplete-uploads",
              AbortIncompleteMultipartUpload: {
                DaysAfterInitiation: 7,
              },
              Status: "Enabled",
            }),
          ]),
        },
      });
    });

    test("configures CORS for domain", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        CorsConfiguration: {
          CorsRules: [
            {
              AllowedMethods: ["GET", "PUT", "POST"],
              AllowedOrigins: ["https://test.example.com"],
              AllowedHeaders: ["*"],
              MaxAge: 3000,
            },
          ],
        },
      });
    });
  });

  describe("data bucket CORS origins", () => {
    test("a review environment admits any origin", () => {
      // Its UI is served at the gateway NLB's hostname, assigned after this
      // stack deploys; a rule naming the placeholder domainName refused every
      // browser upload (the documents e2e spec timed out on it).
      const review = makeEnvConfig({
        name: "review3",
        domainName: "fangorn-review3.internal",
      });
      expect(dataBucketCorsOrigins(review)).toEqual(["*"]);

      const reviewStack = new StorageStack(new cdk.App(), "ReviewStorageStack", {
        env: { account: review.account, region: review.region },
        envConfig: review,
      });
      cdk.assertions.Template.fromStack(reviewStack).hasResourceProperties(
        "AWS::S3::Bucket",
        {
          BucketName: Match.stringLikeRegexp("-data"),
          CorsConfiguration: {
            CorsRules: [Match.objectLike({ AllowedOrigins: ["*"] })],
          },
        },
      );
    });

    test.each(["integ", "prod", "dev-alice"])(
      "%s admits only its own https domain",
      (name) => {
        const env = makeEnvConfig({ name, domainName: "fangorn.example.com" });
        expect(dataBucketCorsOrigins(env)).toEqual([
          "https://fangorn.example.com",
        ]);
      },
    );
  });

  describe("artifacts bucket configuration", () => {
    test("creates artifacts bucket with correct name", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        BucketName: "fangorn-test-artifacts",
      });
    });

    test("configures expiration lifecycle rule", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        BucketName: "fangorn-test-artifacts",
        LifecycleConfiguration: {
          Rules: Match.arrayWith([
            Match.objectLike({
              Id: "cleanup-old-artifacts",
              ExpirationInDays: 30,
              Status: "Enabled",
            }),
          ]),
        },
      });
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks with suppressions", () => {
      cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ verbose: true }));

      NagSuppressions.addStackSuppressions(stack, [
        {
          id: "AwsSolutions-S1",
          reason: "Access logging not required for data bucket",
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
      const nistStack = new StorageStack(nistApp, "NistStorageStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
      });

      cdk.Aspects.of(nistStack).add(new NIST80053R5Checks({ verbose: true }));

      NagSuppressions.addStackSuppressions(nistStack, [
        {
          id: "NIST.800.53.R5-S3BucketLoggingEnabled",
          reason: "Access logging not required for data bucket in non-prod",
        },
        {
          id: "NIST.800.53.R5-S3BucketReplicationEnabled",
          reason: "Cross-region replication not required for non-prod",
        },
        {
          id: "NIST.800.53.R5-S3BucketVersioningEnabled",
          reason: "Versioning enabled only in production",
        },
        {
          id: "NIST.800.53.R5-S3DefaultEncryptionKMS",
          reason: "Using S3-managed encryption (AES-256) for non-prod; KMS encryption in production",
        },
      ]);

      const errors = Annotations.fromStack(nistStack).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );

      expect(errors).toHaveLength(0);
    });
  });

  // The eval-history bucket only exists in integ/prod, so the "test" fixture
  // above never exercises it. These suppress the data/artifacts findings on
  // those buckets only (same ids and reasons as the stack-level tests above) —
  // a stack-level suppression would also hide any eval-history finding behind
  // a justification written for a different bucket.
  describe("cdk-nag compliance (integ, with eval history bucket)", () => {
    function integStorageStack(id: string): StorageStack {
      const integConfig = makeEnvConfig({ name: "integ" });
      return new StorageStack(new cdk.App(), id, {
        env: { account: integConfig.account, region: integConfig.region },
        envConfig: integConfig,
      });
    }

    function suppressOnBuckets(
      buckets: IConstruct[],
      suppressions: { id: string; reason: string }[]
    ): void {
      for (const bucket of buckets) {
        NagSuppressions.addResourceSuppressions(bucket, suppressions, true);
      }
    }

    test("passes AWS Solutions checks", () => {
      const s = integStorageStack("IntegNagSolutions");
      cdk.Aspects.of(s).add(new AwsSolutionsChecks({ verbose: true }));

      suppressOnBuckets(
        [s.dataBucket, s.artifactsBucket],
        [{ id: "AwsSolutions-S1", reason: "Access logging not required for data bucket" }]
      );
      suppressOnBuckets(
        [s.evalHistoryBucket!],
        [
          {
            id: "AwsSolutions-S1",
            reason:
              "Eval history holds non-sensitive eval scores written by a single " +
              "PutObject-only role; versioning preserves every write, so a " +
              "dedicated access-log bucket adds cost without audit value",
          },
        ]
      );

      const errors = Annotations.fromStack(s).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );
      expect(errors).toHaveLength(0);
    });

    test("passes NIST 800-53 Rev 5 checks", () => {
      const s = integStorageStack("IntegNagNist");
      cdk.Aspects.of(s).add(new NIST80053R5Checks({ verbose: true }));

      suppressOnBuckets(
        [s.dataBucket, s.artifactsBucket],
        [
          {
            id: "NIST.800.53.R5-S3BucketLoggingEnabled",
            reason: "Access logging not required for data bucket in non-prod",
          },
          {
            id: "NIST.800.53.R5-S3BucketReplicationEnabled",
            reason: "Cross-region replication not required for non-prod",
          },
          {
            id: "NIST.800.53.R5-S3BucketVersioningEnabled",
            reason: "Versioning enabled only in production",
          },
          {
            id: "NIST.800.53.R5-S3DefaultEncryptionKMS",
            reason: "Using S3-managed encryption (AES-256) for non-prod; KMS encryption in production",
          },
        ]
      );
      // Versioning and KMS encryption are satisfied by the bucket's own config;
      // only logging and replication are suppressed, each for this bucket.
      suppressOnBuckets(
        [s.evalHistoryBucket!],
        [
          {
            id: "NIST.800.53.R5-S3BucketLoggingEnabled",
            reason:
              "Eval history holds non-sensitive eval scores written by a single " +
              "PutObject-only role; versioning preserves every write, so a " +
              "dedicated access-log bucket adds cost without audit value",
          },
          {
            id: "NIST.800.53.R5-S3BucketReplicationEnabled",
            reason:
              "Eval scores are re-derivable trend data; versioned single-region " +
              "S3 durability is sufficient, cross-region replication is not warranted",
          },
        ]
      );

      const errors = Annotations.fromStack(s).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );
      expect(errors).toHaveLength(0);
    });
  });

  describe("production configuration", () => {
    test("enables versioning in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new StorageStack(app, "ProdStorageStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        BucketName: "fangorn-prod-data",
        VersioningConfiguration: {
          Status: "Enabled",
        },
      });
    });

    test("retains buckets on deletion in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new StorageStack(app, "ProdStorageStack2", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResource("AWS::S3::Bucket", {
        DeletionPolicy: "Retain",
        UpdateReplacePolicy: "Retain",
      });
    });

    test("extends artifact retention in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new StorageStack(app, "ProdStorageStack3", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResourceProperties("AWS::S3::Bucket", {
        BucketName: "fangorn-prod-artifacts",
        LifecycleConfiguration: {
          Rules: Match.arrayWith([
            Match.objectLike({
              Id: "cleanup-old-artifacts",
              ExpirationInDays: 365,
            }),
          ]),
        },
      });
    });
  });

  describe("eval history bucket", () => {
    test.each([
      ["integ", true],
      ["prod", true],
      ["test", false],
      ["review3", false],
      ["dev-someone", false],
    ])("hasEvalHistoryBucket(%s) is %s", (name, expected) => {
      expect(hasEvalHistoryBucket(makeEnvConfig({ name }))).toBe(expected);
    });

    test("integ creates a retained, versioned bucket with lifecycle rules", () => {
      const integConfig = makeEnvConfig({ name: "integ" });
      const integStack = new StorageStack(app, "IntegStorageStack", {
        env: { account: integConfig.account, region: integConfig.region },
        envConfig: integConfig,
      });

      const template = cdk.assertions.Template.fromStack(integStack);
      template.hasResource("AWS::S3::Bucket", {
        DeletionPolicy: "Retain",
        UpdateReplacePolicy: "Retain",
        Properties: Match.objectLike({
          BucketName: "fangorn-integ-eval-history",
          VersioningConfiguration: { Status: "Enabled" },
          BucketEncryption: {
            ServerSideEncryptionConfiguration: [
              Match.objectLike({
                BucketKeyEnabled: true,
                ServerSideEncryptionByDefault: { SSEAlgorithm: "aws:kms" },
              }),
            ],
          },
          PublicAccessBlockConfiguration: {
            BlockPublicAcls: true,
            BlockPublicPolicy: true,
            IgnorePublicAcls: true,
            RestrictPublicBuckets: true,
          },
          LifecycleConfiguration: {
            Rules: Match.arrayWith([
              Match.objectLike({
                Id: "cleanup-incomplete-uploads",
                AbortIncompleteMultipartUpload: { DaysAfterInitiation: 1 },
              }),
              Match.objectLike({
                Id: "expire-noncurrent-versions",
                NoncurrentVersionExpiration: { NoncurrentDays: 90 },
              }),
              Match.objectLike({
                Id: "transition-to-ia",
                Transitions: [
                  { StorageClass: "STANDARD_IA", TransitionInDays: 90 },
                ],
              }),
            ]),
          },
        }),
      });
      // No auto-delete custom resource tagging the bucket for emptying.
      template.hasResourceProperties("AWS::S3::Bucket", {
        BucketName: "fangorn-integ-eval-history",
        Tags: Match.not(
          Match.arrayWith([Match.objectLike({ Key: "aws-cdk:auto-delete-objects" })])
        ),
      });
      expect(integStack.evalHistoryBucket).toBeDefined();
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/integ/s3/eval-history-bucket",
      });
    });

    test.each(["test", "review3"])("%s creates no eval history bucket", (name) => {
      const cfg = makeEnvConfig({ name });
      const s = new StorageStack(app, `NoEval${name}`, {
        env: { account: cfg.account, region: cfg.region },
        envConfig: cfg,
      });
      const template = cdk.assertions.Template.fromStack(s);
      const buckets = template.findResources("AWS::S3::Bucket");
      expect(JSON.stringify(buckets)).not.toContain("eval-history");
      const params = template.findResources("AWS::SSM::Parameter");
      expect(JSON.stringify(params)).not.toContain("eval-history");
      expect(s.evalHistoryBucket).toBeUndefined();
    });
  });
});
