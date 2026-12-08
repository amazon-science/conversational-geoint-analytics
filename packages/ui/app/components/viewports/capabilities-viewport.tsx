"use client";

import { useCallback } from "react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { CapabilityList } from "./capabilities/capability-list";
import { CapabilityDetail } from "./capabilities/capability-detail";
import { CapabilityPlayground } from "./capabilities/capability-playground";

type CapabilitiesViewMode = "list" | "detail" | "playground";

export function CapabilitiesViewport({ id, state }: ViewportProps) {
  const viewMode = (state?.viewMode as CapabilitiesViewMode) ?? "list";
  const selectedCapability = (state?.selectedCapability as string) ?? null;
  const setViewportState = useViewportStore((s) => s.setViewportState);

  const openCapability = useCallback(
    (name: string) =>
      setViewportState(id, { viewMode: "detail", selectedCapability: name }),
    [id, setViewportState],
  );

  const openPlayground = useCallback(
    (name: string) =>
      setViewportState(id, { viewMode: "playground", selectedCapability: name }),
    [id, setViewportState],
  );

  const goBack = useCallback(
    () => setViewportState(id, { viewMode: "list", selectedCapability: null }),
    [id, setViewportState],
  );

  const goToDetail = useCallback(
    () => setViewportState(id, { viewMode: "detail" }),
    [id, setViewportState],
  );

  switch (viewMode) {
    case "detail":
      return (
        <CapabilityDetail
          capabilityName={selectedCapability}
          onBack={goBack}
          onOpenPlayground={() =>
            selectedCapability && openPlayground(selectedCapability)
          }
        />
      );
    case "playground":
      return (
        <CapabilityPlayground
          capabilityName={selectedCapability}
          onBack={goToDetail}
        />
      );
    default:
      return (
        <div className="flex flex-col h-full overflow-y-auto">
          <CapabilityList onSelect={openCapability} />
        </div>
      );
  }
}
