/**
 * Contract for components/viewport/viewport-shell.tsx
 *
 * Export: <ViewportShell id type state?> — the chrome around every viewport
 * pane: a header (type switcher dropdown + window actions) and the viewport
 * body rendered through ViewportContent inside a Suspense boundary.
 *
 * Observable contract (from exports, types, and call sites):
 *  1. The root carries data-viewport-id={id} and data-viewport-type={type}
 *     (used by the merge-drag hit test), and clicking anywhere in the shell
 *     makes this viewport active in the viewport store.
 *  2. The header shows a human label for the current type: VIEWPORT_LABELS
 *     first, else the plugin registry contribution's label, else the raw
 *     type string.
 *  3. The type-switcher dropdown lists available viewport types:
 *     - default list (chat, map, explorer, properties, artifacts, timeline,
 *       plan, alerts, data-sources, mlflow) when no registry or an
 *       empty registry is present; the list is workspace-only — platform
 *       viewports (grafana, mcp-registry) live in the platform registry and
 *       never appear here;
 *     - the registry's viewport types for the shell's scope otherwise, with
 *       stub types (code-sandbox, settings, iframe) filtered out; if only
 *       stubs are registered, fall back to defaults.
 *     Selecting an item retypes THIS pane in the store (layout node's
 *     viewport changes; other panes untouched).
 *  4. Window actions (all stop propagation, so they do NOT activate the
 *     pane):
 *     - Pop out: sets floatingViewport {type, state} in the store.
 *     - Maximize (when not maximized): sets maximizedViewportId to this id.
 *       When maximized, a Restore control is shown instead and clears it.
 *     - Split horizontal / vertical: splits this pane in the store layout.
 *     - Close: only rendered when the layout root is a split; removes this
 *       pane from the layout.
 *     - Merge grip: only rendered when the layout is split. Dragging it
 *       highlights the viewport under the pointer (data-merge-target) and
 *       dropping on a sibling merges this pane into it (this pane is
 *       removed, target becomes active).
 *  5. The body renders ViewportContent with { type, id, state } and the
 *     shell's scope, so content resolution reads the same surface's registry
 *     as the type switcher.
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

// --- Boundary mocks ---

// ViewportContent is the plugin/dynamic-import loader boundary — it lazily
// imports entire viewport apps (map, chat, ...). Stub it with a visible
// element so prop forwarding is asserted through rendered output.
jest.mock("@/components/viewport/viewport-registry", () => ({
    ViewportContent: ({
        type,
        id,
        state,
        scope,
    }: {
        type: string;
        id: string;
        state?: Record<string, unknown>;
        scope?: string;
    }) => (
        <div data-testid="viewport-content">
            {`type=${type};id=${id};state=${JSON.stringify(state ?? null)};scope=${scope}`}
        </div>
    ),
}));

// The shared lucide-react mock enumerates icons explicitly and misses
// several used only here (Columns2, Rows2, Maximize2, Minimize2,
// GripVertical). Extend it with an on-demand Proxy rather than re-mocking.
jest.mock("lucide-react", () => {
    const actual = jest.requireActual("lucide-react");
    const ReactLib = jest.requireActual("react");
    const make = (name: string) => {
        const Icon = ReactLib.forwardRef(
            (props: Record<string, unknown>, ref: React.Ref<SVGSVGElement>) =>
                ReactLib.createElement("svg", {
                    ref,
                    "data-testid": `lucide-${name.toLowerCase()}`,
                    ...props,
                }),
        );
        Icon.displayName = `Lucide${name}`;
        return Icon;
    };
    const cache: Record<string, unknown> = {};
    return new Proxy(actual, {
        get(target, prop: string) {
            if (prop in target) return target[prop];
            if (typeof prop === "string" && /^[A-Z]/.test(prop)) {
                cache[prop] = cache[prop] ?? make(prop);
                return cache[prop];
            }
            return undefined;
        },
    });
});

import { ViewportShell } from "@/components/viewport/viewport-shell";
import { useViewportStore } from "@/lib/store";
import type { ViewportType } from "@/lib/types/viewport-types";
import { PluginRegistryContext } from "@fangorn/plugins";
import type { PluginRegistry, ViewportContribution } from "@fangorn/plugins";

// jsdom has no layout engine or pointer capture — stub these browser APIs
// so the merge-grip drag flow can run.
beforeAll(() => {
    Element.prototype.setPointerCapture =
        Element.prototype.setPointerCapture ?? (() => {});
    Element.prototype.releasePointerCapture =
        Element.prototype.releasePointerCapture ?? (() => {});
});

/** Minimal registry implementing what the shell consumes. */
class FakeRegistry {
    private listeners = new Set<() => void>();
    private viewports = new Map<string, ViewportContribution>();

