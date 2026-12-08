#!/usr/bin/env node
/**
 * CDK application entry point for Fangorn AWS infrastructure.
 *
 * Reads its inputs entirely from CDK context (`-c key=value`) and turns them
 * into stacks. For an environment with a `config/deployments/<env>.yaml`, those
 * `-c` flags are generated from that one file: `_deploy-common.sh` runs
 * `values-generator.ts --cdk-context` (which calls `renderCdkContext`) and
 * passes the result as `CDK_EXTRA_ARGS`. Every context key this file reads has a
 * matching emitter there — that is the whole config surface.
 *
 * Usage (normally invoked by the deploy scripts, not by hand):
 *   npx cdk deploy --all -c environment=<env> -c account=<n> -c region=<r> [...]
 */

import * as cdk from "aws-cdk-lib";

import {
  AuthProvider,
  getEnvironmentConfig,
  getEnvironmentTier,
  parseBooleanContext,
} from "../lib/config/environments";
import { parseIdList, parseIntOrUndefined } from "../lib/config/context-parsing";
import { IamConventions } from "../lib/aspects/iam-conventions";
import { NetworkStack } from "../lib/stacks/network-stack";
import { DatabaseStack } from "../lib/stacks/database-stack";
import { CacheStack } from "../lib/stacks/cache-stack";
import { StorageStack } from "../lib/stacks/storage-stack";
import { AuthStack } from "../lib/stacks/auth-stack";
import { EcrStack } from "../lib/stacks/ecr-stack";
import { EksStack } from "../lib/stacks/eks-stack";
import { IngressStack } from "../lib/stacks/ingress-stack";
import { ObservabilityStack } from "../lib/stacks/observability-stack";
import { KeycloakStack } from "../lib/stacks/keycloak-stack";

interface EnvironmentContext {
  account: string;
  region: string;
  domainName: string;
  hostedZoneId: string;
  samlMetadataUrl?: string;
  samlProviderName?: string;
}

const app = new cdk.App();

// Get environment name and load config from context
const envName = app.node.tryGetContext("environment") || "dev";
const envContext: EnvironmentContext | undefined = app.node.tryGetContext(envName);

// Support both context object and CLI overrides
const account =
  app.node.tryGetContext("account") ||
  envContext?.account ||
  process.env.CDK_DEFAULT_ACCOUNT;
const region =
  app.node.tryGetContext("region") ||
  envContext?.region ||
  process.env.CDK_DEFAULT_REGION;
const domainName =
  app.node.tryGetContext("domainName") ||
  envContext?.domainName ||
  "fangorn.example.com";
const hostedZoneId =
  app.node.tryGetContext("hostedZoneId") || envContext?.hostedZoneId;

// SAML federation with an external identity provider.
// Enabled when the environment context supplies a samlMetadataUrl, or with
// -c saml=true; -c saml=false turns it off. An environment with neither has no
// SAML provider. The metadata URL is required once SAML is on.
const samlExplicit = app.node.tryGetContext("saml");
const samlMetadataUrl: string | undefined =
  app.node.tryGetContext("samlMetadataUrl") || envContext?.samlMetadataUrl;
const samlProviderName: string | undefined =
  app.node.tryGetContext("samlProviderName") || envContext?.samlProviderName;
const samlEnabled =
  samlExplicit === "true" ||
  samlExplicit === true ||
  (!!samlMetadataUrl && samlExplicit !== "false" && samlExplicit !== false);
if (samlEnabled && !samlMetadataUrl) {
  throw new Error("SAML is enabled but no samlMetadataUrl was given (-c samlMetadataUrl=…)");
}

