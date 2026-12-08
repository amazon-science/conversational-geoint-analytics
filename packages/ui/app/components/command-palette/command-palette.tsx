"use client";

/**
 * Command Palette — Ctrl+K / Cmd+K to access all registered operators.
 *
 * Styled after VS Code's Cmd+Shift+P: pinned to the top center of the
 * viewport, no backdrop dimming, with grouped results and keyboard shortcuts.
 */

import {
    useState,
    useCallback,
    useRef,
    useContext,
    useMemo,
    useSyncExternalStore,
} from "react";
import { Search } from "lucide-react";
import {
    PluginRegistryContext,
    rankMatches,
    type Operator,
    type OperatorChoice,
    type OperatorRegistry,
} from "@fangorn/plugins";
import { useFangorn } from "@fangorn/react";
import {
    boundShortcut,
    directParams,
    paletteCommands,
} from "@/lib/plugins/palette-commands";
import { buildOperatorContext } from "@/lib/plugins/operator-context";

// Store for palette open state (global, so keyboard shortcuts can control it)

let _paletteOpen = false;
const _listeners = new Set<() => void>();

// The control that had focus when the palette opened. Closing the palette
// hands focus back to it, so keyboard users land where they were.
let _returnFocusTo: HTMLElement | null = null;

function captureReturnFocus() {
    const active = typeof document !== "undefined" ? document.activeElement : null;
    _returnFocusTo =
        active instanceof HTMLElement && active !== document.body ? active : null;
}

function restoreReturnFocus() {
    const target = _returnFocusTo;
    _returnFocusTo = null;
    if (!target || !target.isConnected) return;
    // Only reclaim focus the palette held (or dropped); never steal it from
    // a control the user has since moved to.
    const active = document.activeElement;
    const isFocusLost = !active || active === document.body;
    const isFocusInPalette =
        active instanceof HTMLElement && active.closest("[data-command-palette]") !== null;
    if (isFocusLost || isFocusInPalette) target.focus();
}

export function openCommandPalette() {
    if (_paletteOpen) return;
    captureReturnFocus();
    _paletteOpen = true;
    _listeners.forEach((l) => l());
}

export function closeCommandPalette() {
    if (!_paletteOpen) return;
    _paletteOpen = false;
    restoreReturnFocus();
    _listeners.forEach((l) => l());
}

export function toggleCommandPalette() {
    if (_paletteOpen) {
        closeCommandPalette();
    } else {
        openCommandPalette();
    }
}

function subscribeToPalette(callback: () => void) {
    _listeners.add(callback);
    return () => { _listeners.delete(callback); };
}

function getPaletteSnapshot() {
    return _paletteOpen;
}

function useCommandPaletteOpen() {
    return useSyncExternalStore(subscribeToPalette, getPaletteSnapshot, () => false);
}

const IS_MAC = typeof navigator !== "undefined" && /Mac/.test(navigator.userAgent);

function formatShortcut(shortcut: string): string[] {
    return shortcut.split("+").map((key) => {
        switch (key.trim()) {
            case "mod": return IS_MAC ? "\u2318" : "Ctrl";
            case "shift": return IS_MAC ? "\u21E7" : "Shift";
            case "alt": return IS_MAC ? "\u2325" : "Alt";
            case "escape": return "Esc";
            default: return key.trim().charAt(0).toUpperCase() + key.trim().slice(1);
        }
    });
}

function KeyBadge({ shortcut }: { shortcut: string }) {
    const keys = formatShortcut(shortcut);
    return (
        <div className="flex items-center gap-[2px] shrink-0 ml-auto pl-4">
            {keys.map((key, i) => (
                <kbd
                    key={i}
                    className="inline-flex items-center justify-center min-w-[20px] h-[18px] px-[4px] text-[10px] font-sans text-muted-foreground bg-background border border-border rounded-[3px]"
                >
                    {key}
                </kbd>
            ))}
        </div>
    );
}

