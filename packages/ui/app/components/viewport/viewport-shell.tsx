"use client";

import { Suspense, useCallback, useContext, useMemo, useRef, useSyncExternalStore } from "react";
import { ChevronDown, X, Columns2, Rows2, GripVertical, Maximize2, Minimize2, ExternalLink } from "lucide-react";
import { useViewportStore } from "@/lib/store";
import {
  VIEWPORT_LABELS,
  type ViewportType,
} from "@/lib/types/viewport-types";
import type { ViewportScope } from "@fangorn/plugins";
import { ViewportContent } from "@/components/viewport/viewport-registry";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useMergeGripDrag } from "@/components/viewport/corner-grip";
import { PluginRegistryContext } from "@fangorn/plugins";
import type { ComponentType, SVGProps } from "react";

type TitledSvgIcon = ComponentType<
  SVGProps<SVGSVGElement> & { title?: string }
>;
const ExternalLinkIcon = ExternalLink as TitledSvgIcon;
const Minimize2Icon = Minimize2 as TitledSvgIcon;
const Maximize2Icon = Maximize2 as TitledSvgIcon;
const GripVerticalIcon = GripVertical as TitledSvgIcon;

interface ViewportShellProps {
  id: string;
  type: ViewportType;
  state?: Record<string, unknown>;
  /**
   * Which surface this shell belongs to. Decides which viewport types it can
   * offer and switch between. Defaults to the workspace, so every existing
   * caller is unchanged.
   */
  scope?: ViewportScope;
  /**
   * Controlled type switching for a standalone shell. The store's
   * `setViewportType` mutates the workspace layout tree, so for a shell whose
   * `id` is not a node in that tree (the /admin pane) it is a silent no-op —
   * and `type` is a prop here, so even an accepted write could not re-render
   * this shell. A standalone caller must own the type and pass this handler;
   * layout-managed shells omit it and keep the store path.
   */
  onTypeChange?: (type: ViewportType) => void;
}

const DEFAULT_AVAILABLE_TYPES: ViewportType[] = [
  "chat",
  "map",
  "explorer",
  "properties",
  "artifacts",
  "timeline",
  "plan",
  "alerts",
  "data-sources",
  "mlflow",
];

const STUB_TYPES = new Set(["code-sandbox", "settings", "iframe"]);

//: Stable empty fallback — a fresh array per call would break the
//: useSyncExternalStore reference check below.
const EMPTY_TYPES: ViewportType[] = [];

/**
 * The viewport types this shell may offer.
 *
 * `scope` selects which surface's registry to read. The workspace shell asks
 * for `"workspace"`; the platform-admin pane asks for `"platform"`. Each gets
 * only its own, which is why the admin pane needs no denylist to keep chat out
 * — chat is workspace-scoped and simply is not in that registry.
 *
 * The `DEFAULT_AVAILABLE_TYPES` fallback is workspace-only on purpose. It exists
 * for the case where no registry is mounted at all, and defaulting a
 * *platform* surface to a hardcoded list would put workspace viewports into the
 * admin pane the moment the registry failed to load — the exact leak the scope
 * split exists to prevent. A platform scope with no registry offers nothing.
 */
function useAvailableViewportTypes(
  scope: ViewportScope = "workspace",
): ViewportType[] {
  const registry = useContext(PluginRegistryContext);
  const fallback = scope === "workspace" ? DEFAULT_AVAILABLE_TYPES : EMPTY_TYPES;
  const cachedRef = useRef<ViewportType[]>(fallback);

  const subscribe = useCallback(
    (cb: () => void) => registry?.subscribe(cb) ?? (() => {}),
    [registry],
  );

  const getSnapshot = useCallback(() => {
    if (!registry) return fallback;

    const viewports = registry.getViewportTypes(scope);
    if (viewports.size === 0) return fallback;

    const types: ViewportType[] = [];
    for (const [vType] of viewports) {
      if (!STUB_TYPES.has(vType)) {
        types.push(vType as ViewportType);
      }
    }

    const result = types.length > 0 ? types : fallback;

    if (
      cachedRef.current.length === result.length &&
      cachedRef.current.every((t, i) => t === result[i])
    ) {
      return cachedRef.current;
    }

    cachedRef.current = result;
    return result;
  }, [registry, scope, fallback]);

  // Server snapshot must match the scope too, or SSR renders the workspace's
  // viewport list into the admin pane and hydration then removes it.
  return useSyncExternalStore(subscribe, getSnapshot, () => fallback);
}

function useViewportLabel(type: ViewportType): string {
  const registry = useContext(PluginRegistryContext);
  return useMemo(() => {
    if (VIEWPORT_LABELS[type]) return VIEWPORT_LABELS[type];
    if (registry) {
      const contribution = registry.getViewportTypes().get(type);
      if (contribution) return contribution.label;
    }
    return type;
  }, [registry, type]);
}

