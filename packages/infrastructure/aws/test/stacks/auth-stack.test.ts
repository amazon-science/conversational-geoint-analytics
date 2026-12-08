/**
 * Tests for AuthStack with cdk-nag security compliance.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match, Template } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import { AuthStack, SamlConfig, samlConstructId } from "../../lib/stacks/auth-stack";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig } from "../support/env-config";

describe("AuthStack", () => {
  let app: cdk.App;
  let stack: AuthStack;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "test", domainName: "test.example.com" });

    stack = new AuthStack(app, "TestAuthStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
    });
  });

  describe("Cognito User Pool configuration", () => {
    test("creates user pool with correct name", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        UserPoolName: "fangorn-test-users",
      });
    });

    test("disables self sign-up", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        AdminCreateUserConfig: {
          AllowAdminCreateUserOnly: true,
        },
      });
    });

    test("enables email sign-in", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        UsernameAttributes: ["email"],
        AutoVerifiedAttributes: ["email"],
      });
    });

    test("configures strong password policy", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        Policies: {
          PasswordPolicy: {
            MinimumLength: 12,
            RequireLowercase: true,
            RequireUppercase: true,
            RequireNumbers: true,
            RequireSymbols: true,
            TemporaryPasswordValidityDays: 7,
          },
        },
      });
    });

    test("configures email-only account recovery", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        AccountRecoverySetting: {
          RecoveryMechanisms: [
            {
              Name: "verified_email",
              Priority: 1,
            },
          ],
        },
      });
    });

    test("includes custom attributes for workspace and role", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        Schema: Match.arrayWith([
          Match.objectLike({
            Name: "workspaceId",
            AttributeDataType: "String",
            Mutable: true,
          }),
          Match.objectLike({
            Name: "role",
            AttributeDataType: "String",
            Mutable: true,
          }),
        ]),
      });
    });
  });

  describe("User Pool Client configuration", () => {
    test("creates confidential client with secret (SSR)", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        GenerateSecret: true,
      });
    });

    test("configures OAuth flows", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        AllowedOAuthFlows: ["code"],
        AllowedOAuthScopes: ["email", "openid", "profile"],
        AllowedOAuthFlowsUserPoolClient: true,
      });
    });

    test("configures callback URLs for better-auth SSR", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        CallbackURLs: Match.arrayWith([
          "https://test.example.com/api/auth/callback/cognito",
          "http://localhost:3000/api/auth/callback/keycloak",
        ]),
      });
    });

    test("enables token revocation", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        EnableTokenRevocation: true,
      });
    });

    test("prevents user existence errors", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        PreventUserExistenceErrors: "ENABLED",
      });
    });
  });

  describe("Resource Server configuration", () => {
    test("creates API resource server with scopes", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::Cognito::UserPoolResourceServer", {
        Identifier: "fangorn-api",
        Name: "Fangorn API",
        Scopes: Match.arrayWith([
          Match.objectLike({ ScopeName: "read" }),
          Match.objectLike({ ScopeName: "write" }),
          Match.objectLike({ ScopeName: "admin" }),
        ]),
      });
    });
  });

  describe("outputs", () => {
    test("exports JWKS URL for Warden integration", () => {
      // The URL is a token (region prefix + AWS::URLSuffix + userPoolId), so
      // assert the literal fragments that survive tokenisation: the region
      // prefix and the JWKS path. The partition suffix is asserted below.
      expect(stack.jwksUrl).toMatch(/cognito-idp\.us-east-1\./);
      expect(stack.jwksUrl).toMatch(/\.well-known\/jwks\.json$/);
    });

    test("exports issuer URL for Warden integration", () => {
      expect(stack.issuerUrl).toMatch(/^https:\/\/cognito-idp\.us-east-1\./);
    });

    test("issuer DNS suffix is partition-aware, not a hardcoded amazonaws.com", () => {
      // The synthesized IssuerUrl output must join in the AWS::URLSuffix
      // pseudo-param (amazonaws.com in commercial, amazonaws.com.cn / c2s.ic.gov
      // in other partitions) rather than baking amazonaws.com into the string —
      // Warden's JWT validation rejects every token if the issuer suffix is
      // wrong for the deployment's partition.
      const template = Template.fromStack(stack);
      const outputs = template.findOutputs("IssuerUrl");
      const joined = JSON.stringify(Object.values(outputs)[0].Value);
      expect(joined).toContain("URLSuffix");
      expect(joined).not.toContain("amazonaws.com");
    });
  });

  describe("test-seed secret", () => {
    test("generates one stable secret for a non-production environment", () => {
      const template = Template.fromStack(stack);
      template.hasResourceProperties("AWS::SecretsManager::Secret", {
        Name: "fangorn-test-test-seed-secret",
        GenerateSecretString: {
          SecretStringTemplate: "{}",
          GenerateStringKey: "test_seed_secret",
          ExcludePunctuation: true,
          PasswordLength: 48,
        },
      });
    });

    test("is not created in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
      };
      const prodStack = new AuthStack(app, "ProdTestSeedAuthStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });
      const names = Object.values(
        Template.fromStack(prodStack).findResources("AWS::SecretsManager::Secret")
      ).map((resource) => resource.Properties.Name);
      expect(names).toContain("fangorn-prod-auth-secrets");
      expect(names).not.toContain("fangorn-prod-test-seed-secret");
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks with suppressions", () => {
      cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ verbose: true }));

      NagSuppressions.addStackSuppressions(stack, [
        {
          id: "AwsSolutions-COG1",
          reason: "Password policy meets requirements",
        },
        {
          id: "AwsSolutions-COG2",
          reason: "MFA is optional for non-production",
        },
        {
          id: "AwsSolutions-COG3",
          reason: "Advanced security mode is off for non-production",
        },
        {
          id: "AwsSolutions-COG8",
          reason: "Plus tier / feature plan not required for non-production",
        },
        {
          id: "AwsSolutions-IAM4",
          reason: "AwsCustomResource uses AWS managed Lambda execution policy",
        },
        {
          id: "AwsSolutions-IAM5",
          reason: "AwsCustomResource scoped to user pool ARN",
        },
        {
          id: "AwsSolutions-L1",
          reason: "AwsCustomResource Lambda runtime managed by CDK",
        },
        {
          id: "AwsSolutions-SMG4",
          reason: "Auth secrets rotation not required — regenerated on Cognito client replacement",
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

      const nistStack = new AuthStack(nistApp, "NistAuthStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
      });

      cdk.Aspects.of(nistStack).add(new NIST80053R5Checks({ verbose: true }));

      NagSuppressions.addStackSuppressions(nistStack, [
        {
          id: "NIST.800.53.R5-CognitoUserPoolMFA",
          reason: "MFA is optional for non-production environments",
        },
        {
          id: "NIST.800.53.R5-CognitoUserPoolAdvancedSecurityModeEnforced",
          reason: "Advanced security mode is off for non-production",
        },
        {
          id: "NIST.800.53.R5-SecretsManagerRotationEnabled",
          reason: "Auth secrets regenerated on Cognito client replacement, rotation not required",
        },
        {
          id: "NIST.800.53.R5-SecretsManagerUsingKMSKey",
          reason: "Uses default AWS encryption for non-prod, same as other non-prod secrets",
        },
        {
          id: "NIST.800.53.R5-IAMNoInlinePolicy",
          reason: "AwsCustomResource generates inline policies by design",
        },
        {
          id: "NIST.800.53.R5-LambdaConcurrency",
          reason: "AwsCustomResource Lambda is CDK-internal",
        },
        {
          id: "NIST.800.53.R5-LambdaDLQ",
          reason: "AwsCustomResource Lambda is CDK-internal",
        },
        {
          id: "NIST.800.53.R5-LambdaInsideVPC",
          reason: "AwsCustomResource Lambda is CDK-internal",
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
    test("enables optional MFA in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new AuthStack(app, "ProdAuthStack", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        MfaConfiguration: "OPTIONAL",
      });
    });

    test("retains user pool on deletion in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const prodStack = new AuthStack(app, "ProdAuthStack2", {
        env: { account: prodConfig.account, region: prodConfig.region },
        envConfig: prodConfig,
      });

      const template = cdk.assertions.Template.fromStack(prodStack);
      template.hasResource("AWS::Cognito::UserPool", {
        DeletionPolicy: "Retain",
        UpdateReplacePolicy: "Retain",
      });
    });
  });

  describe("SAML federation configuration", () => {
    const METADATA_URL = "https://idp.example.com/saml/metadata";

    const samlStackWith = (id: string, saml: SamlConfig, config = envConfig) =>
      new AuthStack(app, id, {
        env: { account: config.account, region: config.region },
        envConfig: config,
        saml,
      });

    test("creates a SAML identity provider named SAML by default", () => {
      const template = Template.fromStack(
        samlStackWith("SamlAuthStack", { metadataUrl: METADATA_URL })
      );
      template.hasResourceProperties("AWS::Cognito::UserPoolIdentityProvider", {
        ProviderName: "SAML",
        ProviderType: "SAML",
        ProviderDetails: Match.objectLike({ MetadataURL: METADATA_URL }),
      });
    });

    test("does not create SAML provider when config not provided", () => {
      const template = Template.fromStack(stack);
      template.resourceCountIs("AWS::Cognito::UserPoolIdentityProvider", 0);
    });

    test("uses a configured provider name on the provider and the UI client", () => {
      const template = Template.fromStack(
        samlStackWith("SamlAuthStackNamed", {
          metadataUrl: METADATA_URL,
          providerName: "CorpSAML",
        })
      );
      template.hasResourceProperties("AWS::Cognito::UserPoolIdentityProvider", {
        ProviderName: "CorpSAML",
      });
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        SupportedIdentityProviders: ["CorpSAML"],
      });
    });

    test.each([
      ["SAML", "Saml"],
      ["CorpSAML", "CorpSaml"],
      ["Okta", "Okta"],
    ])(
      "keeps provider %s at construct ID %s so its logical ID never moves",
      (providerName, constructId) => {
        // A deployed provider whose logical ID changes is created anew under
        // the same ProviderName, which Cognito rejects; the ID must follow the
        // name alone.
        expect(samlConstructId(providerName)).toBe(constructId);
        const samlStack = samlStackWith(`SamlAuthStackId${constructId}`, {
          metadataUrl: METADATA_URL,
          providerName,
        });
        expect(samlStack.samlIdentityProvider?.node.id).toBe(constructId);
      }
    );

    test("federates through SAML only (no native COGNITO) when SAML is configured", () => {
      // Native Cognito username/password sign-in is basic auth and fails the
      // security bar, so the UI client federates through SAML only. The Hosted
      // UI still hands off on amazoncognito.com — all the E2E auth-flow test
      // asserts — so no coverage is lost.
      const template = Template.fromStack(
        samlStackWith("SamlAuthStack4", { metadataUrl: METADATA_URL })
      );
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        ClientName: "fangorn-test-ui-client",
        SupportedIdentityProviders: ["SAML"],
      });
    });

    test("disables username/password auth flows on the UI client", () => {
      // Only refresh-token auth remains; USER_PASSWORD_AUTH / USER_SRP_AUTH are
      // the API-side basic-auth path and must not be present.
      const template = Template.fromStack(
        samlStackWith("SamlAuthStackFlows", { metadataUrl: METADATA_URL })
      );
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        ClientName: "fangorn-test-ui-client",
        ExplicitAuthFlows: ["ALLOW_REFRESH_TOKEN_AUTH"],
      });
    });

    test("federates through SAML only (no native COGNITO) in production", () => {
      const prodConfig: EnvironmentConfig = {
        ...envConfig,
        name: "prod",
        isProduction: true,
        tier: "prod",
        natGateways: 3,
        dbBackupRetentionDays: 30,
      };

      const template = Template.fromStack(
        samlStackWith("ProdSamlAuthStack", { metadataUrl: METADATA_URL }, prodConfig)
      );
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        ClientName: "fangorn-prod-ui-client",
        SupportedIdentityProviders: ["SAML"],
      });
    });

    test("exposes SAML identity provider property", () => {
      const samlStack = samlStackWith("SamlAuthStack5", { metadataUrl: METADATA_URL });
      expect(samlStack.samlIdentityProvider).toBeDefined();
    });
  });
});
