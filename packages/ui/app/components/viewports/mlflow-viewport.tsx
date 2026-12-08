"use client";

import { useMemo } from "react";
import { FlaskConical } from "lucide-react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { IFrameViewport } from "@/components/viewports/iframe-viewport";
import { useRuntimeConfig } from "@/components/providers/runtime-config-provider";

export interface MLFlowViewportState {
  experimentId?: string;
  runId?: string;
  modelName?: string;
  modelVersion?: string;
  path?: string;
}

function buildMLFlowUrl(
  state: MLFlowViewportState | undefined,
  mlflowBaseUrl: string,
): string | undefined {
  if (!mlflowBaseUrl) return undefined;

  if (state?.path) {
    return `${mlflowBaseUrl}${state.path}`;
  }
  if (state?.runId && state?.experimentId) {
    return `${mlflowBaseUrl}/#/experiments/${state.experimentId}/runs/${state.runId}`;
  }
  if (state?.experimentId) {
    return `${mlflowBaseUrl}/#/experiments/${state.experimentId}`;
  }
  if (state?.modelName && state?.modelVersion) {
    return `${mlflowBaseUrl}/#/models/${encodeURIComponent(state.modelName)}/versions/${state.modelVersion}`;
  }
  if (state?.modelName) {
    return `${mlflowBaseUrl}/#/models/${encodeURIComponent(state.modelName)}`;
  }

  return mlflowBaseUrl;
}

export function MLFlowViewport({ id, state }: ViewportProps) {
  const mlflowBaseUrl = useRuntimeConfig().mlflowUrl || "";
  const mlflowState = state as unknown as MLFlowViewportState | undefined;

  const iframeState = useMemo(() => {
    const url = buildMLFlowUrl(mlflowState, mlflowBaseUrl);
    if (!url) return undefined;

    const origin = (() => {
      try {
        if (url.startsWith("/")) return window.location.origin;
        return new URL(url).origin;
      } catch {
        return undefined;
      }
    })();

    return {
      url,
      title: "MLFlow",
      allowedOrigins: origin ? [origin] : [],
      sandbox: "allow-scripts allow-same-origin allow-forms",
    };
  }, [mlflowState, mlflowBaseUrl]);

  if (!mlflowBaseUrl) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center text-muted-foreground gap-2">
        <FlaskConical className="h-5 w-5" />
        <p className="text-[12px]">MLFlow not configured</p>
        <p className="text-[11px]">
          Set NEXT_PUBLIC_MLFLOW_URL to enable experiment tracking
        </p>
      </div>
    );
  }

  return (
    <IFrameViewport
      id={id}
      state={iframeState as unknown as Record<string, unknown>}
    />
  );
}
