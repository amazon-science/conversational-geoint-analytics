/**
 * Contract for useFocusSync(viewportId, currentObjectId):
 *
 * Syncs the app-wide "focused dataset" (selection store) into a specific
 * viewport (viewport store) by navigating that viewport to a detail view.
 *
 * - When the focused dataset CHANGES (after mount) to a dataset different
 *   from the viewport's currentObjectId, the viewport's state is patched
 *   with { viewMode: "detail", objectId: <focused id>, tab: "rows" }.
 * - Focus that is already set at mount time does NOT trigger navigation
 *   (only changes are synced — prev ref initialized to current focus).
 * - Focusing the dataset the viewport is already showing (currentObjectId)
 *   does NOT navigate.
 * - Clearing focus (null) does NOT navigate.
 * - Feature focus counts as dataset focus: focusing a feature navigates to
 *   its parent datasetId.
 * - Chat/artifact focus yields no focused dataset, so no navigation.
 * - Existing viewport state keys are preserved (merge, not replace).
 */
import { renderHook, act } from '@testing-library/react';
import { useFocusSync } from '@/hooks/use-focus-sync';
import { useSelectionStore } from '@/lib/store/selection-slice';
import { useViewportStore } from '@/lib/store/viewport-slice';

const VIEWPORT_ID = 'table-1';

function viewportState(): Record<string, unknown> | undefined {
  const layout = useViewportStore.getState().layout;
  if (layout.type === 'viewport' && layout.id === VIEWPORT_ID) {
    return layout.state;
  }
  throw new Error('unexpected layout shape in test');
}

beforeEach(() => {
  useSelectionStore.setState({ focus: null });
  useViewportStore.setState({
    layout: {
      type: 'viewport',
      id: VIEWPORT_ID,
      viewport: 'dataTable',
      state: { existingKey: 'keep-me' },
    },
  });
});

describe('useFocusSync', () => {
  it('navigates the viewport to detail rows when a new dataset gains focus', () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-42' });
    });

    expect(viewportState()).toEqual({
      existingKey: 'keep-me',
      viewMode: 'detail',
      objectId: 'ds-42',
      tab: 'rows',
    });
  });

  it('does not navigate for focus that was already set before mount', () => {
    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-preexisting' });
    });

    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    expect(viewportState()).toEqual({ existingKey: 'keep-me' });
  });

  it('does not navigate when the focused dataset is already the current object', () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, 'ds-current'));

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-current' });
    });

    expect(viewportState()).toEqual({ existingKey: 'keep-me' });
  });

  it('does not navigate when focus is cleared to null', () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-1' });
    });
    act(() => {
      useSelectionStore.getState().setFocus(null);
    });

    // Still shows the navigation from ds-1; clearing focus changed nothing.
    expect(viewportState()).toMatchObject({ objectId: 'ds-1' });
  });

  it('navigates to the parent dataset when a feature gains focus', () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    act(() => {
      useSelectionStore.getState().setFocus({
        kind: 'feature',
        featureId: 'f-9',
        datasetId: 'ds-parent',
      });
    });

    expect(viewportState()).toMatchObject({
      viewMode: 'detail',
      objectId: 'ds-parent',
      tab: 'rows',
    });
  });

  it('ignores chat focus (no focused dataset)', () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    act(() => {
      useSelectionStore.getState().setFocus({ kind: 'chat', chatId: 'c-1' });
    });

    expect(viewportState()).toEqual({ existingKey: 'keep-me' });
  });

  it('navigates again when focus moves between distinct datasets', () => {
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-a' });
    });
    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-b' });
    });

    expect(viewportState()).toMatchObject({ objectId: 'ds-b' });
  });

  it('navigates again when the same dataset is re-focused after focus was cleared', () => {
    // The prev ref must be updated on EVERY focus change (including to null),
    // not only when a navigation fires. After clearing focus, re-focusing the
    // same dataset is a fresh change and must navigate again.
    renderHook(() => useFocusSync(VIEWPORT_ID, null));

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-again' });
    });
    act(() => {
      useSelectionStore.getState().setFocus(null);
    });

    // User navigates the viewport somewhere else in the meantime.
    act(() => {
      useViewportStore
        .getState()
        .setViewportState(VIEWPORT_ID, { viewMode: 'list', tab: 'map' });
    });

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-again' });
    });

    expect(viewportState()).toMatchObject({
      viewMode: 'detail',
      objectId: 'ds-again',
      tab: 'rows',
    });
  });

  it('re-navigates when focus returns to the dataset that was focused at mount', () => {
    // Prev ref must track the LATEST focus, not the mount-time focus.
    // Seed focus before mount, move away, then come back.
    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-original' });
    });
    renderHook(() => useFocusSync(VIEWPORT_ID, 'ds-elsewhere'));
    expect(viewportState()).toEqual({ existingKey: 'keep-me' });

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-other' });
    });
    expect(viewportState()).toMatchObject({ objectId: 'ds-other' });

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-original' });
    });
    expect(viewportState()).toMatchObject({
      viewMode: 'detail',
      objectId: 'ds-original',
      tab: 'rows',
    });
  });

  it('does not re-navigate after focus moves through chat and back to the same dataset id when it is current', () => {
    // Simulate the viewport already displaying ds-x (currentObjectId=ds-x):
    // focusing ds-x must never overwrite state, even after intermediate focus.
    renderHook(() => useFocusSync(VIEWPORT_ID, 'ds-x'));

    act(() => {
      useSelectionStore.getState().setFocus({ kind: 'chat', chatId: 'c-2' });
    });
    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: 'dataset', datasetId: 'ds-x' });
    });

    expect(viewportState()).toEqual({ existingKey: 'keep-me' });
  });
});
