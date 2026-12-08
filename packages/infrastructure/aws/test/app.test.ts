/**
 * Tests for which stacks the CDK app actually builds.
 *
 * `bin/app.ts` decides the stack SET, and some of those decisions cannot be
 * asserted from a stack test: a stack that must not exist has no template to
 * inspect. So this synthesizes the real entrypoint — via `CDK_CONTEXT_JSON` for
 * input and `CDK_OUTDIR` for output, the same two hooks the CDK CLI uses — and
 * reads the stack names out of the cloud assembly manifest.
 *
 * The cases: which stacks a given edge declaration builds, and the grants that
 * name another stack's resources.
 */

import { mkdtempSync, readFileSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";

/**
 * Synthesize `bin/app.ts` with the given CDK context and return the cloud
 * assembly directory.
 *
 * The entrypoint runs its work at import time, so the module registry is reset
 * for each call; otherwise the second synthesis would be a no-op.
 */
function synthesize(context: Record<string, string>): string {
  const outdir = mkdtempSync(join(tmpdir(), "fangorn-app-"));
  const previousContext = process.env.CDK_CONTEXT_JSON;
  const previousOutdir = process.env.CDK_OUTDIR;

  process.env.CDK_CONTEXT_JSON = JSON.stringify(context);
  process.env.CDK_OUTDIR = outdir;
  try {
    jest.resetModules();
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require("../bin/app");
  } finally {
    if (previousContext === undefined) delete process.env.CDK_CONTEXT_JSON;
    else process.env.CDK_CONTEXT_JSON = previousContext;
    if (previousOutdir === undefined) delete process.env.CDK_OUTDIR;
    else process.env.CDK_OUTDIR = previousOutdir;
  }
  return outdir;
}

/** Synthesize `bin/app.ts` with the given CDK context and return its stack names. */
function synthesizeStackNames(context: Record<string, string>): string[] {
  const manifest = JSON.parse(
    readFileSync(join(synthesize(context), "manifest.json"), "utf-8")
  ) as { artifacts: Record<string, { type: string }> };
  return Object.entries(manifest.artifacts)
    .filter(([, artifact]) => artifact.type === "aws:cloudformation:stack")
    .map(([name]) => name);
}

/** The `Resource` JSON of every IAM statement with the given Sid in a stack. */
function statementResources(outdir: string, stack: string, sid: string): string[] {
  const template = JSON.parse(
    readFileSync(join(outdir, `${stack}.template.json`), "utf-8")
  ) as {
    Resources: Record<
      string,
      { Type: string; Properties: { PolicyDocument?: { Statement: { Sid?: string; Resource?: unknown }[] } } }
    >;
  };
  return Object.values(template.Resources)
    .filter((resource) => resource.Type === "AWS::IAM::Policy")
    .flatMap((policy) => policy.Properties.PolicyDocument?.Statement ?? [])
    .filter((statement) => statement.Sid === sid)
    .map((statement) => JSON.stringify(statement.Resource));
}

describe("Ingress stack gating", () => {
  // Each positive case synthesizes the whole app (EKS included).
  jest.setTimeout(180000);

  const ACCOUNT = "123456789012";
  const REGION = "us-east-1";
  // A certificate the operator already holds: the ingress stack imports it by
  // ARN, so it needs no hosted zone and no DNS name of this deployment's own.
  const IMPORTED_CERT_ARN =
    "arn:aws:acm:us-east-1:123456789012:certificate/11111111-2222-3333-4444-555555555555";

  it("builds no ingress stack when the edge terminates no TLS", () => {
    const env = "dev-edge-none";
    const stacks = synthesizeStackNames({
      account: ACCOUNT,
      environment: env,
      region: REGION,
    });

    expect(stacks).not.toContain(`${env}-Fangorn-Ingress`);
    // The gate decides one stack, not the whole deployment.
    expect(stacks).toContain(`${env}-Fangorn-Network`);
  });

  it("builds the ingress stack for a brought certificate with no hosted zone", () => {
    // The regression this MR fixes: the old gate keyed on the CERTIFICATE mode,
    // so an environment that brought its own certificate (no hosted zone to issue
    // one from) was read as "no certificate" and got no gateway at all. The gate
    // now keys on where TLS terminates, so this environment gets its ingress.
    const env = "dev-edge-imported";
    const stacks = synthesizeStackNames({
      account: ACCOUNT,
      environment: env,
      region: REGION,
      edgeTls: "nlb",
      edgeCertificateArn: IMPORTED_CERT_ARN,
    });

    expect(stacks).toContain(`${env}-Fangorn-Ingress`);
  });

  it("builds the ingress stack when Envoy terminates TLS in-cluster", () => {
    // No ACM certificate and no hosted zone, but the edge still terminates TLS —
    // so it still needs the gateway the ingress stack fronts.
    const env = "dev-edge-envoy";
    const stacks = synthesizeStackNames({
      account: ACCOUNT,
      environment: env,
      region: REGION,
      edgeTls: "envoy",
      edgeTlsSecretName: "fangorn-edge-tls",
    });

    expect(stacks).toContain(`${env}-Fangorn-Ingress`);
  });

  it("fails synth when the edge declaration is incoherent", () => {
    // Envoy termination names no in-cluster secret, which the edge contract
    // rejects at resolve time (getEnvironmentConfig). The whole synth fails
    // before any stack is built — the coherence check is wired into synthesis,
    // not deferred to a later render or a live deploy.
    const env = "dev-edge-bad";
    expect(() =>
      synthesizeStackNames({
        account: ACCOUNT,
        environment: env,
        region: REGION,
        edgeTls: "envoy",
      })
    ).toThrow(/tlsSecretName/);
  });
});

describe("Warden's Cognito grant", () => {
  // Each case synthesizes the whole app (EKS included).
  jest.setTimeout(180000);

  const ACCOUNT = "123456789012";
  const REGION = "us-east-1";

  it("names the Auth stack's own pool, not every pool in the region", () => {
    // Two review slots share each account-region, so userpool/* would let one
    // slot's Warden administer the other's users.
    const env = "dev-cognito";
    const outdir = synthesize({ account: ACCOUNT, environment: env, region: REGION });

    const resources = statementResources(outdir, `${env}-Fangorn-EKS`, "CognitoAdminAccess");
    expect(resources).toHaveLength(1);
    expect(resources[0]).toContain("Fn::ImportValue");
    expect(resources[0]).toContain(`${env}-Fangorn-Auth`);
    expect(resources[0]).not.toContain("userpool/*");
  });

  it("is absent under Keycloak, which has no pool", () => {
    const env = "dev-keycloak";
    const outdir = synthesize({
      account: ACCOUNT,
      environment: env,
      region: REGION,
      authProvider: "keycloak",
    });

    expect(statementResources(outdir, `${env}-Fangorn-EKS`, "CognitoAdminAccess")).toEqual([]);
  });
});
