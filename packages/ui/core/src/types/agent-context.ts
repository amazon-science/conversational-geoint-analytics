/**
 * Platform agent-context administration types (Entmoot admin skills,
 * context-blocks and system-prompt routes).
 *
 * Types sourced from `generated/entmoot.d.ts`; the `SkillOrigin` const map comes
 * from the auto-generated `enums.ts`. Validation is the API's alone.
 */

import type { components } from "./generated/entmoot";

export type Skill = components["schemas"]["Skill"];
/**
 * `lead_only` and `enabled` are optional here although the generated schema
 * marks them required (openapi-typescript treats server-defaulted fields as
 * present): the server defaults them, so a caller sends them only to override.
 */
export type SkillCreate = Omit<
    components["schemas"]["SkillCreate"],
    "lead_only" | "enabled"
> & {
    lead_only?: boolean;
    enabled?: boolean;
};
export type SkillPatch = components["schemas"]["SkillPatch"];
export type SkillReset = components["schemas"]["SkillReset"];

export type ContextBlock = components["schemas"]["ContextBlock"];
/** `position` and `enabled` are server-defaulted, as with `SkillCreate`. */
export type ContextBlockCreate = Omit<
    components["schemas"]["ContextBlockCreate"],
    "position" | "enabled"
> & {
    position?: number;
    enabled?: boolean;
};
export type ContextBlockPatch = components["schemas"]["ContextBlockPatch"];

export type SystemPrompt = components["schemas"]["SystemPrompt"];
export type SystemPromptUpdate = components["schemas"]["SystemPromptUpdate"];
export type SystemPromptReset = components["schemas"]["SystemPromptReset"];

export { SkillOrigin } from "./enums";
