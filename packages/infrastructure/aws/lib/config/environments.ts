/**
 * Environment configuration for Fangorn AWS infrastructure.
 *
 * Each environment defines the AWS account, region, and environment-specific
 * settings used across all stacks.
 *
 * Environment tiers:
 *   dev-*  : Personal development (single AZ, small DB, DESTROY removal)
 *   integ  : Integration testing (multi-AZ, medium DB, SNAPSHOT removal, auto-deploy)
 *   prod   : Production (multi-AZ, large DB, RETAIN removal, manual deploy)
 */

import {
  DEFAULTS,
  defaultDbIamAuth,
  ENVIRONMENT_TIERS,
  type EnvironmentTier,
} from "./deployment-config";
import type {
  BedrockRegionScope,
  CacheMode,
  DatabaseMode,
  NetworkMode,
} from "./deployment-config";
import { resolveEdge } from "./edge";
import type { EdgeInput, EdgeShape } from "./edge";

export type { EnvironmentTier };

export type AuthProvider = "cognito" | "keycloak";

/**
 * Data-service topology overrides, resolved from the deployment config and passed to
 * {@link getEnvironmentConfig} as CDK context.
 *
 * Every field is optional: an environment that specifies nothing gets the
 * managed-AWS defaults that reproduce how Fangorn ships today (Aurora
 * Serverless v2 behind an RDS Proxy, ElastiCache Serverless).
 */
export interface DataServiceOverrides {
  readonly databaseMode?: DatabaseMode;
  readonly dbProxyEnabled?: boolean;
  /** Provisioned-Aurora instance class (ignored for serverless). */
  readonly dbInstanceClass?: string;
  /** Serverless v2 capacity floor/ceiling (ignored for provisioned). */
  readonly dbMinCapacity?: number;
  readonly dbMaxCapacity?: number;
  readonly cacheMode?: CacheMode;
  /** Node-based ElastiCache node type + count (ignored for serverless). */
  readonly cacheNodeType?: string;
  readonly cacheNodeCount?: number;
  /** Bedrock IAM grant scope: all regions (default) or this env's region only. */
  readonly bedrockRegionScope?: BedrockRegionScope;
}

/**
 * Network + edge topology overrides, resolved from the deployment config.
 *
 * Same pattern as {@link DataServiceOverrides}: all optional, defaults
 * reproduce today's behavior (this stack creates its own VPC with endpoints,
 * and an ACM-issued certificate).
 */
export interface NetworkOverrides {
  readonly networkMode?: NetworkMode;
  /** Imported VPC id (required when networkMode is import). */
  readonly vpcId?: string;
  /** Imported private subnet ids (required when networkMode is import). */
  readonly privateSubnetIds?: readonly string[];
  /** Imported public subnet ids (required when networkMode is import). */
  readonly publicSubnetIds?: readonly string[];
  /** Created-VPC CIDR (ignored when importing). */
  readonly vpcCidr?: string;
  /** Created-VPC AZ count (ignored when importing). */
  readonly azCount?: number;
  /** NAT gateway count override, or undefined for the tier default. */
  readonly natGateways?: number;
  /** Whether to create the interface + gateway VPC endpoints. */
  readonly createVpcEndpoints?: boolean;
  /**
   * Expose the EKS Kubernetes API endpoint publicly. Omit to derive: private
   * whenever the VPC is imported (a constrained/locked-down posture where the
   * operator does not want a public control-plane endpoint), public otherwise
   * for a created-VPC dev/integ convenience.
   */
  readonly publicApiEndpoint?: boolean;
  /**
   * Edge declaration — where TLS terminates, the certificate, and where the load
   * balancer sits (`scheme`/`privateIps`). `hostname` and `hostedZoneId` are
   * omitted because they arrive as positional arguments to
   * {@link getEnvironmentConfig} — several stacks unrelated to TLS (Cognito
   * callback URLs, S3 CORS) read the hostname, so it predates and outlives this
   * block.
   */
  readonly edge?: Omit<EdgeInput, "hostname" | "hostedZoneId">;
}

/**
 * Identity overrides, resolved from the deployment config (`identity.provider`).
 *
 * The Keycloak connection details (url/realm/client) are read from CDK context
 * directly by the app entrypoint and handed to the Keycloak stack, so only the
 * provider choice belongs here.
 */
