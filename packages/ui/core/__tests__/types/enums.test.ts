import { describe, it, expect } from "vitest";
import {
    CapabilityKind,
    DataStructure,
    DatasetStatus,
    FillPattern,
    HealthStatus,
    TableFormat,
    ToolContentType,
    TransportType,
    ExecutionMode,
    ExecutionStatus,
    ExecutionType,
    LLMProvider,
    MessagePartKind,
    MessageRole,
    ModelAvailability,
    ModelPolicyAction,
    ModelRoutingScope,
} from "../../src/types/enums.js";

/**
 * Contract: enums.ts exports one const value-map per API enum. Each map's
 * values are the exact wire strings the Xylem/Entmoot REST APIs accept
 * (generated from the OpenAPI specs). Consumers switch on and send these
 * values, so:
 *   - every map must expose the complete set of wire values (no member
 *     silently dropped or added by codegen);
 *   - values must be unique within a map (two keys mapping to the same
 *     wire value would make reverse lookups ambiguous);
 *   - keys follow UPPER_SNAKE_CASE naming.
 */

const ALL_ENUMS: Record<string, Record<string, string>> = {
    CapabilityKind,
    DataStructure,
    DatasetStatus,
    FillPattern,
    HealthStatus,
    TableFormat,
    ToolContentType,
    TransportType,
    ExecutionMode,
    ExecutionStatus,
    ExecutionType,
    LLMProvider,
    MessagePartKind,
    MessageRole,
    ModelAvailability,
    ModelPolicyAction,
    ModelRoutingScope,
};

describe("enum value maps — generic invariants", () => {
    it.each(Object.entries(ALL_ENUMS))(
        "%s has unique string values and UPPER_SNAKE_CASE keys",
        (_name, map) => {
            const keys = Object.keys(map);
            const values = Object.values(map);
            expect(keys.length).toBeGreaterThan(0);
            for (const key of keys) {
                expect(key).toMatch(/^[A-Z][A-Z0-9_]*$/);
            }
            for (const value of values) {
                expect(typeof value).toBe("string");
                // Wire values are lowercase tokens (may contain - or _).
                expect(value).toMatch(/^[a-z][a-z0-9_-]*$/);
            }
            expect(new Set(values).size).toBe(values.length);
        },
    );
});

describe("wire value sets (Xylem)", () => {
    it("CapabilityKind covers all data capability kinds", () => {
        expect(Object.values(CapabilityKind).sort()).toEqual(
            ["bytes", "compute", "tabular", "tensor", "text"].sort(),
        );
    });

    it("DataStructure covers structured/unstructured/blob", () => {
        expect(Object.values(DataStructure).sort()).toEqual(
            ["blob", "structured", "unstructured"].sort(),
        );
    });

    it("DatasetStatus covers the full dataset lifecycle", () => {
        expect(Object.values(DatasetStatus).sort()).toEqual(
            [
                "pending",
                "collecting",
                "processing",
                "complete",
                "empty",
                "failed",
                "expired",
            ].sort(),
        );
    });

    it("FillPattern covers snapshot/streaming/static", () => {
        expect(Object.values(FillPattern).sort()).toEqual(
            ["snapshot", "static", "streaming"].sort(),
        );
    });

    it("HealthStatus covers server health states", () => {
        expect(Object.values(HealthStatus).sort()).toEqual(
            ["degraded", "healthy", "unknown", "unreachable"].sort(),
        );
    });

    it("TableFormat covers parquet/iceberg", () => {
        expect(Object.values(TableFormat).sort()).toEqual(
            ["iceberg", "parquet"].sort(),
        );
    });

    it("ToolContentType covers MCP content types", () => {
        expect(Object.values(ToolContentType).sort()).toEqual(
            ["image", "resource", "text"].sort(),
        );
    });

    it("TransportType uses hyphenated wire value for streamable HTTP", () => {
        // The key is STREAMABLE_HTTP but the wire value is hyphenated —
        // a naive key-lowering codegen bug would break MCP registration.
        expect(TransportType.STREAMABLE_HTTP).toBe("streamable-http");
        expect(Object.values(TransportType).sort()).toEqual(
            ["sse", "stdio", "streamable-http"].sort(),
        );
    });
});

describe("wire value sets (Entmoot)", () => {
    it("ExecutionMode covers chat/script", () => {
        expect(Object.values(ExecutionMode).sort()).toEqual(
            ["chat", "script"].sort(),
        );
    });

    it("ExecutionStatus covers the full execution lifecycle", () => {
        // AWAITING_TRAINING must keep its underscore wire form.
        expect(ExecutionStatus.AWAITING_TRAINING).toBe("awaiting_training");
        expect(Object.values(ExecutionStatus).sort()).toEqual(
            [
                "queued",
                "running",
                "awaiting_training",
                "completed",
                "failed",
                "cancelling",
                "cancelled",
            ].sort(),
        );
    });

    it("ExecutionType covers agent/script", () => {
        expect(Object.values(ExecutionType).sort()).toEqual(
            ["agent", "script"].sort(),
        );
    });

    it("LLMProvider covers the Bedrock and OpenAI-compatible provider adapters", () => {
        expect(Object.values(LLMProvider).sort()).toEqual(
            ["bedrock_mantle", "bedrock_runtime", "openai_compatible"].sort(),
        );
    });

    it("MessagePartKind uses hyphenated wire values for tool parts", () => {
        // TOOL_CALL / TOOL_RETURN are hyphenated on the wire, not underscored.
        expect(MessagePartKind.TOOL_CALL).toBe("tool-call");
        expect(MessagePartKind.TOOL_RETURN).toBe("tool-return");
        expect(Object.values(MessagePartKind).sort()).toEqual(
            [
                "text",
                "image",
                "document",
                "tool-call",
                "tool-return",
                "reasoning",
                "citation",
                "error",
            ].sort(),
        );
    });

    it("MessageRole covers user/assistant/system/tool", () => {
        expect(Object.values(MessageRole).sort()).toEqual(
            ["assistant", "system", "tool", "user"].sort(),
        );
    });

    it("ModelAvailability covers discovery availability states", () => {
        expect(Object.values(ModelAvailability).sort()).toEqual(
            [
                "available",
                "legacy",
                "stale",
                "unauthorized",
                "unavailable",
                "unsupported",
            ].sort(),
        );
    });

    it("ModelPolicyAction covers allow/deny", () => {
        expect(Object.values(ModelPolicyAction).sort()).toEqual(
            ["allow", "deny"].sort(),
        );
    });

    it("ModelRoutingScope covers every routing reference shape", () => {
        expect(Object.values(ModelRoutingScope).sort()).toEqual(
            ["application_profile", "cris", "regional"].sort(),
        );
    });
});
