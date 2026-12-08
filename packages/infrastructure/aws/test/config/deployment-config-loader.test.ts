/**
 * Tests for loading `config/deployments/<env>.yaml` from disk.
 *
 * The most valuable case here is the LAST describe block: it resolves the real
 * `config/deployments/template.yaml` that ships in the repo. That template is the
 * documented starting point for a new region ("copy it, edit one file, deploy"),
 * so if it does not resolve, the first thing a new operator does fails. A unit
 * test on the resolver alone would never catch that, because the bug would live
 * in the YAML rather than the code.
 */

import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { DeploymentConfigError } from "../../lib/config/deployment-config";
import {
  DEPLOYMENTS_DIR,
  configPathFor,
  expandEnvReferences,
  loadDeploymentConfig,
  parseDeploymentConfig,
} from "../../lib/config/deployment-config-loader";

/** Real config/ and clusters/ directories in the repo. */
const REPO_CONFIG = path.join(__dirname, "..", "..", "..", "config");
const REPO_CLUSTERS = path.join(__dirname, "..", "..", "..", "clusters");

const DISCOVERED = { account: "123456789012", region: "us-east-1" };

/** Write a throwaway config/deployments/<env>.yaml and return the config dir. */
function withConfig(environment: string, contents: string): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "fangorn-cfg-"));
  const dir = path.join(root, DEPLOYMENTS_DIR);
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, `${environment}.yaml`), contents);
  return root;
}

describe("parseDeploymentConfig", () => {
  it("parses a mapping", () => {
    expect(parseDeploymentConfig("environment: my-region")).toEqual({
      environment: "my-region",
    });
  });

  it("rejects malformed YAML with the parser's detail", () => {
    expect(() => parseDeploymentConfig("environment: [unclosed")).toThrow(
      DeploymentConfigError
    );
    expect(() => parseDeploymentConfig("environment: [unclosed")).toThrow(
      /not valid YAML/
    );
  });

  it("rejects an empty file, naming the minimum it needs", () => {
    // Legal YAML (parses to undefined) but useless — it cannot name an
    // environment, so it must not resolve to "everything defaulted".
    expect(() => parseDeploymentConfig("")).toThrow(/is empty/);
    expect(() => parseDeploymentConfig("# just a comment\n")).toThrow(
      /environment:/
    );
  });

  it("rejects a list or a scalar", () => {
    expect(() => parseDeploymentConfig("- a\n- b\n")).toThrow(/must be a YAML mapping/);
    expect(() => parseDeploymentConfig("just-a-string")).toThrow(
      /must be a YAML mapping/
    );
  });

  it("names the source file in its errors", () => {
    expect(() => parseDeploymentConfig("", "config/deployments/foo.yaml")).toThrow(
      /config\/deployments\/foo\.yaml/
    );
  });
});

describe("configPathFor", () => {
  it("builds config/deployments/<env>.yaml — the filename IS the env name", () => {
    expect(configPathFor("/tmp/config", "my-region")).toBe(
      path.join("/tmp/config", "deployments", "my-region.yaml")
    );
  });
});

describe("loadDeploymentConfig", () => {
  it("loads and resolves a config", () => {
    const root = withConfig("my-region", "environment: my-region\n");
    const config = loadDeploymentConfig(root, "my-region", DISCOVERED);
    expect(config.environment).toBe("my-region");
    expect(config.profile).toBe("managed-aws");
  });

  it("tells the operator how to scaffold when the file is missing", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "fangorn-cfg-"));
    expect(() => loadDeploymentConfig(root, "nope", DISCOVERED)).toThrow(
      /No deployment config for environment "nope"/
    );
    // The message has to carry the next command, not just the failure.
    expect(() => loadDeploymentConfig(root, "nope", DISCOVERED)).toThrow(
      /make new-env/
    );
  });

  it("refuses a config whose environment contradicts its filename", () => {
    // The deploy scripts locate a config by FILENAME, so a mismatch would deploy
    // one environment's config under another's name.
    const root = withConfig("my-region", "environment: other-region\n");
    expect(() => loadDeploymentConfig(root, "my-region", DISCOVERED)).toThrow(
      /declares environment: "other-region".*named for "my-region"/s
    );
  });

  it("falls back to the ambient AWS environment for account and region", () => {
    const root = withConfig("my-region", "environment: my-region\n");
    const saved = { ...process.env };
    try {
      delete process.env.CDK_DEFAULT_ACCOUNT;
      delete process.env.AWS_REGION;
      delete process.env.CDK_DEFAULT_REGION;
      process.env.AWS_ACCOUNT = "555566667777";
      process.env.AWS_DEFAULT_REGION = "eu-central-1";

      const config = loadDeploymentConfig(root, "my-region");
      expect(config.account).toBe("555566667777");
      expect(config.region).toBe("eu-central-1");
      // Partition derives from the discovered region.
      expect(config.partition).toBe("aws");
    } finally {
      process.env = saved;
    }
  });

  it("prefers the file's values over the ambient environment", () => {
    const root = withConfig(
      "my-region",
      "environment: my-region\naccount: '111122223333'\nregion: us-gov-west-1\n"
    );
    const config = loadDeploymentConfig(root, "my-region", DISCOVERED);
    expect(config.account).toBe("111122223333");
    expect(config.region).toBe("us-gov-west-1");
    expect(config.partition).toBe("aws-us-gov");
  });
});