    subscribe = (cb: () => void) => {
        this.listeners.add(cb);
        return () => {
            this.listeners.delete(cb);
        };
    };

    // Scope-aware, mirroring the real registry: a double that ignored scope
    // would let a shell offering the wrong surface's viewports pass.
    getViewportTypes = (scope?: "workspace" | "platform") => {
        if (scope === undefined) return this.viewports;
        const filtered = new Map<string, ViewportContribution>();
        for (const [type, c] of this.viewports) {
            if ((c.scope ?? "workspace") === scope) filtered.set(type, c);
        }
        return filtered;
    };

    contribute(
        type: string,
        label: string,
        scope: "workspace" | "platform" = "workspace",
    ) {
        this.viewports = new Map(this.viewports);
        this.viewports.set(type, {
            type,
            label,
            scope,
            component: () => null,
        });
        this.listeners.forEach((l) => l());
    }
}

const singleLayout = {
    type: "viewport" as const,
    id: "solo",
    viewport: "chat" as const,
};

const splitLayout = {
    type: "split" as const,
    id: "root",
    direction: "horizontal" as const,
    ratio: 0.5,
    children: [
        { type: "viewport" as const, id: "a", viewport: "chat" as const },
        { type: "viewport" as const, id: "b", viewport: "map" as const },
    ],
};

beforeEach(() => {
    useViewportStore.setState({
        layout: singleLayout,
        activeViewportId: null,
        maximizedViewportId: null,
        floatingViewport: null,
    });
});

function renderShell(
    props: {
        id?: string;
        type?: ViewportType;
        state?: Record<string, unknown>;
        scope?: "workspace" | "platform";
        onTypeChange?: (type: ViewportType) => void;
    } = {},
    registry: FakeRegistry | null = null,
) {
    return render(
        <PluginRegistryContext.Provider
            value={registry as unknown as PluginRegistry | null}
        >
            <ViewportShell
                id={props.id ?? "solo"}
                type={props.type ?? "chat"}
                state={props.state}
                scope={props.scope}
                onTypeChange={props.onTypeChange}
            />
        </PluginRegistryContext.Provider>,
    );
}

async function openTypeMenu(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button"));
    return await screen.findByRole("menu");
}

function menuItemLabels(menu: HTMLElement): string[] {
    return Array.from(menu.querySelectorAll('[role="menuitem"]')).map(
        (el) => el.textContent ?? "",
    );
}

describe("ViewportShell — chrome and content", () => {
    it("tags the root with the viewport id and type and renders the content with props", () => {
        const { container } = renderShell({
            id: "solo",
            type: "chat",
            state: { chatId: "c-1" },
        });
        const root = container.querySelector('[data-viewport-id="solo"]');
        expect(root).not.toBeNull();
        expect(root).toHaveAttribute("data-viewport-type", "chat");
        expect(screen.getByTestId("viewport-content")).toHaveTextContent(
            'type=chat;id=solo;state={"chatId":"c-1"};scope=workspace',
        );
    });

    it("forwards the shell's scope to the content resolver", () => {
        renderShell({ id: "solo", type: "chat", scope: "platform" });
        expect(screen.getByTestId("viewport-content")).toHaveTextContent(
            "scope=platform",
        );
    });

    it("shows the mapped human label for a known type", () => {
        renderShell({ type: "mlflow" });
        expect(screen.getByText("Experiments")).toBeInTheDocument();
    });

    it("uses the registry contribution label for a plugin-only type", () => {
        const registry = new FakeRegistry();
        registry.contribute("threat-board", "Threat Board");
        renderShell({ type: "threat-board" as ViewportType }, registry);
        expect(screen.getByText("Threat Board")).toBeInTheDocument();
    });

    it("falls back to the raw type string when no label exists anywhere", () => {
        renderShell({ type: "mystery" as ViewportType });
        expect(screen.getByText("mystery")).toBeInTheDocument();
    });

    it("clicking the shell makes this viewport active", () => {
        const { container } = renderShell({ id: "solo" });
        fireEvent.click(container.querySelector('[data-viewport-id="solo"]')!);
        expect(useViewportStore.getState().activeViewportId).toBe("solo");
    });

    it("tabbing into the shell makes this viewport active (keyboard parity with click)", () => {
        renderShell({ id: "solo" });
        useViewportStore.setState({ activeViewportId: null });
        fireEvent.focus(screen.getAllByRole("button")[0]);
        expect(useViewportStore.getState().activeViewportId).toBe("solo");
    });
});

