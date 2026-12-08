"use client";

import { useCapabilityList, type CapabilityItem } from "./use-capabilities";
import {
  EntityList,
  EntityListBadge,
} from "@/components/ui/entity-list";
import { timeAgo } from "@/lib/utils/format";

const KIND_VARIANTS: Record<string, "default" | "accent" | "muted"> = {
  tabular: "default",
  tensor: "accent",
  text: "muted",
  bytes: "muted",
};

function HealthDot({ healthy }: { healthy: boolean | null }) {
  if (healthy === true) {
    return (
      <span className="relative flex h-2 w-2 flex-shrink-0">
        <span className="h-2 w-2 rounded-full bg-emerald-400" />
      </span>
    );
  }
  if (healthy === false) {
    return (
      <span className="relative flex h-2 w-2 flex-shrink-0">
        <span className="h-2 w-2 rounded-full bg-red-400" />
      </span>
    );
  }
  return (
    <span className="relative flex h-2 w-2 flex-shrink-0">
      <span className="h-2 w-2 rounded-full bg-content-tertiary/30" />
    </span>
  );
}

function metricsChips(metrics: Record<string, number>): string {
  return Object.entries(metrics)
    .slice(0, 3)
    .map(([k, v]) => `${k}: ${v.toFixed(3)}`)
    .join("  ");
}

interface CapabilityListProps {
  onSelect: (name: string) => void;
}

export function CapabilityList({ onSelect }: CapabilityListProps) {
  const { data: capabilities, isLoading, error } = useCapabilityList();

  return (
    <EntityList<CapabilityItem>
      items={capabilities || []}
      isLoading={isLoading}
      error={error as Error | null}
      getKey={(c) => c.id}
      getTitle={(c) => c.name}
      getSearchableText={(c) => `${c.name} ${c.description} ${c.kind}`}
      onSelect={(c) => onSelect(c.name)}
      searchPlaceholder="Search capabilities..."
      emptyMessage="No capabilities registered"
      loadingMessage="Loading capabilities..."
      renderStatus={(c) => <HealthDot healthy={c.healthy} />}
      renderBadges={(c) => (
        <>
          <EntityListBadge
            label={c.kind}
            variant={KIND_VARIANTS[c.kind] ?? "default"}
          />
          {c.healthy === true && (
            <EntityListBadge label="Healthy" variant="success" />
          )}
          {c.healthy === false && (
            <EntityListBadge label="Down" variant="danger" />
          )}
          {c.healthy === null && (
            <EntityListBadge label="Unknown" variant="muted" />
          )}
        </>
      )}
      renderMeta={(c) => (
        <>
          <span className="truncate max-w-[200px]">{c.description}</span>
          {c.eval_metrics && (
            <span className="font-mono">{metricsChips(c.eval_metrics)}</span>
          )}
          {c.updated_at && (
            <span className="ml-auto">{timeAgo(c.updated_at)}</span>
          )}
        </>
      )}
    />
  );
}
