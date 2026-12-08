'use client';

import { useMemo } from 'react';
import { useUserProfile } from '@/hooks/use-user-profile';

/**
 * Capability names, matching the vocabulary the backend uses.
 *
 * `platform:admin` is namespaced deliberately. Workspace scopes are bare words
 * (`read`, `write`, `manage`), and the two vocabularies overlap enough already
 * — a workspace owner's `manage` is not platform authority, which is the
 * distinction the whole platform-admin axis exists to draw. Namespacing keeps
 * a future `manage` capability from reading as though it were platform-wide.
 */
export type Capability = 'platform:admin';

/**
 * What the current principal may do, as a capability set rather than a role.
 *
 * Components should ask `can('platform:admin')`, not `isAdmin`. Two reasons:
 *
 * 1. It asks about capability rather than identity, which is what a gated
 *    surface actually cares about. That lets gating be *declared* — an action
 *    descriptor carrying `requires: 'platform:admin'` — instead of a branch
 *    inside every component that renders it.
 * 2. It is one place to extend. Workspace scopes are not exposed to the browser
 *    today; when they are, they join this set and no call site changes.
 *
 * The source is deliberately server-resolved. `role` on the session comes from
 * Warden, which writes `users.role` from the identity token's claims and
 * enforces `platform_admin_roles` behind it. The UI must never re-derive
 * admin-ness from group names or email domains: it did once, recognised more
 * admin names than the gate did, and that code was deleted for it.
 */
export function usePermissions() {
    const { isAdmin, isLoading } = useUserProfile();

    return useMemo(() => {
        const granted = new Set<Capability>();
        if (isAdmin) granted.add('platform:admin');

        return {
            /** True if the principal holds this capability. */
            can: (capability: Capability) => granted.has(capability),
            /**
             * True while the answer is still unknown. Callers gating a
             * *destructive* affordance should wait rather than assume: rendering
             * an action that then 403s is worse than rendering nothing briefly.
             */
            isLoading,
            /** The raw set, for descriptors that filter over many capabilities. */
            capabilities: granted,
        };
    }, [isAdmin, isLoading]);
}
