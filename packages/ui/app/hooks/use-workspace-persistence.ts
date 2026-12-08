"use client";

import { useEffect, useRef, useCallback } from "react";
import { useViewportStore } from "@/lib/store";
import { seedLegacyMapLayers } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { getHeaders } from "@/lib/api/client";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";
import type { LayoutNode } from "@/lib/types/viewport-types";
import { useAnnotationsStore, type Annotation } from "@/lib/store/annotations-slice";
import { useChatUIStore } from "@/lib/store/chat-ui-slice";
import { artifactKindFromMime } from "@/lib/utils/artifact-mime";
import { useFangorn } from "@fangorn/react";
import { DataStructure } from "@fangorn/core";

interface WorkspaceStateResponse {
  layout_tree: LayoutNode;
  annotations: Annotation[];
  preset_name: string | null;
}

const DEBOUNCE_MS = 300;
const LOCAL_STORAGE_KEY = (wsId: string) => `fangorn:workspace-state:${wsId}`;

/** Source that marks an object as an agent-authored artifact. */
const ARTIFACT_SOURCE = "roots-platform-artifacts";
/** Cap on artifact stubs hydrated on workspace entry. */
const ARTIFACT_HYDRATION_LIMIT = 100;

function saveToLocalStorage(workspaceId: string, layout: LayoutNode, annotations: Annotation[]) {
  try {
    const payload = JSON.stringify({ layout_tree: layout, annotations });
    localStorage.setItem(LOCAL_STORAGE_KEY(workspaceId), payload);
  } catch {
    // QuotaExceeded or private browsing — non-fatal
  }
}

