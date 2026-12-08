"use client";

import { cn } from "@/lib/utils";
import { FIELD_INPUT, Field, MARKDOWN_INPUT } from "./admin-parts";

/**
 * A skill's editable content fields, shared by the platform Skills pane and the
 * workspace Skills pane: both store the same description, Markdown
 * instructions, SDK scopes and lead-only flag.
 */

export interface SkillDraft {
    description: string;
    instructions: string;
    sdk_scopes: string;
    lead_only: boolean;
}

export const EMPTY_DRAFT: SkillDraft = {
    description: "",
    instructions: "",
    sdk_scopes: "",
    lead_only: false,
};

/** A draft's fields as the API takes them; scopes split on commas and spaces. */
export function toFields<T extends Partial<SkillDraft>>({ sdk_scopes, ...rest }: T) {
    return sdk_scopes === undefined
        ? rest
        : { ...rest, sdk_scopes: sdk_scopes.split(/[\s,]+/).filter(Boolean) };
}

export function SkillFields({
    draft,
    onChange,
}: {
    draft: SkillDraft;
    onChange: (draft: SkillDraft) => void;
}) {
    return (
        <>
            <Field label="Description">
                <textarea
                    aria-label="Description"
                    data-testid="skill-description-input"
                    value={draft.description}
                    onChange={(e) => onChange({ ...draft, description: e.target.value })}
                    rows={2}
                    placeholder="When the agent should use this skill"
                    className={FIELD_INPUT}
                />
            </Field>
            <Field label="Instructions (markdown)">
                <textarea
                    aria-label="Instructions"
                    data-testid="skill-instructions-input"
                    value={draft.instructions}
                    onChange={(e) => onChange({ ...draft, instructions: e.target.value })}
                    rows={12}
                    placeholder="The playbook loaded when the skill activates"
                    className={MARKDOWN_INPUT}
                />
            </Field>
            <Field label="SDK scopes">
                <input
                    aria-label="SDK scopes"
                    data-testid="skill-scopes-input"
                    value={draft.sdk_scopes}
                    onChange={(e) => onChange({ ...draft, sdk_scopes: e.target.value })}
                    placeholder="e.g. ml, analytics — offered only when all are available"
                    className={cn(FIELD_INPUT, "font-mono")}
                />
            </Field>
            <label className="flex items-center gap-1.5 text-[10px] text-content-secondary">
                <input
                    type="checkbox"
                    aria-label="Lead only"
                    data-testid="skill-lead-only-input"
                    checked={draft.lead_only}
                    onChange={(e) => onChange({ ...draft, lead_only: e.target.checked })}
                    className="h-3 w-3 accent-primary"
                />
                Lead only — withhold from spawned workers
            </label>
        </>
    );
}
