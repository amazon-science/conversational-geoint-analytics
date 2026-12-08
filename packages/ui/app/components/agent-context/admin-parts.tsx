"use client";

import { useState } from "react";
import type { ComponentType, ReactNode } from "react";
import { AlertTriangle, Loader2, Plus } from "lucide-react";
import { cn } from "@/lib/utils";
import { usePermissions } from "@/hooks/use-permissions";
import { apiErrorMessage, isRevisionConflict } from "@/lib/react-query";

/**
 * Parts shared by the Skills, Context and System Prompt viewports, which
 * list, toggle, edit and create revisioned platform records the same way.
 */

export const FIELD_INPUT =
    "w-full rounded border border-control bg-transparent px-1.5 py-0.5 text-[10px]";
export const MARKDOWN_INPUT = cn(FIELD_INPUT, "font-mono leading-relaxed");
const PRIMARY_BUTTON =
    "text-[10px] px-2 py-0.5 rounded bg-primary/15 text-primary-text disabled:opacity-50";
export const SECONDARY_BUTTON =
    "inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50";
const PANEL = "rounded border border-border/60 p-2 space-y-1.5";

interface Revisioned {
    revision: number;
    updated_by?: string | null;
    updated_at?: string | null;
}

/**
 * Viewport frame gated on `platform:admin`. Without it the body never mounts,
 * so nothing is fetched and a 403 never renders as an error. The create button
 * shows only when a `newLabel` is given.
 */
export function AdminViewportFrame({
    title,
    icon: Icon,
    newLabel,
    children,
}: {
    title: string;
    icon: ComponentType<{ className?: string }>;
    newLabel?: string;
    children: (creating: boolean, setCreating: (open: boolean) => void) => ReactNode;
}) {
    const { can } = usePermissions();
    const [creating, setCreating] = useState(false);
    const isOperator = can("platform:admin");

    return (
        <div className="flex flex-col h-full overflow-hidden">
            <div className="flex items-center h-[26px] px-2 border-b border-border shrink-0">
                <Icon className="h-[10px] w-[10px] text-content-tertiary mr-1.5" />
                <span className="text-[10px] font-medium text-content-secondary">
                    {title}
                </span>
                {isOperator && newLabel && (
                    <button
                        onClick={() => setCreating(true)}
                        disabled={creating}
                        className={cn(SECONDARY_BUTTON, "ml-auto")}
                    >
                        <Plus className="h-3 w-3" />
                        {newLabel}
                    </button>
                )}
            </div>
            {isOperator ? (
                <div className="flex-1 overflow-y-auto">
                    {children(creating, setCreating)}
                </div>
            ) : (
                <p className="px-2 py-4 text-[10px] text-content-tertiary">
                    Platform administrator capability required.
                </p>
            )}
        </div>
    );
}

export function Badge({
    className,
    children,
}: {
    className: string;
    children: ReactNode;
}) {
    return (
        <span
            className={cn(
                "inline-flex shrink-0 items-center rounded-full px-1.5 text-[9px] font-medium",
                className,
            )}
        >
            {children}
        </span>
    );
}

export function Spinner() {
    return (
        <div className="flex h-16 items-center justify-center">
            <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
        </div>
    );
}

export function EmptyList({ children }: { children: ReactNode }) {
    return (
        <p className="px-2 py-4 text-center text-[10px] text-content-tertiary">
            {children}
        </p>
    );
}

/**
 * A write error, inline. A stale revision gets the conflict note; anything
 * else shows the server's message, which names the rule that was broken.
 */
export function WriteError({
    error,
    onReload,
}: {
    error: unknown;
    onReload?: () => void;
}) {
    if (!error) return null;
    if (!isRevisionConflict(error)) {
        return (
            <p role="alert" className="text-[10px] text-destructive-text px-1 py-0.5">
                {apiErrorMessage(error)}
            </p>
        );
    }
    return (
        <div
            role="alert"
            className="rounded border border-warning/50 bg-warning/10 px-2 py-1.5 space-y-1 text-[10px]"
        >
            <p className="flex items-center gap-1 font-medium text-warning-text">
                <AlertTriangle className="h-3 w-3" />
                Changed by someone else — your edit was not applied. Reload to
                see their version.
            </p>
            {onReload && (
                <button onClick={onReload} className={SECONDARY_BUTTON}>
                    Reload
                </button>
            )}
        </div>
    );
}

/** A destructive action that the first click arms and the second performs. */
export function ConfirmButton({
    label,
    confirmLabel,
    pendingLabel,
    isPending,
    disabled,
    title,
    icon,
    onConfirm,
    testId,
}: {
    label: string;
    confirmLabel: string;
    pendingLabel: string;
    isPending: boolean;
    disabled?: boolean;
    title?: string;
    icon: ReactNode;
    onConfirm: () => void;
    /** `data-testid` of the arming button; the confirm one gets `-confirm`. */
    testId?: string;
}) {
    const [isArmed, setArmed] = useState(false);

    if (isArmed) {
        return (
            <>
                <button
                    data-testid={testId && `${testId}-confirm`}
                    onClick={() => {
                        onConfirm();
                        setArmed(false);
                    }}
                    className="text-[10px] px-2 py-0.5 rounded bg-destructive/15 text-destructive-text"
                >
                    {confirmLabel}
                </button>
                <button onClick={() => setArmed(false)} className={SECONDARY_BUTTON}>
                    Cancel
                </button>
            </>
        );
    }
    return (
        <button
            data-testid={testId}
            disabled={disabled || isPending}
            title={title}
            onClick={() => setArmed(true)}
            className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-destructive-text hover:bg-destructive/10 disabled:opacity-50"
        >
            {icon}
            {isPending ? pendingLabel : label}
        </button>
    );
}

