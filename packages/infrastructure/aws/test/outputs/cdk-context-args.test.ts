/**
 * Tests for formatCdkContextArgs — the filter + shell-escape that turns a
 * rendered CDK context into the `-c 'key=value'` string the deploy scripts feed
 * to `cdk deploy`.
 *
 * renderCdkContext (the data) is covered in deployment-config.test.ts; this
 * covers the generator-side formatting, which has three jobs that would each
 * break a deploy silently if they regressed: dropping environment/account/region
 * (passed separately), dropping empty-valued keys, and single-quote-escaping.
 */

import {
  formatCdkContextArgs,
  CDK_CONTEXT_KEYS_PASSED_SEPARATELY,
} from "../../lib/outputs/cdk-context-args";

describe("formatCdkContextArgs", () => {
  it("omits environment/account/region (the deploy scripts pass them explicitly)", () => {
    const args = formatCdkContextArgs({
      environment: "my-region",
      account: "123456789012",
      region: "us-west-2",
      databaseMode: "aurora-provisioned",
    });
    // The three separately-passed keys must not appear — a duplicate -c is
    // ambiguous to cdk.
    expect(args).not.toMatch(/-c 'environment=/);
    expect(args).not.toMatch(/-c 'account=/);
    expect(args).not.toMatch(/-c 'region=/);
    // ...but the topology key, which has no other source, must.
    expect(args).toContain("-c 'databaseMode=aurora-provisioned'");
    // Guard the exclusion set itself so a future edit can't silently shrink it.
    expect([...CDK_CONTEXT_KEYS_PASSED_SEPARATELY].sort()).toEqual([
      "account",
      "environment",
      "region",
    ]);
  });

  it("omits empty-valued keys so CDK falls back to its own derivation", () => {
    // An inherited/unset value renders empty; it must NOT arrive as `-c key=`,
    // which CDK would read as an explicit empty value.
    const args = formatCdkContextArgs({
      databaseMode: "aurora-serverless",
      certificateArn: "",
      vpcId: "",
      cacheMode: "serverless",
    });
    expect(args).not.toContain("certificateArn");
    expect(args).not.toContain("vpcId");
    expect(args).toContain("-c 'databaseMode=aurora-serverless'");
    expect(args).toContain("-c 'cacheMode=serverless'");
  });

  it("single-quote-escapes a value so it can't break out of the shell argument", () => {
    // A value containing a single quote must be escaped '\'' so the emitted
    // string is one safe shell token, not a quote-breakout.
    const args = formatCdkContextArgs({ iamNamePrefix: "ac'me-" });
    expect(args).toBe("-c 'iamNamePrefix=ac'\\''me-'");
  });

  it("emits nothing for an all-empty / all-excluded context", () => {
    expect(
      formatCdkContextArgs({ environment: "e", account: "a", region: "r", vpcId: "" })
    ).toBe("");
  });

  it("joins multiple kept keys with a single space", () => {
    const args = formatCdkContextArgs({
      databaseMode: "aurora-provisioned",
      cacheMode: "node-based",
      dbProxyEnabled: "false",
    });
    expect(args.split(" -c ").length).toBe(3); // three -c groups
    expect(args).toContain("-c 'dbProxyEnabled=false'");
  });
});
