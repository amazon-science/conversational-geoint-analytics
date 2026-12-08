/**
 * Tests for components/viewports/plan/cron-model.ts
 *
 * This is the translation layer between the human-friendly schedule editor and
 * the cron string the backend stores. Two properties matter most:
 *
 * 1. ROUND-TRIP: every shape the builder can express must survive
 *    spec -> cron -> spec. A break here silently changes someone's schedule.
 * 2. NEVER REWRITE what we don't model: an unrecognized cron must come back as
 *    `custom` carrying the ORIGINAL string, so opening the editor on a
 *    hand-written cron can't quietly replace it.
 */

import {
  cronToSpec,
  cronValidationError,
  specToCron,
  describeSpec,
  nextRunSortKey,
  relativeToNow,
  parseTimeValue,
  timeValue,
  localTimezone,
  formatInZone,
  type ScheduleSpec,
} from "@/components/viewports/plan/cron-model";

describe("specToCron", () => {
  it("builds every-N-minutes with a step", () => {
    expect(specToCron({ frequency: "minutes", everyMinutes: 5 })).toBe(
      "*/5 * * * *",
    );
  });

  it("uses a bare star for every minute rather than */1", () => {
    expect(specToCron({ frequency: "minutes", everyMinutes: 1 })).toBe(
      "* * * * *",
    );
  });

  it("builds hourly at a minute offset", () => {
    expect(specToCron({ frequency: "hourly", minute: 20 })).toBe("20 * * * *");
  });

  it("builds daily at a time", () => {
    expect(specToCron({ frequency: "daily", hour: 9, minute: 30 })).toBe(
      "30 9 * * *",
    );
  });

  it("builds weekdays as 1-5", () => {
    expect(specToCron({ frequency: "weekdays", hour: 9, minute: 0 })).toBe(
      "0 9 * * 1-5",
    );
  });

  it("builds weekly on a chosen day", () => {
    expect(
      specToCron({ frequency: "weekly", hour: 8, minute: 15, weekday: 3 }),
    ).toBe("15 8 * * 3");
  });

  it("builds monthly on a day-of-month", () => {
    expect(
      specToCron({ frequency: "monthly", hour: 6, minute: 0, monthDay: 12 }),
    ).toBe("0 6 12 * *");
  });

  it("passes a custom cron through verbatim", () => {
    expect(
      specToCron({ frequency: "custom", cron: "  0 0 1 1 *  " }),
    ).toBe("0 0 1 1 *");
  });

  it("falls back to day 1 for a monthly spec with no day chosen", () => {
    // The editor opens on monthly before the user picks a day; the built cron
    // must name a real day rather than "undefined".
    expect(specToCron({ frequency: "monthly", hour: 6, minute: 0 })).toBe(
      "0 6 1 * *",
    );
  });

  it("returns null for a custom spec with no cron (never invents one)", () => {
    expect(specToCron({ frequency: "custom" })).toBeNull();
    expect(specToCron({ frequency: "custom", cron: "   " })).toBeNull();
  });
});

describe("cronToSpec", () => {
  it("recognizes every-N-minutes", () => {
    expect(cronToSpec("*/2 * * * *")).toEqual({
      frequency: "minutes",
      everyMinutes: 2,
    });
  });

  it("recognizes a bare every-minute cron", () => {
    expect(cronToSpec("* * * * *")).toEqual({
      frequency: "minutes",
      everyMinutes: 1,
    });
  });

  it("recognizes hourly", () => {
    expect(cronToSpec("20 * * * *")).toEqual({
      frequency: "hourly",
      minute: 20,
    });
  });

  it("recognizes daily", () => {
    expect(cronToSpec("0 9 * * *")).toEqual({
      frequency: "daily",
      hour: 9,
      minute: 0,
    });
  });

  it("recognizes weekdays", () => {
    expect(cronToSpec("0 9 * * 1-5")).toEqual({
      frequency: "weekdays",
      hour: 9,
      minute: 0,
    });
  });

  it("recognizes weekly", () => {
    expect(cronToSpec("15 8 * * 3")).toEqual({
      frequency: "weekly",
      hour: 8,
      minute: 15,
      weekday: 3,
    });
  });

  it("recognizes monthly", () => {
    expect(cronToSpec("0 6 12 * *")).toEqual({
      frequency: "monthly",
      hour: 6,
      minute: 0,
      monthDay: 12,
    });
  });

  it("defaults to a sane daily spec for an empty cron", () => {
    expect(cronToSpec(null)).toEqual({
      frequency: "daily",
      hour: 9,
      minute: 0,
    });
    expect(cronToSpec("")).toEqual({ frequency: "daily", hour: 9, minute: 0 });
  });

  describe("preserves anything it does not model", () => {
    // Each of these is a legal cron the builder deliberately does NOT express.
    // It must survive as `custom` with the ORIGINAL text so the editor cannot
    // silently rewrite a real schedule.
    it.each([
      "0 9 * * 1,3,5", // day list
      "0 9-17 * * *", // hour range
      "0 0 1 1 *", // specific month
      "*/15 9-17 * * 1-5", // combined
      "0 9 * JAN *", // month name
      "0 9 * * MON", // weekday name
      "0 9 * *", // too few fields
      "0 9 * * * *", // too many fields
      "@daily", // macro
      "0 9 40 * *", // day-of-month out of range
    ])("%s", (cron) => {
      expect(cronToSpec(cron)).toEqual({ frequency: "custom", cron });
    });
  });
});

