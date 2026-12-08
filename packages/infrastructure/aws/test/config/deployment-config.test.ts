/**
 * Tests for the deployment config surface — the single operator-facing file.
 *
 * Two things must hold, and neither is covered by the stack tests:
 *
 * 1. **Defaults reproduce today's behavior.** The `managed-aws` profile is what
 *    every existing environment runs. If a default drifts, a converted
 *    environment silently gets different infrastructure than it had.
 * 2. **An unimplemented option is refused, not ignored.** The schema names
 *    choices whose stack support has not landed. Silently accepting one would
 *    let an operator believe they deployed with (say) a bring-your-own VPC when
 *    the stack created its own — the exact failure this surface exists to
 *    prevent.
 *
 * The domain/certificate/DNS interaction gets the most attention because those
 * three are independent, derive from each other's absence, and are the fields
 * an operator standing up a new region is most likely to get wrong.
 */

import {
  CAPABILITIES,
  DeploymentConfigError,
  isIsolatedPartition,
  partitionForRegion,
  renderCdkContext,
  renderEnvContract,
  resolveDeploymentConfig,
} from "../../lib/config/deployment-config";
import { formatCdkContextArgs } from "../../lib/outputs/cdk-context-args";
import { readFileSync } from "fs";
import { resolve as resolvePath } from "path";

/** Minimum viable config — everything else is inherited. */
const MINIMAL = { environment: "my-region" } as const;
const DISCOVERED = { account: "123456789012", region: "us-east-1" };

function resolve(
  file: Parameters<typeof resolveDeploymentConfig>[0] = MINIMAL,
  discovered: { account?: string; region?: string } = DISCOVERED
) {
  return resolveDeploymentConfig(file, discovered);
}