describe("ViewportShell — type switcher menu", () => {
    it("lists the workspace-only default types when no registry is present", async () => {
        const user = userEvent.setup();
        renderShell();
        const menu = await openTypeMenu(user);
        const labels = menuItemLabels(menu);
        expect(labels).toEqual([
            "Chat",
            "Map",
            "Explorer",
            "Properties",
            "Artifacts",
            "Timeline",
            "Plans",
            "Alerts",
            "Data Sources",
            "Experiments",
        ]);
        // Platform-scoped viewports never ride the workspace fallback — the
        // fallback exists only for a registry-less bootstrap, and grafana is
        // platform-scoped, regardless of the user's role.
        expect(labels).not.toContain("System Metrics");
    });

    it("uses registry viewport types when present, filtering out stub types", async () => {
        const registry = new FakeRegistry();
        registry.contribute("map", "Map");
        registry.contribute("iframe", "iFrame"); // stub — must be hidden
        registry.contribute("settings", "Settings"); // stub — must be hidden
        registry.contribute("threat-board", "Threat Board");
        const user = userEvent.setup();
        renderShell({}, registry);
        const menu = await openTypeMenu(user);
        expect(menuItemLabels(menu)).toEqual(["Map", "Threat Board"]);
    });

    it("falls back to the default list when the registry only has stub types", async () => {
        const registry = new FakeRegistry();
        registry.contribute("iframe", "iFrame");
        const user = userEvent.setup();
        renderShell({}, registry);
        const menu = await openTypeMenu(user);
        expect(menuItemLabels(menu)).toContain("Chat");
        expect(menuItemLabels(menu)).toContain("Map");
        expect(menuItemLabels(menu)).not.toContain("iFrame");
    });

    it("falls back to the default list when the registry has no viewports at all", async () => {
        const user = userEvent.setup();
        renderShell({}, new FakeRegistry());
        const menu = await openTypeMenu(user);
        expect(menuItemLabels(menu)).toContain("Chat");
    });

    it("selecting a type retypes this pane in the store layout", async () => {
        const user = userEvent.setup();
        renderShell({ id: "solo", type: "chat" });
        const menu = await openTypeMenu(user);
        await user.click(
            Array.from(menu.querySelectorAll('[role="menuitem"]')).find(
                (el) => el.textContent === "Timeline",
            )! as HTMLElement,
        );
        const layout = useViewportStore.getState().layout;
        expect(layout).toMatchObject({
            type: "viewport",
            id: "solo",
            viewport: "timeline",
        });
    });

    it("with onTypeChange, selection goes to the handler and never the store", async () => {
        // A standalone shell (the /admin pane) has no node in the workspace
        // layout tree, so the store path is a silent no-op there — the
        // controlled handler is the only way its switch can take effect.
        const user = userEvent.setup();
        const onTypeChange = jest.fn();
        const before = useViewportStore.getState().layout;
        renderShell({ id: "admin-root", type: "chat", onTypeChange });
        const menu = await openTypeMenu(user);
        await user.click(
            Array.from(menu.querySelectorAll('[role="menuitem"]')).find(
                (el) => el.textContent === "Timeline",
            )! as HTMLElement,
        );
        expect(onTypeChange).toHaveBeenCalledWith("timeline");
        expect(useViewportStore.getState().layout).toBe(before);
    });
});

