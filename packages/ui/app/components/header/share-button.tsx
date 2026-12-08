"use client";

import { useRef } from "react";
import { Users } from "lucide-react";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useReturnFocusOnClose } from "@/hooks/use-return-focus-on-close";

export function ShareButton() {
  const popOut = useViewportStore((s) => s.popOutViewport);
  const floating = useViewportStore((s) => s.floatingViewport);
  const closeFloating = useViewportStore((s) => s.closeFloatingViewport);

  const isOpen = floating?.type === "members";
  const buttonRef = useRef<HTMLButtonElement>(null);

  // The Members pane can close from its own Close button or the Escape
  // shortcut; either way, focus comes back to Share instead of <body>.
  useReturnFocusOnClose(isOpen, buttonRef);

  function handleClick() {
    if (isOpen) {
      closeFloating();
    } else {
      popOut("members");
    }
  }

  return (
    <button
      ref={buttonRef}
      onClick={handleClick}
      className={
        isOpen
          ? "p-1 rounded transition-colors relative text-white"
          : "p-1 rounded transition-colors relative text-white/50 hover:text-white/90"
      }
      title="Workspace members"
    >
      <Users className="h-[12px] w-[12px]" />
    </button>
  );
}
