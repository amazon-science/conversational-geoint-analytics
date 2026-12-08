'use client';

import { ChatSession } from '@/lib/types';
import { cn } from '@/lib/utils';
import { Trash2, MoreHorizontal, Pencil, Check, X } from 'lucide-react';
import Link from 'next/link';
import React, { useState, useCallback } from 'react';
import { useMessageStore } from '@/lib/store/message/message-slice';
import { useFangorn } from '@fangorn/react';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Button } from '@/components/ui/button';
import { MemoContainer } from '@/components/ui/memoized';
import { Input } from '@/components/ui/input';
import { AnimatedTitle } from '@/components/ui/animated-title';

interface ChatItemProps {
  chat: ChatSession;
  isActive: boolean;
  onClick?: () => void;
  onDelete?: () => void;
}

export const ChatItem = React.memo(
  function ChatItem({ chat, isActive, onClick, onDelete }: ChatItemProps) {
    const client = useFangorn();
    const [isRenaming, setIsRenaming] = useState(false);
    const [newTitle, setNewTitle] = useState(chat.title);
    const [isHovered, setIsHovered] = useState(false);
    const { updateChatTitle, animatingTitles, completeTitleAnimation } =
      useMessageStore();

    const handleDelete = useCallback(
      async (e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        if (onDelete) {
          onDelete();
        }
      },
      [onDelete],
    );

    const handleRename = useCallback(
      async (e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        setNewTitle(chat.title);
        setIsRenaming(true);
      },
      [chat.title],
    );

    const handleSaveRename = useCallback(
      async (e?: React.MouseEvent) => {
        if (e) {
          e.preventDefault();
          e.stopPropagation();
        }

        if (newTitle.trim() && newTitle !== chat.title) {
          await updateChatTitle(client, chat.chat_id, newTitle);
        } else {
          setNewTitle(chat.title);
        }
        setIsRenaming(false);
      },
      [client, newTitle, chat.title, chat.chat_id, updateChatTitle],
    );

    const handleCancelRename = useCallback(
      (e?: React.MouseEvent) => {
        if (e) {
          e.preventDefault();
          e.stopPropagation();
        }
        setNewTitle(chat.title);
        setIsRenaming(false);
      },
      [chat.title],
    );

    const handleKeyDown = useCallback(
      (e: React.KeyboardEvent) => {
        if (e.key === 'Enter') {
          handleSaveRename();
        } else if (e.key === 'Escape') {
          handleCancelRename();
        }
      },
      [handleSaveRename, handleCancelRename],
    );

    const dropdownContent = React.useMemo(
      () => (
        <DropdownMenuContent align="end" className="">
          <DropdownMenuItem onClick={handleRename}>
            <Pencil className="icon-sm mr-3 icon-tertiary stroke-[1.1]" />
            <p>Rename</p>
          </DropdownMenuItem>
          <DropdownMenuItem
            onClick={handleDelete}
            className="text-destructive-text focus:text-destructive-text"
          >
            <Trash2 className="icon-sm mr-3 icon-tertiary stroke-[1.1]" />
            <p>Delete</p>
          </DropdownMenuItem>
        </DropdownMenuContent>
      ),
      [handleRename, handleDelete],
    );

    const linkClassName = React.useMemo(
      () =>
        cn(
          'group flex flex-col gap-1 px-3 py-1 text-sm transition-all rounded-md border border-transparent',
          isActive
            ? 'bg-sidebar-active border border-border-subtle'
            : 'hover:bg-sidebar-hover hover:border hover:border-border-subtle focus:ring-0',
        ),
      [isActive],
    );

    const displayTitle = animatingTitles[chat.chat_id] || chat.title;

    const handleAnimationComplete = useCallback(() => {
      if (animatingTitles[chat.chat_id]) {
        completeTitleAnimation(chat.chat_id);
      }
    }, [chat.chat_id, animatingTitles, completeTitleAnimation]);

    const handleMouseEnter = useCallback(() => setIsHovered(true), []);
    const handleMouseLeave = useCallback(() => setIsHovered(false), []);

    return (
      <Link
        href={chat.chat_id === 'new' ? '/' : `/chat/${chat.chat_id}`}
        className={linkClassName}
        onMouseEnter={handleMouseEnter}
        onMouseLeave={handleMouseLeave}
        onClick={onClick}
      >
        <MemoContainer className="flex items-center gap-2">
          {isRenaming ? (
            <div
              className="flex-1 flex items-center gap-2"
              onClick={(e) => e.preventDefault()}
            >
              <Input
                value={newTitle}
                aria-label="Chat title"
                onChange={(e) => setNewTitle(e.target.value)}
                onKeyDown={handleKeyDown}
                className="h-7 w-full"
                autoFocus
                onClick={(e) => e.preventDefault()}
              />
              <Button
                size="icon"
                variant="ghost"
                className="icon-lg"
                onClick={handleSaveRename}
              >
                <Check className="icon-xs icon-tertiary stroke-[1.1]" />
                <span className="sr-only">Save</span>
              </Button>
              <Button
                size="icon"
                variant="ghost"
                className="icon-lg"
                onClick={handleCancelRename}
              >
                <X className="icon-xs icon-tertiary stroke-[1.1]" />
                <span className="sr-only">Cancel</span>
              </Button>
            </div>
          ) : (
            <AnimatedTitle
              title={displayTitle}
              className="flex-1 truncate font-medium"
              deletionSpeed={25}
              typingSpeed={35}
              pauseBetween={100}
              onAnimationComplete={handleAnimationComplete}
            />
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                className={cn(
                  'hover:cursor-pointer border-0 focus:ring-0 focus-visible:ring-0',
                  'transition-opacity duration-200',
                  isHovered || isActive ? 'opacity-100' : 'opacity-0',
                )}
                aria-label="Chat options"
                onClick={(e) => e.stopPropagation()}
              >
                <MoreHorizontal className="stroke-content-tertiary stroke-[1.1]" />
              </button>
            </DropdownMenuTrigger>
            {dropdownContent}
          </DropdownMenu>
        </MemoContainer>
      </Link>
    );
  },
  (prevProps, nextProps) => {
    return (
      prevProps.isActive === nextProps.isActive &&
      prevProps.chat.chat_id === nextProps.chat.chat_id &&
      prevProps.chat.title === nextProps.chat.title &&
      true
    );
  },
);
