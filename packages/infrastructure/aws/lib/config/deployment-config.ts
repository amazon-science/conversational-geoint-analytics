/**
 * Deployment configuration — the single operator-facing surface.
 *
 * One `config/deployments/<env>.yaml` describes an environment. It resolves
 * through **profile → tier defaults → explicit overrides**, so an operator
 * writes only what is different about their environment and inherits the rest.
 *
 * Standing up a new region is then: `make new-env`, edit that one file, run one
 * command. Nothing else is hand-edited — the resolved
 * config fans out to CDK context and to the env-var contract that
 * `scripts/_deploy-common.sh` + `envsubst` already consume.
 *
 * The schema declares the FULL set of deployment choices the platform is moving
 * toward, including ones whose stack-side implementation has not landed yet.
 * Those are rejected rather than silently ignored — a config that asks for
 * something the code cannot honour must fail loudly at resolve time, before any
 * resource is created. See {@link CAPABILITIES}. As each capability lands, its
 * entry moves from `planned` to `supported` and the matching stack reads it.
 */

import {
  assertEdgeIsCoherent,
  deriveEdge,
  edgeToJson,
  EdgeConfigError,
  type EdgeInput,
  type EdgeShape,
} from "./edge";

/**
 * Environment tiers, smallest to largest. The tier sets infrastructure sizing
 * and durability (`TIER_DEFAULTS` in `environments.ts`) and the IAM database
 * auth default below. Named here, not in `environments.ts`, so the config
 * resolver can validate `tier:` without an import cycle.
 */
export const ENVIRONMENT_TIERS = ["dev", "integ", "prod"] as const;

/** Environment tier determines infrastructure sizing and durability. */
export type EnvironmentTier = (typeof ENVIRONMENT_TIERS)[number];

/** Deployment profile — the starting point a config layers on top of. */
export type DeploymentProfile = "managed-aws" | "self-contained";

export type NetworkMode = "create" | "import";

export type DatabaseMode =
  | "aurora-serverless"
  | "aurora-provisioned"
  | "in-cluster";

export type CacheMode = "serverless" | "node-based" | "in-cluster";

export type IdentityProvider = "cognito" | "keycloak";

/**
 * How CDK synthesizes deployment credentials/roles.
 *
 * `default`         — DefaultStackSynthesizer: assumes the bootstrap-provisioned
 *                     deploy/file-publishing roles (today's behavior).
 * `cli-credentials` — CliCredentialsStackSynthesizer: deploys with the caller's
 *                     own credentials, assuming no bootstrap roles. The portable
 *                     choice for accounts that are not (or cannot be) bootstrapped
 *                     the standard way.
 */
export type SynthesizerMode = "default" | "cli-credentials";

/** Scope of the Bedrock IAM grant. */
export type BedrockRegionScope = "all-regions" | "single-region";

/**
 * Managed-AWS default values — the SINGLE source of truth for every
 * "reproduces how Fangorn ships today" default.
 *
 * Both config entry points reference these: the `managed-aws` PROFILE_DEFAULTS
 * below (the config-file path) AND `getEnvironmentConfig` in `environments.ts`
 * (the cdk.json/context path for envs without a config file). Defining each
 * literal once here means a default changes in exactly one place and the two
 * paths can never disagree. `environments.ts` already imports from this module,
 * so there is no cycle.
 *
 * Sizing that is genuinely tier-derived (DB instance class, capacity, NAT
 * count, storage, retention) is NOT here — it lives in `TIER_DEFAULTS`
 * (environments.ts), because it varies by environment tier rather than being a
 * single managed-AWS constant.
 */
export const DEFAULTS = {
  cacheNodeType: "cache.t4g.medium",
  cacheNodeCount: 2,
  vpcCidr: "10.0.0.0/16",
  azCount: 3,
  databaseMode: "aurora-serverless",
  dbProxyEnabled: true,
  provisionedInstanceClass: "db.r6g.large",
  cacheMode: "serverless",
  networkMode: "create",
  createVpcEndpoints: true,
  bedrockRegionScope: "all-regions",
  identityProvider: "cognito",
  // Keycloak connection defaults. `url` has none — it is operator-specific and
  // required when provider is keycloak (validated at resolve time).
  keycloakRealm: "fangorn",
  keycloakClientId: "fangorn-ui",
} as const;

export const DEFAULT_CACHE_NODE_TYPE = DEFAULTS.cacheNodeType;
export const DEFAULT_CACHE_NODE_COUNT = DEFAULTS.cacheNodeCount;

/**
 * Tier default for IAM database auth: on for the integ tier and every
 * `review*` environment (where the RDS Proxy authenticates to Aurora with IAM
 * end to end), off for dev and prod. `tier` is the environment's declared tier
 * (`tier:` in its deployment config); unset, it is derived from the name, so
 * only an environment named `integ` is on the integ tier. `database.iamAuth` in a deployment config (or
 * the `dbIamAuth` CDK context) overrides it when the environment is created.
 *
 * Defined here rather than in `environments.ts` because BOTH the CDK app
 * (`getEnvironmentConfig`) and the env contract (`renderEnvContract`, read by
 * the offline preflight render) need the same answer, and `environments.ts`
 * imports from this module — so this is the one place the rule can live
 * without a cycle.
 */
export function defaultDbIamAuth(envName: string, tier?: EnvironmentTier): boolean {
  const isIntegTier = tier !== undefined ? tier === "integ" : envName === "integ";
  return isIntegTier || envName.startsWith("review");
}

/**
 * A capability that the config surface exposes.
 *
 * `supported` values resolve normally. `planned` values are rejected by
 * {@link resolveDeploymentConfig} with a plain-language description of the
 * capability, so the operator learns the option is not live yet instead of
 * watching it be ignored.
 *
 * Descriptions are deliberately self-contained prose — no ticket numbers. This
 * config runs in environments where the tracking system is not reachable, so a
 * bare issue reference would be dead text; "bring-your-own VPC" is meaningful
 * anywhere.
 */
