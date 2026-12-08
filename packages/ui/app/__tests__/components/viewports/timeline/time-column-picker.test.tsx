/**
 * Contract for TimeColumnPicker (components/viewports/timeline/time-column-picker.tsx):
 *  - lists every column as "<name> (<type>)", the first preselected
 *  - "Use as time column" calls onPick with the chosen column
 *  - a schema with no columns says so and offers no button
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import { TimeColumnPicker } from "@/components/viewports/timeline/time-column-picker";

const COLUMNS = [
  { name: "label", type: "VARCHAR" },
  { name: "t", type: "VARCHAR" },
];

describe("TimeColumnPicker", () => {
  it("lists every column with its type and preselects the first", () => {
    render(<TimeColumnPicker columns={COLUMNS} onPick={jest.fn()} />);

    const select = screen.getByLabelText("Time column") as HTMLSelectElement;
    expect(select.value).toBe("label");
    expect(Array.from(select.options).map((o) => o.textContent)).toEqual([
      "label (VARCHAR)",
      "t (VARCHAR)",
    ]);
  });

  it("hands the chosen column to onPick", () => {
    const onPick = jest.fn();
    render(<TimeColumnPicker columns={COLUMNS} onPick={onPick} />);

    fireEvent.change(screen.getByLabelText("Time column"), { target: { value: "t" } });
    fireEvent.click(screen.getByRole("button", { name: "Use as time column" }));

    expect(onPick).toHaveBeenCalledWith("t");
  });

  it("says so when there are no columns", () => {
    render(<TimeColumnPicker columns={[]} onPick={jest.fn()} />);

    expect(screen.getByText("This dataset has no columns to use as time.")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
