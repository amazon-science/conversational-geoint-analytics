import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import {
  useWorkspaces,
  useWorkspace,
  useCreateWorkspace,
  useDeleteWorkspace,
} from "@/hooks/use-workspaces";

// Mock SDK client methods
const mockListWorkspaces = jest.fn();
const mockCreateWorkspace = jest.fn();
const mockGetWorkspace = jest.fn();
const mockDeleteWorkspace = jest.fn();

const mockClient = {
  warden: {
    listWorkspaces: (...args: unknown[]) => mockListWorkspaces(...args),
    createWorkspace: (...args: unknown[]) => mockCreateWorkspace(...args),
    getWorkspace: (...args: unknown[]) => mockGetWorkspace(...args),
    deleteWorkspace: (...args: unknown[]) => mockDeleteWorkspace(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

// Mock next/navigation
const mockPush = jest.fn();
jest.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
}));

const mockWorkspaceSummary = {
  id: "ws-abc123",
  name: "Test Workspace",
  role: "owner" as const,
  member_count: 3,
  created_at: "2026-03-20T00:00:00Z",
};

const mockWorkspace = {
  id: "ws-abc123",
  name: "Test Workspace",
  workspace_type: "team" as const,
  owner_id: "user-1",
  created_at: "2026-03-20T00:00:00Z",
  archived_at: null,
  settings: {},
};

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  };
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("useWorkspaces", () => {
  it("fetches workspace list", async () => {
    mockListWorkspaces.mockResolvedValueOnce({
      items: [mockWorkspaceSummary],
      next_cursor: null,
      has_more: false,
    });

    const { result } = renderHook(() => useWorkspaces(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(result.current.data?.items).toHaveLength(1);
    expect(result.current.data?.items[0].name).toBe("Test Workspace");
    expect(mockListWorkspaces).toHaveBeenCalledWith(undefined);
  });

  it("passes workspace type filter", async () => {
    mockListWorkspaces.mockResolvedValueOnce({
      items: [],
      next_cursor: null,
      has_more: false,
    });

    const { result } = renderHook(() => useWorkspaces("personal"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockListWorkspaces).toHaveBeenCalledWith("personal");
  });
});

describe("useWorkspace", () => {
  it("fetches a single workspace by id", async () => {
    mockGetWorkspace.mockResolvedValueOnce(mockWorkspace);

    const { result } = renderHook(() => useWorkspace("ws-abc123"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(result.current.data?.name).toBe("Test Workspace");
    expect(mockGetWorkspace).toHaveBeenCalledWith("ws-abc123");
  });

  it("does not fetch when id is null", () => {
    const { result } = renderHook(() => useWorkspace(null), {
      wrapper: createWrapper(),
    });

    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetWorkspace).not.toHaveBeenCalled();
  });
});

describe("useCreateWorkspace", () => {
  it("creates workspace and navigates on success", async () => {
    mockCreateWorkspace.mockResolvedValueOnce({ workspace: mockWorkspace });

    const { result } = renderHook(() => useCreateWorkspace(), {
      wrapper: createWrapper(),
    });

    result.current.mutate({ name: "New WS", workspace_type: "team" });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockCreateWorkspace).toHaveBeenCalledWith({
      name: "New WS",
      workspace_type: "team",
    });
    expect(mockPush).toHaveBeenCalledWith("/workspace/ws-abc123");
  });
});

describe("useDeleteWorkspace", () => {
  it("deletes workspace", async () => {
    mockDeleteWorkspace.mockResolvedValueOnce(undefined);

    const { result } = renderHook(() => useDeleteWorkspace(), {
      wrapper: createWrapper(),
    });

    result.current.mutate("ws-abc123");

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockDeleteWorkspace).toHaveBeenCalledWith("ws-abc123");
  });
});