function loadFromLocalStorage(workspaceId: string): WorkspaceStateResponse | null {
  try {
    const raw = localStorage.getItem(LOCAL_STORAGE_KEY(workspaceId));
    if (!raw) return null;
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function useWorkspacePersistence(workspaceId: string | null) {
  const client = useFangorn();
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const loadedRef = useRef<string | null>(null);
  const skipNextAnnotationSave = useRef(false);

  useEffect(() => {
    if (!workspaceId || loadedRef.current === workspaceId) return;

    // Reset synchronously before the async load: the previous workspace's
    // layout must not remain visible/savable under the new workspace's key,
    // and saves stay gated (layoutHydrated=false) until the load resolves.
    loadedRef.current = null;
    useViewportStore.getState().beginLayoutHydration();

    let cancelled = false;

    async function load() {
      let state: WorkspaceStateResponse | null = null;

      // Try remote API first
      try {
        const headers = await getHeaders();
        const res = await fetch(`/api/workspace-state/${workspaceId}`, {
          headers,
          credentials: "include",
        });
        state = res.ok ? await res.json() : null;
      } catch {
        // API unavailable — fall through to localStorage
      }

      // Fall back to localStorage if API returned nothing
      if (!state?.layout_tree) {
        state = loadFromLocalStorage(workspaceId!);
      }

      if (cancelled) return;

      // Restore layout and lift the save gate. loadedRef is set in the same
      // tick, so a mutation arriving right after hydration saves under the
      // correct workspace key.
      loadedRef.current = workspaceId;
      useViewportStore
        .getState()
        .completeLayoutHydration(
          state?.layout_tree ??
            JSON.parse(JSON.stringify(PRESET_LAYOUTS.analysis)),
        );

      // Legacy map-layer migration — narrow by design: the ONLY trigger is an
      // out-of-tree plugin that writes the retired global layer fields
      // (visibleDatasetIds/datasetOrder/datasetLayerStyles) onto the
      // selection store at runtime. It does NOT recover returning-user
      // state: those fields were removed from SelectionState, and the
      // old global layer state was never persisted (only layout_tree +
      // annotations were serialized), so for every in-tree caller the
      // argument fields are undefined and seedLegacyMapLayers no-ops.
      // Per-node legacy `mapView` cameras are handled separately by
      // readMapState() normalization, not here.
      seedLegacyMapLayers(
        useSelectionStore.getState() as unknown as {
          visibleDatasetIds?: unknown;
          datasetOrder?: unknown;
          datasetLayerStyles?: unknown;
        },
      );

      if (state?.annotations?.length) {
        skipNextAnnotationSave.current = true;
        useAnnotationsStore.getState().replaceAnnotations(state.annotations);
      }

      if (!cancelled && workspaceId) {
        try {
          // Agent-authored artifacts persist via the roots-platform-artifacts
          // SaveArtifact tool, so their source is "roots-platform-artifacts"; filtering
          // by source keeps user uploads — also UNSTRUCTURED — out of the
          // artifact list. Both filters are applied server-side: fetching the
          // workspace to filter in the browser meant paging ~2,500 objects to
          // find ~20 artifacts.
          const documents = await client.xylem.searchDatasetObjects(
            "",
            ARTIFACT_HYDRATION_LIMIT,
            {
              structure: DataStructure.UNSTRUCTURED,
              source: ARTIFACT_SOURCE,
            },
          );
          const store = useChatUIStore.getState();
          for (const ds of documents) {
            store.upsertArtifactStub({
              id: ds.id,
              title: ds.title ?? ds.id,
              content: "",
              ...artifactKindFromMime(ds.mime_type),
              language: ds.language ?? undefined,
              version: 1,
              persisted: true,
            });
          }
        } catch {
          // Artifacts API unavailable — non-fatal
        }
      }
    }

    load();

    return () => {
      cancelled = true;
      if (debounceRef.current) {
        clearTimeout(debounceRef.current);
      }
    };
  }, [workspaceId, client]);

  // Debounced save of full workspace state
  const saveWorkspaceState = useCallback(
    (layout: LayoutNode, annotations: Annotation[]) => {
      if (!workspaceId) return;

      // Always persist to localStorage immediately (synchronous, reliable)
      saveToLocalStorage(workspaceId, layout, annotations);

      if (debounceRef.current) {
        clearTimeout(debounceRef.current);
      }

      debounceRef.current = setTimeout(async () => {
        try {
          const headers = await getHeaders();
          await fetch(`/api/workspace-state/${workspaceId}`, {
            method: "PUT",
            headers,
            credentials: "include",
            body: JSON.stringify({
              layout_tree: layout,
              annotations,
              preset_name: null,
            }),
          });
        } catch {
          // API unavailable — localStorage already saved above
        }
      }, DEBOUNCE_MS);
    },
    [workspaceId],
  );

  useEffect(() => {
    if (!workspaceId) return;

    const unsub = useViewportStore.subscribe((state, prev) => {
      if (state.layout !== prev.layout) {
        // Save only after hydration resolved for THIS workspace. Saving
        // earlier persists the default (or the previous workspace's) layout
        // under this workspace's key — the "sometimes one giant chat pane"
        // poisoning bug. prev.layoutHydrated additionally skips the
        // hydration set itself (no point echoing the loaded tree back).
        if (
          !state.layoutHydrated ||
          !prev.layoutHydrated ||
          loadedRef.current !== workspaceId
        ) {
          return;
        }
        const annotations = useAnnotationsStore.getState().annotations;
        saveWorkspaceState(state.layout, annotations);
      }
    });

    return () => {
      unsub();
    };
  }, [workspaceId, saveWorkspaceState]);

  useEffect(() => {
    if (!workspaceId) return;

    const unsub = useAnnotationsStore.subscribe((state, prev) => {
      if (state.annotations !== prev.annotations) {
        if (skipNextAnnotationSave.current) {
          skipNextAnnotationSave.current = false;
          return;
        }
        // Same hydration gate as the layout subscription: this save writes
        // the layout tree too, so it must not run against a provisional one.
        const viewport = useViewportStore.getState();
        if (!viewport.layoutHydrated || loadedRef.current !== workspaceId) {
          return;
        }
        saveWorkspaceState(viewport.layout, state.annotations);
      }
    });

    return () => {
      unsub();
    };
  }, [workspaceId, saveWorkspaceState]);

}
