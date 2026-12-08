/**
 * Tests for components/viewports/plan/schedule-editor.tsx
 *
 * The editor lets an analyst set how often a plan runs WITHOUT writing cron.
 * What matters:
 *
 * 1. Picking a preset saves the right cron.
 * 2. Opening on an existing schedule preselects it (never silently resets it).
 * 3. An unmodelled cron opens as Custom with its ORIGINAL text — the editor must
 *    not rewrite a hand-written schedule it doesn't fully understand.
 * 4. Save is blocked when the cron is empty or invalid.
 */

import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

// The shared lucide-react mock is missing the Calendar icon this component
// uses. Extend it with a Proxy fallback.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactLib = jest.requireActual("react");
  const fallback = (name: string) => {
    const Icon = ReactLib.forwardRef((props: object, ref: unknown) =>
      ReactLib.createElement("svg", {
        ref,
        "data-testid": `lucide-${name.toLowerCase()}`,
        "aria-label": name,
        ...props,
      }),
    );
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return new Proxy(actual, {
    get: (target, prop) =>
      prop in target ? target[prop as string] : fallback(String(prop)),
  });
});

import {
  ScheduleEditor,
  ScheduleCta,
} from "@/components/viewports/plan/schedule-editor";

function renderEditor(
  props: Partial<React.ComponentProps<typeof ScheduleEditor>> = {},
) {
  const onSave = jest.fn();
  const onCancel = jest.fn();
  render(
    <ScheduleEditor
      cron={null}
      timezone="UTC"
      onSave={onSave}
      onCancel={onCancel}
      {...props}
    />,
  );
  return { onSave, onCancel };
}

const saveButton = () =>
  screen.getByRole("button", { name: /save schedule|saving/i });

describe("presets produce the right cron", () => {
  it("saves the default daily 09:00 without touching anything", async () => {
    const { onSave } = renderEditor();
    await userEvent.click(saveButton());
    expect(onSave).toHaveBeenCalledWith("0 9 * * *");
  });

  it("saves every-N-minutes with the chosen step", async () => {
    const { onSave } = renderEditor();
    await userEvent.click(screen.getByRole("radio", { name: /every few minutes/i }));
    await userEvent.selectOptions(
      screen.getByLabelText("Minutes between runs"),
      "2",
    );
    await userEvent.click(saveButton());
    expect(onSave).toHaveBeenCalledWith("*/2 * * * *");
  });

  it("saves weekdays", async () => {
    const { onSave } = renderEditor();
    await userEvent.click(screen.getByRole("radio", { name: "Every weekday" }));
    await userEvent.click(saveButton());
    expect(onSave).toHaveBeenCalledWith("0 9 * * 1-5");
  });

  it("saves a weekly schedule on the chosen day", async () => {
    const { onSave } = renderEditor();
    await userEvent.click(screen.getByRole("radio", { name: "Every week" }));
    await userEvent.selectOptions(screen.getByLabelText("Day of week"), "3");
    await userEvent.click(saveButton());
    expect(onSave).toHaveBeenCalledWith("0 9 * * 3");
  });

  it("saves an edited time of day", async () => {
    const { onSave } = renderEditor();
    // A time input receives its value as a whole; typing char-by-char lands
    // intermediate values like "0" -> 09:59.
    const time = screen.getByLabelText("Time of day");
    fireEvent.change(time, { target: { value: "06:30" } });
    await userEvent.click(saveButton());
    expect(onSave).toHaveBeenCalledWith("30 6 * * *");
  });
});