// Deploy-time IAM/synthesis constraints for restricted accounts, supplied as
// CDK context by the generator from config/deployments/<env>.yaml. All optional;
// an environment that passes none deploys exactly as before — the default
// synthesizer, no IAM name prefix, no permissions boundary.
//   synthesizer: "cli-credentials" deploys with the caller's own credentials
//     instead of assuming the bootstrap execution roles (which a restricted
//     account may not have). Any other value (or unset) keeps the default.
//   iamNamePrefix / iamPermissionsBoundaryArn drive an aspect (below) that
//     prefixes every IAM resource name and attaches a boundary to every role.
const synthesizerMode = app.node.tryGetContext("synthesizer");
const iamNamePrefix = app.node.tryGetContext("iamNamePrefix");
const iamPermissionsBoundaryArn = app.node.tryGetContext(
  "iamPermissionsBoundaryArn"
);

// CI role ARN for EKS access — only passed from CI/CD pipelines
const ciRoleArn = app.node.tryGetContext("ciRoleArn");

// Optional override for IAM database auth. Defaults on for review/integ; set
// -c dbIamAuth=false (or "true") to override the tier-derived default. Choose
// it when an environment is CREATED: turning it off on an environment already
// on IAM auth is not a rollback (see packages/infrastructure/AGENTS.md).
// Parsed through the shared parseBooleanContext (same tri-state coercion every
// on/off toggle uses): unset → undefined (tier default applies), only "true"/
// true → on, anything else → off.
const dbIamAuthOverride = parseBooleanContext(app.node.tryGetContext("dbIamAuth"));

// Data-service topology, supplied as CDK context by the generator from
// config/deployments/<env>.yaml. Every value is optional — an environment that
// passes none gets the managed-AWS defaults (Aurora Serverless v2 + RDS Proxy,
// ElastiCache Serverless) that reproduce how Fangorn ships today. The
// deployment config layer already validated these against CAPABILITIES, so a
// value that reaches here is one the stacks support.
const dataServices = {
  databaseMode: app.node.tryGetContext("databaseMode"),
  dbProxyEnabled: parseBooleanContext(app.node.tryGetContext("dbProxyEnabled")),
  dbInstanceClass: app.node.tryGetContext("dbInstanceClass"),
  dbMinCapacity: parseIntOrUndefined(app.node.tryGetContext("dbMinCapacity")),
  dbMaxCapacity: parseIntOrUndefined(app.node.tryGetContext("dbMaxCapacity")),
  cacheMode: app.node.tryGetContext("cacheMode"),
  cacheNodeType: app.node.tryGetContext("cacheNodeType"),
  cacheNodeCount: parseIntOrUndefined(app.node.tryGetContext("cacheNodeCount")),
  bedrockRegionScope: app.node.tryGetContext("bedrockRegionScope"),
};

// Network + edge topology, same origin as dataServices. A comma-separated
// subnet-id string from `-c` becomes an array; an already-array cdk.json value
// passes through.
const networkOverrides = {
  networkMode: app.node.tryGetContext("networkMode"),
  vpcId: app.node.tryGetContext("vpcId"),
  privateSubnetIds: parseIdList(app.node.tryGetContext("privateSubnetIds")),
  publicSubnetIds: parseIdList(app.node.tryGetContext("publicSubnetIds")),
  vpcCidr: app.node.tryGetContext("vpcCidr"),
  azCount: parseIntOrUndefined(app.node.tryGetContext("azCount")),
  natGateways: parseIntOrUndefined(app.node.tryGetContext("natGateways")),
  createVpcEndpoints: parseBooleanContext(
    app.node.tryGetContext("createVpcEndpoints")
  ),
  publicApiEndpoint: parseBooleanContext(
    app.node.tryGetContext("publicApiEndpoint")
  ),
  // Edge. One declared intent; getEnvironmentConfig derives the rest and rejects
  // an incoherent combination at synth. `domainName`/`hostedZoneId` are passed
  // positionally below because stacks unrelated to TLS also read the hostname.
  edge: {
    tls: app.node.tryGetContext("edgeTls"),
    certificateArn: app.node.tryGetContext("edgeCertificateArn"),
    tlsSecretName: app.node.tryGetContext("edgeTlsSecretName"),
    tlsPolicy: app.node.tryGetContext("edgeTlsPolicy"),
    scheme: app.node.tryGetContext("edgeScheme"),
    privateIps: parseIdList(app.node.tryGetContext("edgePrivateIps")),
    sourceRanges: parseIdList(app.node.tryGetContext("edgeSourceRanges")),
  },
};

