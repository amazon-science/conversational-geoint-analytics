'use client';

import React, { useState } from 'react';
import { ChatSession } from '@/lib/types';
import { IconButton } from '@/components/ui/icon-button';
import { Settings2, User2, Menu, X } from 'lucide-react';
import { useMediaQuery } from '@/hooks/use-media-query';
import { useRouter, usePathname } from 'next/navigation';
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
} from '@/components/ui/dropdown-menu';
import { LogoutButton } from '@/components/auth/logout-button';
import { useUserProfile } from '@/hooks/use-user-profile';
import { useRuntimeConfig } from '@/components/providers/runtime-config-provider';
import { CachedLogo } from '@/components/ui/cached-logo';
import { SearchInput } from '@/components/ui/search-input';
import { ChatItem } from '@/components/sidebar/chat-item';
import { Loader2 } from 'lucide-react';
import { useMessageStore } from '@/lib/store/message/message-slice';

interface ChatHeaderProps {
  chat?: ChatSession | null | undefined;
}

export const ChatHeader = React.memo(
  function ChatHeader({ chat: _chat }: ChatHeaderProps) {
    const router = useRouter();
    const pathname = usePathname();
    const [_settingsOpen, setSettingsOpen] = useState(false);
    const [sidebarMenuOpen, setSidebarMenuOpen] = useState(false);
    const [searchQuery, setSearchQuery] = useState('');
    const { userProfile } = useUserProfile();
    const { appTitle } = useRuntimeConfig();
    const isExtraSmallScreen = useMediaQuery('(max-width: 480px)');

    const activeChatId =
      pathname === '/'
        ? 'new'
        : pathname?.startsWith('/chat/')
          ? pathname.split('/').pop()
          : undefined;

    const { chats, isLoadingChats } = useMessageStore();

    const filteredChats = React.useMemo(() => {
      if (!searchQuery || searchQuery.trim() === '') return chats;

      const lowerQuery = searchQuery.toLowerCase().trim();
      return chats.filter((chat: ChatSession) =>
        chat.title.toLowerCase().includes(lowerQuery),
      );
    }, [searchQuery, chats]);

    const handleChatItemClick = React.useCallback(() => {
      setSidebarMenuOpen(false);
    }, []);

    const handleNavigateHome = () => {
      useMessageStore.getState().clearMessages();
      router.push('/');
    };

    return (
      <div>
        <div className="flex items-center justify-between px-4 pt-1 shadow-xs">
          <div className="flex items-center">
            <div
              className="flex items-center select-none cursor-pointer hover:opacity-80 transition-opacity"
              onClick={handleNavigateHome}
              title="Go to home"
            >
              <div className="pr-2">
                <CachedLogo
                  width={40}
                  height={20}
                  className={`h-${20 / 4} w-auto`}
                />
              </div>
              <div>
                <span className="text-xl px-2 -mt-1 text-foreground">
                  {appTitle || 'Fangorn'}
                </span>
              </div>
            </div>
          </div>

          <div className="flex-1"></div>

          <div className="flex items-center gap-2 mb-2">
            {!isExtraSmallScreen && (
              <>
                <IconButton
                  variant="ghost"
                  size="md"
                  onClick={() => setSettingsOpen(true)}
                  label="Settings"
                >
                  <Settings2 className="icon-sm icon-tertiary stroke-[1.1]" />
                </IconButton>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <IconButton
                      variant="ghost"
                      size="md"
                      label="User menu"
                      onClick={() => {}}
                    >
                      <User2 className="icon-sm icon-tertiary stroke-[1.1]" />
                    </IconButton>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="pb-2">
                    {userProfile ? (
                      <>
                        <DropdownMenuLabel className="flex flex-col">
                          <span>
                            {userProfile.firstName} {userProfile.lastName}
                          </span>
                          <span className="text-xs text-muted-foreground">
                            {userProfile.email}
                          </span>
                          {userProfile.role === 'admin' && (
                            <span className="text-xs mt-1 font-semibold text-info-text">
                              Admin
                            </span>
                          )}
                        </DropdownMenuLabel>
                        <DropdownMenuSeparator />
                      </>
                    ) : null}
                    <DropdownMenuItem asChild className="cursor-pointer">
                      <LogoutButton />
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </>
            )}
            {isExtraSmallScreen && (
              <>
                <IconButton
                  variant="ghost"
                  size="md"
                  onClick={() => setSidebarMenuOpen(true)}
                  label="Open menu"
                >
                  <Menu className="icon-sm icon-tertiary stroke-[1.1]" />
                </IconButton>

                {sidebarMenuOpen && (
                  <div
                    className="fixed inset-0 bg-black/20 z-40"
                    onClick={() => setSidebarMenuOpen(false)}
                  />
                )}
                <div
                  className={`fixed right-0 top-0 bottom-0 w-full max-w-[100vw] bg-background transition-transform duration-300 z-50 ${sidebarMenuOpen ? 'translate-x-0' : 'translate-x-full'}`}
                  onClick={(e) => e.stopPropagation()}
                >
                  <div className="flex flex-col h-full bg-background">
                    <div className="flex items-center justify-between p-4 border-b">
                      <h2 className="font-semibold text-lg">
                        {appTitle || 'Fangorn'}
                      </h2>
                      <IconButton
                        variant="ghost"
                        size="md"
                        onClick={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          setSidebarMenuOpen(false);
                        }}
                        label="Close menu"
                      >
                        <X className="icon-sm icon-tertiary stroke-[1.1]" />
                      </IconButton>
                    </div>

                    <div className="p-4 border-b">
                      <SearchInput
                        placeholder="Search chats..."
                        onSearch={setSearchQuery}
                        className="w-full"
                      />
                    </div>

                    <div className="flex-1 overflow-y-auto py-2 px-4">
                      {isLoadingChats ? (
                        <div className="flex items-center justify-center p-4">
                          <Loader2 className="icon-sm icon-spin icon-muted mr-2" />
                          <p className="text-sm text-muted-foreground">
                            Loading chats...
                          </p>
                        </div>
                      ) : filteredChats.length === 0 ? (
                        <div className="flex flex-col items-center justify-center p-4 gap-2">
                          {searchQuery ? (
                            <p className="text-sm text-muted-foreground">
                              No matching chats found
                            </p>
                          ) : (
                            <p className="text-sm text-muted-foreground text-center">
                              No chat history
                            </p>
                          )}
                        </div>
                      ) : (
                        <div className="space-y-1">
                          {filteredChats.map((chat: ChatSession) => (
                            <ChatItem
                              key={chat.chat_id}
                              chat={chat}
                              isActive={chat.chat_id === activeChatId}
                              onClick={handleChatItemClick}
                            />
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="border-t p-2">
                      <div
                        onClick={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          setSidebarMenuOpen(false);
                          setSettingsOpen(true);
                        }}
                        className="flex items-center gap-2 p-3 rounded-lg hover:bg-primary/10 cursor-pointer"
                      >
                        <Settings2 className="icon-md icon-tertiary stroke-[1.1]" />
                        <span className="font-medium">Settings</span>
                      </div>
                      <div className="flex items-center gap-2 p-3 rounded-lg hover:bg-primary/10 cursor-pointer">
                        <LogoutButton className="flex items-center gap-2 w-full" />
                      </div>
                    </div>
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      </div>
    );
  },
  (prevProps, nextProps) => {
    if (!prevProps.chat && !nextProps.chat) return true;
    if (!prevProps.chat || !nextProps.chat) return false;

    return (
      prevProps.chat.chat_id === nextProps.chat.chat_id &&
      prevProps.chat.title === nextProps.chat.title
    );
  },
);
