/**
 * Admin write-error helpers in lib/react-query.ts.
 *
 * The HTTP client JSON-encodes a structured `detail` into ApiError.message, so
 * these helpers decide (a) whether a 409 is the revision check — the only 409
 * whose detail carries `current_revision` — rather than a name clash or a
 * built-in delete, and (b) what readable text a write error renders as.
 */

import { ApiError } from "@fangorn/core";

import { apiErrorMessage, isRevisionConflict } from "@/lib/react-query";

const STALE = JSON.stringify({
    message: "Skill changed since revision 3",
    expected_revision: 3,
    current_revision: 4,
});

describe("isRevisionConflict", () => {
    it("is true for a 409 carrying the revision detail", () => {
        expect(isRevisionConflict(new ApiError(STALE, 409))).toBe(true);
    });

    it("is false for other 409s, other statuses, and non-API errors", () => {
        expect(
            isRevisionConflict(new ApiError("Skill 'x' already exists", 409)),
        ).toBe(false);
        expect(isRevisionConflict(new ApiError(STALE, 422))).toBe(false);
        expect(isRevisionConflict(new Error(STALE))).toBe(false);
        expect(isRevisionConflict(new ApiError("null", 409))).toBe(false);
    });
});

describe("apiErrorMessage", () => {
    it("uses the message of a structured detail", () => {
        expect(apiErrorMessage(new ApiError(STALE, 409))).toBe(
            "Skill changed since revision 3",
        );
    });

    it("joins a validation list's msgs, tolerating bare entries", () => {
        const detail = JSON.stringify([{ msg: "too long" }, "odd", null]);
        expect(apiErrorMessage(new ApiError(detail, 422))).toBe(
            "too long; odd; null",
        );
    });

    it("passes a plain message through, and stringifies non-errors", () => {
        expect(apiErrorMessage(new ApiError("limit hit", 422))).toBe(
            "limit hit",
        );
        expect(apiErrorMessage(new ApiError("{\"other\":1}", 400))).toBe(
            "{\"other\":1}",
        );
        expect(apiErrorMessage("raw")).toBe("raw");
    });
});
