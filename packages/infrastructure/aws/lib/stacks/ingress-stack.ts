/**
 * Ingress stack for Fangorn AWS infrastructure.
 *
 * Gives the load balancer that fronts Envoy Gateway a set of STABLE addresses,
 * publishes the environment's edge contract, and requests an ACM certificate when
 * — and only when — the load balancer is the thing that terminates TLS. The
 * addresses are created here, separately from the cluster, so they survive an EKS
 * rebuild and can be pre-registered with DNS or a firewall ahead of the deploy.
 *
 * Which kind of address depends on `edge.scheme`:
 *
 *   internet-facing — one Elastic IP per edge subnet, allocated here.
 *   internal        — no public address exists to allocate. The operator instead
 *                     states the private IPv4 addresses the load balancer's
 *                     interfaces must take (`edge.privateIps`), and they ride the
 *                     edge contract for the gateway deploy to annotate the
 *                     Service with. Same guarantee, private space.
 *
 * This stack decides nothing about the edge: it consumes the one shape derived in
 * `config/edge.ts` and publishes it verbatim, so the gateway deploy configures
 * Envoy and the Service to match the load balancer this stack built.
 */

import * as cdk from "aws-cdk-lib";
import * as acm from "aws-cdk-lib/aws-certificatemanager";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as route53 from "aws-cdk-lib/aws-route53";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import { resourceName, getStandardTags, SSM_PATHS } from "../config/constants";
import { assertEdgeIsCoherent, describeEdge, edgeToJson } from "../config/edge";
import { EnvironmentConfig } from "../config/environments";
import {
  NetworkPlacement,
  assertEdgePrivateIpsFitPlacement,
  requireEdgeSubnets,
} from "../config/network-placement";

export interface IngressStackProps extends cdk.StackProps {
  readonly envConfig: EnvironmentConfig;
  /**
   * Resolved placement. Its edge subnets are where the load balancer's
   * addresses live — read from here rather than re-selected off the VPC, which
   * an imported VPC cannot answer.
   */
  readonly placement: NetworkPlacement;
}

export class IngressStack extends cdk.Stack {
  /** EIP allocation IDs; empty for an internal load balancer. */
  public readonly eipAllocations: string[];
  /** EIP addresses; empty for an internal load balancer. */
  public readonly eipAddresses: string[];
  /**
   * The load balancer's TLS certificate — present only for `edge.tls: nlb`.
   * Undefined when the Envoy proxy terminates, where the load balancer is a TCP
   * passthrough and holds no certificate (and no key material reaches AWS).
   */
  public readonly certificate?: acm.ICertificate;