function PaletteRow({
    category,
    label,
    shortcut,
    isSelected,
    onSelect,
    onHover,
    dataAttrs,
}: {
    category?: string;
    label: string;
    shortcut?: string;
    isSelected: boolean;
    onSelect: () => void;
    onHover: () => void;
    dataAttrs: Record<string, string>;
}) {
    return (
        <div
            className={`flex items-center h-[26px] px-2 cursor-pointer text-[13px] ${
                isSelected
                    ? "bg-[hsl(var(--primary)/0.15)] text-foreground"
                    : "text-foreground/80 hover:bg-muted/50"
            }`}
            onClick={onSelect}
            onMouseEnter={onHover}
            role="option"
            aria-selected={isSelected}
            {...dataAttrs}
        >
            {category !== undefined && (
                <span className="text-[11px] text-muted-foreground w-[72px] shrink-0 truncate">
                    {category}
                </span>
            )}
            <span className="truncate">{label}</span>
            {shortcut && <KeyBadge shortcut={shortcut} />}
        </div>
    );
}

const EMPTY_OPERATORS: Operator[] = [];
const noopSubscribe = () => () => {};

/** Re-render when operators are registered or removed. */
function useOperatorList(operators: OperatorRegistry | undefined): Operator[] {
    return useSyncExternalStore(
        operators ? (cb) => operators.subscribe(cb) : noopSubscribe,
        () => operators?.list() ?? EMPTY_OPERATORS,
        () => EMPTY_OPERATORS,
    );
}

