"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import type {
    ContextBlockCreate,
    ContextBlockPatch,
    SkillCreate,
    SkillPatch,
    SkillReset,
    SystemPromptReset,
    SystemPromptUpdate,
} from "@fangorn/core";

/**
 * Platform agent-context hooks, the data layer behind the Skills, Context and
 * System Prompt viewports. Every route is platform-admin gated server-side, so
 * callers mount these only behind `can('platform:admin')`.
 */

type Client = ReturnType<typeof useFangorn>;

const SKILLS_KEY = ["agent-context-admin", "skills"];
const CONTEXT_BLOCKS_KEY = ["agent-context-admin", "context-blocks"];
const SYSTEM_PROMPT_KEY = ["agent-context-admin", "system-prompt"];

function useList<T>(queryKey: string[], list: (client: Client) => Promise<T>) {
    const client = useFangorn();
    return useQuery({
        queryKey,
        queryFn: () => list(client),
        staleTime: 30_000,
    });
}

/**
 * A write that re-fetches its list once settled, success or 409 alike, and is
 * never retried: a blind retry is the clobber the revision guards against.
 */
function useWrite<A, R>(
    queryKey: string[],
    write: (client: Client, args: A) => Promise<R>,
) {
    const client = useFangorn();
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: (args: A) => write(client, args),
        onSettled: () => queryClient.invalidateQueries({ queryKey }),
    });
}

export const useSkills = () =>
    useList(SKILLS_KEY, (client) => client.entmoot.listSkills());

export const useCreateSkill = () =>
    useWrite(SKILLS_KEY, (client, skill: SkillCreate) =>
        client.entmoot.createSkill(skill),
    );

export const useUpdateSkill = () =>
    useWrite(
        SKILLS_KEY,
        (client, { name, patch }: { name: string; patch: SkillPatch }) =>
            client.entmoot.updateSkill(name, patch),
    );

export const useResetSkill = () =>
    useWrite(
        SKILLS_KEY,
        (client, { name, reset }: { name: string; reset: SkillReset }) =>
            client.entmoot.resetSkill(name, reset),
    );

export const useDeleteSkill = () =>
    useWrite(SKILLS_KEY, (client, name: string) =>
        client.entmoot.deleteSkill(name),
    );

export const useContextBlocks = () =>
    useList(CONTEXT_BLOCKS_KEY, (client) => client.entmoot.listContextBlocks());

export const useCreateContextBlock = () =>
    useWrite(CONTEXT_BLOCKS_KEY, (client, block: ContextBlockCreate) =>
        client.entmoot.createContextBlock(block),
    );

export const useUpdateContextBlock = () =>
    useWrite(
        CONTEXT_BLOCKS_KEY,
        (client, { id, patch }: { id: string; patch: ContextBlockPatch }) =>
            client.entmoot.updateContextBlock(id, patch),
    );

export const useDeleteContextBlock = () =>
    useWrite(CONTEXT_BLOCKS_KEY, (client, id: string) =>
        client.entmoot.deleteContextBlock(id),
    );

export const useSystemPrompt = () =>
    useList(SYSTEM_PROMPT_KEY, (client) => client.entmoot.getSystemPrompt());

export const useUpdateSystemPrompt = () =>
    useWrite(SYSTEM_PROMPT_KEY, (client, update: SystemPromptUpdate) =>
        client.entmoot.updateSystemPrompt(update),
    );

export const useResetSystemPrompt = () =>
    useWrite(SYSTEM_PROMPT_KEY, (client, reset: SystemPromptReset) =>
        client.entmoot.resetSystemPrompt(reset),
    );