interface Capability {
  /** Values the stacks honour today. */
  readonly supported: readonly string[];
  /** Values the schema names but no stack reads yet → what each one would do. */
  readonly planned: Readonly<Record<string, string>>;
}

/**
 * Which deployment choices are live today.
 *
 * Kept as data (not scattered `if`s) so that landing a capability is a
 * one-line move from `planned` to `supported`, and so the tests can assert the
 * whole matrix.
 *
 * Scope: this gate covers options that resolve to a CONCRETE value with a
 * "planned" state to guard against (enums, and booleans that are always
 * resolved to true/false). It intentionally does NOT list the two tri-state
 * booleans `database.iamAuth` and `network.publicApiEndpoint`: those stay
 * `undefined` when unset (meaning "inherit the tier-derived default"), both
 * values are fully wired, and there is no unimplemented state to reject — a
 * gate entry would either be a no-op or misfire on `undefined`. Their defaults
 * live in `environments.ts` instead.
 */
export const CAPABILITIES: Readonly<Record<string, Capability>> = {
  "network.mode": {
    // Both wired in network-stack.ts: create builds a VPC, import consumes an
    // existing one via fromVpcAttributes.
    supported: ["create", "import"],
    planned: {},
  },
  "network.createVpcEndpoints": {
    supported: ["true", "false"],
    planned: {},
  },
  "database.mode": {
    // Serverless v2 and provisioned Aurora are both wired in database-stack.ts.
    // in-cluster Postgres is a Helm/PVC change, not a CDK one, so it stays
    // gated until that lands.
    supported: ["aurora-serverless", "aurora-provisioned"],
    planned: { "in-cluster": "an in-cluster Postgres pod" },
  },
  "database.proxyEnabled": {
    // TLS is enforced at the engine when the proxy is off.
    supported: ["true", "false"],
    planned: {},
  },
  "cache.mode": {
    // Serverless and node-based ElastiCache are both wired in cache-stack.ts.
    // in-cluster Valkey on a real cluster is not wired: the fangorn chart runs
    // no Valkey (valkey.mode is off or aws), and the fangorn-data ValkeyCluster
    // and Valkey Operator that run the local one are MODE=local only. So it
    // stays gated.
    supported: ["serverless", "node-based"],
    planned: { "in-cluster": "an in-cluster Valkey pod on a real cluster" },
  },
  "edge.tls": {
    // All three wired end to end (edge.ts derivation -> ingress-stack.ts ->
    // the gateway chart's listeners): none (plain HTTP on the gateway port),
    // nlb (the load balancer holds the certificate and forwards HTTP), envoy
    // (the load balancer passes TLS through and the proxy presents an
    // in-cluster secret, so no key material reaches the load balancer).
    supported: ["none", "nlb", "envoy"],
    planned: {},
  },
  "edge.scheme": {
    // Both wired in ingress-stack.ts via the resolved network placement:
    // internet-facing allocates Elastic IPs in the public subnets, internal
    // publishes the operator's private IPv4 addresses for the private subnets
    // instead.
    supported: ["internet-facing", "internal"],
    planned: {},
  },
  "deployment.synthesizer": {
    // Both wired in app.ts: default (bootstrap execution roles) and
    // cli-credentials (deploy with the caller's own credentials, no bootstrap
    // roles assumed).
    supported: ["default", "cli-credentials"],
    planned: {},
  },
  "identity.provider": {
    // Both wired in app.ts: cognito builds the Cognito user pool stack,
    // keycloak builds the Keycloak parameter stack instead (and the deploy
    // script exports the matching provider vars for the chart).
    supported: ["cognito", "keycloak"],
    planned: {},
  },
  "connectors.externalDataEnabled": {
    // Both live: false disables every connector tagged external in
    // components.yaml (componentEnabled gates on it in both charts), so a
    // no-egress environment reaches no public host.
    supported: ["true", "false"],
    planned: {},
  },
  "storage.scopedCredentials": {
    // Both live: true moves every reader of workspace data (xylem and the
    // roots servers) onto reader-role sessions tagged with the caller's
    // workspace. Raw SQL in RunSQLQuery is closed only once DuckDB runs in its
    // own credential-free worker; until then a query can recover the pod role.
    supported: ["false", "true"],
    planned: {},
  },
  "edge.dns": {
    // `external` needs no code: it is the absence of external-dns writing
    // records, which is already how an env with no hosted zone behaves.
    supported: ["route53", "external"],
    planned: {},
  },
  "ai.bedrockRegionScope": {
    // Both wired in eks-stack.ts: all-regions grants bedrock:* across every
    // region (cross-region inference profiles); single-region scopes the grant
    // to this environment's region only.
    supported: ["all-regions", "single-region"],
    planned: {},
  },
};