export interface IdentityOverrides {
  readonly authProvider?: AuthProvider;
  /**
   * IAM role names (or full ARNs) granted cluster-admin on EKS, for human
   * operators. Defaults to ["Admin"], a common console-admin role name.
   *
   * Configurable because the admin principal is not called `Admin` everywhere:
   * an EC2 builder assumes something like `Admin_EC2`, and with
   * the name hardcoded that host cannot reach the cluster it just deployed
   * (kubectl: "the server has asked for the client to provide credentials").
   * A bare name is expanded to an ARN in the deploying account.
   */
  readonly clusterAdminRoles?: readonly string[];
}

export interface EnvironmentConfig {
  readonly name: string;
  readonly tier: EnvironmentTier;
  readonly account: string;
  readonly region: string;
  readonly domainName: string;
  /** Route 53 hosted zone ID (empty string when not available, e.g. review envs) */
  readonly hostedZoneId: string;
  /** IAM role ARN for CI/CD pipeline access (kubectl/helm) */
  readonly ciRoleArn?: string;
  /** IAM role names/ARNs granted EKS cluster-admin for human operators */
  readonly clusterAdminRoles: readonly string[];
  readonly isProduction: boolean;
  /** Database allocated storage in GB */
  readonly dbAllocatedStorage: number;
  readonly dbMultiAz: boolean;
  /** Number of NAT gateways (1 for dev/integ, 3 for prod HA) */
  readonly natGateways: number;
  /** Database backup retention in days */
  readonly dbBackupRetentionDays: number;
  readonly bedrockModels: string[];
  /** CloudWatch log retention in days */
  readonly logRetentionDays: number;
  /**
   * Authenticate platform services to Aurora via IAM database auth (to the
   * RDS Proxy) instead of static passwords. On for review/integ, off for
   * dev/prod. Switches the proxy to end-to-end IAM and grants rds-db:connect
   * to the platform role. Overridable via cdk.json context when an environment
   * is created; switching an IAM-auth environment back off is one-way-blocked
   * (see packages/infrastructure/AGENTS.md).
   */
  readonly dbIamAuth: boolean;

  // --- Data-service topology (from the deployment config; defaults reproduce today) ---

  /** Database topology: Aurora Serverless v2 (default) or provisioned Aurora. */
  readonly databaseMode: DatabaseMode;
  /**
   * Whether the RDS Proxy is created. Default true. When false, the proxy and
   * its per-service secrets are skipped and services connect to the cluster
   * endpoint directly — with TLS enforced at the engine instead.
   */
  readonly dbProxyEnabled: boolean;
  /** Provisioned-Aurora instance class (used only when databaseMode is provisioned). */
  readonly dbProvisionedInstanceClass: string;
  /** Serverless v2 capacity floor (ACU) — resolved: override or tier default. */
  readonly dbMinCapacity: number;
  /** Serverless v2 capacity ceiling (ACU) — resolved: override or tier default. */
  readonly dbMaxCapacity: number;
  /** Cache topology: ElastiCache Serverless (default) or a node-based group. */
  readonly cacheMode: CacheMode;
  /** Node-based ElastiCache node type (used only when cacheMode is node-based). */
  readonly cacheNodeType: string;
  /** Node-based ElastiCache replica count (used only when cacheMode is node-based). */
  readonly cacheNodeCount: number;
  /**
   * Bedrock IAM grant scope. `all-regions` grants `bedrock:*` across every
   * region (supports cross-region inference profiles — today's default);
   * `single-region` scopes the grant to this environment's region only, for a
   * locked-down deployment that must not reach Bedrock elsewhere.
   */
  readonly bedrockRegionScope: BedrockRegionScope;

  // --- Network + edge topology (from the deployment config; defaults reproduce today) ---

