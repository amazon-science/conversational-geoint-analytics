"use client";

import { useState } from "react";
import { BookOpen, Plus, Trash2 } from "lucide-react";
import { SkillSource } from "@fangorn/core";
import type { WorkspaceSkill } from "@fangorn/core";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { cn } from "@/lib/utils";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import {
    useCreateWorkspaceSkill,
    useDeleteWorkspaceSkill,
    useUpdateWorkspaceSkill,
    useWorkspaceSkills,
} from "@/hooks/use-workspace-skills";
import { EMPTY_DRAFT, SkillFields, toFields } from "./skill-fields";
import type { SkillDraft } from "./skill-fields";
import {
    Badge,
    ConfirmButton,
    CreatePanel,
    EditorPanel,
    EmptyList,
    FIELD_INPUT,
    Field,
    RecordRow,
    SECONDARY_BUTTON,
    Spinner,
    WriteError,
    changedFields,
    rowTitle,
    useOpenEditor,
} from "./admin-parts";

/**
 * Workspace Skills: the skills this workspace's chat agent is offered.
 *
 * Platform skills come first and are read-only here (their playbooks are the
 * platform's and are not shown). The workspace's own skills follow;
 * those who may manage the workspace create, edit, toggle and delete them
 * under the same optimistic-revision rules as the admin Skills pane. Everyone
 * else sees the list read-only. A workspace skill whose name a platform skill
 * has since taken is `Shadowed`: the platform one is offered instead.
 */

const SHADOWED_TITLE =
    "A platform skill now has this name, so the agent is offered that one instead. Rename or delete this skill.";

function draftOf(skill: WorkspaceSkill): SkillDraft {
    return {
        description: skill.description,
        instructions: skill.instructions ?? "",
        sdk_scopes: (skill.sdk_scopes ?? []).join(", "),
        lead_only: skill.lead_only,
    };
}

function SourceBadges({ skill }: { skill: WorkspaceSkill }) {
    return (
        <>
            {skill.source === SkillSource.PLATFORM ? (
                <Badge className="bg-muted text-content-tertiary">Platform</Badge>
            ) : (
                <Badge className="bg-primary/15 text-primary-text">Workspace</Badge>
            )}
            {skill.shadowed && (
                <span title={SHADOWED_TITLE} data-testid="workspace-skill-shadowed">
                    <Badge className="bg-warning/15 text-warning-text">Shadowed</Badge>
                </span>
            )}
            {skill.lead_only && (
                <Badge className="bg-muted text-content-tertiary">Lead only</Badge>
            )}
        </>
    );
}

function RowSummary({ skill }: { skill: WorkspaceSkill }) {
    return (
        <>
            <div className="flex items-center gap-1.5">
                <span className={cn(rowTitle(skill.enabled), "font-mono")}>
                    {skill.name}
                </span>
                <SourceBadges skill={skill} />
            </div>
            <p className="truncate text-[10px] text-content-tertiary">
                {skill.description}
            </p>
        </>
    );
}

/** What anyone may see of a skill they cannot change. */
function SkillDetails({ skill }: { skill: WorkspaceSkill }) {
    return (
        <div
            data-testid="workspace-skill-details"
            className="mx-2 mb-2 rounded border border-border/60 p-2 space-y-1.5 text-[10px]"
        >
            <p className="text-content-secondary whitespace-pre-wrap">
                {skill.description}
            </p>
            {skill.sdk_scopes.length > 0 && (
                <p className="text-content-tertiary">
                    Offered when these SDK scopes are available:{" "}
                    <span className="font-mono">{skill.sdk_scopes.join(", ")}</span>
                </p>
            )}
            {skill.source === SkillSource.PLATFORM ? (
                <p className="text-content-tertiary">
                    Managed by your platform administrators.
                </p>
            ) : (
                <pre className="max-h-64 overflow-auto rounded bg-muted/40 p-1.5 font-mono whitespace-pre-wrap text-content-secondary">
                    {skill.instructions}
                </pre>
            )}
        </div>
    );
}

function SkillEditor({
    skill,
    base,
    onBaseChange,
    onDeleted,
}: {
    skill: WorkspaceSkill;
    base: WorkspaceSkill;
    onBaseChange: (base: WorkspaceSkill) => void;
    onDeleted: () => void;
}) {
    const [draft, setDraft] = useState(() => draftOf(base));
    const update = useUpdateWorkspaceSkill();
    const remove = useDeleteWorkspaceSkill();

    const seed = (next: WorkspaceSkill) => {
        onBaseChange(next);
        setDraft(draftOf(next));
    };
    const reload = () => {
        update.reset();
        seed(skill);
    };
    const changes = toFields(changedFields(draftOf(base), draft));

    return (
        <div data-testid="workspace-skill-editor">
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
                    <ConfirmButton
                        label="Delete"
                        confirmLabel="Confirm delete"
                        pendingLabel="Deleting..."
                        isPending={remove.isPending}
                        icon={<Trash2 className="h-3 w-3" />}
                        testId="workspace-skill-delete"
                        onConfirm={() =>
                            remove.mutate(skill.name, { onSuccess: onDeleted })
                        }
                    />
                }
            >
                <SkillFields draft={draft} onChange={setDraft} />
                <WriteError error={update.error} onReload={reload} />
                <WriteError error={remove.error} />
            </EditorPanel>
        </div>
    );
}