/** Raw shape of a deployment config file, before resolution. All fields optional. */
export interface DeploymentConfigFile {
  readonly profile?: DeploymentProfile;
  readonly environment?: string;
  /**
   * The environment's tier. Omit to derive it from the name: `integ` and `prod`
   * are their own tiers, every other name is `dev`. Set it when an environment
   * should run at another tier's sizing and durability under its own name —
   * a second integration environment, say.
   */
  readonly tier?: EnvironmentTier;
  readonly account?: string;
  readonly region?: string;
  readonly partition?: string;
  /**
   * The edge: hostname, where TLS terminates, which certificate is presented,
   * and which network the load balancer faces. See {@link EdgeInput} — one block
   * describes the whole shape and everything else about the edge is derived
   * from it.
   */
  readonly edge?: EdgeInput;
  readonly network?: {
    readonly mode?: NetworkMode;
    readonly vpcId?: string;
    readonly privateSubnetIds?: readonly string[];
    readonly publicSubnetIds?: readonly string[];
    readonly cidr?: string;
    readonly azCount?: number;
    readonly natGateways?: number;
    readonly createVpcEndpoints?: boolean;
    readonly publicApiEndpoint?: boolean;
  };
  /**
   * Deploy-time IAM/synthesis constraints for restricted accounts. All optional;
   * an environment that omits this block synthesizes exactly as before.
   */
  readonly deployment?: {
    /**
     * Which CDK stack synthesizer to use. `default` is CDK's
     * DefaultStackSynthesizer (bootstrap execution roles) — today's behavior.
     * `cli-credentials` uses the CliCredentialsStackSynthesizer, which deploys
     * with the caller's own credentials and does not assume the bootstrap
     * roles — required where those roles do not exist or may not be assumed.
     */
    readonly synthesizer?: SynthesizerMode;
    /** Prefix applied to every IAM role/policy/instance-profile name. */
    readonly iamNamePrefix?: string;
    /** ARN of a permissions boundary attached to every IAM role. */
    readonly iamPermissionsBoundaryArn?: string;
  };
  readonly database?: {
    readonly mode?: DatabaseMode;
    readonly proxyEnabled?: boolean;
    readonly iamAuth?: boolean;
    /** Override the tier-derived instance class. Omit to inherit the tier. */
    readonly instanceClass?: string;
    /** Override the tier-derived Serverless v2 floor. Omit to inherit. */
    readonly minCapacity?: number;
    /** Override the tier-derived Serverless v2 ceiling. Omit to inherit. */
    readonly maxCapacity?: number;
  };
  readonly cache?: {
    readonly mode?: CacheMode;
    readonly nodeType?: string;
    readonly nodeCount?: number;
  };
  readonly identity?: {
    readonly provider?: IdentityProvider;
    /** IAM role names/ARNs granted EKS cluster-admin (default: `Admin`). */
    readonly clusterAdminRoles?: readonly string[];
    /**
     * Where the Keycloak instance lives. Only read when provider is keycloak;
     * `url` is required in that case. The client SECRET is deliberately not
     * here — CDK creates a Secrets Manager secret for it, so no credential
     * lands in a config file.
     */
    readonly keycloak?: {
      readonly url?: string;
      readonly realm?: string;
      readonly clientId?: string;
    };
  };
  readonly ai?: {
    readonly modelId?: string;
    readonly bedrockRegionScope?: BedrockRegionScope;
  };
  readonly connectors?: {
    readonly externalDataEnabled?: boolean;
  };
  readonly storage?: {
    /**
     * Read workspace data on credentials scoped to the caller's workspace (the
     * workspace reader role) instead of the platform role. Off by default.
     */
    readonly scopedCredentials?: boolean;
  };
  readonly trust?: {
    /**
     * Name of a Kubernetes secret holding the region's private CA in a `ca.pem`
     * key. When set, the CA is mounted into every platform pod and
     * SSL_CERT_FILE / REQUESTS_CA_BUNDLE / AWS_CA_BUNDLE / NODE_EXTRA_CA_CERTS
     * point at it — so every service trusts the region CA for outbound TLS. For
     * a region whose CA is not in the public trust store (e.g. an isolated
     * partition). The operator creates the secret out of band; empty = the pods
     * use their image's default trust store (today's behavior).
     */
    readonly caBundleSecretName?: string;
  };
}

/** A fully-resolved deployment config. Every field has a value. */
export interface ResolvedDeploymentConfig {
  readonly profile: DeploymentProfile;
  readonly environment: string;
  /** The declared tier; `undefined` derives it from the environment name. */
  readonly tier?: EnvironmentTier;
  readonly account: string;
  readonly region: string;
  readonly partition: string;
  /**
   * The one derived edge shape every consumer reads — where TLS terminates, on
   * which port, which certificate is presented, and where the load balancer sits.
   */
  readonly edge: EdgeShape;
  readonly network: {
    readonly mode: NetworkMode;
    readonly vpcId: string;
    readonly privateSubnetIds: readonly string[];
    readonly publicSubnetIds: readonly string[];
    readonly cidr: string;
    readonly azCount: number;
    /** `undefined` inherits the environment's tier default (1 dev/integ, 3 prod). */
    readonly natGateways?: number;
    readonly createVpcEndpoints: boolean;
    /** `undefined` derives: private for an imported VPC, public otherwise. */
    readonly publicApiEndpoint?: boolean;
  };
  readonly deployment: {
    readonly synthesizer: SynthesizerMode;
    /** Empty string means "no prefix" — the aspect skips name prefixing. */
    readonly iamNamePrefix: string;
    /** Empty string means "no boundary" — the aspect skips attachment. */
    readonly iamPermissionsBoundaryArn: string;
  };
  readonly database: {
    readonly mode: DatabaseMode;
    readonly proxyEnabled: boolean;
    /**
     * Whether to authenticate to the database with IAM tokens.
     *
     * `undefined` means "inherit the tier-derived default" — the existing
     * derivation in {@link ../config/environments} owns that decision, and
     * duplicating it here would create a second source of truth.
     */
    readonly iamAuth?: boolean;
    /** Sizing overrides. `undefined` inherits the environment's tier default. */
    readonly instanceClass?: string;
    readonly minCapacity?: number;
    readonly maxCapacity?: number;
  };
  readonly cache: {
    readonly mode: CacheMode;
    readonly nodeType: string;
    readonly nodeCount: number;
  };
  readonly identity: {
    readonly provider: IdentityProvider;
    readonly keycloak: {
      readonly url: string;
      readonly realm: string;
      readonly clientId: string;
    };
    /**
     * IAM role names (or ARNs) granted EKS cluster-admin for human operators.
     * Empty means the default (`Admin`). Needed because the admin principal is
     * not named `Admin` everywhere — an EC2 host assumes e.g.
     * `Admin_EC2` and otherwise cannot reach the cluster it deployed.
     */
    readonly clusterAdminRoles: readonly string[];
  };
  readonly ai: {
    readonly modelId: string;
    readonly bedrockRegionScope: BedrockRegionScope;
  };
  readonly connectors: { readonly externalDataEnabled: boolean };
  readonly storage: { readonly scopedCredentials: boolean };
  readonly trust: { readonly caBundleSecretName: string };
}

/**
 * Derive the ARN partition from a region name.
 *
 * Mirrors the same derivation in `scripts/_deploy-common.sh` so the CDK side
 * and the shell side can never disagree about which partition an environment
 * is in. An explicit `partition:` in the config overrides this.
 */
