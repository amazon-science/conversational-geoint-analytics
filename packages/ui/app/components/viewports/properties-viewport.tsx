"use client";

import { useMemo } from "react";
import { Info, Globe, Table2, Loader2 } from "lucide-react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { useSelectionStore, focusedDatasetId as getFocusedDatasetId } from "@/lib/store/selection-slice";
import { useObjectData, useWorkspaceObject } from "@/hooks/use-workspace-objects";
import type { GeoJSONFeatureCollection, Dimensions } from "@fangorn/core";
import { parseNamespacedKey, resolveFeatureId } from "@/lib/map/feature-identity";
import {
  isManaged,
  isProcessable,
  isQueryable,
  isSpatial,
  isStreaming,
  isTemporal,
} from "@fangorn/core";

function formatValue(val: unknown): string {
  if (val === null || val === undefined) return "—";
  if (typeof val === "object") {
    // Geometry objects: show type + abbreviated coords
    if ("type" in (val as Record<string, unknown>)) {
      const geo = val as Record<string, unknown>;
      return `${geo.type}`;
    }
    return JSON.stringify(val, null, 0);
  }
  return String(val);
}

function PropertyRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-start min-h-[26px] px-3 py-1 even:bg-muted/30">
      <span className="text-[10px] text-content-tertiary w-[130px] shrink-0 truncate pr-2">
        {label}
      </span>
      <span className="text-[11px] text-foreground break-all flex-1" title={value}>
        {value}
      </span>
    </div>
  );
}

function FeatureProperties({
  featureId,
  datasetId,
}: {
  featureId: string;
  datasetId: string;
}) {
  const { data: datasetData, isLoading } = useObjectData(datasetId);

  const feature = useMemo(() => {
    if (!datasetData?.data) return null;
    const fc = datasetData.data as GeoJSONFeatureCollection;
    if (fc.type !== "FeatureCollection") return null;
    return fc.features.find((f) => resolveFeatureId(f) === featureId);
  }, [datasetData, featureId]);

  if (isLoading) {
    return (
      <div className="flex h-20 items-center justify-center">
        <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
      </div>
    );
  }

  if (!feature) {
    return (
      <div className="p-2 text-[10px] text-content-tertiary">
        Feature not found.
      </div>
    );
  }

  const props = feature.properties ?? {};
  const entries = Object.entries(props);
  const geoType = feature.geometry
    ? (feature.geometry as Record<string, unknown>).type
    : null;

  return (
    <>
      {geoType && (
        <div className="flex items-center gap-1.5 px-3 py-1.5 bg-secondary/50">
          <Globe className="h-[10px] w-[10px] text-primary-text" />
          <span className="text-[10px] font-medium text-content-secondary">
            {String(geoType)}
          </span>
        </div>
      )}
      {entries.map(([key, val]) => (
        <PropertyRow key={key} label={key} value={formatValue(val)} />
      ))}
      {entries.length === 0 && (
        <div className="p-2 text-[10px] text-content-tertiary">
          No properties on this feature.
        </div>
      )}
    </>
  );
}

function DimensionSection({ dimensions }: { dimensions: Dimensions | null }) {
  if (!dimensions) return null;
  const s = dimensions.spatial;
  const t = dimensions.temporal;
  if (!s && !t) return null;

  return (
    <>
      <div className="flex items-center gap-1 px-2 py-1 mt-1 bg-secondary/50">
        <span className="text-[10px] font-medium text-content-secondary">
          Dimensions
        </span>
      </div>
      {s && (
        <>
          {s.crs && <PropertyRow label="CRS" value={s.crs} />}
          {s.geometry_column && (
            <PropertyRow label="Geometry" value={s.geometry_column} />
          )}
          {s.extent && (
            <PropertyRow label="Extent" value={s.extent.join(", ")} />
          )}
        </>
      )}
      {t && (
        <>
          {t.timestamp_column && (
            <PropertyRow label="Time field" value={t.timestamp_column} />
          )}
          {t.time_range && (
            <PropertyRow
              label="Time range"
              value={`${t.time_range[0]} - ${t.time_range[1]}`}
            />
          )}
          {t.timezone && (
            <PropertyRow label="Timezone" value={t.timezone} />
          )}
        </>
      )}
    </>
  );
}

