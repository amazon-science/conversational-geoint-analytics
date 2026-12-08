/**
 * Keycloak auth stack for Fangorn AWS infrastructure.
 *
 * Creates SSM parameters and a Secrets Manager secret for Keycloak-backed
 * environments where Cognito is not used. Enables helm-deploy-fangorn.sh
 * to discover auth config the same way it does for Cognito environments.
 */

import * as cdk from "aws-cdk-lib";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { NagSuppressions } from "cdk-nag";
import { Construct } from "constructs";
import { resourceName, getStandardTags } from "../config/constants";
import { EnvironmentConfig } from "../config/environments";

export interface KeycloakStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
  readonly keycloakUrl: string;
  readonly keycloakRealm: string;
  readonly keycloakClientId: string;
  readonly keycloakClientSecret: string;
}

export class KeycloakStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: KeycloakStackProps) {
    super(scope, id, props);

    const { envConfig } = props;

    new ssm.StringParameter(this, "AuthProvider", {
      parameterName: `/fangorn/${envConfig.name}/auth/provider`,
      stringValue: "keycloak",
      description: "Authentication provider type",
    });

    new ssm.StringParameter(this, "KeycloakUrl", {
      parameterName: `/fangorn/${envConfig.name}/keycloak/url`,
      stringValue: props.keycloakUrl,
      description: "Keycloak server URL",
    });

    new ssm.StringParameter(this, "KeycloakRealm", {
      parameterName: `/fangorn/${envConfig.name}/keycloak/realm`,
      stringValue: props.keycloakRealm,
      description: "Keycloak realm name",
    });

    new ssm.StringParameter(this, "KeycloakClientId", {
      parameterName: `/fangorn/${envConfig.name}/keycloak/client-id`,
      stringValue: props.keycloakClientId,
      description: "Keycloak client ID",
    });

    const secret = new secretsmanager.Secret(this, "KeycloakClientSecret", {
      secretName: resourceName(envConfig.name, "keycloak-client-secret"),
      description: "Keycloak client secret for Fangorn UI",
      secretStringValue: cdk.SecretValue.unsafePlainText(props.keycloakClientSecret),
    });

    NagSuppressions.addResourceSuppressions(secret, [
      {
        id: "AwsSolutions-SMG4",
        reason: "Keycloak client secret is managed externally; rotation is handled by the Keycloak admin.",
      },
    ]);

    cdk.Tags.of(this).add("Component", "auth");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });
  }
}
