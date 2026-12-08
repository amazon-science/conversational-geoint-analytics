"use client";

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import type { AddMemberRequest, UpdateMemberRoleRequest } from "@fangorn/core";

export function useWorkspaceMembers(workspaceId: string | null) {
  const client = useFangorn();
  return useQuery({
    queryKey: ["workspace-members", workspaceId],
    queryFn: () => client.warden.listMembers(workspaceId!),
    enabled: !!workspaceId,
  });
}

export function useAddMember(workspaceId: string | null) {
  const client = useFangorn();
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (request: AddMemberRequest) =>
      client.warden.addMember(workspaceId!, request),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: ["workspace-members", workspaceId],
      });
    },
  });
}

export function useUpdateMemberRole(workspaceId: string | null) {
  const client = useFangorn();
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      userId,
      request,
    }: {
      userId: string;
      request: UpdateMemberRoleRequest;
    }) => client.warden.updateMemberRole(workspaceId!, userId, request),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: ["workspace-members", workspaceId],
      });
    },
  });
}

export function useRemoveMember(workspaceId: string | null) {
  const client = useFangorn();
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (userId: string) =>
      client.warden.removeMember(workspaceId!, userId),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: ["workspace-members", workspaceId],
      });
    },
  });
}
