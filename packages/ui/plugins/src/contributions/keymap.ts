/**
 * Keymap contribution — plugins register keyboard shortcuts.
 */

export interface KeymapContribution {
    /** Unique shortcut ID. */
    id: string;

    /**
     * Key combination, e.g. "mod+shift+m", "ctrl+k".
     * Use "mod" for Ctrl on Windows/Linux, Cmd on Mac.
     */
    key: string;

    /** Operator ID to invoke when the shortcut fires. */
    operator: string;

    /** Optional operator params. */
    operatorParams?: unknown;

    /**
     * Context expression — shortcut only fires when this condition is met.
     * e.g. "viewportType === 'map'" or "isStreaming === false"
     */
    when?: string;
}
