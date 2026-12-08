/**
 * Contract for TimeBrush (components/viewports/timeline/time-brush.tsx):
 *  - one bar per bucket; hovering a bar shows its count in a tooltip
 *  - dragging the band moves the window and keeps its width, clamped to 0-100
 *  - dragging an edge resizes the window, edges kept at least 1% apart
 *  - clicking a bar centres the window on it
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import { TimeBrush } from "@/components/viewports/timeline/time-brush";
import { bucketCounts } from "@/lib/timeline/histogram";

const BUCKETS = bucketCounts([0, 10, 20, 30, 40, 50, 60, 70, 80, 90], 0, 100, 10);

function renderBrush(start: number, end: number) {
  const onChange = jest.fn();
  render(
    <TimeBrush
      buckets={BUCKETS}
      start={start}
      end={end}
      onChange={onChange}
      labelFor={(pct) => `${pct}%`}
      bucketLabel={(b) => `${b.startPct}-${b.endPct}`}
    />,
  );
  return onChange;
}

beforeEach(() => {
  // The track is 200px wide, so 2px is 1%.
  jest.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
    left: 0, width: 200, top: 0, height: 56, right: 200, bottom: 56, x: 0, y: 0, toJSON: () => ({}),
  } as DOMRect);
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("TimeBrush", () => {
  it("renders a bar per bucket and shows a bar's count on hover", () => {
    renderBrush(0, 100);
    const bars = screen.getAllByTestId("time-brush-bucket");
    expect(bars).toHaveLength(10);

    fireEvent.pointerEnter(bars[3]);
    expect(screen.getByRole("tooltip")).toHaveTextContent("1 events");
    expect(screen.getByRole("tooltip")).toHaveTextContent("30-40");
  });

  it("dragging the band moves the window and keeps its width", () => {
    const onChange = renderBrush(20, 40);
    const band = screen.getByRole("slider", { name: "Time window" });

    fireEvent.pointerDown(band, { clientX: 60, pointerId: 1 });
    fireEvent.pointerMove(band, { clientX: 80, pointerId: 1 }); // +10%
    expect(onChange).toHaveBeenLastCalledWith(30, 50);

    fireEvent.pointerMove(band, { clientX: 400, pointerId: 1 }); // far right: clamped
    expect(onChange).toHaveBeenLastCalledWith(80, 100);
  });

  it("dragging an edge resizes the window, edges kept 1% apart", () => {
    const onChange = renderBrush(20, 40);
    const endEdge = screen.getByRole("slider", { name: "Window end" });

    fireEvent.pointerDown(endEdge, { clientX: 80, pointerId: 1 });
    fireEvent.pointerMove(endEdge, { clientX: 120, pointerId: 1 }); // +20%
    expect(onChange).toHaveBeenLastCalledWith(20, 60);

    fireEvent.pointerMove(endEdge, { clientX: 0, pointerId: 1 }); // past the start
    expect(onChange).toHaveBeenLastCalledWith(20, 21);
  });

  it("stops following the pointer after release", () => {
    const onChange = renderBrush(20, 40);
    const band = screen.getByRole("slider", { name: "Time window" });

    fireEvent.pointerDown(band, { clientX: 60, pointerId: 1 });
    fireEvent.pointerUp(band, { clientX: 60, pointerId: 1 });
    fireEvent.pointerMove(band, { clientX: 100, pointerId: 1 });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("clicking a bar centres the window on it", () => {
    const onChange = renderBrush(0, 20);
    fireEvent.click(screen.getAllByTestId("time-brush-bucket")[5]); // centre 55%
    expect(onChange).toHaveBeenLastCalledWith(45, 65);
  });
});
