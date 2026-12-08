/**
 * Answer the agent's `ui.snapshot()`: capture the map and post it back.
 *
 * The agent's sandbox is blocked until this reply lands (or its timeout
 * passes), so every path posts something: the image, or the reason there is
 * none, which the agent is told verbatim.
 */

import type { FangornClient, MapSnapshotSubmission } from "@fangorn/core";
import { captureMapSnapshot, SNAPSHOT_DEFAULT_MAX_SIZE } from "@/lib/map/map-snapshot";

export const SNAPSHOT_ACTION = "capture_map_snapshot";
const ERROR_MAX_CHARS = 500;

// Request ids already answered by this tab. A reconnect replays the stream's
// buffered events; a replayed request must not be captured and posted again.
const answered = new Set<string>();

/** Forget answered requests (test hook). */
export function resetAnsweredSnapshots(): void {
  answered.clear();
}

export async function answerMapSnapshotRequest(
  executionId: string,
  params: Record<string, unknown>,
  client: FangornClient | null,
): Promise<void> {
  const requestId = typeof params.request_id === "string" ? params.request_id : "";
  if (!requestId || answered.has(requestId)) return;
  if (!client) {
    console.warn("[map-snapshot] No client to answer the snapshot request");
    return;
  }
  answered.add(requestId);

  const maxSize =
    typeof params.max_size === "number" && params.max_size > 0
      ? params.max_size
      : SNAPSHOT_DEFAULT_MAX_SIZE;
  let reply: MapSnapshotSubmission;
  try {
    const shot = await captureMapSnapshot(maxSize);
    reply = {
      image_base64: shot.imageBase64,
      media_type: shot.mediaType,
      width: shot.width,
      height: shot.height,
    };
  } catch (err) {
    const reason = err instanceof Error ? err.message : String(err);
    reply = {
      error: reason.slice(0, ERROR_MAX_CHARS) || "The map could not be captured.",
      media_type: "image/jpeg",
    };
  }

  try {
    await client.entmoot.submitMapSnapshot(executionId, requestId, reply);
  } catch (err) {
    // The agent times out with a clear error; nothing more to do here.
    console.warn("[map-snapshot] Failed to post the snapshot reply", err);
  }
}
