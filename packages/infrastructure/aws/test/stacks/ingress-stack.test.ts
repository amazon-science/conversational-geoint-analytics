/**
 * Tests for IngressStack with cdk-nag security compliance.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks, NIST80053R5Checks } from "cdk-nag";
import { NetworkStack } from "../../lib/stacks/network-stack";
import { IngressStack } from "../../lib/stacks/ingress-stack";
import { EnvironmentConfig } from "../../lib/config/environments";
import { makeEnvConfig, type EnvConfigOverrides } from "../support/env-config";

describe("IngressStack", () => {
  let app: cdk.App;
  let networkStack: NetworkStack;
  let stack: IngressStack;
  let envConfig: EnvironmentConfig;

  beforeEach(() => {
    app = new cdk.App();
    envConfig = makeEnvConfig({ name: "test" });

    networkStack = new NetworkStack(app, "TestNetworkStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
    });

    stack = new IngressStack(app, "TestIngressStack", {
      env: { account: envConfig.account, region: envConfig.region },
      envConfig,
      placement: networkStack.placement,
    });
  });

  describe("Elastic IP configuration", () => {
    test("creates EIPs for each AZ", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      // VPC has 3 AZs, so we should have 3 EIPs
      template.resourceCountIs("AWS::EC2::EIP", 3);
    });

    test("EIPs are configured for VPC domain", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::EIP", {
        Domain: "vpc",
      });
    });

    test("EIPs have proper naming tags", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::EIP", {
        Tags: Match.arrayWith([
          Match.objectLike({
            Key: "Name",
            Value: Match.stringLikeRegexp("fangorn-test-gateway-eip-.*"),
          }),
        ]),
      });
    });

    test("exports EIP allocation IDs", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasOutput("EipAllocations", {
        Description: "Comma-separated EIP allocation IDs for NLB",
      });
    });

    test("exports EIP addresses", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasOutput("EipAddresses", {
        Description: "Comma-separated static IP addresses",
      });
    });
  });

  describe("DNS configuration", () => {
    // Route53 records are now managed by ExternalDNS in Kubernetes,
    // not by this CDK stack. See ingress-stack.ts comments.

    test("exports gateway domain", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasOutput("GatewayDomain", {
        Value: envConfig.domainName,
        Description: "DNS name for the gateway",
      });
    });
  });

  describe("stack outputs", () => {
    test("exposes eipAllocations property", () => {
      expect(stack.eipAllocations).toBeDefined();
      expect(stack.eipAllocations.length).toBe(3);
    });

    test("exposes eipAddresses property", () => {
      expect(stack.eipAddresses).toBeDefined();
      expect(stack.eipAddresses.length).toBe(3);
    });
  });

  /**
   * Build an ingress stack for one edge declaration.
   *
   * Named per case so several can coexist in the shared `app`. The stack is
   * returned alongside its template for the few assertions that read a stack
   * property rather than the synthesized resources.
   */
  function buildIngress(name: string, overrides: EnvConfigOverrides) {
    const cfg = makeEnvConfig({ name, ...overrides });
    const net = new NetworkStack(app, `${name}Net`, {
      env: { account: cfg.account, region: cfg.region },
      envConfig: cfg,
    });
    const ing = new IngressStack(app, `${name}Ingress`, {
      env: { account: cfg.account, region: cfg.region },
      envConfig: cfg,
      placement: net.placement,
    });
    return { stack: ing, template: cdk.assertions.Template.fromStack(ing) };
  }

  /** The template only — what most cases assert against. */
  function ingressFor(name: string, overrides: EnvConfigOverrides) {
    return buildIngress(name, overrides).template;
  }

  /** The single edge parameter, parsed back into the shape it carries. */
  function publishedEdge(template: cdk.assertions.Template, env: string) {
    const params = template.findResources("AWS::SSM::Parameter", {
      Properties: { Name: `/fangorn/${env}/gateway/edge` },
    });
    const found = Object.values(params);
    expect(found).toHaveLength(1);
    return JSON.parse(
      (found[0] as { Properties: { Value: string } }).Properties.Value
    );
  }

  describe("the edge contract is published as ONE parameter", () => {
    // Seven scalar parameters became one JSON document. Five of the seven had to
    // encode "unset" as the literal string "none" (SSM PutParameter rejects an
    // empty string), which every consumer then had to remember to decode — and a
    // missed decode put the word "none" into a rendered manifest.
    const RETIRED = [
      "domain",
      "hosted-zone-id",
      "tls-policy",
      "tls-termination",
      "tls-secret-name",
      // Where the load balancer sits is part of the edge too, so these two
      // never became scalars of their own.
      "lb-scheme",
      "lb-private-ipv4-addresses",
    ];

    test("carries the whole shape, with empty strings rather than sentinels", () => {
      const edge = publishedEdge(
        cdk.assertions.Template.fromStack(stack),
        "test"
      );
      expect(edge).toEqual({
        termination: "nlb",
        port: 443,
        hostname: "integ.example.com",
        hostedZoneId: "Z1234567890ABC",
        dnsMode: "route53",
        certificateSource: "acm-issued",
        certificateArn: "",
        tlsSecretName: "",
        tlsPolicy: "",
        scheme: "internet-facing",
        privateIps: [],
        sourceRanges: [],
      });
    });

    test.each(RETIRED)("publishes no /gateway/%s parameter", (retired) => {
      const params = cdk.assertions.Template.fromStack(stack).findResources(
        "AWS::SSM::Parameter",
        { Properties: { Name: `/fangorn/test/gateway/${retired}` } }
      );
      expect(Object.keys(params)).toHaveLength(0);
    });

    test("no published parameter uses a 'none' sentinel", () => {
      // The property, not the instances: any gateway parameter whose value is
      // the literal string "none" is a sentinel that a consumer must decode.
      const params = cdk.assertions.Template.fromStack(stack).findResources(
        "AWS::SSM::Parameter"
      );
      const sentinels = Object.values(params)
        .map((p) => (p as { Properties: { Name: string; Value: unknown } }).Properties)
        .filter((p) => p.Name.includes("/gateway/") && p.Value === "none")
        .map((p) => p.Name);
      expect(sentinels).toEqual([]);
    });

    test("describes the effective shape as a human-readable output", () => {
      // So an operator reading the CloudFormation outputs does not have to
      // reconstruct the edge from four fields.
      cdk.assertions.Template.fromStack(stack).hasOutput("EdgeShape", {
        Value: cdk.assertions.Match.stringLikeRegexp(
          "TLS terminates at the load balancer on port 443"
        ),
      });
    });
  });

  describe("edge.tls: nlb with an ACM-issued certificate", () => {
    test("requests a certificate validated against the hosted zone", () => {
      // Base config has a hostedZoneId -> the certificate is issued here.
      const template = cdk.assertions.Template.fromStack(stack);
      template.resourceCountIs("AWS::CertificateManager::Certificate", 1);
    });

    test("publishes the issued certificate ARN to SSM", () => {
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/test/gateway/acm-certificate-arn",
      });
    });
  });

  describe("edge.tls: nlb with a certificate the operator brought", () => {
    // Where public ACM issuance is unavailable, the operator supplies a
    // certificate ARN. The stack must NOT request a new certificate.
    const ARN = "arn:aws:acm:us-east-1:123456789012:certificate/imported-abc";

    test("does not request a new ACM certificate", () => {
      ingressFor("byocert", {
        edge: { tls: "nlb", certificateArn: ARN },
      }).resourceCountIs("AWS::CertificateManager::Certificate", 0);
    });

    test("publishes the supplied ARN as the gateway cert ARN", () => {
      ingressFor("byocert2", {
        edge: { tls: "nlb", certificateArn: ARN },
      }).hasResourceProperties("AWS::SSM::Parameter", {
        Name: "/fangorn/byocert2/gateway/acm-certificate-arn",
        Value: ARN,
      });
    });

    test("is on 443 with no hostname and no hosted zone", () => {
      // A certificate on the load balancer and no DNS name of this
      // deployment's own — 443 must not depend on knowing a hostname.
      const edge = publishedEdge(
        ingressFor("nodomain", {
          domainName: "",
          hostedZoneId: "",
          edge: { tls: "nlb", certificateArn: ARN },
        }),
        "nodomain"
      );
      expect(edge.hostname).toBe("");
      expect(edge.hostedZoneId).toBe("");
      expect(edge.termination).toBe("nlb");
      expect(edge.port).toBe(443);
      expect(edge.certificateSource).toBe("acm-imported");
      expect(edge.dnsMode).toBe("external");
    });

    test("publishes a pinned TLS policy verbatim", () => {
      const edge = publishedEdge(
        ingressFor("tlspin", {
          edge: { tls: "nlb", tlsPolicy: "ELBSecurityPolicy-TLS13-1-2-2021-06" },
        }),
        "tlspin"
      );
      expect(edge.tlsPolicy).toBe("ELBSecurityPolicy-TLS13-1-2-2021-06");
    });
  });

  describe("edge.tls: envoy (the load balancer passes TLS through)", () => {
    // When Envoy terminates, the load balancer holds no certificate — the key
    // lives only in an in-cluster secret and never enters AWS. The stack must
    // create NO ACM certificate and publish NO cert ARN, while still creating the
    // EIPs and publishing the termination point for the gateway deploy.
    const ENVOY: EnvConfigOverrides = {
      domainName: "x.example.com",
      // Envoy termination goes with external DNS — no Route 53 zone.
      hostedZoneId: "",
      edge: { tls: "envoy", tlsSecretName: "fangorn-tls" }, // pragma: allowlist secret
    };

    test("creates no ACM certificate", () => {
      ingressFor("envoytls", ENVOY).resourceCountIs(
        "AWS::CertificateManager::Certificate",
        0
      );
    });

    test("publishes no cert-ARN SSM parameter", () => {
      const params = ingressFor("envoytls2", ENVOY).findResources(
        "AWS::SSM::Parameter",
        { Properties: { Name: "/fangorn/envoytls2/gateway/acm-certificate-arn" } }
      );
      expect(Object.keys(params)).toHaveLength(0);
    });

    test("still creates the EIPs (the load balancer is unchanged, only its TLS role is)", () => {
      ingressFor("envoytls3", ENVOY).resourceCountIs("AWS::EC2::EIP", 3);
    });

    test("publishes the termination point, secret, and 443 for the gateway deploy", () => {
      const edge = publishedEdge(ingressFor("envoytls4", ENVOY), "envoytls4");
      expect(edge.termination).toBe("envoy");
      expect(edge.tlsSecretName).toBe("fangorn-tls");
      expect(edge.certificateSource).toBe("in-cluster-secret");
      expect(edge.port).toBe(443);
      expect(edge.certificateArn).toBe("");
      // An empty hosted zone is an empty string in the document, not "none".
      expect(edge.hostedZoneId).toBe("");
      expect(edge.dnsMode).toBe("external");
    });

    test("serves 443 with no hostname at all", () => {
      // The bring-your-own-DNS posture: in-cluster key material, no hostname.
      const edge = publishedEdge(
        ingressFor("envoynohost", {
          domainName: "",
          hostedZoneId: "",
          edge: { tls: "envoy", tlsSecretName: "fangorn-tls" }, // pragma: allowlist secret
        }),
        "envoynohost"
      );
      expect(edge.hostname).toBe("");
      expect(edge.port).toBe(443);
      expect(edge.termination).toBe("envoy");
    });

    test("fails at SYNTH when no secret is named, not at Helm render", () => {
      // The chart's `required` on the secret is a backstop, but it fires inside a
      // template render during the deploy. This must stop at synth instead, with
      // the field to set named.
      expect(() =>
        makeEnvConfig({ name: "envoynosecret", edge: { tls: "envoy" } })
      ).toThrow(/edge\.tls: envoy requires edge\.tlsSecretName/);
    });
  });

  describe("EIP allocations", () => {
    test("are published without a sentinel", () => {
      // An environment with no public subnets must publish no parameter at
      // all: a sentinel string would be substituted verbatim into the load
      // balancer's eip-allocations annotation.
      const params = cdk.assertions.Template.fromStack(stack).findResources(
        "AWS::SSM::Parameter",
        { Properties: { Name: "/fangorn/test/gateway/eip-allocations" } }
      );
      expect(Object.keys(params)).toHaveLength(1);
      const value = (Object.values(params)[0] as { Properties: { Value: unknown } })
        .Properties.Value;
      expect(value).not.toBe("none");
    });
  });

  describe("edge.scheme: internal (static private addresses)", () => {
    // A private/air-gapped deployment has no public subnets, so there is no
    // Elastic IP to allocate. It still needs stable addresses to pre-register
    // with a firewall — the reason these are created ahead of the cluster — so
    // the operator states the private addresses instead, in the
    // same `edge:` block as the termination point.
    const PRIVATE_IPS = ["10.0.10.20", "10.0.11.20", "10.0.12.20"];
    const PRIVATE_CA = "arn:aws:acm:us-east-1:123456789012:certificate/private-ca";

    /** The air-gap shape: imported VPC, no public subnets, internal edge. */
    function internalIngress(
      name: string,
      edge: NonNullable<EnvConfigOverrides["edge"]> = {}
    ) {
      return buildIngress(name, {
        networkMode: "import",
        vpcId: "vpc-0123456789abcdef0",
        privateSubnetIds: ["subnet-priv1", "subnet-priv2", "subnet-priv3"],
        publicSubnetIds: [],
        domainName: "",
        hostedZoneId: "",
        edge: {
          tls: "nlb",
          certificateArn: PRIVATE_CA,
          scheme: "internal",
          privateIps: PRIVATE_IPS,
          ...edge,
        },
      });
    }

    test("allocates no Elastic IPs", () => {
      const { stack: ing, template } = internalIngress("airgapnoeip");
      template.resourceCountIs("AWS::EC2::EIP", 0);
      expect(ing.eipAllocations).toEqual([]);
    });

    test("carries the operator's private addresses in the edge contract", () => {
      const edge = publishedEdge(
        internalIngress("airgapaddrs").template,
        "airgapaddrs"
      );
      expect(edge.privateIps).toEqual(PRIVATE_IPS);
    });

    test("carries the scheme, so the gateway deploy makes the NLB internal", () => {
      const edge = publishedEdge(
        internalIngress("airgapscheme").template,
        "airgapscheme"
      );
      expect(edge.scheme).toBe("internal");
    });

    test("publishes no eip-allocations parameter when there is none to publish", () => {
      // Where the airgap path once wrote the "none" sentinel (SSM PutParameter
      // rejects an empty string), the parameter is now simply absent — the same
      // rule the edge document follows for its own empty fields. Absent means
      // unset, so there is nothing for a consumer to decode.
      const params = internalIngress("airgapnoparam").template.findResources(
        "AWS::SSM::Parameter",
        { Properties: { Name: "/fangorn/airgapnoparam/gateway/eip-allocations" } }
      );
      expect(Object.keys(params)).toHaveLength(0);
    });

    test("allows an internal load balancer with no pinned addresses", () => {
      // Pinning is optional: without it the load balancer picks its own private
      // addresses, which works but is not pre-registerable.
      const { template } = internalIngress("airgapdynamic", { privateIps: [] });
      template.resourceCountIs("AWS::EC2::EIP", 0);
      expect(publishedEdge(template, "airgapdynamic").privateIps).toEqual([]);
    });

    test("publishes the declared addresses verbatim, with nothing allocated", () => {
      // The property another team's firewall allowlist depends on: the published
      // addresses are exactly what the config declared, so they cannot drift.
      const { template } = internalIngress("airgapverbatim");
      expect(publishedEdge(template, "airgapverbatim").privateIps).toEqual(
        PRIVATE_IPS
      );
      // No address-bearing resource is created at all, so there is no
      // allocation-time state the value could depend on.
      template.resourceCountIs("AWS::EC2::EIP", 0);
      template.resourceCountIs("AWS::EC2::NetworkInterface", 0);
    });

    test("two synths of the same config publish identical addresses", () => {
      // Stability across a load-balancer change is the whole point: replace or
      // modify the NLB and the controller must claim the SAME addresses, so the
      // allowlist stays valid. Synthesizing twice from scratch pins that the
      // value is a pure function of the config.
      const addressesFor = (label: string) => {
        const scratchApp = new cdk.App();
        const cfg = makeEnvConfig({
          name: "airgap",
          networkMode: "import",
          vpcId: "vpc-0123456789abcdef0",
          privateSubnetIds: ["subnet-priv1", "subnet-priv2", "subnet-priv3"],
          publicSubnetIds: [],
          domainName: "",
          hostedZoneId: "",
          edge: {
            tls: "nlb",
            certificateArn: PRIVATE_CA,
            scheme: "internal",
            privateIps: PRIVATE_IPS,
          },
        });
        const net = new NetworkStack(scratchApp, `Net${label}`, {
          env: { account: cfg.account, region: cfg.region },
          envConfig: cfg,
        });
        const ing = new IngressStack(scratchApp, `Ingress${label}`, {
          env: { account: cfg.account, region: cfg.region },
          envConfig: cfg,
          placement: net.placement,
        });
        return publishedEdge(cdk.assertions.Template.fromStack(ing), "airgap")
          .privateIps;
      };

      const first = addressesFor("A");
      const second = addressesFor("B");
      expect(first).toEqual(PRIVATE_IPS);
      expect(second).toEqual(first);
    });

    test("refuses a partial address list, naming the mismatch", () => {
      expect(() =>
        internalIngress("airgappartial", { privateIps: ["10.0.10.20"] })
      ).toThrow(/1 address\(es\).*3 subnet\(s\)/);
    });

    test("refuses an internet-facing scheme with no public subnets", () => {
      // Must fail rather than publish an empty address allocation.
      expect(() =>
        internalIngress("airgapnopublic", {
          scheme: "internet-facing",
          privateIps: [],
        })
      ).toThrow(/no public subnets/);
    });
  });

  describe("public EIP path (regression guard)", () => {
    test("still carries internet-facing as the scheme, with nothing pinned", () => {
      const edge = publishedEdge(
        cdk.assertions.Template.fromStack(stack),
        "test"
      );
      expect(edge.scheme).toBe("internet-facing");
      // No sentinel for the addresses an internet-facing edge does not use: an
      // empty list is an empty list.
      expect(edge.privateIps).toEqual([]);
    });

    test("still tags each EIP with the availability zone it serves", () => {
      // The zone now comes from the resolved placement rather than a
      // selectSubnets call, so pin that it is still the public tier's zone.
      const template = cdk.assertions.Template.fromStack(stack);
      template.hasResourceProperties("AWS::EC2::EIP", {
        Tags: Match.arrayWith([
          Match.objectLike({
            Key: "AvailabilityZone",
            Value: networkStack.publicSubnets[0].availabilityZone,
          }),
        ]),
      });
    });
  });

  describe("cdk-nag compliance", () => {
    test("passes AWS Solutions checks", () => {
      cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ verbose: true }));

      const errors = Annotations.fromStack(stack).findError(
        "*",
        Match.stringLikeRegexp("AwsSolutions-.*")
      );

      expect(errors).toHaveLength(0);
    });

    test("passes NIST 800-53 Rev 5 checks", () => {
      const nistApp = new cdk.App();
      const nistNetworkStack = new NetworkStack(nistApp, "NistNetworkStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
      });

      const nistStack = new IngressStack(nistApp, "NistIngressStack", {
        env: { account: envConfig.account, region: envConfig.region },
        envConfig,
        placement: nistNetworkStack.placement,
      });

      cdk.Aspects.of(nistStack).add(new NIST80053R5Checks({ verbose: true }));

      const errors = Annotations.fromStack(nistStack).findError(
        "*",
        Match.stringLikeRegexp("NIST.800.53.R5-.*")
      );

      expect(errors).toHaveLength(0);
    });
  });
});
