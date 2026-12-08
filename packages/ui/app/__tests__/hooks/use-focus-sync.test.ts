/**
 * Contract for useFocusSync (hooks/use-focus-sync.ts):
 *
 * - Watches the globally focused dataset (selection store focus of kind
 *   "dataset" or "feature") and, when the focus CHANGES to a dataset that is
 *   not the one already shown in this viewport (`currentObjectId`), navigates
 *   the viewport (by `viewportId`) to detail view of that dataset:
 *   { viewMode: "detail", objectId: <focusedDatasetId>, tab: "rows" }.
 * - Does NOT navigate on mount for a focus that was already set before the
 *   hook mounted (only reacts to changes after mount).
 * - Does NOT navigate when focus is cleared (null) or when the newly focused
 *   dataset is already the viewport's current object.
 * - Feature focus counts as focusing that feature's dataset.
 */

import { act, renderHook } from "@testing-library/react";
import { useFocusSync } from "@/hooks/use-focus-sync";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useViewportStore, findNode } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

const VIEWPORT_ID = "vp-under-test";

function viewportState(): Record<string, unknown> | undefined {
  const node = findNode(useViewportStore.getState().layout, VIEWPORT_ID);
  return node && node.type === "viewport" ? node.state : undefined;
}

function focusDataset(datasetId: string) {
  act(() => {
    useSelectionStore.getState().setFocus({ kind: "dataset", datasetId });
  });
}

describe("useFocusSync", () => {
  beforeEach(() => {
    act(() => {
      useSelectionStore.getState().reset();
      useViewportStore.getState().setLayout({
        type: "viewport",
        id: VIEWPORT_ID,
        viewport: "data",
        state: { viewMode: "list" },
      } as LayoutNode);
    });
  });

  it("navigates the viewport to detail view when a different dataset gains focus", () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    focusDataset("ds-42");

    expect(viewportState()).toMatchObject({
      viewMode: "detail",
      objectId: "ds-42",
      tab: "rows",
    });
  });

  it("treats feature focus as focusing the feature's dataset", () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: "feature", featureId: "f-1", datasetId: "ds-77" });
    });

    expect(viewportState()).toMatchObject({
      viewMode: "detail",
      objectId: "ds-77",
      tab: "rows",
    });
  });

  it("does not navigate on mount for a focus set before mounting", () => {
    focusDataset("ds-preexisting");

    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    expect(viewportState()).toEqual({ viewMode: "list" });
  });

  it("does not navigate when the focused dataset is already shown in this viewport", () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, "ds-current"));

    focusDataset("ds-current");

    expect(viewportState()).toEqual({ viewMode: "list" });
  });

  it("does not navigate when focus is cleared or moves to a non-dataset entity", () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    focusDataset("ds-1");
    expect(viewportState()).toMatchObject({ objectId: "ds-1" });

    // Clearing focus must not change the viewport again.
    act(() => {
      useSelectionStore.getState().setFocus(null);
    });
    expect(viewportState()).toMatchObject({ objectId: "ds-1" });

    // Chat focus derives no dataset — still no navigation change.
    act(() => {
      useSelectionStore.getState().setFocus({ kind: "chat", chatId: "c-9" });
    });
    expect(viewportState()).toMatchObject({ objectId: "ds-1" });
  });

  it("navigates again when the same dataset is re-focused after focus was cleared", () => {
    // The previous-focus tracker must follow EVERY focus change (including
    // clears), not only navigating ones. Otherwise re-focusing a dataset
    // after clearing focus would be silently ignored.
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    focusDataset("ds-1");
    expect(viewportState()).toMatchObject({ objectId: "ds-1" });

    act(() => {
      useSelectionStore.getState().setFocus(null);
    });

    // Simulate the user navigating this viewport back to the list view.
    act(() => {
      useViewportStore.getState().setLayout({
        type: "viewport",
        id: VIEWPORT_ID,
        viewport: "data",
        state: { viewMode: "list" },
      } as LayoutNode);
    });

    focusDataset("ds-1");
    expect(viewportState()).toMatchObject({
      viewMode: "detail",
      objectId: "ds-1",
      tab: "rows",
    });
  });

  it("navigates again when focus moves between two different datasets", () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    focusDataset("ds-a");
    focusDataset("ds-b");

    expect(viewportState()).toMatchObject({
      viewMode: "detail",
      objectId: "ds-b",
      tab: "rows",
    });
  });
});