  constructor(scope: Construct, id: string, props: IngressStackProps) {
    super(scope, id, props);

    const { envConfig, placement } = props;
    const edge = envConfig.edge;

    // Re-assert at synth. getEnvironmentConfig already validates, but this stack
    // is also constructed directly (tests, and any future caller), and an
    // incoherent edge here becomes a load balancer listening on the wrong port or
    // a Helm render that fails deep inside a template. Fail at synth instead.
    assertEdgeIsCoherent(edge);

    const edgeSubnets = requireEdgeSubnets(placement, edge);
    const internetFacing = edge.scheme === "internet-facing";

    // One Elastic IP per edge subnet — only an internet-facing load balancer has
    // a public address to allocate.
    const eips: ec2.CfnEIP[] = internetFacing
      ? edgeSubnets.map(
          (subnet, index) =>
            new ec2.CfnEIP(this, `GatewayEip${index + 1}`, {
              domain: "vpc",
              tags: [
                {
                  key: "Name",
                  value: resourceName(envConfig.name, "gateway", `eip-${index + 1}`),
                },
                { key: "AvailabilityZone", value: subnet.availabilityZone },
                ...Object.entries(getStandardTags(envConfig.name)).map(
                  ([key, value]) => ({ key, value })
                ),
              ],
            })
        )
      : [];

    // Consumed by the gateway Helm values.
    this.eipAllocations = eips.map((eip) => eip.attrAllocationId);
    this.eipAddresses = eips.map((eip) => eip.ref);

    // An internal load balancer's addresses are DECLARED, not allocated: they
    // ride the edge contract verbatim, which is what keeps the published list a
    // pure function of the config an allowlist was built from. Nothing to create
    // here — only to check that there is one address per subnet the load balancer
    // is actually placed in.
    assertEdgePrivateIpsFitPlacement(placement, edge);

    // The load balancer's certificate, from the one derived certificate source:
    //   acm-issued        — request one and DNS-validate it in the hosted zone.
    //   acm-imported      — use the ARN the operator supplied, no ACM issuance.
    //   in-cluster-secret — nothing here. The Envoy proxy presents the secret and
    //                       the load balancer terminates nothing.
    // (`none` never reaches this stack: app.ts does not create it.)
    const certificate =
      edge.certificateSource === "acm-imported"
        ? acm.Certificate.fromCertificateArn(
            this,
            "GatewayCertificate",
            edge.certificateArn
          )
        : edge.certificateSource === "acm-issued"
          ? new acm.Certificate(this, "GatewayCertificate", {
              domainName: edge.hostname,
              validation: acm.CertificateValidation.fromDns(
                route53.HostedZone.fromHostedZoneAttributes(this, "HostedZone", {
                  hostedZoneId: edge.hostedZoneId,
                  zoneName: edge.hostname,
                })
              ),
              certificateName: resourceName(envConfig.name, "gateway", "cert"),
            })
          : undefined;

    this.certificate = certificate;

    // No Route53 A records here: ExternalDNS watches Gateway resources in the
    // cluster and creates them, pointing at the NLB that uses these EIPs.

    cdk.Tags.of(this).add("Component", "ingress");
    Object.entries(getStandardTags(envConfig.name)).forEach(([key, value]) => {
      cdk.Tags.of(this).add(key, value);
    });

    new cdk.CfnOutput(this, "EipAllocations", {
      value: this.eipAllocations.join(","),
      description: "Comma-separated EIP allocation IDs for NLB",
      exportName: `${envConfig.name}-gateway-eip-allocations`,
    });

    new cdk.CfnOutput(this, "EipAddresses", {
      value: eips.map((eip) => eip.ref).join(","),
      description: "Comma-separated static IP addresses",
      exportName: `${envConfig.name}-gateway-eip-addresses`,
    });

    new cdk.CfnOutput(this, "GatewayDomain", {
      value: edge.hostname,
      description: "DNS name for the gateway",
      exportName: `${envConfig.name}-gateway-domain`,
    });

    new cdk.CfnOutput(this, "EdgeShape", {
      value: describeEdge(edge),
      description: "Effective edge: termination point, port, certificate source",
    });

    eips.forEach((eip, index) => {
      const az = edgeSubnets[index].availabilityZone;

      new cdk.CfnOutput(this, `Eip${index + 1}Address`, {
        value: eip.ref,
        description: `Static IP address ${index + 1} (${az})`,
      });

      new cdk.CfnOutput(this, `Eip${index + 1}AllocationId`, {
        value: eip.attrAllocationId,
        description: `EIP allocation ID ${index + 1} (${az})`,
      });
    });

    // The edge contract, as ONE parameter: the gateway deploy reads it and
    // configures Envoy's listeners, the load balancer's scheme, and its pinned
    // addresses to match what this stack built. JSON, so an unset field is an
    // empty string rather than a "none" sentinel every consumer has to remember
    // to decode.
    new ssm.StringParameter(this, "SsmGatewayEdge", {
      parameterName: SSM_PATHS.gatewayEdge(envConfig.name),
      stringValue: edgeToJson(edge),
      description: `Edge contract (JSON): ${describeEdge(edge)}`,
    });

    // CloudFormation-produced values, published only when they exist. Absent
    // means unset — the same rule as an empty field in the edge document, and
    // the reason neither needs a sentinel. eipAllocations is empty when the VPC
    // exposes no public subnets.
    if (this.eipAllocations.length > 0) {
      new ssm.StringParameter(this, "SsmGatewayEipAllocations", {
        parameterName: SSM_PATHS.gatewayEipAllocations(envConfig.name),
        stringValue: this.eipAllocations.join(","),
        description: "Comma-separated EIP allocation IDs for the load balancer",
      });
    }

    // The ACM cert ARN is published only when the load balancer terminates TLS.
    // Under Envoy termination there is no load-balancer certificate, and the
    // gateway deploy reads the edge's termination point to know not to look for
    // one.
    if (certificate) {
      new cdk.CfnOutput(this, "AcmCertificateArn", {
        value: certificate.certificateArn,
        description: "ACM certificate ARN for load-balancer TLS termination",
        exportName: `${envConfig.name}-gateway-acm-cert-arn`,
      });

      new ssm.StringParameter(this, "SsmGatewayAcmCertArn", {
        parameterName: SSM_PATHS.gatewayAcmCertificateArn(envConfig.name),
        stringValue: certificate.certificateArn,
        description: "ACM certificate ARN for load-balancer TLS termination",
      });
    }
  }
}
