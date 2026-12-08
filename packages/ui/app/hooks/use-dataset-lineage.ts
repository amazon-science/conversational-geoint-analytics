"use client";

import { useQuery } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import type { LineageGraphResponse } from "@fangorn/core";

export function useDatasetLineage(
    datasetId: string | null,
    options?: {
        direction?: "ancestors" | "descendants" | "both";
        depth?: number;
    },
) {
    const client = useFangorn();

    return useQuery<LineageGraphResponse>({
        queryKey: ["dataset-lineage", datasetId, options?.direction, options?.depth],
        queryFn: () => client.xylem.getDatasetLineage(datasetId!, options),
        enabled: !!datasetId,
        staleTime: 30_000,
    });
}