export function partitionForRegion(region: string): string {
  if (region.startsWith("us-gov-")) return "aws-us-gov";
  if (region.startsWith("us-isob-")) return "aws-iso-b";
  if (region.startsWith("us-iso-")) return "aws-iso";
  return "aws";
}

/**
 * Whether a region or partition name identifies an ISOLATED partition.
 *
 * Isolated regions are named `us-iso-*` / `us-isob-*` and resolve to the
 * `aws-iso` / `aws-iso-b` partitions, so one substring test recognises either
 * spelling — callers may pass whichever they hold.
 *
 * An isolated partition has no route to the commercial partition, so anything
 * that names a principal, endpoint, or service there cannot work: the resource
 * is not merely useless, it fails to create (IAM rejects a trust policy whose
 * principal does not resolve). Use this to skip building such a resource
 * entirely rather than to parameterise the value it would have used.
 */
export function isIsolatedPartition(regionOrPartition: string): boolean {
  return regionOrPartition.includes("iso");
}

/**
 * Profile defaults.
 *
 * `managed-aws` reproduces exactly how Fangorn ships today, so an existing
 * environment converted to a deployment config gets identical infrastructure.
 * `self-contained` leans on in-cluster substitutes and assumes the operator
 * supplies the network and certificate — the portable posture.
 */
const PROFILE_DEFAULTS: Record<
  DeploymentProfile,
  Omit<
    ResolvedDeploymentConfig,
    "profile" | "environment" | "account" | "region" | "partition" | "edge"
  > & { readonly edge: EdgeInput }
> = {
  // Sizing is deliberately absent — the tier defaults in `environments.ts` own it.
  "managed-aws": {
    // Nothing declared: the edge shape follows from what the operator supplies,
    // so an environment with no hostname and no certificate is plain HTTP on the
    // gateway port (what the review fleet runs) with no further configuration.
    edge: {},
    network: {
      mode: DEFAULTS.networkMode,
      vpcId: "",
      privateSubnetIds: [],
      publicSubnetIds: [],
      cidr: DEFAULTS.vpcCidr,
      azCount: DEFAULTS.azCount,
      createVpcEndpoints: DEFAULTS.createVpcEndpoints,
    },
    database: { mode: DEFAULTS.databaseMode, proxyEnabled: DEFAULTS.dbProxyEnabled },
    cache: {
      mode: DEFAULTS.cacheMode,
      nodeType: DEFAULTS.cacheNodeType,
      nodeCount: DEFAULTS.cacheNodeCount,
    },
    identity: {
      provider: DEFAULTS.identityProvider,
      keycloak: {
        url: "",
        realm: DEFAULTS.keycloakRealm,
        clientId: DEFAULTS.keycloakClientId,
      },
      clusterAdminRoles: [],
    },
    ai: {
      modelId: "us.anthropic.claude-sonnet-5-5",
      bedrockRegionScope: DEFAULTS.bedrockRegionScope,
    },
    connectors: { externalDataEnabled: true },
    storage: { scopedCredentials: false },
    // Empty = pods use their image's default trust store.
    trust: { caBundleSecretName: "" },
    // Bootstrap execution roles, no prefix, no boundary: an existing
    // environment is unchanged.
    deployment: {
      synthesizer: "default",
      iamNamePrefix: "",
      iamPermissionsBoundaryArn: "",
    },
  },
  "self-contained": {
    // The portable posture: no key material on the load balancer, no dependency
    // on Route 53 or ACM, and no public subnet to put a load balancer in — so
    // the edge is internal. `tlsSecretName` is deliberately absent (it is
    // operator-specific, and resolving without it fails loudly), and so is
    // `privateIps`: pinning addresses needs operator-chosen IPs, so it stays
    // opt-in.
    edge: { tls: "envoy", dns: "external", scheme: "internal" },
    network: {
      mode: "import",
      vpcId: "",
      privateSubnetIds: [],
      publicSubnetIds: [],
      // Importing, this must be the VPC's own CIDR (preflight checks it); the
      // default comes from the single DEFAULTS source, not a copied literal.
      cidr: DEFAULTS.vpcCidr,
      azCount: DEFAULTS.azCount,
      createVpcEndpoints: false,
    },
    database: { mode: "in-cluster", proxyEnabled: false },
    cache: {
      mode: "in-cluster",
      nodeType: DEFAULT_CACHE_NODE_TYPE,
      nodeCount: DEFAULT_CACHE_NODE_COUNT,
    },
    identity: {
      provider: "keycloak",
      // url is operator-specific — the self-contained profile cannot guess it,
      // so a keycloak config must supply it (validated at resolve time).
      keycloak: {
        url: "",
        realm: DEFAULTS.keycloakRealm,
        clientId: DEFAULTS.keycloakClientId,
      },
      clusterAdminRoles: [],
    },
    ai: {
      modelId: "anthropic.claude-sonnet-5-5",
      bedrockRegionScope: "single-region",
    },
    connectors: { externalDataEnabled: false },
    storage: { scopedCredentials: false },
    // Account-specific even in an isolated partition with a private CA, so the
    // operator sets it in the config. Empty = default trust store.
    trust: { caBundleSecretName: "" },
    // Name prefix and boundary are account-specific: the operator supplies them
    // in the config when their account requires them.
    deployment: {
      synthesizer: "cli-credentials",
      iamNamePrefix: "",
      iamPermissionsBoundaryArn: "",
    },
  },
};

/**
 * Overlay an operator's section onto the profile defaults.
 *
 * A key the operator omitted — or wrote as an explicit YAML `null` — inherits
 * the default. A plain spread would let `key:` with no value clobber a good
 * default with `undefined`, which is exactly the silent misconfiguration this
 * config surface exists to prevent.
 */
function mergeLayer<D extends object, O extends object>(
  defaults: D,
  overrides: O | undefined
): D & O {
  const merged: Record<string, unknown> = { ...(defaults as object) };
  for (const [key, value] of Object.entries(overrides ?? {})) {
    if (value !== undefined && value !== null) merged[key] = value;
  }
  return merged as D & O;
}

