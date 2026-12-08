"use client";

import { useState, useMemo, useCallback } from "react";
import {
  ArrowUp,
  ArrowDown,
  ArrowUpDown,
  Loader2,
  AlertCircle,
  Globe,
  Table2,
  Search,
  X,
  Download,
  Trash2,
} from "lucide-react";
import cronstrue from "cronstrue";
import { DetailHeader } from "@/components/ui/detail-header";
import { useObjectData, useObjectSchema, useWorkspaceObject, useDeleteDataset } from "@/hooks/use-workspace-objects";
import { useDatasetLineage } from "@/hooks/use-dataset-lineage";
import { GraphContainer } from "@/components/viewports/graph/graph-container";
import { layoutGraph } from "@/components/viewports/graph/layout";
import { LineageDatasetNode, LineageInvocationNode } from "@/components/viewports/lineage/lineage-nodes";
import type { GraphEdge, GraphNode } from "@/components/viewports/graph/types";
import type { LineageNode } from "@fangorn/core";
import { useSelectionStore } from "@/lib/store/selection-slice";
import {
  isFeatureSelected,
  namespacedFeatureKey,
  resolveFeatureId,
} from "@/lib/map/feature-identity";
import {
  useViewportStore,
  findNode,
  resolveTargetMapId,
} from "@/lib/store/viewport-slice";
import { readMapState } from "@/lib/store/map-state";
import { hideDatasetFromTargetMap } from "@/lib/store/map-target";
import { showDatasetOnTargetMapOrCreate } from "@/lib/store/ui-action-handler";
import { useFangorn } from "@fangorn/react";
import type { GeoJSONFeatureCollection, DatasetDataResponse } from "@fangorn/core";
import {
  byteSize,
  getColumns,
  isManaged,
  isQueryable as isQueryableObj,
  isSpatial,
  isStreaming,
  rowCount,
  sizeIsBytes,
} from "@fangorn/core";
import { viewportsForObject } from "@/lib/viewports/object-viewports";
import { openDocumentInArtifacts } from "@/lib/viewports/open-document";
import { useBlockSource, type BlockTarget } from "@/hooks/use-block-source";
import { formatBytes } from "@/lib/utils/format";

type SortDir = "asc" | "desc" | null;
type Tab = "rows" | "schema" | "metadata" | "lineage" | "export";

interface DataObjectDetailProps {
  viewportId: string;
  objectId: string;
  onBack: () => void;
  activeTab: Tab;
  onTabChange: (tab: Tab) => void;
}

function extractRows(data: DatasetDataResponse["data"]): Record<string, unknown>[] {
  if (!data) return [];
  if ("type" in data && (data as GeoJSONFeatureCollection).type === "FeatureCollection") {
    const fc = data as GeoJSONFeatureCollection;
    return fc.features.map((f, i) => ({
      __id: resolveFeatureId(f) ?? `feature-${i}`,
      ...f.properties,
      __geometry: f.geometry,
    }));
  }
  if (Array.isArray(data)) {
    return data.map((row, i) => ({ __id: (row as Record<string, unknown>).id ?? `row-${i}`, ...row }));
  }
  return [];
}

