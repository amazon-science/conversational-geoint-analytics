"use client";

import { ArrowLeft, Play } from "lucide-react";
import { useCapabilityList, type CapabilityItem } from "./use-capabilities";
import { cn } from "@/lib/utils";
import { timeAgo } from "@/lib/utils/format";

const PIPELINE_STAGES = ["Discover", "Code", "Train", "Deploy", "Register"] as const;

type StageStatus = "complete" | "degraded" | "pending";

function getStageStatuses(capability: CapabilityItem): StageStatus[] {
  if (capability.healthy === true) {
    return ["complete", "complete", "complete", "complete", "complete"];
  }
  if (capability.healthy === false) {
    return ["complete", "complete", "complete", "degraded", "complete"];
  }
  return ["complete", "complete", "complete", "pending", "complete"];
}

function StageIndicator({ status }: { status: StageStatus }) {
  if (status === "complete") {
    return <span className="text-[9px] text-emerald-400">&#10003;</span>;
  }
  if (status === "degraded") {
    return <span className="text-[9px] text-red-400">&#10007;</span>;
  }
  return <span className="inline-flex h-2 w-2 rounded-full bg-content-tertiary/30" />;
}

function PipelineView({ capability }: { capability: CapabilityItem }) {
  const statuses = getStageStatuses(capability);

  return (
    <div className="flex items-center justify-center gap-1 px-4 py-3">
      {PIPELINE_STAGES.map((stage, i) => (
        <div key={stage} className="flex items-center gap-1">
          <div
            className={cn(
              "flex flex-col items-center gap-0.5 px-2.5 py-1.5 rounded border",
              statuses[i] === "complete" && "border-emerald-400/30 bg-emerald-400/5",
              statuses[i] === "degraded" && "border-red-400/30 bg-red-400/5",
              statuses[i] === "pending" && "border-subtle bg-surface-elevated",
            )}
          >
            <span className="text-[9px] font-medium text-content-secondary">
              {stage}
            </span>
            <StageIndicator status={statuses[i]} />
          </div>
          {i < PIPELINE_STAGES.length - 1 && (
            <span className="text-[9px] text-content-tertiary">&#9654;</span>
          )}
        </div>
      ))}
    </div>
  );
}

function SchemaTable({
  title,
  schema,
}: {
  title: string;
  schema: Record<string, unknown>;
}) {
  const properties = (schema.properties ?? {}) as Record<
    string,
    { type?: string; description?: string }
  >;
  const required = (schema.required ?? []) as string[];
  const entries = Object.entries(properties);

  if (entries.length === 0) return null;

  return (
    <div className="min-w-0">
      <h4 className="text-[10px] font-medium text-content-secondary mb-1">
        {title}
      </h4>
      <div className="border border-subtle rounded overflow-hidden">
        {entries.map(([name, prop]) => (
          <div
            key={name}
            className="flex items-center gap-2 px-2 py-1 text-[10px] border-b border-subtle last:border-b-0"
          >
            <span className="font-mono text-content-primary flex-1 truncate">
              {name}
            </span>
            <span className="text-content-tertiary shrink-0">
              {prop.type ?? "any"}
            </span>
            {required.includes(name) && (
              <span className="text-[8px] text-amber-500 font-medium shrink-0">
                req
              </span>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

interface CapabilityDetailProps {
  capabilityName: string | null;
  onBack: () => void;
  onOpenPlayground: () => void;
}

export function CapabilityDetail({
  capabilityName,
  onBack,
  onOpenPlayground,
}: CapabilityDetailProps) {
  const { data: capabilities } = useCapabilityList();
  const capability = capabilities?.find((c) => c.name === capabilityName);
  if (!capability) {
    return (
      <div className="flex flex-col items-center justify-center h-full gap-2 text-content-tertiary text-sm">
        <span>Capability not found</span>
        <button
          onClick={onBack}
          className="text-xs text-primary-text hover:underline"
        >
          Back to list
        </button>
      </div>
    );
  }


  return (
    <div className="flex flex-col h-full overflow-hidden">
      <div className="h-[38px] shrink-0 px-3 border-b border-subtle shadow-[0_1px_3px_rgba(0,0,0,0.08)] flex items-center gap-2">
        <button
          onClick={onBack}
          className="p-1 rounded hover:bg-surface-elevated text-content-tertiary hover:text-content-secondary"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
        </button>
        <span className="text-xs font-medium text-content-primary flex-1 truncate">
          {capability.name}
        </span>
        <button
          onClick={onOpenPlayground}
          className="flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded bg-accent text-accent-foreground hover:bg-accent-hover"
        >
          <Play className="h-2.5 w-2.5" />
          Playground
        </button>
      </div>

      <div className="flex-1 overflow-y-auto">
        <PipelineView capability={capability} />

        <div className="border-t border-subtle" />

        <div className="px-4 py-3 space-y-4">
          <div className="flex items-center gap-4 text-[10px]">
            <div className="flex items-center gap-1.5">
              <span className="text-content-tertiary">Status:</span>
              {capability.healthy === true && (
                <span className="text-emerald-400 font-medium">Healthy</span>
              )}
              {capability.healthy === false && (
                <span className="text-red-400 font-medium">Endpoint Down</span>
              )}
              {capability.healthy === null && (
                <span className="text-content-tertiary font-medium">
                  Unknown
                </span>
              )}
            </div>
            <div className="flex items-center gap-1.5">
              <span className="text-content-tertiary">Endpoint:</span>
              <span className="font-mono text-content-secondary">
                {capability.endpoint_name}
              </span>
            </div>
            {capability.updated_at && (
              <span className="text-content-tertiary ml-auto">
                Updated {timeAgo(capability.updated_at)}
              </span>
            )}
          </div>

          {capability.description && (
            <p className="text-[11px] text-content-secondary leading-relaxed">
              {capability.description}
            </p>
          )}

          {capability.eval_metrics && (
            <div>
              <h4 className="text-[10px] font-medium text-content-secondary mb-1.5">
                Metrics
              </h4>
              <div className="flex flex-wrap gap-1.5">
                {Object.entries(capability.eval_metrics).map(([key, value]) => (
                  <div
                    key={key}
                    className="flex flex-col items-center px-2.5 py-1.5 rounded border border-subtle bg-surface-elevated"
                  >
                    <span className="text-[9px] text-content-tertiary">
                      {key}
                    </span>
                    <span className="text-[11px] font-mono font-medium text-content-primary">
                      {typeof value === "number" ? value.toFixed(4) : value}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 gap-3">
            <SchemaTable title="Input Schema" schema={capability.input_schema} />
            <SchemaTable
              title="Output Schema"
              schema={capability.output_schema}
            />
          </div>

          {capability.dataset_ids.length > 0 && (
            <div>
              <h4 className="text-[10px] font-medium text-content-secondary mb-1">
                Training Datasets
              </h4>
              <div className="flex flex-wrap gap-1">
                {capability.dataset_ids.map((dsId) => (
                  <span
                    key={dsId}
                    className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-surface-elevated border border-subtle text-content-tertiary"
                  >
                    {dsId}
                  </span>
                ))}
              </div>
            </div>
          )}

          {capability.instructions && (
            <div>
              <h4 className="text-[10px] font-medium text-content-secondary mb-1">
                Instructions
              </h4>
              <pre className="text-[10px] text-content-tertiary whitespace-pre-wrap font-mono leading-relaxed bg-surface-elevated border border-subtle rounded p-2 max-h-40 overflow-y-auto">
                {capability.instructions}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
