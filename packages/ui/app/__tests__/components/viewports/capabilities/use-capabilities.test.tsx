/**
 * use-capabilities contract (components/viewports/capabilities/use-capabilities.ts)
 *
 * capabilityKeys — react-query key factory:
 *   all = ["capabilities"], list() = ["capabilities", "list"].
 *
 * useCapabilityList() — lists deployed capabilities:
 * 1. Calls client.gateway.invokeTool("roots-mlops-capabilities",
 *    "ListCapabilities", {}) and parses the MCP-style result: the first
 *    content entry with type === "text" carries a JSON string (or an
 *    already-parsed object) which must be an array of CapabilityItem.
 * 2. Returns [] when the content is not an array / has no text entry, the
 *    text is malformed JSON, or the parsed payload is not an array.
 * 2a. Errors when the tool result has is_error (with its error_message) or
 *    the gateway call rejects, so the list can show an outage.
 * 2b. Does not call the gateway until the client has a workspace.
 * 3. Invalidates on the "fangorn:refresh-datasets" window event (via
 *    useInvalidateOnRefresh) so a fresh list is refetched.
 *
 * useInvokeCapability() — mutation to invoke a capability by tool name:
 * 4. Calls invokeTool("roots-mlops-capabilities", name, args) and resolves with
 *    the parsed JSON content.
 * 5. Rejects with Error(error_message || "Capability invocation failed")
 *    when the result has is_error.
 * 6. When the content text cannot be parsed as JSON, resolves with
 *    { raw: <text> }; when there is no content array at all, resolves with
 *    { raw: JSON.stringify(result) }.
 */

import React from "react";
import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  capabilityKeys,
  useCapabilityList,
  useInvokeCapability,
} from "@/components/viewports/capabilities/use-capabilities";

// --- SDK client boundary mock (network) --------------------------------------

const mockInvokeTool = jest.fn();

