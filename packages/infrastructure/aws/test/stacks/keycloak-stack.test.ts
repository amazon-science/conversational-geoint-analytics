/**
 * Tests for KeycloakStack — SSM parameters and Secrets Manager secret.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks } from "cdk-nag";
import { KeycloakStack } from "../../lib/stacks/keycloak-stack";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig } from "../support/env-config";

describe("KeycloakStack", () => {
  let app: cdk.App;
  let stack: KeycloakStack;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({
      name: "test",
      domainName: "test.example.com",
      authProvider: "keycloak",
    });

    stack = new KeycloakStack(app, "TestKeycloakStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
      keycloakUrl: "https://keycloak.example.com",
      keycloakRealm: "fangorn",
      keycloakClientId: "fangorn-ui",
      keycloakClientSecret: "test-secret-value",  // pragma: allowlist secret
    });
  });

  describe("SSM parameters", () => {
    test("creates auth provider parameter", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/auth/provider",
        Value: "keycloak",
        Type: "String",
      });
    });  // pragma: allowlist secret

    test("creates Keycloak URL parameter", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/keycloak/url",
        Value: "https://keycloak.example.com",
        Type: "String",
      });
    });

    test("creates Keycloak realm parameter", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/keycloak/realm",
        Value: "fangorn",
        Type: "String",
      });
    });

    test("creates Keycloak client ID parameter", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/keycloak/client-id",
        Value: "fangorn-ui",
        Type: "String",
      });
    });
  });

  describe("Secrets Manager", () => {
    test("creates client secret in Secrets Manager", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SecretsManager::Secret", {
        Name: "fangorn-test-keycloak-client-secret",
      });
    });

    test("does not create SSM SecureString parameters", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      const params = template.findResources("AWS::SSM::Parameter");
      for (const [, resource] of Object.entries(params)) {
        const props = resource.Properties as { Type?: string };
        expect(props.Type).not.toBe("SecureString");
      }
    });
  });

  describe("synthesizes successfully", () => {
    test("stack synthesizes without errors", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      expect(template.toJSON()).toBeDefined();
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks", () => {
      const nagApp = new cdk.App();
      const nagStack = new KeycloakStack(nagApp, "NagKeycloakStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
        keycloakUrl: "https://keycloak.example.com",
        keycloakRealm: "fangorn",
        keycloakClientId: "fangorn-ui",
        keycloakClientSecret: "test-secret-value",
      });

      cdk.Aspects.of(nagStack).add(new AwsSolutionsChecks({ verbose: true }));

      const errors = Annotations.fromStack(nagStack).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );

      expect(errors).toHaveLength(0);
    });
  });
});
