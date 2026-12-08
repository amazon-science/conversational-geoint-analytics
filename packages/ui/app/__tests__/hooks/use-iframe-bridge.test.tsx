import { renderHook, act } from "@testing-library/react";

const mockSetViewportState = jest.fn();
jest.mock("@/lib/store/viewport-slice", () => ({
  useViewportStore: (selector: (s: any) => any) =>
    selector({ setViewportState: mockSetViewportState }),
}));

import { useIFrameBridge } from "@/hooks/use-iframe-bridge";

function createIframeRef(contentWindow?: Window | null) {
  return {
    current: contentWindow !== undefined
      ? ({ contentWindow } as unknown as HTMLIFrameElement)
      : null,
  };
}

function makeOptions(overrides: Partial<Parameters<typeof useIFrameBridge>[0]> = {}) {
  return {
    viewportId: "test-vp",
    url: "https://grafana.internal/d/abc",
    allowedOrigins: ["https://grafana.internal"],
    bridgeEnabled: true,
    iframeRef: createIframeRef({ postMessage: jest.fn() } as unknown as Window),
    ...overrides,
  };
}

function dispatchMessage(origin: string, data: unknown) {
  const event = new MessageEvent("message", { origin, data });
  window.dispatchEvent(event);
}

describe("useIFrameBridge", () => {
  beforeEach(() => {
    mockSetViewportState.mockClear();
  });

  describe("origin gating", () => {
    it("accepts messages from allowed origin", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        dispatchMessage("https://grafana.internal", {
          type: "fangorn:context",
          payload: { url: "https://g.internal/d/1", title: "Dashboard" },
        });
      });
      expect(mockSetViewportState).toHaveBeenCalledWith("test-vp", {
        lastContext: expect.objectContaining({ title: "Dashboard" }),
      });
    });

    it("accepts messages from allowed subdomain", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        dispatchMessage("https://dashboards.grafana.internal", {
          type: "fangorn:context",
          payload: { url: "https://x.com", title: "Sub" },
        });
      });
      expect(mockSetViewportState).toHaveBeenCalled();
    });

    it("rejects messages from disallowed origin", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        dispatchMessage("https://evil.com", {
          type: "fangorn:context",
          payload: { url: "https://evil.com", title: "Evil" },
        });
      });
      expect(mockSetViewportState).not.toHaveBeenCalled();
    });

    it("rejects messages from prefix-overlap origin", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        dispatchMessage("https://evil-grafana.internal", {
          type: "fangorn:context",
          payload: { url: "x", title: "x" },
        });
      });
      expect(mockSetViewportState).not.toHaveBeenCalled();
    });

    it("rejects all messages when allowedOrigins is empty", () => {
      renderHook(() => useIFrameBridge(makeOptions({ allowedOrigins: [] })));
      act(() => {
        dispatchMessage("https://grafana.internal", {
          type: "fangorn:context",
          payload: { url: "x", title: "x" },
        });
      });
      expect(mockSetViewportState).not.toHaveBeenCalled();
    });
  });

  describe("rate limiting", () => {
    it("blocks messages exceeding rate limit", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        for (let i = 0; i < 35; i++) {
          dispatchMessage("https://grafana.internal", {
            type: "fangorn:context",
            payload: { url: `https://g.internal/${i}`, title: `D${i}` },
          });
        }
      });
      expect(mockSetViewportState).toHaveBeenCalledTimes(30);
    });
  });

  describe("bridge enable/disable", () => {
    it("does not listen for messages when bridgeEnabled=false", () => {
      renderHook(() => useIFrameBridge(makeOptions({ bridgeEnabled: false })));
      act(() => {
        dispatchMessage("https://grafana.internal", {
          type: "fangorn:context",
          payload: { url: "x", title: "x" },
        });
      });
      expect(mockSetViewportState).not.toHaveBeenCalled();
    });

    it("does not attach __fangornBridge when bridgeEnabled=false", () => {
      const iframeRef = createIframeRef({ postMessage: jest.fn() } as unknown as Window);
      renderHook(() => useIFrameBridge(makeOptions({ bridgeEnabled: false, iframeRef })));
      expect((iframeRef.current as any).__fangornBridge).toBeUndefined();
    });

    it("attaches __fangornBridge when bridgeEnabled=true", () => {
      const iframeRef = createIframeRef({ postMessage: jest.fn() } as unknown as Window);
      renderHook(() => useIFrameBridge(makeOptions({ bridgeEnabled: true, iframeRef })));
      expect((iframeRef.current as any).__fangornBridge).toBeDefined();
      expect(typeof (iframeRef.current as any).__fangornBridge).toBe("function");
    });
  });

  describe("DOM property lifecycle", () => {
    it("removes __fangornBridge on unmount", () => {
      const iframeRef = createIframeRef({ postMessage: jest.fn() } as unknown as Window);
      const { unmount } = renderHook(() =>
        useIFrameBridge(makeOptions({ bridgeEnabled: true, iframeRef })),
      );
      expect((iframeRef.current as any).__fangornBridge).toBeDefined();
      unmount();
      expect((iframeRef.current as any).__fangornBridge).toBeUndefined();
    });

    it("removes message listener on unmount", () => {
      const removeSpy = jest.spyOn(window, "removeEventListener");
      const { unmount } = renderHook(() => useIFrameBridge(makeOptions()));
      unmount();
      expect(removeSpy).toHaveBeenCalledWith("message", expect.any(Function));
      removeSpy.mockRestore();
    });
  });

  describe("message handling", () => {
    it("handles fangorn:error messages", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        dispatchMessage("https://grafana.internal", {
          type: "fangorn:error",
          payload: { message: "something broke" },
        });
      });
      expect(mockSetViewportState).toHaveBeenCalledWith("test-vp", {
        _bridgeError: "something broke",
      });
    });

    it("ignores fangorn:ack messages", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        dispatchMessage("https://grafana.internal", { type: "fangorn:ack" });
      });
      expect(mockSetViewportState).not.toHaveBeenCalled();
    });

    it("rejects non-fangorn messages", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        dispatchMessage("https://grafana.internal", {
          type: "webpack:hmr",
          payload: {},
        });
      });
      expect(mockSetViewportState).not.toHaveBeenCalled();
    });

    it("rejects oversized payloads", () => {
      renderHook(() => useIFrameBridge(makeOptions()));
      act(() => {
        dispatchMessage("https://grafana.internal", {
          type: "fangorn:context",
          payload: { url: "x", title: "x", text: "a".repeat(600_000) },
        });
      });
      expect(mockSetViewportState).not.toHaveBeenCalled();
    });
  });

  describe("sendMessage", () => {
    it("posts message to iframe contentWindow", () => {
      const postMessage = jest.fn();
      const iframeRef = createIframeRef({ postMessage } as unknown as Window);
      const { result } = renderHook(() =>
        useIFrameBridge(makeOptions({ iframeRef })),
      );
      act(() => {
        result.current.sendMessage({ type: "fangorn:read" });
      });
      expect(postMessage).toHaveBeenCalledWith(
        { type: "fangorn:read" },
        "https://grafana.internal",
      );
    });

    it("does not post when iframe has no contentWindow", () => {
      const iframeRef = createIframeRef(null);
      const { result } = renderHook(() =>
        useIFrameBridge(makeOptions({ iframeRef })),
      );
      act(() => {
        result.current.sendMessage({ type: "fangorn:read" });
      });
      // No error thrown, just silently returns
    });

    it("rejects invalid messages", () => {
      const postMessage = jest.fn();
      const iframeRef = createIframeRef({ postMessage } as unknown as Window);
      const { result } = renderHook(() =>
        useIFrameBridge(makeOptions({ iframeRef })),
      );
      act(() => {
        result.current.sendMessage({ type: "not-fangorn" } as any);
      });
      expect(postMessage).not.toHaveBeenCalled();
    });
  });
});