export function CommandPalette() {
    const open = useCommandPaletteOpen();
    const [query, setQuery] = useState("");
    const [selectedIndex, setSelectedIndex] = useState(0);
    // The command waiting on its prompt, if any.
    const [pending, setPending] = useState<Operator | null>(null);
    const listRef = useRef<HTMLDivElement>(null);

    const registry = useContext(PluginRegistryContext);
    const client = useFangorn();
    const registered = useOperatorList(registry?.operators);

    // A fresh context per open/query keeps listing (poll, prompt choices)
    // in step with the app state the user sees.
    const ctx = useMemo(
        () => (open ? buildOperatorContext(client) : null),
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [open, client, query, pending, registered],
    );

    // ONE ordered list: what renders, what the keyboard highlights and what
    // Enter invokes all index into it.
    const commands = useMemo(() => {
        if (!registry || !ctx || pending) return EMPTY_OPERATORS;
        return paletteCommands(registry.operators, ctx, query);
    }, [registry, ctx, pending, query]);

    const choices = useMemo((): OperatorChoice[] => {
        const prompt = pending && pending.palette ? pending.palette.prompt : undefined;
        if (!prompt || !ctx) return [];
        return rankMatches(prompt.choices(ctx), query, (c) => [c.label]);
    }, [pending, ctx, query]);

    const itemCount = pending ? choices.length : commands.length;

    const reset = useCallback(() => {
        setQuery("");
        setSelectedIndex(0);
        setPending(null);
    }, []);

    const close = useCallback(() => {
        closeCommandPalette();
        reset();
    }, [reset]);

    const run = useCallback(
        async (op: Operator, params: unknown) => {
            close();
            if (!registry) return;
            // ops.invoke, like a plugin: the provider builds the context
            // and notifies operatorExecuted listeners.
            const result = await registry.ops.invoke(op.id, params);
            if (result.status === "error") {
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                console.error(`Operator ${op.id} failed:`, result.message);
            }
        },
        [registry, close],
    );

    const chooseCommand = useCallback(
        (op: Operator) => {
            if (op.palette && op.palette.prompt) {
                setPending(op);
                setQuery("");
                setSelectedIndex(0);
                return;
            }
            void run(op, ctx ? directParams(op, ctx) : undefined);
        },
        [run, ctx],
    );

    const chooseChoice = useCallback(
        (choice: OperatorChoice) => {
            const prompt = pending && pending.palette ? pending.palette.prompt : undefined;
            if (!pending || !prompt || !ctx) return;
            void run(pending, prompt.toParams(choice.value, ctx));
        },
        [pending, ctx, run],
    );

    const chooseIndex = useCallback(
        (idx: number) => {
            if (pending) {
                if (choices[idx]) chooseChoice(choices[idx]);
            } else if (commands[idx]) {
                chooseCommand(commands[idx]);
            }
        },
        [pending, choices, commands, chooseChoice, chooseCommand],
    );

    const scrollSelectedIntoView = () => {
        requestAnimationFrame(() => {
            listRef.current
                ?.querySelector("[aria-selected=true]")
                ?.scrollIntoView?.({ block: "nearest" });
        });
    };

    const handleKeyDown = useCallback(
        (e: React.KeyboardEvent) => {
            switch (e.key) {
                case "ArrowDown":
                    e.preventDefault();
                    setSelectedIndex((i) => Math.max(0, Math.min(i + 1, itemCount - 1)));
                    scrollSelectedIntoView();
                    break;
                case "ArrowUp":
                    e.preventDefault();
                    setSelectedIndex((i) => Math.max(i - 1, 0));
                    scrollSelectedIntoView();
                    break;
                case "Enter":
                    e.preventDefault();
                    chooseIndex(selectedIndex);
                    break;
                case "Escape":
                    e.preventDefault();
                    close();
                    break;
            }
        },
        [itemCount, selectedIndex, chooseIndex, close],
    );

    if (!open) return null;

    const prompt = pending && pending.palette ? pending.palette.prompt : undefined;
    const showHeaders = !pending && query.trim() === "";

    return (
        <div
            className="fixed inset-0 z-50"
            data-command-palette=""
            onClick={close}
        >
            {/* VS Code style: no visible backdrop, just a click-away layer */}
            <div
                className="absolute top-0 left-1/2 -translate-x-1/2 w-[580px] max-w-[calc(100vw-32px)] mt-0 bg-popover border border-border rounded-b-lg shadow-2xl overflow-hidden"
                onClick={(e) => e.stopPropagation()}
                onKeyDown={handleKeyDown}
                role="listbox"
                data-palette-command={pending?.id}
            >
                <div className="flex items-center h-[34px] px-2 border-b border-border">
                    <Search className="h-[14px] w-[14px] text-muted-foreground shrink-0 mr-2" />
                    {pending && (
                        <span className="text-[12px] text-muted-foreground shrink-0 mr-2">
                            {pending.label}:
                        </span>
                    )}
                    <input
                        ref={(el) => {
                            if (open && el) {
                                requestAnimationFrame(() => el.focus());
                            }
                        }}
                        type="text"
                        className="flex-1 bg-transparent text-[13px] outline-none placeholder:text-muted-foreground"
                        placeholder={prompt ? prompt.placeholder : "Type a command..."}
                        value={query}
                        onChange={(e) => { setQuery(e.target.value); setSelectedIndex(0); }}
                        spellCheck={false}
                        autoComplete="off"
                    />
                </div>

                <div
                    ref={listRef}
                    className="max-h-[340px] overflow-y-auto"
                >
                    {itemCount === 0 ? (
                        <div className="px-3 py-6 text-center text-[13px] text-muted-foreground">
                            {pending ? "No matching choices" : "No matching commands"}
                        </div>
                    ) : pending ? (
                        choices.map((choice, idx) => (
                            <PaletteRow
                                key={choice.value}
                                label={choice.label}
                                isSelected={idx === selectedIndex}
                                onSelect={() => chooseChoice(choice)}
                                onHover={() => setSelectedIndex(idx)}
                                dataAttrs={{ "data-choice-value": choice.value }}
                            />
                        ))
                    ) : (
                        commands.map((op, idx) => {
                            const startsCategory =
                                idx === 0 || commands[idx - 1].category !== op.category;
                            return (
                                <div key={op.id}>
                                    {showHeaders && startsCategory && (
                                        <div className="px-2 pt-2 pb-1 text-[11px] font-medium text-muted-foreground uppercase tracking-wider">
                                            {op.category}
                                        </div>
                                    )}
                                    <PaletteRow
                                        category={op.category}
                                        label={op.label}
                                        shortcut={boundShortcut(op)}
                                        isSelected={idx === selectedIndex}
                                        onSelect={() => chooseCommand(op)}
                                        onHover={() => setSelectedIndex(idx)}
                                        dataAttrs={{ "data-operator-id": op.id }}
                                    />
                                </div>
                            );
                        })
                    )}
                </div>
            </div>
        </div>
    );
}
