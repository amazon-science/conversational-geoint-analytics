"use client";

import { useMemo, useState, useCallback } from "react";
import { Clock, Play, Pause, RotateCcw, Loader2 } from "lucide-react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { useSelectionStore, focusedDatasetId as getFocusedDatasetId } from "@/lib/store/selection-slice";
import {
  useDeclareTimeColumn,
  useObjectData,
  useObjectSchema,
  useWorkspaceObject,
} from "@/hooks/use-workspace-objects";
import type { GeoJSONFeatureCollection } from "@fangorn/core";
import { useTemporalRangeSync } from "@/hooks/use-temporal-range-sync";
import { useBrushStoreRange } from "@/hooks/use-brush-store-range";
import { usePlayback } from "@/hooks/use-playback";
import { useTemporalFieldSync } from "@/hooks/use-temporal-field-sync";
import { TimeBrush } from "@/components/viewports/timeline/time-brush";
import { TimeColumnPicker } from "@/components/viewports/timeline/time-column-picker";
import { axisTicks, bucketCounts, formatForSpan, formatWindow } from "@/lib/timeline/histogram";
import {
  isFeatureSelected,
  namespacedFeatureKey,
  resolveFeatureId,
} from "@/lib/map/feature-identity";

const HISTOGRAM_BUCKETS = 40;
const PLAYBACK_SPEEDS = [0.5, 1, 2, 4];

const TEMPORAL_FIELDS = [
  "timestamp", "date", "time", "datetime", "created_at", "updated_at",
  "start_time", "end_time", "data_as_of", "recorded_at", "event_date",
  "occurred_at", "reported_at", "observation_time",
];

interface TimeKeyframe {
  /** Feature id, shared by every row of a feature that repeats. Selection uses it. */
  id: string;
  /** Unique per row, for React keys. */
  rowKey: string;
  timestamp: number;  // ms since epoch
  label: string;
  properties: Record<string, unknown>;
}

function detectTemporalFields(schema: { columns: Array<{ name: string; type: string }> } | undefined): string[] {
  if (!schema?.columns) return [];
  return schema.columns
    .filter((c) => {
      const name = c.name.toLowerCase();
      const type = c.type.toLowerCase();
      return TEMPORAL_FIELDS.some((tf) => name.includes(tf)) ||
        type.includes("timestamp") || type.includes("date") || type.includes("time");
    })
    .map((c) => c.name);
}

function parseTimestamp(raw: unknown): Date | null {
  if (!raw && raw !== 0) return null;
  const d = new Date(String(raw));
  if (!isNaN(d.getTime())) return d;
  // Try as unix epoch (seconds)
  const num = Number(raw);
  if (!isNaN(num)) {
    // If < 1e12, it's seconds; otherwise ms
    const ms = num < 1e12 ? num * 1000 : num;
    const d2 = new Date(ms);
    if (!isNaN(d2.getTime()) && d2.getFullYear() > 1970 && d2.getFullYear() < 2100) return d2;
  }
  return null;
}

function extractKeyframes(
  data: unknown,
  timeField: string,
): TimeKeyframe[] {
  if (!data) return [];
  const fc = data as GeoJSONFeatureCollection;
  if (fc.type !== "FeatureCollection") return [];

  const keyframes: TimeKeyframe[] = [];
  for (const f of fc.features) {
    const props = f.properties ?? {};
    const raw = props[timeField];
    const d = parseTimestamp(raw);
    if (!d) continue;
    keyframes.push({
      id: resolveFeatureId(f) ?? String(keyframes.length),
      rowKey: String(keyframes.length),
      timestamp: d.getTime(),
      label: String(props.name ?? props.title ?? props.id ?? `#${keyframes.length + 1}`),
      properties: props,
    });
  }
  return keyframes.sort((a, b) => a.timestamp - b.timestamp);
}

