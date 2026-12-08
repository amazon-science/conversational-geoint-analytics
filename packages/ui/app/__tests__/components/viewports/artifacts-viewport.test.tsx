/**
 * ArtifactsViewport contract (components/viewports/artifacts-viewport.tsx)
 *
 * A viewport that lists chat artifacts and shows a detail/editor view.
 *
 * List mode (default when no objectId in state and no active artifact):
 *  - Shows all artifacts from the chat-ui store. When a chat is active,
 *    only artifacts belonging to that chat (or with no chatId) are shown.
 *  - Empty states: with an active chat -> "No artifacts yet. Create one or
 *    ask the model to generate a report."; without -> "Select a chat to
 *    view generated artifacts."
 *  - Each row shows a type icon (html -> globe, code -> code, else file),
 *    a type badge, a "v<N>" accent badge only when version > 1, and the
 *    language in the meta row when present.
 *  - The search box filters by title + type.
 *  - "New" creates a blank markdown artifact ("Untitled", version 1,
 *    non-persisted, tagged with the active chat) and opens it in detail.
 *  - Clicking a row activates that artifact and opens detail mode.
 *
 * Detail mode (entered when an artifact is active, an objectId is passed,
 * or a row is selected):
 *  - Header shows the artifact title; double-clicking it allows renaming,
 *    which immediately persists via updateArtifact.
 *  - Back arrow returns to the list.
 *  - Copy button writes the artifact content to the clipboard and, once the
 *    write succeeds, swaps to a check icon for 2 seconds; a failed write
 *    keeps the copy icon. It is disabled while content is empty.
 *  - markdown/code artifacts render through <Markdown>.
 *  - html artifacts render in a sandboxed (allow-scripts) iframe via
 *    srcDoc. Known CDN script URLs (cdn.plot.ly, jsdelivr d3/chart.js)
 *    are rewritten to /vendor/... paths and those vendor scripts are
 *    fetched and inlined into the document before the iframe appears
 *    (spinner until then).
 *  - The report is laid out at a fixed document width and CSS-scaled: by
 *    default it fits the panel width (tracking panel resizes), and the
 *    zoom controls pin a scale between 25% and 200% until "Fit to width"
 *    hands tracking back.
 *  - Persisted artifacts with empty content lazy-load via
 *    client.xylem.getDocumentContent: spinner while loading, content
 *    stored on success; after 3 failed attempts (exponential backoff) an
 *    error with a Retry button appears, and Retry restarts loading.
 *  - state.objectId opens that artifact directly (injecting it into the
 *    store from xylem workspace-object metadata if unknown).
 *
 * Editor (entered via the "Edit" header action):
 *  - Opens in Raw mode: a textarea editing a draft of the content.
 *  - Rich mode renders the draft as sanitized HTML in a contenteditable
 *    surface with formatting actions (bold/italic/code/list/heading) that
 *    drive document.execCommand; the toolbar only exists in Rich mode.
 *  - Switching out of Rich mode syncs the edited text back into the draft.
 *  - Preview mode renders the draft through <Markdown>.
 *  - Save persists draft content + draft title via updateArtifact and
 *    returns to detail; Cancel discards all draft changes.
 *  - Title edits in the editor stay local until Save.
 */