/** Raised when a config is invalid or asks for an unimplemented capability. */
export class DeploymentConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DeploymentConfigError";
  }
}

/**
 * Describe why a value is unusable, or null when it is fine.
 *
 * The message names the option and what IS available, so the operator can act
 * without reading the source.
 */
function checkCapability(key: string, value: string | boolean): string | null {
  const capability = CAPABILITIES[key];
  if (!capability) return null;

  const asString = String(value);
  if (capability.supported.includes(asString)) return null;

  const supported = `Supported today: ${capability.supported.join(", ")}.`;
  const description = capability.planned[asString];
  return description
    ? `${key}: "${asString}" (${description}) is not implemented yet. ${supported}`
    : `${key}: "${asString}" is not a recognised value. ${supported}`;
}

/**
 * The `domain:` / `certificate:` keys the `edge:` block replaced, and where each
 * one moved to.
 *
 * These were four independent options describing one thing, so a reader had to
 * hold the whole cross-product in their head to know what the edge would be.
 * They are REJECTED rather than quietly mapped: a config still carrying
 * `domain.name` would otherwise resolve to a no-TLS edge and serve plain HTTP on
 * a name the operator expected to be HTTPS. Failing with the replacement block
 * printed is the only outcome that cannot be missed.
 */
const REPLACED_EDGE_KEYS: Readonly<Record<string, string>> = {
  "domain.name": "edge.hostname",
  "domain.hostedZoneId": "edge.hostedZoneId",
  "domain.dnsMode": "edge.dns",
  "certificate.mode": "edge.tls (none | nlb | envoy) — it is now derived",
  "certificate.arn": "edge.certificateArn",
  "certificate.termination": "edge.tls",
  "certificate.secretName": "edge.tlsSecretName",
  "certificate.tlsPolicy": "edge.tlsPolicy",
};

/**
 * Reject a config still using the pre-`edge` keys, naming the replacement.
 *
 * @throws {DeploymentConfigError}
 */
function assertNoReplacedEdgeKeys(file: DeploymentConfigFile): void {
  const legacy = file as Record<string, unknown>;
  const present: string[] = [];
  for (const block of ["domain", "certificate"]) {
    const value = legacy[block];
    if (typeof value !== "object" || value === null) continue;
    for (const key of Object.keys(value as object)) {
      present.push(`${block}.${key}`);
    }
    if (Object.keys(value as object).length === 0) present.push(block);
  }
  if (present.length === 0) return;

  const moves = present
    .map((key) => `  - ${key} -> ${REPLACED_EDGE_KEYS[key] ?? "edge"}`)
    .join("\n");
  throw new DeploymentConfigError(
    "the `domain:` and `certificate:` blocks were replaced by one `edge:` " +
      "block that states the whole edge shape. Move these keys:\n" +
      `${moves}\n` +
      "For example, a load-balancer-terminated environment with a Route 53 zone:\n" +
      "  edge:\n" +
      "    tls: nlb\n" +
      "    hostname: fangorn.example.com\n" +
      "    hostedZoneId: Z0123456789ABCDEFGHIJ\n" +
      "and one where the proxy terminates with a certificate you load into the " +
      "cluster:\n" +
      "  edge:\n" +
      "    tls: envoy\n" +
      "    tlsSecretName: fangorn-edge-tls"
  );
}

/**
 * Report EVERY unusable option at once.
 *
 * Deliberately not fail-fast. An operator in a constrained environment usually
 * deviates on several axes simultaneously (network, data services, identity,
 * egress); surfacing one violation per run makes them re-run repeatedly and,
 * worse, leaves them unable to judge the total distance to a deployable
 * config — is this one missing feature or six?
 */
function assertCapabilities(
  checks: readonly [key: string, value: string | boolean][]
): void {
  const problems = checks
    .map(([key, value]) => checkCapability(key, value))
    .filter((problem): problem is string => problem !== null);

  if (problems.length === 0) return;
  if (problems.length === 1) throw new DeploymentConfigError(problems[0]);

  throw new DeploymentConfigError(
    `${problems.length} options cannot be satisfied by this deployment yet:\n` +
      problems.map((problem) => `  - ${problem}`).join("\n")
  );
}

/**
 * Resolve a deployment config file into a complete config.
 *
 * Layering is **profile → profile defaults → explicit overrides**: any field
 * the operator sets wins, everything else is inherited, so a minimal config is
 * a handful of lines.
 *
 * @param file Parsed config-file contents.
 * @param discovered Values the tooling detected (account/region from the
 *   caller identity). Used only where the file does not specify them —
 *   discovery never overrides an explicit choice.
 * @throws {DeploymentConfigError} If a required field is missing, a value is
 *   internally inconsistent, or a requested capability is not implemented yet.
 */