function NewSkillForm({
    onCreated,
    onCancel,
}: {
    onCreated: (skill: WorkspaceSkill) => void;
    onCancel: () => void;
}) {
    const [name, setName] = useState("");
    const [draft, setDraft] = useState(EMPTY_DRAFT);
    const create = useCreateWorkspaceSkill();

    return (
        <div data-testid="workspace-skill-create-form">
            <CreatePanel
                heading="New workspace skill"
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
                        data-testid="skill-name-input"
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                        placeholder="my-skill"
                        className={cn(FIELD_INPUT, "font-mono")}
                    />
                </Field>
                <SkillFields draft={draft} onChange={setDraft} />
            </CreatePanel>
        </div>
    );
}

function SkillsList({
    creating,
    setCreating,
    canManage,
    skills,
}: {
    creating: boolean;
    setCreating: (open: boolean) => void;
    canManage: boolean;
    skills: WorkspaceSkill[];
}) {
    const toggle = useUpdateWorkspaceSkill();
    const editor = useOpenEditor((skill: WorkspaceSkill) => skill.name, draftOf);
    const [viewing, setViewing] = useState<string | null>(null);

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
            {skills.length === 0 && <EmptyList>No skills.</EmptyList>}
            {skills.map((skill) => {
                const rowProps = {
                    "data-testid": "workspace-skill-row",
                    "data-skill-name": skill.name,
                    "data-skill-source": skill.source,
                };
                const isEditable =
                    canManage && skill.source === SkillSource.WORKSPACE;
                if (!isEditable) {
                    const isOpen = viewing === skill.name;
                    return (
                        <div key={`${skill.source}:${skill.name}`} {...rowProps}>
                            <button
                                type="button"
                                aria-expanded={isOpen}
                                onClick={() => setViewing(isOpen ? null : skill.name)}
                                className={cn(
                                    "block w-full text-left px-2 py-1.5 border-b border-border/40 hover:bg-muted/40",
                                    isOpen && "bg-muted/60",
                                )}
                            >
                                <RowSummary skill={skill} />
                            </button>
                            {isOpen && <SkillDetails skill={skill} />}
                        </div>
                    );
                }
                const base = editor.baseFor(skill);
                return (
                    <div key={`${skill.source}:${skill.name}`} {...rowProps}>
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
                            <RowSummary skill={skill} />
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

export function WorkspaceSkillsViewport(_props: ViewportProps) {
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);
    const { data, isLoading, error } = useWorkspaceSkills();
    const [creating, setCreating] = useState(false);
    const canManage = data?.can_manage ?? false;

    return (
        <div
            data-testid="workspace-skills-pane"
            data-can-manage={canManage}
            className="flex flex-col h-full overflow-hidden"
        >
            <div className="flex items-center h-[26px] px-2 border-b border-border shrink-0">
                <BookOpen className="h-[10px] w-[10px] text-content-tertiary mr-1.5" />
                <span className="text-[10px] font-medium text-content-secondary">
                    Workspace skills
                </span>
                {canManage && (
                    <button
                        data-testid="workspace-skills-new"
                        onClick={() => setCreating(true)}
                        disabled={creating}
                        className={cn(SECONDARY_BUTTON, "ml-auto")}
                    >
                        <Plus className="h-3 w-3" />
                        New skill
                    </button>
                )}
            </div>
            <div className="flex-1 overflow-y-auto">
                {!workspaceId ? (
                    <EmptyList>No workspace selected.</EmptyList>
                ) : isLoading ? (
                    <Spinner />
                ) : error ? (
                    <div className="p-2">
                        <WriteError error={error} />
                    </div>
                ) : (
                    <>
                        {!canManage && (
                            <p
                                data-testid="workspace-skills-read-only"
                                className="px-2 pt-1.5 text-[10px] text-content-tertiary"
                            >
                                Read-only — workspace owners manage these skills.
                            </p>
                        )}
                        <SkillsList
                            creating={creating}
                            setCreating={setCreating}
                            canManage={canManage}
                            skills={data?.items ?? []}
                        />
                    </>
                )}
            </div>
        </div>
    );
}
