/**
 * Contract under test — hooks/use-workspace-members.ts
 *
 * useWorkspaceMembers(workspaceId):
 *   - query keyed ["workspace-members", workspaceId] resolving
 *     client.warden.listMembers(workspaceId)
 *   - disabled (no fetch) when workspaceId is null
 *
 * useAddMember(workspaceId):
 *   - mutation calling client.warden.addMember(workspaceId, request)
 *   - on success, invalidates ["workspace-members", workspaceId] so the
 *     member list refetches
 *   - propagates errors (no invalidation on failure)
 *
 * useUpdateMemberRole(workspaceId):
 *   - mutation calling client.warden.updateMemberRole(workspaceId, userId,
 *     request); invalidates the member list on success
 *
 * useRemoveMember(workspaceId):
 *   - mutation calling client.warden.removeMember(workspaceId, userId);
 *     invalidates the member list on success
 */
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

const mockListMembers = jest.fn();
const mockAddMember = jest.fn();
const mockUpdateMemberRole = jest.fn();
const mockRemoveMember = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    warden: {
      listMembers: (...args: unknown[]) => mockListMembers(...args),
      addMember: (...args: unknown[]) => mockAddMember(...args),
      updateMemberRole: (...args: unknown[]) => mockUpdateMemberRole(...args),
      removeMember: (...args: unknown[]) => mockRemoveMember(...args),
    },
  }),
}));

import {
  useWorkspaceMembers,
  useAddMember,
  useUpdateMemberRole,
  useRemoveMember,
} from "@/hooks/use-workspace-members";

const WS = "ws-123";

const memberA = { user_id: "u-1", role: "owner" };
const memberB = { user_id: "u-2", role: "viewer" };

function createClientAndWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: Infinity },
      mutations: { retry: false },
    },
  });
  function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  }
  return { queryClient, Wrapper };
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("useWorkspaceMembers", () => {
  it("fetches the member list for a workspace", async () => {
    mockListMembers.mockResolvedValue([memberA, memberB]);
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useWorkspaceMembers(WS), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([memberA, memberB]);
    expect(mockListMembers).toHaveBeenCalledWith(WS);
  });

  it("does not fetch when workspaceId is null", () => {
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useWorkspaceMembers(null), {
      wrapper: Wrapper,
    });

    expect(result.current.fetchStatus).toBe("idle");
    expect(result.current.data).toBeUndefined();
    expect(mockListMembers).not.toHaveBeenCalled();
  });

  it("propagates list errors", async () => {
    mockListMembers.mockRejectedValue(new Error("403 Forbidden"));
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useWorkspaceMembers(WS), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe("403 Forbidden");
  });
});

/**
 * Renders the member list plus the given mutation hook against a shared
 * QueryClient, so invalidation behavior is observed through an actual
 * refetch of the list (user-visible effect), not internals.
 */
function renderListAndMutation<T>(useMutationHook: () => T) {
  const { queryClient, Wrapper } = createClientAndWrapper();
  const rendered = renderHook(
    () => ({
      list: useWorkspaceMembers(WS),
      mutation: useMutationHook(),
    }),
    { wrapper: Wrapper },
  );
  return { ...rendered, queryClient };
}

