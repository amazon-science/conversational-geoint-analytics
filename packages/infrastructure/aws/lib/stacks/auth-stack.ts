/**
 * Auth stack for Fangorn AWS infrastructure.
 *
 * Creates Cognito User Pool for authentication with:
 * - User pool with email sign-in
 * - App client for the Fangorn UI
 * - Domain for hosted UI (optional)
 * - SAML federation with an external identity provider (optional)
 *
 * Warden integrates via JWKS endpoint for JWT validation.
 */

import * as cdk from "aws-cdk-lib";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as cr from "aws-cdk-lib/custom-resources";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import { resourceName, getStandardTags, SSM_PATHS } from "../config/constants";
import { EnvironmentConfig } from "../config/environments";

/** Provider name used when a SAML config does not name one. */
export const DEFAULT_SAML_PROVIDER_NAME = "SAML";

/** SAML configuration for an external identity provider. */
export interface SamlConfig {
  /** The IdP's SAML metadata URL. */
  readonly metadataUrl: string;
  /**
   * Cognito provider name (default `SAML`). It prefixes every federated user's
   * Cognito username and fixes the provider's logical ID, so changing it on a
   * deployed pool replaces the provider and re-creates every SSO user.
   */
  readonly providerName?: string;
}

export interface AuthStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
  /** SAML config for an external IdP (optional, enables SSO) */
  readonly saml?: SamlConfig;
}

export class AuthStack extends cdk.Stack {
  public readonly userPool: cognito.IUserPool;
  public readonly userPoolClient: cognito.IUserPoolClient;
  public readonly userPoolDomain: cognito.IUserPoolDomain;
  public readonly jwksUrl: string;
  public readonly issuerUrl: string;
  public readonly samlIdentityProvider?: cognito.UserPoolIdentityProviderSaml;

