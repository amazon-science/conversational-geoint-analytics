import { ExternalLink } from "lucide-react";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import type { ViewportType } from "@/lib/types/viewport-types";

interface ObjectLinkProps {
  id: string;
  label?: string;
  viewportType: ViewportType;
  viewportState: Record<string, unknown>;
}

/** The link-styled button every object link renders; the click stays local. */
function LinkButton({ label, onClick }: { label: string; onClick: () => void }) {
  const handleClick = (e: React.MouseEvent) => {
    e.stopPropagation();
    onClick();
  };

  return (
    <button
      onClick={handleClick}
      className="inline-flex items-center gap-1 text-[10px] text-primary-text hover:underline transition-colors"
    >
      {label}
      <ExternalLink className="h-2.5 w-2.5" />
    </button>
  );
}

export function ObjectLink({ id, label, viewportType, viewportState }: ObjectLinkProps) {
  return (
    <LinkButton
      label={label || id}
      onClick={() =>
        useViewportStore.getState().setViewportStateByType(viewportType, viewportState)
      }
    />
  );
}

export function PlanLink({ planId, label }: { planId: string; label?: string }) {
  return (
    <ObjectLink
      id={planId}
      label={label || "Open Script"}
      viewportType="plan"
      viewportState={{ viewMode: "detail", planId }}
    />
  );
}

export function AlertLink({ alertId, label }: { alertId: string; label?: string }) {
  return (
    <ObjectLink
      id={alertId}
      label={label || "Open Alert"}
      viewportType="alerts"
      viewportState={{ viewMode: "detail", alertId }}
    />
  );
}

/**
 * Opens the dataset's detail in Explorer, creating the pane when none is open.
 * It goes through `open_dataset` like every other dataset link: writing
 * Explorer state directly did nothing without an open pane.
 */
export function DatasetLink({ datasetId, label }: { datasetId: string; label?: string }) {
  return (
    <LinkButton
      label={label || "Open Dataset"}
      onClick={() =>
        handleUIAction({ action: "open_dataset", params: { dataset_id: datasetId } })
      }
    />
  );
}