describe("useAddMember", () => {
  it("adds a member and refetches the member list", async () => {
    mockListMembers.mockResolvedValueOnce([memberA]);
    mockAddMember.mockResolvedValue({ ...memberB });
    const { result } = renderListAndMutation(() => useAddMember(WS));

    await waitFor(() => expect(result.current.list.isSuccess).toBe(true));
    expect(result.current.list.data).toEqual([memberA]);

    mockListMembers.mockResolvedValueOnce([memberA, memberB]);
    const request = { user_id: "u-2", role: "viewer" };
    result.current.mutation.mutate(request as never);

    await waitFor(() => expect(result.current.mutation.isSuccess).toBe(true));
    expect(mockAddMember).toHaveBeenCalledWith(WS, request);

    // Invalidation triggers a refetch that surfaces the new member
    await waitFor(() =>
      expect(result.current.list.data).toEqual([memberA, memberB]),
    );
    expect(mockListMembers).toHaveBeenCalledTimes(2);
  });

  it("does not refetch the list when adding fails", async () => {
    mockListMembers.mockResolvedValue([memberA]);
    mockAddMember.mockRejectedValue(new Error("409 Conflict"));
    const { result } = renderListAndMutation(() => useAddMember(WS));

    await waitFor(() => expect(result.current.list.isSuccess).toBe(true));
    result.current.mutation.mutate({ user_id: "u-2", role: "viewer" } as never);

    await waitFor(() => expect(result.current.mutation.isError).toBe(true));
    expect((result.current.mutation.error as Error).message).toBe(
      "409 Conflict",
    );
    expect(mockListMembers).toHaveBeenCalledTimes(1);
  });
});

describe("useUpdateMemberRole", () => {
  it("updates a member role and refetches the member list", async () => {
    mockListMembers.mockResolvedValueOnce([memberA, memberB]);
    mockUpdateMemberRole.mockResolvedValue({ ...memberB, role: "member" });
    const { result } = renderListAndMutation(() => useUpdateMemberRole(WS));

    await waitFor(() => expect(result.current.list.isSuccess).toBe(true));

    const updated = { ...memberB, role: "member" };
    mockListMembers.mockResolvedValueOnce([memberA, updated]);
    const request = { role: "member" };
    result.current.mutation.mutate({ userId: "u-2", request } as never);

    await waitFor(() => expect(result.current.mutation.isSuccess).toBe(true));
    expect(mockUpdateMemberRole).toHaveBeenCalledWith(WS, "u-2", request);
    await waitFor(() =>
      expect(result.current.list.data).toEqual([memberA, updated]),
    );
  });

  it("propagates role-update errors without refetching", async () => {
    mockListMembers.mockResolvedValue([memberA, memberB]);
    mockUpdateMemberRole.mockRejectedValue(new Error("cannot demote owner"));
    const { result } = renderListAndMutation(() => useUpdateMemberRole(WS));

    await waitFor(() => expect(result.current.list.isSuccess).toBe(true));
    result.current.mutation.mutate({
      userId: "u-1",
      request: { role: "viewer" },
    } as never);

    await waitFor(() => expect(result.current.mutation.isError).toBe(true));
    expect((result.current.mutation.error as Error).message).toBe(
      "cannot demote owner",
    );
    expect(mockListMembers).toHaveBeenCalledTimes(1);
  });
});

describe("useRemoveMember", () => {
  it("removes a member and refetches the member list", async () => {
    mockListMembers.mockResolvedValueOnce([memberA, memberB]);
    mockRemoveMember.mockResolvedValue(undefined);
    const { result } = renderListAndMutation(() => useRemoveMember(WS));

    await waitFor(() => expect(result.current.list.isSuccess).toBe(true));

    mockListMembers.mockResolvedValueOnce([memberA]);
    result.current.mutation.mutate("u-2");

    await waitFor(() => expect(result.current.mutation.isSuccess).toBe(true));
    expect(mockRemoveMember).toHaveBeenCalledWith(WS, "u-2");
    await waitFor(() => expect(result.current.list.data).toEqual([memberA]));
  });

  it("propagates removal errors without refetching", async () => {
    mockListMembers.mockResolvedValue([memberA, memberB]);
    mockRemoveMember.mockRejectedValue(new Error("500 Internal Server Error"));
    const { result } = renderListAndMutation(() => useRemoveMember(WS));

    await waitFor(() => expect(result.current.list.isSuccess).toBe(true));
    result.current.mutation.mutate("u-2");

    await waitFor(() => expect(result.current.mutation.isError).toBe(true));
    expect(mockListMembers).toHaveBeenCalledTimes(1);
    expect(result.current.list.data).toEqual([memberA, memberB]);
  });
});