describe("ViewportShell — window actions", () => {
    it("pop out places this viewport type and state into the floating viewport", () => {
        renderShell({ type: "timeline", state: { datasetId: "ds-1" } });
        fireEvent.click(screen.getByTitle("Pop out"));
        expect(useViewportStore.getState().floatingViewport).toEqual({
            type: "timeline",
            state: { datasetId: "ds-1" },
        });
        // stopPropagation: the shell click handler must not have fired
        expect(useViewportStore.getState().activeViewportId).toBeNull();
    });

    it("maximize marks this viewport as maximized (and active)", () => {
        renderShell({ id: "solo" });
        fireEvent.click(screen.getByTitle("Maximize"));
        expect(useViewportStore.getState().maximizedViewportId).toBe("solo");
        expect(useViewportStore.getState().activeViewportId).toBe("solo");
    });

    it("shows Restore instead of Maximize when maximized, and restores on click", () => {
        useViewportStore.setState({ maximizedViewportId: "solo" });
        renderShell({ id: "solo" });
        expect(screen.queryByTitle("Maximize")).not.toBeInTheDocument();
        fireEvent.click(screen.getByTitle("Restore"));
        expect(useViewportStore.getState().maximizedViewportId).toBeNull();
    });

    it("a different maximized viewport still shows Maximize here", () => {
        useViewportStore.setState({ maximizedViewportId: "other" });
        renderShell({ id: "solo" });
        expect(screen.getByTitle("Maximize")).toBeInTheDocument();
        expect(screen.queryByTitle("Restore")).not.toBeInTheDocument();
    });

    it.each([
        ["split-horizontal", "horizontal"],
        ["split-vertical", "vertical"],
    ] as const)("%s splits this pane in the given direction", (action, direction) => {
        const { container } = renderShell({ id: "solo", type: "chat" });
        fireEvent.click(container.querySelector(`[data-action="${action}"]`)!);
        const layout = useViewportStore.getState().layout;
        expect(layout.type).toBe("split");
        if (layout.type === "split") {
            expect(layout.direction).toBe(direction);
            expect(layout.children[0]).toMatchObject({ id: "solo", viewport: "chat" });
            expect(layout.children[1]).toMatchObject({ viewport: "chat" });
        }
    });

    it("hides the close control when the pane is the only viewport", () => {
        const { container } = renderShell({ id: "solo" });
        expect(
            container.querySelector('[data-action="close-viewport"]'),
        ).toBeNull();
    });

    it("shows the close control in a split layout and removes this pane on click", () => {
        useViewportStore.setState({ layout: splitLayout });
        const { container } = renderShell({ id: "a", type: "chat" });
        fireEvent.click(container.querySelector('[data-action="close-viewport"]')!);
        expect(useViewportStore.getState().layout).toMatchObject({
            type: "viewport",
            id: "b",
            viewport: "map",
        });
    });
});

