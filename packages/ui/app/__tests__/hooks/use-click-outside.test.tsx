/**
 * Contract for useClickOutside(isActive, onClickOutside, ...refs):
 *
 * - While `isActive` is true, a document-level "mousedown" listener is
 *   installed. When a mousedown lands on a node NOT contained by any of the
 *   provided refs' current elements, `onClickOutside` is invoked exactly once
 *   per event.
 * - Mousedown on (or inside) ANY of the provided ref elements does NOT invoke
 *   the callback.
 * - Refs whose `.current` is null are ignored (a click can never be "inside"
 *   them).
 * - When `isActive` is false, no listener is active: outside clicks never
 *   invoke the callback. Toggling isActive true→false removes the listener.
 * - The latest `onClickOutside` passed on the most recent render is the one
 *   invoked (no stale-closure capture of an earlier callback).
 * - Unmounting removes the listener.
 */
import { renderHook } from "@testing-library/react";
import type { RefObject } from "react";
import { useClickOutside } from "@/hooks/use-click-outside";

function mousedownOn(target: Node) {
  const event = new MouseEvent("mousedown", { bubbles: true });
  target.dispatchEvent(event);
}

describe("useClickOutside", () => {
  let inside: HTMLDivElement;
  let insideChild: HTMLSpanElement;
  let outside: HTMLDivElement;
  let ref: RefObject<HTMLElement | null>;

  beforeEach(() => {
    inside = document.createElement("div");
    insideChild = document.createElement("span");
    inside.appendChild(insideChild);
    outside = document.createElement("div");
    document.body.appendChild(inside);
    document.body.appendChild(outside);
    ref = { current: inside };
  });

  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("invokes the callback when a mousedown lands outside the ref element", () => {
    const onClickOutside = jest.fn();
    renderHook(() => useClickOutside(true, onClickOutside, ref));

    mousedownOn(outside);
    expect(onClickOutside).toHaveBeenCalledTimes(1);

    mousedownOn(document.body);
    expect(onClickOutside).toHaveBeenCalledTimes(2);
  });

  it("does not invoke the callback for mousedown on or inside the ref element", () => {
    const onClickOutside = jest.fn();
    renderHook(() => useClickOutside(true, onClickOutside, ref));

    mousedownOn(inside);
    mousedownOn(insideChild);
    expect(onClickOutside).not.toHaveBeenCalled();
  });

  it("treats a click inside ANY of multiple refs as inside", () => {
    const second = document.createElement("div");
    document.body.appendChild(second);
    const secondRef: RefObject<HTMLElement | null> = { current: second };
    const onClickOutside = jest.fn();
    renderHook(() => useClickOutside(true, onClickOutside, ref, secondRef));

    mousedownOn(inside);
    mousedownOn(second);
    expect(onClickOutside).not.toHaveBeenCalled();

    mousedownOn(outside);
    expect(onClickOutside).toHaveBeenCalledTimes(1);
  });

  it("ignores refs whose current is null", () => {
    const nullRef: RefObject<HTMLElement | null> = { current: null };
    const onClickOutside = jest.fn();
    renderHook(() => useClickOutside(true, onClickOutside, nullRef, ref));

    mousedownOn(inside);
    expect(onClickOutside).not.toHaveBeenCalled();

    mousedownOn(outside);
    expect(onClickOutside).toHaveBeenCalledTimes(1);
  });

  it("does nothing while inactive", () => {
    const onClickOutside = jest.fn();
    renderHook(() => useClickOutside(false, onClickOutside, ref));

    mousedownOn(outside);
    expect(onClickOutside).not.toHaveBeenCalled();
  });

  it("stops listening when toggled from active to inactive", () => {
    const onClickOutside = jest.fn();
    const { rerender } = renderHook(
      ({ active }: { active: boolean }) =>
        useClickOutside(active, onClickOutside, ref),
      { initialProps: { active: true } },
    );

    mousedownOn(outside);
    expect(onClickOutside).toHaveBeenCalledTimes(1);

    rerender({ active: false });
    mousedownOn(outside);
    expect(onClickOutside).toHaveBeenCalledTimes(1);
  });

  it("starts listening when toggled from inactive to active", () => {
    const onClickOutside = jest.fn();
    const { rerender } = renderHook(
      ({ active }: { active: boolean }) =>
        useClickOutside(active, onClickOutside, ref),
      { initialProps: { active: false } },
    );

    mousedownOn(outside);
    expect(onClickOutside).not.toHaveBeenCalled();

    rerender({ active: true });
    mousedownOn(outside);
    expect(onClickOutside).toHaveBeenCalledTimes(1);
  });

  it("invokes the most recently provided callback, not a stale one", () => {
    const first = jest.fn();
    const second = jest.fn();
    const { rerender } = renderHook(
      ({ cb }: { cb: () => void }) => useClickOutside(true, cb, ref),
      { initialProps: { cb: first } },
    );

    rerender({ cb: second });
    mousedownOn(outside);

    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });

  it("removes the listener on unmount", () => {
    const onClickOutside = jest.fn();
    const { unmount } = renderHook(() =>
      useClickOutside(true, onClickOutside, ref),
    );

    unmount();
    mousedownOn(outside);
    expect(onClickOutside).not.toHaveBeenCalled();
  });
});
