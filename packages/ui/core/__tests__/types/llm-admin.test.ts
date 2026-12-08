import { describe, it, expect } from "vitest";
import {
    modelRefKey,
    ruleMatchesRef,
    ruleSelector,
} from "../../src/types/llm-admin.js";
import type { ModelIdPolicyRule, ModelRef } from "../../src/types/llm-admin.js";

/**
 * ruleMatchesRef mirrors entmoot/domain/model_governance.py::_rule_matches:
 * fnmatchcase glob on model_id (only * and ? are special — the server's
 * pattern charset forbids brackets) plus exact equality on each non-null
 * selector dimension. These cases pin that mirror so client previews decide
 * exactly what the server would.
 *
 * modelRefKey and ruleSelector mirror the composite identities the API uses
 * to reject duplicate chain members and ambiguous governance rules.
 */

function ref(overrides: Partial<ModelRef> = {}): ModelRef {
    return {
        provider: "bedrock_runtime",
        model_id: "anthropic.claude-sonnet",
        region: "us-east-1",
        project_id: null,
        routing_scope: "regional",
        geography: null,
        ...overrides,
    } as ModelRef;
}

function rule(overrides: Partial<ModelIdPolicyRule> = {}): ModelIdPolicyRule {
    return {
        model_id_pattern: "*",
        action: "allow",
        provider: null,
        routing_scope: null,
        geography: null,
        region: null,
        ...overrides,
    } as ModelIdPolicyRule;
}

describe("ruleMatchesRef glob semantics", () => {
    it("matches everything with a bare *", () => {
        expect(ruleMatchesRef(rule(), ref())).toBe(true);
    });

    it("matches a prefix glob and rejects non-matching ids", () => {
        const r = rule({ model_id_pattern: "anthropic.*" });
        expect(ruleMatchesRef(r, ref())).toBe(true);
        expect(ruleMatchesRef(r, ref({ model_id: "amazon.nova-lite" }))).toBe(
            false,
        );
    });

    it("* matches an empty run (fnmatch semantics)", () => {
        const r = rule({ model_id_pattern: "anthropic.claude-sonnet*" });
        expect(ruleMatchesRef(r, ref())).toBe(true);
    });

    it("? matches exactly one character", () => {
        const r = rule({ model_id_pattern: "anthropic.claude-sonne?" });
        expect(ruleMatchesRef(r, ref())).toBe(true);
        expect(
            ruleMatchesRef(r, ref({ model_id: "anthropic.claude-sonnet-4" })),
        ).toBe(false);
        expect(
            ruleMatchesRef(r, ref({ model_id: "anthropic.claude-sonne" })),
        ).toBe(false);
    });

    it("treats regex metacharacters in the pattern as literals", () => {
        // The '.' must not act as a regex wildcard.
        const r = rule({ model_id_pattern: "anthropic.claude-sonnet" });
        expect(
            ruleMatchesRef(r, ref({ model_id: "anthropicXclaude-sonnet" })),
        ).toBe(false);
        expect(ruleMatchesRef(r, ref())).toBe(true);
    });

    it("is case-sensitive, like fnmatchcase", () => {
        const r = rule({ model_id_pattern: "Anthropic.*" });
        expect(ruleMatchesRef(r, ref())).toBe(false);
    });

    it("the pattern is anchored — no substring matches", () => {
        const r = rule({ model_id_pattern: "claude" });
        expect(ruleMatchesRef(r, ref())).toBe(false);
    });
});

describe("ruleMatchesRef selector dimensions", () => {
    it("a null dimension is a wildcard", () => {
        expect(
            ruleMatchesRef(rule(), ref({ geography: "us", region: "us-west-2" })),
        ).toBe(true);
    });

    it("filters on provider", () => {
        const r = rule({ provider: "bedrock_runtime" as never });
        expect(ruleMatchesRef(r, ref())).toBe(true);
        expect(
            ruleMatchesRef(r, ref({ provider: "vertex_ai" as never })),
        ).toBe(false);
    });

    it("filters on routing_scope", () => {
        const r = rule({ routing_scope: "regional" as never });
        expect(ruleMatchesRef(r, ref())).toBe(true);
        expect(
            ruleMatchesRef(r, ref({ routing_scope: "global" as never })),
        ).toBe(false);
    });

    it("filters on geography, including a ref with no geography", () => {
        const r = rule({ geography: "us" });
        expect(ruleMatchesRef(r, ref({ geography: "us" }))).toBe(true);
        expect(ruleMatchesRef(r, ref({ geography: "eu" }))).toBe(false);
        // ref.geography null/undefined never equals a set filter.
        expect(ruleMatchesRef(r, ref({ geography: null }))).toBe(false);
        expect(ruleMatchesRef(r, ref({ geography: undefined }))).toBe(false);
    });

    it("filters on region", () => {
        const r = rule({ region: "us-east-1" });
        expect(ruleMatchesRef(r, ref())).toBe(true);
        expect(ruleMatchesRef(r, ref({ region: "us-west-2" }))).toBe(false);
    });

    it("all dimensions must hold together", () => {
        const r = rule({
            model_id_pattern: "anthropic.*",
            provider: "bedrock_runtime" as never,
            region: "us-east-1",
        });
        expect(ruleMatchesRef(r, ref())).toBe(true);
        expect(ruleMatchesRef(r, ref({ region: "us-west-2" }))).toBe(false);
    });
});

describe("modelRefKey", () => {
    it("joins provider, region, project_id and model_id", () => {
        expect(modelRefKey(ref())).toBe(
            "bedrock_runtime|us-east-1||anthropic.claude-sonnet",
        );
    });

    it("renders an absent project_id as an empty segment", () => {
        expect(modelRefKey(ref({ project_id: undefined }))).toBe(
            modelRefKey(ref({ project_id: null })),
        );
    });

    it("includes a present project_id", () => {
        expect(modelRefKey(ref({ project_id: "proj-1" }))).toBe(
            "bedrock_runtime|us-east-1|proj-1|anthropic.claude-sonnet",
        );
    });

    it("distinguishes the same model in two regions", () => {
        expect(modelRefKey(ref())).not.toBe(
            modelRefKey(ref({ region: "eu-west-1" })),
        );
    });
});

describe("ruleSelector", () => {
    it("renders unset dimensions as empty segments", () => {
        expect(ruleSelector(rule())).toBe("*||||");
    });

    it("includes every set dimension in order", () => {
        expect(
            ruleSelector(
                rule({
                    model_id_pattern: "anthropic.*",
                    provider: "bedrock_runtime" as never,
                    routing_scope: "regional" as never,
                    geography: "us" as never,
                    region: "us-east-1",
                }),
            ),
        ).toBe("anthropic.*|bedrock_runtime|regional|us|us-east-1");
    });

    it("separates rules that differ only in one dimension", () => {
        expect(ruleSelector(rule({ region: "us-east-1" }))).not.toBe(
            ruleSelector(rule({ region: "eu-west-1" })),
        );
    });

    it("ignores the action — two actions on one selector are ambiguous", () => {
        expect(ruleSelector(rule({ action: "deny" as never }))).toBe(
            ruleSelector(rule({ action: "allow" as never })),
        );
    });
});