import React from "react";
import { render, screen, waitFor, fireEvent, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import "@testing-library/jest-dom";

// --- Boundary mocks ---------------------------------------------------------

const mockGetDocumentContent = jest.fn();
const mockGetWorkspaceObject = jest.fn();
const mockGetDatasetLineage = jest.fn();

const mockClient = {
  xylem: {
    getDocumentContent: (...args: unknown[]) => mockGetDocumentContent(...args),
    getWorkspaceObject: (...args: unknown[]) => mockGetWorkspaceObject(...args),
    getDatasetLineage: (...args: unknown[]) => mockGetDatasetLineage(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

// `marked` ships ESM-only and jest's transform ignores node_modules, so the
// real package cannot be loaded here. Stub the boundary with a tiny parser
// that turns "# Heading" lines into <h1> so we can still observe that rich
// mode pipes the draft through marked -> DOMPurify -> innerHTML.
const markedParseStub = (src: string) =>
  src
    .split(/\n+/)
    .filter(Boolean)
    .map((line) => {
      const h = /^# (.*)$/.exec(line);
      return h ? `<h1>${h[1]}</h1>` : `<p>${line}</p>`;
    })
    .join("");
const mockMarkedParse = jest.fn(markedParseStub);
jest.mock("marked", () => ({
  marked: { parse: (src: string) => mockMarkedParse(src) },
}));

// The shared lucide-react manual mock lacks several icons this viewport and
// DetailHeader import — extend it rather than replacing it.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const React = jest.requireActual("react");
  const icon = (name: string) => {
    const Icon = (props: Record<string, unknown>) =>
      React.createElement("svg", {
        "data-testid": `lucide-${name.toLowerCase()}`,
        ...props,
      });
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  const extras: Record<string, unknown> = {};
  for (const name of [
    "ArrowLeft",
    "Copy",
    "Pencil",
    "Type",
    "Bold",
    "Italic",
    "List",
    "Heading1",
    "ChevronRight",
    "ChevronDown",
    "Database",
    "ZoomIn",
    "ZoomOut",
    "Scan",
  ]) {
    extras[name] = actual[name] ?? icon(name);
  }
  return { ...actual, ...extras };
});

import { ArtifactsViewport } from "@/components/viewports/artifacts-viewport";
import { useChatUIStore, type Artifact } from "@/lib/store/chat-ui-slice";
import { useViewportStore } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

// --- Environment shims (jsdom gaps) ------------------------------------------

const mockWriteText = jest.fn().mockResolvedValue(undefined);
const mockExecCommand = jest.fn();

// userEvent.setup() installs its own clipboard stub on the window, so tests
// that assert on clipboard writes re-install this mock right before clicking.
function installClipboardMock() {
  Object.defineProperty(window.navigator, "clipboard", {
    value: { writeText: mockWriteText },
    configurable: true,
  });
}

beforeAll(() => {
  // jsdom implements neither execCommand nor innerText.
  document.execCommand = mockExecCommand as unknown as typeof document.execCommand;
  // jsdom has no ResizeObserver; the artifact HTML frame observes its panel to
  // compute a fit-to-width scale. A no-op stub lets the component mount (the
  // fit math just uses the default scale under test).
  if (!("ResizeObserver" in globalThis)) {
    class ResizeObserverStub {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver =
      ResizeObserverStub;
  }
  Object.defineProperty(HTMLElement.prototype, "innerText", {
    configurable: true,
    get() {
      return this.textContent;
    },
  });
});

// --- Fixtures ----------------------------------------------------------------

function makeArtifact(overrides: Partial<Artifact> = {}): Artifact {
  return {
    id: "art-1",
    title: "Threat Report",
    content: "# Hello\n\nSome **bold** text",
    type: "markdown",
    version: 1,
    persisted: false,
    ...overrides,
  };
}

/**
 * Seed the store, plus the layout the pane reads the OPEN CONVERSATION from —
 * a chat viewport's own state is the only place that lives (open-chat.ts).
 */
function seedStore({
  artifacts = [] as Artifact[],
  activeArtifactId = null as string | null,
  openChat = null as string | null,
} = {}) {
  useChatUIStore.setState({ artifacts, activeArtifactId });
  useViewportStore.setState({
    layout: {
      type: "split",
      id: "root",
      direction: "vertical",
      ratio: 0.5,
      children: [
        {
          type: "viewport",
          id: "vp-chat",
          viewport: "chat",
          state: openChat ? { chatId: openChat } : undefined,
        },
        { type: "viewport", id: "vp-artifacts", viewport: "artifacts" },
      ],
    } as LayoutNode,
    layoutHydrated: true,
    floatingViewport: null,
  });
}

function renderViewport(state?: Record<string, unknown>) {
  // A fresh QueryClient per render — the References panel reads lineage via
  // useDatasetLineage (TanStack Query); retries off so error paths resolve fast.
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ArtifactsViewport id="vp-artifacts" state={state} />
    </QueryClientProvider>,
  );
}

function backButton() {
  return screen.getByTestId("lucide-arrowleft").closest("button") as HTMLElement;
}

function copyButton() {
  return screen.getByTestId("lucide-copy").closest("button") as HTMLElement;
}

beforeEach(() => {
  jest.clearAllMocks();
  // clearAllMocks keeps implementations, so restore the good parser for tests
  // that follow the one which makes it throw.
  mockMarkedParse.mockImplementation(markedParseStub);
  seedStore();
  global.fetch = jest.fn().mockResolvedValue({
    ok: true,
    text: async () => "",
  }) as unknown as typeof fetch;
  // The References panel is collapsed by default (no lineage fetch until the
  // user expands it), but give a benign empty graph so any expansion resolves.
  mockGetDatasetLineage.mockResolvedValue({
    root_id: "p1",
    nodes: [],
    edges: [],
  });
});

afterEach(() => {
  jest.useRealTimers();
});

// --- List mode ----------------------------------------------------------------

describe("list mode", () => {
  it("shows the no-chat empty message when no chat is active", () => {
    renderViewport();
    expect(
      screen.getByText("Select a chat to view generated artifacts."),
    ).toBeInTheDocument();
  });

  it("shows the create-prompt empty message when a chat is active", () => {
    seedStore({ openChat: "chat-1" });
    renderViewport();
    expect(
      screen.getByText(
        "No artifacts yet. Create one or ask the model to generate a report.",
      ),
    ).toBeInTheDocument();
  });

  it("filters artifacts to the active chat, keeping chat-less ones", () => {
    seedStore({
      openChat: "chat-1",
      artifacts: [
        makeArtifact({ id: "a", title: "Mine", chatId: "chat-1" }),
        makeArtifact({ id: "b", title: "Other Chat", chatId: "chat-2" }),
        makeArtifact({ id: "c", title: "Global" }),
      ],
    });
    renderViewport();
    expect(screen.getByText("Mine")).toBeInTheDocument();
    expect(screen.getByText("Global")).toBeInTheDocument();
    expect(screen.queryByText("Other Chat")).not.toBeInTheDocument();
  });

  it("shows every artifact when no chat is active", () => {
    seedStore({
      artifacts: [
        makeArtifact({ id: "a", title: "Alpha", chatId: "chat-1" }),
        makeArtifact({ id: "b", title: "Beta", chatId: "chat-2" }),
      ],
    });
    renderViewport();
    expect(screen.getByText("Alpha")).toBeInTheDocument();
    expect(screen.getByText("Beta")).toBeInTheDocument();
  });

  it("renders type icons, type badges, conditional version badge, and language meta", () => {
    seedStore({
      artifacts: [
        makeArtifact({ id: "h", title: "Dashboard", type: "html", version: 3 }),
        makeArtifact({
          id: "c",
          title: "Script",
          type: "code",
          language: "python",
        }),
        makeArtifact({ id: "m", title: "Notes", type: "markdown", version: 1 }),
      ],
    });
    renderViewport();

    expect(screen.getByTestId("lucide-globe")).toBeInTheDocument();
    expect(screen.getByTestId("lucide-code")).toBeInTheDocument();
    expect(screen.getByTestId("lucide-filetext")).toBeInTheDocument();

    expect(screen.getByText("html")).toBeInTheDocument();
    expect(screen.getByText("code")).toBeInTheDocument();
    expect(screen.getByText("markdown")).toBeInTheDocument();

    // Only version > 1 gets a version badge
    expect(screen.getByText("v3")).toBeInTheDocument();
    expect(screen.queryByText("v1")).not.toBeInTheDocument();

    expect(screen.getByText("python")).toBeInTheDocument();
  });

  it("search matches on title and type text", async () => {
    const user = userEvent.setup();
    seedStore({
      artifacts: [
        makeArtifact({ id: "h", title: "Dashboard", type: "html" }),
        makeArtifact({ id: "m", title: "Notes", type: "markdown" }),
      ],
    });
    renderViewport();

    await user.type(
      screen.getByPlaceholderText("Search artifacts..."),
      "html",
    );
    expect(screen.getByText("Dashboard")).toBeInTheDocument();
    expect(screen.queryByText("Notes")).not.toBeInTheDocument();
  });

  it("selecting a row activates the artifact and opens detail mode", async () => {
    const user = userEvent.setup();
    seedStore({
      artifacts: [
        makeArtifact({ id: "a", title: "Alpha", content: "alpha body" }),
        makeArtifact({ id: "b", title: "Beta", content: "beta body" }),
      ],
    });
    renderViewport();

    await user.click(screen.getByText("Beta"));

    expect(useChatUIStore.getState().activeArtifactId).toBe("b");
    // Detail view: header title + rendered content, list search gone
    expect(screen.getByText("beta body")).toBeInTheDocument();
    expect(
      screen.queryByPlaceholderText("Search artifacts..."),
    ).not.toBeInTheDocument();
  });

  it("New creates a blank markdown artifact for the active chat and opens it", async () => {
    const user = userEvent.setup();
    seedStore({ openChat: "chat-9" });
    renderViewport();

    await user.click(screen.getByRole("button", { name: /new/i }));

    const state = useChatUIStore.getState();
    expect(state.artifacts).toHaveLength(1);
    expect(state.artifacts[0]).toMatchObject({
      title: "Untitled",
      content: "",
      type: "markdown",
      version: 1,
      persisted: false,
      chatId: "chat-9",
    });
    expect(state.activeArtifactId).toBe(state.artifacts[0].id);
    // Detail view for the new artifact
    expect(screen.getByText("Untitled")).toBeInTheDocument();
    expect(
      screen.queryByPlaceholderText("Search artifacts..."),
    ).not.toBeInTheDocument();
  });
});

// --- Detail mode ---------------------------------------------------------------

describe("detail mode", () => {
  it("opens directly in detail when an artifact is already active", () => {
    seedStore({
      artifacts: [makeArtifact({ id: "a", title: "Alpha", content: "alpha body" })],
      activeArtifactId: "a",
    });
    renderViewport();
    expect(screen.getByText("alpha body")).toBeInTheDocument();
  });

  it("falls back to the first artifact when the active id is unknown", () => {
    seedStore({
      artifacts: [makeArtifact({ id: "a", title: "Alpha", content: "alpha body" })],
      activeArtifactId: "ghost",
    });
    renderViewport();
    expect(screen.getByText("alpha body")).toBeInTheDocument();
  });

  it("falls through to the list when detail is requested but no artifacts exist", () => {
    seedStore({ activeArtifactId: "ghost", openChat: "chat-1" });
    renderViewport();
    expect(
      screen.getByText(
        "No artifacts yet. Create one or ask the model to generate a report.",
      ),
    ).toBeInTheDocument();
  });

  it("the back arrow returns to the list", async () => {
    const user = userEvent.setup();
    seedStore({
      artifacts: [makeArtifact({ id: "a", title: "Alpha" })],
      activeArtifactId: "a",
    });
    renderViewport();

    await user.click(backButton());
    expect(
      screen.getByPlaceholderText("Search artifacts..."),
    ).toBeInTheDocument();
  });

  it("renaming via the header immediately persists the title to the store", async () => {
    const user = userEvent.setup();
    seedStore({
      artifacts: [makeArtifact({ id: "a", title: "Old Title" })],
      activeArtifactId: "a",
    });
    renderViewport();

    await user.dblClick(screen.getByText("Old Title"));
    const input = screen.getByDisplayValue("Old Title");
    await user.clear(input);
    await user.type(input, "New Title{Enter}");

    expect(screen.getByText("New Title")).toBeInTheDocument();
    expect(useChatUIStore.getState().artifacts[0].title).toBe("New Title");
  });

  it("copy writes content to the clipboard and shows a check for 2 seconds", async () => {
    jest.useFakeTimers();
    installClipboardMock();
    seedStore({
      artifacts: [makeArtifact({ id: "a", content: "copy me" })],
      activeArtifactId: "a",
    });
    renderViewport();

    fireEvent.click(copyButton());

    expect(mockWriteText).toHaveBeenCalledWith("copy me");
    expect(await screen.findByTestId("lucide-check")).toBeInTheDocument();
    expect(screen.queryByTestId("lucide-copy")).not.toBeInTheDocument();

    act(() => {
      jest.advanceTimersByTime(2000);
    });
    expect(screen.getByTestId("lucide-copy")).toBeInTheDocument();
  });

  it("keeps the copy icon and reports the error when the clipboard write fails", async () => {
    installClipboardMock();
    const error = new DOMException("denied", "NotAllowedError");
    mockWriteText.mockRejectedValueOnce(error);
    const consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
    seedStore({
      artifacts: [makeArtifact({ id: "a", content: "copy me" })],
      activeArtifactId: "a",
    });
    renderViewport();

    fireEvent.click(copyButton());

    await waitFor(() =>
      expect(consoleError).toHaveBeenCalledWith("Failed to copy artifact", error),
    );
    expect(screen.getByTestId("lucide-copy")).toBeInTheDocument();
    expect(screen.queryByTestId("lucide-check")).not.toBeInTheDocument();
    consoleError.mockRestore();
  });

  it("renders html artifacts in a sandboxed iframe via srcDoc with a network-blocking CSP", async () => {
    const html = "<html><body><h1>Chart</h1></body></html>";
    seedStore({
      artifacts: [
        makeArtifact({ id: "h", title: "Dash", type: "html", content: html }),
      ],
      activeArtifactId: "h",
    });
    renderViewport();

    const iframe = await screen.findByTitle("Dash");
    // The document content is preserved, prefixed by a meta CSP that blocks
    // all network from artifact content (srcdoc otherwise inherits the parent
    // CSP, whose connect-src would allow exfiltration beacons).
    const srcDoc = iframe.getAttribute("srcdoc") ?? "";
    expect(srcDoc).toContain(html);
    expect(srcDoc).toContain('http-equiv="Content-Security-Policy"');
    expect(srcDoc).toContain("default-src 'none'");
    expect(iframe).toHaveAttribute("sandbox", "allow-scripts");
  });

  it("renders svg artifacts in the same sandboxed, CSP'd frame as html", async () => {
    // A rendered basemap (roots-geospatial-geoprocessing RenderSVG) arrives as an
    // image/svg+xml workspace object -> artifact.type "svg". Before this
    // branch existed it fell through to <Markdown>, which has no rehype-raw
    // and therefore escaped the markup instead of drawing the map.
    const svg =
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">' +
      '<g id="boundaries" fill="none" stroke="#888"><path d="M0,0 L1,1Z" /></g></svg>';
    seedStore({
      artifacts: [
        makeArtifact({ id: "s", title: "Boundaries", type: "svg", content: svg }),
      ],
      activeArtifactId: "s",
    });
    renderViewport();

    const iframe = await screen.findByTitle("Boundaries");
    const srcDoc = iframe.getAttribute("srcdoc") ?? "";
    expect(srcDoc).toContain(svg);
    // SVG is active content, so it must inherit the same isolation as HTML.
    expect(srcDoc).toContain('http-equiv="Content-Security-Policy"');
    expect(srcDoc).toContain("default-src 'none'");
    expect(iframe).toHaveAttribute("sandbox", "allow-scripts");
  });

  it("rewrites known CDN scripts to /vendor and inlines the fetched source", async () => {
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      text: async () => "PLOTLY_SOURCE",
    });
    const html =
      '<html><head><script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script></head><body></body></html>';
    seedStore({
      artifacts: [
        makeArtifact({ id: "h", title: "Plot", type: "html", content: html }),
      ],
      activeArtifactId: "h",
    });
    renderViewport();

    const iframe = await screen.findByTitle("Plot");
    expect(global.fetch).toHaveBeenCalledWith("/vendor/plotly.min.js");
    const srcDoc = iframe.getAttribute("srcdoc") as string;
    expect(srcDoc).toContain("<script>PLOTLY_SOURCE</script>");
    expect(srcDoc).not.toContain("cdn.plot.ly");
    expect(srcDoc).not.toContain("/vendor/");
  });

  it("shows a spinner for html artifacts until vendor inlining resolves", async () => {
    let resolveFetch: (v: unknown) => void = () => {};
    (global.fetch as jest.Mock).mockReturnValue(
      new Promise((r) => (resolveFetch = r)),
    );
    const html =
      '<html><head><script src="https://cdn.jsdelivr.net/npm/d3@7/dist/d3.min.js"></script></head></html>';
    seedStore({
      artifacts: [
        makeArtifact({ id: "h", title: "D3", type: "html", content: html }),
      ],
      activeArtifactId: "h",
    });
    renderViewport();

    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
    expect(screen.queryByTitle("D3")).not.toBeInTheDocument();

    await act(async () => {
      resolveFetch({ ok: true, text: async () => "D3_SOURCE" });
    });
    expect(await screen.findByTitle("D3")).toBeInTheDocument();
  });
});

// --- HTML report zoom -----------------------------------------------------------

/**
 * The report is rendered at a fixed document width and CSS-scaled, because a
 * sandboxed srcDoc iframe hides its content size from the parent. jsdom reports
 * clientWidth 0 and never fires a ResizeObserver, so the panel width and its
 * resize notifications are driven by hand here.
 */
describe("html report zoom", () => {
  const DOC_WIDTH = 820;
  let panelWidth = DOC_WIDTH / 2;
  let resizeCallbacks: Array<() => void> = [];
  const realResizeObserver = globalThis.ResizeObserver;

  beforeEach(() => {
    panelWidth = DOC_WIDTH / 2;
    resizeCallbacks = [];
    Object.defineProperty(HTMLElement.prototype, "clientWidth", {
      configurable: true,
      get() {
        return panelWidth;
      },
    });
    (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver =
      class {
        constructor(cb: () => void) {
          resizeCallbacks.push(cb);
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      };
  });

  afterEach(() => {
    delete (HTMLElement.prototype as unknown as Record<string, unknown>)
      .clientWidth;
    globalThis.ResizeObserver = realResizeObserver;
  });

  async function renderReport() {
    seedStore({
      artifacts: [
        makeArtifact({
          id: "h",
          title: "Report",
          type: "html",
          content: "<html><body><h1>Chart</h1></body></html>",
        }),
      ],
      activeArtifactId: "h",
    });
    renderViewport();
    await screen.findByTitle("Report");
  }

  const zoomReadout = () => screen.getByText(/^\d+%$/);
  const zoomButton = (name: string) => screen.getByRole("button", { name });

  it("scales an over-wide report down to fit the panel", async () => {
    await renderReport();
    // Half the document width of panel → half scale, so nothing is clipped.
    expect(zoomReadout()).toHaveTextContent("50%");
  });

  it("a manual zoom stops tracking the panel until Fit to width is pressed", async () => {
    await renderReport();

    fireEvent.click(zoomButton("Zoom in"));
    expect(zoomReadout()).toHaveTextContent("60%");

    // A pinned zoom must survive a panel resize, or any layout change would
    // silently undo what the user chose.
    panelWidth = DOC_WIDTH / 4;
    act(() => resizeCallbacks.forEach((cb) => cb()));
    expect(zoomReadout()).toHaveTextContent("60%");

    // Fit hands tracking back, now against the narrower panel.
    fireEvent.click(zoomButton("Fit to width"));
    expect(zoomReadout()).toHaveTextContent("25%");
  });

  it("clamps the zoom to the supported range", async () => {
    await renderReport();

    for (let i = 0; i < 10; i++) fireEvent.click(zoomButton("Zoom out"));
    expect(zoomReadout()).toHaveTextContent("25%");

    for (let i = 0; i < 30; i++) fireEvent.click(zoomButton("Zoom in"));
    expect(zoomReadout()).toHaveTextContent("200%");
  });

  it("never upscales a report that already fits", async () => {
    // Upscaling past 1:1 only blurs the text, so a roomy panel renders 1:1.
    panelWidth = DOC_WIDTH * 3;
    await renderReport();
    expect(zoomReadout()).toHaveTextContent("100%");
  });
});

// --- Lazy loading of persisted artifacts ---------------------------------------

describe("persisted-content lazy loading", () => {
  const persisted = () =>
    makeArtifact({ id: "p1", title: "Saved", content: "", persisted: true });

  it("loads content from xylem, disables copy while empty, then renders it", async () => {
    let resolveDoc: (v: unknown) => void = () => {};
    mockGetDocumentContent.mockReturnValue(
      new Promise((r) => (resolveDoc = r)),
    );
    seedStore({ artifacts: [persisted()], activeArtifactId: "p1" });
    renderViewport();

    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
    expect(copyButton()).toBeDisabled();

    // The first fetch attempt fires from a setTimeout(0)
    await waitFor(() => expect(mockGetDocumentContent).toHaveBeenCalled());
    await act(async () => {
      resolveDoc({ content: "# Loaded body" });
    });

    expect(mockGetDocumentContent).toHaveBeenCalledWith("p1");
    expect(await screen.findByText("# Loaded body")).toBeInTheDocument();
    expect(useChatUIStore.getState().artifacts[0].content).toBe("# Loaded body");
    expect(copyButton()).toBeEnabled();
  });

  it("shows the failure state after 3 attempts and Retry restarts loading", async () => {
    jest.useFakeTimers();
    mockGetDocumentContent.mockRejectedValue(new Error("boom"));
    seedStore({ artifacts: [persisted()], activeArtifactId: "p1" });
    renderViewport();

    // Attempt 1 (delay 0), attempt 2 (delay 1s), attempt 3 (delay 2s)
    await act(async () => {
      jest.advanceTimersByTime(0);
    });
    await act(async () => {
      jest.advanceTimersByTime(1000);
    });
    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
    await act(async () => {
      jest.advanceTimersByTime(2000);
    });

    expect(mockGetDocumentContent).toHaveBeenCalledTimes(3);
    expect(
      screen.getByText("Failed to load artifact content"),
    ).toBeInTheDocument();

    // Retry resets and loading resumes
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
    expect(
      screen.queryByText("Failed to load artifact content"),
    ).not.toBeInTheDocument();
    await act(async () => {
      jest.advanceTimersByTime(0);
    });
    expect(mockGetDocumentContent).toHaveBeenCalledTimes(4);
  });
});

// --- objectId deep-linking ------------------------------------------------------

describe("state.objectId", () => {
  it("opens an already-known artifact in detail", () => {
    seedStore({
      artifacts: [
        makeArtifact({ id: "a", title: "Alpha", content: "alpha body" }),
        makeArtifact({ id: "b", title: "Beta", content: "beta body" }),
      ],
      activeArtifactId: null,
    });
    renderViewport({ objectId: "b" });

    expect(screen.getByText("beta body")).toBeInTheDocument();
    expect(useChatUIStore.getState().activeArtifactId).toBe("b");
  });

  it("fetches unknown objects from xylem and injects them as persisted artifacts", async () => {
    mockGetWorkspaceObject.mockResolvedValue({
      title: "Fetched Doc",
      mime_type: "text/html",
    });
    mockGetDocumentContent.mockReturnValue(new Promise(() => {}));
    renderViewport({ objectId: "obj-42" });

    await waitFor(() =>
      expect(useChatUIStore.getState().artifacts).toHaveLength(1),
    );
    expect(mockGetWorkspaceObject).toHaveBeenCalledWith("obj-42");
    expect(useChatUIStore.getState().artifacts[0]).toMatchObject({
      id: "obj-42",
      title: "Fetched Doc",
      type: "html",
      persisted: true,
    });
    expect(await screen.findByText("Fetched Doc")).toBeInTheDocument();
  });
});

// --- References panel (artifact lineage) ----------------------------------------

describe("References panel", () => {
  const persistedDoc = () =>
    makeArtifact({
      id: "p1",
      title: "Report",
      content: "# Body",
      type: "markdown",
      persisted: true,
    });

  it("is not shown for a non-persisted artifact", () => {
    seedStore({
      artifacts: [makeArtifact({ id: "d1", persisted: false })],
      activeArtifactId: "d1",
    });
    renderViewport();
    expect(screen.queryByRole("button", { name: /Sources/i })).toBeNull();
  });

  it("does not fetch lineage until expanded, then lists the source datasets", async () => {
    mockGetDatasetLineage.mockResolvedValue({
      root_id: "p1",
      nodes: [
        { id: "p1", type: "dataset", label: "Report" }, // the artifact (root)
        { id: "inv-1", type: "invocation", label: "RunSQLQuery" }, // plumbing
        { id: "ds-quakes", type: "dataset", label: "USGS Quakes" },
        { id: "ds-weather", type: "dataset", label: "Weather Alerts" },
      ],
      edges: [],
    });
    seedStore({ artifacts: [persistedDoc()], activeArtifactId: "p1" });
    renderViewport();

    // Collapsed by default → no lineage request yet (bounded work).
    expect(mockGetDatasetLineage).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /Sources/i }));

    // Source datasets appear; the artifact itself and the invocation node don't.
    expect(await screen.findByText("USGS Quakes")).toBeInTheDocument();
    expect(screen.getByText("Weather Alerts")).toBeInTheDocument();
    expect(screen.queryByText("RunSQLQuery")).toBeNull();
    // depth:1 → only the artifact's DIRECT consumed parents, matching the set
    // the server deterministically recorded (not the transitive closure).
    expect(mockGetDatasetLineage).toHaveBeenCalledWith("p1", {
      direction: "ancestors",
      depth: 1,
    });
  });

  it("shows an explicit empty state when no datasets were consumed", async () => {
    mockGetDatasetLineage.mockResolvedValue({
      root_id: "p1",
      nodes: [{ id: "p1", type: "dataset", label: "Report" }],
      edges: [],
    });
    seedStore({ artifacts: [persistedDoc()], activeArtifactId: "p1" });
    renderViewport();

    fireEvent.click(screen.getByRole("button", { name: /Sources/i }));
    expect(
      await screen.findByText(/No source datasets recorded/i),
    ).toBeInTheDocument();
  });
});

