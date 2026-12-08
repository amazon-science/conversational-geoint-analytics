/**
 * Deployment config generator.
 *
 * Resolves `config/deployments/<env>.yaml` and emits it in the two shapes its
 * consumers need:
 *
 *   --env-contract   `KEY='value'` lines that `_deploy-common.sh` sources, so
 *                    every deploy script inherits the same resolved values
 *                    instead of re-deriving them by hand.
 *   --cdk-context    `-c key=value` arguments the deploy scripts pass to
 *                    `cdk deploy` as CDK_EXTRA_ARGS. This is what makes the
 *                    config actually reach the stacks.
 *
 * Both modes read ONLY the local config file — no AWS calls — so they work
 * offline, and preflight can resolve a config before any resource exists.
 *
 * Usage:
 *   npx tsx lib/outputs/values-generator.ts --env <env> --env-contract
 *   npx tsx lib/outputs/values-generator.ts --env <env> --cdk-context
 */

import * as path from "path";
import { fileURLToPath } from "url";
import {
  DeploymentConfigError,
  renderCdkContext,
  renderEnvContract,
} from "../config/deployment-config";
import { loadDeploymentConfig } from "../config/deployment-config-loader";
import { formatCdkContextArgs } from "./cdk-context-args";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

/** Absolute path to `packages/infrastructure/config`. */
function configDir(): string {
  return path.join(__dirname, "..", "..", "..", "config");
}

/**
 * Emit the resolved config as `KEY=value` lines for the deploy scripts.
 *
 * Shell-quoted so a value containing spaces or globs cannot break the
 * `eval`/`source` that consumes this.
 */
function printEnvContract(environment: string): void {
  const config = loadDeploymentConfig(configDir(), environment);
  const contract = renderEnvContract(config);
  for (const [key, value] of Object.entries(contract)) {
    console.log(`${key}='${value.replace(/'/g, "'\\''")}'`);
  }
}

/** Emit the resolved config as `-c key=value` arguments for `cdk deploy`. */
function printCdkContext(environment: string): void {
  const config = loadDeploymentConfig(configDir(), environment);
  console.log(formatCdkContextArgs(renderCdkContext(config)));
}

function main(): void {
  const args = process.argv.slice(2);
  const envIndex = args.indexOf("--env");
  const envContract = args.includes("--env-contract");
  const cdkContext = args.includes("--cdk-context");

  // A mode is required: there is no useful default, and silently doing nothing
  // would look like a config that resolved to empty.
  if (envIndex === -1 || (!envContract && !cdkContext)) {
    console.error("Usage: npx tsx values-generator.ts --env <environment> <mode>");
    console.error("");
    console.error("Options:");
    console.error("  --env <name>     Environment name (e.g., integ, review, my-region)");
    console.error(
      "  --env-contract   Emit KEY=value lines from config/deployments/<env>.yaml"
    );
    console.error(
      "  --cdk-context    Emit -c key=value args from config/deployments/<env>.yaml"
    );
    process.exit(1);
  }

  const environment = args[envIndex + 1];
  if (envContract) printEnvContract(environment);
  if (cdkContext) printCdkContext(environment);
}

try {
  main();
} catch (err) {
  // A config error is operator-actionable: print the message it carries, not a
  // stack trace into CDK internals.
  if (err instanceof DeploymentConfigError) {
    console.error(`Configuration error: ${err.message}`);
    process.exit(1);
  }
  console.error("Error:", err);
  process.exit(1);
}
