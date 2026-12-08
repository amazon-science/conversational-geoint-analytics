import {
  isUrlSafe,
  isOriginMatch,
  isValidBridgeMessage,
  isPayloadWithinBounds,
  sanitizeContextResponse,
  sanitizeErrorMessage,
  sanitizeSandbox,
  MessageRateLimiter,
  DEFAULT_SANDBOX,
} from "@/lib/types/iframe-bridge";

describe("isUrlSafe", () => {
  it("allows https URLs", () => {
    expect(isUrlSafe("https://grafana.internal/d/abc")).toBe(true);
  });

  it("allows http URLs", () => {
    expect(isUrlSafe("http://localhost:3000")).toBe(true);
  });

  it("blocks javascript: protocol", () => {
    expect(isUrlSafe("javascript:alert(1)")).toBe(false);
  });

  it("blocks data: protocol", () => {
    expect(isUrlSafe("data:text/html,<script>alert(1)</script>")).toBe(false);
  });

  it("blocks file: protocol", () => {
    expect(isUrlSafe("file:///etc/passwd")).toBe(false);
  });

  it("blocks blob: protocol", () => {
    expect(isUrlSafe("blob:http://evil.com/abc")).toBe(false);
  });

  it("blocks vbscript: protocol", () => {
    expect(isUrlSafe("vbscript:msgbox")).toBe(false);
  });

  it("rejects empty hostname", () => {
    expect(isUrlSafe("https://")).toBe(false);
  });

  it("rejects invalid URLs", () => {
    expect(isUrlSafe("not a url")).toBe(false);
    expect(isUrlSafe("")).toBe(false);
  });

  it("allows single-slash relative paths", () => {
    expect(isUrlSafe("/mlflow")).toBe(true);
    expect(isUrlSafe("/grafana")).toBe(true);
    expect(isUrlSafe("/mlflow/static-files/main.js")).toBe(true);
    expect(isUrlSafe("/")).toBe(true);
  });

  it("blocks protocol-relative URLs (double slash)", () => {
    expect(isUrlSafe("//evil.com/attack")).toBe(false);
    expect(isUrlSafe("//evil.com")).toBe(false);
  });
});

describe("isOriginMatch", () => {
  it("matches exact origin", () => {
    expect(isOriginMatch("https://grafana.internal", "https://grafana.internal")).toBe(true);
  });

  it("matches subdomain", () => {
    expect(
      isOriginMatch("https://dashboards.grafana.internal", "https://grafana.internal"),
    ).toBe(true);
  });

  it("rejects prefix-overlap attacks", () => {
    // evil-grafana.internal must NOT match grafana.internal
    expect(
      isOriginMatch("https://evil-grafana.internal", "https://grafana.internal"),
    ).toBe(false);
  });

  it("rejects protocol mismatch", () => {
    expect(isOriginMatch("http://grafana.internal", "https://grafana.internal")).toBe(false);
  });

  it("rejects completely different origin", () => {
    expect(isOriginMatch("https://evil.com", "https://grafana.internal")).toBe(false);
  });

  it("handles invalid URLs gracefully", () => {
    expect(isOriginMatch("not-a-url", "https://grafana.internal")).toBe(false);
    expect(isOriginMatch("https://grafana.internal", "not-a-url")).toBe(false);
  });
});

describe("sanitizeSandbox", () => {
  it("returns default when undefined", () => {
    expect(sanitizeSandbox(undefined)).toBe(DEFAULT_SANDBOX);
  });

  it("preserves allowed tokens", () => {
    expect(sanitizeSandbox("allow-scripts allow-forms")).toBe("allow-scripts allow-forms");
  });

  it("strips dangerous tokens", () => {
    expect(sanitizeSandbox("allow-scripts allow-top-navigation allow-modals")).toBe(
      "allow-scripts",
    );
  });

  it("strips unknown tokens", () => {
    expect(sanitizeSandbox("allow-scripts made-up-token")).toBe("allow-scripts");
  });

  it("returns default if all tokens are stripped", () => {
    expect(sanitizeSandbox("allow-top-navigation allow-modals")).toBe(DEFAULT_SANDBOX);
  });

  it("strips allow-top-navigation-by-user-activation", () => {
    expect(sanitizeSandbox("allow-scripts allow-top-navigation-by-user-activation")).toBe(
      "allow-scripts",
    );
  });
});