  /** VPC source: create a new one (default) or import an existing one. */
  readonly networkMode: NetworkMode;
  /** Imported VPC id (empty unless networkMode is import). */
  readonly vpcId: string;
  /** Imported private subnet ids (empty unless networkMode is import). */
  readonly privateSubnetIds: readonly string[];
  /** Imported public subnet ids (empty unless networkMode is import). */
  readonly publicSubnetIds: readonly string[];
  /** Created-VPC CIDR. */
  readonly vpcCidr: string;
  /** Created-VPC availability-zone count. */
  readonly azCount: number;
  /** Whether to create the interface + gateway VPC endpoints. */
  readonly createVpcEndpoints: boolean;
  /** Whether the EKS Kubernetes API endpoint is publicly reachable. */
  readonly publicApiEndpoint: boolean;
  /**
   * The resolved edge — where TLS terminates, on which port, which certificate
   * is presented, and where the load balancer sits (`scheme`/`privateIps`).
   * Derived once (see `edge.ts`) and read as a whole by the ingress stack, the
   * resolved network placement, the app entrypoint's ingress gate, and the SSM
   * parameter the gateway deploy consumes.
   */
  readonly edge: EdgeShape;

  // --- Identity (from the deployment config; default reproduces today) ---

  /** Authentication provider (cognito or keycloak). Defaults to cognito. */
  readonly authProvider: AuthProvider;
}

/**
 * An environment's tier: the declared one (`tier:` in its deployment config,
 * the `tier` CDK context) when set, else derived from the name — `prod` and
 * `integ` are their own tiers, anything else is dev.
 *
 * @throws Error if the declared tier is not one of {@link ENVIRONMENT_TIERS}.
 */
export function getEnvironmentTier(envName: string, declared?: string): EnvironmentTier {
  if (declared !== undefined && declared !== "") {
    if (!(ENVIRONMENT_TIERS as readonly string[]).includes(declared)) {
      throw new Error(
        `tier "${declared}" is not a known tier (${ENVIRONMENT_TIERS.join(", ")})`
      );
    }
    return declared as EnvironmentTier;
  }
  if (envName === "prod") return "prod";
  if (envName === "integ") return "integ";
  return "dev";
}

/**
 * Parse a tri-state boolean CDK context value: `true`/`false`/unset.
 *
 * The single coercion behind every on/off deployment toggle (IAM auth, RDS
 * Proxy, VPC endpoints, public API endpoint, …). CDK context booleans arrive as
 * the **strings** `"true"`/`"false"` from `-c` (both truthy), or as real
 * booleans from cdk.json. Only `"true"`/`true` count as on — anything
 * unrecognised must not silently enable a flag — and `undefined` (context
 * unset) must stay `undefined` so a tier-derived default still applies rather
 * than being coerced to `false`. That last point is what makes it a correct
 * kill-switch parser: `-c dbIamAuth=false` disables rather than reading as the
 * truthy string `"false"`.
 */
export function parseBooleanContext(ctx: unknown): boolean | undefined {
  if (ctx === undefined) return undefined;
  return ctx === "true" || ctx === true;
}

const TIER_DEFAULTS: Record<EnvironmentTier, {
  dbAllocatedStorage: number;
  dbMultiAz: boolean;
  natGateways: number;
  dbBackupRetentionDays: number;
  logRetentionDays: number;
  // Aurora Serverless v2 capacity bounds (ACU). Inert when the cluster is
  // provisioned. Kept here — with the other tier-derived sizing — so the stack
  // reads a resolved value instead of recomputing magic numbers inline.
  dbMinCapacity: number;
  dbMaxCapacity: number;
}> = {
  dev: {
    dbAllocatedStorage: 20,
    dbMultiAz: false,
    natGateways: 1,
    dbBackupRetentionDays: 7,
    logRetentionDays: 7,
    dbMinCapacity: 1,
    dbMaxCapacity: 8,
  },
  integ: {
    dbAllocatedStorage: 50,
    dbMultiAz: true,
    natGateways: 1,
    dbBackupRetentionDays: 14,
    logRetentionDays: 30,
    dbMinCapacity: 2,
    dbMaxCapacity: 8,
  },
  prod: {
    dbAllocatedStorage: 100,
    dbMultiAz: true,
    natGateways: 3,
    dbBackupRetentionDays: 30,
    logRetentionDays: 365,
    dbMinCapacity: 4,
    dbMaxCapacity: 24,
  },
};

