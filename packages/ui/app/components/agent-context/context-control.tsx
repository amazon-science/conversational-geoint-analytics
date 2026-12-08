"use client";

import { useState } from "react";
import { ScrollText, Trash2 } from "lucide-react";
import type { ContextBlock } from "@fangorn/core";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import {
    useContextBlocks,
    useCreateContextBlock,
    useDeleteContextBlock,
    useUpdateContextBlock,
} from "@/hooks/use-agent-context-admin";
import {
    AdminViewportFrame,
    ConfirmButton,
    CreatePanel,
    EditorPanel,
    EmptyList,
    FIELD_INPUT,
    Field,
    MARKDOWN_INPUT,
    RecordRow,
    Spinner,
    WriteError,
    changedFields,
    rowTitle,
    useOpenEditor,
} from "./admin-parts";

/**
 * Context: the platform's always-on agent instructions. Every enabled block is
 * appended to every chat agent's system prompt in ascending `position` order.
 */

interface BlockDraft {
    title: string;
    body: string;
    position: string;
}

function draftOf(block: ContextBlock): BlockDraft {
    return {
        title: block.title,
        body: block.body,
        position: String(block.position),
    };
}

/** A draft's fields as the API takes them; an emptied position is no change. */
function toFields<T extends Partial<BlockDraft>>({ position, ...rest }: T) {
    return position ? { ...rest, position: Number(position) } : rest;
}

function BlockFields({
    draft,
    onChange,
}: {
    draft: BlockDraft;
    onChange: (draft: BlockDraft) => void;
}) {
    return (
        <>
            <div className="flex gap-2">
                <Field label="Title" className="flex-1">
                    <input
                        aria-label="Title"
                        value={draft.title}
                        onChange={(e) => onChange({ ...draft, title: e.target.value })}
                        className={FIELD_INPUT}
                    />
                </Field>
                <Field label="Position" className="w-[72px]">
                    <input
                        aria-label="Position"
                        type="number"
                        step={1}
                        value={draft.position}
                        onChange={(e) => onChange({ ...draft, position: e.target.value })}
                        className={FIELD_INPUT}
                    />
                </Field>
            </div>
            <Field label="Body (markdown)">
                <textarea
                    aria-label="Body"
                    value={draft.body}
                    onChange={(e) => onChange({ ...draft, body: e.target.value })}
                    rows={8}
                    placeholder="An instruction every chat agent should follow"
                    className={MARKDOWN_INPUT}
                />
            </Field>
        </>
    );
}

function BlockEditor({
    block,
    base,
    onBaseChange,
    onDeleted,
}: {
    block: ContextBlock;
    base: ContextBlock;
    onBaseChange: (base: ContextBlock) => void;
    onDeleted: () => void;
}) {
    const [draft, setDraft] = useState(() => draftOf(base));
    const update = useUpdateContextBlock();
    const remove = useDeleteContextBlock();

    const seed = (next: ContextBlock) => {
        onBaseChange(next);
        setDraft(draftOf(next));
    };
    const reload = () => {
        update.reset();
        seed(block);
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
                        id: block.id,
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
                    onConfirm={() => remove.mutate(block.id, { onSuccess: onDeleted })}
                />
            }
        >
            <BlockFields draft={draft} onChange={setDraft} />
            <WriteError error={update.error} onReload={reload} />
            <WriteError error={remove.error} />
        </EditorPanel>
    );
}

function NewBlockForm({
    nextPosition,
    onCreated,
    onCancel,
}: {
    nextPosition: number;
    onCreated: (block: ContextBlock) => void;
    onCancel: () => void;
}) {
    const [draft, setDraft] = useState<BlockDraft>({
        title: "",
        body: "",
        position: String(nextPosition),
    });
    const create = useCreateContextBlock();

    return (
        <CreatePanel
            heading="New context block"
            canCreate={draft.title !== ""}
            isPending={create.isPending}
            error={create.error}
            onCreate={() => create.mutate(toFields(draft), { onSuccess: onCreated })}
            onCancel={onCancel}
        >
            <BlockFields draft={draft} onChange={setDraft} />
        </CreatePanel>
    );
}

function BlocksList({
    creating,
    setCreating,
}: {
    creating: boolean;
    setCreating: (open: boolean) => void;
}) {
    const { data: blocks, isLoading, error } = useContextBlocks();
    const toggle = useUpdateContextBlock();
    const editor = useOpenEditor((block: ContextBlock) => block.id, draftOf);

    if (isLoading) return <Spinner />;
    if (error) return <WriteError error={error} />;

    return (
        <div>
            <p className="px-2 pt-1.5 text-[10px] text-content-tertiary">
                Enabled blocks are added to every chat agent&apos;s system prompt,
                in ascending position order.
            </p>
            {creating && (
                <NewBlockForm
                    nextPosition={Math.max(-1, ...(blocks ?? []).map((b) => b.position)) + 1}
                    onCreated={(block) => {
                        setCreating(false);
                        editor.open(block);
                    }}
                    onCancel={() => setCreating(false)}
                />
            )}
            <div className="px-2 pt-1">
                <WriteError error={toggle.error} onReload={toggle.reset} />
            </div>
            {!blocks?.length && <EmptyList>No context blocks.</EmptyList>}
            {blocks?.map((block) => {
                const base = editor.baseFor(block);
                return (
                    <div key={block.id}>
                        <RecordRow
                            label={block.title}
                            isEnabled={block.enabled}
                            isOpen={base !== null}
                            isToggling={toggle.isPending}
                            onOpen={() => editor.toggle(block)}
                            onToggle={(enabled) =>
                                toggle.mutate(
                                    {
                                        id: block.id,
                                        patch: {
                                            expected_revision: block.revision,
                                            enabled,
                                        },
                                    },
                                    { onSuccess: editor.rebase },
                                )
                            }
                        >
                            <div className="flex items-center gap-1.5">
                                <span className="w-6 shrink-0 text-right font-mono text-[9px] text-content-tertiary">
                                    {block.position}
                                </span>
                                <span className={rowTitle(block.enabled)}>
                                    {block.title}
                                </span>
                            </div>
                        </RecordRow>
                        {base && (
                            <BlockEditor
                                block={block}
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

export function ContextControlViewport(_props: ViewportProps) {
    return (
        <AdminViewportFrame title="Context" icon={ScrollText} newLabel="New block">
            {(creating, setCreating) => (
                <BlocksList creating={creating} setCreating={setCreating} />
            )}
        </AdminViewportFrame>
    );
}