describe("round-trip", () => {
  // The core property: every builder-expressible shape survives
  // spec -> cron -> spec unchanged.
  const specs: ScheduleSpec[] = [
    { frequency: "minutes", everyMinutes: 1 },
    { frequency: "minutes", everyMinutes: 2 },
    { frequency: "minutes", everyMinutes: 30 },
    { frequency: "hourly", minute: 0 },
    { frequency: "hourly", minute: 45 },
    { frequency: "daily", hour: 0, minute: 0 },
    { frequency: "daily", hour: 23, minute: 59 },
    { frequency: "weekdays", hour: 9, minute: 0 },
    { frequency: "weekly", hour: 8, minute: 15, weekday: 0 },
    { frequency: "weekly", hour: 8, minute: 15, weekday: 6 },
    { frequency: "monthly", hour: 6, minute: 0, monthDay: 1 },
    { frequency: "monthly", hour: 6, minute: 0, monthDay: 31 },
  ];

  it.each(specs)("survives spec -> cron -> spec: %j", (spec) => {
    const cron = specToCron(spec);
    expect(cron).not.toBeNull();
    expect(cronToSpec(cron)).toEqual(spec);
  });

  it.each([
    "*/5 * * * *",
    "20 * * * *",
    "30 9 * * *",
    "0 9 * * 1-5",
    "15 8 * * 3",
    "0 6 12 * *",
  ])("survives cron -> spec -> cron: %s", (cron) => {
    expect(specToCron(cronToSpec(cron))).toBe(cron);
  });
});

describe("describeSpec", () => {
  it.each([
    [{ frequency: "minutes", everyMinutes: 1 } as ScheduleSpec, "Every minute"],
    [
      { frequency: "minutes", everyMinutes: 2 } as ScheduleSpec,
      "Every 2 minutes",
    ],
    [
      { frequency: "hourly", minute: 5 } as ScheduleSpec,
      "Every hour at :05",
    ],
    [
      { frequency: "daily", hour: 9, minute: 0 } as ScheduleSpec,
      "Every day at 09:00",
    ],
    [
      { frequency: "weekdays", hour: 9, minute: 0 } as ScheduleSpec,
      "Every weekday (Mon–Fri) at 09:00",
    ],
    [
      { frequency: "weekly", hour: 8, minute: 15, weekday: 3 } as ScheduleSpec,
      "Every Wednesday at 08:15",
    ],
    [
      { frequency: "monthly", hour: 6, minute: 0, monthDay: 12 } as ScheduleSpec,
      "Monthly on day 12 at 06:00",
    ],
    [
      { frequency: "custom", cron: "0 9 * * 1,3,5" } as ScheduleSpec,
      "Custom: 0 9 * * 1,3,5",
    ],
  ])("describes %j", (spec, expected) => {
    expect(describeSpec(spec)).toBe(expected);
  });

  it("describes a half-filled spec with the same defaults the cron uses", () => {
    // The echo line is what the user confirms against, so it has to state the
    // default that will actually be scheduled — never "at :undefined".
    expect(describeSpec({ frequency: "hourly" })).toBe("Every hour at :00");
    expect(describeSpec({ frequency: "monthly", hour: 6, minute: 0 })).toBe(
      "Monthly on day 1 at 06:00",
    );
  });
});

describe("cronValidationError", () => {
  // One parser owns the grammar; this is the gate that stops a dialect the
  // scheduler cannot evaluate (seconds/year fields, macros) from being stored.
  it("rejects an empty expression", () => {
    expect(cronValidationError("")).toBe("Enter a cron expression");
    expect(cronValidationError("   ")).toBe("Enter a cron expression");
  });

  it("rejects anything that is not exactly five fields", () => {
    expect(cronValidationError("0 9 * *")).toBe("Use exactly five cron fields");
    expect(cronValidationError("0 0 9 * * *")).toBe(
      "Use exactly five cron fields",
    );
  });

  it("accepts the five-field dialect the scheduler evaluates", () => {
    expect(cronValidationError("*/15 9-17 * * 1-5")).toBeNull();
    expect(cronValidationError("  0 9 * * MON  ")).toBeNull();
  });

  it("reports a five-field expression it cannot parse", () => {
    expect(cronValidationError("nope nope nope nope nope")).not.toBeNull();
  });
});

