"use client";

import { useState } from "react";
import { FileText, RotateCcw } from "lucide-react";
import type { SystemPrompt } from "@fangorn/core";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import {
    useResetSystemPrompt,
    useSystemPrompt,
    useUpdateSystemPrompt,
} from "@/hooks/use-agent-context-admin";
import {
    AdminViewportFrame,
    Badge,
    ConfirmButton,
    EditorPanel,
    Field,
    MARKDOWN_INPUT,
    SECONDARY_BUTTON,
    Spinner,
    WriteError,
} from "./admin-parts";

/**
 * System Prompt: the chat agent's base prompt, a Jinja template. An admin
 * override replaces the shipped prompt; reset removes the override. The editor
 * keeps the revision it opened with, so a concurrent edit 409s on save. An
 * override saved against an older shipped prompt is flagged until re-saved,
 * and the shipped template can be viewed read-only beside an override.
 */

function SystemPromptEditor({ prompt }: { prompt: SystemPrompt }) {
    const [base, setBase] = useState(prompt);
    const [template, setTemplate] = useState(prompt.template);
    const [showShipped, setShowShipped] = useState(false);
    const update = useUpdateSystemPrompt();
    const reset = useResetSystemPrompt();

    const seed = (next: SystemPrompt) => {
        setBase(next);
        setTemplate(next.template);
    };
    const reload = () => {
        update.reset();
        reset.reset();
        seed(prompt);
    };

    return (
        <EditorPanel
            base={base}
            isDirty={template !== base.template}
            isSaving={update.isPending}
            onSave={() =>
                update.mutate(
                    { expected_revision: base.revision, template },
                    {
                        onSuccess: (next) => {
                            reset.reset();
                            seed(next);
                        },
                    },
                )
            }
            onDiscard={() => setTemplate(base.template)}
            actions={
                base.is_modified && (
                    <ConfirmButton
                        label="Reset to default"
                        confirmLabel="Confirm reset"
                        pendingLabel="Resetting..."
                        isPending={reset.isPending}
                        title="Restore the shipped prompt"
                        icon={<RotateCcw className="h-3 w-3" />}
                        onConfirm={() =>
                            reset.mutate(
                                { expected_revision: base.revision },
                                {
                                    onSuccess: (next) => {
                                        update.reset();
                                        seed(next);
                                    },
                                },
                            )
                        }
                    />
                )
            }
        >
            <div className="flex items-start gap-1.5">
                <p className="flex-1 text-[10px] text-content-tertiary">
                    The chat agent&apos;s base prompt. Variables:{" "}
                    <code>{"{{ current_date }}"}</code>,{" "}
                    <code>{"{{ current_year }}"}</code>. Applies from the next message in every chat.
                </p>
                {base.is_modified && (
                    <Badge className="bg-warning/15 text-warning-text">Modified</Badge>
                )}
            </div>
            {base.shipped_template_changed && (
                <p
                    role="status"
                    className="rounded border border-warning/50 bg-warning/10 px-2 py-1.5 text-[10px] text-warning-text"
                >
                    The shipped prompt has changed since this override was
                    saved, so it may be missing instructions this release
                    relies on. Compare it with the shipped prompt (View
                    shipped prompt below), then save to mark it reviewed.
                </p>
            )}
            <Field label="Template (Jinja)">
                <textarea
                    aria-label="Template"
                    value={template}
                    onChange={(e) => setTemplate(e.target.value)}
                    rows={24}
                    className={MARKDOWN_INPUT}
                />
            </Field>
            {base.is_modified && (
                <button
                    onClick={() => setShowShipped((shown) => !shown)}
                    aria-expanded={showShipped}
                    className={SECONDARY_BUTTON}
                >
                    {showShipped ? "Hide shipped prompt" : "View shipped prompt"}
                </button>
            )}
            {base.is_modified && showShipped && (
                <Field label="Shipped template (read-only)">
                    <textarea
                        aria-label="Shipped template"
                        value={base.shipped_template}
                        readOnly
                        rows={24}
                        className={MARKDOWN_INPUT}
                    />
                </Field>
            )}
            <WriteError error={update.error} onReload={reload} />
            <WriteError error={reset.error} onReload={reload} />
        </EditorPanel>
    );
}

function SystemPromptBody() {
    const { data: prompt, error } = useSystemPrompt();

    if (error) return <WriteError error={error} />;
    if (!prompt) return <Spinner />;
    return (
        <div className="pt-2">
            <SystemPromptEditor prompt={prompt} />
        </div>
    );
}

export function SystemPromptControlViewport(_props: ViewportProps) {
    return (
        <AdminViewportFrame title="System Prompt" icon={FileText}>
            {() => <SystemPromptBody />}
        </AdminViewportFrame>
    );
}