  constructor(scope: Construct, id: string, props: AuthStackProps) {
    super(scope, id, props);

    const { envConfig, saml } = props;
    const samlProviderName = saml?.providerName ?? DEFAULT_SAML_PROVIDER_NAME;

    const userPool = new cognito.UserPool(this, "UserPool", {
      userPoolName: resourceName(envConfig.name, "users"),
      selfSignUpEnabled: false, // Admin-only user creation
      signInAliases: {
        email: true,
        username: false,
      },
      autoVerify: {
        email: true,
      },
      standardAttributes: {
        email: {
          required: true,
          mutable: true,
        },
        givenName: {
          required: false,
          mutable: true,
        },
        familyName: {
          required: false,
          mutable: true,
        },
      },
      customAttributes: {
        workspaceId: new cognito.StringAttribute({
          mutable: true,
          minLen: 1,
          maxLen: 256,
        }),
        role: new cognito.StringAttribute({
          mutable: true,
          minLen: 1,
          maxLen: 64,
        }),
        alias: new cognito.StringAttribute({
          mutable: true,
          minLen: 1,
          maxLen: 64,
        }),
      },
      passwordPolicy: {
        minLength: 12,
        requireLowercase: true,
        requireUppercase: true,
        requireDigits: true,
        requireSymbols: true,
        tempPasswordValidity: cdk.Duration.days(7),
      },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      removalPolicy: envConfig.isProduction
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
      mfa: envConfig.isProduction
        ? cognito.Mfa.OPTIONAL
        : cognito.Mfa.OFF,
      mfaSecondFactor: {
        sms: false,
        otp: true,
      },
    });

    // Cognito Groups (mirror Keycloak realm roles)
    new cognito.CfnUserPoolGroup(this, "AdminGroup", {
      userPoolId: userPool.userPoolId,
      groupName: "admin",
      description: "Platform administrators",
      precedence: 0,
    });

    new cognito.CfnUserPoolGroup(this, "AnalystGroup", {
      userPoolId: userPool.userPoolId,
      groupName: "analyst",
      description: "Platform analysts",
      precedence: 1,
    });

    const userPoolDomain = userPool.addDomain("Domain", {
      cognitoDomain: {
        domainPrefix: resourceName(envConfig.name, "auth"),
      },
    });

    let samlProvider: cognito.UserPoolIdentityProviderSaml | undefined;
    if (saml) {
      samlProvider = new cognito.UserPoolIdentityProviderSaml(
        this,
        samlConstructId(samlProviderName),
        {
          userPool,
          name: samlProviderName,
          metadata: cognito.UserPoolIdentityProviderSamlMetadata.url(
            saml.metadataUrl
          ),
          idpSignout: true,
          attributeMapping: {
            email: cognito.ProviderAttribute.other("EMAIL"),
            givenName: cognito.ProviderAttribute.other("GIVEN_NAME"),
            familyName: cognito.ProviderAttribute.other("Last name"),
            custom: {
              "custom:alias": cognito.ProviderAttribute.other("UID"),
            },
          },
        }
      );
    }

    // Determine supported identity providers. When SAML is wired it is the
    // ONLY provider on the UI client: native Cognito username/password sign-in
    // is basic auth, which fails the security bar for a publicly reachable
    // endpoint (DAST "UnauthWebEndpoint") — only federated SSO qualifies. The
    // Hosted UI still hands the browser off on amazoncognito.com, and the E2E
    // auth-flow test asserts only that redirect boundary (it never drives a
    // native login form), so dropping COGNITO costs no test coverage. Without
    // SAML (e.g. a review slot) COGNITO is the only way in, so it stays.
    const supportedIdentityProviders = samlProvider
      ? [cognito.UserPoolClientIdentityProvider.custom(samlProviderName)]
      : [cognito.UserPoolClientIdentityProvider.COGNITO];

    const userPoolClient = userPool.addClient("FangornClient", {
      userPoolClientName: resourceName(envConfig.name, "ui", "client"),
      generateSecret: true, // Confidential client for server-side token exchange
      supportedIdentityProviders,
      authFlows: {
        // No username/password flows. The UI authenticates through the
        // hosted-UI authorization-code grant (SAML); USER_PASSWORD_AUTH
        // and USER_SRP_AUTH are unused and would re-expose the basic-auth path
        // the security bar prohibits. Refresh-token auth stays (always allowed).
        userPassword: false,
        userSrp: false,
      },
      oAuth: {
        flows: {
          authorizationCodeGrant: true,
          implicitCodeGrant: false,
        },
        scopes: [
          cognito.OAuthScope.EMAIL,
          cognito.OAuthScope.OPENID,
          cognito.OAuthScope.PROFILE,
        ],
        callbackUrls: [
          `https://${envConfig.domainName}/api/auth/callback/cognito`,
          // Local development (Keycloak provider name used locally)
          "http://localhost:3000/api/auth/callback/keycloak",
        ],
        logoutUrls: [
          `https://${envConfig.domainName}`,
          "http://localhost:3000",
        ],
      },
      accessTokenValidity: cdk.Duration.hours(1),
      idTokenValidity: cdk.Duration.hours(1),
      refreshTokenValidity: cdk.Duration.hours(10),
      preventUserExistenceErrors: true,
      enableTokenRevocation: true,
    });

    // The client must be created after the SAML provider it references.
    if (samlProvider) {
      userPoolClient.node.addDependency(samlProvider);
    }

    const resourceServer = userPool.addResourceServer("ApiResourceServer", {
      identifier: "fangorn-api",
      userPoolResourceServerName: "Fangorn API",
      scopes: [
        {
          scopeName: "read",
          scopeDescription: "Read access to Fangorn resources",
        },
        {
          scopeName: "write",
          scopeDescription: "Write access to Fangorn resources",
        },
        {
          scopeName: "admin",
          scopeDescription: "Admin access to Fangorn resources",
        },
      ],
    });

    // Machine client for server registration and automation (client credentials flow)
    // Note: Client secret must be retrieved manually via AWS CLI after deployment:
    //   aws cognito-idp describe-user-pool-client --user-pool-id <pool-id> --client-id <client-id>
    const machineClient = userPool.addClient("MachineClient", {
      userPoolClientName: resourceName(envConfig.name, "machine", "client"),
      generateSecret: true, // Machine clients need a secret
      supportedIdentityProviders: [], // No IdP, client credentials only
      authFlows: {
        custom: false,
        userPassword: false,
        userSrp: false,
      },
      oAuth: {
        flows: {
          clientCredentials: true,
          authorizationCodeGrant: false,
          implicitCodeGrant: false,
        },
        scopes: [
          cognito.OAuthScope.resourceServer(resourceServer, {
            scopeName: "admin",
            scopeDescription: "Admin access to Fangorn resources",
          }),
          cognito.OAuthScope.resourceServer(resourceServer, {
            scopeName: "read",
            scopeDescription: "Read access to Fangorn resources",
          }),
          cognito.OAuthScope.resourceServer(resourceServer, {
            scopeName: "write",
            scopeDescription: "Write access to Fangorn resources",
          }),
        ],
      },
      accessTokenValidity: cdk.Duration.hours(1),
      preventUserExistenceErrors: true,
      enableTokenRevocation: true,
    });

    // Test clients for CI integration tests — one per test identity.
    // Each client has distinct scopes so Warden assigns different roles.
    // Stored in a single Secrets Manager secret keyed by test user name.
    const testClients: { name: string; scopes: string[] }[] = [
      { name: "admin", scopes: ["admin", "read", "write"] },
      { name: "analyst", scopes: ["read", "write"] },
      { name: "test-user-ws1", scopes: ["read", "write"] },
      { name: "test-user-ws2", scopes: ["read", "write"] },
      { name: "test-role-viewer", scopes: ["read"] },
      { name: "test-role-editor", scopes: ["read", "write"] },
      { name: "test-new-user", scopes: ["read"] },
    ];

    const secretParts: string[] = ["{"];
    testClients.forEach((tc, index) => {
      const safeId = tc.name.replace(/-/g, "");
      const client = userPool.addClient(`TestClient-${safeId}`, {
        userPoolClientName: resourceName(envConfig.name, "test", tc.name),
        generateSecret: true,
        supportedIdentityProviders: [],
        authFlows: { custom: false, userPassword: false, userSrp: false },
        oAuth: {
          flows: { clientCredentials: true, authorizationCodeGrant: false, implicitCodeGrant: false },
          scopes: tc.scopes.map((s) =>
            cognito.OAuthScope.resourceServer(resourceServer, {
              scopeName: s,
              scopeDescription: `${s} access`,
            })
          ),
        },
        accessTokenValidity: cdk.Duration.hours(1),
        preventUserExistenceErrors: true,
        enableTokenRevocation: true,
      });

      const describeClient = new cr.AwsCustomResource(this, `FetchTestSecret-${safeId}`, {
        onCreate: {
          service: "CognitoIdentityServiceProvider",
          action: "describeUserPoolClient",
          parameters: { UserPoolId: userPool.userPoolId, ClientId: client.userPoolClientId },
          physicalResourceId: cr.PhysicalResourceId.of(`TestSecret-${safeId}`),
        },
        onUpdate: {
          service: "CognitoIdentityServiceProvider",
          action: "describeUserPoolClient",
          parameters: { UserPoolId: userPool.userPoolId, ClientId: client.userPoolClientId },
          physicalResourceId: cr.PhysicalResourceId.of(`TestSecret-${safeId}`),
        },
        policy: cr.AwsCustomResourcePolicy.fromSdkCalls({ resources: [userPool.userPoolArn] }),
      });
      describeClient.node.addDependency(client);

      const clientSecret = describeClient.getResponseField("UserPoolClient.ClientSecret");
      const comma = index > 0 ? "," : "";
      secretParts.push(
        `${comma}"${tc.name}_client_id":"`, client.userPoolClientId,
        `","${tc.name}_client_secret":"`, clientSecret, `"`
      );
    });
    secretParts.push("}");

    new secretsmanager.CfnSecret(this, "TestClientSecrets", {
      name: resourceName(envConfig.name, "test-client-secrets"),
      description: "Cognito test client credentials for CI integration tests",
      secretString: cdk.Fn.join("", secretParts),
    });

    // Fetch UI client secret (not available as a CloudFormation attribute)
    const describeUiClient = new cr.AwsCustomResource(this, "FetchUiClientSecret", {
      onCreate: {
        service: "CognitoIdentityServiceProvider",
        action: "describeUserPoolClient",
        parameters: {
          UserPoolId: userPool.userPoolId,
          ClientId: userPoolClient.userPoolClientId,
        },
        physicalResourceId: cr.PhysicalResourceId.of("UiClientSecret"),
      },
      onUpdate: {
        service: "CognitoIdentityServiceProvider",
        action: "describeUserPoolClient",
        parameters: {
          UserPoolId: userPool.userPoolId,
          ClientId: userPoolClient.userPoolClientId,
        },
        physicalResourceId: cr.PhysicalResourceId.of("UiClientSecret"),
      },
      policy: cr.AwsCustomResourcePolicy.fromSdkCalls({
        resources: [userPool.userPoolArn],
      }),
    });
    describeUiClient.node.addDependency(userPoolClient);

    const cognitoClientSecret = describeUiClient.getResponseField(
      "UserPoolClient.ClientSecret"
    );

    const describeMachineClient = new cr.AwsCustomResource(this, "FetchMachineClientSecret", {
      onCreate: {
        service: "CognitoIdentityServiceProvider",
        action: "describeUserPoolClient",
        parameters: {
          UserPoolId: userPool.userPoolId,
          ClientId: machineClient.userPoolClientId,
        },
        physicalResourceId: cr.PhysicalResourceId.of("MachineClientSecret"),
      },
      onUpdate: {
        service: "CognitoIdentityServiceProvider",
        action: "describeUserPoolClient",
        parameters: {
          UserPoolId: userPool.userPoolId,
          ClientId: machineClient.userPoolClientId,
        },
        physicalResourceId: cr.PhysicalResourceId.of("MachineClientSecret"),
      },
      policy: cr.AwsCustomResourcePolicy.fromSdkCalls({
        resources: [userPool.userPoolArn],
      }),
    });
    describeMachineClient.node.addDependency(machineClient);

    const cognitoMachineClientSecret = describeMachineClient.getResponseField(
      "UserPoolClient.ClientSecret"
    );

    // JWT secret auto-generated; client secrets fetched via custom resources.
    new secretsmanager.CfnSecret(this, "AuthSecrets", {
      name: resourceName(envConfig.name, "auth-secrets"),
      description: "Auth secrets for Fangorn (JWT signing key + Cognito client secrets)",
      generateSecretString: {
        secretStringTemplate: cdk.Fn.join("", [
          '{"cognito_client_secret":"',
          cognitoClientSecret,
          '","cognito_machine_client_secret":"',
          cognitoMachineClientSecret,
          '"}',
        ]),
        generateStringKey: "jwt_secret",
        excludePunctuation: true,
        passwordLength: 64,
      },
    });

    // Shared secret gating the UI's /api/auth/test-seed endpoint, which mints
    // admin sessions for E2E and integration tests. Generated once and kept
    // across deploys, so overlapping pipelines on one environment all present
    // the same value. Production never enables test seeding, so it gets none.
    if (!envConfig.isProduction) {
      new secretsmanager.CfnSecret(this, "TestSeedSecret", {
        name: resourceName(envConfig.name, "test-seed-secret"),
        description: "Shared secret for the UI test-seed endpoint (non-production only)",
        generateSecretString: {
          secretStringTemplate: "{}",
          generateStringKey: "test_seed_secret",
          excludePunctuation: true,
          passwordLength: 48,
        },
      });
    }

    new cdk.CfnOutput(this, "MachineClientId", {
      value: machineClient.userPoolClientId,
      description: "Machine client ID for automation (retrieve secret via AWS CLI)",
      exportName: `${envConfig.name}-machine-client-id`,
    });

    new ssm.StringParameter(this, "SsmMachineClientId", {
      parameterName: `/fangorn/${envConfig.name}/cognito/machine-client-id`,
      stringValue: machineClient.userPoolClientId,
      description: "Cognito Machine Client ID for automation",
    });


    // Auth provider type (allows helm-deploy to detect provider without stack-specific logic)
    new ssm.StringParameter(this, "AuthProvider", {
      parameterName: `/fangorn/${envConfig.name}/auth/provider`,
      stringValue: "cognito",
      description: "Authentication provider type",
    });

    cdk.Tags.of(this).add("Component", "auth");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    this.userPool = userPool;
    this.userPoolClient = userPoolClient;
    this.userPoolDomain = userPoolDomain;
    this.samlIdentityProvider = samlProvider;

    // Construct JWKS and issuer URLs for Warden integration. The cognito-idp
    // DNS suffix is partition-specific (amazonaws.com / amazonaws.com.cn /
    // c2s.ic.gov / …), so use the AWS::URLSuffix pseudo-param rather than a
    // hardcoded amazonaws.com — the issuer must match Cognito's real issuer in
    // the deployment's partition or Warden's JWT validation rejects every token.
    this.issuerUrl = `https://cognito-idp.${envConfig.region}.${cdk.Aws.URL_SUFFIX}/${userPool.userPoolId}`;
    this.jwksUrl = `${this.issuerUrl}/.well-known/jwks.json`;

    new cdk.CfnOutput(this, "UserPoolId", {
      value: userPool.userPoolId,
      description: "Cognito User Pool ID",
      exportName: `${envConfig.name}-user-pool-id`,
    });

    new cdk.CfnOutput(this, "UserPoolClientId", {
      value: userPoolClient.userPoolClientId,
      description: "Cognito User Pool Client ID",
      exportName: `${envConfig.name}-user-pool-client-id`,
    });

    new cdk.CfnOutput(this, "UserPoolDomainUrl", {
      value: userPoolDomain.baseUrl(),
      description: "Cognito User Pool Domain URL",
      exportName: `${envConfig.name}-user-pool-domain`,
    });

    new cdk.CfnOutput(this, "JwksUrl", {
      value: this.jwksUrl,
      description: "JWKS URL for Warden JWT validation",
      exportName: `${envConfig.name}-jwks-url`,
    });

    new cdk.CfnOutput(this, "IssuerUrl", {
      value: this.issuerUrl,
      description: "Token issuer URL for Warden JWT validation",
      exportName: `${envConfig.name}-issuer-url`,
    });

    if (saml) {
      new cdk.CfnOutput(this, "SamlCallbackUrl", {
        value: `${userPoolDomain.baseUrl()}/saml2/idpresponse`,
        description: "SAML ACS URL to configure in the identity provider",
        exportName: `${envConfig.name}-saml-callback-url`,
      });

      new cdk.CfnOutput(this, "SamlEntityId", {
        value: `urn:amazon:cognito:sp:${userPool.userPoolId}`,
        description: "SAML Entity ID (SP) to configure in the identity provider",
        exportName: `${envConfig.name}-saml-entity-id`,
      });
    }

    // SSM Parameters for ExternalSecrets consumption
    new ssm.StringParameter(this, "SsmCognitoUserPoolId", {
      parameterName: SSM_PATHS.cognitoUserPoolId(envConfig.name),
      stringValue: userPool.userPoolId,
      description: "Cognito User Pool ID",
    });

    new ssm.StringParameter(this, "SsmCognitoClientId", {
      parameterName: SSM_PATHS.cognitoClientId(envConfig.name),
      stringValue: userPoolClient.userPoolClientId,
      description: "Cognito User Pool Client ID",
    });

    new ssm.StringParameter(this, "SsmCognitoDomain", {
      parameterName: SSM_PATHS.cognitoDomain(envConfig.name),
      stringValue: userPoolDomain.baseUrl(),
      description: "Cognito User Pool Domain URL",
    });

    new ssm.StringParameter(this, "SsmCognitoIssuerUrl", {
      parameterName: SSM_PATHS.cognitoIssuerUrl(envConfig.name),
      stringValue: this.issuerUrl,
      description: "Cognito Token Issuer URL",
    });

    new ssm.StringParameter(this, "SsmCognitoRegion", {
      parameterName: SSM_PATHS.cognitoRegion(envConfig.name),
      stringValue: envConfig.region,
      description: "Cognito Region",
    });
  }
}

/**
 * Construct ID for the SAML provider, derived from its provider name so the
 * logical ID stays fixed for a given name: `CorpSAML` maps to `CorpSaml`, the
 * ID such a provider was first deployed with, and the default `SAML` to `Saml`.
 * A changed logical ID would make CloudFormation create a second provider with
 * the same name, which Cognito rejects.
 */
export function samlConstructId(providerName: string): string {
  return providerName.replace(/SAML$/, "Saml");
}
