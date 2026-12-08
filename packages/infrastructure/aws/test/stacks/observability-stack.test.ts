/**
 * Tests for ObservabilityStack with cdk-nag security compliance.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import { ObservabilityStack } from "../../lib/stacks/observability-stack";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig } from "../support/env-config";

describe("ObservabilityStack", () => {
  let app: cdk.App;
  let stack: ObservabilityStack;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "test" });

    stack = new ObservabilityStack(app, "TestObservabilityStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
    });
  });

  describe("CloudWatch Log Groups", () => {
    test("creates log group per namespace", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      // 4 namespace groups + 1 metrics group = 5
      template.resourceCountIs("AWS::Logs::LogGroup", 5);
    });

    test("creates log groups for all four namespaces", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      for (const ns of [
        "fangorn-platform",
        "fangorn-infrastructure",
        "fangorn-observability",
        "fangorn-mlops",
      ]) {
        template.hasResourceProperties("AWS::Logs::LogGroup", {
          LogGroupName: `/fangorn/test/${ns}`,
        });
      }
    });

    test("creates metrics log group for ADOT EMF", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Logs::LogGroup", {
        LogGroupName: "/fangorn/test/metrics",
      });
    });

    test("sets 7-day retention for dev tier", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      // All log groups should have same retention
      const groups = template.findResources("AWS::Logs::LogGroup");
      for (const [, resource] of Object.entries(groups)) {
        expect(
          (resource as { Properties: { RetentionInDays: number } }).Properties
            .RetentionInDays
        ).toBe(7);
      }
    });

    test("uses DESTROY removal policy for dev tier", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResource("AWS::Logs::LogGroup", {
        DeletionPolicy: "Delete",
      });
    });
  });

  describe("SNS Topic", () => {
    test("creates SNS topic with correct name", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SNS::Topic", {
        TopicName: "fangorn-test-alerts",
        DisplayName: "Fangorn test alerts",
      });
    });
  });

  describe("SSM Parameters", () => {
    test("creates SSM parameter for log group prefix", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/observability/log-group-name",
        Value: "/fangorn/test/",
      });
    });

    test("creates SSM parameter for SNS topic ARN", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/observability/sns-topic-arn",
      });
    });
  });

  describe("tier-based configuration", () => {
    test("sets 30-day retention for integ tier", () => {
      const integConfig: EnvironmentConfig = {
        ...envConfig,
        name: "integ",
        tier: "integ",
        isProduction: false,
        logRetentionDays: 30,
      };

      const integStack = new ObservabilityStack(app, "IntegObservabilityStack", {
        env: { account: integConfig.account, region: integConfig.region },
        envConfig: integConfig,
      });

      const template = cdk.assertions.Template.fromStack(integStack);
      template.hasResourceProperties("AWS::Logs::LogGroup", {
        RetentionInDays: 30,
      });
    });

    test("uses RETAIN removal policy for integ tier", () => {
      const integConfig: EnvironmentConfig = {
        ...envConfig,
        name: "integ",
        tier: "integ",
        isProduction: false,
        logRetentionDays: 30,
      };

      const integStack = new ObservabilityStack(app, "IntegObsStack2", {
        env: { account: integConfig.account, region: integConfig.region },
        envConfig: integConfig,
      });

      const template = cdk.assertions.Template.fromStack(integStack);
      template.hasResource("AWS::Logs::LogGroup", {
        DeletionPolicy: "Retain",
        UpdateReplacePolicy: "Retain",
      });
    });

    test("sets 365-day retention for prod tier", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        tier: "prod",
        isProduction: true,
        logRetentionDays: 365,
      };

      const prodStack = new ObservabilityStack(app, "ProdObservabilityStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResourceProperties("AWS::Logs::LogGroup", {
        RetentionInDays: 365,
      });
    });

    test("uses RETAIN removal policy for prod tier", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        tier: "prod",
        isProduction: true,
        logRetentionDays: 365,
      };

      const prodStack = new ObservabilityStack(app, "ProdObsStack2", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResource("AWS::Logs::LogGroup", {
        DeletionPolicy: "Retain",
        UpdateReplacePolicy: "Retain",
      });
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks with suppressions", () => {
      cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ verbose: true }));

      NagSuppressions.addStackSuppressions(stack, [
        {
          id: "AwsSolutions-SNS2",
          reason: "SNS encryption uses default SSE, KMS not required for non-prod",
        },
        {
          id: "AwsSolutions-SNS3",
          reason: "SNS SSL enforcement configured at subscription level",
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
      const nistStack = new ObservabilityStack(nistApp, "NistObservabilityStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
      });

      cdk.Aspects.of(nistStack).add(new NIST80053R5Checks({ verbose: true }));

      NagSuppressions.addStackSuppressions(nistStack, [
        {
          id: "NIST.800.53.R5-SNSEncryptedKMS",
          reason: "SNS uses default SSE, KMS not required for non-prod",
        },
        {
          id: "NIST.800.53.R5-CloudWatchLogGroupEncrypted",
          reason: "Log group uses default encryption for non-prod",
        },
      ]);

      const errors = Annotations.fromStack(nistStack).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );

      expect(errors).toHaveLength(0);
    });
  });
});