describe("ViewportShell — merge grip", () => {
    const gripTitle = "Drag to merge with another viewport";

    it("is hidden when the layout is a single viewport", () => {
        renderShell({ id: "solo" });
        expect(screen.queryByTitle(gripTitle)).not.toBeInTheDocument();
    });

    it("dragging highlights the hovered sibling and dropping merges into it", () => {
        useViewportStore.setState({ layout: splitLayout });
        const { container } = render(
            <PluginRegistryContext.Provider value={null}>
                <ViewportShell id="a" type="chat" />
                <ViewportShell id="b" type="map" />
            </PluginRegistryContext.Provider>,
        );

        const shellB = container.querySelector(
            '[data-viewport-id="b"]',
        ) as HTMLElement;
        // jsdom has no layout: emulate the pointer being over shell B's body.
        document.elementFromPoint = jest.fn(
            () => shellB.querySelector("[data-testid='viewport-content']")!,
        );

        const grips = screen.getAllByTitle(gripTitle);
        fireEvent.pointerDown(grips[0], { pointerId: 1, clientX: 10, clientY: 10 });

        fireEvent(
            window,
            new PointerEvent("pointermove", { clientX: 500, clientY: 10 }),
        );
        expect(shellB).toHaveAttribute("data-merge-target", "true");

        fireEvent(
            window,
            new PointerEvent("pointerup", { clientX: 500, clientY: 10 }),
        );
        // Highlight cleared, pane "a" merged away, target becomes active.
        expect(shellB).not.toHaveAttribute("data-merge-target");
        expect(useViewportStore.getState().layout).toMatchObject({
            type: "viewport",
            id: "b",
            viewport: "map",
        });
        expect(useViewportStore.getState().activeViewportId).toBe("b");
    });

    it("dropping over the source viewport itself does not merge", () => {
        useViewportStore.setState({ layout: splitLayout });
        const { container } = render(
            <PluginRegistryContext.Provider value={null}>
                <ViewportShell id="a" type="chat" />
                <ViewportShell id="b" type="map" />
            </PluginRegistryContext.Provider>,
        );

        const shellA = container.querySelector(
            '[data-viewport-id="a"]',
        ) as HTMLElement;
        document.elementFromPoint = jest.fn(() => shellA);

        const grips = screen.getAllByTitle(gripTitle);
        fireEvent.pointerDown(grips[0], { pointerId: 1, clientX: 10, clientY: 10 });
        fireEvent(
            window,
            new PointerEvent("pointerup", { clientX: 10, clientY: 10 }),
        );
        expect(useViewportStore.getState().layout.type).toBe("split");
    });
});

describe("ViewportShell viewport scoping", () => {
    /**
     * The mechanism that separates the workspace shell from the /admin pane.
     *
     * Each shell asks the registry for its own scope, so a platform surface
     * cannot appear where a workspace member reaches it, and the admin pane needs
     * no denylist to keep chat out — chat is workspace-scoped and simply is not
     * in that registry.
     */
    it("offers only workspace viewports to a workspace shell", async () => {
        const user = userEvent.setup();
        const registry = new FakeRegistry();
        registry.contribute("chat", "Chat", "workspace");
        registry.contribute("map", "Map", "workspace");
        registry.contribute("mcp-registry", "MCP Registry", "platform");

        renderShell({ scope: "workspace" }, registry);
        await openTypeMenu(user);

        expect(screen.getByRole("menuitem", { name: /Map/i })).toBeInTheDocument();
        expect(
            screen.queryByRole("menuitem", { name: /MCP Registry/i }),
        ).not.toBeInTheDocument();
    });

    it("offers only platform viewports to the admin pane, so chat cannot appear", async () => {
        const user = userEvent.setup();
        const registry = new FakeRegistry();
        registry.contribute("chat", "Chat", "workspace");
        registry.contribute("map", "Map", "workspace");
        registry.contribute("mcp-registry", "MCP Registry", "platform");

        renderShell({ type: "mcp-registry", scope: "platform" }, registry);
        await openTypeMenu(user);

        expect(
            screen.getByRole("menuitem", { name: /MCP Registry/i }),
        ).toBeInTheDocument();
        // The whole point: an operator doing platform work cannot pull chat in
        // beside a platform mutation.
        expect(
            screen.queryByRole("menuitem", { name: /^Chat$/i }),
        ).not.toBeInTheDocument();
        expect(
            screen.queryByRole("menuitem", { name: /^Map$/i }),
        ).not.toBeInTheDocument();
    });

    it("offers nothing to a platform shell with no registry", async () => {
        const user = userEvent.setup();

        // The hardcoded fallback list is workspace-only. Falling back to it for a
        // platform surface would drop workspace viewports — chat included — into
        // the admin pane the moment the registry failed to load, which is the
        // exact leak the scope split exists to prevent.
        renderShell({ type: "mcp-registry", scope: "platform" }, null);
        await openTypeMenu(user);

        expect(
            screen.queryByRole("menuitem", { name: /^Chat$/i }),
        ).not.toBeInTheDocument();
    });
});