describe("opening on an existing schedule", () => {
  it("preselects the matching preset", () => {
    renderEditor({ cron: "0 9 * * 1-5" });
    expect(screen.getByRole("radio", { name: "Every weekday" })).toBeChecked();
  });

  it("saves an unchanged schedule back byte-identically", async () => {
    // Guards the round-trip: merely opening and saving must not alter the cron.
    const { onSave } = renderEditor({ cron: "15 8 * * 3" });
    await userEvent.click(saveButton());
    expect(onSave).toHaveBeenCalledWith("15 8 * * 3");
  });

  it("opens an unmodelled cron as Custom with its original text", () => {
    // A day-list cron isn't expressible in the builder. It must survive intact
    // rather than being quietly replaced by a preset's cron.
    renderEditor({ cron: "0 9 * * 1,3,5" });
    expect(screen.getByRole("radio", { name: /custom/i })).toBeChecked();
    expect(screen.getByLabelText("Cron expression")).toHaveValue("0 9 * * 1,3,5");
  });

  it("saves an unmodelled cron unchanged", async () => {
    const { onSave } = renderEditor({ cron: "*/15 9-17 * * 1-5" });
    await userEvent.click(saveButton());
    expect(onSave).toHaveBeenCalledWith("*/15 9-17 * * 1-5");
  });
});

describe("advanced cron field", () => {
  it("saves a hand-typed cron", async () => {
    const { onSave } = renderEditor();
    await userEvent.click(screen.getByRole("button", { name: /advanced/i }));
    const input = screen.getByLabelText("Cron expression");
    await userEvent.clear(input);
    await userEvent.type(input, "0 0 1 1 *");
    await userEvent.click(saveButton());
    expect(onSave).toHaveBeenCalledWith("0 0 1 1 *");
  });

  it("blocks save when the custom cron is empty", async () => {
    const { onSave } = renderEditor();
    await userEvent.click(screen.getByRole("button", { name: /advanced/i }));
    await userEvent.clear(screen.getByLabelText("Cron expression"));
    expect(saveButton()).toBeDisabled();
    await userEvent.click(saveButton());
    // Never invent a schedule the user didn't specify.
    expect(onSave).not.toHaveBeenCalled();
  });

  it("blocks save when the custom cron is malformed", async () => {
    const { onSave } = renderEditor();
    await userEvent.click(screen.getByRole("button", { name: /advanced/i }));
    const input = screen.getByLabelText("Cron expression");
    await userEvent.clear(input);
    await userEvent.type(input, "99 25 * * *");

    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("Enter a valid cron expression")).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
    await userEvent.click(saveButton());
    expect(onSave).not.toHaveBeenCalled();
  });

  it("requires exactly five cron fields", async () => {
    renderEditor();
    await userEvent.click(screen.getByRole("button", { name: /advanced/i }));
    const input = screen.getByLabelText("Cron expression");
    await userEvent.clear(input);
    await userEvent.type(input, "0 0 1 *");

    expect(screen.getByText("Use exactly five cron fields")).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
  });
});

describe("plain-English echo", () => {
  it("describes the current selection", async () => {
    renderEditor({ cron: "0 9 * * 1-5" });
    expect(
      screen.getByText(/Every weekday \(Mon–Fri\) at 09:00/),
    ).toBeInTheDocument();
  });

  it("shows the timezone the schedule runs in", () => {
    renderEditor({ cron: "0 9 * * *", timezone: "Europe/London" });
    expect(screen.getByText(/Europe\/London/)).toBeInTheDocument();
  });
});

describe("cancel and saving state", () => {
  it("calls onCancel without saving", async () => {
    const { onSave, onCancel } = renderEditor();
    await userEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(onCancel).toHaveBeenCalled();
    expect(onSave).not.toHaveBeenCalled();
  });

  it("disables both actions while a save is in flight", () => {
    renderEditor({ isSaving: true });
    expect(saveButton()).toBeDisabled();
    expect(screen.getByRole("button", { name: /cancel/i })).toBeDisabled();
  });
});

describe("ScheduleCta", () => {
  it("invites scheduling an unscheduled plan", async () => {
    const onClick = jest.fn();
    render(<ScheduleCta onClick={onClick} />);
    await userEvent.click(screen.getByRole("button", { name: /set a schedule/i }));
    expect(onClick).toHaveBeenCalled();
  });
});
