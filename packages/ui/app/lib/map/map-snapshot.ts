/**
 * Map snapshots for the agent's `ui.snapshot()`.
 *
 * The agent asks (a `capture_map_snapshot` UI action) and the browser answers
 * with a small JPEG of what the user sees: the MapLibre basemap canvas with the
 * deck.gl data canvas drawn over it. Both WebGL canvases are created with
 * `preserveDrawingBuffer` so their last frame is still readable here, outside
 * the render loop.
 *
 * Each mounted map viewport registers a capturer under its viewport id; a
 * capture goes to the same map the agent's other actions target
 * (`resolveTargetMapId`), falling back to any mounted map.
 */

import { resolveTargetMapId } from "@/lib/store/viewport-slice";

export const SNAPSHOT_DEFAULT_MAX_SIZE = 800;
export const SNAPSHOT_JPEG_QUALITY = 0.72;
/** How long a capture waits for layers, tiles and camera to settle. */
export const SNAPSHOT_SETTLE_TIMEOUT_MS = 5000;
const SETTLE_POLL_MS = 100;
/** The camera must be still this long before it counts as settled. */
export const SNAPSHOT_CAMERA_IDLE_MS = 400;

export interface MapSnapshot {
  /** Base64 of the JPEG, without a `data:` prefix. */
  imageBase64: string;
  mediaType: "image/jpeg";
  width: number;
  height: number;
}

export interface MapCapturer {
  /** The canvases to composite, bottom first (basemap, then data layers). */
  canvases: () => HTMLCanvasElement[];
  /** True once layers, tiles and the camera have settled. */
  isSettled: () => boolean;
}

const capturers = new Map<string, MapCapturer>();

/** Register a mounted map viewport. Returns the unregister function. */
export function registerMapCapturer(viewportId: string, capturer: MapCapturer): () => void {
  capturers.set(viewportId, capturer);
  return () => {
    if (capturers.get(viewportId) === capturer) capturers.delete(viewportId);
  };
}

/** Scale `width` x `height` so the longest edge is at most `maxSize` (never up). */
export function snapshotSize(
  width: number,
  height: number,
  maxSize: number,
): { width: number; height: number } {
  const longest = Math.max(width, height);
  const scale = longest > maxSize ? maxSize / longest : 1;
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Resolve once `isSettled()` holds, or after `timeoutMs` regardless. */
export async function waitUntilSettled(
  isSettled: () => boolean,
  timeoutMs: number = SNAPSHOT_SETTLE_TIMEOUT_MS,
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!isSettled() && Date.now() < deadline) {
    await wait(SETTLE_POLL_MS);
  }
}

/** The nearest opaque background behind `el`, else white. */
function opaqueBackground(el: HTMLElement): string {
  for (let node: HTMLElement | null = el; node; node = node.parentElement) {
    const color = getComputedStyle(node).backgroundColor;
    if (color && color !== "transparent" && !/rgba\(.*,\s*0\)$/.test(color)) {
      return color;
    }
  }
  return "#ffffff";
}

/**
 * Draw the canvases into one downscaled JPEG.
 *
 * Every canvas is stretched over the first one's CSS box (they share it: the
 * deck canvas overlays the basemap exactly), so device-pixel-ratio
 * differences between them do not shift the layers.
 */
export function composeSnapshot(
  canvases: HTMLCanvasElement[],
  maxSize: number,
  quality: number = SNAPSHOT_JPEG_QUALITY,
): MapSnapshot {
  const base = canvases.find((c) => c.width > 0 && c.height > 0);
  if (!base) throw new Error("The map has not drawn yet.");
  const cssWidth = base.clientWidth || base.width;
  const cssHeight = base.clientHeight || base.height;
  const { width, height } = snapshotSize(cssWidth, cssHeight, maxSize);

  const out = document.createElement("canvas");
  out.width = width;
  out.height = height;
  const ctx = out.getContext("2d");
  if (!ctx) throw new Error("The browser could not create a 2D canvas.");
  // JPEG has no alpha: start from the page background, not black.
  ctx.fillStyle = opaqueBackground(base);
  ctx.fillRect(0, 0, width, height);
  for (const canvas of canvases) {
    if (canvas.width > 0 && canvas.height > 0) {
      ctx.drawImage(canvas, 0, 0, width, height);
    }
  }
  const dataUrl = out.toDataURL("image/jpeg", quality);
  const comma = dataUrl.indexOf(",");
  return {
    imageBase64: comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl,
    mediaType: "image/jpeg",
    width,
    height,
  };
}

/**
 * Capture the target map once it has settled.
 *
 * @throws Error with a user-readable reason (no map open, nothing drawn) that
 *   is sent back to the agent verbatim.
 */
export async function captureMapSnapshot(
  maxSize: number = SNAPSHOT_DEFAULT_MAX_SIZE,
): Promise<MapSnapshot> {
  const targetId = resolveTargetMapId();
  const capturer =
    (targetId ? capturers.get(targetId) : undefined) ?? capturers.values().next().value;
  if (!capturer) {
    throw new Error(
      "No map is open in the workspace. Show a dataset or open the map viewport first.",
    );
  }
  await waitUntilSettled(capturer.isSettled);
  return composeSnapshot(capturer.canvases(), maxSize);
}
