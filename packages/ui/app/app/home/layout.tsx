"use client";

import { AppHeader } from "@/components/header/app-header";
import { FloatingViewport } from "@/components/viewport/floating-viewport";
import { useViewportStore } from "@/lib/store/viewport-slice";

export default function HomeLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const floatingViewport = useViewportStore((s) => s.floatingViewport);

  return (
    <div className="flex flex-col h-full">
      <AppHeader />
      <div className="flex-1 overflow-auto">{children}</div>
      {floatingViewport && (
        <FloatingViewport type={floatingViewport.type} state={floatingViewport.state} />
      )}
    </div>
  );
}
