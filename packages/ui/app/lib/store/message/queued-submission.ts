// One full queued follow-up submission per chat.
//
// The queue lives in the message store keyed by chat ID (session memory
// only), so it survives chat-input/viewport unmount and remount. Release is
// driven by the followed execution's terminal `response_end` event — never
// by a component's isStreaming transition. State machine:
//
//   (enqueue) → queued ──terminal response_end──▶ sending
//                  │                                 │ accepted (execution id)
//                  │ badge click                     ▼
//                  ▼                              (removed)
//               editing (parts restored to composer; never auto-sends)
//
//   sending ──pre-acceptance failure──▶ failed (retained for retry/edit)

import type { MessageState, QueuedSubmission, QueuedSubmissionStatus } from '@/lib/store/message/message-types';
import {
  getStreamControl,
  getCurrentClient,
} from '@/lib/store/message/sse-abort';
import { startMessageGeneration } from '@/lib/store/message/message-core';
import type { FangornClient } from '@fangorn/core';

type SetState = (
  state:
    | Partial<MessageState>
    | ((state: MessageState) => Partial<MessageState>),
) => void;
type Get = () => MessageState;

/**
 * Enqueue one full submission for the chat.
 *
 * Returns false — leaving the existing item untouched — when the chat
 * already holds a `queued` or `sending` item: a second enqueue must never
 * silently replace the first (callers show visible feedback). Items in
 * `editing`/`failed` state ARE replaced: their parts are in the composer's
 * hands and re-submitting them is the retry/edit flow consuming them.
 */
export const enqueueQueuedSubmission = (
  get: Get,
  set: SetState,
  chatId: string,
  submission: QueuedSubmission,
): boolean => {
  const existing = get().queuedSubmissions?.[chatId];
  if (existing && (existing.status === 'queued' || existing.status === 'sending')) {
    return false;
  }
  set((state) => ({
    queuedSubmissions: {
      ...state.queuedSubmissions,
      [chatId]: submission,
    },
  }));
  return true;
};

/** Patch the queued item's status (and optional error). No-op when absent. */
export const updateQueuedSubmissionStatus = (
  get: Get,
  set: SetState,
  chatId: string,
  status: QueuedSubmissionStatus,
  error?: string,
): void => {
  const existing = get().queuedSubmissions?.[chatId];
  if (!existing) return;
  set((state) => ({
    queuedSubmissions: {
      ...state.queuedSubmissions,
      [chatId]: { ...existing, status, error },
    },
  }));
};

/** Explicit dequeue/cancel: drop the chat's queued submission entirely. */
export const dequeueQueuedSubmission = (
  get: Get,
  set: SetState,
  chatId: string,
): void => {
  if (!get().queuedSubmissions?.[chatId]) return;
  set((state) => {
    const { [chatId]: _dropped, ...rest } = state.queuedSubmissions;
    return { queuedSubmissions: rest };
  });
};

/**
 * Guarded release: dispatch the chat's `queued` item through the normal
 * submission path.
 *
 * Guards (all synchronous, so duplicate terminal events cannot double-fire):
 * - only a `queued` item releases — `editing` can never race an automatic
 *   release, `sending` means a release already claimed it;
 * - a bound item releases only from ITS execution's terminal event; a null
 *   followsExecutionId (queued during the submit race, never bound) releases
 *   from any terminal event of this chat.
 *
 * The item flips to `sending` before dispatch and is removed only once the
 * next submission is accepted with an execution id. A pre-acceptance failure
 * retains it as `failed` for retry/edit.
 */
export const releaseQueuedSubmission = async (
  get: Get,
  set: SetState,
  chatId: string,
  executionId: string | null,
  client?: FangornClient,
): Promise<void> => {
  const item = get().queuedSubmissions?.[chatId];
  if (!item || item.status !== 'queued') return;
  if (
    item.followsExecutionId !== null &&
    executionId !== null &&
    item.followsExecutionId !== executionId
  ) {
    return;
  }

  // Claim the item synchronously — a duplicate terminal event arriving after
  // this point finds no 'queued' item and is a no-op (release exactly once).
  set((state) => ({
    queuedSubmissions: {
      ...state.queuedSubmissions,
      [chatId]: { ...item, status: 'sending', error: undefined },
    },
  }));

  const resolvedClient =
    client ?? getStreamControl(chatId)?.client ?? getCurrentClient();
  if (!resolvedClient) {
    updateQueuedSubmissionStatus(
      get,
      set,
      chatId,
      'failed',
      'No client available to send the queued message',
    );
    return;
  }

  // Thread after the freshest response leaf — the followed execution's
  // response landed after the parent captured at enqueue time.
  const state = get();
  const path = state.activeMessagePath[chatId] || [];
  let parentId = item.parentId;
  for (let i = path.length - 1; i >= 0; i--) {
    const m = state.messages[path[i]];
    if (m && m.kind === 'response') {
      parentId = m.message_id;
      break;
    }
  }

  let accepted = false;
  try {
    await startMessageGeneration(
      resolvedClient,
      get,
      set,
      chatId,
      item.parts,
      parentId,
      {
        onAccepted: () => {
          // Acceptance point: the next submission has an execution id — the
          // queued item is now owned by the normal submission path.
          accepted = true;
          set((s) => {
            const { [chatId]: _released, ...rest } = s.queuedSubmissions;
            return { queuedSubmissions: rest };
          });
        },
      },
    );
  } catch (error) {
    // startMessageGeneration contains its own error handling; this only
    // catches aborts and unexpected synchronous throws.
    console.debug('Queued submission dispatch interrupted:', error);
  }

  if (!accepted) {
    const current = get().queuedSubmissions?.[chatId];
    if (current && current.status === 'sending') {
      updateQueuedSubmissionStatus(
        get,
        set,
        chatId,
        'failed',
        get().error ?? 'The queued message could not be submitted',
      );
    }
  }
};

/**
 * Reconcile after enqueue: if the followed execution's terminal
 * event arrived while attachments were uploading, the queued item would be
 * stranded — no future response_end will release it. Run the same guarded
 * release when nothing for this chat is verifiably still in flight.
 */
export const reconcileQueuedSubmission = (
  get: Get,
  set: SetState,
  chatId: string,
  client?: FangornClient,
): void => {
  const item = get().queuedSubmissions?.[chatId];
  if (!item || item.status !== 'queued') return;

  // A live (non-terminal) stream control means the followed execution is
  // still running — its response_end will release the item.
  const control = getStreamControl(chatId);
  if (control && control.phase !== 'terminal') return;

  // Belt-and-braces: an active generation tracked for this chat also means
  // a terminal event is still coming.
  const generationChats = get().activeGenerationChats ?? {};
  if (Object.values(generationChats).includes(chatId)) return;

  void releaseQueuedSubmission(get, set, chatId, item.followsExecutionId, client);
};
