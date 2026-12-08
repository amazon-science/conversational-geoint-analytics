"use client";

import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { ServerExplorer } from "@/components/mcp/server-explorer";

/**
 * Data sources — the MCP registry, as any workspace member may explore it.
 *
 * Renders the same `ServerExplorer` as /admin. The component is identical; what
 * differs is the facets it offers, which it derives from the caller's
 * capabilities. So an operator opening this viewport gets the operations facet
 * and the curation controls here too, rather than having to go somewhere else
 * for them.
 */
export function DataSourcesViewport(_props: ViewportProps) {
  return <ServerExplorer title="Data Sources" />;
}
