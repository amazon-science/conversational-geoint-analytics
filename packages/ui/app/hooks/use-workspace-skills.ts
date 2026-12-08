"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import type { WorkspaceSkillCreate, WorkspaceSkillPatch } from "@fangorn/core";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";

/**
 * Workspace skill hooks, the data layer behind the workspace Skills pane.
 *
 * The routes take the workspace from the request context (the client's active
 * workspace header), so the cache is keyed on the active workspace: switching
 * workspaces never shows one workspace's skills in another. Reads need the
 * workspace `read` scope; writes need `manage`, which the list's `can_manage`
 * reports so the pane offers writes only to those who may make them.
 */

type Client = ReturnType<typeof useFangorn>;

const ROOT_KEY = "workspace-skills";

function useSkillsKey() {
    const workspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);
    return [ROOT_KEY, workspaceId] as const;
}

export function useWorkspaceSkills() {
    const client = useFangorn();
    const queryKey = useSkillsKey();
    return useQuery({
        queryKey,
        queryFn: () => client.entmoot.listWorkspaceSkills(),
        enabled: queryKey[1] !== null,
        staleTime: 30_000,
    });
}

/**
 * A write that re-fetches the list once settled, success or 409 alike, and is
 * never retried: a blind retry is the clobber the revision guards against.
 */
function useWrite<A, R>(write: (client: Client, args: A) => Promise<R>) {
    const client = useFangorn();
    const queryClient = useQueryClient();
    const queryKey = useSkillsKey();
    return useMutation({
        mutationFn: (args: A) => write(client, args),
        onSettled: () => queryClient.invalidateQueries({ queryKey }),
    });
}

export const useCreateWorkspaceSkill = () =>
    useWrite((client, skill: WorkspaceSkillCreate) =>
        client.entmoot.createWorkspaceSkill(skill),
    );

export const useUpdateWorkspaceSkill = () =>
    useWrite(
        (client, { name, patch }: { name: string; patch: WorkspaceSkillPatch }) =>
            client.entmoot.updateWorkspaceSkill(name, patch),
    );

export const useDeleteWorkspaceSkill = () =>
    useWrite((client, name: string) => client.entmoot.deleteWorkspaceSkill(name));