function DatasetProperties({ datasetId }: { datasetId: string }) {
  const { data: dataset, isLoading } = useWorkspaceObject(datasetId);

  if (isLoading) {
    return (
      <div className="flex h-20 items-center justify-center">
        <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
      </div>
    );
  }

  if (!dataset) return null;

  return (
    <>
      <div className="flex items-center gap-1.5 px-3 py-1.5 bg-secondary/50">
        {isSpatial(dataset) ? (
          <Globe className="h-[10px] w-[10px] text-primary-text" />
        ) : (
          <Table2 className="h-[10px] w-[10px] text-info-text" />
        )}
        <span className="text-[10px] font-medium text-content-secondary">
          {dataset.structure ?? (dataset as { type?: string }).type} Object
        </span>
      </div>
      <PropertyRow label="ID" value={dataset.id} />
      {dataset.title && <PropertyRow label="Title" value={dataset.title} />}
      {dataset.description && (
        <PropertyRow label="Description" value={dataset.description} />
      )}
      <PropertyRow label="Status" value={dataset.status} />
      <PropertyRow label="Rows" value={String(dataset.current_count)} />
      {dataset.source && <PropertyRow label="Source" value={dataset.source} />}

      {/* Capabilities — derived, grouped by axis: semantic pills (accent),
          then lifecycle chrome (warning/info) styled distinctly so
          "Streaming" never reads as a kind of data. Structure facts
          (queryable/processable) are the object's identity, shown in the
          header line, not repeated as pills. */}
      <div className="flex items-center gap-1 px-2 py-1 mt-1 bg-secondary/50">
        <span className="text-[10px] font-medium text-content-secondary">
          Capabilities
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-1 px-2 py-1">
        {[
          isSpatial(dataset) && "Spatial",
          isTemporal(dataset) && "Temporal",
        ].filter(Boolean).map((cap) => (
          <span
            key={cap as string}
            className="text-[9px] px-1.5 py-0.5 rounded bg-accent/10 text-primary-text"
          >
            {cap}
          </span>
        ))}
        {isStreaming(dataset) && (
          <span className="inline-flex items-center gap-1 text-[9px] px-1.5 py-0.5 rounded bg-warning/10 text-warning-text">
            <span className="w-1 h-1 rounded-full bg-warning animate-pulse" />
            Live
          </span>
        )}
        {isManaged(dataset) && (
          <span className="text-[9px] px-1.5 py-0.5 rounded bg-info/10 text-info-text">
            Iceberg
          </span>
        )}
        {!isSpatial(dataset) && !isTemporal(dataset) && !isStreaming(dataset) && !isManaged(dataset) && (
          <span className="text-[9px] text-content-tertiary">
            {isQueryable(dataset)
              ? "Tabular data"
              : isProcessable(dataset)
                ? "Binary content"
                : "—"}
          </span>
        )}
      </div>

      <DimensionSection dimensions={dataset.dimensions as Dimensions | null} />

      {dataset.annotations && dataset.annotations.length > 0 && (
        <>
          <div className="flex items-center gap-1 px-2 py-1 mt-1 bg-secondary/50">
            <span className="text-[10px] font-medium text-content-secondary">
              Annotations
            </span>
          </div>
          {dataset.annotations.map((a: { key: string; value?: string; namespace?: string }, i: number) => (
            <PropertyRow
              key={`${a.key}-${i}`}
              label={a.namespace ? `${a.namespace}:${a.key}` : a.key}
              value={a.value ?? ""}
            />
          ))}
        </>
      )}
    </>
  );
}

export function PropertiesViewport(_props: ViewportProps) {
  const selectedFeatureIds = useSelectionStore((s) => s.selectedFeatureIds);
  const focusDatasetId = useSelectionStore((s) => getFocusedDatasetId(s));
  const selectedKey = selectedFeatureIds[0] ?? null;
  const parsed = selectedKey ? parseNamespacedKey(selectedKey) : null;
  const featureId = parsed?.featureId ?? selectedKey;
  const datasetId = parsed?.datasetId ?? focusDatasetId;

  const hasFeature = !!featureId && !!datasetId;
  const hasDataset = !!datasetId;

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <div className="flex items-center h-[30px] px-[10px] gap-[6px] border-b border-chrome-border dark:border-secondary shrink-0 bg-chrome dark:bg-background">
        <Info className="h-[11px] w-[11px] text-content-tertiary" />
        <span className="text-[11px] font-medium text-content-secondary">
          {hasFeature
            ? `Feature: ${featureId}`
            : hasDataset
              ? "Dataset"
              : "Properties"}
        </span>
      </div>

      <div className="flex-1 overflow-y-auto">
        {hasFeature ? (
          <FeatureProperties featureId={featureId} datasetId={datasetId!} />
        ) : hasDataset ? (
          <DatasetProperties datasetId={datasetId!} />
        ) : (
          <div className="flex flex-col h-full items-center justify-center text-[11px] text-content-tertiary">
            <Info className="h-5 w-5 mb-2 text-content-tertiary" />
            Select a feature or dataset to inspect.
          </div>
        )}
      </div>
    </div>
  );
}
