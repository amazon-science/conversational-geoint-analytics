/**
 * Tests for getEnvironmentConfig's environment-derived settings.
 *
 * Focus is `dbIamAuth`: it is the single source of truth for *which*
 * environments authenticate to the RDS Proxy with IAM tokens. The stack tests
 * hardcode `dbIamAuth` in their EnvironmentConfig literals, so they validate
 * synthesis *from* the flag but never the flag's derivation. A regression here
 * ships green and only surfaces as a wrong environment landing on password auth
 * (or a kill-switch that refuses to disable).
 */

import {
  getEnvironmentConfig,
  getEnvironmentTier,
  parseBooleanContext,
} from "../../lib/config/environments";

// Positional args after envName; irrelevant to the dbIamAuth derivation.
const ACCOUNT = "123456789012";
const REGION = "us-east-1";
const DOMAIN = "example.com";
const ZONE = "Z1234567890ABC";

function configFor(envName: string, dbIamAuthOverride?: boolean) {
  return getEnvironmentConfig(
    envName,
    ACCOUNT,
    REGION,
    DOMAIN,
    ZONE,
    undefined,
    dbIamAuthOverride
  );
}

describe("getEnvironmentConfig", () => {
  describe("dbIamAuth tier-derived defaults", () => {
    it("defaults on for integ", () => {
      expect(configFor("integ").dbIamAuth).toBe(true);
    });

    it.each(["review1", "review2", "review-mr-429", "review4"])(
      "defaults on for the %s review environment",
      (envName) => {
        expect(configFor(envName).dbIamAuth).toBe(true);
      }
    );

    it.each(["dev", "dev-alice", "dev-bob"])(
      "defaults off for the %s dev environment",
      (envName) => {
        expect(configFor(envName).dbIamAuth).toBe(false);
      }
    );

    it("defaults off for prod", () => {
      expect(configFor("prod").dbIamAuth).toBe(false);
    });

    it("needs the review-prefix check because review maps to the dev tier", () => {
      // If review envs mapped to their own tier, `startsWith("review")` would
      // be redundant. They don't — so removing it would silently turn IAM auth
      // off for every review environment.
      expect(getEnvironmentTier("review1")).toBe("dev");
      expect(getEnvironmentTier("dev-alice")).toBe("dev");
      // Same tier, opposite dbIamAuth — the prefix is load-bearing.
      expect(configFor("review1").dbIamAuth).toBe(true);
      expect(configFor("dev-alice").dbIamAuth).toBe(false);
    });
  });

  describe("declared tier (`tier:` in the deployment config)", () => {
    // An environment can run at another tier under its own name — a second
    // integration environment named for its owner. Its name alone would make it
    // dev: single-AZ, short retention, IAM database auth off.
    function declared(envName: string, tier?: string) {
      return getEnvironmentConfig(
        envName,
        ACCOUNT,
        REGION,
        DOMAIN,
        ZONE,
        undefined,
        undefined,
        {},
        {},
        {},
        tier
      );
    }

    it("gives a differently named environment integ's tier and its defaults", () => {
      const named = declared("dev-alice", "integ");
      const integ = configFor("integ");

      expect(named.tier).toBe("integ");
      expect(named.dbIamAuth).toBe(true);
      expect(named.dbMultiAz).toBe(integ.dbMultiAz);
      expect(named.dbAllocatedStorage).toBe(integ.dbAllocatedStorage);
      expect(named.dbBackupRetentionDays).toBe(integ.dbBackupRetentionDays);
      expect(named.logRetentionDays).toBe(integ.logRetentionDays);
      expect(named.dbMinCapacity).toBe(integ.dbMinCapacity);
    });

    it("leaves the name-derived tier alone when unset or empty", () => {
      expect(declared("dev-alice").tier).toBe("dev");
      expect(declared("dev-alice", "").tier).toBe("dev");
      expect(declared("integ").tier).toBe("integ");
      expect(declared("dev-alice").dbIamAuth).toBe(false);
    });

    it("can also declare a lower tier than the name implies", () => {
      expect(declared("integ", "dev").tier).toBe("dev");
      expect(declared("integ", "dev").dbIamAuth).toBe(false);
    });

    it("keeps IAM auth on for review environments whatever their tier", () => {
      expect(declared("review1", "dev").dbIamAuth).toBe(true);
    });

    it("refuses a tier that does not exist", () => {
      expect(() => getEnvironmentTier("dev-alice", "staging")).toThrow(
        /"staging" is not a known tier/
      );
    });
  });

  describe("dbIamAuth explicit override (cdk.json / -c kill-switch)", () => {
    it.each(["integ", "review1"])(
      "false forces IAM auth off for %s, which defaults on",
      (envName) => {
        expect(configFor(envName).dbIamAuth).toBe(true); // default
        expect(configFor(envName, false).dbIamAuth).toBe(false); // overridden
      }
    );

    it.each(["dev-alice", "prod"])(
      "true forces IAM auth on for %s, which defaults off",
      (envName) => {
        expect(configFor(envName).dbIamAuth).toBe(false); // default
        expect(configFor(envName, true).dbIamAuth).toBe(true); // overridden
      }
    );

    it("undefined falls through to the tier-derived default", () => {
      // `?? ` (not `||`) — so an explicit false must not be treated as unset.
      expect(configFor("integ", undefined).dbIamAuth).toBe(true);
      expect(configFor("dev", undefined).dbIamAuth).toBe(false);
    });
  });

  describe("parseBooleanContext (the shared on/off toggle coercion)", () => {
    // The SHIPPED parser app.ts routes every boolean toggle through (dbIamAuth,
    // dbProxyEnabled, createVpcEndpoints, publicApiEndpoint) — imported, not
    // mirrored, so drift in the coercion (`===` → `==`, added "1"/"0" handling)
    // fails here instead of leaving the real entrypoint uncovered. The dbIamAuth
    // kill-switch is the strictest consumer, so its behavior is exercised here.

    it("treats the string \"false\" as off, not as truthy", () => {
      // `-c dbIamAuth=false` arrives as the STRING "false", which is truthy.
      expect(parseBooleanContext("false")).toBe(false);
      expect(configFor("integ", parseBooleanContext("false")).dbIamAuth).toBe(false);
    });

    it("treats the string \"true\" as on", () => {
      expect(parseBooleanContext("true")).toBe(true);
      expect(configFor("dev", parseBooleanContext("true")).dbIamAuth).toBe(true);
    });

    it("accepts real booleans (cdk.json context)", () => {
      expect(parseBooleanContext(true)).toBe(true);
      expect(parseBooleanContext(false)).toBe(false);
    });

    it("leaves an absent context unset so the default applies", () => {
      expect(parseBooleanContext(undefined)).toBeUndefined();
      expect(configFor("integ", parseBooleanContext(undefined)).dbIamAuth).toBe(true);
    });

    it.each(["", "1", "0", "yes", "no", null])(
      "treats the unrecognized value %p as off, never as on",
      (ctx) => {
        // Anything that isn't "true"/true must not silently enable a toggle.
        expect(parseBooleanContext(ctx)).toBe(false);
      }
    );
  });

  describe("authProvider (identity overrides)", () => {
    // Config `identity.provider` -> CDK context `authProvider` -> here.
    // The default is cognito so every environment that predates the toggle
    // keeps its Cognito user pool.
    it("defaults to cognito when the config says nothing", () => {
      expect(configFor("dev").authProvider).toBe("cognito");
    });

    it.each(["keycloak", "cognito"] as const)("passes through %s", (provider) => {
      const c = getEnvironmentConfig(
        "dev",
        ACCOUNT,
        REGION,
        DOMAIN,
        ZONE,
        undefined,
        undefined,
        {},
        {},
        { authProvider: provider }
      );
      expect(c.authProvider).toBe(provider);
    });
  });

  describe("data-service + network overrides", () => {
    // These flow from the deployment config -> CDK context -> here -> the stacks.
    // The defaults must reproduce today's shipped infrastructure so an
    // environment that overrides nothing is unchanged.
    it("defaults reproduce today's managed-AWS infrastructure", () => {
      const c = configFor("integ");
      expect(c.databaseMode).toBe("aurora-serverless");
      expect(c.dbProxyEnabled).toBe(true);
      expect(c.cacheMode).toBe("serverless");
      expect(c.networkMode).toBe("create");
      expect(c.createVpcEndpoints).toBe(true);
    });

    it("applies data-service overrides", () => {
      const c = getEnvironmentConfig(
        "hardregion",
        ACCOUNT,
        REGION,
        DOMAIN,
        "",
        undefined,
        undefined,
        {
          databaseMode: "aurora-provisioned",
          dbProxyEnabled: false,
          dbInstanceClass: "db.r6g.xlarge",
          cacheMode: "node-based",
          cacheNodeType: "cache.r6g.large",
          cacheNodeCount: 3,
        }
      );
      expect(c.databaseMode).toBe("aurora-provisioned");
      expect(c.dbProxyEnabled).toBe(false);
      expect(c.dbProvisionedInstanceClass).toBe("db.r6g.xlarge");
      expect(c.cacheMode).toBe("node-based");
      expect(c.cacheNodeType).toBe("cache.r6g.large");
      expect(c.cacheNodeCount).toBe(3);
    });

    describe("Serverless v2 capacity resolution (config layer owns the default)", () => {
      // These were magic numbers computed inline in database-stack.ts; folded
      // into the config object so the stack reads a resolved value. Pin the
      // per-tier defaults + the review exception + the override here.
      it("resolves the tier default when no override is given", () => {
        expect(configFor("dev").dbMinCapacity).toBe(1);
        expect(configFor("dev").dbMaxCapacity).toBe(8);
        expect(configFor("integ").dbMinCapacity).toBe(2);
        expect(configFor("integ").dbMaxCapacity).toBe(8);
        expect(configFor("prod").dbMinCapacity).toBe(4);
        expect(configFor("prod").dbMaxCapacity).toBe(24);
      });

      it("gives review the integ floor, not dev's (review maps to dev tier)", () => {
        // Same review-maps-to-dev exception dbIamAuth makes — review runs
        // integ-scale pools, so it must not drop to dev's 1 ACU floor.
        expect(getEnvironmentTier("review3")).toBe("dev");
        expect(configFor("review3").dbMinCapacity).toBe(2);
        expect(configFor("review3").dbMaxCapacity).toBe(8);
      });

      it("lets a deployment config override win over the tier default", () => {
        const c = getEnvironmentConfig(
          "hardregion",
          ACCOUNT,
          REGION,
          DOMAIN,
          "",
          undefined,
          undefined,
          { dbMinCapacity: 6, dbMaxCapacity: 32 }
        );
        expect(c.dbMinCapacity).toBe(6);
        expect(c.dbMaxCapacity).toBe(32);
      });
    });

    it("applies network overrides, and lets NAT count override the tier", () => {
      const c = getEnvironmentConfig(
        "hardregion",
        ACCOUNT,
        REGION,
        DOMAIN,
        "",
        undefined,
        undefined,
        {},
        {
          networkMode: "import",
          vpcId: "vpc-abc",
          privateSubnetIds: ["s-1", "s-2"],
          publicSubnetIds: ["s-3"],
          natGateways: 2,
          createVpcEndpoints: false,
        }
      );
      expect(c.networkMode).toBe("import");
      expect(c.vpcId).toBe("vpc-abc");
      expect(c.privateSubnetIds).toEqual(["s-1", "s-2"]);
      expect(c.createVpcEndpoints).toBe(false);
      // NAT override beats the tier default.
      expect(c.natGateways).toBe(2);
    });

    describe("publicApiEndpoint derivation (the security-relevant default)", () => {
      // Mirrors the dbIamAuth pattern: this is the source of truth for whether
      // the EKS control-plane endpoint is public, so the stack doesn't hardcode
      // it. A regression that dropped the `!== "import"` clause would silently
      // expose the API endpoint for a BYO-VPC/locked-down env — the exact
      // posture this flag protects — while unit CI stayed green.
      function netCfg(
        overrides: Parameters<typeof getEnvironmentConfig>[8],
        env = "dev-region"
      ) {
        return getEnvironmentConfig(
          env,
          ACCOUNT,
          REGION,
          DOMAIN,
          "",
          undefined,
          undefined,
          {},
          overrides
        );
      }

      it("is private for an imported VPC (the constrained posture)", () => {
        expect(
          netCfg({ networkMode: "import", vpcId: "vpc-1" }).publicApiEndpoint
        ).toBe(false);
      });

      it("is public for a created-VPC dev/integ env (convenience)", () => {
        expect(netCfg({ networkMode: "create" }).publicApiEndpoint).toBe(true);
        expect(configFor("integ").publicApiEndpoint).toBe(true);
      });

      it("is private for prod even with a created VPC", () => {
        expect(configFor("prod").publicApiEndpoint).toBe(false);
      });

      it("lets an explicit value win over the derivation", () => {
        // Force private on a created dev VPC...
        expect(
          netCfg({ networkMode: "create", publicApiEndpoint: false })
            .publicApiEndpoint
        ).toBe(false);
        // ...and force public on an imported VPC.
        expect(
          netCfg({ networkMode: "import", vpcId: "v", publicApiEndpoint: true })
            .publicApiEndpoint
        ).toBe(true);
      });
    });

    it("derives the same edge shape the deployment config would", () => {
      // The two config entry points — a config file and cdk.json context — must
      // resolve to the same edge, because they call the same derivation. A second
      // derivation here is how they drifted before: this path ignored a TLS
      // secret entirely, so a config carrying only a secret name resolved to
      // "no TLS" and the ingress stack was skipped.
      // No zone, no cert -> no TLS on the plaintext port.
      expect(configForZone("").edge.termination).toBe("none");
      expect(configForZone("").edge.port).toBe(3000);
      // Zone present -> the load balancer terminates with an issued certificate.
      expect(configForZone("Z123").edge.termination).toBe("nlb");
      expect(configForZone("Z123").edge.certificateSource).toBe("acm-issued");
      expect(configForZone("Z123").edge.port).toBe(443);
      // Explicit arn -> the operator's certificate, regardless of the zone.
      const imported = getEnvironmentConfig(
        "e",
        ACCOUNT,
        REGION,
        DOMAIN,
        "Z123",
        undefined,
        undefined,
        {},
        { edge: { certificateArn: "arn:aws:acm:us-east-1:1:certificate/x" } }
      );
      expect(imported.edge.certificateSource).toBe("acm-imported");
    });

    it('defaults clusterAdminRoles to ["Admin"] so no env loses its admin', () => {
      // The last link in the no-accidental-lockout chain: every environment that
      // says nothing must still grant the default Admin role
      // cluster-admin on EKS, exactly as before the field existed.
      expect(configFor("integ").clusterAdminRoles).toEqual(["Admin"]);
      expect(configFor("prod").clusterAdminRoles).toEqual(["Admin"]);
    });

    it("takes an explicit clusterAdminRoles list verbatim", () => {
      // Replace, not merge: an operator naming their roles means those roles.
      const c = getEnvironmentConfig(
        "hardregion",
        ACCOUNT,
        REGION,
        DOMAIN,
        "",
        undefined,
        undefined,
        {},
        {},
        { clusterAdminRoles: ["Admin_EC2"] }
      );
      expect(c.clusterAdminRoles).toEqual(["Admin_EC2"]);
    });

    it("terminates at the load balancer for an environment with a zone", () => {
      // The CDK ingress stack reads this; unset must reproduce today's behavior.
      const c = configFor("integ");
      expect(c.edge.termination).toBe("nlb");
      expect(c.edge.tlsSecretName).toBe("");
      expect(c.edge.port).toBe(443);
    });

    it("applies an Envoy termination override with no hostname or zone", () => {
      const c = getEnvironmentConfig(
        "hardregion",
        ACCOUNT,
        REGION,
        "",
        "",
        undefined,
        undefined,
        {},
        { edge: { tls: "envoy", tlsSecretName: "fangorn-tls" } }  // pragma: allowlist secret
      );
      expect(c.edge.termination).toBe("envoy");
      expect(c.edge.tlsSecretName).toBe("fangorn-tls");
      expect(c.edge.port).toBe(443);
      expect(c.edge.hostname).toBe("");
    });

    it("fails at synth when Envoy termination names no secret", () => {
      // The Helm chart's `required` on the secret is a backstop that fires during
      // the deploy, inside a template render. This path must reject it earlier,
      // before any resource is synthesised, naming the field to set.
      expect(() =>
        getEnvironmentConfig(
          "hardregion",
          ACCOUNT,
          REGION,
          DOMAIN,
          "",
          undefined,
          undefined,
          {},
          { edge: { tls: "envoy" } }
        )
      ).toThrow(/edge\.tls: envoy requires edge\.tlsSecretName/);
    });
  });
});

/** Build a config with a specific hosted zone, everything else default. */
function configForZone(hostedZoneId: string) {
  return getEnvironmentConfig("e", ACCOUNT, REGION, DOMAIN, hostedZoneId);
}
