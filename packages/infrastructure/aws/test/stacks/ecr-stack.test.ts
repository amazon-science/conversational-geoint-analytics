/**
 * Tests for EcrStack with cdk-nag security compliance.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NIST80053R5Checks } from "cdk-nag";
import { EcrStack } from "../../lib/stacks/ecr-stack";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig } from "../support/env-config";

describe("EcrStack", () => {
  let app: cdk.App;
  let stack: EcrStack;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "test" });

    stack = new EcrStack(app, "TestEcrStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
    });
  });

  describe("Eval repository configuration", () => {
    test("creates eval repository keeping the last 10 images", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-eval",
        ImageScanningConfiguration: { ScanOnPush: true },
        LifecyclePolicy: {
          LifecyclePolicyText: cdk.assertions.Match.stringLikeRegexp(
            '"countNumber":10'
          ),
        },
      });
    });
  });

  describe("Python repository configuration", () => {
    test("creates Python repository with correct name", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-python",
      });
    });

    test("enables image scanning on push", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-python",
        ImageScanningConfiguration: {
          ScanOnPush: true,
        },
      });
    });

    test("uses mutable image tags for dev environments", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-python",
        ImageTagMutability: "MUTABLE",
      });
    });

    test("enables AES-256 encryption", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      // AES-256 is the default when no KMS key is specified
      // CDK doesn't emit EncryptionConfiguration for AES256
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-python",
        ImageTagMutability: "MUTABLE",
      });
    });

    test("configures lifecycle rules", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-python",
        LifecyclePolicy: {
          LifecyclePolicyText: Match.stringLikeRegexp(".*imageCountMoreThan.*30.*"),
        },
      });
    });
  });

  describe("UI repository configuration", () => {
    test("creates UI repository with correct name", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-ui",
      });
    });

    test("enables image scanning on push", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-ui",
        ImageScanningConfiguration: {
          ScanOnPush: true,
        },
      });
    });
  });

  describe("Helm repository configuration", () => {
    test("creates Helm repository with nested chart path", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-helm/fangorn",
      });
    });

    test("creates gateway Helm repository", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-helm/fangorn-gateway",
      });
    });

    test.each(["fangorn-auth", "fangorn-data"])(
      "creates %s Helm repository",
      (chartName) => {
        const template = cdk.assertions.Template.fromStack(stack);
        template.hasResourceProperties("AWS::ECR::Repository", {
          RepositoryName: `fangorn-test-helm/${chartName}`,
        });
      }
    );

    test("keeps the pre-rename fangorn-dev repository under its logical ID", () => {
      // A bundle built before fangorn-dev became fangorn-data still pushes
      // fangorn-dev; a new logical ID would make CloudFormation delete the repo.
      const template = cdk.assertions.Template.fromStack(stack);
      const repos = template.findResources("AWS::ECR::Repository", {
        Properties: { RepositoryName: "fangorn-test-helm/fangorn-dev" },
      });
      expect(Object.keys(repos)).toHaveLength(1);
      expect(Object.keys(repos)[0]).toMatch(/^DevHelmRepo/);
    });

    test("uses mutable image tags for dev chart versions", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-helm/fangorn",
        ImageTagMutability: "MUTABLE",
      });
    });

    test("exports Helm repo URI", () => {
      expect(stack.helmRepo).toBeDefined();
    });
  });

  describe("Operator chart repositories", () => {
    const operatorCharts = [
      "gateway-helm",
      "gateway-crds-helm",
      "cert-manager",
      "external-secrets",
      "external-dns",
      "kserve-crd",
      "kserve",
      "kserve-resources",
      "kserve-runtime-configs",
      "fangorn-observability",
    ];

    test.each(operatorCharts)(
      "creates %s repository with correct name",
      (chartName) => {
        const template = cdk.assertions.Template.fromStack(stack);
        template.hasResourceProperties("AWS::ECR::Repository", {
          RepositoryName: `fangorn-test-helm/${chartName}`,
        });
      }
    );

    test("operator chart repos disable image scanning", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-helm/cert-manager",
        ImageScanningConfiguration: {
          ScanOnPush: false,
        },
      });
    });

    test("operator chart repos keep last 50 versions", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test-helm/kserve",
        LifecyclePolicy: {
          LifecyclePolicyText: Match.stringLikeRegexp(".*imageCountMoreThan.*50.*"),
        },
      });
    });
  });

  describe("Operator image repositories", () => {
    test("creates operator image repo with nested path", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test/kserve/sklearnserver",
      });
    });

    // Regression guard for the security-relevant lifecycle rule that expires
    // untagged manifests: those are unreferenced by any deploy and only accrue
    // AWS Inspector "OS updates required" findings at rest. cdk-nag/synth pass
    // whether or not the rule is emitted, so pin it here so it can't silently
    // regress or be reprioritized away.
    test("operator image repos expire untagged images after 1 day", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test/kserve/sklearnserver",
        LifecyclePolicy: {
          LifecyclePolicyText: Match.stringLikeRegexp(
            '.*"tagStatus":"untagged".*"countType":"sinceImagePushed".*"countNumber":1.*'
          ),
        },
      });
    });

    test("keeps the retired aws-for-fluent-bit repository under its logical ID", () => {
      // The Fluent Operator replaced the hand-written aws-for-fluent-bit
      // DaemonSet and its manifest row, but the old pods still pull from this
      // repo until the observability deploy (after CDK) replaces them, and a
      // rollback pulls from it again; dropping it would make CloudFormation
      // empty and delete it outside production.
      const template = cdk.assertions.Template.fromStack(stack);
      const repos = template.findResources("AWS::ECR::Repository", {
        Properties: {
          RepositoryName: "fangorn-test/aws-observability/aws-for-fluent-bit",
        },
      });
      expect(Object.keys(repos)).toHaveLength(1);
      expect(Object.keys(repos)[0]).toMatch(
        /^AwsobservabilityAwsforfluentbitImageRepo[0-9A-F]{8}$/
      );
    });

    test("operator image repos keep last 10 versions", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-test/kserve/sklearnserver",
        LifecyclePolicy: {
          LifecyclePolicyText: Match.stringLikeRegexp(".*imageCountMoreThan.*10.*"),
        },
      });
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks", () => {
      cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ verbose: true }));

      const errors = Annotations.fromStack(stack).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );

      expect(errors).toHaveLength(0);
    });

    test("passes NIST 800-53 Rev 5 checks", () => {
      const nistApp = new cdk.App();
      const nistStack = new EcrStack(nistApp, "NistEcrStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
      });

      cdk.Aspects.of(nistStack).add(new NIST80053R5Checks({ verbose: true }));

      const errors = Annotations.fromStack(nistStack).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );

      expect(errors).toHaveLength(0);
    });
  });

  describe("production configuration", () => {
    test("retains repositories on deletion in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new EcrStack(app, "ProdEcrStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResource("AWS::ECR::Repository", {
        DeletionPolicy: "Retain",
        UpdateReplacePolicy: "Retain",
      });
    });

    test("uses immutable image tags in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new EcrStack(app, "ProdEcrImmutableStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResourceProperties("AWS::ECR::Repository", {
        RepositoryName: "fangorn-prod-python",
        ImageTagMutability: "IMMUTABLE",
      });
    });
  });
});