describe("isValidBridgeMessage", () => {
  it("accepts valid fangorn messages", () => {
    expect(isValidBridgeMessage({ type: "fangorn:context", payload: {} })).toBe(true);
    expect(isValidBridgeMessage({ type: "fangorn:ack" })).toBe(true);
    expect(isValidBridgeMessage({ type: "fangorn:error", payload: { message: "x" } })).toBe(true);
  });

  it("rejects non-fangorn types", () => {
    expect(isValidBridgeMessage({ type: "webpack:hmr" })).toBe(false);
    expect(isValidBridgeMessage({ type: "random" })).toBe(false);
  });

  it("rejects non-objects", () => {
    expect(isValidBridgeMessage(null)).toBe(false);
    expect(isValidBridgeMessage("string")).toBe(false);
    expect(isValidBridgeMessage(42)).toBe(false);
    expect(isValidBridgeMessage(undefined)).toBe(false);
  });

  it("rejects objects without type", () => {
    expect(isValidBridgeMessage({ payload: {} })).toBe(false);
    expect(isValidBridgeMessage({ type: 123 })).toBe(false);
  });
});

describe("isPayloadWithinBounds", () => {
  it("allows small payloads", () => {
    expect(isPayloadWithinBounds({ text: "hello" })).toBe(true);
  });

  it("rejects oversized payloads", () => {
    const huge = { text: "x".repeat(600_000) };
    expect(isPayloadWithinBounds(huge)).toBe(false);
  });

  it("rejects circular references", () => {
    const circular: Record<string, unknown> = {};
    circular.self = circular;
    expect(isPayloadWithinBounds(circular)).toBe(false);
  });
});

describe("sanitizeContextResponse", () => {
  it("returns null for non-objects", () => {
    expect(sanitizeContextResponse(null)).toBeNull();
    expect(sanitizeContextResponse("string")).toBeNull();
    expect(sanitizeContextResponse(42)).toBeNull();
  });

  it("truncates long fields", () => {
    const result = sanitizeContextResponse({
      url: "x".repeat(5000),
      title: "y".repeat(1000),
      text: "z".repeat(100_000),
    });
    expect(result!.url.length).toBe(2048);
    expect(result!.title.length).toBe(500);
    expect(result!.text!.length).toBe(50_000);
  });

  it("validates formFields structure", () => {
    const result = sanitizeContextResponse({
      url: "https://example.com",
      title: "Test",
      formFields: [
        { name: "user", value: "admin", type: "text" },
        { name: 123, value: "bad", type: "text" }, // invalid, filtered
        "not an object", // invalid, filtered
      ],
    });
    expect(result!.formFields).toHaveLength(1);
    expect(result!.formFields![0].name).toBe("user");
  });

  it("caps formFields count", () => {
    const fields = Array.from({ length: 300 }, (_, i) => ({
      name: `field${i}`,
      value: "v",
      type: "text",
    }));
    const result = sanitizeContextResponse({
      url: "https://example.com",
      title: "Test",
      formFields: fields,
    });
    expect(result!.formFields).toHaveLength(200);
  });
});

describe("sanitizeErrorMessage", () => {
  it("extracts message string", () => {
    expect(sanitizeErrorMessage({ message: "something broke" })).toBe("something broke");
  });

  it("truncates long messages", () => {
    expect(sanitizeErrorMessage({ message: "x".repeat(1000) }).length).toBe(500);
  });

  it("returns fallback for non-string message", () => {
    expect(sanitizeErrorMessage({ message: 123 })).toBe("Unknown error");
    expect(sanitizeErrorMessage(null)).toBe("Unknown error");
    expect(sanitizeErrorMessage({})).toBe("Unknown error");
  });
});

describe("MessageRateLimiter", () => {
  it("allows messages within limit", () => {
    const limiter = new MessageRateLimiter(5, 1000);
    for (let i = 0; i < 5; i++) {
      expect(limiter.allow()).toBe(true);
    }
  });

  it("blocks messages exceeding limit", () => {
    const limiter = new MessageRateLimiter(3, 1000);
    expect(limiter.allow()).toBe(true);
    expect(limiter.allow()).toBe(true);
    expect(limiter.allow()).toBe(true);
    expect(limiter.allow()).toBe(false);
  });

  it("resets correctly", () => {
    const limiter = new MessageRateLimiter(2, 1000);
    limiter.allow();
    limiter.allow();
    expect(limiter.allow()).toBe(false);
    limiter.reset();
    expect(limiter.allow()).toBe(true);
  });
});
