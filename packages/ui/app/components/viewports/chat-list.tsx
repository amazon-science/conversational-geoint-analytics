"use client";

import { useMemo } from "react";
import { Plus } from "lucide-react";
import Link from "next/link";
import { useMessageStore } from "@/lib/store/message/message-slice";
import { useFangorn } from "@fangorn/react";
import { useUserProfile } from "@/hooks/use-user-profile";
import { useFetchChats } from "@/hooks/use-fetch-chats";
import { EntityList } from "@/components/ui/entity-list";
import type { ChatSession } from "@/lib/types";

const NEW_CHAT_SENTINEL = "new";

function StreamingDot({ chatId }: { chatId: string }) {
  const activeGenerationChats = useMessageStore((s) => s.activeGenerationChats);
  const isStreaming = Object.values(activeGenerationChats).includes(chatId);
  if (!isStreaming) return null;
  return (
    <span className="relative flex h-2 w-2 flex-shrink-0">
      <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400/60 animate-pulse" />
      <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-400" />
    </span>
  );
}

interface ChatListProps {
  onSelectChat: (chatId: string) => void;
}

export function ChatList({ onSelectChat }: ChatListProps) {
  const client = useFangorn();
  const chats = useMessageStore((s) => s.chats);
  const isLoadingChats = useMessageStore((s) => s.isLoadingChats);
  const fetchChats = useMessageStore((s) => s.fetchChats);
  const { userProfile } = useUserProfile();

  useFetchChats(client, userProfile?.id, fetchChats);

  const sortedChats = useMemo(
    () =>
      [...chats].sort(
        (a, b) => new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime(),
      ),
    [chats],
  );

  // Don't pre-create a chat row — defer creation until the user sends
  // their first message. The chat-input flow creates the session with a
  // real title preview; pre-creating here would lock the row at a generic
  // placeholder because backend `ensure_session` is no-op on conflict.
  const handleNewChat = () => onSelectChat(NEW_CHAT_SENTINEL);

  return (
    <EntityList<ChatSession>
      items={sortedChats}
      isLoading={isLoadingChats}
      getKey={(c) => c.chat_id}
      getTitle={(c) => c.title || "Untitled"}
      onSelect={(c) => onSelectChat(c.chat_id)}
      searchPlaceholder="Search conversations..."
      emptyMessage={
        <div className="flex flex-col items-center gap-1">
          <span>No conversations yet</span>
          <Link href="/help" className="text-content-secondary underline">
            New to Fangorn? Read the getting-started guide
          </Link>
        </div>
      }
      loadingMessage="Loading conversations..."
      renderStatus={(chat) => <StreamingDot chatId={chat.chat_id} />}
      toolbarActions={[
        { label: "New", icon: Plus, onClick: handleNewChat, variant: "accent" },
      ]}
      renderMeta={(chat) => {
        const date = new Date(chat.updated_at);
        const now = new Date();
        const diffMs = now.getTime() - date.getTime();
        const diffMins = Math.floor(diffMs / 60000);
        const diffHours = Math.floor(diffMs / 3600000);
        const diffDays = Math.floor(diffMs / 86400000);

        let timeStr: string;
        if (diffMins < 1) timeStr = "Just now";
        else if (diffMins < 60) timeStr = `${diffMins}m ago`;
        else if (diffHours < 24) timeStr = `${diffHours}h ago`;
        else if (diffDays < 7) timeStr = `${diffDays}d ago`;
        else timeStr = date.toLocaleDateString(undefined, { month: "short", day: "numeric" });

        return <span>{timeStr}</span>;
      }}
    />
  );
}