export function TimelineViewport(_props: ViewportProps) {
  const datasetId = useSelectionStore((s) => getFocusedDatasetId(s));
  const selectedFeatureIds = useSelectionStore((s) => s.selectedFeatureIds);
  const setSelection = useSelectionStore((s) => s.setSelection);
  const setTemporalRange = useSelectionStore((s) => s.setTemporalRange);
  const storeRange = useSelectionStore((s) => s.temporalRange);
  const setHoveredFeature = useSelectionStore((s) => s.setHoveredFeature);
  const { data: datasetData, isLoading } = useObjectData(datasetId);
  const { data: schema } = useObjectSchema(datasetId);
  // Selection and hover keys are namespaced by dataset, as the map writes them.
  const keyOf = useCallback(
    (featureId: string) => namespacedFeatureKey(datasetId ?? "", featureId),
    [datasetId],
  );
  const isSelectedKeyframe = (featureId: string) =>
    isFeatureSelected(selectedFeatureIds, datasetId ?? "", featureId);
  const { data: wsObject } = useWorkspaceObject(datasetId);

  // The column the Timeline and map use is view state: the user's pick for
  // this dataset, else the declared column, else the first detected one.
  // Viewing needs only read access; saving the column to the dataset is an
  // explicit action that needs a write grant.
  const declaredTimeField = wsObject?.dimensions?.temporal?.timestamp_column ?? null;
  const declareTimeColumn = useDeclareTimeColumn(datasetId);
  const temporalFields = useMemo(() => detectTemporalFields(schema ?? undefined), [schema]);
  const [picked, setPicked] = useState<{ datasetId: string; field: string } | null>(null);
  const pickedField = picked && picked.datasetId === datasetId ? picked.field : null;
  const activeTimeField = pickedField ?? declaredTimeField ?? temporalFields[0] ?? null;
  const pickField = useCallback(
    (field: string) => {
      if (datasetId) setPicked({ datasetId, field });
    },
    [datasetId],
  );

  const setTemporalField = useSelectionStore((s) => s.setTemporalField);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);

  // Push the active field (default included) to the store for the map, and
  // clear the filter when the timeline closes — leaf hook
  useTemporalFieldSync({ activeTimeField, setTemporalField, setTemporalRange });

  const keyframes = useMemo(
    () => activeTimeField ? extractKeyframes(datasetData?.data, activeTimeField) : [],
    [datasetData, activeTimeField],
  );

  const minTime = keyframes.length > 0 ? keyframes[0].timestamp : 0;
  const maxTime = keyframes.length > 0 ? keyframes[keyframes.length - 1].timestamp : 1;
  const range = maxTime - minTime || 1;

  const [rangeStart, setRangeStart] = useState(0);    // 0-100%
  const [rangeEnd, setRangeEnd] = useState(100);      // 0-100%

  // Width of the range when play was pressed. A narrowed range slides along
  // with the playhead, so the map shows only that slice of time.
  const [playWindow, setPlayWindow] = useState(100);
  const { setPlayhead, togglePlay } = usePlayback({
    playing,
    setPlaying,
    setRangeStart,
    setRangeEnd,
    windowWidth: playWindow,
    speed,
  });

  const handlePlayPause = useCallback(() => {
    if (!playing) {
      const width = rangeEnd - rangeStart;
      setPlayWindow(width);
      // Slide from where the window is now; restart from the beginning when
      // it is already at the end.
      if (width < 100) setPlayhead(rangeEnd >= 100 ? width : rangeEnd);
    }
    togglePlay();
  }, [playing, rangeStart, rangeEnd, setPlayhead, togglePlay]);

  const buckets = useMemo(
    () => {
      const times = keyframes.map((kf) => kf.timestamp);
      // No more buckets than distinct times, so sparse data has no empty gaps.
      const distinct = new Set(times).size;
      return bucketCounts(times, minTime, maxTime, Math.min(HISTOGRAM_BUCKETS, distinct));
    },
    [keyframes, minTime, maxTime],
  );
  const inRangeKeyframes = useMemo(
    () =>
      keyframes.filter((kf) => {
        const pct = ((kf.timestamp - minTime) / range) * 100;
        return pct >= rangeStart && pct <= rangeEnd;
      }),
    [keyframes, minTime, range, rangeStart, rangeEnd],
  );

  const pushRange = useBrushStoreRange({
    storeRange,
    minTime,
    range,
    keyframeCount: keyframes.length,
    rangeStart,
    rangeEnd,
    setRangeStart,
    setRangeEnd,
    setTemporalRange,
  });
  // Throttled sync of temporal range to selection store (100ms) — leaf hook
  useTemporalRangeSync({ rangeStart, rangeEnd, minTime, range, keyframeCount: keyframes.length, setTemporalRange: pushRange });

  if (!datasetId) {
    return (
      <div className="flex flex-col h-full items-center justify-center text-[11px] text-content-tertiary">
        <Clock className="h-5 w-5 mb-2 text-content-tertiary" />
        Select a dataset to view its timeline.
      </div>
    );
  }

  if (wsObject && schema && !activeTimeField) {
    return (
      <TimeColumnPicker columns={schema?.columns ?? []} onPick={pickField} />
    );
  }

  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <Loader2 className="h-4 w-4 animate-spin text-content-tertiary" />
      </div>
    );
  }

  if (keyframes.length === 0) {
    return (
      <div className="flex flex-col h-full items-center justify-center text-[11px] text-content-tertiary">
        <Clock className="h-5 w-5 mb-2 text-content-tertiary" />
        {temporalFields.length === 0
          ? "No temporal fields found in this dataset."
          : `No valid dates in field "${activeTimeField}".`}
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full overflow-hidden select-none">
      <div className="flex items-center h-[24px] px-2 border-b border-border shrink-0 gap-2">
        <Clock className="h-[10px] w-[10px] text-content-tertiary" />
        <span className="text-[10px] font-medium text-content-secondary">
          Timeline
        </span>

        {/* Field picker — all columns, temporal ones first */}
        <div className="relative">
          <select
            value={activeTimeField ?? ""}
            onChange={(e) => pickField(e.target.value)}
            title="Time column"
            aria-label="Time column"
            className="text-[9px] bg-secondary rounded px-1 h-[16px] border-0 text-foreground outline-none cursor-pointer max-w-[120px]"
          >
            {temporalFields.length > 0 && (
              <optgroup label="Temporal">
                {temporalFields.map((f) => (
                  <option key={f} value={f}>{f}</option>
                ))}
              </optgroup>
            )}
            <optgroup label="All fields">
              {(schema?.columns ?? [])
                .filter((c) => !temporalFields.includes(c.name))
                .map((c) => (
                  <option key={c.name} value={c.name}>{c.name} ({c.type})</option>
                ))}
            </optgroup>
          </select>
        </div>

        {activeTimeField && activeTimeField !== declaredTimeField && (
          <button
            onClick={() => declareTimeColumn.mutate(activeTimeField)}
            disabled={declareTimeColumn.isPending}
            title="Save as the dataset's time column for everyone"
            className="text-[9px] px-1.5 h-[16px] rounded bg-secondary text-foreground hover:bg-muted disabled:opacity-50"
          >
            {declareTimeColumn.isPending ? "Saving…" : "Save"}
          </button>
        )}

        <div className="flex-1" />

        {declareTimeColumn.error && (
          <span className="text-[9px] text-destructive-text truncate" role="alert">
            Couldn&apos;t save: {declareTimeColumn.error.message}
          </span>
        )}

        <span className="text-[9px] text-chrome-text tabular-nums">
          {keyframes.length} events
        </span>
      </div>

      <div className="shrink-0 flex flex-col px-2 py-2 gap-1.5">
        <div className="flex items-center gap-2">
          <button
            onClick={handlePlayPause}
            className={`p-1.5 rounded transition-colors ${playing ? "bg-primary text-primary-foreground" : "text-content-tertiary hover:text-foreground"}`}
            title={playing ? "Pause" : "Play"}
          >
            {playing ? <Pause className="h-[12px] w-[12px]" /> : <Play className="h-[12px] w-[12px]" />}
          </button>
          <select
            aria-label="Playback speed"
            value={speed}
            onChange={(e) => setSpeed(Number(e.target.value))}
            className="text-[9px] bg-secondary rounded px-1 h-[16px] border-0 text-foreground outline-none cursor-pointer"
          >
            {PLAYBACK_SPEEDS.map((v) => (
              <option key={v} value={v}>{v}×</option>
            ))}
          </select>
          <span className="text-[10px] text-content-secondary tabular-nums truncate">
            {formatWindow(minTime + (rangeStart / 100) * range, minTime + (rangeEnd / 100) * range)}
            <span className="text-chrome-text">
              {" · "}
              {inRangeKeyframes.length} / {keyframes.length} in range
            </span>
          </span>
          <div className="flex-1" />
          <button
            onClick={() => { setPlayhead(0); setRangeStart(0); setRangeEnd(100); }}
            className="p-1 rounded text-content-tertiary hover:text-foreground transition-colors"
            title="Reset"
          >
            <RotateCcw className="h-[11px] w-[11px]" />
          </button>
        </div>

        <TimeBrush
          buckets={buckets}
          start={rangeStart}
          end={rangeEnd}
          onChange={(s, e) => { setRangeStart(s); setRangeEnd(e); }}
          labelFor={(pct) => formatForSpan(minTime + (pct / 100) * range, range)}
          bucketLabel={(b) => `${formatForSpan(b.startMs, range)}–${formatForSpan(b.endMs, range)}`}
        />

        <div data-testid="timeline-axis" className="relative h-[12px] text-[9px] text-chrome-text tabular-nums">
          {axisTicks(minTime, maxTime).map((t, i, all) => (
            <span
              key={t.pct}
              className="absolute top-0 whitespace-nowrap"
              style={{
                left: `${t.pct}%`,
                transform: i === 0 ? "none" : i === all.length - 1 ? "translateX(-100%)" : "translateX(-50%)",
              }}
            >
              {t.label}
            </span>
          ))}
        </div>
      </div>

      <div className="flex-1 min-h-0 border-t border-border overflow-y-auto">
        {inRangeKeyframes
          .map((kf) => {
            const isSelected = isSelectedKeyframe(kf.id);
            return (
              <div
                key={kf.rowKey}
                className={`flex items-center h-[20px] px-2 gap-2 cursor-pointer text-[10px] ${
                  isSelected
                    ? "bg-primary/10 text-foreground"
                    : "text-content-secondary hover:bg-muted/50"
                }`}
                onClick={() => setSelection([keyOf(kf.id)])}
                onMouseEnter={() => setHoveredFeature(keyOf(kf.id))}
                onMouseLeave={() => setHoveredFeature(null)}
              >
                <span className="text-[9px] text-chrome-text tabular-nums w-[70px] shrink-0">
                  {formatForSpan(kf.timestamp, range)}
                </span>
                <span className="truncate flex-1">{kf.label}</span>
              </div>
            );
          })}
      </div>
    </div>
  );
}
