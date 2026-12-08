"use client";

import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";

/**
 * Invalidates the given query keys when the "fangorn:refresh-datasets"
 * custom event fires. This event is dispatched after tool calls that
 * create workspace objects (plans, datasets, etc.).
 */
export function useInvalidateOnRefresh(queryKey: readonly unknown[]) {
  const queryClient = useQueryClient();

  useEffect(() => {
    const handler = () => {
      queryClient.invalidateQueries({ queryKey });
    };
    window.addEventListener("fangorn:refresh-datasets", handler);
    return () => window.removeEventListener("fangorn:refresh-datasets", handler);
  }, [queryClient, queryKey]);
}