describe("${NAME} references", () => {
  const EDGE = [
    "environment: my-region",
    "account: \"${MY_ACCOUNT}\"",
    "edge:",
    "  tls: nlb",
    "  hostname: fangorn.${MY_DOMAIN}",
    "  hostedZoneId: ${MY_ZONE}",
    "",
  ].join("\n");
  const SET = {
    MY_ACCOUNT: "111122223333",
    MY_DOMAIN: "example.com",
    MY_ZONE: "Z0EXAMPLE",
  };

  it("resolve from the environment, whole or inside a value", () => {
    const root = withConfig("my-region", EDGE);
    const config = loadDeploymentConfig(root, "my-region", DISCOVERED, SET);
    expect(config.account).toBe("111122223333");
    expect(config.edge.hostname).toBe("fangorn.example.com");
    expect(config.edge.hostedZoneId).toBe("Z0EXAMPLE");
  });

  it.each([
    ["unset", {}],
    ["empty", { MY_ZONE: "" }],
  ])("refuse to deploy when a variable is %s", (_label, missing) => {
    const root = withConfig("my-region", EDGE);
    const env = { ...SET, MY_ZONE: undefined, ...missing };
    expect(() => loadDeploymentConfig(root, "my-region", DISCOVERED, env)).toThrow(
      /uses \$\{MY_ZONE\}, but MY_ZONE is not set/
    );
  });

  it("leave a file without references unchanged", () => {
    expect(
      expandEnvReferences({ a: "plain", b: ["x", 1], c: { d: true } }, {})
    ).toEqual({ a: "plain", b: ["x", 1], c: { d: true } });
  });
});

describe("the shipped template", () => {
  // This is the contract the template makes with a new operator: scaffold it,
  // set nothing but the environment name, and it resolves.
  const TEMPLATE = path.join(REPO_CONFIG, DEPLOYMENTS_DIR, "template.yaml");

  it("exists where new-env.sh copies from", () => {
    expect(fs.existsSync(TEMPLATE)).toBe(true);
  });

  it("ships the CHANGE-ME line that new-env.sh rewrites", () => {
    // new-env.sh substitutes this exact line to pre-fill the environment name.
    // If it is reworded, scaffolding silently leaves `environment: CHANGE-ME`
    // and the first deploy fails on a filename mismatch.
    expect(fs.readFileSync(TEMPLATE, "utf-8")).toMatch(
      /^environment: CHANGE-ME$/m
    );
  });

  it("resolves once the environment name is filled in", () => {
    const filled = fs
      .readFileSync(TEMPLATE, "utf-8")
      .replace(/^environment: CHANGE-ME$/m, "environment: my-region");
    const root = withConfig("my-region", filled);

    const config = loadDeploymentConfig(root, "my-region", DISCOVERED);

    // Defaults to the profile that reproduces today's infrastructure, and is
    // reachable with no domain or certificate of your own.
    expect(config.profile).toBe("managed-aws");
    expect(config.edge.termination).toBe("none");
    expect(config.edge.certificateSource).toBe("none");
    expect(config.edge.dnsMode).toBe("external");
  });

  it("resolves into a region other than the one it was written for", () => {
    // The whole point of the template: no us-east-1 assumption anywhere.
    const filled = fs
      .readFileSync(TEMPLATE, "utf-8")
      .replace(/^environment: CHANGE-ME$/m, "environment: my-region");
    const root = withConfig("my-region", filled);

    const config = loadDeploymentConfig(root, "my-region", {
      account: "123456789012",
      region: "ap-southeast-2",
    });
    expect(config.region).toBe("ap-southeast-2");
  });

  it("does not resolve while the environment is still CHANGE-ME", () => {
    // Guards against someone copying the file by hand and deploying it
    // unedited — the filename/environment mismatch has to stop that.
    const root = withConfig("my-region", fs.readFileSync(TEMPLATE, "utf-8"));
    expect(() => loadDeploymentConfig(root, "my-region", DISCOVERED)).toThrow(
      DeploymentConfigError
    );
  });

  it("carries the other overlay files new-env.sh copies", () => {
    for (const file of [
      "infrastructure.yaml",
      "platform.yaml",
      "platform-password-secrets.yaml",
      "platform-proxy-secrets.yaml",
      "values.yaml",
    ]) {
      expect(fs.existsSync(path.join(REPO_CLUSTERS, "template", file))).toBe(true);
    }
  });

  it("hardcodes no account, region, or domain in any overlay file", () => {
    // The defect this template exists to fix: clusters/integ/ has literal IAM
    // ARNs and a literal region, so cloning it means find-and-replace.
    for (const file of [
      "infrastructure.yaml",
      "platform.yaml",
      "platform-password-secrets.yaml",
      "platform-proxy-secrets.yaml",
      "values.yaml",
    ]) {
      const contents = fs.readFileSync(
        path.join(REPO_CLUSTERS, "template", file),
        "utf-8"
      );
      const code = contents
        .split("\n")
        .filter((line) => !line.trimStart().startsWith("#"))
        .join("\n");

      expect(code).not.toMatch(/\b\d{12}\b/); // account id
      expect(code).not.toMatch(/\b[a-z]{2}-[a-z]+-\d\b/); // region
      expect(code).not.toMatch(/aws\.dev|amazoncognito\.com/); // env-specific host
    }
  });
});
