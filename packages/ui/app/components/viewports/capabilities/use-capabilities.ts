"use client";

import { useQuery, useMutation } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import { useInvalidateOnRefresh } from "@/hooks/use-invalidate-on-refresh";

const SERVER_ID = "roots-mlops-capabilities";

export const capabilityKeys = {
  all: ["capabilities"] as const,
  list: () => [...capabilityKeys.all, "list"] as const,
};

export interface CapabilityItem {
  id: string;
  name: string;
  endpoint_name: string;
  model_name: string;
  model_ref: string | null;
  description: string;
  instructions: string;
  input_schema: Record<string, unknown>;
  output_schema: Record<string, unknown>;
  dataset_ids: string[];
  kind: "tabular" | "tensor" | "text" | "bytes" | "compute";
  sample_input: Record<string, unknown> | null;
  eval_metrics: Record<string, number> | null;
  healthy: boolean | null;
  created_at: string | null;
  updated_at: string | null;
}

function extractContent(result: unknown): unknown {
  const r = result as Record<string, unknown>;
  const content = r?.content;
  if (!Array.isArray(content)) return null;
  const text = content.find((c: Record<string, unknown>) => c.type === "text");
  if (!text) return null;
  const raw = (text as Record<string, unknown>).text;
  if (typeof raw === "object") return raw;
  if (typeof raw !== "string") return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function useCapabilityList() {
  const client = useFangorn();
  const workspaceId = client.workspace;
  useInvalidateOnRefresh(capabilityKeys.all);

  return useQuery({
    queryKey: [...capabilityKeys.list(), workspaceId],
    queryFn: async (): Promise<CapabilityItem[]> => {
      // Gateway failures propagate so CapabilityList shows its error state
      // rather than "No capabilities registered".
      const result = await client.gateway.invokeTool(
        SERVER_ID,
        "ListCapabilities",
        {},
      );
      if ((result as any).is_error) {
        throw new Error(
          (result as any).error_message || "Failed to list capabilities",
        );
      }
      const data = extractContent(result);
      if (Array.isArray(data)) return data;
      return [];
    },
    enabled: !!workspaceId,
    staleTime: 1000 * 15,
    refetchInterval: 1000 * 15,
  });
}

export function useInvokeCapability() {
  const client = useFangorn();

  return useMutation({
    mutationFn: async ({
      name,
      args,
    }: {
      name: string;
      args: Record<string, unknown>;
    }) => {
      const result = await client.gateway.invokeTool(SERVER_ID, name, args);
      if ((result as any).is_error) {
        throw new Error(
          (result as any).error_message || "Capability invocation failed",
        );
      }
      const parsed = extractContent(result);
      if (parsed !== null) return parsed;
      // extractContent couldn't parse — return raw text for visibility
      const content = (result as any)?.content;
      if (Array.isArray(content) && content[0]?.text) {
        return { raw: content[0].text };
      }
      return { raw: JSON.stringify(result) };
    },
  });
}