export function resolveDeploymentConfig(
  file: DeploymentConfigFile,
  discovered: { account?: string; region?: string } = {}
): ResolvedDeploymentConfig {
  const profile = file.profile ?? "managed-aws";
  if (!(profile in PROFILE_DEFAULTS)) {
    throw new DeploymentConfigError(
      `profile: "${profile}" is not a known profile. ` +
        `Choose one of: ${Object.keys(PROFILE_DEFAULTS).join(", ")}.`
    );
  }
  const defaults = PROFILE_DEFAULTS[profile];
  assertNoReplacedEdgeKeys(file);

  const environment = file.environment;
  if (!environment) {
    throw new DeploymentConfigError(
      "environment is required — it names the cluster overlay directory " +
        "(clusters/<environment>/) and prefixes every AWS resource."
    );
  }

  if (file.tier !== undefined && !ENVIRONMENT_TIERS.includes(file.tier)) {
    throw new DeploymentConfigError(
      `tier: "${file.tier}" is not a known tier. ` +
        `Choose one of: ${ENVIRONMENT_TIERS.join(", ")}, or omit it to derive the ` +
        "tier from the environment name."
    );
  }

  const account = file.account ?? discovered.account;
  if (!account) {
    throw new DeploymentConfigError(
      "account could not be resolved. Set `account:` in the deployment config, or run " +
        "where `aws sts get-caller-identity` succeeds so it can be discovered."
    );
  }

  const region = file.region ?? discovered.region;
  if (!region) {
    throw new DeploymentConfigError(
      "region could not be resolved. Set `region:` in the deployment config, or set " +
        "AWS_DEFAULT_REGION / AWS_REGION so it can be discovered."
    );
  }

  const partition = file.partition ?? partitionForRegion(region);

  const network = mergeLayer(defaults.network, file.network);
  const database = mergeLayer(defaults.database, file.database);
  const cache = mergeLayer(defaults.cache, file.cache);
  // The edge is derived from ONE declaration in one place (edge.ts), so the CDK
  // stacks, the SSM parameter, the Helm values and preflight all read the same
  // shape rather than each re-deriving intent from a spread of options.
  const edge = deriveEdge(mergeLayer(defaults.edge, file.edge));

  const identity = mergeLayer(defaults.identity, file.identity);
  // `keycloak` is a nested object and mergeLayer is deliberately shallow, so
  // merge it separately — otherwise a config that sets only `url` would drop the
  // realm/clientId defaults.
  const identityKeycloak = mergeLayer(
    defaults.identity.keycloak,
    file.identity?.keycloak
  );
  const ai = mergeLayer(defaults.ai, file.ai);
  const connectors = mergeLayer(defaults.connectors, file.connectors);
  const storage = mergeLayer(defaults.storage, file.storage);
  const trust = mergeLayer(defaults.trust, file.trust);
  const deployment = mergeLayer(defaults.deployment, file.deployment);

  // Internal consistency first. A self-contradictory config is wrong no matter
  // which capabilities exist, and its message points at a field the operator
  // can actually fix — whereas "not implemented yet" is a temporary state.
  // Reporting the durable problem first keeps the guidance actionable.
  if (network.mode === "import" && !network.vpcId) {
    throw new DeploymentConfigError(
      "network.mode: import requires network.vpcId (and the subnet IDs to " +
        "deploy into). Set them, or use network.mode: create."
    );
  }
  // Edge coherence — including the placement fields, so a scheme that cannot
  // work with the addresses it was given is refused here. Lives in edge.ts so
  // the CDK-context path (an environment deployed without a config file) is held
  // to the same rules by the same code.
  try {
    assertEdgeIsCoherent(edge);
  } catch (err) {
    if (err instanceof EdgeConfigError) {
      throw new DeploymentConfigError(err.message);
    }
    throw err;
  }
  // The imported subnet ids ARE the placement — nothing derives them. Without
  // private ones there is no subnet group for the cache or the database, and the
  // import path performs no lookup that could fill the gap in, so an empty list
  // reaches CloudFormation as an empty subnet group and fails the deploy.
  if (network.mode === "import" && network.privateSubnetIds.length === 0) {
    throw new DeploymentConfigError(
      "network.mode: import requires network.privateSubnetIds — at least two, " +
        "in different availability zones. They are the subnets the cache, the " +
        "database, and the cluster nodes are placed in; nothing derives them " +
        "from the VPC id."
    );
  }
  // An internet-facing load balancer needs public subnets to put its Elastic
  // IPs in. Only meaningful when an edge actually exists (edge.tls: none is
  // served on the load balancer's own hostname with no ingress stack).
  if (
    network.mode === "import" &&
    edge.termination !== "none" &&
    edge.scheme === "internet-facing" &&
    network.publicSubnetIds.length === 0
  ) {
    throw new DeploymentConfigError(
      "edge.scheme: internet-facing requires network.publicSubnetIds — the " +
        "load balancer's Elastic IPs are allocated one per public subnet. " +
        "Supply them, or use edge.scheme: internal to place the load balancer " +
        "in the private subnets instead."
    );
  }
  // One address per edge subnet, or the load balancer cannot place an interface
  // in every subnet it is given. Checkable here only for an imported VPC, whose
  // declared subnet ids ARE the placement; a created VPC produces its subnets at
  // synth, where network-placement.ts holds the same rule against the resolved
  // placement.
  if (
    network.mode === "import" &&
    edge.privateIps.length > 0 &&
    edge.privateIps.length !== network.privateSubnetIds.length
  ) {
    throw new DeploymentConfigError(
      `edge.privateIps has ${edge.privateIps.length} address(es) but ` +
        `network.privateSubnetIds has ${network.privateSubnetIds.length} ` +
        "subnet(s). The internal load balancer takes one address per subnet, " +
        "each inside that subnet's CIDR, in the same order."
    );
  }
  // Keycloak is reached over the network, so its address is not derivable — and
  // an empty url resolves green then breaks every login at runtime (the UI gets
  // an empty issuer). Fail here instead, before anything is created.
  if (identity.provider === "keycloak" && !identityKeycloak.url) {
    throw new DeploymentConfigError(
      "identity.provider: keycloak requires identity.keycloak.url — the base " +
        "URL of the Keycloak instance (e.g. https://keycloak.example.com). " +
        "realm and clientId default to " +
        `"${DEFAULTS.keycloakRealm}"/"${DEFAULTS.keycloakClientId}". The client ` +
        "SECRET is not configured here: the auth stack creates a Secrets " +
        "Manager secret for it, so no credential goes in this file."
    );
  }
  if (network.azCount < 2) {
    throw new DeploymentConfigError(
      `network.azCount: ${network.azCount} is too low — the database and ` +
        "load balancer both require subnets in at least 2 availability zones."
    );
  }
  if (
    database.minCapacity !== undefined &&
    database.maxCapacity !== undefined &&
    database.minCapacity > database.maxCapacity
  ) {
    throw new DeploymentConfigError(
      `database.minCapacity (${database.minCapacity}) exceeds ` +
        `database.maxCapacity (${database.maxCapacity}).`
    );
  }

  // Then reject everything the stacks cannot honour yet — all of it at once, so
  // a deploy never acts on an option that would be silently ignored and the
  // operator sees the full gap in one run.
  assertCapabilities([
    ["network.mode", network.mode],
    ["network.createVpcEndpoints", network.createVpcEndpoints],
    ["database.mode", database.mode],
    ["database.proxyEnabled", database.proxyEnabled],
    ["cache.mode", cache.mode],
    ["edge.tls", edge.termination],
    ["edge.dns", edge.dnsMode],
    ["edge.scheme", edge.scheme],
    ["identity.provider", identity.provider],
    ["connectors.externalDataEnabled", connectors.externalDataEnabled],
    ["storage.scopedCredentials", storage.scopedCredentials],
    ["deployment.synthesizer", deployment.synthesizer],
    ["ai.bedrockRegionScope", ai.bedrockRegionScope],
  ]);

  return {
    profile,
    environment,
    tier: file.tier,
    account,
    region,
    partition,
    edge,
    network,
    database,
    cache,
    identity: {
      provider: identity.provider,
      keycloak: identityKeycloak,
      // mergeLayer treats an array as a scalar, so an explicit list replaces the
      // default rather than merging element-wise — which is what an operator
      // naming their admin roles expects.
      clusterAdminRoles: file.identity?.clusterAdminRoles ?? [],
    },
    ai,
    connectors,
    storage,
    trust,
    deployment,
  };
}

