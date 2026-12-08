"use client";

import { useState, useCallback, useMemo } from "react";
import { ArrowLeft, Send, RotateCcw } from "lucide-react";
import { useCapabilityList, useInvokeCapability } from "./use-capabilities";
import { cn } from "@/lib/utils";

function coerceValue(value: string, type: string): unknown {
  if (type === "number" || type === "integer") {
    const n = Number(value);
    return isNaN(n) ? value : n;
  }
  if (type === "boolean") return value === "true";
  if (type === "array" || type === "object") {
    try {
      return JSON.parse(value);
    } catch {
      return value;
    }
  }
  return value;
}

function buildFormValues(
  properties: Record<string, { type?: string; default?: unknown }>,
  sampleInput: Record<string, unknown> | null,
): Record<string, string> {
  const values: Record<string, string> = {};
  for (const [key, prop] of Object.entries(properties)) {
    const sample = sampleInput?.[key];
    if (sample !== undefined && sample !== null) {
      values[key] =
        typeof sample === "object" ? JSON.stringify(sample) : String(sample);
    } else if (prop.default !== undefined) {
      values[key] = String(prop.default);
    } else {
      values[key] = "";
    }
  }
  return values;
}

interface PlaygroundFormProps {
  capability: {
    name: string;
    input_schema: Record<string, unknown>;
    sample_input: Record<string, unknown> | null;
  };
  onBack: () => void;
}

function PlaygroundForm({ capability, onBack }: PlaygroundFormProps) {
  const invoke = useInvokeCapability();

  const properties = useMemo(
    () =>
      (capability.input_schema?.properties ?? {}) as Record<
        string,
        { type?: string; description?: string; default?: unknown }
      >,
    [capability.input_schema?.properties],
  );

  const entries = useMemo(() => Object.entries(properties), [properties]);

  const [formValues, setFormValues] = useState<Record<string, string>>(() =>
    buildFormValues(properties, capability.sample_input),
  );

  const [response, setResponse] = useState<{
    data: unknown;
    elapsed: number;
    success: boolean;
  } | null>(null);

  const fillSample = useCallback(() => {
    if (!capability.sample_input) return;
    setFormValues(buildFormValues(properties, capability.sample_input));
  }, [capability.sample_input, properties]);

  const clearForm = useCallback(() => {
    const empty: Record<string, string> = {};
    for (const key of Object.keys(properties)) {
      empty[key] = "";
    }
    setFormValues(empty);
    setResponse(null);
  }, [properties]);

  const handleSubmit = useCallback(async () => {
    const args: Record<string, unknown> = {};
    for (const [key, prop] of entries) {
      const raw = formValues[key];
      if (raw !== "") {
        args[key] = coerceValue(raw, prop.type ?? "string");
      }
    }
    const start = performance.now();
    try {
      const result = await invoke.mutateAsync({
        name: capability.name,
        args,
      });
      setResponse({
        data: result,
        elapsed: Math.round(performance.now() - start),
        success: true,
      });
    } catch (err) {
      setResponse({
        data: { error: err instanceof Error ? err.message : String(err) },
        elapsed: Math.round(performance.now() - start),
        success: false,
      });
    }
  }, [capability.name, entries, formValues, invoke]);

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
          <span className="text-content-tertiary font-normal ml-1.5">
            Playground
          </span>
        </span>
      </div>

      <div className="flex-1 overflow-y-auto px-4 py-3 space-y-4">
        <div>
          <div className="flex items-center justify-between mb-2">
            <h4 className="text-[10px] font-medium text-content-secondary">
              Input
            </h4>
            <div className="flex items-center gap-2">
              {capability.sample_input && (
                <button
                  onClick={fillSample}
                  className="text-[9px] text-primary-text hover:underline"
                >
                  Use sample data
                </button>
              )}
              <button
                onClick={clearForm}
                className="flex items-center gap-0.5 text-[9px] text-content-tertiary hover:text-content-secondary"
              >
                <RotateCcw className="h-2.5 w-2.5" />
                Clear
              </button>
            </div>
          </div>
          {entries.length === 0 ? (
            <div className="text-[10px] text-content-tertiary italic py-2">
              No input schema defined
            </div>
          ) : (
            <div className="border border-subtle rounded overflow-hidden">
              {entries.map(([key, prop]) => (
                <div
                  key={key}
                  className="flex items-center border-b border-subtle last:border-b-0"
                >
                  <label className="w-32 shrink-0 px-2 py-1.5 text-[10px] font-mono text-content-secondary bg-surface-elevated border-r border-subtle">
                    {key}
                    <span className="text-[8px] text-content-tertiary ml-1">
                      {prop.type ?? ""}
                    </span>
                  </label>
                  <input
                    type={
                      prop.type === "number" || prop.type === "integer"
                        ? "number"
                        : "text"
                    }
                    step={prop.type === "number" ? "any" : undefined}
                    value={formValues[key] ?? ""}
                    onChange={(e) =>
                      setFormValues((prev) => ({
                        ...prev,
                        [key]: e.target.value,
                      }))
                    }
                    placeholder={prop.description ?? ""}
                    className="flex-1 px-2 py-1.5 text-[10px] font-mono bg-transparent focus:outline-none text-content-primary placeholder:text-content-tertiary"
                  />
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="flex justify-end">
          <button
            onClick={handleSubmit}
            disabled={invoke.isPending || entries.length === 0}
            className={cn(
              "flex items-center gap-1.5 px-3 py-1.5 text-[10px] font-medium rounded",
              invoke.isPending
                ? "bg-accent/50 text-white/70 cursor-wait"
                : "bg-accent text-accent-foreground hover:bg-accent-hover",
              entries.length === 0 && "opacity-50 cursor-not-allowed",
            )}
          >
            <Send className="h-3 w-3" />
            {invoke.isPending ? "Sending..." : "Send Prediction"}
          </button>
        </div>

        {response && (
          <div>
            <div className="flex items-center gap-2 mb-1">
              <h4 className="text-[10px] font-medium text-content-secondary">
                Response
              </h4>
              <span
                className={cn(
                  "text-[9px] px-1.5 py-0.5 rounded-full font-medium",
                  response.success
                    ? "bg-emerald-400/10 text-emerald-500"
                    : "bg-red-400/10 text-red-500",
                )}
              >
                {response.success ? "OK" : "Error"}
              </span>
              <span className="text-[9px] text-content-tertiary">
                {response.elapsed}ms
              </span>
            </div>
            <pre
              className={cn(
                "text-[10px] font-mono bg-surface-elevated border rounded p-3 overflow-x-auto max-h-60 overflow-y-auto whitespace-pre-wrap",
                response.success
                  ? "text-content-primary border-subtle"
                  : "text-red-400 border-red-400/20",
              )}
            >
              {JSON.stringify(response.data, null, 2)}
            </pre>
          </div>
        )}
      </div>
    </div>
  );
}

interface CapabilityPlaygroundProps {
  capabilityName: string | null;
  onBack: () => void;
}

export function CapabilityPlayground({
  capabilityName,
  onBack,
}: CapabilityPlaygroundProps) {
  const { data: capabilities } = useCapabilityList();
  const capability = capabilities?.find((c) => c.name === capabilityName);

  if (!capability) {
    return (
      <div className="flex items-center justify-center h-full text-content-tertiary text-sm">
        Capability not found
      </div>
    );
  }

  // key={capability.name} forces remount when switching capabilities,
  // which correctly resets form state from the new capability's schema.
  return (
    <PlaygroundForm
      key={capability.name}
      capability={capability}
      onBack={onBack}
    />
  );
}
