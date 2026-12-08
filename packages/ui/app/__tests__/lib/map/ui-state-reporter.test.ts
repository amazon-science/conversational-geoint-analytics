/**
 * The browser reports the map back to the agent after applying its UI actions
 * so `ui.state()` reads what was drawn, not what Xylem accepted.
 */

import { MAP_STATE_KEY } from "@/lib/store/map-state";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useMapRuntimeStore } from "@/lib/map/map-runtime-store";
import {
  UI_STATE_REPORT_DEBOUNCE_MS,
  appliedUiActionCount,
  noteUiActionApplied,
  stopUiStateReporting,
} from "@/lib/map/ui-state-reporter";
import { clearUIActionQueue, enqueueUIAction } from "@/lib/store/ui-action-apply";

jest.mock("@/components/ui/use-toast", () => ({ toast: jest.fn() }));

function fakeClient() {
  const reportUiState = jest.fn(async () => undefined);
  return { client: { entmoot: { reportUiState } } as any, reportUiState };
}

async function flushPromises(): Promise<void> {
  for (let i = 0; i < 5; i++) await Promise.resolve();
}

function layoutWithMap(): void {
  useViewportStore.setState({
    layout: {
      type: "viewport",
      id: "map-a",
      viewport: "map",
      state: {
        [MAP_STATE_KEY]: {
          schemaVersion: 1,
          layers: [],
          camera: { longitude: 0, latitude: 0, zoom: 2 },
        },
      },
    },
    layoutHydrated: true,
    activeViewportId: null,
    maximizedViewportId: null,
    floatingViewport: null,
  });
}

beforeEach(() => {
  jest.useFakeTimers();
  layoutWithMap();
  useMapRuntimeStore.setState({ maps: {} });
});

afterEach(() => {
  stopUiStateReporting("exec-1");
  jest.useRealTimers();
});

describe("ui-state reporter", () => {
  it("reports the applied count and the resulting map once changes settle", () => {
    const { client, reportUiState } = fakeClient();

    noteUiActionApplied("exec-1", client);
    noteUiActionApplied("exec-1", client);
    expect(reportUiState).not.toHaveBeenCalled();

    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);

    expect(reportUiState).toHaveBeenCalledTimes(1);
    const [executionId, report] = reportUiState.mock.calls[0] as unknown as [
      string,
      { applied_ui_actions: number; state: { maps: { viewport_id: string }[] } },
    ];
    expect(executionId).toBe("exec-1");
    expect(report.applied_ui_actions).toBe(2);
    expect(report.state.maps.map((m) => m.viewport_id)).toEqual(["map-a"]);
  });

  it("reports again when a layer finishes loading after the action", async () => {
    const { client, reportUiState } = fakeClient();
    noteUiActionApplied("exec-1", client);
    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);
    await flushPromises();

    useViewportStore.getState().addMapLayer("map-a", "ds_new");
    useMapRuntimeStore.getState().setLayer("map-a", "ds_new", {
      featureCount: 42,
      drawnCount: 42,
      truncated: false,
      loading: false,
      color: "#5f8a6f",
      title: "New",
    });
    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);

    expect(reportUiState).toHaveBeenCalledTimes(2);
    const latest = (reportUiState.mock.calls[1] as unknown as [string, any])[1];
    expect(latest.state.maps[0].layers).toEqual([
      expect.objectContaining({ dataset_id: "ds_new", feature_count: 42 }),
    ]);
  });

  it("does not resend an unchanged state", async () => {
    const { client, reportUiState } = fakeClient();
    noteUiActionApplied("exec-1", client);
    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);
    await flushPromises();

    useMapRuntimeStore.getState().mountMap("unrelated");
    useMapRuntimeStore.getState().unmountMap("unrelated");
    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);
    await flushPromises();

    expect(reportUiState).toHaveBeenCalledTimes(1);
  });

  it("stops reporting when the execution ends", () => {
    const { client, reportUiState } = fakeClient();
    noteUiActionApplied("exec-1", client);

    stopUiStateReporting("exec-1");
    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);
    useViewportStore.getState().addMapLayer("map-a", "ds_late");
    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);

    expect(reportUiState).not.toHaveBeenCalled();
    expect(appliedUiActionCount("exec-1")).toBe(0);
  });

  it("counts each action the apply queue applies, until the queue is cleared", async () => {
    jest.useRealTimers();
    const { client } = fakeClient();

    await enqueueUIAction("exec-1", "clear_selection", {}, { client });
    await enqueueUIAction("exec-1", "clear_selection", {}, { client });
    expect(appliedUiActionCount("exec-1")).toBe(2);

    clearUIActionQueue("exec-1");
    expect(appliedUiActionCount("exec-1")).toBe(0);
  });

  it("counts an action whose apply threw, so ui.state() does not wait on it", async () => {
    jest.useRealTimers();
    const { client } = fakeClient();
    const quiet = jest.spyOn(console, "error").mockImplementation(() => undefined);

    // A batch whose `actions` is not a list throws inside the apply.
    await enqueueUIAction("exec-1", "batch", { actions: 5 }, { client });

    expect(quiet).toHaveBeenCalled();
    expect(appliedUiActionCount("exec-1")).toBe(1);
    quiet.mockRestore();
    clearUIActionQueue("exec-1");
  });

  it("sends one report at a time and follows with the latest state", async () => {
    let release: () => void = () => undefined;
    const reportUiState = jest
      .fn()
      .mockImplementationOnce(() => new Promise<void>((r) => (release = r)))
      .mockResolvedValue(undefined);
    const client = { entmoot: { reportUiState } } as any;

    noteUiActionApplied("exec-1", client);
    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);
    noteUiActionApplied("exec-1", client);
    jest.advanceTimersByTime(UI_STATE_REPORT_DEBOUNCE_MS);
    expect(reportUiState).toHaveBeenCalledTimes(1);

    release();
    await flushPromises();

    expect(reportUiState).toHaveBeenCalledTimes(2);
    expect((reportUiState.mock.calls[1] as any[])[1].applied_ui_actions).toBe(2);
  });
});