/**
 * Render a resolved config as the shell env-var contract.
 *
 * This is the seam between the deployment config and the deploy SCRIPTS/Helm:
 * `scripts/_deploy-common.sh` sources these and `envsubst` expands them into
 * `helm/fangorn/values.yaml.tpl` and `clusters/<env>/*.yaml`. Emitting them from
 * one resolved config is what lets a single config file drive a deploy into a
 * new account/region/partition without a second, competing config system.
 *
 * Stack inputs (database/cache/network/cert topology) do NOT belong here — they
 * go to CDK via {@link renderCdkContext}. This contract carries only what the
 * shell and Helm actually read: the four AWS coordinates, the values `envsubst`
 * substitutes into the chart, and the targets `_preflight.sh` probes. Every key
 * below has a live consumer — the rule is "emit only what something reads," so a
 * reader can trust that anything here matters. Secrets and CDK-produced values
 * (endpoints, ARNs) still come from SSM at deploy time.
 *
 * @returns Ordered `KEY=value` pairs, suitable for `eval`/`source`.
 */
export function renderEnvContract(
  config: ResolvedDeploymentConfig
): Record<string, string> {
  const contract: Record<string, string> = {
    // The four AWS coordinates — sourced by every deploy script; envsubst'd into
    // clusters/<env>/*.yaml (IAM role ARNs, etc.) and the chart values template.
    TARGET: config.environment,
    AWS_ACCOUNT: config.account,
    AWS_DEFAULT_REGION: config.region,
    AWS_PARTITION: config.partition,
    // The host the gateway serves — the single source for the deploy URL and the
    // UI auth/CORS origins (helm-deploy-{fangorn,gateway}.sh, discover-endpoint.sh).
    FANGORN_DOMAIN_NAME: config.edge.hostname,
    // Imported/private-CA cert ARN the load balancer terminates with, probed by
    // _preflight.sh against ACM before anything is created.
    FANGORN_CERTIFICATE_ARN: config.edge.certificateArn,
    // The whole edge shape, as JSON. ONE variable rather than a scalar per field
    // so adding an edge field does not mean editing this contract, the gateway
    // deploy and preflight in lockstep — they each read the fields they need with
    // `jq`. helm-deploy-gateway.sh turns it into the gateway chart's TLS values
    // and the load balancer's scheme/address annotations; _preflight.sh validates
    // it, proves the pinned addresses are claimable, and reports the shape.
    FANGORN_EDGE: edgeToJson(config.edge),
    // Imported network identifiers, comma-joined, so _preflight.sh can PROBE them
    // against the account before any resource is created — the CDK import path
    // uses fromVpcAttributes, which trusts the ids without a lookup, so a
    // nonexistent VPC/subnet would otherwise only fail mid-deploy. Empty when
    // networkMode is create (nothing to probe). The scheme and the pinned
    // addresses preflight checks them against are fields of FANGORN_EDGE above,
    // not separate variables.
    FANGORN_VPC_ID: config.network.vpcId,
    FANGORN_PRIVATE_SUBNET_IDS: config.network.privateSubnetIds.join(","),
    FANGORN_PUBLIC_SUBNET_IDS: config.network.publicSubnetIds.join(","),
    // The VPC's CIDR: the range a created VPC is built with, or the one an
    // imported VPC is declared to have. The import path trusts it without a
    // lookup and the database proxy and cache admit pods from it, so
    // _preflight.sh checks an imported VPC really holds it.
    FANGORN_VPC_CIDR: config.network.cidr,
    // Proxy on/off gates whether apply-cluster-config.sh applies + waits on the
    // per-service ExternalSecrets (the proxy topology's per-user secrets).
    FANGORN_DB_PROXY_ENABLED: String(config.database.proxyEnabled),
    // IAM database auth, resolved to a concrete value (config override, else the
    // tier rule). The DEPLOY still reads the live answer from the SSM parameter
    // DatabaseStack publishes (`DB_IAM_AUTH` via export_infra_vars) so pod auth
    // can never drift from the proxy's; this copy exists for the OFFLINE
    // preflight render (helm/render_invariants.py), which has no SSM and must
    // still know whether the chart is in the password or the IAM topology to
    // decide which ExternalSecrets the deploy would apply. With the proxy off
    // there is nothing to IAM-authenticate to, matching the stack's own
    // `dbProxyEnabled && dbIamAuth` when it publishes the parameter.
    FANGORN_DB_IAM_AUTH: String(
      config.database.proxyEnabled &&
        (config.database.iamAuth ?? defaultDbIamAuth(config.environment, config.tier))
    ),
    // Bedrock reachability probe only — read by _preflight.sh to smoke-test that
    // the deploy can invoke a model. It no longer selects any runtime model:
    // model selection is policy-governed (see the LLM control plane; #916 tracks
    // retiring this env). ai.modelId changes no deployed model.
    FANGORN_MODEL_ID: config.ai.modelId,
    // No-egress switch — envsubst'd into the chart + passed to the gateway chart;
    // when false, every connector reaching a public host is dropped.
    FANGORN_CONNECTORS_EXTERNAL: String(config.connectors.externalDataEnabled),
    // Workspace-scoped reader credentials — envsubst'd into the chart, which
    // hands it to xylem and every roots server. The reader role ARN itself is
    // CDK-produced, so it comes from SSM at deploy time, not from here.
    FANGORN_STORAGE_SCOPED_CREDENTIALS: String(config.storage.scopedCredentials),
    // Region CA bundle secret (empty = pods use their image's default trust
    // store). helm-deploy-fangorn.sh passes this to global.caBundle.secretName,
    // which the chart mounts into every pod — see the caBundle helpers.
    FANGORN_CA_BUNDLE_SECRET: config.trust.caBundleSecretName,
    // The synthesizer is what actually decides whether the CDK bootstrap
    // execution roles are assumed (default) or the caller's own credentials are
    // used (cli-credentials). Preflight's bootstrap probe reads this — NOT the
    // profile, which only supplies the default and is independently overridable.
    FANGORN_SYNTHESIZER: config.deployment.synthesizer,
  };
  return contract;
}

