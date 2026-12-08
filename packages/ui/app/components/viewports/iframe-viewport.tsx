"use client";

import { useCallback, useMemo, useRef, useState } from "react";
import { Loader2, AlertTriangle, ExternalLink, RefreshCw, ShieldAlert } from "lucide-react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import {
  type IFrameState,
  isUrlSafe,
  sanitizeSandbox,
} from "@/lib/types/iframe-bridge";
import { useIFrameBridge } from "@/hooks/use-iframe-bridge";
import { useAuth } from "@/hooks/auth";

export function IFrameViewport({ id, state }: ViewportProps) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const { isAuthenticated, isLoading: authLoading } = useAuth();

  const iframeState = state as unknown as IFrameState | undefined;
  const url = iframeState?.url;
  const title = iframeState?.title ?? "Embedded content";
  const sandbox = sanitizeSandbox(iframeState?.sandbox);
  const bridgeEnabled = iframeState?.bridgeEnabled ?? false;
  const identityRequired = iframeState?.identityRequired ?? true;
  const allowedOrigins = useMemo(
    () => iframeState?.allowedOrigins ?? [],
    [iframeState?.allowedOrigins],
  );

  useIFrameBridge({ viewportId: id, url, allowedOrigins, bridgeEnabled, iframeRef });

  const urlError = useMemo(() => {
    if (!url) return null;
    if (!isUrlSafe(url)) return "Blocked: URL uses a disallowed protocol";
    return null;
  }, [url]);

  const hasAllowlist = allowedOrigins.length > 0;

  const handleLoad = useCallback(() => {
    setLoading(false);
    setError(null);
  }, []);

  const handleError = useCallback(() => {
    setLoading(false);
    setError("Failed to load content");
  }, []);

  const reload = useCallback(() => {
    setLoading(true);
    setError(null);
    const iframe = iframeRef.current;
    if (iframe && url) {
      iframe.src = url;
    }
  }, [url]);

  if (!url) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center text-muted-foreground gap-2">
        <ExternalLink className="h-5 w-5" />
        <p className="text-[12px]">No URL configured</p>
      </div>
    );
  }

  if (urlError) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center text-destructive-text gap-2">
        <ShieldAlert className="h-5 w-5" />
        <p className="text-[12px]">{urlError}</p>
      </div>
    );
  }

  if (!hasAllowlist) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center text-destructive-text gap-2">
        <ShieldAlert className="h-5 w-5" />
        <p className="text-[12px]">No allowed origins configured</p>
        <p className="text-[11px] text-muted-foreground">
          Set allowedOrigins in viewport state to enable iframe loading
        </p>
      </div>
    );
  }

  if (identityRequired && authLoading) {
    return (
      <div className="flex-1 flex items-center justify-center bg-background/80">
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (identityRequired && !isAuthenticated) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center text-destructive-text gap-2">
        <ShieldAlert className="h-5 w-5" />
        <p className="text-[12px]">Authentication required</p>
        <p className="text-[11px] text-muted-foreground">
          Sign in to access embedded content
        </p>
      </div>
    );
  }

  return (
    <div className="flex-1 flex flex-col relative overflow-hidden h-full">
      {loading && (
        <div className="absolute inset-0 flex items-center justify-center bg-background/80 z-10">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      )}
      {error && (
        <div className="absolute inset-0 flex flex-col items-center justify-center bg-background/90 z-10 gap-2">
          <AlertTriangle className="h-5 w-5 text-destructive-text" />
          <p className="text-[12px] text-destructive-text">{error}</p>
          <button
            onClick={reload}
            className="flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground transition-colors"
          >
            <RefreshCw className="h-3 w-3" />
            Retry
          </button>
        </div>
      )}
      <iframe
        ref={iframeRef}
        src={url}
        title={title}
        sandbox={sandbox}
        onLoad={handleLoad}
        onError={handleError}
        className="absolute inset-0 w-full h-full border-0"
        referrerPolicy="no-referrer"
        allow=""
      />
    </div>
  );
}