describe("resolveDeploymentConfig", () => {
  describe("tier", () => {
    it("passes a declared tier through and leaves it unset otherwise", () => {
      expect(resolve({ environment: "dev-alice", tier: "integ" }).tier).toBe("integ");
      expect(resolve().tier).toBeUndefined();
    });

    it("refuses an unknown tier rather than deploying at the wrong size", () => {
      expect(() =>
        resolve({
          environment: "dev-alice",
          tier: "staging" as unknown as "integ",
        })
      ).toThrow(DeploymentConfigError);
    });
  });

  describe("required fields", () => {
    it("resolves from just an environment name plus discovery", () => {
      const config = resolve();
      expect(config.environment).toBe("my-region");
      expect(config.account).toBe("123456789012");
      expect(config.region).toBe("us-east-1");
      expect(config.profile).toBe("managed-aws");
    });

    it("refuses a config with no environment", () => {
      expect(() => resolve({})).toThrow(DeploymentConfigError);
      expect(() => resolve({})).toThrow(/environment is required/);
    });

    it("names the fix when the account cannot be resolved", () => {
      expect(() => resolve(MINIMAL, { region: "us-east-1" })).toThrow(
        /account could not be resolved.*get-caller-identity/s
      );
    });

    it("names the fix when the region cannot be resolved", () => {
      expect(() => resolve(MINIMAL, { account: "123456789012" })).toThrow(
        /region could not be resolved.*AWS_DEFAULT_REGION/s
      );
    });

    it("refuses an unknown profile and lists the real ones", () => {
      expect(() =>
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        resolve({ ...MINIMAL, profile: "highside" as any })
      ).toThrow(/not a known profile.*managed-aws.*self-contained/s);
    });
  });

  describe("explicit values beat discovery", () => {
    it("prefers the file's account and region", () => {
      const config = resolve({
        ...MINIMAL,
        account: "999988887777",
        region: "eu-west-1",
      });
      expect(config.account).toBe("999988887777");
      expect(config.region).toBe("eu-west-1");
    });
  });

  describe("managed-aws defaults reproduce how Fangorn ships today", () => {
    // Each assertion below corresponds to a resource that exists
    // unconditionally in the CDK stacks right now. A change here is a change
    // to what an existing environment would get after conversion.
    it.each([
      ["network.mode", (c: ReturnType<typeof resolve>) => c.network.mode, "create"],
      [
        "network.createVpcEndpoints",
        (c: ReturnType<typeof resolve>) => c.network.createVpcEndpoints,
        true,
      ],
      ["network.cidr", (c: ReturnType<typeof resolve>) => c.network.cidr, "10.0.0.0/16"],
      ["network.azCount", (c: ReturnType<typeof resolve>) => c.network.azCount, 3],
      [
        "database.mode",
        (c: ReturnType<typeof resolve>) => c.database.mode,
        "aurora-serverless",
      ],
      [
        "database.proxyEnabled",
        (c: ReturnType<typeof resolve>) => c.database.proxyEnabled,
        true,
      ],
      ["cache.mode", (c: ReturnType<typeof resolve>) => c.cache.mode, "serverless"],
      [
        "identity.provider",
        (c: ReturnType<typeof resolve>) => c.identity.provider,
        "cognito",
      ],
      [
        "connectors.externalDataEnabled",
        (c: ReturnType<typeof resolve>) => c.connectors.externalDataEnabled,
        true,
      ],
      [
        "storage.scopedCredentials",
        (c: ReturnType<typeof resolve>) => c.storage.scopedCredentials,
        false,
      ],
      ["edge.tls", (c: ReturnType<typeof resolve>) => c.edge.termination, "none"],
      [
        "deployment.synthesizer",
        (c: ReturnType<typeof resolve>) => c.deployment.synthesizer,
        "default",
      ],
      [
        "deployment.iamNamePrefix",
        (c: ReturnType<typeof resolve>) => c.deployment.iamNamePrefix,
        "",
      ],
      [
        "deployment.iamPermissionsBoundaryArn",
        (c: ReturnType<typeof resolve>) =>
          c.deployment.iamPermissionsBoundaryArn,
        "",
      ],
    ])("%s defaults to %p", (_label, read, expected) => {
      expect(read(resolve())).toBe(expected);
    });

    it("leaves sizing unset so the tier defaults own it", () => {
      // environments.ts derives instance class, capacity, and NAT count from
      // the tier. Defaulting them here too would create a second source of
      // truth that silently disagrees for prod.
      const config = resolve();
      expect(config.database.instanceClass).toBeUndefined();
      expect(config.database.minCapacity).toBeUndefined();
      expect(config.database.maxCapacity).toBeUndefined();
      expect(config.network.natGateways).toBeUndefined();
      expect(config.database.iamAuth).toBeUndefined();
    });

    it("keeps the cross-region inference profile as the default model", () => {
      expect(resolve().ai.modelId).toMatch(/^us\.anthropic\./);
      expect(resolve().ai.bedrockRegionScope).toBe("all-regions");
    });
  });

  describe("layering", () => {
    it("applies an override without disturbing its siblings", () => {
      const config = resolve({ ...MINIMAL, network: { azCount: 2 } });
      expect(config.network.azCount).toBe(2);
      // Untouched siblings still come from the profile.
      expect(config.network.cidr).toBe("10.0.0.0/16");
      expect(config.network.createVpcEndpoints).toBe(true);
    });

    it("treats an explicit YAML null as 'inherit', not as a value", () => {
      // `cidr:` with nothing after it parses to null. Letting that through
      // would blank a good default and fail deep inside CDK.
      const config = resolve({
        ...MINIMAL,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        network: { cidr: null as any, azCount: undefined as any },
      });
      expect(config.network.cidr).toBe("10.0.0.0/16");
      expect(config.network.azCount).toBe(3);
    });
  });

  describe("the edge block is the whole edge", () => {
    // One declaration, one derived shape. The derivation itself is covered in
    // edge.test.ts; these pin that the CONFIG FILE reaches it, and that the keys
    // it replaced are refused rather than silently ignored.

    it("serves on the load balancer address when no edge is declared", () => {
      const config = resolve();
      expect(config.edge.termination).toBe("none");
      expect(config.edge.hostname).toBe("");
      expect(config.edge.port).toBe(3000);
      // No hosted zone → nothing can write records, so DNS is the operator's.
      expect(config.edge.dnsMode).toBe("external");
    });

    it("issues and validates a certificate when a hosted zone is given", () => {
      const config = resolve({
        ...MINIMAL,
        edge: { tls: "nlb", hostname: "fangorn.example.com", hostedZoneId: "Z123" },
      });
      expect(config.edge.certificateSource).toBe("acm-issued");
      expect(config.edge.dnsMode).toBe("route53");
      expect(config.edge.port).toBe(443);
    });

    it("uses a supplied certificate as-is, with DNS elsewhere", () => {
      const config = resolve({
        ...MINIMAL,
        edge: {
          tls: "nlb",
          hostname: "fangorn.example.com",
          certificateArn: "arn:aws:acm:us-east-1:1:certificate/abc",
        },
      });
      expect(config.edge.certificateSource).toBe("acm-imported");
      expect(config.edge.certificateArn).toBe(
        "arn:aws:acm:us-east-1:1:certificate/abc"
      );
      expect(config.edge.hostedZoneId).toBe("");
      expect(config.edge.dnsMode).toBe("external");
    });

    it("terminates on 443 with no hostname and no DNS at all", () => {
      // A certificate of the operator's own, with no name for it. Both
      // termination points must reach 443 regardless of whether DNS exists.
      for (const edge of [
        {
          tls: "nlb" as const,
          certificateArn: "arn:aws:acm:us-east-1:1:certificate/x",
        },
        { tls: "envoy" as const, tlsSecretName: "fangorn-tls" },
      ]) {
        const config = resolve({ ...MINIMAL, edge });
        expect(config.edge.hostname).toBe("");
        expect(config.edge.port).toBe(443);
        expect(config.edge.dnsMode).toBe("external");
      }
    });

    it("honours an explicit dns over the derivation", () => {
      const config = resolve({
        ...MINIMAL,
        edge: {
          tls: "nlb",
          hostname: "fangorn.example.com",
          hostedZoneId: "Z123",
          dns: "external",
        },
      });
      expect(config.edge.dnsMode).toBe("external");
    });

    it("reports an incoherent edge as a config error, naming the field", () => {
      // edge.ts raises EdgeConfigError; the config surface must re-raise it as a
      // DeploymentConfigError so the generator prints the message instead of a
      // stack trace, and so _deploy-common.sh fails the deploy on it.
      expect(() => resolve({ ...MINIMAL, edge: { tls: "envoy" } })).toThrow(
        DeploymentConfigError
      );
      expect(() => resolve({ ...MINIMAL, edge: { tls: "envoy" } })).toThrow(
        /requires edge\.tlsSecretName/
      );
      expect(() => resolve({ ...MINIMAL, edge: { tls: "nlb" } })).toThrow(
        /needs a certificate/
      );
    });

    describe("the keys it replaced are refused, not ignored", () => {
      // A config still carrying `domain.name` would resolve to a no-TLS edge and
      // serve plain HTTP on a name the operator expected to be HTTPS. Failing
      // with the replacement printed is the only outcome that cannot be missed.
      const REPLACED = [
        { domain: { name: "fangorn.example.com" } },
        { domain: { hostedZoneId: "Z123" } },
        { domain: { dnsMode: "external" } },
        { certificate: { mode: "acm-issued" } },
        { certificate: { arn: "arn:aws:acm:us-east-1:1:certificate/x" } },
        { certificate: { termination: "envoy" } },
        { certificate: { secretName: "fangorn-tls" } },
        { certificate: { tlsPolicy: "ELBSecurityPolicy-X" } },
      ];

      it.each(REPLACED)("refuses %j", (legacy) => {
        expect(() => resolve({ ...MINIMAL, ...legacy } as never)).toThrow(
          DeploymentConfigError
        );
      });

      it("names the replacement key and shows the edge block to write", () => {
        let message = "";
        try {
          resolve({
            ...MINIMAL,
            domain: { name: "fangorn.example.com", hostedZoneId: "Z123" },
          } as never);
        } catch (err) {
          message = (err as Error).message;
        }
        expect(message).toContain("domain.name -> edge.hostname");
        expect(message).toContain("domain.hostedZoneId -> edge.hostedZoneId");
        expect(message).toContain("edge:");
        expect(message).toContain("tls: nlb");
      });
    });
  });

  describe("consistency checks catch what would fail mid-deploy", () => {
    it("refuses fewer than 2 AZs", () => {
      expect(() => resolve({ ...MINIMAL, network: { azCount: 1 } })).toThrow(
        /at least 2 availability zones/
      );
    });

    it("refuses an inverted capacity range", () => {
      expect(() =>
        resolve({ ...MINIMAL, database: { minCapacity: 8, maxCapacity: 2 } })
      ).toThrow(/exceeds/);
    });

    it("accepts a valid capacity range", () => {
      const config = resolve({
        ...MINIMAL,
        database: { minCapacity: 2, maxCapacity: 16 },
      });
      expect(config.database.minCapacity).toBe(2);
      expect(config.database.maxCapacity).toBe(16);
    });
  });

  describe("unimplemented options are refused with a plain-language reason", () => {
    // The whole point: an option the stacks cannot honour must fail at resolve
    // time. If one of these starts passing, the capability landed and its
    // CAPABILITIES entry should have moved to `supported` in the same change.
    // The third element is a substring the rejection must contain — described
    // in words, not a ticket number, since this runs where tickets don't exist.
    it.each([
      [
        // in-cluster Postgres is a Helm/PVC change, not the CDK topology work
        // that landed the managed alternatives — still gated.
        "database.mode: in-cluster",
        { ...MINIMAL, database: { mode: "in-cluster" as const } },
        "in-cluster Postgres",
      ],
      [
        // Same: in-cluster Valkey on a real cluster is a Helm change, unlike
        // the node-based managed group which is wired.
        "cache.mode: in-cluster",
        { ...MINIMAL, cache: { mode: "in-cluster" as const } },
        "in-cluster Valkey",
      ],
    ])("refuses %s, describing %s", (_label, file, description) => {
      expect(() => resolve(file)).toThrow(DeploymentConfigError);
      expect(() => resolve(file)).toThrow(new RegExp(description));
      // The message must also say what IS possible today, and carry no ticket
      // number (which would be meaningless in a deployed environment).
      expect(() => resolve(file)).toThrow(/Supported today/);
      expect(() => resolve(file)).not.toThrow(/#\d+/);
    });

    it("refuses a value that is not recognised at all", () => {
      expect(() =>
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        resolve({ ...MINIMAL, cache: { mode: "memcached" as any } })
      ).toThrow(/not a recognised value/);
    });

    it.each([
      ["database.mode: aurora-provisioned", { database: { mode: "aurora-provisioned" as const } }],
      ["database.proxyEnabled: false", { database: { proxyEnabled: false } }],
      ["cache.mode: node-based", { cache: { mode: "node-based" as const } }],
      [
        "network.mode: import",
        { network: { mode: "import" as const, vpcId: "vpc-1", privateSubnetIds: ["s-1"] } },
      ],
      ["network.createVpcEndpoints: false", { network: { createVpcEndpoints: false } }],
      [
        // A certificate the operator brought, terminated at the load balancer.
        "edge.tls: nlb with a supplied certificate",
        {
          edge: {
            tls: "nlb" as const,
            hostname: "x.example.com",
            certificateArn: "arn:aws:acm:us-east-1:1:certificate/abc",
          },
        },
      ],
      ["connectors.externalDataEnabled: false", { connectors: { externalDataEnabled: false } }],
      [
        // CLI-credentials synthesis is pure CDK app wiring, so it is honoured
        // the moment the toggle exists.
        "deployment.synthesizer: cli-credentials",
        { deployment: { synthesizer: "cli-credentials" as const } },
      ],
      [
        // No edge TLS is a real shape, not a degenerate one: it is what the
        // review fleet and local k3s run.
        "edge.tls: none",
        { edge: { tls: "none" as const } },
      ],
      [
        // Envoy termination is wired end to end (the ingress stack skips the ACM
        // certificate; the gateway chart grows an HTTPS 443 listener). A secret
        // is all it needs — no hostname, no zone, no ACM.
        "edge.tls: envoy",
        {
          edge: {
            tls: "envoy" as const,
            tlsSecretName: "fangorn-tls", // pragma: allowlist secret
          },
        },
      ],
      [
        // Scoping the Bedrock grant to a single region is one config-driven ARN
        // field in eks-stack.ts, so it resolves the moment the toggle exists.
        "ai.bedrockRegionScope: single-region",
        { ai: { bedrockRegionScope: "single-region" as const } },
      ],
      [
        // app.ts builds the Keycloak parameter stack instead of the Cognito
        // pool, and the deploy script exports the keycloak provider vars — so a
        // region without Cognito can now resolve a config.
        "identity.provider: keycloak",
        {
          identity: {
            provider: "keycloak" as const,
            keycloak: { url: "https://keycloak.example.com" },
          },
        },
      ],
    ])("now ACCEPTS %s (implemented by the data-service + network MRs)", (_label, override) => {
      // These moved from planned to supported when the CDK stacks learned to
      // honour them. If one starts throwing again, the stack support regressed
      // or CAPABILITIES drifted.
      expect(() => resolve({ ...MINIMAL, ...override })).not.toThrow();
    });

    it("reports EVERY unsatisfiable option in one run, not just the first", () => {
      // An operator in a constrained environment deviates on several axes at
      // once. One-violation-per-run makes them re-run repeatedly and, worse,
      // hides how far they actually are from a deployable config. These two are
      // the only options still gated (the in-cluster data-service pods).
      let message = "";
      try {
        resolve({
          ...MINIMAL,
          database: { mode: "in-cluster" },
          cache: { mode: "in-cluster" },
        });
      } catch (err) {
        message = (err as Error).message;
      }

      expect(message).toMatch(/2 options cannot be satisfied/);
      // Each one named in plain language — the specific capability, not a
      // ticket number.
      for (const phrase of ["in-cluster Postgres", "in-cluster Valkey"]) {
        expect(message).toContain(phrase);
      }
      // Rendered as a list, so it is readable in a terminal.
      expect(message.split("\n").filter((l) => l.trim().startsWith("- "))).toHaveLength(2);
    });

    it("reports a single violation without list formatting", () => {
      // One problem should read as one sentence, not a one-item bullet list.
      let message = "";
      try {
        resolve({ ...MINIMAL, database: { mode: "in-cluster" } });
      } catch (err) {
        message = (err as Error).message;
      }
      expect(message).not.toMatch(/options cannot be satisfied/);
      expect(message).toMatch(/^database\.mode/);
    });

    it("refuses network.mode: import with no vpcId to import", () => {
      // Ordering matters: the missing-vpcId message is more actionable than
      // the not-implemented one, but either is acceptable — what must NOT
      // happen is silently creating a VPC.
      expect(() =>
        resolve({ ...MINIMAL, network: { mode: "import" } })
      ).toThrow(DeploymentConfigError);
    });
  });

  describe("network placement (subnets and the edge)", () => {
    // Under an imported VPC the operator's subnet ids ARE the placement — the
    // CDK import performs no lookup, so nothing downstream can fill a gap in.
    // Every hole therefore has to be refused here, before a resource exists.
    const IMPORTED = {
      mode: "import" as const,
      vpcId: "vpc-0123456789abcdef0",
      privateSubnetIds: ["subnet-priv1", "subnet-priv2"],
      publicSubnetIds: ["subnet-pub1", "subnet-pub2"],
    };
    /** An imported-VPC env that HAS an edge, so the edge rules apply. */
    const WITH_EDGE = {
      ...MINIMAL,
      edge: {
        tls: "nlb" as const,
        hostname: "x.example.com",
        certificateArn: "arn:aws:acm:us-east-1:1:certificate/abc",
      },
    };

    it("defaults to an internet-facing load balancer with no pinned addresses", () => {
      const config = resolve();
      expect(config.edge.scheme).toBe("internet-facing");
      expect(config.edge.privateIps).toEqual([]);
    });

    it("refuses an imported VPC with no private subnets, naming what they are for", () => {
      // The deploy-breaking case: an empty list becomes an empty ElastiCache
      // subnet group, which CloudFormation rejects with nothing pointing here.
      expect(() =>
        resolve({
          ...MINIMAL,
          network: { ...IMPORTED, privateSubnetIds: [] },
        })
      ).toThrow(/network\.privateSubnetIds/);
      expect(() =>
        resolve({
          ...MINIMAL,
          network: { ...IMPORTED, privateSubnetIds: [] },
        })
      ).toThrow(/cache.*database.*cluster nodes/);
    });

    it("refuses an internet-facing edge with no public subnets to hold its EIPs", () => {
      // Resolving this would leave the environment with no stable addresses,
      // so it must fail here rather than publish an empty allocation.
      expect(() =>
        resolve({
          ...WITH_EDGE,
          network: { ...IMPORTED, publicSubnetIds: [] },
        })
      ).toThrow(/edge\.scheme: internet-facing requires/);
      expect(() =>
        resolve({
          ...WITH_EDGE,
          network: { ...IMPORTED, publicSubnetIds: [] },
        })
      ).toThrow(/edge\.scheme: internal/);
    });

    it("accepts an imported VPC with no public subnets when there is no edge", () => {
      // edge.tls: none means no ingress stack, so public subnets are not needed
      // and demanding them would reject a valid config.
      const config = resolve({
        ...MINIMAL,
        network: { ...IMPORTED, publicSubnetIds: [] },
      });
      expect(config.edge.termination).toBe("none");
      expect(config.network.publicSubnetIds).toEqual([]);
    });

    it("resolves an internal edge with pinned private addresses", () => {
      const config = resolve({
        ...MINIMAL,
        edge: {
          ...WITH_EDGE.edge,
          scheme: "internal",
          privateIps: ["10.0.10.20", "10.0.11.20"],
        },
        network: { ...IMPORTED, publicSubnetIds: [] },
      });
      expect(config.edge.scheme).toBe("internal");
      expect(config.edge.privateIps).toEqual(["10.0.10.20", "10.0.11.20"]);
    });

    it("refuses pinned addresses on an internet-facing edge, which ignores them", () => {
      expect(() =>
        resolve({
          ...MINIMAL,
          edge: { ...WITH_EDGE.edge, privateIps: ["10.0.10.20"] },
          network: IMPORTED,
        })
      ).toThrow(/edge\.privateIps only applies to edge\.scheme: internal/);
    });

    it("refuses an address that is not an IPv4 address", () => {
      expect(() =>
        resolve({
          ...MINIMAL,
          edge: {
            ...WITH_EDGE.edge,
            scheme: "internal",
            privateIps: ["10.0.10.20", "10.0.300.1"],
          },
          network: IMPORTED,
        })
      ).toThrow(/not IPv4 addresses: 10\.0\.300\.1/);
    });

    it("refuses fewer addresses than subnets, since the rest stay dynamic", () => {
      expect(() =>
        resolve({
          ...MINIMAL,
          edge: {
            ...WITH_EDGE.edge,
            scheme: "internal",
            privateIps: ["10.0.10.20"],
          },
          network: IMPORTED,
        })
      ).toThrow(/1 address\(es\) but network\.privateSubnetIds has 2 subnet\(s\)/);
    });

    it("emits the placement as part of the ONE edge document", () => {
      const file = {
        ...MINIMAL,
        edge: {
          ...WITH_EDGE.edge,
          scheme: "internal" as const,
          privateIps: ["10.0.10.20", "10.0.11.20"],
        },
        network: { ...IMPORTED, publicSubnetIds: [] },
      };
      // The shell contract, for preflight's account probe: the scheme and the
      // addresses are FIELDS of FANGORN_EDGE, not variables of their own.
      const contract = renderEnvContract(resolve(file));
      expect(JSON.parse(contract.FANGORN_EDGE)).toMatchObject({
        termination: "nlb",
        scheme: "internal",
        privateIps: ["10.0.10.20", "10.0.11.20"],
      });
      expect(Object.keys(contract).filter((key) => key.includes("LB_"))).toEqual(
        []
      );
      // ...and CDK context, for the stacks that place the resources.
      const context = renderCdkContext(resolve(file));
      expect(context.edgeScheme).toBe("internal");
      expect(context.edgePrivateIps).toBe("10.0.10.20,10.0.11.20");
    });

    it("carries the edge ACL as a field of the ONE edge document", () => {
      const file = {
        ...MINIMAL,
        edge: { ...WITH_EDGE.edge, sourceRanges: ["10.0.0.0/8", "203.0.113.7/32"] },
      };
      const contract = renderEnvContract(resolve(file));
      expect(JSON.parse(contract.FANGORN_EDGE).sourceRanges).toEqual([
        "10.0.0.0/8",
        "203.0.113.7/32",
      ]);
      expect(
        Object.keys(contract).filter((k) => k.includes("SOURCE_RANGES"))
      ).toEqual([]);
      const context = renderCdkContext(resolve(file));
      expect(context.edgeSourceRanges).toBe("10.0.0.0/8,203.0.113.7/32");
    });

    it("infers no ACL default from the partition — an isolated one included", () => {
      const iso = resolve({ ...MINIMAL, region: "us-iso-east-1" });
      expect(iso.partition).toBe("aws-iso");
      expect(iso.edge.sourceRanges).toEqual([]);
      expect(JSON.parse(renderEnvContract(iso).FANGORN_EDGE).sourceRanges).toEqual(
        []
      );
    });

    it("rejects a malformed source range at the config boundary", () => {
      expect(() =>
        resolve({ ...MINIMAL, edge: { sourceRanges: ["10.0.0.0"] } })
      ).toThrow(/IPv4 CIDR/);
    });
  });

  describe("isIsolatedPartition", () => {
    // One substring test recognises either spelling, so callers may pass the
    // region they hold or the partition they derived. Gates whether a resource
    // naming a commercial-partition principal is built at all.
    it.each(["us-iso-east-1", "us-isob-east-1", "aws-iso", "aws-iso-b"])(
      "recognises %s as isolated",
      (value) => {
        expect(isIsolatedPartition(value)).toBe(true);
      }
    );

    it.each(["us-east-1", "eu-west-2", "us-gov-west-1", "aws", "aws-us-gov"])(
      "does not treat %s as isolated",
      (value) => {
        expect(isIsolatedPartition(value)).toBe(false);
      }
    );

    it("agrees with the partition the region derivation produces", () => {
      // The two spellings must not disagree, or a caller holding one would gate
      // differently from a caller holding the other.
      for (const region of ["us-iso-east-1", "us-isob-east-1", "us-east-1"]) {
        expect(isIsolatedPartition(region)).toBe(
          isIsolatedPartition(partitionForRegion(region))
        );
      }
    });
  });

  describe("Envoy TLS termination", () => {
    // The load balancer passes TLS through and Envoy terminates it, presenting an
    // operator-supplied in-cluster secret — so the private key never enters AWS.
    const ENVOY = {
      ...MINIMAL,
      edge: {
        tls: "envoy" as const,
        hostname: "x.example.com",
        tlsSecretName: "fangorn-tls",
      },
    };

    it("resolves to an in-cluster certificate on 443", () => {
      const c = resolve(ENVOY);
      expect(c.edge.termination).toBe("envoy");
      expect(c.edge.tlsSecretName).toBe("fangorn-tls");
      expect(c.edge.certificateSource).toBe("in-cluster-secret");
      expect(c.edge.port).toBe(443);
    });

    it("requires the TLS secret name", () => {
      expect(() =>
        resolve({ ...MINIMAL, edge: { tls: "envoy", hostname: "x.example.com" } })
      ).toThrow(/requires edge\.tlsSecretName/);
    });

    it("does NOT require a hostname", () => {
      // A bring-your-own-DNS environment declares no hostname and must still
      // resolve, so nothing here may require one.
      const c = resolve({
        ...MINIMAL,
        edge: { tls: "envoy", tlsSecretName: "fangorn-tls" },
      });
      expect(c.edge.hostname).toBe("");
      expect(c.edge.port).toBe(443);
    });

    it("does not require an ACM arn (the load balancer holds no cert)", () => {
      expect(() => resolve(ENVOY)).not.toThrow();
    });

    it("rejects an ACM arn alongside it (the load balancer terminates nothing)", () => {
      expect(() =>
        resolve({
          ...MINIMAL,
          edge: {
            tls: "envoy",
            tlsSecretName: "fangorn-tls",
            certificateArn: "arn:aws:acm:us-east-1:1:certificate/x",
          },
        })
      ).toThrow(DeploymentConfigError);
    });
  });

  describe("self-contained profile", () => {
    // Every option this profile selects is currently gated, so resolving it is
    // expected to fail until MRs 2-4 land. Asserting THAT is what stops the
    // template from advertising a working profile that isn't.
    it("is refused today", () => {
      expect(() => resolve({ ...MINIMAL, profile: "self-contained" })).toThrow(
        DeploymentConfigError
      );
    });

    it("asks for the network it cannot infer before citing unbuilt features", () => {
      // The profile imports a VPC, and only the operator knows which one — that
      // is a durable requirement, not a "not yet implemented" state, so it is
      // the more useful thing to say first.
      expect(() => resolve({ ...MINIMAL, profile: "self-contained" })).toThrow(
        /requires network.vpcId/
      );
    });

    it("names the unbuilt capabilities once the durable inputs are supplied", () => {
      // The profile terminates TLS at Envoy and imports a VPC, so it needs the
      // network + the TLS secret (durable inputs only the operator knows) before
      // the not-yet-implemented capabilities become the thing to report.
      expect(() =>
        resolve({
          ...MINIMAL,
          profile: "self-contained",
          network: {
            vpcId: "vpc-123",
            privateSubnetIds: ["s-1"],
            publicSubnetIds: ["s-2"],
          },
          edge: { tlsSecretName: "fangorn-tls" },
        })
      ).toThrow(/in-cluster Postgres|in-cluster Valkey|Keycloak/);
    });
  });

  describe("identity provider (cognito vs keycloak)", () => {
    const keycloak = (kc: Record<string, string>) =>
      resolve({ ...MINIMAL, identity: { provider: "keycloak", keycloak: kc } });

    it("defaults to cognito with no keycloak url required", () => {
      const c = resolve(MINIMAL);
      expect(c.identity.provider).toBe("cognito");
      expect(c.identity.keycloak.url).toBe("");
    });

    it("refuses keycloak with no url, naming the field and the secret handling", () => {
      // An empty url resolves green then breaks every login at runtime (the UI
      // gets an empty issuer), so it must fail before anything is created.
      expect(() => resolve({ ...MINIMAL, identity: { provider: "keycloak" } })).toThrow(
        /identity\.provider: keycloak requires identity\.keycloak\.url/
      );
      // And it must not invite the operator to put a credential in the file.
      expect(() => resolve({ ...MINIMAL, identity: { provider: "keycloak" } })).toThrow(
        /client SECRET is not configured here/
      );
    });

    it("keeps the realm/clientId defaults when the config sets only url", () => {
      // The merge is shallow by design, so a nested override must not wipe its
      // siblings — setting only `url` previously dropped realm + clientId.
      const c = keycloak({ url: "https://kc.example.com" });
      expect(c.identity.keycloak).toEqual({
        url: "https://kc.example.com",
        realm: "fangorn",
        clientId: "fangorn-ui",
      });
    });

    it("passes through an explicit realm and clientId", () => {
      const c = keycloak({
        url: "https://kc.example.com",
        realm: "gov",
        clientId: "fangorn-web",
      });
      expect(c.identity.keycloak.realm).toBe("gov");
      expect(c.identity.keycloak.clientId).toBe("fangorn-web");
    });
  });
});

describe("partitionForRegion", () => {
  // Must agree with the same derivation in scripts/_deploy-common.sh; a
  // disagreement produces IAM role ARNs in the wrong partition.
  it.each([
    ["us-east-1", "aws"],
    ["eu-west-1", "aws"],
    ["ap-southeast-2", "aws"],
    ["us-gov-west-1", "aws-us-gov"],
    ["us-gov-east-1", "aws-us-gov"],
    ["us-iso-east-1", "aws-iso"],
    ["us-isob-east-1", "aws-iso-b"],
  ])("maps %s to the %s partition", (region, partition) => {
    expect(partitionForRegion(region)).toBe(partition);
  });

  it("prefers an explicitly configured partition", () => {
    const config = resolveDeploymentConfig(
      { ...MINIMAL, partition: "aws-iso-f" },
      DISCOVERED
    );
    expect(config.partition).toBe("aws-iso-f");
  });

  it("derives the partition from the region when unset", () => {
    const config = resolveDeploymentConfig(MINIMAL, {
      account: "123456789012",
      region: "us-gov-west-1",
    });
    expect(config.partition).toBe("aws-us-gov");
  });
});

describe("renderEnvContract", () => {
  it("emits the variables the deploy scripts and envsubst consume", () => {
    const contract = renderEnvContract(resolve());
    // These four are load-bearing: clusters/*/**.yaml placeholders expand from
    // them, so a rename here breaks every overlay.
    expect(contract).toMatchObject({
      TARGET: "my-region",
      AWS_ACCOUNT: "123456789012",
      AWS_DEFAULT_REGION: "us-east-1",
      AWS_PARTITION: "aws",
    });
  });

  describe("FANGORN_DB_IAM_AUTH follows a declared tier", () => {
    it("is on for a non-integ name on the integ tier, off when it is undeclared", () => {
      expect(
        renderEnvContract(resolve({ environment: "dev-alice", tier: "integ" }))
          .FANGORN_DB_IAM_AUTH
      ).toBe("true");
      expect(
        renderEnvContract(resolve({ environment: "dev-alice" })).FANGORN_DB_IAM_AUTH
      ).toBe("false");
    });
  });

  describe("FANGORN_DB_IAM_AUTH", () => {
    // The offline preflight render (helm/render_invariants.py) has no SSM, so
    // this is its only way to know which topology's ExternalSecrets the deploy
    // would apply. It must agree with what DatabaseStack publishes: the tier
    // rule unless the config overrides it, and never on without the proxy.
    it("follows the tier rule when the config leaves iamAuth unset", () => {
      expect(renderEnvContract(resolve({ environment: "integ" })).FANGORN_DB_IAM_AUTH).toBe(
        "true"
      );
      expect(
        renderEnvContract(resolve({ environment: "review-mr-123" })).FANGORN_DB_IAM_AUTH
      ).toBe("true");
      expect(renderEnvContract(resolve({ environment: "prod" })).FANGORN_DB_IAM_AUTH).toBe(
        "false"
      );
      expect(renderEnvContract(resolve()).FANGORN_DB_IAM_AUTH).toBe("false");
    });

    it("lets the config override the tier rule in both directions", () => {
      expect(
        renderEnvContract(resolve({ environment: "integ", database: { iamAuth: false } }))
          .FANGORN_DB_IAM_AUTH
      ).toBe("false");
      expect(
        renderEnvContract(resolve({ ...MINIMAL, database: { iamAuth: true } }))
          .FANGORN_DB_IAM_AUTH
      ).toBe("true");
    });

    it("is false without the proxy — there is nothing to IAM-authenticate to", () => {
      expect(
        renderEnvContract(
          resolve({ environment: "integ", database: { proxyEnabled: false } })
        ).FANGORN_DB_IAM_AUTH
      ).toBe("false");
    });
  });

  it("never emits the string 'undefined' as a value", () => {
    // A literal "undefined" reaching a DSN or the chart would be consumed as a
    // real value.
    for (const value of Object.values(renderEnvContract(resolve()))) {
      expect(value).not.toBe("undefined");
    }
  });

  it("emits the scoped-credentials flag off by default", () => {
    expect(renderEnvContract(resolve()).FANGORN_STORAGE_SCOPED_CREDENTIALS).toBe("false");
  });

  it("accepts scoped credentials on and emits the flag", () => {
    const config = resolve({ ...MINIMAL, storage: { scopedCredentials: true } });
    expect(renderEnvContract(config).FANGORN_STORAGE_SCOPED_CREDENTIALS).toBe("true");
  });

  it("emits ONLY keys the scripts/Helm actually consume (no dead exports)", () => {
    // The contract's contract: every key has a live consumer, so a reader can
    // trust that anything present matters. Topology (db/cache/network/cert mode,
    // identity, dns) is a STACK input and rides renderCdkContext instead — it
    // must NOT leak into the shell contract as an inert export.
    const keys = Object.keys(renderEnvContract(resolve())).sort();
    expect(keys).toEqual(
      [
        "AWS_ACCOUNT",
        "AWS_DEFAULT_REGION",
        "AWS_PARTITION",
        "FANGORN_CA_BUNDLE_SECRET",
        "FANGORN_CERTIFICATE_ARN",
        "FANGORN_CONNECTORS_EXTERNAL",
        "FANGORN_DB_IAM_AUTH",
        "FANGORN_DB_PROXY_ENABLED",
        "FANGORN_DOMAIN_NAME",
        "FANGORN_STORAGE_SCOPED_CREDENTIALS",
        // One document carrying the whole edge — including the placement
        // preflight proves against the account: whether the imported subnets are
        // the right KIND for the scheme, and whether each pinned address sits
        // inside one of them. There are deliberately no FANGORN_LB_* scalars
        // beside it restating fields it already has.
        "FANGORN_EDGE",
        "FANGORN_MODEL_ID",
        "FANGORN_PRIVATE_SUBNET_IDS",
        "FANGORN_PUBLIC_SUBNET_IDS",
        "FANGORN_SYNTHESIZER",
        "FANGORN_VPC_CIDR",
        "FANGORN_VPC_ID",
        "TARGET",
      ].sort()
    );
  });

  it("emits imported network identifiers so preflight can probe them", () => {
    // The imported-VPC path uses fromVpcAttributes (no lookup), so preflight
    // needs the ids in the contract to describe them against the account before
    // any resource is created. Comma-joined for the shell.
    const contract = renderEnvContract(
      resolve({
        ...MINIMAL,
        network: {
          mode: "import",
          vpcId: "vpc-abc",
          privateSubnetIds: ["subnet-1", "subnet-2"],
          publicSubnetIds: ["subnet-3"],
        },
      })
    );
    expect(contract.FANGORN_VPC_ID).toBe("vpc-abc");
    expect(contract.FANGORN_PRIVATE_SUBNET_IDS).toBe("subnet-1,subnet-2");
    expect(contract.FANGORN_PUBLIC_SUBNET_IDS).toBe("subnet-3");
  });

  it("emits the declared VPC CIDR so preflight can check an imported VPC holds it", () => {
    // The import path passes network.cidr to fromVpcAttributes without a
    // lookup, so the contract carries it for _preflight.sh to compare against
    // the VPC's associated CIDR blocks.
    const contract = renderEnvContract(
      resolve({
        ...MINIMAL,
        network: {
          mode: "import",
          vpcId: "vpc-abc",
          privateSubnetIds: ["subnet-1", "subnet-2"],
          publicSubnetIds: [],
          cidr: "172.31.0.0/16",
        },
      })
    );
    expect(contract.FANGORN_VPC_CIDR).toBe("172.31.0.0/16");
  });

  it("emits empty network identifiers for a created VPC (nothing to probe)", () => {
    // create mode owns no pre-existing ids; the keys are present but empty so
    // the preflight probe is a clean no-op rather than describing a bogus id.
    const contract = renderEnvContract(resolve());
    expect(contract.FANGORN_VPC_ID).toBe("");
    expect(contract.FANGORN_PRIVATE_SUBNET_IDS).toBe("");
    expect(contract.FANGORN_PUBLIC_SUBNET_IDS).toBe("");
  });

  it("emits the synthesizer so the bootstrap probe reads the real axis", () => {
    // managed-aws defaults to the bootstrap synthesizer...
    expect(renderEnvContract(resolve()).FANGORN_SYNTHESIZER).toBe("default");
    // ...but it is independently overridable, and the contract must carry the
    // override (not the profile) — preflight's CDK-bootstrap probe gates on it.
    const overridden = renderEnvContract(
      resolve({ ...MINIMAL, deployment: { synthesizer: "cli-credentials" } })
    );
    expect(overridden.FANGORN_SYNTHESIZER).toBe("cli-credentials");
  });

  it("emits the CA bundle secret name for the chart to mount", () => {
    // Empty by default — pods use their image's default trust store.
    expect(renderEnvContract(resolve()).FANGORN_CA_BUNDLE_SECRET).toBe("");
    // Set in the deployment config for a private-CA region → the chart mounts it into
    // every pod (global.caBundle.secretName). One config line, no raw Helm value.
    const withCa = renderEnvContract(
      resolve({ ...MINIMAL, trust: { caBundleSecretName: "region-ca" } })  // pragma: allowlist secret
    );
    expect(withCa.FANGORN_CA_BUNDLE_SECRET).toBe("region-ca");
  });
});

describe("renderCdkContext", () => {
  it("emits a declared tier for the CDK app, and no tier key when unset", () => {
    expect(renderCdkContext(resolve({ environment: "dev-alice", tier: "integ" })).tier).toBe(
      "integ"
    );
    expect(renderCdkContext(resolve())).not.toHaveProperty("tier");
  });

  it("emits the context keys the CDK app reads", () => {
    const context = renderCdkContext(resolve());
    expect(context).toMatchObject({
      environment: "my-region",
      account: "123456789012",
      region: "us-east-1",
    });
  });

  it("does NOT emit Helm-only keys (they ride the env-contract, not CDK)", () => {
    // dnsMode / modelId are consumed by Helm/DNS, not by any CDK stack —
    // emitting them here would be dead context an operator can't trust. Keep the
    // two renderers' outputs to what each consumer reads.
    const context = renderCdkContext(resolve());
    expect(context).not.toHaveProperty("dnsMode");
    expect(context).not.toHaveProperty("modelId");
    // The identity provider IS read by the CDK app, but under the key the app
    // reads (`authProvider`) — not under its config-side name.
    expect(context).not.toHaveProperty("identityProvider");
    expect(context.authProvider).toBe("cognito");
  });

  it("emits clusterAdminRoles as a comma-joined list, and nothing when unset", () => {
    // The full chain matters and is easy to break in the middle: config file →
    // resolved config → context string → app.ts comma-split → EKS access entries.
    // eks-stack.test.ts builds its config with makeEnvConfig, so it bypasses
    // everything left of the access entries.
    const explicit = renderCdkContext(
      resolve({
        ...MINIMAL,
        identity: {
          provider: "cognito",
          clusterAdminRoles: ["Admin", "Admin_EC2"],
        },
      })
    );
    expect(explicit.clusterAdminRoles).toBe("Admin,Admin_EC2");

    // Unset → empty string, which formatCdkContextArgs drops, so CDK never sees
    // the key and falls back to ["Admin"]. THIS is the no-accidental-lockout
    // invariant: if an empty list ever reached CDK as `-c clusterAdminRoles=`,
    // a fresh cluster would have no human admin at all.
    expect(renderCdkContext(resolve()).clusterAdminRoles).toBe("");
  });

  it("drops an unset clusterAdminRoles from the -c args (no lockout)", () => {
    // The other half of the invariant above, asserted on the real formatter
    // rather than assumed: an empty value must not become `-c key=`.
    const args = formatCdkContextArgs(renderCdkContext(resolve()));
    expect(args).not.toContain("clusterAdminRoles");

    const withRoles = formatCdkContextArgs(
      renderCdkContext(
        resolve({
          ...MINIMAL,
          identity: { provider: "cognito", clusterAdminRoles: ["Admin_EC2"] },
        })
      )
    );
    expect(withRoles).toContain("-c 'clusterAdminRoles=Admin_EC2'");
  });

  it("parses clusterAdminRoles context through parseIdList, not an inline split", () => {
    // The last untested seam in the no-lockout chain, and it WAS broken: an
    // inline `.split(",").filter(Boolean)` turns `-c clusterAdminRoles=` into
    // [], which getEnvironmentConfig's `?? ["Admin"]` treats as SET — synthesising
    // a cluster with ZERO admin access entries. parseIdList returns undefined for
    // blank input, so the default survives. Asserted on the source because the
    // bug lives in which parser app.ts chose, not in either parser's behavior.
    const app = readFileSync(
      resolvePath(__dirname, "../../bin/app.ts"),
      "utf-8"
    );
    expect(app).toMatch(
      /clusterAdminRoles:\s*parseIdList\(app\.node\.tryGetContext\("clusterAdminRoles"\)\)/
    );
    // Guard the specific regression: a hand-rolled split reintroduces the lockout.
    const inlineSplit = /tryGetContext\("clusterAdminRoles"\)[^)]*\)\s*\??\.split/;
    expect(app).not.toMatch(inlineSplit);
  });

  it("emits the keycloak connection details only for a keycloak environment", () => {
    // A cognito env must pass no keycloak context at all — the Keycloak stack is
    // not built for it, so those keys would be dead context.
    const cognito = renderCdkContext(resolve());
    expect(cognito).not.toHaveProperty("keycloakUrl");
    expect(cognito).not.toHaveProperty("keycloakRealm");
    expect(cognito).not.toHaveProperty("keycloakClientId");

    const kc = renderCdkContext(
      resolve({
        ...MINIMAL,
        identity: {
          provider: "keycloak",
          keycloak: { url: "https://kc.example.com", realm: "gov" },
        },
      })
    );
    expect(kc.authProvider).toBe("keycloak");
    expect(kc.keycloakUrl).toBe("https://kc.example.com");
    expect(kc.keycloakRealm).toBe("gov");
    expect(kc.keycloakClientId).toBe("fangorn-ui");
  });

  it("omits inherited sizing so the tier defaults still apply", () => {
    const context = renderCdkContext(resolve());
    expect(context).not.toHaveProperty("natGateways");
    expect(context).not.toHaveProperty("dbIamAuth");
    expect(context).not.toHaveProperty("dbInstanceClass");
    // publicApiEndpoint is derived in environments.ts (private for imported
    // VPCs); emitting it here would override that derivation, so an unset config
    // must omit it — same omit-when-undefined contract as dbIamAuth.
    expect(context).not.toHaveProperty("publicApiEndpoint");
    for (const value of Object.values(context)) {
      expect(value).not.toBe("undefined");
    }
  });

  it("emits publicApiEndpoint only when the operator set it explicitly", () => {
    const off = renderCdkContext(
      resolve({ ...MINIMAL, network: { publicApiEndpoint: false } })
    );
    expect(off.publicApiEndpoint).toBe("false");
    const on = renderCdkContext(
      resolve({ ...MINIMAL, network: { publicApiEndpoint: true } })
    );
    expect(on.publicApiEndpoint).toBe("true");
  });

  it("includes sizing that was set explicitly", () => {
    const context = renderCdkContext(
      resolve({
        ...MINIMAL,
        network: { natGateways: 3 },
        database: { instanceClass: "r6g.large", minCapacity: 4 },
      })
    );
    expect(context.natGateways).toBe("3");
    expect(context.dbInstanceClass).toBe("r6g.large");
    expect(context.dbMinCapacity).toBe("4");
  });

  it("passes dbIamAuth as a string the existing parser understands", () => {
    // app.ts routes this through parseBooleanContext, which compares against
    // the STRING "true" — so the rendering has to stay a lowercase string.
    expect(
      renderCdkContext(resolve({ ...MINIMAL, database: { iamAuth: false } }))
        .dbIamAuth
    ).toBe("false");
  });

  it("emits cache node sizing so a node-based cache is not silently defaulted", () => {
    // Regression: these were dropped, so a node-based cache deployed the
    // hardcoded default node type instead of the operator's choice.
    // (node-based itself is validated elsewhere; here we only check the render
    // carries the sizing through.)
    const context = renderCdkContext(
      resolve({ ...MINIMAL, cache: { nodeType: "cache.r6g.large", nodeCount: 3 } })
    );
    expect(context.cacheNodeType).toBe("cache.r6g.large");
    expect(context.cacheNodeCount).toBe("3");
  });

  it("emits databaseMode, dbProxyEnabled, and cacheMode — the keys app.ts reads", () => {
    // These are what make the deployment config actually drive the stacks; if a rename
    // drops one, the deploy silently falls back to the serverless default.
    const context = renderCdkContext(resolve());
    expect(context.databaseMode).toBe("aurora-serverless");
    expect(context.dbProxyEnabled).toBe("true");
    expect(context.cacheMode).toBe("serverless");
  });

  it("emits imported subnet ids as comma-joined strings for app.ts to split", () => {
    const context = renderCdkContext(
      resolve({
        ...MINIMAL,
        network: {
          mode: "import",
          vpcId: "vpc-1",
          privateSubnetIds: ["subnet-a", "subnet-b"],
          publicSubnetIds: ["subnet-c"],
        },
      })
    );
    expect(context.privateSubnetIds).toBe("subnet-a,subnet-b");
    expect(context.publicSubnetIds).toBe("subnet-c");
  });

  it("always emits synthesizer and edgeTls — app.ts reads them every deploy", () => {
    // formatCdkContextArgs drops empty values, so edgeTls must never be empty:
    // it is what tells app.ts whether to build the ingress stack at all, and a
    // dropped key would send it back to guessing from the presence of a zone.
    const context = renderCdkContext(resolve());
    expect(context.synthesizer).toBe("default");
    expect(context.edgeTls).toBe("none");
  });

  it("carries the Envoy termination + secret through to the stacks", () => {
    const context = renderCdkContext(
      resolve({ ...MINIMAL, edge: { tls: "envoy", tlsSecretName: "fangorn-tls" } })
    );
    expect(context.edgeTls).toBe("envoy");
    expect(context.edgeTlsSecretName).toBe("fangorn-tls");
    // No ACM certificate exists in this shape, so no ARN may be implied.
    expect(context.edgeCertificateArn).toBe("");
  });

  it("reads every edge context key it emits, by the exact name (no silent typo)", () => {
    // Derived from what renderCdkContext emits, not a maintained list: a dropped
    // edge key is silent, and edgeSourceRanges is the one whose omission fails
    // OPEN (resolves to [] → the load balancer answers every source). Asserted on
    // the source, like clusterAdminRoles above. Two edge-derived keys do not
    // start with "edge" (domainName, hostedZoneId), so a plain prefix filter
    // would miss them; include them explicitly and assert the EXACT count, so a
    // new edge key cannot slip in uncovered.
    const app = readFileSync(resolvePath(__dirname, "../../bin/app.ts"), "utf-8");
    const nonPrefixedEdgeKeys = ["domainName", "hostedZoneId"];
    const emitted = Object.keys(renderCdkContext(resolve())).filter(
      (k) => k.startsWith("edge") || nonPrefixedEdgeKeys.includes(k)
    );
    expect(emitted).toHaveLength(9);
    for (const key of emitted) {
      expect(app).toMatch(new RegExp(`tryGetContext\\("${key}"\\)`));
    }
  });

  it("omits the IAM conventions when unset so the aspect is not applied", () => {
    // app.ts only adds the IamConventions aspect when a prefix or boundary is
    // present. Emitting an empty value would apply a no-op aspect and, worse,
    // suggest the environment opted in when it did not.
    const context = renderCdkContext(resolve());
    expect(context).not.toHaveProperty("iamNamePrefix");
    expect(context).not.toHaveProperty("iamPermissionsBoundaryArn");
  });

  it("emits the IAM conventions when the operator sets them", () => {
    const context = renderCdkContext(
      resolve({
        ...MINIMAL,
        deployment: {
          iamNamePrefix: "restricted-",
          iamPermissionsBoundaryArn:
            "arn:aws:iam::123456789012:policy/Boundary",
        },
      })
    );
    expect(context.iamNamePrefix).toBe("restricted-");
    expect(context.iamPermissionsBoundaryArn).toBe(
      "arn:aws:iam::123456789012:policy/Boundary"
    );
  });
});

describe("CAPABILITIES", () => {
  it("never lists a value as both supported and planned", () => {
    // A value in both would make the gate's behaviour depend on check order.
    for (const [key, capability] of Object.entries(CAPABILITIES)) {
      for (const supported of capability.supported) {
        expect(Object.keys(capability.planned)).not.toContain(
          `${key}:${supported}`.split(":")[1]
        );
      }
    }
  });

  it("describes every planned value in plain language, with no ticket number", () => {
    // These descriptions surface verbatim in operator-facing errors that run in
    // environments where the tracking system does not exist, so a ticket
    // reference would be dead text. Require real prose instead.
    for (const capability of Object.values(CAPABILITIES)) {
      for (const description of Object.values(capability.planned)) {
        expect(description.length).toBeGreaterThan(3);
        expect(description).not.toMatch(/#\d+/);
        expect(description).not.toMatch(/![0-9]+/);
      }
    }
  });

  it("leaves every capability with at least one usable value", () => {
    for (const [key, capability] of Object.entries(CAPABILITIES)) {
      expect(capability.supported.length).toBeGreaterThan(0);
      expect(key).toMatch(/^[a-z]+\.[a-zA-Z]+$/);
    }
  });
});
