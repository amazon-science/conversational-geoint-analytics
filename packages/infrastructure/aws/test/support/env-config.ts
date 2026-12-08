/**
 * Shared EnvironmentConfig factory for stack tests.
 *
 * Before this existed, ten test files each inlined a full EnvironmentConfig
 * literal, so every field added to the interface meant editing all ten. This
 * builds a valid config from the real defaults and lets a test override just
 * the fields it cares about.
 *
 * Prefer this in new tests. `getEnvironmentConfig` itself is exercised directly
 * in `test/config/environments.test.ts`; this factory is for the stack tests,
 * which need *a* valid config, not to re-test its derivation.
 */

import { EnvironmentConfig, getEnvironmentConfig } from "../../lib/config/environments";
import type { EdgeInput } from "../../lib/config/edge";

/**
 * Overrides a test may supply.
 *
 * `edge` takes the DECLARATION, not the resolved shape, so a test states what an
 * operator would write and the real derivation produces the rest — a test cannot
 * assert against a shape the resolver would never produce. `hostname` and
 * `hostedZoneId` are omitted because they are `domainName`/`hostedZoneId` here,
 * matching the resolver's own signature.
 */
export type EnvConfigOverrides = Partial<Omit<EnvironmentConfig, "edge">> & {
  readonly edge?: Omit<EdgeInput, "hostname" | "hostedZoneId">;
};

/**
 * Build an EnvironmentConfig for tests.
 *
 * Starts from `getEnvironmentConfig` (so it always has every field the real
 * resolver produces) and applies overrides on top.
 *
 * @param overrides Fields to override; anything omitted uses the integ-tier default.
 */
export function makeEnvConfig(
  overrides: EnvConfigOverrides = {}
): EnvironmentConfig {
  const { edge, ...rest } = overrides;
  const base = getEnvironmentConfig(
    rest.name ?? "integ",
    rest.account ?? "123456789012",
    rest.region ?? "us-east-1",
    rest.domainName ?? "integ.example.com",
    rest.hostedZoneId ?? "Z1234567890ABC",
    undefined,
    undefined,
    {},
    { edge }
  );
  return { ...base, ...rest };
}
