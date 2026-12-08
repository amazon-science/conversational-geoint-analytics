"use client";

import { useState } from "react";
import { BookOpen, RotateCcw, Trash2 } from "lucide-react";
import { SkillOrigin } from "@fangorn/core";
import type { Skill } from "@fangorn/core";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { cn } from "@/lib/utils";
import {
    useCreateSkill,
    useDeleteSkill,
    useResetSkill,
    useSkills,
    useUpdateSkill,
} from "@/hooks/use-agent-context-admin";
import { EMPTY_DRAFT, SkillFields, toFields } from "./skill-fields";
import type { SkillDraft } from "./skill-fields";
import {
    AdminViewportFrame,
    Badge,
    ConfirmButton,
    CreatePanel,
    EditorPanel,
    EmptyList,
    FIELD_INPUT,
    Field,
    RecordRow,
    Spinner,
    WriteError,
    changedFields,
    rowTitle,
    useOpenEditor,
} from "./admin-parts";

/**
 * Skills: the platform's on-demand agent playbooks. Only name and description
 * sit in every system prompt; instructions load when the agent activates the
 * skill. Built-ins can be edited, disabled or reset, never deleted.
 */

function draftOf(skill: Skill): SkillDraft {
    return {
        description: skill.description,
        instructions: skill.instructions,
        sdk_scopes: (skill.sdk_scopes ?? []).join(", "),
        lead_only: skill.lead_only,
    };
}

function SkillEditor({
    skill,
    base,
    onBaseChange,
    onDeleted,
}: {
    skill: Skill;
    base: Skill;
    onBaseChange: (base: Skill) => void;
    onDeleted: () => void;
}) {
    const [draft, setDraft] = useState(() => draftOf(base));
    const update = useUpdateSkill();
    const reset = useResetSkill();
    const remove = useDeleteSkill();

    const seed = (next: Skill) => {
        onBaseChange(next);
        setDraft(draftOf(next));
    };
    const reload = () => {
        update.reset();
        reset.reset();
        seed(skill);
    };
    const changes = toFields(changedFields(draftOf(base), draft));

    return (
        <EditorPanel
            base={base}
            isDirty={Object.keys(changes).length > 0}
            isSaving={update.isPending}
            onSave={() =>
                update.mutate(
                    {
                        name: skill.name,
                        patch: { expected_revision: base.revision, ...changes },
                    },
                    { onSuccess: seed },
                )
            }
            onDiscard={() => setDraft(draftOf(base))}
            actions={
                skill.origin === SkillOrigin.BUILTIN ? (
                    <ConfirmButton
                        label="Reset to default"
                        confirmLabel="Confirm reset"
                        pendingLabel="Resetting..."
                        isPending={reset.isPending}
                        disabled={!skill.is_modified}
                        title={
                            skill.is_modified
                                ? "Restore the seeded default"
                                : "Already the seeded default"
                        }
                        icon={<RotateCcw className="h-3 w-3" />}
                        onConfirm={() =>
                            reset.mutate(
                                {
                                    name: skill.name,
                                    reset: { expected_revision: base.revision },
                                },
                                {
                                    onSuccess: (next) => {
                                        update.reset();
                                        seed(next);
                                    },
                                },
                            )
                        }
                    />
                ) : (
                    <ConfirmButton
                        label="Delete"
                        confirmLabel="Confirm delete"
                        pendingLabel="Deleting..."
                        isPending={remove.isPending}
                        icon={<Trash2 className="h-3 w-3" />}
                        onConfirm={() =>
                            remove.mutate(skill.name, { onSuccess: onDeleted })
                        }
                    />
                )
            }
        >
            <SkillFields draft={draft} onChange={setDraft} />
            <WriteError error={update.error} onReload={reload} />
            <WriteError error={reset.error} onReload={reload} />
            <WriteError error={remove.error} />
        </EditorPanel>
    );
}

function NewSkillForm({
    onCreated,
    onCancel,
}: {
    onCreated: (skill: Skill) => void;
    onCancel: () => void;
}) {
    const [name, setName] = useState("");
    const [draft, setDraft] = useState(EMPTY_DRAFT);
    const create = useCreateSkill();

    return (
        <CreatePanel
            heading="New custom skill"
            canCreate={name !== ""}
            isPending={create.isPending}
            error={create.error}
            onCreate={() =>
                create.mutate({ name, ...toFields(draft) }, { onSuccess: onCreated })
            }
            onCancel={onCancel}
        >
            <Field label="Name">
                <input
                    aria-label="Name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="my-skill"
                    className={cn(FIELD_INPUT, "font-mono")}
                />
            </Field>
            <SkillFields draft={draft} onChange={setDraft} />
        </CreatePanel>
    );
}

function SkillsList({
    creating,
    setCreating,
}: {
    creating: boolean;
    setCreating: (open: boolean) => void;
}) {
    const { data: skills, isLoading, error } = useSkills();
    const toggle = useUpdateSkill();
    const editor = useOpenEditor((skill: Skill) => skill.name, draftOf);

    if (isLoading) return <Spinner />;
    if (error) return <WriteError error={error} />;

    return (
        <div>
            {creating && (
                <NewSkillForm
                    onCreated={(skill) => {
                        setCreating(false);
                        editor.open(skill);
                    }}
                    onCancel={() => setCreating(false)}
                />
            )}
            <div className="px-2 pt-1">
                <WriteError error={toggle.error} onReload={toggle.reset} />
            </div>
            {!skills?.length && <EmptyList>No skills.</EmptyList>}
            {skills?.map((skill) => {
                const base = editor.baseFor(skill);
                return (
                    <div key={skill.name}>
                        <RecordRow
                            label={skill.name}
                            isEnabled={skill.enabled}
                            isOpen={base !== null}
                            isToggling={toggle.isPending}
                            onOpen={() => editor.toggle(skill)}
                            onToggle={(enabled) =>
                                toggle.mutate(
                                    {
                                        name: skill.name,
                                        patch: {
                                            expected_revision: skill.revision,
                                            enabled,
                                        },
                                    },
                                    { onSuccess: editor.rebase },
                                )
                            }
                        >
                            <div className="flex items-center gap-1.5">
                                <span className={cn(rowTitle(skill.enabled), "font-mono")}>
                                    {skill.name}
                                </span>
                                {skill.origin === SkillOrigin.BUILTIN ? (
                                    <Badge className="bg-muted text-content-tertiary">
                                        Built-in
                                    </Badge>
                                ) : (
                                    <Badge className="bg-primary/15 text-primary-text">
                                        Custom
                                    </Badge>
                                )}
                                {skill.is_modified && (
                                    <Badge className="bg-warning/15 text-warning-text">
                                        Modified
                                    </Badge>
                                )}
                            </div>
                            <p className="truncate text-[10px] text-content-tertiary">
                                {skill.description}
                            </p>
                        </RecordRow>
                        {base && (
                            <SkillEditor
                                skill={skill}
                                base={base}
                                onBaseChange={editor.open}
                                onDeleted={editor.close}
                            />
                        )}
                    </div>
                );
            })}
        </div>
    );
}

export function SkillsControlViewport(_props: ViewportProps) {
    return (
        <AdminViewportFrame title="Skills" icon={BookOpen} newLabel="New skill">
            {(creating, setCreating) => (
                <SkillsList creating={creating} setCreating={setCreating} />
            )}
        </AdminViewportFrame>
    );
}