function formatValue(val: unknown): string {
  if (val === null || val === undefined) return "—";
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const CRON_RE = /^[0-9*\/,-]+\s+[0-9*\/,-]+\s+[0-9*\/,-]+\s+[0-9*\/,-]+\s+[0-9*\/,-]+$/;
const WKT_RE = /^(POINT|LINESTRING|POLYGON|MULTIPOINT|MULTILINESTRING|MULTIPOLYGON|GEOMETRYCOLLECTION)\s*\(/i;
const GEOJSON_TYPES = new Set(["Point", "LineString", "Polygon", "MultiPoint", "MultiLineString", "MultiPolygon", "GeometryCollection"]);

function decodeCron(expr: string): string {
  try {
    return cronstrue.toString(expr, { use24HourTimeFormat: true, verbose: true });
  } catch {
    return expr;
  }
}

type SemanticHint =
  | "uuid" | "cron" | "datetime" | "json" | "tags" | "url" | "email" | "boolean"
  | "entity_id" | "coordinate" | "measurement" | "duration" | "count" | "timezone"
  | "nodes" | "edges" | "provenance"
  | null;

function GeometryRenderer({ value }: { value: string | Record<string, unknown> }) {
  let geoType: string;
  let coordCount: number;
  let centroid: [number, number] | null = null;

  if (typeof value === "string") {
    // WKT
    const match = value.match(WKT_RE);
    geoType = match ? match[1] : "Geometry";
    const numbers = value.match(/-?\d+\.?\d*/g);
    coordCount = numbers ? Math.floor(numbers.length / 2) : 0;
    if (numbers && numbers.length >= 2) {
      centroid = [parseFloat(numbers[0]), parseFloat(numbers[1])];
    }
  } else {
    // GeoJSON object
    geoType = (value.type as string) || "Geometry";
    const coords = value.coordinates as unknown;
    if (geoType === "Point" && Array.isArray(coords)) {
      coordCount = 1;
      centroid = [coords[0] as number, coords[1] as number];
    } else if (Array.isArray(coords)) {
      const flat = geoType === "Polygon" ? (coords as number[][][])[0] : coords as number[][];
      coordCount = Array.isArray(flat) ? flat.length : 0;
      if (coordCount > 0 && Array.isArray(flat[0])) {
        const lons = flat.map((c: number[]) => c[0]);
        const lats = flat.map((c: number[]) => c[1]);
        centroid = [
          (Math.min(...lons) + Math.max(...lons)) / 2,
          (Math.min(...lats) + Math.max(...lats)) / 2,
        ];
      }
    } else {
      coordCount = 0;
    }
  }

  const typeIcons: Record<string, string> = {
    Point: "o",
    LineString: "~",
    Polygon: "#",
    MultiPoint: "oo",
    MultiLineString: "~~",
    MultiPolygon: "##",
  };

  return (
    <span className="inline-flex items-center gap-1.5" title={typeof value === "string" ? value : JSON.stringify(value)}>
      <span className="text-[9px] font-mono text-primary-text bg-primary/10 px-1 py-0.5 rounded">
        {typeIcons[geoType] || "?"} {geoType}
      </span>
      {coordCount > 1 && (
        <span className="text-[9px] text-content-tertiary">{coordCount} pts</span>
      )}
      {centroid && (
        <span className="text-[9px] font-mono text-content-secondary">
          {centroid[1].toFixed(4)}, {centroid[0].toFixed(4)}
        </span>
      )}
    </span>
  );
}

function formatDuration(minutes: number): string {
  if (minutes < 60) return `${Math.round(minutes)}m`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)}h ${Math.round(minutes % 60)}m`;
  const days = Math.floor(minutes / 1440);
  const hrs = Math.floor((minutes % 1440) / 60);
  return `${days}d ${hrs}h`;
}

function formatCoordinate(val: number, isLat?: boolean): string {
  const dir = isLat ? (val >= 0 ? "N" : "S") : (val >= 0 ? "E" : "W");
  return `${Math.abs(val).toFixed(4)}${dir}`;
}

function NodesRenderer({ nodes }: { nodes: unknown[] }) {
  return (
    <div className="space-y-1">
      {nodes.map((node, i) => {
        const n = node as Record<string, unknown>;
        return (
          <div key={n.id as string ?? i} className="flex items-start gap-1.5 px-2 py-1 rounded bg-muted/30">
            <span className="text-[9px] font-mono text-primary-text shrink-0 mt-0.5">{n.id as string ?? `#${i}`}</span>
            <div className="min-w-0 flex-1">
              <div className="text-[10px] font-medium text-content-primary truncate">{n.label as string ?? "Node"}</div>
              {!!n.description && <div className="text-[9px] text-content-tertiary truncate">{n.description as string}</div>}
              {!!n.tool && <span className="text-[8px] font-mono text-info-text">{n.tool as string}</span>}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function EdgesRenderer({ edges }: { edges: unknown[] }) {
  return (
    <div className="space-y-0.5">
      {edges.map((edge, i) => {
        const e = edge as Record<string, unknown>;
        return (
          <div key={i} className="flex items-center gap-1 text-[9px] px-2 py-0.5">
            <span className="font-mono text-content-primary">{e.from_node as string}</span>
            <span className="text-content-tertiary">-&gt;</span>
            <span className="font-mono text-content-primary">{e.to_node as string}</span>
            {!!e.input_param && <span className="text-content-tertiary ml-1">({e.input_param as string})</span>}
          </div>
        );
      })}
    </div>
  );
}

function ProvenanceRenderer({ prov }: { prov: Record<string, unknown> }) {
  return (
    <div className="space-y-0.5 text-[9px]">
      {!!prov.source && <div><span className="text-content-tertiary">Source:</span> <span className="font-mono">{prov.source as string}</span></div>}
      {!!prov.execution_id && <div><span className="text-content-tertiary">Execution:</span> <code className="font-mono text-content-secondary">{(prov.execution_id as string).slice(0, 12)}...</code></div>}
      {!!prov.created_at && <div><span className="text-content-tertiary">Created:</span> {new Date(prov.created_at as string).toLocaleString()}</div>}
      {!!prov.parent_ids && Array.isArray(prov.parent_ids) && (prov.parent_ids as string[]).length > 0 && (
        <div><span className="text-content-tertiary">Parents:</span> {(prov.parent_ids as string[]).length}</div>
      )}
    </div>
  );
}

function RichValue({ value, hint }: { value: unknown; hint?: SemanticHint }) {
  if (value === null || value === undefined) {
    return <span className="text-content-tertiary">-</span>;
  }

  const str = typeof value === "string" ? value : "";

  // Must check before null-ish string check since objects have str === ""
  if (hint === "nodes" || hint === "edges" || hint === "provenance") {
    let parsed: unknown = value;
    if (typeof value === "string") { try { parsed = JSON.parse(str); } catch { parsed = null; } }
    if (parsed && hint === "nodes" && Array.isArray(parsed)) return <NodesRenderer nodes={parsed} />;
    if (parsed && hint === "edges" && Array.isArray(parsed)) return <EdgesRenderer edges={parsed} />;
    if (parsed && hint === "provenance" && typeof parsed === "object" && !Array.isArray(parsed)) return <ProvenanceRenderer prov={parsed as Record<string, unknown>} />;
  }

  if (typeof value === "string" && (str === "" || str === "null" || str === "undefined")) {
    return <span className="text-content-tertiary">-</span>;
  }

  if (hint === "coordinate" && (typeof value === "number" || !isNaN(Number(str)))) {
    const num = typeof value === "number" ? value : Number(str);
    return <span className="font-mono text-[10px]">{formatCoordinate(num)}</span>;
  }

  if (hint === "duration" && (typeof value === "number" || !isNaN(Number(str)))) {
    const num = typeof value === "number" ? value : Number(str);
    return <span>{formatDuration(num)}</span>;
  }

  if (hint === "count" && (typeof value === "number" || !isNaN(Number(str)))) {
    const num = typeof value === "number" ? value : Number(str);
    return <span className="font-mono text-[10px]">{num.toLocaleString()}</span>;
  }

  if (hint === "measurement" && (typeof value === "number" || !isNaN(Number(str)))) {
    const num = typeof value === "number" ? value : Number(str);
    return <span className="font-mono text-[10px]">{Number.isInteger(num) ? num.toLocaleString() : num.toFixed(2)}</span>;
  }

  if (hint === "entity_id") {
    return (
      <span className="inline-flex items-center gap-1">
        <span className="w-1.5 h-1.5 rounded-full bg-info shrink-0" />
        <code className="text-[10px] font-mono text-content-primary">{str || String(value)}</code>
      </span>
    );
  }

  if (hint === "timezone") {
    return <span className="font-mono text-[10px]">{str}</span>;
  }

  // Hint-based rendering (from system:column:<name>:semantic annotations)
  if (hint === "boolean" || (hint === null && typeof value === "boolean")) {
    const boolVal = typeof value === "boolean" ? value : str === "true";
    return (
      <span className={`text-[9px] px-1.5 py-0.5 rounded-full font-medium ${boolVal ? "bg-success/15 text-success-text" : "bg-muted text-content-tertiary"}`}>
        {boolVal ? "true" : "false"}
      </span>
    );
  }
  if (hint === "cron" && str) {
    return (
      <span className="flex items-center gap-1.5" title={str}>
        <span className="text-[10px] text-content-primary">{decodeCron(str)}</span>
        <code className="text-[9px] font-mono text-content-tertiary">{str}</code>
      </span>
    );
  }
  if (hint === "datetime" && str) {
    const d = new Date(str);
    if (!isNaN(d.getTime())) {
      return (
        <span className="flex items-center gap-1.5">
          <span>{d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" })}</span>
          <span className="text-content-tertiary">{d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</span>
        </span>
      );
    }
  }
  if (hint === "uuid" && str) {
    return (
      <code className="text-[10px] font-mono text-content-secondary" title={str}>
        {str.slice(0, 8)}...{str.slice(-4)}
      </code>
    );
  }
  if (hint === "url" && str) {
    return (
      <a href={str} target="_blank" rel="noopener noreferrer" className="text-[10px] text-primary-text hover:underline underline truncate" title={str}>
        {str.replace(/^https?:\/\//, "").slice(0, 50)}
      </a>
    );
  }
  if (hint === "tags" || hint === "json") {
    let parsed: unknown = value;
    if (typeof value === "string") { try { parsed = JSON.parse(str); } catch { parsed = null; } }
    if (hint === "tags" && Array.isArray(parsed)) {
      return (
        <div className="flex flex-wrap gap-1">
          {(parsed as unknown[]).map((item, i) => (
            <span key={i} className="text-[9px] px-1.5 py-0.5 rounded bg-muted text-content-secondary">{String(item)}</span>
          ))}
        </div>
      );
    }
    if (parsed && typeof parsed === "object") {
      const json = JSON.stringify(parsed, null, 2);
      const lines = json.split("\n");
      if (lines.length <= 3) return <code className="text-[10px] font-mono text-content-secondary break-all">{json}</code>;
      return <CollapsibleJSON json={json} previewLines={2} />;
    }
  }

  // Fall through to auto-detection if hint didn't match or wasn't provided

  if (typeof value === "boolean") {
    return (
      <span className={`text-[9px] px-1.5 py-0.5 rounded-full font-medium ${value ? "bg-success/15 text-success-text" : "bg-muted text-content-tertiary"}`}>
        {value ? "true" : "false"}
      </span>
    );
  }


  if (typeof value === "string" && CRON_RE.test(str)) {
    return (
      <span className="flex items-center gap-1.5" title={str}>
        <span className="text-[10px] text-content-primary">{decodeCron(str)}</span>
        <code className="text-[9px] font-mono text-content-tertiary">{str}</code>
      </span>
    );
  }

  if (typeof value === "string" && ISO_DATE_RE.test(str)) {
    const d = new Date(str);
    if (!isNaN(d.getTime())) {
      return (
        <span className="flex items-center gap-1.5">
          <span>{d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" })}</span>
          <span className="text-content-tertiary">{d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</span>
        </span>
      );
    }
  }

  if (typeof value === "string" && UUID_RE.test(str)) {
    return (
      <code className="text-[10px] font-mono text-content-secondary" title={str}>
        {str.slice(0, 8)}...{str.slice(-4)}
      </code>
    );
  }

  if (typeof value === "string" && str.startsWith("[")) {
    let arr: unknown[] | null = null;
    try { arr = JSON.parse(str); } catch { /* fall through */ }
    if (Array.isArray(arr) && arr.length <= 10) {
      return (
        <div className="flex flex-wrap gap-1">
          {arr.map((item, i) => (
            <span key={i} className="text-[9px] px-1.5 py-0.5 rounded bg-muted text-content-secondary">
              {String(item)}
            </span>
          ))}
        </div>
      );
    }
  }

  if (typeof value === "string" && WKT_RE.test(str)) {
    return <GeometryRenderer value={str} />;
  }

  if (typeof value === "object" && value !== null && !Array.isArray(value) && GEOJSON_TYPES.has((value as Record<string, unknown>).type as string)) {
    return <GeometryRenderer value={value as Record<string, unknown>} />;
  }

  if (Array.isArray(value)) {
    if (value.length > 0 && typeof value[0] === "object" && value[0] !== null) {
      const sample = value[0] as Record<string, unknown>;
      if ("id" in sample && ("label" in sample || "node_type" in sample)) {
        return <NodesRenderer nodes={value} />;
      }
      if ("from_node" in sample && "to_node" in sample) {
        return <EdgesRenderer edges={value} />;
      }
    }
    if (value.length <= 20 && value.every((item) => typeof item !== "object")) {
      return (
        <div className="flex flex-wrap gap-1">
          {value.map((item, i) => (
            <span key={i} className="text-[9px] px-1.5 py-0.5 rounded bg-muted text-content-secondary">
              {String(item)}
            </span>
          ))}
        </div>
      );
    }
    const json = JSON.stringify(value, null, 2);
    return <CollapsibleJSON json={json} previewLines={3} />;
  }

  if (typeof value === "object" && value !== null) {
    const obj = value as Record<string, unknown>;
    if ("source" in obj && ("execution_id" in obj || "created_at" in obj)) {
      return <ProvenanceRenderer prov={obj} />;
    }
    const json = JSON.stringify(value, null, 2);
    const lines = json.split("\n");
    if (lines.length <= 3) {
      return <code className="text-[10px] font-mono text-content-secondary break-all">{json}</code>;
    }
    return <CollapsibleJSON json={json} previewLines={2} />;
  }

  if (typeof value === "string" && (str.startsWith("{") || str.startsWith("["))) {
    let parsed: unknown = null;
    try { parsed = JSON.parse(str); } catch { /* fall through */ }
    if (parsed && typeof parsed === "object") {
      return <RichValue value={parsed} hint={hint} />;
    }
  }

  if (typeof value === "number") {
    return <span className="font-mono text-[11px]">{value.toLocaleString()}</span>;
  }

  if (typeof value === "string" && str.length > 200) {
    return (
      <span className="break-all" title={str}>
        {str.slice(0, 200)}...
      </span>
    );
  }

  return <span className="break-all">{String(value)}</span>;
}

function CollapsibleJSON({ json, previewLines }: { json: string; previewLines: number }) {
  const [expanded, setExpanded] = useState(false);
  const lines = json.split("\n");
  const preview = lines.slice(0, previewLines).join("\n") + "\n...";

  return (
    <div>
      <pre className="text-[9px] font-mono text-content-secondary whitespace-pre-wrap break-all leading-relaxed">
        {expanded ? json : preview}
      </pre>
      <button
        onClick={() => setExpanded(!expanded)}
        className="text-[8px] text-primary-text hover:underline mt-0.5"
      >
        {expanded ? "Collapse" : `Show all (${lines.length} lines)`}
      </button>
    </div>
  );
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

function RowsTab({ objectId, viewportId }: { objectId: string; viewportId: string }) {
  const { data: datasetData, isLoading, error } = useObjectData(objectId);
  const { data: schema } = useObjectSchema(objectId);
  const { data: obj } = useWorkspaceObject(objectId);
  const selectedFeatureIds = useSelectionStore((s) => s.selectedFeatureIds);
  const setSelection = useSelectionStore((s) => s.setSelection);
  const setHoveredFeature = useSelectionStore((s) => s.setHoveredFeature);
  // Only extracted text (or a query over it) gets the action: it must trace to a
  // PDF/image document, not merely have page and bbox columns.
  const { isExtractedText, documentId: sourceDocumentId, resolveRow } = useBlockSource(objectId);

  const [sortCol, setSortCol] = useState<string | null>(null);
  const [sortDir, setSortDir] = useState<SortDir>(null);
  const [search, setSearch] = useState("");
  const [filterCol, setFilterCol] = useState<string | null>(null);
  const [timeFrom, setTimeFrom] = useState("");
  const [timeTo, setTimeTo] = useState("");
  const [annotationFilter, setAnnotationFilter] = useState<string | null>(null);
  const [showFilters, setShowFilters] = useState(false);

  const spatialExtent = useSelectionStore((s) => s.spatialExtent);
  const spatialExtentVisible = useSelectionStore((s) => s.spatialExtentVisible);
  const setSpatialExtent = useSelectionStore((s) => s.setSpatialExtent);
  const setSpatialExtentVisible = useSelectionStore((s) => s.setSpatialExtentVisible);

  const timestampCol = obj?.dimensions?.temporal?.timestamp_column ?? null;
  const isSpatialObj = obj != null && isSpatial(obj);
  const geoCol = obj?.dimensions?.spatial?.geometry_column ?? null;
  const latCol = obj?.dimensions?.spatial?.latitude_column ?? null;
  const lonCol = obj?.dimensions?.spatial?.longitude_column ?? null;
  const datasetExtent = obj?.dimensions?.spatial?.extent ?? null;
  const annotations = obj?.annotations ?? [];
  const annotationKeys = useMemo(
    () => Array.from(new Set(annotations.map((a: { key: string }) => a.key))).sort(),
    [annotations],
  );

  const columnHints = useMemo(() => {
    const hints: Record<string, SemanticHint> = {};
    for (const a of annotations as { key: string; value?: string }[]) {
      const match = a.key.match(/^system:column:(.+):semantic$/);
      if (match && a.value) {
        hints[match[1]] = a.value as SemanticHint;
      }
    }
    return hints;
  }, [annotations]);

  const rows = useMemo(() => extractRows(datasetData?.data ?? []), [datasetData]);

  const columns = useMemo(() => {
    if (schema?.columns) {
      return schema.columns
        .filter((c) => c.name !== "geometry" && c.name !== "geom")
        .map((c) => c.name);
    }
    if (rows.length > 0) {
      return Object.keys(rows[0]).filter(
        (k) => k !== "__id" && k !== "__geometry" && k !== "geometry" && k !== "geom",
      );
    }
    return [];
  }, [schema, rows]);

  const filtered = useMemo(() => {
    let result = rows;

    // Text search
    if (search) {
      const lower = search.toLowerCase();
      result = result.filter((row) => {
        const searchCols = filterCol ? [filterCol] : columns;
        return searchCols.some((col) => {
          const val = row[col];
          if (val === null || val === undefined) return false;
          return String(val).toLowerCase().includes(lower);
        });
      });
    }

    // Time range filter
    if (timestampCol && (timeFrom || timeTo)) {
      result = result.filter((row) => {
        const val = row[timestampCol];
        if (val === null || val === undefined) return false;
        const ts = String(val);
        if (timeFrom && ts < timeFrom) return false;
        if (timeTo && ts > timeTo) return false;
        return true;
      });
    }

    // Annotation filter (match rows that have a column value matching annotation value)
    if (annotationFilter) {
      const matchAnnotation = annotations.find((a: { key: string }) => a.key === annotationFilter);
      if (matchAnnotation && (matchAnnotation as { value?: string }).value) {
        const annotVal = ((matchAnnotation as { value?: string }).value ?? "").toLowerCase();
        result = result.filter((row) =>
          columns.some((col) => {
            const val = row[col];
            return val !== null && val !== undefined && String(val).toLowerCase().includes(annotVal);
          }),
        );
      }
    }

    // Spatial extent filter
    if (spatialExtent && isSpatialObj) {
      const { west, south, east, north } = spatialExtent;
      result = result.filter((row) => {
        let lat: number | null = null;
        let lon: number | null = null;

        if (latCol && lonCol) {
          lat = Number(row[latCol]);
          lon = Number(row[lonCol]);
        } else if (geoCol && row[geoCol]) {
          const geo = typeof row[geoCol] === "string" ? JSON.parse(row[geoCol] as string) : row[geoCol] as Record<string, unknown>;
          if (geo && (geo as Record<string, unknown>).coordinates) {
            const coords = (geo as Record<string, unknown>).coordinates;
            if ((geo as Record<string, unknown>).type === "Point" && Array.isArray(coords)) {
              lon = (coords as number[])[0];
              lat = (coords as number[])[1];
            }
          }
        } else if (row.__geometry) {
          const geo = row.__geometry as Record<string, unknown>;
          if (geo.type === "Point" && Array.isArray(geo.coordinates)) {
            lon = (geo.coordinates as number[])[0];
            lat = (geo.coordinates as number[])[1];
          } else if (geo.coordinates) {
            // For non-Point geometries, use centroid of first coordinate
            const coords = geo.coordinates as unknown;
            if (Array.isArray(coords) && Array.isArray(coords[0])) {
              const ring = (geo.type === "Polygon" ? (coords as number[][][])[0] : coords) as number[][];
              if (ring.length > 0) {
                const sumLon = ring.reduce((s, c) => s + c[0], 0);
                const sumLat = ring.reduce((s, c) => s + c[1], 0);
                lon = sumLon / ring.length;
                lat = sumLat / ring.length;
              }
            }
          }
        }

        if (lat === null || lon === null || isNaN(lat) || isNaN(lon)) return true;
        return lon >= west && lon <= east && lat >= south && lat <= north;
      });
    }

    return result;
  }, [rows, search, filterCol, columns, timestampCol, timeFrom, timeTo, annotationFilter, annotations, spatialExtent, isSpatialObj, latCol, lonCol, geoCol]);

  const sorted = useMemo(() => {
    if (!sortCol || !sortDir) return filtered;
    return [...filtered].sort((a, b) => {
      const av = a[sortCol] ?? "";
      const bv = b[sortCol] ?? "";
      const cmp = String(av).localeCompare(String(bv), undefined, { numeric: true });
      return sortDir === "asc" ? cmp : -cmp;
    });
  }, [filtered, sortCol, sortDir]);

  // Cap how many rows are mounted into the DOM. The data endpoint can return
  // up to 10k rows; rendering all of them as <tr> nodes (×N columns) with no
  // virtualization makes the tab lag badly. Filtering/sorting still run over
  // the full set — only the rendered slice is bounded.
  const MAX_RENDERED_ROWS = 500;
  const visibleRows = useMemo(
    () => (sorted.length > MAX_RENDERED_ROWS ? sorted.slice(0, MAX_RENDERED_ROWS) : sorted),
    [sorted],
  );

  const toggleSort = useCallback(
    (col: string) => {
      if (sortCol === col) {
        setSortDir((d) => (d === "asc" ? "desc" : d === "desc" ? null : "asc"));
        if (sortDir === "desc") setSortCol(null);
      } else {
        setSortCol(col);
        setSortDir("asc");
      }
    },
    [sortCol, sortDir],
  );

  const handleRowClick = useCallback(
    (id: string, e: React.MouseEvent) => {
      // Namespace by dataset so the map's isFeatureSelected matches.
      const key = namespacedFeatureKey(objectId, id);
      if (e.metaKey || e.ctrlKey) {
        if (selectedFeatureIds.includes(key)) {
          setSelection(selectedFeatureIds.filter((fid) => fid !== key));
        } else {
          setSelection([...selectedFeatureIds, key]);
        }
      } else {
        setSelection([key]);
      }
    },
    [objectId, selectedFeatureIds, setSelection],
  );

  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <Loader2 className="h-4 w-4 animate-spin text-content-tertiary" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex h-full items-center justify-center gap-2 text-destructive-text text-[11px]">
        <AlertCircle className="h-3 w-3" />
        Failed to load data
      </div>
    );
  }

  if (rows.length === 0) {
    return (
      <div className="flex h-full items-center justify-center text-[11px] text-content-tertiary">
        No data available.
      </div>
    );
  }

  // Single-row card view
  if (sorted.length === 1) {
    const row = sorted[0];
    return (
      <>
        {/* Search & filter bar (still shown for consistency) */}
        <div className="flex items-center h-[32px] px-3 gap-2 border-b border-subtle shrink-0">
          <span className="text-[9px] text-content-tertiary">1 record</span>
        </div>
        <div className="flex-1 overflow-y-auto">
          <div className="mx-3 mt-3 rounded border border-subtle overflow-hidden">
            {columns.map((col, i) => (
              <div
                key={col}
                className={`flex items-start min-h-[28px] px-3 py-1.5 ${i % 2 === 1 ? "bg-muted/20" : ""}`}
              >
                <span className="text-[10px] text-content-tertiary w-[140px] shrink-0 truncate pr-2 font-medium">
                  {col}
                </span>
                <div className="text-[11px] text-foreground flex-1 min-w-0">
                  <RichValue value={row[col]} hint={columnHints[col]} />
                </div>
              </div>
            ))}
          </div>
        </div>
      </>
    );
  }

  return (
    <>
      <div className="flex items-center h-[32px] px-3 gap-2 border-b border-subtle shrink-0">
        <Search className="h-3 w-3 text-content-tertiary shrink-0" />
        <input
          type="text"
          placeholder={filterCol ? `Search in ${filterCol}...` : "Search all columns..."}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="flex-1 bg-transparent text-[11px] outline-none placeholder:text-content-tertiary"
          spellCheck={false}
        />
        {search && (
          <button onClick={() => setSearch("")} className="shrink-0">
            <X className="h-3 w-3 text-content-tertiary hover:text-foreground" />
          </button>
        )}
        <select
          value={filterCol || ""}
          onChange={(e) => setFilterCol(e.target.value || null)}
          className="text-[10px] bg-transparent text-content-secondary outline-none border-none cursor-pointer"
        >
          <option value="">All columns</option>
          {columns.map((col) => (
            <option key={col} value={col}>{col}</option>
          ))}
        </select>
        <span className="text-[9px] text-content-tertiary tabular-nums shrink-0">
          {sorted.length}/{rows.length}
        </span>
      </div>

      <div className="flex items-center h-[26px] px-3 gap-2 border-b border-subtle shrink-0">
        <button
          onClick={() => setShowFilters(!showFilters)}
          className={`text-[9px] font-medium px-2 py-0.5 rounded transition-colors ${
            showFilters || timeFrom || timeTo || annotationFilter || spatialExtent
              ? "bg-accent/15 text-primary-text"
              : "bg-muted text-content-tertiary hover:text-content-secondary"
          }`}
        >
          Filters{(timeFrom || timeTo || annotationFilter || spatialExtent) ? " *" : ""}
        </button>
        {!showFilters && timestampCol && (timeFrom || timeTo) && (
          <span className="text-[9px] text-content-tertiary truncate">
            Time: {timeFrom || "..."} — {timeTo || "..."}
          </span>
        )}
        {!showFilters && spatialExtent && (
          <span className="text-[9px] text-content-tertiary truncate">
            Bbox: {spatialExtent.west.toFixed(1)},{spatialExtent.south.toFixed(1)} — {spatialExtent.east.toFixed(1)},{spatialExtent.north.toFixed(1)}
          </span>
        )}
        {!showFilters && annotationFilter && (
          <span className="text-[9px] text-content-tertiary truncate">
            Annotation: {annotationFilter}
          </span>
        )}
      </div>
      {showFilters && (
        <div className="px-3 py-2 border-b border-subtle shrink-0 space-y-2">
          {timestampCol && (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-[9px] font-medium text-content-secondary w-[50px] shrink-0">Time</span>
              <input
                type="datetime-local"
                value={timeFrom}
                onChange={(e) => setTimeFrom(e.target.value)}
                className="text-[9px] bg-transparent text-content-secondary outline-none border border-control rounded px-1.5 py-0.5"
              />
              <span className="text-[9px] text-content-tertiary">to</span>
              <input
                type="datetime-local"
                value={timeTo}
                onChange={(e) => setTimeTo(e.target.value)}
                className="text-[9px] bg-transparent text-content-secondary outline-none border border-control rounded px-1.5 py-0.5"
              />
              {(timeFrom || timeTo) && (
                <button
                  onClick={() => { setTimeFrom(""); setTimeTo(""); }}
                  className="text-[9px] text-content-tertiary hover:text-foreground"
                >
                  Clear
                </button>
              )}
            </div>
          )}

          {isSpatialObj && (
            <div className="space-y-1.5">
              <div className="flex items-center gap-2">
                <span className="text-[9px] font-medium text-content-secondary w-[50px] shrink-0 flex items-center gap-1">
                  <span className="inline-block w-1.5 h-1.5 rounded-full bg-indigo-400" />
                  Filter
                </span>
                {datasetExtent && (
                  <button
                    onClick={() => setSpatialExtent({
                      west: datasetExtent[0],
                      south: datasetExtent[1],
                      east: datasetExtent[2],
                      north: datasetExtent[3],
                    })}
                    className="text-[9px] text-indigo-400 hover:text-indigo-300 font-medium"
                  >
                    Use dataset extent
                  </button>
                )}
                {spatialExtent && (
                  <>
                    <button
                      onClick={() => setSpatialExtentVisible(!spatialExtentVisible)}
                      className={`text-[9px] font-medium px-1.5 py-0.5 rounded transition-colors ${
                        spatialExtentVisible
                          ? "bg-indigo-400/15 text-indigo-400"
                          : "bg-muted text-content-tertiary"
                      }`}
                      title={spatialExtentVisible ? "Map shows only features within this extent" : "Enable to filter map features by this extent"}
                    >
                      {spatialExtentVisible ? "Filtering map" : "Filter on map"}
                    </button>
                    <button
                      onClick={() => setSpatialExtent(null)}
                      className="text-[9px] text-content-tertiary hover:text-foreground"
                    >
                      Clear
                    </button>
                  </>
                )}
              </div>
              <div className="flex items-center gap-1.5 pl-[50px] flex-wrap">
                <label className="text-[8px] text-content-tertiary">W</label>
                <input
                  type="number"
                  step="0.01"
                  value={spatialExtent?.west ?? ""}
                  onChange={(e) => {
                    const v = parseFloat(e.target.value);
                    if (!isNaN(v)) setSpatialExtent({ ...(spatialExtent || { west: 0, south: 0, east: 0, north: 0 }), west: v });
                  }}
                  className="w-[60px] text-[9px] bg-transparent text-content-secondary outline-none border border-control rounded px-1 py-0.5"
                />
                <label className="text-[8px] text-content-tertiary">S</label>
                <input
                  type="number"
                  step="0.01"
                  value={spatialExtent?.south ?? ""}
                  onChange={(e) => {
                    const v = parseFloat(e.target.value);
                    if (!isNaN(v)) setSpatialExtent({ ...(spatialExtent || { west: 0, south: 0, east: 0, north: 0 }), south: v });
                  }}
                  className="w-[60px] text-[9px] bg-transparent text-content-secondary outline-none border border-control rounded px-1 py-0.5"
                />
                <label className="text-[8px] text-content-tertiary">E</label>
                <input
                  type="number"
                  step="0.01"
                  value={spatialExtent?.east ?? ""}
                  onChange={(e) => {
                    const v = parseFloat(e.target.value);
                    if (!isNaN(v)) setSpatialExtent({ ...(spatialExtent || { west: 0, south: 0, east: 0, north: 0 }), east: v });
                  }}
                  className="w-[60px] text-[9px] bg-transparent text-content-secondary outline-none border border-control rounded px-1 py-0.5"
                />
                <label className="text-[8px] text-content-tertiary">N</label>
                <input
                  type="number"
                  step="0.01"
                  value={spatialExtent?.north ?? ""}
                  onChange={(e) => {
                    const v = parseFloat(e.target.value);
                    if (!isNaN(v)) setSpatialExtent({ ...(spatialExtent || { west: 0, south: 0, east: 0, north: 0 }), north: v });
                  }}
                  className="w-[60px] text-[9px] bg-transparent text-content-secondary outline-none border border-control rounded px-1 py-0.5"
                />
              </div>
            </div>
          )}

          {annotationKeys.length > 0 && (
            <div className="flex items-center gap-2">
              <span className="text-[9px] font-medium text-content-secondary w-[50px] shrink-0">Tag</span>
              <select
                value={annotationFilter || ""}
                onChange={(e) => setAnnotationFilter(e.target.value || null)}
                className="text-[9px] bg-transparent text-content-secondary outline-none border border-control rounded px-1.5 py-0.5 cursor-pointer"
              >
                <option value="">All annotations</option>
                {annotationKeys.map((key) => (
                  <option key={key} value={key}>{key}</option>
                ))}
              </select>
              {annotationFilter && (
                <button
                  onClick={() => setAnnotationFilter(null)}
                  className="text-[9px] text-content-tertiary hover:text-foreground"
                >
                  Clear
                </button>
              )}
            </div>
          )}

          {!timestampCol && !isSpatialObj && annotationKeys.length === 0 && (
            <span className="text-[9px] text-content-tertiary">
              No dimensional or annotation filters available for this dataset.
            </span>
          )}
        </div>
      )}

      <div className="flex-1 overflow-auto">
      <table className="w-full border-collapse text-[11px]">
        <thead className="sticky top-0 z-10 bg-card">
          <tr>
            {columns.map((col) => (
              <th
                key={col}
                className="text-left px-2 h-[24px] border-b border-border text-[10px] font-medium text-content-tertiary cursor-pointer select-none hover:text-content-secondary whitespace-nowrap"
                onClick={() => toggleSort(col)}
              >
                <span className="inline-flex items-center gap-0.5">
                  {col}
                  {sortCol === col ? (
                    sortDir === "asc" ? (
                      <ArrowUp className="h-[8px] w-[8px]" />
                    ) : (
                      <ArrowDown className="h-[8px] w-[8px]" />
                    )
                  ) : (
                    <ArrowUpDown className="h-[8px] w-[8px] opacity-30" />
                  )}
                </span>
              </th>
            ))}
            {isExtractedText && <th className="px-2 h-[24px] border-b border-border" aria-label="Open on document" />}
          </tr>
        </thead>
        <tbody>
          {visibleRows.map((row) => {
            const id = String(row.__id);
            const isSelected = isFeatureSelected(selectedFeatureIds, objectId, id);
            return (
              <tr
                key={id}
                className={`cursor-pointer transition-colors ${
                  isSelected
                    ? "bg-primary/10 text-foreground"
                    : "text-content-secondary hover:bg-muted/50"
                }`}
                onClick={(e) => handleRowClick(id, e)}
                onMouseEnter={() =>
                  setHoveredFeature(namespacedFeatureKey(objectId, id))
                }
                onMouseLeave={() => setHoveredFeature(null)}
              >
                {columns.map((col) => (
                  <td
                    key={col}
                    className="px-2 h-[22px] border-b border-border/50 max-w-[200px] overflow-hidden"
                    title={formatValue(row[col])}
                  >
                    <div className="truncate">
                      <RichValue value={row[col]} hint={columnHints[col]} />
                    </div>
                  </td>
                ))}
                {isExtractedText && (
                  <BlockOpenCell
                    documentId={
                      typeof row.document_id === "string" ? row.document_id : sourceDocumentId
                    }
                    target={resolveRow(row, id)}
                    onOpen={(documentId, target) =>
                      openDocumentInArtifacts(viewportId, {
                        documentId,
                        page: target.page,
                        blocksDatasetId: target.blocksDatasetId,
                        blockRowIds: [target.blockRowId],
                        // Only a table that holds its own geometry shares row
                        // ids with the boxes; a derived table's rows are not
                        // the extraction's rows.
                        syncSelection: target.blocksDatasetId === objectId,
                      })
                    }
                  />
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      {sorted.length > MAX_RENDERED_ROWS && (
        <div className="px-3 py-1.5 text-[9px] text-content-tertiary tabular-nums">
          Showing first {MAX_RENDERED_ROWS} of {sorted.length} rows. Filter or sort to narrow results.
        </div>
      )}
      </div>
    </>
  );
}

/**
 * "Open artifact" action for an extracted-text row: shows the source document
 * on the row's page with the row's bounding box outlined. For a table derived
 * from extracted text, the box is the one for the row's `block_id` in the
 * source table. Rendered empty when the row has no drawable block (e.g. a PAGE
 * block, or an aggregate) or its document is unknown.
 */
function BlockOpenCell({
  documentId,
  target,
  onOpen,
}: {
  documentId: string | null;
  target: BlockTarget | null;
  onOpen: (documentId: string, target: BlockTarget) => void;
}) {
  return (
    <td className="px-2 h-[22px] border-b border-border/50 whitespace-nowrap">
      {documentId && target && (
        <button
          onClick={(e) => {
            e.stopPropagation();
            onOpen(documentId, target);
          }}
          className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary transition-colors"
          title={`Show on the document, page ${target.page}`}
        >
          Open Artifact
        </button>
      )}
    </td>
  );
}

function SectionHeading({ children }: { children: React.ReactNode }) {
  return (
    <div className="px-3 pt-4 pb-1.5">
      <h3 className="text-[10px] font-semibold uppercase tracking-wider text-content-secondary">
        {children}
      </h3>
    </div>
  );
}

function SubHeading({ children }: { children: React.ReactNode }) {
  return (
    <div className="px-3 pt-2.5 pb-1">
      <h4 className="text-[10px] font-medium text-content-tertiary">
        {children}
      </h4>
    </div>
  );
}

function SchemaTab({ objectId }: { objectId: string }) {
  const { data: schema, isLoading: schemaLoading } = useObjectSchema(objectId);
  const { data: obj, isLoading: objLoading } = useWorkspaceObject(objectId);
  const datasetExtentOverlay = useSelectionStore((s) => s.datasetExtentOverlay);
  const setDatasetExtentOverlay = useSelectionStore((s) => s.setDatasetExtentOverlay);

  if (schemaLoading || objLoading) {
    return (
      <div className="flex h-32 items-center justify-center">
        <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
      </div>
    );
  }

  const hasDimensions = obj?.dimensions && (obj.dimensions.spatial || obj.dimensions.temporal || obj.dimensions.tabular);

  return (
    <div className="flex-1 overflow-y-auto pb-4">
      {schema?.columns && schema.columns.length > 0 && (
        <>
          <SectionHeading>Columns ({schema.columns.length})</SectionHeading>
          <div className="mx-3 rounded border border-subtle overflow-hidden">
            {schema.columns.map((col, i) => (
              <div
                key={col.name}
                className={`flex items-center min-h-[28px] px-3 py-1 ${i % 2 === 1 ? "bg-muted/20" : ""}`}
              >
                <span className="text-[11px] text-foreground w-[160px] shrink-0 truncate pr-2 font-mono">
                  {col.name}
                </span>
                <span className="text-[10px] text-content-tertiary flex-1">
                  {col.type}
                </span>
                {col.nullable && (
                  <span className="text-[8px] text-content-tertiary px-1.5 py-0.5 rounded bg-muted">
                    nullable
                  </span>
                )}
              </div>
            ))}
          </div>
        </>
      )}

      {hasDimensions && (
        <>
          <SectionHeading>Dimensions</SectionHeading>
          <div className="mx-3 rounded border border-subtle overflow-hidden">
            {obj!.dimensions!.spatial && (
              <>
                <SubHeading>Spatial</SubHeading>
                <div className="pl-3">
                  {obj!.dimensions!.spatial.crs && (
                    <PropertyRow label="CRS" value={obj!.dimensions!.spatial.crs} />
                  )}
                  {obj!.dimensions!.spatial.geometry_column && (
                    <PropertyRow label="Geometry column" value={obj!.dimensions!.spatial.geometry_column} />
                  )}
                  {obj!.dimensions!.spatial.latitude_column && (
                    <PropertyRow label="Latitude column" value={obj!.dimensions!.spatial.latitude_column} />
                  )}
                  {obj!.dimensions!.spatial.longitude_column && (
                    <PropertyRow label="Longitude column" value={obj!.dimensions!.spatial.longitude_column} />
                  )}
                  {obj!.dimensions!.spatial.extent && (() => {
                    const ext = obj!.dimensions!.spatial!.extent!;
                    const isShowing = datasetExtentOverlay &&
                      datasetExtentOverlay.datasetId === objectId;
                    return (
                      <div className="flex items-start min-h-[26px] px-3 py-1">
                        <span className="text-[10px] text-content-tertiary w-[130px] shrink-0 truncate pr-2">
                          Extent
                        </span>
                        <span className="text-[11px] text-foreground break-all flex-1" title={ext.join(", ")}>
                          {ext.join(", ")}
                        </span>
                        <button
                          onClick={() => {
                            if (isShowing) {
                              setDatasetExtentOverlay(null);
                            } else {
                              setDatasetExtentOverlay({
                                extent: { west: ext[0], south: ext[1], east: ext[2], north: ext[3] },
                                datasetId: objectId,
                              });
                            }
                          }}
                          className={`text-[9px] font-medium shrink-0 ml-2 flex items-center gap-1 ${
                            isShowing ? "text-content-tertiary hover:text-foreground" : "text-amber-500 hover:text-amber-400"
                          }`}
                        >
                          <span className="inline-block w-1.5 h-1.5 rounded-full bg-amber-400" />
                          {isShowing ? "Hide extent" : "View on map"}
                        </button>
                      </div>
                    );
                  })()}
                  {obj!.dimensions!.spatial.resolution && (
                    <PropertyRow label="Resolution" value={obj!.dimensions!.spatial.resolution} />
                  )}
                </div>
              </>
            )}
            {obj!.dimensions!.temporal && (
              <>
                <SubHeading>Temporal</SubHeading>
                <div className="pl-3">
                  {obj!.dimensions!.temporal.timestamp_column && (
                    <PropertyRow label="Timestamp column" value={obj!.dimensions!.temporal.timestamp_column} />
                  )}
                  {obj!.dimensions!.temporal.event_time_column && (
                    <PropertyRow label="Event time column" value={obj!.dimensions!.temporal.event_time_column} />
                  )}
                  {obj!.dimensions!.temporal.timezone && (
                    <PropertyRow label="Timezone" value={obj!.dimensions!.temporal.timezone} />
                  )}
                  {obj!.dimensions!.temporal.time_range && (
                    <PropertyRow
                      label="Time range"
                      value={`${obj!.dimensions!.temporal.time_range[0]} — ${obj!.dimensions!.temporal.time_range[1]}`}
                    />
                  )}
                  {obj!.dimensions!.temporal.resolution && (
                    <PropertyRow label="Resolution" value={obj!.dimensions!.temporal.resolution} />
                  )}
                </div>
              </>
            )}
            {obj!.dimensions!.tabular && (
              <>
                <SubHeading>Tabular</SubHeading>
                <div className="pl-3">
                  {obj!.dimensions!.tabular.identity_column && (
                    <PropertyRow label="Identity column" value={obj!.dimensions!.tabular.identity_column} />
                  )}
                  <PropertyRow label="Columns" value={`${obj!.dimensions!.tabular.columns.length}`} />
                </div>
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}

function MetadataTab({ objectId }: { objectId: string }) {
  const { data: obj, isLoading } = useWorkspaceObject(objectId);

  const annotationGroups = useMemo(() => {
    if (!obj?.annotations) return {};
    const groups: Record<string, { key: string; value?: string }[]> = {};
    for (const a of obj.annotations as { key: string; value?: string; namespace?: string }[]) {
      const ns = a.namespace || "default";
      if (!groups[ns]) groups[ns] = [];
      groups[ns].push({ key: a.key, value: a.value });
    }
    return groups;
  }, [obj?.annotations]);

  if (isLoading) {
    return (
      <div className="flex h-32 items-center justify-center">
        <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
      </div>
    );
  }

  if (!obj) return null;

  const hasAnnotations = obj.annotations && obj.annotations.length > 0;

  // `size` is one overloaded field — rows for a structured object, bytes
  // otherwise — so both readings come from the shared helpers.
  const rows = rowCount(obj);
  const bytes = byteSize(obj);

  return (
    <div className="flex-1 overflow-y-auto pb-4">
      <SectionHeading>Properties</SectionHeading>
      <div className="mx-3 rounded border border-subtle overflow-hidden">
        <PropertyRow label="Status" value={obj.status} />
        {rows > 0 && <PropertyRow label="Rows" value={rows.toLocaleString()} />}
        {bytes > 0 && <PropertyRow label="Size" value={formatBytes(bytes)} />}
        {obj.source && <PropertyRow label="Source" value={obj.source} />}
        {obj.table_format && <PropertyRow label="Format" value={obj.table_format} />}
        {obj.fill_pattern && <PropertyRow label="Fill pattern" value={obj.fill_pattern} />}
        {obj.mime_type && <PropertyRow label="MIME type" value={obj.mime_type} />}
      </div>

      {/* --- Shape & lifecycle ---
          No flat capability pill row: structure is the object's IDENTITY
          (shown here with row/column counts), semantics live in the
          Dimensions detail below, and lifecycle facts render as visually
          distinct chrome so "Streaming" never reads as a kind of data. */}
      <SectionHeading>Shape</SectionHeading>
      <div className="mx-3 rounded border border-subtle overflow-hidden px-3 py-2">
        <div className="flex items-center gap-1.5 flex-wrap">
          {isSpatial(obj) ? (
            <Globe className="h-[10px] w-[10px] text-primary-text" />
          ) : (
            <Table2 className="h-[10px] w-[10px] text-info-text" />
          )}
          <span className="text-[10px] font-medium text-content-primary">
            {obj.structure ?? "unknown"}
          </span>
          {rows > 0 && (
            <span className="text-[9px] text-content-tertiary">
              · {rows.toLocaleString()} rows
            </span>
          )}
          {(getColumns(obj)?.length ?? 0) > 0 && (
            <span className="text-[9px] text-content-tertiary">
              · {getColumns(obj)?.length} cols
            </span>
          )}
          {obj.mime_type && !isQueryableObj(obj) && (
            <span className="text-[9px] font-mono text-content-tertiary">
              · {obj.mime_type}
            </span>
          )}
          <div className="flex-1" />
          <div className="flex items-center gap-1 flex-wrap">
            {isStreaming(obj) && (
              <span className="inline-flex items-center gap-1 text-[8px] px-1.5 py-0.5 rounded-full bg-warning/10 text-warning-text font-medium">
                <span className="w-1 h-1 rounded-full bg-warning animate-pulse" />
                Live
              </span>
            )}
            {isManaged(obj) && (
              <span className="text-[8px] px-1.5 py-0.5 rounded-full bg-info/10 text-info-text font-medium">
                Iceberg
              </span>
            )}
          </div>
        </div>
      </div>

      {hasAnnotations && (
        <>
          <SectionHeading>Annotations ({obj.annotations!.length})</SectionHeading>
          <div className="mx-3 rounded border border-subtle overflow-hidden">
            {Object.entries(annotationGroups).map(([ns, entries]) => (
              <div key={ns}>
                {Object.keys(annotationGroups).length > 1 && (
                  <SubHeading>{ns}</SubHeading>
                )}
                <div className={Object.keys(annotationGroups).length > 1 ? "pl-3" : ""}>
                  {entries.map((a, i) => (
                    <PropertyRow key={`${a.key}-${i}`} label={a.key} value={a.value ?? ""} />
                  ))}
                </div>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

function ExportTab({ objectId }: { objectId: string }) {
  const { data: obj } = useWorkspaceObject(objectId);
  const client = useFangorn();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Raw-bytes objects (BLOB / UNSTRUCTURED) have no rows to serialize — asking
  // /data for one gets a 415 — so they download as the original file instead.
  const isRawBytes = obj ? sizeIsBytes(obj) : false;

  const handleJsonDownload = useCallback(async () => {
    if (!obj) return;
    setError(null);
    setPending(true);
    try {
      const data = await client.xylem.getDatasetData(objectId);
      const blob = new Blob([JSON.stringify(data.data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${obj.title || objectId}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Download failed");
    } finally {
      setPending(false);
    }
  }, [client, objectId, obj]);

  const handleFileDownload = useCallback(async () => {
    setError(null);
    setPending(true);
    try {
      // Minted on click, never ahead of time: the URL expires in minutes, so
      // one fetched when the tab rendered would likely be dead by now.
      const { url } = await client.xylem.getDatasetDownloadUrl(objectId);
      const a = document.createElement("a");
      a.href = url;
      // No `download` attribute — browsers ignore it cross-origin, and this URL
      // points at S3. The save-as behaviour and the filename both come from the
      // Content-Disposition the server signed into the URL.
      a.rel = "noopener";
      a.click();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Download failed");
    } finally {
      setPending(false);
    }
  }, [client, objectId]);

  const label = isRawBytes ? formatLabel(obj) : "JSON";

  return (
    <div className="flex-1 overflow-y-auto pb-4">
      <SectionHeading>Download</SectionHeading>
      <div className="mx-3 rounded border border-subtle overflow-hidden">
        <div className="flex items-center justify-between px-3 py-2.5">
          <div className="flex items-center gap-2">
            <Download className="h-3 w-3 text-content-tertiary" />
            <span className="text-[11px] text-foreground font-medium">{label}</span>
            {isRawBytes && !!obj && byteSize(obj) > 0 && (
              <span className="text-[10px] text-content-tertiary">
                {formatBytes(byteSize(obj))}
              </span>
            )}
          </div>
          <button
            onClick={isRawBytes ? handleFileDownload : handleJsonDownload}
            disabled={pending || !obj}
            className="text-[10px] font-medium px-2.5 py-1 rounded bg-accent/10 text-primary-text hover:bg-accent/20 disabled:opacity-50 transition-colors"
          >
            {pending ? "Preparing…" : "Download"}
          </button>
        </div>
      </div>

      {error && (
        <div className="mx-3 mt-2 flex items-start gap-1.5 text-[10px] text-destructive-text">
          <AlertCircle className="h-3 w-3 shrink-0 mt-px" />
          <span>{error}</span>
        </div>
      )}
    </div>
  );
}

/** Label the download by file type: the MIME subtype, else "Original file". */
function formatLabel(obj: { mime_type?: string | null } | undefined): string {
  const subtype = obj?.mime_type?.split(";")[0]?.split("/").pop();
  return subtype ? subtype.toUpperCase() : "Original file";
}

const lineageNodeTypes = {
  dataset: LineageDatasetNode as any,
  invocation: LineageInvocationNode as any,
};

function ParameterEntry({ name, value }: { name: string; value: unknown }) {
  const [expanded, setExpanded] = useState(false);
  const display = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  const isLong = display.length > 60;

  return (
    <div className="px-1.5 py-0.5 rounded bg-surface-elevated">
      <div className="flex items-center justify-between">
        <span className="text-[9px] font-mono text-content-tertiary">{name}</span>
        {isLong && (
          <button
            onClick={() => setExpanded(!expanded)}
            className="text-[8px] text-primary-text hover:underline"
          >
            {expanded ? "collapse" : "expand"}
          </button>
        )}
      </div>
      <p className={`text-[9px] text-content-secondary font-mono ${expanded ? "whitespace-pre-wrap break-all" : "truncate"}`}>
        {display}
      </p>
    </div>
  );
}

function LineageNodeDetail({ node, onClose }: { node: LineageNode; onClose: () => void }) {
  const isDataset = node.type === "dataset";

  return (
    <div className="absolute right-0 top-0 bottom-0 w-[260px] bg-card border-l border-subtle z-10 overflow-y-auto">
      <div className="flex items-center justify-between px-3 py-2 border-b border-subtle">
        <span className="text-xs font-semibold text-content-primary truncate">
          {node.label}
        </span>
        <button onClick={onClose} className="text-content-tertiary hover:text-content-secondary">
          <X className="h-3 w-3" />
        </button>
      </div>
      <div className="px-3 py-2 space-y-2.5 text-[11px]">
        <div>
          <span className="font-medium text-content-tertiary">Type</span>
          <p className="text-content-secondary capitalize">{node.type}</p>
        </div>

        {isDataset && (
          <>
            {node.source && (
              <div>
                <span className="font-medium text-content-tertiary">Source</span>
                <p className="text-content-secondary font-mono text-[10px]">{node.source}</p>
              </div>
            )}
            {node.status && (
              <div>
                <span className="font-medium text-content-tertiary">Status</span>
                <p className="text-content-secondary capitalize">{node.status}</p>
              </div>
            )}
            {node.structure && (
              <div>
                <span className="font-medium text-content-tertiary">Structure</span>
                <p className="text-content-secondary capitalize">{node.structure}</p>
              </div>
            )}
            {node.is_spatial && (
              <div>
                <span className="font-medium text-content-tertiary">Spatial</span>
                <p className="text-content-secondary">Yes — has geometry</p>
              </div>
            )}
            {node.dataset_id && (
              <div>
                <span className="font-medium text-content-tertiary">Dataset ID</span>
                <p className="text-content-secondary font-mono text-[9px] break-all">{node.dataset_id}</p>
              </div>
            )}
          </>
        )}

        {!isDataset && (
          <>
            {node.tool_name && (
              <div>
                <span className="font-medium text-content-tertiary">Tool</span>
                <p className="text-content-secondary font-mono text-[10px]">{node.tool_name}</p>
              </div>
            )}
            {node.server_id && (
              <div>
                <span className="font-medium text-content-tertiary">Server</span>
                <p className="text-content-secondary font-mono text-[10px]">{node.server_id}</p>
              </div>
            )}
            {node.started_at && (
              <div>
                <span className="font-medium text-content-tertiary">Started</span>
                <p className="text-content-secondary text-[10px]">{new Date(node.started_at).toLocaleString()}</p>
              </div>
            )}
            {node.completed_at && (
              <div>
                <span className="font-medium text-content-tertiary">Completed</span>
                <p className="text-content-secondary text-[10px]">{new Date(node.completed_at).toLocaleString()}</p>
              </div>
            )}
            {node.arguments && Object.keys(node.arguments).length > 0 && (
              <div>
                <span className="font-medium text-content-tertiary">Parameters</span>
                <div className="mt-1 space-y-1">
                  {Object.entries(node.arguments).map(([key, value]) => (
                    <ParameterEntry key={key} name={key} value={value} />
                  ))}
                </div>
              </div>
            )}
          </>
        )}

        {node.execution_id && (
          <div>
            <span className="font-medium text-content-tertiary">Execution</span>
            <p className="text-content-secondary font-mono text-[9px] break-all">{node.execution_id}</p>
          </div>
        )}
      </div>
    </div>
  );
}

function LineageTab({ objectId }: { objectId: string }) {
  const { data, isLoading, error } = useDatasetLineage(objectId, { direction: "ancestors" });
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);

  const layout = useMemo(() => {
    if (!data || data.nodes.length === 0) return null;

    const graphNodes: (GraphNode & LineageNode & { _isRoot?: boolean })[] = data.nodes.map((n) => ({
      ...n,
      id: n.id,
      _isRoot: n.id === data.root_id,
    }));
    const graphEdges: GraphEdge[] = data.edges.map((e) => ({ from: e.source, to: e.target }));

    return layoutGraph(graphNodes, graphEdges, {
      rankdir: "TB",
      ranksep: 100,
      nodesep: 40,
      nodeWidth: 200,
      nodeHeight: 60,
      nodeType: (node: GraphNode & LineageNode) => node.type,
    });
  }, [data]);

  const selectedNode = useMemo(() => {
    if (!selectedNodeId || !data) return null;
    return data.nodes.find((n) => n.id === selectedNodeId) ?? null;
  }, [data, selectedNodeId]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-full gap-2 text-content-tertiary text-xs">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        Loading lineage...
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex items-center justify-center h-full text-error-text text-xs">
        Failed to load lineage
      </div>
    );
  }

  if (!layout || layout.nodes.length === 0) {
    return (
      <div className="flex items-center justify-center h-full text-content-tertiary text-xs">
        No lineage data available
      </div>
    );
  }

  return (
    <div className="flex-1 min-h-0 relative">
      <GraphContainer
        nodes={layout.nodes}
        edges={layout.edges}
        nodeTypes={lineageNodeTypes}
        onNodeClick={(nodeId) => setSelectedNodeId(nodeId === selectedNodeId ? null : nodeId)}
      />
      {selectedNode && (
        <LineageNodeDetail
          node={selectedNode}
          onClose={() => setSelectedNodeId(null)}
        />
      )}
    </div>
  );
}

export function DataObjectDetail({
  viewportId,
  objectId,
  onBack,
  activeTab,
  onTabChange,
}: DataObjectDetailProps) {
  const { data: obj } = useWorkspaceObject(objectId);
  const deleteDataset = useDeleteDataset();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmDeleteFor, setConfirmDeleteFor] = useState<string | null>(null);

  if (confirmDelete && confirmDeleteFor !== objectId) {
    setConfirmDelete(false);
    setConfirmDeleteFor(null);
  }
  const title = obj?.title || obj?.source || objectId;
  // Single routing authority: where can this object open?
  const viewportTargets = useMemo(
    () => (obj ? viewportsForObject(obj) : []),
    [obj],
  );
  const targetFor = (viewport: string) =>
    viewportTargets.find((t) => t.viewport === viewport);
  const isSpatialObj = targetFor("map") !== undefined;
  const planTarget = targetFor("plan");
  const artifactTarget = targetFor("artifacts");
  const isQueryable = targetFor("data-table") !== undefined;
  // "Show on Map" targets the shared resolved map — subscribe to the
  // layout so the button reflects that map's own layer state.
  const layout = useViewportStore((s) => s.layout);
  const activeViewportId = useViewportStore((s) => s.activeViewportId);
  const isOnMap = useMemo(() => {
    const targetId = resolveTargetMapId({ layout, activeViewportId });
    if (!targetId) return false;
    return readMapState(findNode(layout, targetId)).layers.some(
      (l) => l.datasetId === objectId,
    );
  }, [layout, activeViewportId, objectId]);
  const splitViewportAs = useViewportStore((s) => s.splitViewportAs);

  const tabs = useMemo(() => {
    const t: { key: Tab; label: string }[] = [];
    if (isQueryable) t.push({ key: "rows", label: "Rows" });
    if (isQueryable) t.push({ key: "schema", label: "Schema" });
    t.push({ key: "metadata", label: "Metadata" });
    t.push({ key: "lineage", label: "Lineage" });
    t.push({ key: "export", label: "Export" });
    return t;
  }, [isQueryable]);

  const effectiveTab = tabs.some((t) => t.key === activeTab) ? activeTab : tabs[0]?.key ?? "schema";

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <DetailHeader title={title} onBack={onBack}>
        {planTarget && (
          <button
            onClick={() => splitViewportAs(viewportId, "horizontal", planTarget.viewport, planTarget.state)}
            className="text-[10px] font-medium px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary transition-colors"
          >
            Open Plan
          </button>
        )}
        {artifactTarget && (
          <button
            onClick={() => splitViewportAs(viewportId, "horizontal", artifactTarget.viewport, artifactTarget.state)}
            className="text-[10px] font-medium px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary transition-colors"
          >
            Open Artifact
          </button>
        )}
        {isSpatialObj && (
          <button
            onClick={() => isOnMap ? hideDatasetFromTargetMap(objectId) : showDatasetOnTargetMapOrCreate(objectId)}
            className={`text-[10px] font-medium px-2 py-0.5 rounded transition-colors ${
              isOnMap
                ? "bg-primary/15 text-primary-text hover:bg-primary/25"
                : "bg-muted text-content-secondary hover:text-content-primary"
            }`}
          >
            {isOnMap ? "Hide from Map" : "Show on Map"}
          </button>
        )}
        {!confirmDelete ? (
          <button
            onClick={() => { setConfirmDelete(true); setConfirmDeleteFor(objectId); }}
            className="text-[10px] font-medium px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-error-text transition-colors"
            title="Delete dataset"
          >
            <Trash2 className="h-2.5 w-2.5 inline mr-0.5" />
            Delete
          </button>
        ) : (
          <button
            onClick={() => deleteDataset.mutate(objectId, { onSuccess: onBack })}
            disabled={deleteDataset.isPending}
            className="text-[10px] font-medium px-2 py-0.5 rounded bg-error/10 text-error-text hover:bg-error/20 transition-colors disabled:opacity-50"
          >
            {deleteDataset.isPending ? "Deleting..." : "Confirm"}
          </button>
        )}
      </DetailHeader>

      {tabs.length > 1 && (
        <div className="flex items-center h-[30px] px-3 gap-3 border-b border-subtle shrink-0">
          {tabs.map((tab) => (
            <button
              key={tab.key}
              onClick={() => onTabChange(tab.key)}
              className={`text-[10px] font-medium pb-px border-b-2 transition-colors ${
                effectiveTab === tab.key
                  ? "border-accent text-primary-text"
                  : "border-transparent text-content-tertiary hover:text-content-secondary"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>
      )}

      {effectiveTab === "rows" ? (
        <RowsTab objectId={objectId} viewportId={viewportId} />
      ) : effectiveTab === "schema" ? (
        <SchemaTab objectId={objectId} />
      ) : effectiveTab === "metadata" ? (
        <MetadataTab objectId={objectId} />
      ) : effectiveTab === "lineage" ? (
        <LineageTab objectId={objectId} />
      ) : effectiveTab === "export" ? (
        <ExportTab objectId={objectId} />
      ) : (
        <SchemaTab objectId={objectId} />
      )}
    </div>
  );
}