const mockClient: { workspace: string | null; gateway: unknown } = {
  workspace: "ws-1",
  gateway: {
    invokeTool: (...args: unknown[]) => mockInvokeTool(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  }
  return Wrapper;
}

const capA = { id: "cap-a", name: "vessel-classifier", healthy: true };
const capB = { id: "cap-b", name: "port-forecaster", healthy: false };

function textResult(payload: unknown) {
  return {
    content: [
      { type: "image", data: "..." },
      { type: "text", text: JSON.stringify(payload) },
    ],
  };
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("capabilityKeys", () => {
  it("builds hierarchical query keys", () => {
    expect(capabilityKeys.all).toEqual(["capabilities"]);
    expect(capabilityKeys.list()).toEqual(["capabilities", "list"]);
  });
});

describe("useCapabilityList", () => {
  it("invokes ListCapabilities on roots-mlops-capabilities and returns the parsed array", async () => {
    mockInvokeTool.mockResolvedValue(textResult([capA, capB]));

    const { result } = renderHook(() => useCapabilityList(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([capA, capB]);
    expect(mockInvokeTool).toHaveBeenCalledWith(
      "roots-mlops-capabilities",
      "ListCapabilities",
      {},
    );
  });

  it("accepts already-parsed (object) text content", async () => {
    mockInvokeTool.mockResolvedValue({
      content: [{ type: "text", text: [capA] }],
    });

    const { result } = renderHook(() => useCapabilityList(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([capA]);
  });

  it.each([
    ["missing content array", { content: "nope" }],
    ["no text entry", { content: [{ type: "image", data: "x" }] }],
    ["malformed JSON text", { content: [{ type: "text", text: "{oops" }] }],
    ["non-string non-object text", { content: [{ type: "text", text: 42 }] }],
    ["non-array payload", textResult({ not: "an array" })],
  ])("returns [] for %s", async (_label, resp) => {
    mockInvokeTool.mockResolvedValue(resp);

    const { result } = renderHook(() => useCapabilityList(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([]);
  });

  it("surfaces the gateway rejection as the query error", async () => {
    mockInvokeTool.mockRejectedValue(new Error("gateway down"));

    const { result } = renderHook(() => useCapabilityList(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe("gateway down");
    expect(result.current.data).toBeUndefined();
  });

  it("surfaces an is_error tool result as the query error", async () => {
    mockInvokeTool.mockResolvedValue({
      is_error: true,
      error_message: "registry unavailable",
      content: [],
    });

    const { result } = renderHook(() => useCapabilityList(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe(
      "registry unavailable",
    );
  });

  it("does not call the gateway before a workspace is selected", async () => {
    mockClient.workspace = null;
    try {
      const { result } = renderHook(() => useCapabilityList(), {
        wrapper: createWrapper(),
      });

      await act(async () => {});
      expect(mockInvokeTool).not.toHaveBeenCalled();
      expect(result.current.fetchStatus).toBe("idle");
    } finally {
      mockClient.workspace = "ws-1";
    }
  });

  it("refetches when the fangorn:refresh-datasets event fires", async () => {
    mockInvokeTool.mockResolvedValue(textResult([capA]));

    const { result } = renderHook(() => useCapabilityList(), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([capA]);

    mockInvokeTool.mockResolvedValue(textResult([capA, capB]));
    act(() => {
      window.dispatchEvent(new Event("fangorn:refresh-datasets"));
    });

    await waitFor(() => expect(result.current.data).toEqual([capA, capB]));
  });
});

describe("useInvokeCapability", () => {
  it("invokes the named tool with args and resolves with the parsed content", async () => {
    mockInvokeTool.mockResolvedValue(textResult({ prediction: "cargo" }));

    const { result } = renderHook(() => useInvokeCapability(), {
      wrapper: createWrapper(),
    });

    let resolved: unknown;
    await act(async () => {
      resolved = await result.current.mutateAsync({
        name: "vessel-classifier",
        args: { mmsi: "123" },
      });
    });

    expect(resolved).toEqual({ prediction: "cargo" });
    expect(mockInvokeTool).toHaveBeenCalledWith(
      "roots-mlops-capabilities",
      "vessel-classifier",
      { mmsi: "123" },
    );
  });

  it("rejects with the server error message on is_error results", async () => {
    mockInvokeTool.mockResolvedValue({
      is_error: true,
      error_message: "endpoint cold",
    });

    const { result } = renderHook(() => useInvokeCapability(), {
      wrapper: createWrapper(),
    });

    await expect(
      act(() =>
        result.current.mutateAsync({ name: "vessel-classifier", args: {} }),
      ),
    ).rejects.toThrow("endpoint cold");
  });

  it("rejects with a generic message when is_error carries no error_message", async () => {
    mockInvokeTool.mockResolvedValue({ is_error: true });

    const { result } = renderHook(() => useInvokeCapability(), {
      wrapper: createWrapper(),
    });

    await expect(
      act(() =>
        result.current.mutateAsync({ name: "vessel-classifier", args: {} }),
      ),
    ).rejects.toThrow("Capability invocation failed");
  });

  it("wraps unparseable text content as { raw: <text> }", async () => {
    mockInvokeTool.mockResolvedValue({
      content: [{ type: "text", text: "plain words, not JSON" }],
    });

    const { result } = renderHook(() => useInvokeCapability(), {
      wrapper: createWrapper(),
    });

    let resolved: unknown;
    await act(async () => {
      resolved = await result.current.mutateAsync({ name: "x", args: {} });
    });

    expect(resolved).toEqual({ raw: "plain words, not JSON" });
  });

  it("stringifies the whole result when there is no content array", async () => {
    mockInvokeTool.mockResolvedValue({ status: "weird" });

    const { result } = renderHook(() => useInvokeCapability(), {
      wrapper: createWrapper(),
    });

    let resolved: unknown;
    await act(async () => {
      resolved = await result.current.mutateAsync({ name: "x", args: {} });
    });

    expect(resolved).toEqual({ raw: JSON.stringify({ status: "weird" }) });
  });
});