export function ViewportShell({
  id,
  type,
  state,
  scope = "workspace",
  onTypeChange,
}: ViewportShellProps) {
  const AVAILABLE_TYPES = useAvailableViewportTypes(scope);
  const viewportLabel = useViewportLabel(type);
  const registry = useContext(PluginRegistryContext);
  const setViewportType = useViewportStore((s) => s.setViewportType);
  const splitViewport = useViewportStore((s) => s.splitViewport);
  const closeViewport = useViewportStore((s) => s.closeViewport);
  const setActiveViewport = useViewportStore((s) => s.setActiveViewport);
  const layout = useViewportStore((s) => s.layout);
  const maximizedViewportId = useViewportStore((s) => s.maximizedViewportId);
  const maximizeViewport = useViewportStore((s) => s.maximizeViewport);
  const unmaximizeViewport = useViewportStore((s) => s.unmaximizeViewport);
  const popOutViewport = useViewportStore((s) => s.popOutViewport);
  const isMaximized = maximizedViewportId === id;
  const canClose = layout.type === "split";
  const { onPointerDown: onMergeDrag, canMerge } = useMergeGripDrag(id);

  return (
    <div className="h-full w-full p-[var(--density-viewport-padding)]" data-viewport-id={id} data-viewport-type={type} onClick={() => setActiveViewport(id)} onFocusCapture={() => setActiveViewport(id)}>
    <div
      className="group flex flex-col h-full w-full overflow-hidden rounded-[var(--density-viewport-radius)] border border-viewport-border bg-viewport-surface"
    >
      <div className="group/header flex items-center h-[30px] shrink-0 px-[10px] gap-[6px] bg-viewport-header border-b border-viewport-header-border shadow-[0_1px_3px_rgba(0,0,0,0.08)]">
        <DropdownMenu>
          <DropdownMenuTrigger className="flex items-center gap-[4px] rounded-[3px] px-[8px] h-[22px] outline-none">
            <span className="text-[11px] font-medium text-foreground">
              {viewportLabel}
            </span>
            <ChevronDown className="h-[9px] w-[9px] text-foreground" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-40">
            {AVAILABLE_TYPES.map((vt) => (
              <DropdownMenuItem
                key={vt}
                className={`text-[11px] ${vt === type ? "text-primary-text font-medium" : ""}`}
                onClick={() =>
                  onTypeChange ? onTypeChange(vt) : setViewportType(id, vt)
                }
              >
                {VIEWPORT_LABELS[vt] || registry?.getViewportTypes().get(vt)?.label || vt}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>

        <div className="flex-1" />

        <div className="flex items-center gap-1 opacity-0 group-hover/header:opacity-100 group-focus-within/header:opacity-100 transition-opacity duration-150">
          <ExternalLinkIcon
            className="h-[12px] w-[12px] text-content-tertiary hover:text-content-secondary cursor-pointer"
            onClick={(e) => {
              e.stopPropagation();
              popOutViewport(type, state);
            }}
            title="Pop out"
          />
          {isMaximized ? (
            <Minimize2Icon
              className="h-[12px] w-[12px] text-content-tertiary hover:text-content-secondary cursor-pointer"
              onClick={(e) => {
                e.stopPropagation();
                unmaximizeViewport();
              }}
              title="Restore"
            />
          ) : (
            <Maximize2Icon
              className="h-[12px] w-[12px] text-content-tertiary hover:text-content-secondary cursor-pointer"
              onClick={(e) => {
                e.stopPropagation();
                maximizeViewport(id);
              }}
              title="Maximize"
            />
          )}
          <Columns2
            className="h-[12px] w-[12px] text-content-tertiary hover:text-content-secondary cursor-pointer"
            data-action="split-horizontal"
            onClick={(e) => {
              e.stopPropagation();
              splitViewport(id, "horizontal");
            }}
          />
          <Rows2
            className="h-[12px] w-[12px] text-content-tertiary hover:text-content-secondary cursor-pointer"
            data-action="split-vertical"
            onClick={(e) => {
              e.stopPropagation();
              splitViewport(id, "vertical");
            }}
          />
          {canClose && (
            <X
              className="h-[12px] w-[12px] text-content-tertiary hover:text-destructive-text cursor-pointer"
              data-action="close-viewport"
              onClick={(e) => {
                e.stopPropagation();
                closeViewport(id);
              }}
            />
          )}
          {canMerge && (
            <GripVerticalIcon
              className="h-[12px] w-[12px] text-content-tertiary hover:text-primary-text cursor-grab active:cursor-grabbing"
              title="Drag to merge with another viewport"
              onPointerDown={onMergeDrag}
            />
          )}
        </div>
      </div>

      <div className="flex-1 overflow-hidden">
        <Suspense
          fallback={
            <div className="h-full flex items-center justify-center">
              <div className="animate-spin rounded-full h-4 w-4 border border-t-transparent border-primary" />
            </div>
          }
        >
          <ViewportContent type={type} id={id} state={state} scope={scope} />
        </Suspense>
      </div>
    </div>
    </div>
  );
}