/** Resolve an environment's config: CDK-context overrides over tier defaults. */
export function getEnvironmentConfig(
  envName: string,
  account: string,
  region: string,
  domainName: string,
  hostedZoneId: string,
  ciRoleArn?: string,
  dbIamAuthOverride?: boolean,
  dataServices: DataServiceOverrides = {},
  network: NetworkOverrides = {},
  identity: IdentityOverrides = {},
  declaredTier?: string
): EnvironmentConfig {
  const tier = getEnvironmentTier(envName, declaredTier);
  const defaults = TIER_DEFAULTS[tier];

  // IAM database auth: the tier rule lives in deployment-config.ts so the env
  // contract (offline preflight) derives the same answer. An explicit context
  // value overrides it (not a rollback for an environment already on IAM).
  const dbIamAuth = dbIamAuthOverride ?? defaultDbIamAuth(envName, tier);

  // Serverless v2 capacity: a deployment-config override wins, else the tier
  // default. Review environments run integ-scale connection pools, so they take
  // integ's floor rather than dev's — the same exception dbIamAuth makes above.
  const capacityDefaults =
    envName.startsWith("review") ? TIER_DEFAULTS.integ : defaults;
  const dbMinCapacity = dataServices.dbMinCapacity ?? capacityDefaults.dbMinCapacity;
  const dbMaxCapacity = dataServices.dbMaxCapacity ?? capacityDefaults.dbMaxCapacity;

  return {
    name: envName,
    tier,
    account,
    region,
    domainName,
    hostedZoneId,
    ciRoleArn,
    // Default to `Admin`, preserving today's behavior.
    clusterAdminRoles: identity.clusterAdminRoles ?? ["Admin"],
    isProduction: tier === "prod",
    dbAllocatedStorage: defaults.dbAllocatedStorage,
    dbMultiAz: defaults.dbMultiAz,
    // A network override wins over the tier default so the deployment config can pin the
    // NAT count; otherwise keep the tier-derived value (1 dev/integ, 3 prod).
    natGateways: network.natGateways ?? defaults.natGateways,
    dbBackupRetentionDays: defaults.dbBackupRetentionDays,
    logRetentionDays: defaults.logRetentionDays,
    bedrockModels: [
      "anthropic.claude-3-5-sonnet-20241022-v2:0",
      "anthropic.claude-3-5-haiku-20241022-v1:0",
    ],
    dbIamAuth,
    // Data-service topology. Defaults come from the shared DEFAULTS object in
    // deployment-config.ts (the single source both config paths use), so an
    // environment that overrides nothing reproduces today's shipped infra.
    databaseMode: dataServices.databaseMode ?? DEFAULTS.databaseMode,
    dbProxyEnabled: dataServices.dbProxyEnabled ?? DEFAULTS.dbProxyEnabled,
    dbProvisionedInstanceClass:
      dataServices.dbInstanceClass ?? DEFAULTS.provisionedInstanceClass,
    dbMinCapacity,
    dbMaxCapacity,
    cacheMode: dataServices.cacheMode ?? DEFAULTS.cacheMode,
    cacheNodeType: dataServices.cacheNodeType ?? DEFAULTS.cacheNodeType,
    cacheNodeCount: dataServices.cacheNodeCount ?? DEFAULTS.cacheNodeCount,
    bedrockRegionScope:
      dataServices.bedrockRegionScope ?? DEFAULTS.bedrockRegionScope,
    networkMode: network.networkMode ?? DEFAULTS.networkMode,
    vpcId: network.vpcId ?? "",
    privateSubnetIds: network.privateSubnetIds ?? [],
    publicSubnetIds: network.publicSubnetIds ?? [],
    vpcCidr: network.vpcCidr ?? DEFAULTS.vpcCidr,
    azCount: network.azCount ?? DEFAULTS.azCount,
    createVpcEndpoints: network.createVpcEndpoints ?? DEFAULTS.createVpcEndpoints,
    // Private API endpoint for an imported VPC (the constrained posture) or for
    // prod; public otherwise, for created-VPC dev/integ convenience. An
    // explicit value wins.
    publicApiEndpoint:
      network.publicApiEndpoint ??
      ((network.networkMode ?? DEFAULTS.networkMode) !== "import" &&
        tier !== "prod"),
    // One derivation, shared with the deployment-config path, so an environment
    // deployed from cdk.json context and one deployed from a config file cannot
    // disagree about what its edge is. Throws here — at synth, before any
    // resource exists — rather than inside a Helm template render.
    edge: resolveEdge({ ...network.edge, hostname: domainName, hostedZoneId }),
    authProvider: identity.authProvider ?? DEFAULTS.identityProvider,
  };
}
