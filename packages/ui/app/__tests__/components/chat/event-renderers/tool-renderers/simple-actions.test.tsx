/**
 * CONTRACT — simple-actions renderers (ToolRenderer):
 *
 * toolErrorRenderer:
 *   - match: any tool whose result (object or JSON string) has both
 *     `error_code` and `message`.
 *   - summary: the error message cleaned for humans — strips "Error:"
 *     prefixes, "Error executing tool X:" prefixes, pydantic noise
 *     ("For further information visit ...", "[type=..., input_value=...,
 *     input_type=...]"), keeps only the first meaningful line, and rewrites
 *     "<field>.<sub> Field required" -> "Missing field: <field>" and bare
 *     "Field required" -> "required field missing".
 *   - detail: always null.
 *
 * deleteScriptRenderer:
 *   - match: toolName contains "DeleteScript" AND result has deleted === true.
 *   - summary: "Script deleted" when script_id present, else "Deleted".
 *   - detail: always null.
 */

import {
  toolErrorRenderer,
  deleteScriptRenderer,
} from "@/components/chat/event-renderers/tool-renderers/simple-actions";

describe("toolErrorRenderer", () => {
  const err = { error_code: "VALIDATION", message: "Error: something broke" };

  describe("match", () => {
    it("matches any tool when the result carries error_code and message", () => {
      expect(toolErrorRenderer.match("AnythingAtAll", err)).toBe(true);
      expect(toolErrorRenderer.match("Other", JSON.stringify(err))).toBe(true);
    });

    it("rejects results missing error_code or message", () => {
      expect(toolErrorRenderer.match("X", { message: "no code" })).toBe(false);
      expect(toolErrorRenderer.match("X", { error_code: "E" })).toBe(false);
      expect(toolErrorRenderer.match("X", "plain text")).toBe(false);
      expect(toolErrorRenderer.match("X", null)).toBe(false);
    });
  });

  describe("summary — error message cleaning", () => {
    it("strips a leading 'Error:' prefix", () => {
      expect(toolErrorRenderer.summary("X", err)).toBe("something broke");
    });

    it("strips 'Error executing tool <name>:' prefixes", () => {
      const e = {
        error_code: "E",
        message: "Error executing tool CreatePlan: bad plan structure",
      };
      expect(toolErrorRenderer.summary("X", e)).toBe("bad plan structure");
    });

    it("keeps only the first meaningful line of a multi-line message", () => {
      const e = {
        error_code: "E",
        message: "first line problem\nsecond line detail\nthird",
      };
      expect(toolErrorRenderer.summary("X", e)).toBe("first line problem");
    });

    it("strips pydantic 'further information' links", () => {
      const e = {
        error_code: "E",
        message:
          "value is not a valid integer For further information visit https://errors.pydantic.dev/2.9/v/int_parsing",
      };
      expect(toolErrorRenderer.summary("X", e)).toBe(
        "value is not a valid integer",
      );
    });

    it("strips pydantic '[type=..., input_value={...}, input_type=...]' noise", () => {
      const e = {
        error_code: "E",
        message:
          "schedule.cron Field required [type=missing, input_value={'timezone': 'UTC'}, input_type=dict]",
      };
      // without the strip, the [type=...] block would trail the rewritten message
      expect(toolErrorRenderer.summary("X", e)).toBe("Missing field: schedule");
    });

    it("rewrites the pydantic 'N validation error for XArguments' prefix", () => {
      const e = {
        error_code: "E",
        message:
          "1 validation error for ScheduleScriptArguments\ncron\n  Field required",
      };
      expect(toolErrorRenderer.summary("X", e)).toBe(
        "1 validation error for ScheduleScriptArguments: cron",
      );
    });

    it("rewrites '<field>.<sub> Field required' to 'Missing field: <field>'", () => {
      const e = {
        error_code: "E",
        message: "schedule.cron Field required",
      };
      expect(toolErrorRenderer.summary("X", e)).toBe("Missing field: schedule");
    });

    it("rewrites bare 'Field required' to 'required field missing'", () => {
      const e = { error_code: "E", message: "title Field required extras" };
      // "title Field required" has no dotted path, so the generic rewrite applies
      expect(toolErrorRenderer.summary("X", e)).toBe(
        "title required field missing extras",
      );
    });

    it("falls back to 'Error' when the result is not an error object", () => {
      expect(toolErrorRenderer.summary("X", "nope")).toBe("Error");
    });
  });

  it("detail is always null", () => {
    expect(toolErrorRenderer.detail("X", err)).toBeNull();
  });
});

describe("deleteScriptRenderer", () => {
  it("matches only DeleteScript tools with deleted === true", () => {
    expect(deleteScriptRenderer.match("DeleteScript", { deleted: true })).toBe(true);
    expect(
      deleteScriptRenderer.match("entmoot___DeleteScript", '{"deleted": true}'),
    ).toBe(true);
    expect(deleteScriptRenderer.match("DeleteScript", { deleted: false })).toBe(false);
    expect(deleteScriptRenderer.match("DeleteScript", {})).toBe(false);
    expect(deleteScriptRenderer.match("SaveScript", { deleted: true })).toBe(false);
  });

  it("summary reflects whether a script_id is present", () => {
    expect(
      deleteScriptRenderer.summary("DeleteScript", {
        deleted: true,
        script_id: "script-1",
      }),
    ).toBe("Script deleted");
    expect(deleteScriptRenderer.summary("DeleteScript", { deleted: true })).toBe(
      "Deleted",
    );
  });

  it("detail is always null", () => {
    expect(deleteScriptRenderer.detail("DeleteScript", { deleted: true })).toBeNull();
  });
});
