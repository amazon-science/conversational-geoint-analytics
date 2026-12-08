import { useCallback, useEffect, useRef } from "react";
import { useViewportStore } from "@/lib/store/viewport-slice";
import {
  type IFrameBridgeMessage,
  isValidBridgeMessage,
  isPayloadWithinBounds,
  sanitizeContextResponse,
  sanitizeErrorMessage,
  isOriginMatch,
  MessageRateLimiter,
} from "@/lib/types/iframe-bridge";

interface UseIFrameBridgeOptions {
  viewportId: string;
  url: string | undefined;
  allowedOrigins: string[];
  bridgeEnabled: boolean;
  iframeRef: React.RefObject<HTMLIFrameElement | null>;
}

export function useIFrameBridge({
  viewportId,
  url,
  allowedOrigins,
  bridgeEnabled,
  iframeRef,
}: UseIFrameBridgeOptions) {
  const rateLimiterRef = useRef(new MessageRateLimiter());
  const setViewportState = useViewportStore((s) => s.setViewportState);
  const hasAllowlist = allowedOrigins.length > 0;

  // Depend on the serialized allowlist so a new-but-equal array identity
  // from the caller doesn't invalidate the callback each render.
  const allowlistKey = allowedOrigins.join("\n");
  const isOriginAllowed = useCallback(
    (origin: string) => {
      if (!hasAllowlist) return false;
      const allowlist = allowlistKey.split("\n");
      return allowlist.some((allowed) => isOriginMatch(origin, allowed));
    },
    [hasAllowlist, allowlistKey],
  );

  const sendMessage = useCallback(
    (message: IFrameBridgeMessage) => {
      if (!isValidBridgeMessage(message)) return;
      const iframe = iframeRef.current;
      if (!iframe?.contentWindow || !url) return;
      const targetOrigin = new URL(url).origin;
      iframe.contentWindow.postMessage(message, targetOrigin);
    },
    [url, iframeRef],
  );

  useEffect(() => {
    if (!bridgeEnabled) return;

    const rateLimiter = rateLimiterRef.current;

    function handleMessage(event: MessageEvent) {
      if (!isOriginAllowed(event.origin)) return;
      if (!rateLimiter.allow()) return;
      if (!isValidBridgeMessage(event.data)) return;
      if (!isPayloadWithinBounds(event.data.payload)) return;

      const msg = event.data;
      switch (msg.type) {
        case "fangorn:context": {
          const context = sanitizeContextResponse(msg.payload);
          if (context) {
            setViewportState(viewportId, { lastContext: context });
          }
          break;
        }
        case "fangorn:ack":
          break;
        case "fangorn:error": {
          setViewportState(viewportId, {
            _bridgeError: sanitizeErrorMessage(msg.payload),
          });
          break;
        }
      }
    }

    window.addEventListener("message", handleMessage);
    return () => {
      window.removeEventListener("message", handleMessage);
      rateLimiter.reset();
    };
  }, [viewportId, bridgeEnabled, isOriginAllowed, setViewportState]);

  // Attach the bridge to the DOM element so operators/tools can reach it.
  useEffect(() => {
    if (!bridgeEnabled) return;
    const iframe = iframeRef.current;
    if (iframe) {
      (iframe as unknown as Record<string, unknown>).__fangornBridge = sendMessage;
    }
    return () => {
      if (iframe) {
        delete (iframe as unknown as Record<string, unknown>).__fangornBridge;
      }
    };
  }, [bridgeEnabled, sendMessage, iframeRef]);

  return { sendMessage };
}
