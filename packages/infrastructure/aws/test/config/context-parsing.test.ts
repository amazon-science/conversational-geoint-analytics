/**
 * Tests for CDK context coercions.
 *
 * These sit on the boundary between `cdk deploy -c key=value` (everything a
 * string) and the config layer (typed). The load-bearing behavior is that
 * "unset" and "blank" become `undefined` so a tier-derived default still
 * applies — the reverse round-trip of renderCdkContext, which is what the
 * offline operator's config actually goes through.
 */

import { parseIdList, parseIntOrUndefined } from "../../lib/config/context-parsing";

describe("parseIntOrUndefined", () => {
  it("parses a numeric string from -c", () => {
    expect(parseIntOrUndefined("3")).toBe(3);
  });

  it("passes through a real number from cdk.json", () => {
    expect(parseIntOrUndefined(2)).toBe(2);
  });

  it.each([undefined, null, ""])(
    "treats %p as undefined so the tier default applies",
    (raw) => {
      expect(parseIntOrUndefined(raw)).toBeUndefined();
    }
  );

  it("returns undefined for a non-numeric string rather than NaN", () => {
    // NaN reaching a capacity/AZ field would be worse than falling back.
    expect(parseIntOrUndefined("abc")).toBeUndefined();
  });
});

describe("parseIdList", () => {
  it("splits a comma-separated string from -c", () => {
    expect(parseIdList("subnet-a,subnet-b,subnet-c")).toEqual([
      "subnet-a",
      "subnet-b",
      "subnet-c",
    ]);
  });

  it("trims whitespace and drops blanks", () => {
    expect(parseIdList("subnet-a, subnet-b ,")).toEqual(["subnet-a", "subnet-b"]);
  });

  it("passes through an array from cdk.json", () => {
    expect(parseIdList(["subnet-a", "subnet-b"])).toEqual(["subnet-a", "subnet-b"]);
  });

  it.each([undefined, null, "", "   ", ",", []])(
    "treats %p as undefined, not an empty list",
    (raw) => {
      // An empty list for an imported VPC would be a silently subnet-less
      // deploy; undefined keeps the caller's default instead.
      expect(parseIdList(raw)).toBeUndefined();
    }
  );

  it("round-trips renderCdkContext's comma-join", () => {
    // renderCdkContext emits `privateSubnetIds: "a,b"`; app.ts parses it back.
    const joined = ["subnet-a", "subnet-b"].join(",");
    expect(parseIdList(joined)).toEqual(["subnet-a", "subnet-b"]);
  });
});
