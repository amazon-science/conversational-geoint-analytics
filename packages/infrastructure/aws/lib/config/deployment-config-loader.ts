/**
 * Load and resolve `config/deployments/<env>.yaml` from disk.
 *
 * Split from {@link ./deployment-config} so the resolution logic stays pure and
 * unit-testable without touching the filesystem, while this module owns the
 * I/O, the YAML parse, and the discovery of values the operator did not supply.
 *
 * The deployment config lives under `config/` rather than in the environment's
 * `clusters/<env>/` overlay because it is not a cluster manifest: nothing applies
 * it to Kubernetes. It is the input that GENERATES the CDK context and the
 * env-var contract those manifests are rendered with, so it sits beside
 * `config/components.yaml` instead. One file per environment, named for the
 * environment.
 */

import * as fs from "fs";
import * as path from "path";
import * as yaml from "js-yaml";
import {
  DeploymentConfigError,
  DeploymentConfigFile,
  ResolvedDeploymentConfig,
  resolveDeploymentConfig,
} from "./deployment-config";

export const DEPLOYMENTS_DIR = "deployments";

/** `${NAME}` in a string value: an environment variable the deploy supplies. */
const ENV_REFERENCE = /\$\{([A-Za-z_][A-Za-z0-9_]*)\}/g;

/**
 * Path to `<configDir>/deployments/<environment>.yaml`.
 *
 * The filename IS the environment name — the only place that mapping is made, so
 * changing the layout is a change to this function and nothing else.
 */
export function configPathFor(configDir: string, environment: string): string {
  // nosemgrep: javascript.lang.security.audit.path-traversal.path-join-resolve-traversal.path-join-resolve-traversal
  return path.join(configDir, DEPLOYMENTS_DIR, `${environment}.yaml`);
}

/**
 * Parse a deployment-config YAML string.
 *
 * @throws {DeploymentConfigError} If the YAML is malformed or is not a mapping.
 */
export function parseDeploymentConfig(
  contents: string,
  source = "deployment config"
): DeploymentConfigFile {
  // Detect empty or comment-only input before parsing. js-yaml v5 throws on
  // truly empty input rather than returning undefined, so we need to check
  // before handing it to the parser to produce a helpful error either way.
  const stripped = contents.replace(/^\s*(#[^\n]*)?\n?/gm, "").trim();
  if (stripped.length === 0) {
    throw new DeploymentConfigError(
      `${source} is empty. It must at least set \`environment:\`.`
    );
  }

  let parsed: unknown;
  try {
    // A real parser, deliberately: this file gates production infrastructure,
    // so malformed YAML must be REJECTED rather than guessed at. A hand-rolled
    // reader would accept things like `environment: [unclosed` as a plain
    // string and deploy something the operator never wrote.
    parsed = yaml.load(contents);
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    throw new DeploymentConfigError(`${source} is not valid YAML: ${detail}`);
  }

  // A document that resolves to null/undefined (e.g. just `---`) still cannot
  // name an environment.
  if (parsed === undefined || parsed === null) {
    throw new DeploymentConfigError(
      `${source} is empty. It must at least set \`environment:\`.`
    );
  }
  if (typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new DeploymentConfigError(
      `${source} must be a YAML mapping (key: value), not ${
        Array.isArray(parsed) ? "a list" : typeof parsed
      }.`
    );
  }

  return parsed as DeploymentConfigFile;
}

/**
 * Replace every `${NAME}` in the config's string values with that environment
 * variable.
 *
 * This keeps an environment's identity (account, hostname, hosted zone) out of
 * the repository: the file names the variable, CI or the operator's shell sets
 * it. Only string values are expanded, never keys, and an unset or empty
 * variable is an error rather than an empty string, so a missing CI variable
 * cannot deploy an environment with a blank hostname.
 *
 * @throws {DeploymentConfigError} If a referenced variable is unset or empty.
 */
export function expandEnvReferences<T>(
  value: T,
  env: NodeJS.ProcessEnv,
  source = "deployment config"
): T {
  if (typeof value === "string") {
    return value.replace(ENV_REFERENCE, (_match, name: string) => {
      const resolved = env[name];
      if (resolved === undefined || resolved === "") {
        throw new DeploymentConfigError(
          `${source} uses \${${name}}, but ${name} is not set. Export it ` +
            `(CI: a project CI/CD variable) and re-run.`
        );
      }
      return resolved;
    }) as T;
  }
  if (Array.isArray(value)) {
    return value.map((item) => expandEnvReferences(item, env, source)) as T;
  }
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [
        key,
        expandEnvReferences(item, env, source),
      ])
    ) as T;
  }
  return value;
}

/**
 * Read, parse, and resolve the deployment config for an environment.
 *
 * Account and region fall back to the ambient AWS environment when the file
 * omits them, so a config can stay portable across accounts — discovery never
 * overrides an explicit value.
 *
 * @param configDir Absolute path to the `config/` directory.
 * @param environment Environment name (also the config filename).
 * @param discovered Detected account/region; defaults to the AWS_* env vars.
 * @param env Where `${NAME}` references in the file resolve; defaults to the
 *   process environment.
 * @throws {DeploymentConfigError} If the file is missing, malformed, or invalid,
 *   or references an unset variable.
 */
export function loadDeploymentConfig(
  configDir: string,
  environment: string,
  discovered: { account?: string; region?: string } = {
    account: process.env.CDK_DEFAULT_ACCOUNT || process.env.AWS_ACCOUNT,
    region:
      process.env.AWS_DEFAULT_REGION ||
      process.env.AWS_REGION ||
      process.env.CDK_DEFAULT_REGION,
  },
  env: NodeJS.ProcessEnv = process.env
): ResolvedDeploymentConfig {
  const configPath = configPathFor(configDir, environment);
  const relative = `config/${DEPLOYMENTS_DIR}/${environment}.yaml`;

  if (!fs.existsSync(configPath)) {
    throw new DeploymentConfigError(
      `No deployment config for environment "${environment}" ` +
        `(looked in ${configPath}).\n` +
        `  Scaffold one:  TARGET=${environment} make new-env\n` +
        `  That writes ${relative} from the template — edit it and re-run.`
    );
  }

  const resolved = resolveDeploymentConfig(
    expandEnvReferences(
      parseDeploymentConfig(fs.readFileSync(configPath, "utf-8"), relative),
      env,
      relative
    ),
    discovered
  );

  // The filename is how every deploy script finds this config (TARGET), so a
  // mismatch would deploy one environment's config under another's name.
  if (resolved.environment !== environment) {
    throw new DeploymentConfigError(
      `${relative} declares environment: "${resolved.environment}", but it is ` +
        `named for "${environment}". These must match — the filename is how ` +
        `the deploy scripts locate an environment's config.`
    );
  }

  return resolved;
}
