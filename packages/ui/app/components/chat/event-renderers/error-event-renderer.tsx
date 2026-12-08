'use client';

import React from 'react';
import { useRouter } from 'next/navigation';
import { ErrorEvent, EventRendererProps } from '@/lib/services/streaming-types';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { cn } from '@/lib/utils';
import { TriangleAlert } from 'lucide-react';

/**
 * Error code meaning the chat SESSION cannot serve further turns (!425
 * follow-up). Raised by the history-load guards in
 * `ChatExecutor._build_history`; see `ErrorCode.SESSION_UNRECOVERABLE` in
 * heartwood for the contract. Retrying in the same chat re-raises, so these
 * errors get session-level copy and a start-a-new-chat affordance instead of
 * the generic "try again" card.
 */
const SESSION_UNRECOVERABLE = 'SESSION_UNRECOVERABLE';

const SESSION_ERROR_TITLE = 'Session Unavailable';
const SESSION_ERROR_MESSAGE =
  'This chat could not be restored, so the conversation cannot continue. ' +
  'Retrying in this chat will fail again — start a new chat to keep working.';

/** Error-surface fill and border. Each hex literal appears exactly once —
 *  Tailwind's scanner needs literal class strings, so they cannot be composed
 *  from a bare colour value. The action button reuses the border and dims on
 *  hover rather than introducing a third literal. */
const ERROR_SURFACE_FILL = 'bg-[#F2D4D1]';
const ERROR_SURFACE_BORDER = 'border-[#E8B4B0]';

export const ErrorEventRenderer: React.FC<
  Omit<EventRendererProps<ErrorEvent>, 'isInline'>
> = ({ event, isLatest = false, className = '' }) => {
  if (event.error_code === SESSION_UNRECOVERABLE) {
    // The server's message is generic "please try again" copy, which is wrong
    // here — retrying cannot succeed. Say what actually happened instead.
    return (
      <ErrorCard
        title={SESSION_ERROR_TITLE}
        message={SESSION_ERROR_MESSAGE}
        isLatest={isLatest}
        className={className}
        scope="session"
        action={<StartNewChatAction />}
      />
    );
  }

  return (
    <ErrorCard
      title={formatErrorType(event.error_type)}
      message={event.message}
      isLatest={isLatest}
      className={className}
      scope="turn"
    />
  );
};

interface ErrorCardProps {
  title: string;
  message: string;
  isLatest: boolean;
  className: string;
  /** Whether the failure belongs to the turn or the whole session. Exposed as
   *  `data-error-scope` for tests and styling hooks. */
  scope: 'turn' | 'session';
  /** Optional recovery affordance rendered below the message. */
  action?: React.ReactNode;
}

/** Presentational error card. Router- and store-free: any interactive
 *  affordance arrives via `action` as an already-built element, so only that
 *  child runs hooks. */
const ErrorCard: React.FC<ErrorCardProps> = ({
  title,
  message,
  isLatest,
  className,
  scope,
  action,
}) => (
  <div
    className={cn(
      'rounded-lg border bg-card',
      isLatest ? 'border-error' : 'border-subtle',
      className,
    )}
    data-error-scope={scope}
  >
    <div className="flex items-center gap-2 px-3 py-2">
      <TriangleAlert className="h-3.5 w-3.5 text-error-text flex-shrink-0" />
      <span className="text-xs font-medium text-error-text">{title}</span>
    </div>

    <div className="px-3 pb-2.5">
      <div
        className={cn(
          'rounded-md border px-3 py-2',
          ERROR_SURFACE_FILL,
          ERROR_SURFACE_BORDER,
        )}
      >
        <div className={cn('flex gap-2', action ? 'items-start' : 'items-center')}>
          <TriangleAlert
            className={cn(
              'h-3.5 w-3.5 text-error-text flex-shrink-0',
              action && 'mt-0.5',
            )}
          />
          <p className="text-xs text-error-text">{message}</p>
        </div>
        {action}
      </div>
    </div>
  </div>
);

/**
 * Recovery affordance for an unrecoverable session: clear the in-memory chat
 * state and navigate to the new-chat route, mirroring the header's home action.
 */
const StartNewChatAction: React.FC = () => {
  const router = useRouter();

  const handleClick = (e: React.MouseEvent<HTMLButtonElement>) => {
    // The enclosing event-stream item toggles expansion on click.
    e.stopPropagation();
    useMessageStore.getState().clearMessages();
    router.push('/');
  };

  return (
    <button
      type="button"
      onClick={handleClick}
      className={cn(
        'mt-2 ml-5 inline-flex items-center rounded-md border bg-card px-2 py-1',
        'text-xs font-medium text-error-text transition-opacity hover:opacity-80',
        ERROR_SURFACE_BORDER,
      )}
    >
      Start a new chat
    </button>
  );
};

function formatErrorType(errorType: string): string {
  if (!errorType) return 'Error';
  return errorType
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export default ErrorEventRenderer;