/**
 * Render a resolved config as CDK context arguments (the seam between
 * the deployment config and the CDK STACKS).
 *
 * `scripts/_deploy-common.sh` passes these as `-c key=value` (via
 * `CDK_EXTRA_ARGS`) and `bin/app.ts` reads each one back. Every key here has a
 * reader in `app.ts` — Helm-only concerns (the model id, DNS mode) are NOT here;
 * they ride the env-contract ({@link renderEnvContract}) instead. The rule is
 * the same on both renderers: emit only what the consumer reads.
 */
export function renderCdkContext(
  config: ResolvedDeploymentConfig
): Record<string, string> {
  const context: Record<string, string> = {
    environment: config.environment,
    account: config.account,
    region: config.region,
    // Edge. `edgeTls` is always non-empty, so it always reaches app.ts and the
    // ingress stack never has to guess the termination point from the presence of
    // a hostname or a zone. The rest are omitted when empty (formatCdkContextArgs
    // drops empty values) and re-derived from the same rules on the CDK side.
    // `dnsMode` is deliberately absent: no stack reads it — external-dns is a
    // Helm concern and rides the env contract.
    edgeTls: config.edge.termination,
    domainName: config.edge.hostname,
    hostedZoneId: config.edge.hostedZoneId,
    edgeCertificateArn: config.edge.certificateArn,
    edgeTlsSecretName: config.edge.tlsSecretName,
    edgeTlsPolicy: config.edge.tlsPolicy,
    edgeScheme: config.edge.scheme,
    edgePrivateIps: config.edge.privateIps.join(","),
    edgeSourceRanges: config.edge.sourceRanges.join(","),
    synthesizer: config.deployment.synthesizer,
    networkMode: config.network.mode,
    vpcId: config.network.vpcId,
    // app.ts splits these on commas back into arrays.
    privateSubnetIds: config.network.privateSubnetIds.join(","),
    publicSubnetIds: config.network.publicSubnetIds.join(","),
    vpcCidr: config.network.cidr,
    azCount: String(config.network.azCount),
    createVpcEndpoints: String(config.network.createVpcEndpoints),
    databaseMode: config.database.mode,
    dbProxyEnabled: String(config.database.proxyEnabled),
    cacheMode: config.cache.mode,
    cacheNodeType: config.cache.nodeType,
    cacheNodeCount: String(config.cache.nodeCount),
    bedrockRegionScope: config.ai.bedrockRegionScope,
    // app.ts branches on this: cognito builds the Cognito stack, keycloak the
    // Keycloak parameter stack. Renamed from the operator-facing
    // `identity.provider` to the key app.ts reads.
    authProvider: config.identity.provider,
    // Comma-joined; bin/app.ts splits it. Empty string is filtered out by
    // formatCdkContextArgs, so an unset list falls back to CDK's ["Admin"].
    clusterAdminRoles: config.identity.clusterAdminRoles.join(","),
  };
  // Keycloak connection details — emitted only for a keycloak environment, so a
  // cognito one passes no keycloak context at all (and the Keycloak stack, which
  // is not built for it, has nothing to read).
  if (config.identity.provider === "keycloak") {
    context.keycloakUrl = config.identity.keycloak.url;
    context.keycloakRealm = config.identity.keycloak.realm;
    context.keycloakClientId = config.identity.keycloak.clientId;
  }
  // Omit inherited sizing/auth values so the CDK app keeps using its
  // tier-derived defaults instead of parsing "undefined".
  if (config.network.natGateways !== undefined) {
    context.natGateways = String(config.network.natGateways);
  }
  if (config.tier !== undefined) {
    context.tier = config.tier;
  }
  if (config.database.iamAuth !== undefined) {
    context.dbIamAuth = String(config.database.iamAuth);
  }
  if (config.database.instanceClass !== undefined) {
    context.dbInstanceClass = config.database.instanceClass;
  }
  if (config.database.minCapacity !== undefined) {
    context.dbMinCapacity = String(config.database.minCapacity);
  }
  if (config.database.maxCapacity !== undefined) {
    context.dbMaxCapacity = String(config.database.maxCapacity);
  }
  // Omit when unset so environments.ts derives it (private for imported VPCs).
  if (config.network.publicApiEndpoint !== undefined) {
    context.publicApiEndpoint = String(config.network.publicApiEndpoint);
  }
  // IAM conventions are opt-in: emit them only when set, so an environment that
  // wants neither passes no context and the aspect is not applied at all.
  if (config.deployment.iamNamePrefix) {
    context.iamNamePrefix = config.deployment.iamNamePrefix;
  }
  if (config.deployment.iamPermissionsBoundaryArn) {
    context.iamPermissionsBoundaryArn =
      config.deployment.iamPermissionsBoundaryArn;
  }
  return context;
}
