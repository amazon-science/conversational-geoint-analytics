"use client";

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useFangorn } from "@fangorn/react";
import type { WorkspaceType, CreateWorkspaceRequest } from "@fangorn/core";

export function useWorkspaces(type?: WorkspaceType) {
  const client = useFangorn();
  return useQuery({
    queryKey: ["workspaces", type],
    queryFn: () => client.warden.listWorkspaces(type),
    staleTime: 30_000,
  });
}

export function useWorkspace(id: string | null) {
  const client = useFangorn();
  return useQuery({
    queryKey: ["workspace", id],
    queryFn: () => client.warden.getWorkspace(id!),
    enabled: !!id,
  });
}

export function useCreateWorkspace() {
  const client = useFangorn();
  const queryClient = useQueryClient();
  const router = useRouter();

  return useMutation({
    mutationFn: (request: CreateWorkspaceRequest) => client.warden.createWorkspace(request),
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      router.push(`/workspace/${data.workspace.id}`);
    },
  });
}

export function useDeleteWorkspace() {
  const client = useFangorn();
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (workspaceId: string) => client.warden.deleteWorkspace(workspaceId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
    },
  });
}