// Identity, same origin as the two groups above (the deployment config
// `identity.provider`). Unset falls back inside getEnvironmentConfig, so the
// cognito default is stated once in the shared DEFAULTS object rather than here.
const identityOverrides = {
  authProvider: app.node.tryGetContext("authProvider") as AuthProvider | undefined,
  // parseIdList, not an inline split: it returns undefined for blank input, so
  // `-c clusterAdminRoles=` keeps the ["Admin"] default. An inline split yields
  // [], which `?? ["Admin"]` treats as SET — synthesising a cluster with zero
  // admin access entries, the exact lockout this option exists to prevent.
  clusterAdminRoles: parseIdList(app.node.tryGetContext("clusterAdminRoles")),
};

if (!account) {
  throw new Error(
    "AWS account must be provided via -c account=XXXX or CDK_DEFAULT_ACCOUNT"
  );
}

// No default region — fail here rather than synthesize every resource against
// a region nobody chose (the partition derives from it downstream).
if (!region) {
  throw new Error(
    "AWS region must be provided via -c region=XXXX or CDK_DEFAULT_REGION (no default region)"
  );
}

// The declared tier (`tier:` in the deployment config); unset derives it from
// the environment name.
const declaredTier = app.node.tryGetContext("tier") as string | undefined;

// hostedZoneId is required for integ/prod (ingress + ACM cert).
// Dev/review environments can deploy without it (empty string → ingress stack skipped).
const tier = getEnvironmentTier(envName, declaredTier);
if ((tier === "integ" || tier === "prod") && !hostedZoneId) {
  throw new Error(
    `hostedZoneId is required for ${tier} environments. Provide via -c hostedZoneId=XXXX or cdk.json context.`
  );
}

const envConfig = getEnvironmentConfig(
  envName,
  account,
  region,
  domainName,
  hostedZoneId || "",
  ciRoleArn || undefined,
  dbIamAuthOverride,
  dataServices,
  networkOverrides,
  identityOverrides,
  declaredTier
);

const env = { account, region };
const stackPrefix = `${envName}-Fangorn`;

// Stack synthesizer. `cli-credentials` deploys with the caller's own
// credentials rather than assuming the bootstrap-provisioned execution roles —
// the portable choice for an account that is not bootstrapped the standard way.
// A single instance is shared across every stack (CDK permits this). Anything
// else keeps CDK's DefaultStackSynthesizer, so existing environments are
// untouched.
const synthesizer =
  synthesizerMode === "cli-credentials"
    ? new cdk.CliCredentialsStackSynthesizer()
    : undefined;

// Common props every stack receives. Spreading this keeps the synthesizer (and
// env) wired identically everywhere without repeating it on each stack.
const baseProps = { env, synthesizer };

// Network stack (VPC, subnets, VPC endpoints)
const networkStack = new NetworkStack(app, `${stackPrefix}-Network`, {
  ...baseProps,
  envConfig,
  description: "Fangorn VPC and networking infrastructure",
});

// Database stack (RDS PostgreSQL)
const databaseStack = new DatabaseStack(app, `${stackPrefix}-Database`, {
  ...baseProps,
  envConfig,
  vpc: networkStack.vpc,
  description: "Fangorn RDS PostgreSQL database",
});
databaseStack.addDependency(networkStack);

// Cache stack (ElastiCache Serverless Valkey)
const cacheStack = new CacheStack(app, `${stackPrefix}-Cache`, {
  ...baseProps,
  envConfig,
  vpc: networkStack.vpc,
  placement: networkStack.placement,
  description: "Fangorn ElastiCache Serverless (Valkey)",
});
cacheStack.addDependency(networkStack);