export function Field({
    label,
    className,
    children,
}: {
    label: string;
    className?: string;
    children: ReactNode;
}) {
    return (
        <label className={cn("block", className)}>
            <span className="mb-0.5 block text-[9px] font-medium uppercase tracking-wide text-content-tertiary">
                {label}
            </span>
            {children}
        </label>
    );
}

/** A list row: an enable checkbox, then content that opens the editor. */
export function RecordRow({
    label,
    isEnabled,
    isOpen,
    isToggling,
    onToggle,
    onOpen,
    children,
}: {
    label: string;
    isEnabled: boolean;
    isOpen: boolean;
    isToggling: boolean;
    onToggle: (enabled: boolean) => void;
    onOpen: () => void;
    children: ReactNode;
}) {
    return (
        <div
            className={cn(
                "flex items-start gap-2 px-2 py-1.5 border-b border-border/40 cursor-pointer hover:bg-muted/40",
                isOpen && "bg-muted/60",
            )}
            onClick={onOpen}
        >
            <input
                type="checkbox"
                aria-label={`Enable ${label}`}
                checked={isEnabled}
                disabled={isToggling}
                onChange={(e) => onToggle(e.target.checked)}
                onClick={(e) => e.stopPropagation()}
                className="mt-0.5 h-3 w-3 shrink-0 accent-primary"
            />
            <div className="min-w-0 flex-1">{children}</div>
        </div>
    );
}

export function rowTitle(isEnabled: boolean): string {
    return cn(
        "truncate text-[10px]",
        isEnabled ? "text-content-primary" : "text-content-tertiary line-through",
    );
}

export function EditorPanel({
    base,
    isDirty,
    isSaving,
    onSave,
    onDiscard,
    actions,
    children,
}: {
    base: Revisioned;
    isDirty: boolean;
    isSaving: boolean;
    onSave: () => void;
    onDiscard: () => void;
    actions: ReactNode;
    children: ReactNode;
}) {
    return (
        <div className={cn(PANEL, "mx-2 mb-2")}>
            {children}
            <div className="flex flex-wrap items-center gap-2">
                <button
                    data-testid="record-save"
                    disabled={!isDirty || isSaving}
                    onClick={onSave}
                    className={PRIMARY_BUTTON}
                >
                    {isSaving ? "Saving..." : "Save"}
                </button>
                <button
                    data-testid="record-discard"
                    disabled={!isDirty}
                    onClick={onDiscard}
                    className={SECONDARY_BUTTON}
                >
                    Discard
                </button>
                {actions}
                <span className="ml-auto text-[9px] text-content-tertiary">
                    revision {base.revision}
                    {base.updated_by ? ` · ${base.updated_by}` : ""}
                    {base.updated_at
                        ? ` · ${new Date(base.updated_at).toLocaleString()}`
                        : ""}
                </span>
            </div>
        </div>
    );
}

export function CreatePanel({
    heading,
    canCreate,
    isPending,
    error,
    onCreate,
    onCancel,
    children,
}: {
    heading: string;
    canCreate: boolean;
    isPending: boolean;
    error: unknown;
    onCreate: () => void;
    onCancel: () => void;
    children: ReactNode;
}) {
    return (
        <div className={cn(PANEL, "m-2")}>
            <p className="text-[10px] font-medium text-content-secondary">
                {heading}
            </p>
            {children}
            <WriteError error={error} />
            <div className="flex items-center gap-2">
                <button
                    data-testid="record-create"
                    disabled={!canCreate || isPending}
                    onClick={onCreate}
                    className={PRIMARY_BUTTON}
                >
                    {isPending ? "Creating..." : "Create"}
                </button>
                <button onClick={onCancel} className={SECONDARY_BUTTON}>
                    Cancel
                </button>
            </div>
        </div>
    );
}

/** The fields of `draft` that differ from `base`. */
export function changedFields<D extends object>(base: D, draft: D): Partial<D> {
    return Object.fromEntries(
        Object.entries(draft).filter(
            ([key, value]) => value !== base[key as keyof D],
        ),
    ) as Partial<D>;
}

/**
 * The open editor's base record, which a re-fetch never moves, so a concurrent
 * edit 409s on save. `rebase` adopts this UI's own toggle result only while
 * its editable content (`draftOf`) still matches the base.
 */
export function useOpenEditor<R, D extends object>(
    keyOf: (record: R) => string,
    draftOf: (record: R) => D,
) {
    const [base, setBase] = useState<R | null>(null);
    const baseFor = (record: R) =>
        base !== null && keyOf(base) === keyOf(record) ? base : null;
    const isSameContent = (a: R, b: R) =>
        Object.keys(changedFields(draftOf(a), draftOf(b))).length === 0;

    return {
        baseFor,
        open: (record: R) => setBase(record),
        close: () => setBase(null),
        toggle: (record: R) => setBase(baseFor(record) ? null : record),
        rebase: (updated: R) =>
            setBase((prev) =>
                prev !== null &&
                keyOf(prev) === keyOf(updated) &&
                isSameContent(prev, updated)
                    ? updated
                    : prev,
            ),
    };
}
