"use client";

import { useMemo, useState } from "react";
import {
  SEARCH_MIN_CHARS,
  useSearchDatasets,
  useWorkspaceObjects,
} from "@/hooks/use-workspace-objects";
import { useDebouncedValue } from "@/hooks/use-debounced-value";
import {
  getColumns,
  isQueryable,
  isSpatial,
  isStreaming,
  isTabular,
  isTemporal,
} from "@fangorn/core";
import type { WorkspaceObject } from "@fangorn/core";
import {
  EntityList,
  EntityListBadge,
} from "@/components/ui/entity-list";
import { Filter } from "lucide-react";

interface DataObjectListProps {
  openObject: (objectId: string) => void;
}

/** Typing pause before a search round-trip. */
const SEARCH_DEBOUNCE_MS = 250;

/**
 * Trailing `_YYYYMMDD_HHMMSS` version stamp baked into a dataset's name at
 * ingestion time (e.g. `boston_earthquakes_20260818_021533`). Stripping it
 * yields the base name that near-duplicate versions share.
 */
const VERSION_SUFFIX = /_\d{8}_\d{6}$/;

function baseNameOf(obj: WorkspaceObject): string {
  const name = obj.title || obj.source || obj.id;
  return name.replace(VERSION_SUFFIX, "");
}

export function DataObjectList({ openObject }: DataObjectListProps) {
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebouncedValue(search, SEARCH_DEBOUNCE_MS);

  // Browse: newest page, plus more on scroll. Search: server-side, so a match
  // is found across the whole workspace and not just the loaded pages.
  const browse = useWorkspaceObjects();
  const searching = debouncedSearch.trim().length >= SEARCH_MIN_CHARS;
  const results = useSearchDatasets(debouncedSearch, searching);

  const items = useMemo(
    () => (searching ? (results.data ?? []) : browse.items),
    [searching, results.data, browse.items],
  );

  // While the debounce is still pending, keep showing the previous rows
  // rather than flashing "no matches".
  const isLoading = searching ? results.isLoading : browse.isLoading;

  // Collapse timestamped near-duplicates (`name_YYYYMMDD_HHMMSS`) to the newest
  // per base name so a workspace with many re-runs of the same dataset reads
  // cleanly. Display-only and reversible via the toolbar toggle. Search results
  // are left ungrouped — they are relevance-ranked across the whole workspace,
  // where collapsing by name would mislead. Only loaded pages are visible to
  // this client-side grouping (browse pages in at 50/scroll).
  const [showAllVersions, setShowAllVersions] = useState(false);
  const { visibleItems, versionCounts, supersededCount } = useMemo(() => {
    if (searching) {
      return {
        visibleItems: items,
        versionCounts: {} as Record<string, number>,
        supersededCount: 0,
      };
    }
    const counts = new Map<string, number>();
    for (const obj of items) {
      const base = baseNameOf(obj);
      counts.set(base, (counts.get(base) ?? 0) + 1);
    }
    let superseded = 0;
    for (const count of counts.values()) superseded += count - 1;

    if (showAllVersions) {
      return {
        visibleItems: items,
        versionCounts: {} as Record<string, number>,
        supersededCount: superseded,
      };
    }

    // Items arrive newest-first (created_at DESC), so the first occurrence of a
    // base name is the most recent version — keep it as the group's row.
    const seen = new Set<string>();
    const kept: WorkspaceObject[] = [];
    const versionCounts: Record<string, number> = {};
    for (const obj of items) {
      const base = baseNameOf(obj);
      if (seen.has(base)) continue;
      seen.add(base);
      kept.push(obj);
      const count = counts.get(base) ?? 1;
      if (count > 1) versionCounts[obj.id] = count;
    }
    return { visibleItems: kept, versionCounts, supersededCount: superseded };
  }, [items, searching, showAllVersions]);

  return (
    <EntityList<WorkspaceObject>
      items={visibleItems}
      isLoading={isLoading}
      error={(searching ? results.error : browse.error) as Error | null}
      getKey={(obj) => obj.id}
      getTitle={(obj) => obj.title || obj.source || obj.id}
      onSelect={(obj) => openObject(obj.id)}
      searchValue={search}
      onSearchChange={setSearch}
      toolbarActions={
        !searching && supersededCount > 0
          ? [
              {
                label: showAllVersions ? "Group versions" : "Show all versions",
                icon: Filter,
                onClick: () => setShowAllVersions((prev) => !prev),
              },
            ]
          : undefined
      }
      hasMore={!searching && browse.hasNextPage}
      onLoadMore={browse.fetchNextPage}
      isLoadingMore={searching ? results.isFetching : browse.isFetchingNextPage}
      searchPlaceholder="Search workspace objects..."
      emptyMessage="No objects in this workspace"
      emptySearchMessage="No objects match your search"
      loadingMessage="Loading..."
      truncateTitle
      renderBadges={(obj) => (
        <>
          {versionCounts[obj.id] > 1 && (
            <EntityListBadge
              label={`${versionCounts[obj.id]} versions`}
              variant="default"
            />
          )}
          {isSpatial(obj) && <EntityListBadge label="Spatial" variant="accent" />}
          {isTemporal(obj) && <EntityListBadge label="Temporal" variant="default" />}
          {isTabular(obj) && <EntityListBadge label="Tabular" variant="default" />}
          {isStreaming(obj) && <EntityListBadge label="Streaming" variant="warning" />}
          {obj.status === "failed" && <EntityListBadge label="Failed" variant="danger" />}
        </>
      )}
      renderMeta={(obj) => (
        <>
          {obj.description && (
            <span className="truncate flex-1 min-w-0">{obj.description}</span>
          )}
          {obj.current_count > 0 && isQueryable(obj) && (
            <span className="shrink-0">{obj.current_count.toLocaleString()} rows</span>
          )}
          {(getColumns(obj)?.length ?? 0) > 0 && (
            <span className="shrink-0">{getColumns(obj)?.length} cols</span>
          )}
        </>
      )}
    />
  );
}
