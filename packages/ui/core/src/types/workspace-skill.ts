/**
 * Workspace skill types (Entmoot `/skills` routes): the skills one workspace's
 * chat agent is offered — the enabled platform set plus the workspace's own.
 *
 * Types sourced from `generated/entmoot.d.ts`; the `SkillSource` const map
 * comes from the auto-generated `enums.ts`. Validation is the API's alone.
 */

import type { components } from "./generated/entmoot";

/** One skill in a workspace listing; `instructions` is null for platform skills. */
export type WorkspaceSkill = components["schemas"]["WorkspaceSkillView"];
export type WorkspaceSkillList = components["schemas"]["WorkspaceSkillList"];
/**
 * `lead_only` and `enabled` are optional here although the generated schema
 * marks them required (openapi-typescript treats server-defaulted fields as
 * present): the server defaults them, so a caller sends them only to override.
 */
export type WorkspaceSkillCreate = Omit<
    components["schemas"]["WorkspaceSkillCreate"],
    "lead_only" | "enabled"
> & {
    lead_only?: boolean;
    enabled?: boolean;
};
export type WorkspaceSkillPatch = components["schemas"]["WorkspaceSkillPatch"];

export { SkillSource } from "./enums";
