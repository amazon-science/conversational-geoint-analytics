"use client";

import { useMemo } from "react";
import { Activity } from "lucide-react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { IFrameViewport } from "@/components/viewports/iframe-viewport";
import { useRuntimeConfig } from "@/components/providers/runtime-config-provider";

export interface GrafanaViewportState {
  dashboardUid?: string;
  panelId?: number;
  from?: string;
  to?: string;
  variables?: Record<string, string>;
  orgId?: number;
  path?: string;
}

function buildGrafanaUrl(
  state: GrafanaViewportState | undefined,
  grafanaBaseUrl: string,
): string | undefined {
  if (!grafanaBaseUrl) return undefined;

  if (state?.path) {
    return `${grafanaBaseUrl}${state.path}`;
  }

  if (!state?.dashboardUid) return grafanaBaseUrl;

  const params = new URLSearchParams();
  params.set("orgId", String(state.orgId ?? 1));
  params.set("kiosk", "");

  if (state.from) params.set("from", state.from);
  if (state.to) params.set("to", state.to);

  if (state.variables) {
    for (const [key, value] of Object.entries(state.variables)) {
      params.set(`var-${key}`, value);
    }
  }

  const base = state.panelId
    ? `${grafanaBaseUrl}/d/${state.dashboardUid}?viewPanel=${state.panelId}`
    : `${grafanaBaseUrl}/d/${state.dashboardUid}`;

  const separator = base.includes("?") ? "&" : "?";
  return `${base}${separator}${params.toString()}`;
}

// Access control lives at the boundaries, not here: the /admin layout guard
// decides who reaches this platform-scoped viewport, and the gateway's
// platform-admin ext_authz gate decides who reaches Grafana itself.
export function GrafanaViewport({ id, state }: ViewportProps) {
  const grafanaBaseUrl = useRuntimeConfig().grafanaUrl || "";
  const grafanaState = state as unknown as GrafanaViewportState | undefined;

  const iframeState = useMemo(() => {
    const url = buildGrafanaUrl(grafanaState, grafanaBaseUrl);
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
      title: "Grafana",
      allowedOrigins: origin ? [origin] : [],
      sandbox: "allow-scripts allow-same-origin allow-forms",
    };
  }, [grafanaState, grafanaBaseUrl]);

  if (!grafanaBaseUrl) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center text-muted-foreground gap-2">
        <Activity className="h-5 w-5" />
        <p className="text-[12px]">Grafana not configured</p>
        <p className="text-[11px]">
          Set NEXT_PUBLIC_GRAFANA_URL to enable dashboard embedding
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
