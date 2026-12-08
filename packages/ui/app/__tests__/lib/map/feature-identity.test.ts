/**
 * Contract under test — lib/map/feature-identity.ts
 *
 * - resolveFeatureId(feature): returns a string ID from Feature.id or
 *   properties.id, or null for anonymous features.
 * - namespacedFeatureKey(datasetId, featureId): returns "dataset::featureId"
 * - parseNamespacedKey(key): reverses a namespaced key, or null if invalid
 * - isFeatureSelected(keys, datasetId, featureId): checks membership
 * - isFeatureHovered(hoveredKey, datasetId, featureId): checks equality
 */

import {
  resolveFeatureId,
  namespacedFeatureKey,
  parseNamespacedKey,
  isFeatureSelected,
  isFeatureHovered,
} from "@/lib/map/feature-identity";

describe("resolveFeatureId", () => {
  it("returns null for null input", () => {
    expect(resolveFeatureId(null)).toBeNull();
  });

  it("returns null for undefined input", () => {
    expect(resolveFeatureId(undefined)).toBeNull();
  });

  it("returns top-level string id", () => {
    expect(resolveFeatureId({ id: "us7000st41" })).toBe("us7000st41");
  });

  it("returns top-level numeric id as string", () => {
    expect(resolveFeatureId({ id: 70540 })).toBe("70540");
  });

  it("returns properties.id when top-level id is absent", () => {
    expect(
      resolveFeatureId({ properties: { id: "fallback-id" } }),
    ).toBe("fallback-id");
  });

  it("prefers top-level id over properties.id", () => {
    expect(
      resolveFeatureId({ id: "top-level", properties: { id: "prop-level" } }),
    ).toBe("top-level");
  });

  it("returns null when both id and properties.id are absent", () => {
    expect(
      resolveFeatureId({ properties: { name: "Penrose Airport" } }),
    ).toBeNull();
  });

  it("returns null for empty string id", () => {
    expect(resolveFeatureId({ id: "" })).toBeNull();
  });

  it("returns null for null id value", () => {
    expect(resolveFeatureId({ id: null })).toBeNull();
  });

  it("handles feature with empty properties", () => {
    expect(resolveFeatureId({ id: "valid", properties: {} })).toBe("valid");
  });

  it("handles synthesized index IDs from Xylem", () => {
    expect(resolveFeatureId({ id: "__idx_0" })).toBe("__idx_0");
    expect(resolveFeatureId({ id: "__idx_100" })).toBe("__idx_100");
  });
});

describe("namespacedFeatureKey", () => {
  it("creates a dataset::featureId key", () => {
    expect(namespacedFeatureKey("cedar-bb2818e3f49d", "70540")).toBe(
      "cedar-bb2818e3f49d::70540",
    );
  });

  it("handles empty featureId", () => {
    expect(namespacedFeatureKey("ds", "")).toBe("ds::");
  });
});

describe("parseNamespacedKey", () => {
  it("parses a valid namespaced key", () => {
    expect(parseNamespacedKey("cedar-bb2818e3f49d::70540")).toEqual({
      datasetId: "cedar-bb2818e3f49d",
      featureId: "70540",
    });
  });

  it("returns null for a key without separator", () => {
    expect(parseNamespacedKey("plain-id")).toBeNull();
  });

  it("handles featureId containing colons", () => {
    // Only first :: is the separator
    expect(parseNamespacedKey("ds::feat::extra")).toEqual({
      datasetId: "ds",
      featureId: "feat::extra",
    });
  });
});

describe("isFeatureSelected", () => {
  const selectedKeys = [
    "dataset-a::feat-1",
    "dataset-a::feat-2",
    "dataset-b::feat-1",
  ];

  it("returns true for a selected feature", () => {
    expect(isFeatureSelected(selectedKeys, "dataset-a", "feat-1")).toBe(true);
  });

  it("returns false for unselected feature", () => {
    expect(isFeatureSelected(selectedKeys, "dataset-a", "feat-3")).toBe(false);
  });

  it("does not cross-select between datasets", () => {
    // feat-2 is selected in dataset-a but not dataset-b
    expect(isFeatureSelected(selectedKeys, "dataset-b", "feat-2")).toBe(false);
  });

  it("returns false for empty selection", () => {
    expect(isFeatureSelected([], "dataset-a", "feat-1")).toBe(false);
  });
});

describe("isFeatureHovered", () => {
  it("returns true when hovered key matches", () => {
    expect(isFeatureHovered("ds-1::feat-5", "ds-1", "feat-5")).toBe(true);
  });

  it("returns false when hovered key does not match", () => {
    expect(isFeatureHovered("ds-1::feat-5", "ds-1", "feat-6")).toBe(false);
  });

  it("returns false when hoveredKey is null", () => {
    expect(isFeatureHovered(null, "ds-1", "feat-5")).toBe(false);
  });

  it("does not cross-match between datasets", () => {
    expect(isFeatureHovered("ds-1::feat-5", "ds-2", "feat-5")).toBe(false);
  });
});
