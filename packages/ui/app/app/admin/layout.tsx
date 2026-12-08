"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { Loader2, ShieldAlert, TreePine } from "lucide-react";
import { UserMenu } from "@/components/header/user-menu";
import { useAdminGuard } from "@/hooks/auth/use-auth-redirect";
import { useUserProfile } from "@/hooks/use-user-profile";

/**
 * Chrome for the platform-admin screens.
 *
 * Deliberately not the workspace shell: nothing under /admin is
 * workspace-scoped, so there is no workspace picker, layout selector, or
 * floating viewport. Mixing them would re-conflate the two role axes —
 * platform admin vs workspace role — that the gateway now keeps apart.
 *
 * `useAdminGuard` redirects non-admins, but a redirect is a render behind, so
 * this also refuses to render children until `isAdmin` is known and true. The
 * real enforcement is server-side (`require_platform_admin` in Xylem); this is
 * only so a non-admin isn't shown a screen whose every action 403s.
 */
export default function AdminLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { isAdmin, isLoading } = useUserProfile();
  const router = useRouter();

  useAdminGuard(isAdmin, isLoading, router);

  return (
    <div className="flex flex-col h-full">
      <header className="flex h-[38px] shrink-0 items-center bg-app-header text-white px-4 gap-2.5">
        <Link
          href="/home"
          className="flex items-center gap-1.5 pl-1.5 pr-2.5 rounded text-[10px] font-bold font-mono tracking-[2px] uppercase text-white/90 hover:text-white transition-colors"
        >
          <TreePine className="h-4 w-4 text-primary-text" />
          <span>Fangorn</span>
        </Link>
        <div className="w-px h-5 bg-white/20" />
        <span className="text-[10px] font-mono uppercase tracking-[2px] text-white/60">
          Platform admin
        </span>
        <div className="flex-1" />
        <UserMenu />
      </header>

      <div className="flex-1 overflow-auto">
        {isLoading ? (
          <div className="flex items-center justify-center gap-2 py-16 text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            <span className="text-[12px]">Loading...</span>
          </div>
        ) : !isAdmin ? (
          <div className="flex flex-col items-center justify-center gap-2 py-16 text-destructive-text">
            <ShieldAlert className="h-5 w-5" />
            <p className="text-[12px]">Admin access required</p>
            <p className="text-[11px] text-muted-foreground">
              Platform administration is restricted to administrators
            </p>
          </div>
        ) : (
          children
        )}
      </div>
    </div>
  );
}
