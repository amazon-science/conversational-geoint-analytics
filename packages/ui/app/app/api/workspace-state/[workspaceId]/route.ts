/**
 * Workspace UI state persistence API route (BFF).
 *
 * GET  /api/workspace-state/{workspaceId} — read layout from Valkey
 * PUT  /api/workspace-state/{workspaceId} — save layout to Valkey
 *
 * Auth: Better Auth session → user_id
 * Storage: Valkey only (24h TTL). Layout state is ephemeral — if it expires,
 * the user gets the default layout on next load.
 */

import { auth } from '@/lib/auth/better-auth-server';
import { headers } from 'next/headers';
import { NextResponse } from 'next/server';
import { ValkeySecondaryStorage } from '@/lib/auth/valkey-storage';

const VALKEY_TTL = 31536000; // 1 year — cleaned up explicitly via DELETE on workspace removal

const valkeyStore = new ValkeySecondaryStorage('workspace:');

function valkeyKey(workspaceId: string, userId: string): string {
  return `layout:${workspaceId}:${userId}`;
}

async function getUserId(): Promise<string | null> {
  try {
    const session = await auth.api.getSession({
      headers: await headers(),
    });
    return session?.user?.id || null;
  } catch {
    return null;
  }
}

async function verifyWorkspaceMembership(
  workspaceId: string,
): Promise<boolean> {
  const wardenUrl = process.env.WARDEN_URL;
  if (!wardenUrl) return true;
  try {
    const cookieHeader = (await headers()).get('cookie') || '';
    const resp = await fetch(`${wardenUrl}/api/v1/token/sessions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', cookie: cookieHeader },
      body: JSON.stringify({ workspace_id: workspaceId, scope: ['read'] }),
    });
    return resp.ok;
  } catch {
    return false;
  }
}

/** Read the saved viewport layout for a workspace/user pair. */
export async function GET(
  _request: Request,
  { params }: { params: Promise<{ workspaceId: string }> },
) {
  const { workspaceId } = await params;
  const userId = await getUserId();
  if (!userId) {
    return NextResponse.json(null, { status: 401 });
  }

  try {
    // valkeyStore.get() already JSON-parses, returning the parsed object (or
    // the raw string if the stored payload wasn't valid JSON). Do NOT parse
    // again: that coerces the object to "[object Object]" and throws, and the
    // catch below would silently return null for every stored layout.
    const cached = await valkeyStore.get(valkeyKey(workspaceId, userId));
    if (cached && typeof cached === 'object') {
      return NextResponse.json(cached);
    }
    return NextResponse.json(null);
  } catch {
    return NextResponse.json(null);
  }
}

/** Save the viewport layout to Valkey. */
export async function PUT(
  request: Request,
  { params }: { params: Promise<{ workspaceId: string }> },
) {
  const { workspaceId } = await params;
  const userId = await getUserId();
  if (!userId) {
    return new Response(null, { status: 401 });
  }

  if (!(await verifyWorkspaceMembership(workspaceId))) {
    return NextResponse.json(
      { error: 'Not a member of this workspace' },
      { status: 403 },
    );
  }

  try {
    const body = await request.json();
    const { layout_tree, annotations, preset_name } = body;

    const state = {
      layout_tree,
      annotations: annotations || [],
      preset_name: preset_name || null,
    };

    await valkeyStore.set(
      valkeyKey(workspaceId, userId),
      JSON.stringify(state),
      VALKEY_TTL,
    );

    return new Response(null, { status: 204 });
  } catch (error) {
    console.error('workspace-state PUT error:', error);
    return new Response(null, { status: 204 });
  }
}

/** Remove saved layout state (called on workspace deletion). */
export async function DELETE(
  _request: Request,
  { params }: { params: Promise<{ workspaceId: string }> },
) {
  const { workspaceId } = await params;
  const userId = await getUserId();
  if (!userId) {
    return new Response(null, { status: 401 });
  }

  if (!(await verifyWorkspaceMembership(workspaceId))) {
    return NextResponse.json(
      { error: 'Not a member of this workspace' },
      { status: 403 },
    );
  }

  try {
    await valkeyStore.delete(valkeyKey(workspaceId, userId));
  } catch {
    // Non-fatal
  }
  return new Response(null, { status: 204 });
}
