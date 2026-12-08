/**
 * Platform LLM administration types (Entmoot admin/llm routes).
 *
 * Types sourced from `generated/entmoot.d.ts`; enum const maps come from the
 * auto-generated `enums.ts`. The helper functions mirror the server-side
 * identity contracts in `entmoot/domain/models/llm.py`, so client-side
 * validation rejects exactly what the API would reject.
 */

import type { components } from "./generated/entmoot";

export type LLMSettings = components["schemas"]["LLMSettings"];
/**
 * `confirm_clear` is optional here although the generated schema marks it
 * required (openapi-typescript treats server-defaulted fields as present):
 * the server defaults it to false, and callers send it only when explicitly
 * clearing the routing chain.
 */
export type LLMSettingsUpdateRequest = Omit<
    components["schemas"]["LLMSettingsUpdateRequest"],
    "confirm_clear"
> & {
    confirm_clear?: boolean;
};
export type LLMSettingsHistoryEntry =
    components["schemas"]["LLMSettingsHistoryEntry"];
export type ModelRef = components["schemas"]["ModelRef"];
export type ModelTestResult = components["schemas"]["ModelTestResult"];
export type ModelGovernancePolicy =
    components["schemas"]["ModelGovernancePolicy"];
export type ModelIdPolicyRule = components["schemas"]["ModelIdPolicyRule"];
export type ModelCapabilities = components["schemas"]["ModelCapabilities"];
export type DiscoveredModel = components["schemas"]["DiscoveredModel"];
export type ModelDiscoveryStatus =
    components["schemas"]["ModelDiscoveryStatus"];
export type OpenAIGatewayConfig =
    components["schemas"]["OpenAIGatewayConfig"];

export {
    LLMProvider,
    ModelAvailability,
    ModelPolicyAction,
    ModelRoutingScope,
} from "./enums";

/** Discovery scope for one refresh; omitted means the configured default. */
export type ModelDiscoveryRegionScope = "single-region" | "all-regions";

/**
 * Mirrors `ModelRef.key` server-side: provider|region|project_id|model_id.
 *
 * The chain-duplicate check uses this composite identity, NOT the bare
 * model_id — the same model in two regions is two legal chain members.
 */
export function modelRefKey(ref: ModelRef): string {
    return [ref.provider, ref.region, ref.project_id ?? "", ref.model_id].join(
        "|",
    );
}

/**
 * Mirrors `ModelIdPolicyRule.selector`: (pattern, provider, routing_scope,
 * geography, region), with empty strings for unset selectors. Two rules with
 * the same selector are ambiguous and the API rejects them.
 */
export function ruleSelector(rule: ModelIdPolicyRule): string {
    return [
        rule.model_id_pattern,
        rule.provider ?? "",
        rule.routing_scope ?? "",
        rule.geography ?? "",
        rule.region ?? "",
    ].join("|");
}

/**
 * Compile a governance glob to an anchored, case-sensitive RegExp.
 *
 * Mirrors Python's `fnmatchcase` for the subset the pattern charset permits:
 * the server rejects `[`/`]`, so only `*` (any run, including empty) and `?`
 * (exactly one character) carry glob meaning — everything else is literal.
 */
function globToRegExp(pattern: string): RegExp {
    const escaped = pattern.replace(/[.+^${}()|[\]\\]/g, "\\$&");
    return new RegExp(
        `^${escaped.replace(/\*/g, "[\\s\\S]*").replace(/\?/g, "[\\s\\S]")}$`,
    );
}

/**
 * Mirrors `entmoot/domain/model_governance.py::_rule_matches`: the glob must
 * match the ref's `model_id` and every non-null selector dimension must equal
 * the ref's field; a null dimension is a wildcard. First-match ordering is the
 * caller's concern (`evaluate_model_access` server-side).
 */
export function ruleMatchesRef(rule: ModelIdPolicyRule, ref: ModelRef): boolean {
    if (!globToRegExp(rule.model_id_pattern).test(ref.model_id)) return false;
    if (rule.provider != null && rule.provider !== ref.provider) return false;
    if (rule.routing_scope != null && rule.routing_scope !== ref.routing_scope) {
        return false;
    }
    if (rule.geography != null && rule.geography !== (ref.geography ?? null)) {
        return false;
    }
    if (rule.region != null && rule.region !== ref.region) return false;
    return true;
}
