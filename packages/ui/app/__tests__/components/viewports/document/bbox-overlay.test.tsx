/**
 * Contract for BboxOverlay (components/viewports/document/bbox-overlay.tsx):
 *
 * - One rectangle per highlight, positioned with PERCENTAGES of the page
 *   (bbox ratios x 100), so it is correct at any render size with no
 *   transform.
 * - A highlight's label (the citation number) is shown on its box; a
 *   highlight without a label shows none.
 * - The active highlight is marked data-active and scrolled into view when it
 *   mounts; the others are not.
 * - Clicking a box calls onSelect with its id; with no onSelect it is inert.
 * - kindTone groups extracted-text block types into colour families so a page's
 *   structure reads at a glance: tables (TABLE, CELL, LAYOUT_TABLE), form
 *   fields (KEY_VALUE_SET, SELECTION_ELEMENT), headings (LAYOUT_TITLE,
 *   LAYOUT_SECTION_HEADER), lines/words (LINE, WORD), other body text, and the
 *   accent for a highlight with no kind (a citation). The box carries that
 *   family's colour classes, and its hover title names the block type and text.
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import { BboxOverlay, kindTone } from "@/components/viewports/document/bbox-overlay";

// jest.setup.js installs this mock on HTMLElement.prototype.
const scrollIntoView = HTMLElement.prototype.scrollIntoView as jest.Mock;

beforeEach(() => scrollIntoView.mockClear());

const highlights = [
  { id: "c1", page: 1, bbox: { left: 0.1, top: 0.2, width: 0.5, height: 0.05 }, label: 1 },
  { id: "c2", page: 1, bbox: { left: 0.25, top: 0.6, width: 0.4, height: 0.1 } },
];

describe("BboxOverlay", () => {
  it("positions each box from its page-relative ratios", () => {
    render(<BboxOverlay highlights={highlights} />);

    const box = screen.getByTestId("bbox-c1");
    expect(box.style.left).toBe("10%");
    expect(box.style.top).toBe("20%");
    expect(box.style.width).toBe("50%");
    expect(box.style.height).toBe("5%");
  });

  it("labels a box only when the highlight has a label", () => {
    render(<BboxOverlay highlights={highlights} />);

    expect(screen.getByTestId("bbox-c1")).toHaveTextContent("1");
    expect(screen.getByTestId("bbox-c2")).toHaveTextContent("");
  });

  it("marks and scrolls to only the active box", () => {
    render(<BboxOverlay highlights={highlights} activeId="c2" />);

    expect(screen.getByTestId("bbox-c2")).toHaveAttribute("data-active", "true");
    expect(screen.getByTestId("bbox-c1")).toHaveAttribute("data-active", "false");
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(scrollIntoView.mock.instances[0]).toBe(screen.getByTestId("bbox-c2"));
  });

  it("reports the clicked box", () => {
    const onSelect = jest.fn();
    render(<BboxOverlay highlights={highlights} onSelect={onSelect} />);

    fireEvent.click(screen.getByTestId("bbox-c2"));

    expect(onSelect).toHaveBeenCalledWith("c2");
  });

  it("renders nothing visible for an empty list", () => {
    render(<BboxOverlay highlights={[]} />);

    expect(screen.getByTestId("bbox-overlay")).toBeEmptyDOMElement();
  });
});

describe("kindTone", () => {
  it.each([
    [undefined, "accent"],
    ["TABLE", "table"],
    ["CELL", "table"],
    ["LAYOUT_TABLE", "table"],
    ["KEY_VALUE_SET", "form"],
    ["SELECTION_ELEMENT", "form"],
    ["LAYOUT_TITLE", "heading"],
    ["LAYOUT_SECTION_HEADER", "heading"],
    ["LINE", "line"],
    ["WORD", "line"],
    ["LAYOUT_TEXT", "text"],
    ["LAYOUT_LIST", "text"],
    ["PAGE", "text"],
  ])("%s -> %s", (kind, tone) => {
    expect(kindTone(kind)).toBe(tone);
  });
});

describe("BboxOverlay block styling", () => {
  const box = { left: 0.1, top: 0.1, width: 0.2, height: 0.05 };

  it.each([
    ["TABLE", "border-info"],
    ["KEY_VALUE_SET", "border-success"],
    ["LAYOUT_TITLE", "border-warning"],
    ["LINE", "border-content-tertiary"],
    ["LAYOUT_TEXT", "border-primary"],
    [undefined, "border-accent"],
  ])("draws a %s box in its family's colour", (kind, borderClass) => {
    render(<BboxOverlay highlights={[{ id: "b", page: 1, bbox: box, kind }]} />);

    expect(screen.getByTestId("bbox-b").className).toContain(borderClass);
  });

  it("uses a stronger fill for the active box of the same family", () => {
    render(
      <BboxOverlay
        highlights={[{ id: "b", page: 1, bbox: box, kind: "TABLE" }]}
        activeId="b"
      />,
    );

    expect(screen.getByTestId("bbox-b").className).toContain("bg-info/30");
  });

  it("titles a block with its type and extracted text", () => {
    render(
      <BboxOverlay
        highlights={[{ id: "b", page: 1, bbox: box, kind: "TABLE", text: "a | b" }]}
      />,
    );

    expect(screen.getByTestId("bbox-b")).toHaveAttribute("title", "TABLE: a | b");
  });

  it("titles a block with only its type when it has no text, and a citation with nothing", () => {
    render(
      <BboxOverlay
        highlights={[
          { id: "typed", page: 1, bbox: box, kind: "PAGE" },
          { id: "cite", page: 1, bbox: box, label: 1 },
        ]}
      />,
    );

    expect(screen.getByTestId("bbox-typed")).toHaveAttribute("title", "PAGE");
    expect(screen.getByTestId("bbox-cite")).not.toHaveAttribute("title");
  });
});

