"use client";

import Link from "next/link";
import { BookOpen, LogOut, Maximize2, Minimize2, Moon, Shield, Sun } from "lucide-react";
import { useAuth } from "@/hooks/auth";
import { useUserProfile } from "@/hooks/use-user-profile";
import { useTheme } from "next-themes";
import { Button } from "@/components/ui/button";
import { useUIStore } from "@/lib/store/ui-slice";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

function getInitials(name?: string, email?: string): string {
  if (name) {
    return name
      .split(" ")
      .map((n) => n[0])
      .join("")
      .toUpperCase()
      .slice(0, 2);
  }
  if (email) {
    return email[0].toUpperCase();
  }
  return "U";
}

const APPEARANCE_ITEM =
  "gap-[6px] px-3 py-1.5 rounded-[4px] text-[10px] font-medium bg-white/10 text-white/80 hover:bg-white/20 hover:text-white focus:bg-white/20 focus:text-white";

// DropdownMenuItem is memoized on className/disabled only, so a changed
// `children` never re-renders it. These labels subscribe to their own state.
function ThemeLabel() {
  const { resolvedTheme } = useTheme();
  const isDark = resolvedTheme === "dark";
  return (
    <>
      {isDark ? <Moon className="h-3 w-3" /> : <Sun className="h-3 w-3" />}
      <span>{isDark ? "Dark" : "Light"}</span>
    </>
  );
}

function DensityLabel() {
  const density = useUIStore((s) => s.layoutDensity);
  return density === "spaced" ? (
    <><Minimize2 className="h-3 w-3" /> Spaced</>
  ) : (
    <><Maximize2 className="h-3 w-3" /> Compact</>
  );
}

export function UserMenu() {
  const { user, logout } = useAuth();
  const { isAdmin } = useUserProfile();
  const { setTheme } = useTheme();

  // Read at select time: the memoized item keeps its first-render closure.
  const toggleTheme = () =>
    setTheme(document.documentElement.classList.contains("dark") ? "light" : "dark");

  // Read from getState() at click time: Zustand subscriptions don't re-render
  // inside Radix DropdownMenu portals, so the hook value is stale after first toggle.
  const toggleDensity = () => {
    const current = useUIStore.getState().layoutDensity;
    useUIStore.getState().setLayoutDensity(current === "spaced" ? "compressed" : "spaced");
  };

  const initials = getInitials(user?.name, user?.email);

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon"
          suppressHydrationWarning
          className="rounded-full h-6 w-6 hover:bg-white/20"
        >
          <Avatar className="h-5 w-5">
            <AvatarFallback className="text-[9px] font-medium bg-primary/80 text-primary-foreground">
              {initials}
            </AvatarFallback>
          </Avatar>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-52 bg-app-header-menu border-app-header-menu-border text-white">
        <DropdownMenuLabel className="font-normal py-2">
          <div className="flex flex-col space-y-0.5">
            {user?.name && (
              <p className="text-[12px] font-medium leading-none text-white">
                {user.name}
              </p>
            )}
            {user?.email && (
              <p className="text-[11px] text-white/50">{user.email}</p>
            )}
          </div>
        </DropdownMenuLabel>
        <DropdownMenuSeparator className="bg-white/10" />
        {/* Real menu items, so Arrow keys reach them (Radix blocks Tab inside a
            menu) and Enter activates them. preventDefault keeps the menu open so
            the change is visible. */}
        <div role="group" aria-label="Appearance" className="flex items-center gap-2 px-2 py-2">
          <DropdownMenuItem
            onSelect={(e) => {
              e.preventDefault();
              toggleTheme();
            }}
            className={APPEARANCE_ITEM}
          >
            <ThemeLabel />
          </DropdownMenuItem>
          <DropdownMenuItem
            onSelect={(e) => {
              e.preventDefault();
              toggleDensity();
            }}
            className={APPEARANCE_ITEM}
          >
            <DensityLabel />
          </DropdownMenuItem>
        </div>
        <DropdownMenuSeparator className="bg-white/10" />
        <DropdownMenuItem
          asChild
          className="text-[12px] text-white/80 focus:bg-white/10 focus:text-white"
        >
          <Link href="/help">
            <BookOpen className="mr-2 h-3 w-3" />
            Getting started
          </Link>
        </DropdownMenuItem>
        {/* Cosmetic gate only — /admin's own layout and Xylem both re-check. */}
        {isAdmin && (
          <DropdownMenuItem
            asChild
            className="text-[12px] text-white/80 focus:bg-white/10 focus:text-white"
          >
            <Link href="/admin">
              <Shield className="mr-2 h-3 w-3" />
              Platform admin
            </Link>
          </DropdownMenuItem>
        )}
        <DropdownMenuItem
          onSelect={() => logout()}
          className="text-[12px] text-white/80 focus:bg-white/10 focus:text-white"
        >
          <LogOut className="mr-2 h-3 w-3" />
          Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
