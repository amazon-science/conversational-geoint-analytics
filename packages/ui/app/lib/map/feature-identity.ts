/**
 * Feature identity resolution
 *
 * Xylem guarantees every Feature has a top-level `id` field. This utility
 * centralizes the resolution logic so hover, click, selection highlight,
 * and the properties viewport all behave consistently.
 */

/**
 * Shape of a picked feature from deck.gl's PickingInfo.object.
 * Covers both GeoJSON features (with top-level id) and raw objects.
 */
export interface PickedFeature {
  id?: string | number | null;
  properties?: Record<string, unknown> | null;
}

/**
 * Resolve a stable feature ID from a picked object.
 *
 * Resolution order:
 * 1. Top-level Feature.id (Xylem emits this for spatial features)
 * 2. properties.id (legacy/external GeoJSON that includes id in properties)
 * 3. null (feature has no identity)
 */
export function resolveFeatureId(feature: PickedFeature | null | undefined): string | null {
  if (!feature) return null;

  // Prefer top-level GeoJSON Feature.id
  if (feature.id != null && feature.id !== "") {
    return String(feature.id);
  }

  // Fallback to properties.id
  const propsId = feature.properties?.id;
  if (propsId != null && propsId !== "") {
    return String(propsId);
  }

  return null;
}

/**
 * Build a namespaced selection key that prevents cross-dataset collisions.
 */
export function namespacedFeatureKey(datasetId: string, featureId: string): string {
  return `${datasetId}::${featureId}`;
}

/**
 * Parse a namespaced key back into its components.
 * Returns null if the key doesn't contain the separator.
 */
export function parseNamespacedKey(key: string): { datasetId: string; featureId: string } | null {
  const idx = key.indexOf("::");
  if (idx === -1) return null;
  return {
    datasetId: key.slice(0, idx),
    featureId: key.slice(idx + 2),
  };
}

/**
 * Check if a feature (by raw ID) is selected within a specific dataset.
 */
export function isFeatureSelected(
  selectedKeys: string[],
  datasetId: string,
  featureId: string,
): boolean {
  return selectedKeys.includes(namespacedFeatureKey(datasetId, featureId));
}

/**
 * Check if a feature (by raw ID) is the currently hovered feature for a dataset.
 */
export function isFeatureHovered(
  hoveredKey: string | null,
  datasetId: string,
  featureId: string,
): boolean {
  if (!hoveredKey) return false;
  return hoveredKey === namespacedFeatureKey(datasetId, featureId);
}
