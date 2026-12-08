"use client";

import { useState } from "react";
import { ViewportShell } from "@/components/viewport/viewport-shell";
import type { ViewportType } from "@/lib/types/viewport-types";

/**
 * The platform-admin pane.
 *
 * Composed of viewports rather than bespoke chrome. `scope="platform"` makes the
 * shell read the platform viewport registry, so its type switcher offers only
 * platform-administration surfaces — today the MCP registry, and whatever is
 * registered with `scope: "platform"` as the system grows.
 *
 * That scoping is also what keeps chat out. Not a denylist: chat is
 * workspace-scoped, so it is simply not in this registry. An operator here is
 * doing platform work, and an agent acting in the same breath as a platform
 * mutation would both race those writes and blur whose action the audit trail
 * recorded.
 *
 * Deliberately its own pane under /admin rather than a mode over the workspace
 * shell: nothing here is workspace-scoped, so there is no workspace picker and
 * no workspace layout to inherit. Workspace administration — a single
 * workspace's membership — stays in the workspace shell where it belongs, on
 * the other authorization axis.
 *
 * Splitting into several platform viewports at once needs its own layout store
 * instance, which is deferred until a platform workflow needs two surfaces
 * side by side. Moving between them is the type switcher, and because this
 * shell is standalone — its id is not a node in the workspace layout tree the
 * store mutates — the page must own the current type and pass `onTypeChange`;
 * the store path would be a silent no-op here.
 */
export default function AdminPage() {
  const [type, setType] = useState<ViewportType>("mcp-registry");
  return (
    <div className="h-full">
      <ViewportShell
        id="admin-root"
        type={type}
        scope="platform"
        onTypeChange={setType}
      />
    </div>
  );
}
