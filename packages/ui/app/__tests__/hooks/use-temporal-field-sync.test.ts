/**
 * Contract for useTemporalFieldSync({ activeTimeField, setTemporalField,
 * setTemporalRange }):
 *
 * - Pushes activeTimeField to setTemporalField on mount and whenever it
 *   changes (the default field included, not only a user pick).
 * - On unmount, clears both the field and the range (null), so a closed
 *   timeline leaves no filter on the map.
 */
import { renderHook } from "@testing-library/react";
import { useTemporalFieldSync } from "@/hooks/use-temporal-field-sync";

describe("useTemporalFieldSync", () => {
  function setup(activeTimeField: string | null) {
    const setTemporalField = jest.fn();
    const setTemporalRange = jest.fn();
    const hook = renderHook(
      (props: { activeTimeField: string | null }) =>
        useTemporalFieldSync({
          activeTimeField: props.activeTimeField,
          setTemporalField,
          setTemporalRange,
        }),
      { initialProps: { activeTimeField } },
    );
    return { ...hook, setTemporalField, setTemporalRange };
  }

  it("pushes the active field on mount and when it changes", () => {
    const { rerender, setTemporalField } = setup("ts");
    expect(setTemporalField).toHaveBeenLastCalledWith("ts");

    rerender({ activeTimeField: "observed_at" });
    expect(setTemporalField).toHaveBeenLastCalledWith("observed_at");
  });

  it("clears the field and range on unmount", () => {
    const { unmount, setTemporalField, setTemporalRange } = setup("ts");
    setTemporalField.mockClear();

    unmount();
    expect(setTemporalField).toHaveBeenCalledWith(null);
    expect(setTemporalRange).toHaveBeenCalledWith(null);
  });
});
