import { useCallback, useEffect, useRef } from "react";

export function useClickOutside(
  isActive: boolean,
  onClickOutside: () => void,
  ...refs: React.RefObject<HTMLElement | null>[]
) {
  const callbackRef = useRef(onClickOutside);
  const refsRef = useRef(refs);
  useEffect(() => {
    callbackRef.current = onClickOutside;
    refsRef.current = refs;
  });

  const handler = useCallback((e: MouseEvent) => {
    const inside = refsRef.current.some(
      (r) => r.current && r.current.contains(e.target as Node),
    );
    if (!inside) callbackRef.current();
  }, []);

  useEffect(() => {
    if (!isActive) return;
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [isActive, handler]);
}
