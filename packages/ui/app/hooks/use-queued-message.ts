"use client";

import { useCallback } from "react";
import { useMessageStore } from "@/lib/store/message/message-slice";
import type { QueuedSubmission } from "@/lib/store/message/message-types";
import type { MessagePart } from "@/lib/types";
import { getStreamControl } from "@/lib/store/message/sse-abort";
import { toast } from "@/components/ui/use-toast";
import type { FangornClient } from "@fangorn/core";

/**
 * Thin selector/dispatch layer over the message store's per-chat queued
 * submission.
 *
 * The queue itself lives in the store keyed by chat ID, so it survives
 * component unmount/remount; release happens from the followed execution's
 * terminal response_end (message-handlers), never from this hook or any
 * isStreaming transition.
 */
export function useQueuedSubmission(chatId: string | undefined) {
  const realChatId = chatId && chatId !== "new" ? chatId : undefined;

  const queued: QueuedSubmission | undefined = useMessageStore(
    useCallback(
      (s) => (realChatId ? s.queuedSubmissions?.[realChatId] : undefined),
      [realChatId],
    ),
  );

  /**
   * Enqueue fully-built parts (uploaded file references + text). Binds
   * followsExecutionId to the chat's in-flight execution when known (null
   * during the submit race — bound by message-core once the submission
   * returns). A second enqueue over a queued/sending item is rejected with
   * a visible toast; the existing item is never silently replaced. The
   * store action reconciles immediately after enqueue so an item whose
   * followed execution terminated while attachments were uploading cannot
   * be stranded.
   */
  const enqueue = useCallback(
    (
      parts: MessagePart[],
      parentId: string | null,
      client?: FangornClient,
    ): boolean => {
      if (!realChatId) return false;
      const store = useMessageStore.getState();
      const accepted = store.enqueueQueuedSubmission(
        realChatId,
        {
          parts,
          parentId,
          followsExecutionId:
            getStreamControl(realChatId)?.executionId ?? null,
          status: "queued",
        },
        client,
      );
      if (!accepted) {
        toast({
          title: "A message is already queued",
          description:
            "Only one follow-up can be queued per chat. Edit or cancel the queued message first.",
          variant: "destructive",
        });
      }
      return accepted;
    },
    [realChatId],
  );

  /**
   * Badge click: flip a queued/failed item to `editing` and hand its parts
   * back for restoration into the composer. Editing items never auto-send —
   * the release guard skips anything not in `queued` state.
   */
  const beginEdit = useCallback((): QueuedSubmission | null => {
    if (!realChatId) return null;
    const store = useMessageStore.getState();
    const item = store.queuedSubmissions?.[realChatId];
    if (!item || (item.status !== "queued" && item.status !== "failed")) {
      return null;
    }
    store.updateQueuedSubmissionStatus(realChatId, "editing");
    return item;
  }, [realChatId]);

  /** Explicit dequeue/cancel: drop the chat's queued submission. */
  const dequeue = useCallback(() => {
    if (!realChatId) return;
    useMessageStore.getState().dequeueQueuedSubmission(realChatId);
  }, [realChatId]);

  return { queued, enqueue, beginEdit, dequeue };
}