// Storage stack (S3 buckets)
const storageStack = new StorageStack(app, `${stackPrefix}-Storage`, {
  ...baseProps,
  envConfig,
  description: "Fangorn S3 storage buckets",
});

// Auth stack — one stack id (`-Auth`), two possible providers. Cognito builds
// the user pool (with optional SAML federation); keycloak publishes the
// connection parameters for an externally-run Keycloak instead, so a region
// without Cognito never provisions a pool it cannot use.
let authStack: AuthStack | undefined;
if (envConfig.authProvider === "cognito") {
  authStack = new AuthStack(app, `${stackPrefix}-Auth`, {
    ...baseProps,
    envConfig,
    saml:
      samlEnabled && samlMetadataUrl
        ? { metadataUrl: samlMetadataUrl, providerName: samlProviderName }
        : undefined,
    description: "Fangorn Cognito authentication",
  });
} else {
  new KeycloakStack(app, `${stackPrefix}-Auth`, {
    ...baseProps,
    envConfig,
    keycloakUrl: app.node.tryGetContext("keycloakUrl") || "",
    keycloakRealm: app.node.tryGetContext("keycloakRealm") || "fangorn",
    keycloakClientId: app.node.tryGetContext("keycloakClientId") || "fangorn-ui",
    keycloakClientSecret: app.node.tryGetContext("keycloakClientSecret") || "",
    description: "Fangorn Keycloak authentication parameters",
  });
}

// ECR stack (container registries)
const _ecrStack = new EcrStack(app, `${stackPrefix}-ECR`, {
  ...baseProps,
  envConfig,
  description: "Fangorn ECR container registries",
});

// EKS stack (cluster with Auto Mode, L1 constructs only)
const eksStack = new EksStack(app, `${stackPrefix}-EKS`, {
  ...baseProps,
  envConfig,
  vpc: networkStack.vpc,
  dbSecurityGroup: databaseStack.securityGroup,
  dbCluster: databaseStack.cluster,
  dbProxy: databaseStack.proxy,
  dataBucket: storageStack.dataBucket,
  tokenEncryptionKey: storageStack.tokenEncryptionKey,
  userPool: authStack?.userPool,
  description: "Fangorn EKS cluster with Auto Mode (L1 constructs)",
});
eksStack.addDependency(networkStack);
eksStack.addDependency(databaseStack);
eksStack.addDependency(storageStack);
if (authStack) {
  eksStack.addDependency(authStack);
}

// Ingress stack (Elastic IPs, the edge contract, and an ACM certificate when the
// load balancer terminates). Created whenever the edge terminates TLS anywhere;
// skipped only for `edge.tls: none`, where the platform is served over plain HTTP
// on the load balancer's own address (local, review). Do NOT gate this on a
// hostname or a hosted zone: an environment can terminate TLS with a certificate
// it brought and no DNS of its own.
if (envConfig.edge.termination !== "none") {
  const ingressStack = new IngressStack(app, `${stackPrefix}-Ingress`, {
    ...baseProps,
    envConfig,
    placement: networkStack.placement,
    description: "Fangorn static addresses and TLS certificate for gateway NLB",
  });
  ingressStack.addDependency(networkStack);
}

// Observability stack (CloudWatch log groups, SNS alerts)
const _observabilityStack = new ObservabilityStack(
  app,
  `${stackPrefix}-Observability`,
  {
    ...baseProps,
    envConfig,
    description: "Fangorn observability (CloudWatch, SNS alerts)",
  }
);

// IAM-conventions aspect. Applied only when the environment asks for a name
// prefix and/or a permissions boundary; both are account policy for restricted
// deployments, not application logic. An environment that sets neither adds no
// aspect at all, so it synthesizes byte-for-byte as before.
if (iamNamePrefix || iamPermissionsBoundaryArn) {
  cdk.Aspects.of(app).add(
    new IamConventions({
      namePrefix: iamNamePrefix || undefined,
      permissionsBoundaryArn: iamPermissionsBoundaryArn || undefined,
    })
  );
}

app.synth();