describe("timeValue / parseTimeValue", () => {
  it("zero-pads for the time input", () => {
    expect(timeValue({ frequency: "daily", hour: 9, minute: 5 })).toBe("09:05");
    expect(timeValue({ frequency: "daily" })).toBe("00:00");
  });

  it("parses a valid HH:MM", () => {
    expect(parseTimeValue("09:30")).toEqual({ hour: 9, minute: 30 });
    expect(parseTimeValue(" 23:59 ")).toEqual({ hour: 23, minute: 59 });
  });

  it.each(["", "9:5", "24:00", "12:60", "abc", "12", "12:00:00"])(
    "rejects malformed input %s",
    (v) => {
      expect(parseTimeValue(v)).toBeNull();
    },
  );
});

describe("nextRunSortKey", () => {
  it("sorts unscheduled plans LAST, not first", () => {
    // The bug this guards: treating a null next-run as 0 puts every
    // unscheduled plan above the one firing in 30 seconds.
    const keys = [null, "2026-08-04T09:00:00Z", undefined, "bogus"].map(
      nextRunSortKey,
    );
    expect(keys[0]).toBe(Number.POSITIVE_INFINITY);
    expect(keys[2]).toBe(Number.POSITIVE_INFINITY);
    expect(keys[3]).toBe(Number.POSITIVE_INFINITY);
    expect(keys[1]).toBeLessThan(Number.POSITIVE_INFINITY);
  });

  it("orders two scheduled plans soonest-first", () => {
    const soon = nextRunSortKey("2026-08-04T09:00:00Z");
    const later = nextRunSortKey("2026-08-05T09:00:00Z");
    expect(soon).toBeLessThan(later);
  });
});

describe("relativeToNow", () => {
  const now = Date.parse("2026-08-03T12:00:00Z");

  it.each([
    ["2026-08-03T12:00:47Z", "in 47s"],
    ["2026-08-03T12:05:00Z", "in 5m"],
    ["2026-08-04T00:20:00Z", "in 12h 20m"],
    ["2026-08-05T14:00:00Z", "in 2d 2h"],
  ])("formats %s as %s", (iso, expected) => {
    expect(relativeToNow(iso, now)).toBe(expected);
  });

  it("reads a past due time as 'due', not a negative countdown", () => {
    expect(relativeToNow("2026-08-03T11:59:00Z", now)).toBe("due");
  });

  it("renders an em dash for missing or unparseable input", () => {
    expect(relativeToNow(null, now)).toBe("—");
    expect(relativeToNow("not-a-date", now)).toBe("—");
  });
});

describe("localTimezone", () => {
  it("returns the viewer's IANA zone", () => {
    // A schedule stored in UTC while next_run_at renders in local time reads as
    // a contradiction; new schedules default to THIS so the cron and the
    // next-run time describe the same wall clock.
    const tz = localTimezone();
    expect(typeof tz).toBe("string");
    expect(tz.length).toBeGreaterThan(0);
    expect(tz).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
  });

  describe("without a usable Intl zone", () => {
    // The result is sent to the scheduler as the zone it evaluates the cron in,
    // so an empty string or a throw has to become a real zone, not propagate.
    const realDateTimeFormat = Intl.DateTimeFormat;
    afterEach(() => {
      Intl.DateTimeFormat = realDateTimeFormat;
    });

    it("falls back to UTC when the platform reports no zone", () => {
      Intl.DateTimeFormat = (() => ({
        resolvedOptions: () => ({ timeZone: "" }),
      })) as unknown as typeof Intl.DateTimeFormat;
      expect(localTimezone()).toBe("UTC");
    });

    it("falls back to UTC when resolving the zone throws", () => {
      Intl.DateTimeFormat = (() => {
        throw new Error("Intl unavailable");
      }) as unknown as typeof Intl.DateTimeFormat;
      expect(localTimezone()).toBe("UTC");
    });
  });
});

describe("formatInZone", () => {
  const iso = "2026-08-04T09:00:00Z";

  it("renders in the requested zone and names it", () => {
    const out = formatInZone(iso, "UTC");
    expect(out).toContain("(UTC)");
    // 09:00Z in UTC is 9am, not the runner's local hour.
    expect(out).toMatch(/9:00|09:00/);
  });

  it("converts to a non-UTC zone", () => {
    // Tokyo is UTC+9 with no DST, so 09:00Z is 18:00 there.
    const out = formatInZone(iso, "Asia/Tokyo");
    expect(out).toContain("(Asia/Tokyo)");
    expect(out).toMatch(/18:00|6:00:00 PM/);
  });

  it("falls back to local rather than throwing on a bogus zone", () => {
    expect(formatInZone(iso, "Not/AZone")).toContain("(local)");
  });

  it("renders an em dash for an unparseable timestamp", () => {
    expect(formatInZone("nonsense", "UTC")).toBe("—");
  });
});