// --- Editor ---------------------------------------------------------------------

describe("editor", () => {
  function seedDetail(content = "# Hello\n\nworld") {
    seedStore({
      artifacts: [makeArtifact({ id: "a", title: "Report", content })],
      activeArtifactId: "a",
    });
  }

  async function openEditor(user: ReturnType<typeof userEvent.setup>) {
    renderViewport();
    await user.click(screen.getByRole("button", { name: /edit/i }));
  }

  it("opens in raw mode with the content in a textarea", async () => {
    const user = userEvent.setup();
    seedDetail("raw body");
    await openEditor(user);

    expect(screen.getByRole("textbox")).toHaveValue("raw body");
    // Rich-mode toolbar is absent in raw mode
    expect(screen.queryByTestId("lucide-bold")).not.toBeInTheDocument();
  });

  it("saves edited raw content and returns to detail", async () => {
    const user = userEvent.setup();
    seedDetail("original");
    await openEditor(user);

    const textarea = screen.getByRole("textbox");
    await user.clear(textarea);
    await user.type(textarea, "rewritten body");
    await user.click(screen.getByRole("button", { name: /save/i }));

    expect(useChatUIStore.getState().artifacts[0].content).toBe(
      "rewritten body",
    );
    // Back on detail: Edit action visible again, content rendered
    expect(screen.getByRole("button", { name: /edit/i })).toBeInTheDocument();
    expect(screen.getByText("rewritten body")).toBeInTheDocument();
  });

  it("cancel discards draft content changes", async () => {
    const user = userEvent.setup();
    seedDetail("original");
    await openEditor(user);

    const textarea = screen.getByRole("textbox");
    await user.clear(textarea);
    await user.type(textarea, "discarded");
    await user.click(screen.getByRole("button", { name: /cancel/i }));

    expect(useChatUIStore.getState().artifacts[0].content).toBe("original");
    expect(screen.getByText("original")).toBeInTheDocument();
  });

  it("title edits stay local until Save persists them", async () => {
    const user = userEvent.setup();
    seedDetail();
    await openEditor(user);

    await user.dblClick(screen.getByText("Report"));
    const input = screen.getByDisplayValue("Report");
    await user.clear(input);
    await user.type(input, "Renamed{Enter}");

    // Local draft only
    expect(useChatUIStore.getState().artifacts[0].title).toBe("Report");

    await user.click(screen.getByRole("button", { name: /save/i }));
    expect(useChatUIStore.getState().artifacts[0].title).toBe("Renamed");
  });

  it("preview mode renders the draft as markdown", async () => {
    const user = userEvent.setup();
    seedDetail("original");
    await openEditor(user);

    const textarea = screen.getByRole("textbox");
    await user.clear(textarea);
    await user.type(textarea, "preview draft");
    await user.click(screen.getByRole("button", { name: /preview/i }));

    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.getByText("preview draft")).toBeInTheDocument();
  });

  it("rich mode renders parsed markdown and a formatting toolbar wired to execCommand", async () => {
    const user = userEvent.setup();
    seedDetail("# Big Title\n\nbody");
    await openEditor(user);

    await user.click(screen.getByRole("button", { name: /rich/i }));

    // marked turned "# Big Title" into a real heading
    expect(
      screen.getByRole("heading", { name: "Big Title" }),
    ).toBeInTheDocument();

    // Toolbar appears and drives document.execCommand
    await user.click(
      screen.getByTestId("lucide-bold").closest("button") as HTMLElement,
    );
    expect(mockExecCommand).toHaveBeenCalledWith("bold", false, undefined);

    await user.click(
      screen.getByTestId("lucide-heading1").closest("button") as HTMLElement,
    );
    expect(mockExecCommand).toHaveBeenCalledWith("formatBlock", false, "h2");
  });

  it("every rich formatting action drives its own execCommand", async () => {
    const user = userEvent.setup();
    seedDetail("body");
    await openEditor(user);
    await user.click(screen.getByRole("button", { name: /rich/i }));

    const action = (icon: string) =>
      screen.getByTestId(`lucide-${icon}`).closest("button") as HTMLElement;

    await user.click(action("italic"));
    expect(mockExecCommand).toHaveBeenCalledWith("italic", false, undefined);
    await user.click(action("code"));
    expect(mockExecCommand).toHaveBeenCalledWith("formatBlock", false, "pre");
    await user.click(action("list"));
    expect(mockExecCommand).toHaveBeenCalledWith(
      "insertUnorderedList",
      false,
      undefined,
    );
  });

  it("keeps an unparseable draft editable instead of blanking the surface", async () => {
    const user = userEvent.setup();
    mockMarkedParse.mockImplementation(() => {
      throw new Error("unbalanced markdown");
    });
    seedDetail("half-written **markdown");
    await openEditor(user);

    await user.click(screen.getByRole("button", { name: /rich/i }));

    // The raw text survives, so the user can fix it rather than losing it.
    expect(screen.getByText("half-written **markdown")).toBeInTheDocument();
  });

  it("editor copy falls back to the draft when the rich surface is empty", async () => {
    const user = userEvent.setup();
    seedDetail("draft body");
    const { container } = render(<ArtifactsViewport id="vp" />);
    await user.click(screen.getByRole("button", { name: /edit/i }));
    await user.click(screen.getByRole("button", { name: /rich/i }));

    // An empty contenteditable must not copy an empty string over real content.
    (container.querySelector("[contenteditable]") as HTMLElement).textContent =
      "";

    installClipboardMock();
    fireEvent.click(copyButton());
    expect(mockWriteText).toHaveBeenCalledWith("draft body");
  });

  it("switching from rich back to raw syncs the edited text into the draft", async () => {
    const user = userEvent.setup();
    seedDetail("start text");
    const { container } = render(<ArtifactsViewport id="vp" />);
    await user.click(screen.getByRole("button", { name: /edit/i }));
    await user.click(screen.getByRole("button", { name: /rich/i }));

    const editable = container.querySelector(
      "[contenteditable]",
    ) as HTMLElement;
    editable.textContent = "edited in rich mode";

    await user.click(screen.getByRole("button", { name: /raw/i }));
    expect(screen.getByRole("textbox")).toHaveValue("edited in rich mode");
  });

  it("saving from rich mode persists the rich editor text", async () => {
    const user = userEvent.setup();
    seedDetail("start text");
    const { container } = render(<ArtifactsViewport id="vp" />);
    await user.click(screen.getByRole("button", { name: /edit/i }));
    await user.click(screen.getByRole("button", { name: /rich/i }));

    const editable = container.querySelector(
      "[contenteditable]",
    ) as HTMLElement;
    editable.textContent = "rich saved body";

    await user.click(screen.getByRole("button", { name: /save/i }));
    expect(useChatUIStore.getState().artifacts[0].content).toBe(
      "rich saved body",
    );
  });

  it("editor copy in rich mode writes the live rich-editor text, not the stale draft", async () => {
    const user = userEvent.setup();
    seedDetail("stale draft");
    const { container } = render(<ArtifactsViewport id="vp" />);
    await user.click(screen.getByRole("button", { name: /edit/i }));
    await user.click(screen.getByRole("button", { name: /rich/i }));

    const editable = container.querySelector(
      "[contenteditable]",
    ) as HTMLElement;
    editable.textContent = "live rich text";

    installClipboardMock();
    fireEvent.click(copyButton());
    expect(mockWriteText).toHaveBeenCalledWith("live rich text");
    expect(mockWriteText).not.toHaveBeenCalledWith("stale draft");
  });

  it("editor copy writes the current draft to the clipboard", async () => {
    const user = userEvent.setup();
    seedDetail("original");
    await openEditor(user);

    const textarea = screen.getByRole("textbox");
    await user.clear(textarea);
    await user.type(textarea, "draft to copy");

    installClipboardMock();
    fireEvent.click(copyButton());
    expect(mockWriteText).toHaveBeenCalledWith("draft to copy");
    // Copy icon flips to a check (the Save button contributes another check)
    await waitFor(() =>
      expect(screen.queryByTestId("lucide-copy")).not.toBeInTheDocument(),
    );
    expect(screen.getAllByTestId("lucide-check").length).toBeGreaterThanOrEqual(2);
  });
});
