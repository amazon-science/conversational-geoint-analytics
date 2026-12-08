"use client";

import { useCallback, useMemo } from "react";
import { Plus } from "lucide-react";
import { Chat } from "@/components/chat/chat";
import { ChatList } from "@/components/viewports/chat-list";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useMessageStore } from "@/lib/store/message/message-slice";
import { useFangorn } from "@fangorn/react";
import { DetailHeader, DetailHeaderAction } from "@/components/ui/detail-header";
import { toast } from "@/components/ui/use-toast";
import { useMissingChatRecovery } from "@/hooks/use-missing-chat-recovery";

export function ChatViewport({ id, state }: ViewportProps) {
  const chatId = (state?.chatId as string) ?? null;
  const setViewportState = useViewportStore((s) => s.setViewportState);
  const client = useFangorn();
  const chats = useMessageStore((s) => s.chats);
  const updateChatTitle = useMessageStore((s) => s.updateChatTitle);
  // The open chat's GET returned 404 (deleted elsewhere): fall back to the
  // list, which refetches on mount and no longer shows the chat.
  const isChatMissing = useMessageStore(
    (s) => !!chatId && !!s.missingChatIds?.[chatId],
  );

  const chatTitle = useMemo(() => {
    if (!chatId || chatId === "new") return "New Chat";
    const chat = chats.find((c) => c.chat_id === chatId);
    return chat?.title || "Chat";
  }, [chatId, chats]);

  const onChatChange = useCallback(
    (newChatId: string) => {
      setViewportState(id, { chatId: newChatId || null });
    },
    [id, setViewportState],
  );

  const goBack = useCallback(
    () => setViewportState(id, { chatId: null }),
    [id, setViewportState],
  );

  const startNewChat = useCallback(
    () => setViewportState(id, { chatId: "new" }),
    [id, setViewportState],
  );

  const recoverFromMissingChat = useCallback(() => {
    setViewportState(id, { chatId: null });
    toast({
      title: "Conversation not found",
      description: "It may have been deleted. Showing your conversations.",
    });
  }, [id, setViewportState]);

  useMissingChatRecovery(isChatMissing, recoverFromMissingChat);

  if (!chatId || isChatMissing) {
    return (
      <ChatList
        onSelectChat={(selectedId) => setViewportState(id, { chatId: selectedId })}
      />
    );
  }

  return (
    <div className="flex flex-col h-full overflow-hidden min-w-0">
      <DetailHeader
        title={chatTitle}
        onBack={goBack}
        onTitleChange={chatId && chatId !== "new" ? (newTitle) => updateChatTitle(client, chatId, newTitle) : undefined}
      >
        <DetailHeaderAction icon={Plus} label="New" onClick={startNewChat} variant="accent" />
      </DetailHeader>

      <div className="flex-1 min-w-0 overflow-hidden [&>div>div:first-child]:hidden">
        <Chat chatId={chatId} onChatChange={onChatChange} />
      </div>
    </div>
  );
}
