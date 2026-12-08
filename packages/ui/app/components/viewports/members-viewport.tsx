"use client";

import { useState, useCallback, useMemo, useRef } from "react";
import { Users, UserPlus, Trash2 } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import type { WorkspaceMember, WorkspaceRole, WardenUser } from "@fangorn/core";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import { useUserProfile } from "@/hooks/use-user-profile";
import {
  useWorkspaceMembers,
  useAddMember,
  useUpdateMemberRole,
  useRemoveMember,
} from "@/hooks/use-workspace-members";
import {
  EntityList,
  EntityListBadge,
  EntityListAction,
} from "@/components/ui/entity-list";

type MembershipRole = "owner" | "member" | "viewer";

const ROLE_BADGE_VARIANT: Record<string, "accent" | "success" | "default"> = {
  owner: "accent",
  member: "success",
  viewer: "default",
};

const ASSIGNABLE_ROLES: MembershipRole[] = ["member", "viewer"];
const ALL_ROLES: MembershipRole[] = ["owner", "member", "viewer"];
// Warden's directory search refuses a shorter (trimmed) query.
const MIN_USER_SEARCH_LENGTH = 3;

export function MembersViewport({ state }: ViewportProps) {
  const activeWorkspaceId = useWorkspaceStore((s) => s.activeWorkspaceId);
  const workspaceId = (state?.workspaceId as string) ?? activeWorkspaceId;
  const { data, isLoading, error } = useWorkspaceMembers(workspaceId);
  const { userId } = useUserProfile();
  const addMember = useAddMember(workspaceId);
  const updateRole = useUpdateMemberRole(workspaceId);
  const removeMember = useRemoveMember(workspaceId);

  const [showAddForm, setShowAddForm] = useState(false);
  const [editingUserId, setEditingUserId] = useState<string | null>(null);
  const [confirmRemoveId, setConfirmRemoveId] = useState<string | null>(null);
  // The server's reason for the last refused change (duplicate, last owner,
  // removing yourself), shown until the next change or dismissal.
  const [actionError, setActionError] = useState<string | null>(null);

  const members = useMemo(() => data?.items ?? [], [data]);
  const existingMemberIds = useMemo(() => new Set(members.map((m) => m.user_id)), [members]);
  const isOwner = members.some((m) => m.user_id === userId && m.role === "owner");

  const showError = useCallback((error: unknown) => {
    setActionError(error instanceof Error ? error.message : "Request failed");
  }, []);

  const handleAddMember = useCallback(
    (userId: string, role: MembershipRole) => {
      setActionError(null);
      addMember.mutate({ user_id: userId, role: role as WorkspaceRole }, {
        onSuccess: () => setShowAddForm(false),
        onError: showError,
      });
    },
    [addMember, showError],
  );

  const handleRoleChange = useCallback(
    (userId: string, role: MembershipRole) => {
      setActionError(null);
      updateRole.mutate({ userId, request: { role: role as WorkspaceRole } }, {
        onSuccess: () => setEditingUserId(null),
        onError: showError,
      });
    },
    [updateRole, showError],
  );

  const handleRemove = useCallback(
    (userId: string) => {
      setActionError(null);
      removeMember.mutate(userId, {
        onSuccess: () => setConfirmRemoveId(null),
        onError: (error) => {
          setConfirmRemoveId(null);
          showError(error);
        },
      });
    },
    [removeMember, showError],
  );

  if (!workspaceId) {
    return (
      <div className="flex items-center justify-center h-full text-content-tertiary text-xs">
        No workspace selected
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full overflow-hidden">
      {actionError && (
        <ActionErrorBar
          message={actionError}
          onDismiss={() => setActionError(null)}
        />
      )}

      {showAddForm && (
        <AddMemberForm
          onSubmit={handleAddMember}
          onCancel={() => setShowAddForm(false)}
          isPending={addMember.isPending}
          existingMemberIds={existingMemberIds}
        />
      )}

      {confirmRemoveId && (
        <ConfirmRemoveBar
          userId={confirmRemoveId}
          onConfirm={() => handleRemove(confirmRemoveId)}
          onCancel={() => setConfirmRemoveId(null)}
          isPending={removeMember.isPending}
        />
      )}

      <EntityList<WorkspaceMember>
        items={members}
        isLoading={isLoading}
        error={error ?? null}
        getKey={(m) => m.user_id}
        getTitle={(m) => m.name ?? m.email ?? m.user_id}
        getSearchableText={(m) => `${m.name ?? ""} ${m.email ?? ""} ${m.role}`}
        onSelect={isOwner ? (m) => setEditingUserId(editingUserId === m.user_id ? null : m.user_id) : () => {}}
        searchPlaceholder="Search members..."
        emptyMessage="No members in this workspace"
        toolbarActions={isOwner ? [
          {
            label: "Add",
            icon: UserPlus,
            onClick: () => setShowAddForm(true),
            variant: "accent",
          },
        ] : undefined}
        renderBadges={(m) => (
          <EntityListBadge label={m.role} variant={ROLE_BADGE_VARIANT[m.role] ?? "default"} />
        )}
        renderMeta={(m) => (
          <>
            {m.email && m.name && <span>{m.email}</span>}
            <span>Joined {new Date(m.joined_at).toLocaleDateString()}</span>
          </>
        )}
        renderActions={isOwner ? (m) =>
          editingUserId === m.user_id ? (
            <MemberActions
              member={m}
              onRoleChange={handleRoleChange}
              onRemove={() => setConfirmRemoveId(m.user_id)}
              isUpdating={updateRole.isPending}
              allowOwnerPromotion={isOwner}
            />
          ) : null
        : undefined}
      />
    </div>
  );
}

function MemberActions({
  member,
  onRoleChange,
  onRemove,
  isUpdating,
  allowOwnerPromotion,
}: {
  member: WorkspaceMember;
  onRoleChange: (userId: string, role: MembershipRole) => void;
  onRemove: () => void;
  isUpdating: boolean;
  allowOwnerPromotion: boolean;
}) {
  const [showRolePicker, setShowRolePicker] = useState(false);
  const availableRoles = allowOwnerPromotion ? ALL_ROLES : ASSIGNABLE_ROLES;

  return (
    <div className="flex items-center gap-2">
      <div className="flex items-center gap-1.5">
        <span className="text-[9px] text-content-tertiary">Role:</span>
        <span className="text-[9px] font-medium text-content-secondary">{member.role}</span>
        {!showRolePicker ? (
          <button
            onClick={(e) => {
              e.stopPropagation();
              setShowRolePicker(true);
            }}
            className="px-1.5 py-0.5 rounded text-[9px] font-medium bg-content-tertiary/10 text-content-secondary hover:bg-content-tertiary/20"
          >
            Change
          </button>
        ) : (
          <select
            autoFocus
            value={member.role}
            disabled={isUpdating}
            onChange={(e) => {
              onRoleChange(member.user_id, e.target.value as MembershipRole);
              setShowRolePicker(false);
            }}
            onBlur={() => setShowRolePicker(false)}
            onClick={(e) => e.stopPropagation()}
            className="px-1 py-0.5 text-[9px] bg-surface border border-control rounded focus:outline-none focus:ring-1 focus:ring-accent/50 disabled:opacity-50"
          >
            {availableRoles.map((r) => (
              <option key={r} value={r}>{r}</option>
            ))}
          </select>
        )}
      </div>
      <EntityListAction
        icon={Trash2}
        label="Remove"
        variant="danger"
        onClick={(e) => {
          e.stopPropagation();
          onRemove();
        }}
      />
    </div>
  );
}

function AddMemberForm({
  onSubmit,
  onCancel,
  isPending,
  existingMemberIds,
}: {
  onSubmit: (userId: string, role: MembershipRole) => void;
  onCancel: () => void;
  isPending: boolean;
  existingMemberIds: Set<string>;
}) {
  const client = useFangorn();
  const [search, setSearch] = useState("");
  const [selectedUser, setSelectedUser] = useState<WardenUser | null>(null);
  const [role, setRole] = useState<MembershipRole>("viewer");
  const inputRef = useRef<HTMLInputElement>(null);

  const query = search.trim();
  const isSearchable = query.length >= MIN_USER_SEARCH_LENGTH && !selectedUser;

  const { data: usersResult } = useQuery({
    queryKey: ["warden-users", query],
    queryFn: () => client.warden.searchUsers(query),
    enabled: isSearchable,
    staleTime: 10_000,
  });

  const availableUsers = useMemo(
    () => (usersResult?.users ?? []).filter((u) => !existingMemberIds.has(u.id)),
    [usersResult, existingMemberIds],
  );

  const showDropdown = isSearchable && availableUsers.length > 0;

  function handleSelect(user: WardenUser) {
    setSelectedUser(user);
    setSearch(user.email || user.name || user.id);
  }

  function handleClear() {
    setSelectedUser(null);
    setSearch("");
    inputRef.current?.focus();
  }

  return (
    <div className="shrink-0 px-3 py-2 border-b border-subtle bg-surface-elevated">
      <div className="flex items-center gap-1.5 mb-1.5">
        <Users className="h-3 w-3 text-content-tertiary" />
        <span className="text-[10px] font-medium text-content-secondary">
          Add Member
        </span>
      </div>
      <div className="flex items-center gap-2">
        <div className="relative flex-1">
          <input
            ref={inputRef}
            type="text"
            placeholder="Search by email..."
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              if (selectedUser) setSelectedUser(null);
            }}
            className="w-full px-2 py-1 text-[11px] bg-surface border border-control rounded-md focus:outline-none focus:ring-1 focus:ring-accent/50"
            autoFocus
          />
          {selectedUser && (
            <button
              onClick={handleClear}
              className="absolute right-1.5 top-1/2 -translate-y-1/2 text-[9px] text-content-tertiary hover:text-content-primary"
            >
              &times;
            </button>
          )}
          {showDropdown && (
            <div className="absolute z-50 top-full left-0 right-0 mt-0.5 bg-surface border border-subtle rounded-md shadow-lg max-h-32 overflow-y-auto">
              {availableUsers.map((user) => (
                <button
                  key={user.id}
                  onClick={() => handleSelect(user)}
                  className="w-full px-2 py-1.5 text-left text-[11px] hover:bg-surface-elevated flex items-center gap-2"
                >
                  <span className="font-medium text-content-primary truncate">
                    {user.name ?? user.email}
                  </span>
                  {user.name && (
                    <span className="text-content-tertiary truncate">
                      {user.email}
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}
        </div>
        <select
          value={role}
          onChange={(e) => setRole(e.target.value as MembershipRole)}
          className="px-2 py-1 text-[11px] bg-surface border border-control rounded-md focus:outline-none focus:ring-1 focus:ring-accent/50"
        >
          {ASSIGNABLE_ROLES.map((r) => (
            <option key={r} value={r}>{r}</option>
          ))}
        </select>
        <button
          disabled={!selectedUser || isPending}
          onClick={() => selectedUser && onSubmit(selectedUser.id, role)}
          className="px-2 py-1 text-[10px] font-medium bg-accent text-accent-foreground rounded-md hover:bg-accent-hover disabled:opacity-50"
        >
          {isPending ? "Adding..." : "Add"}
        </button>
        <button
          onClick={onCancel}
          className="px-2 py-1 text-[10px] font-medium text-content-secondary hover:text-content-primary"
        >
          Cancel
        </button>
      </div>
    </div>
  );
}

function ActionErrorBar({
  message,
  onDismiss,
}: {
  message: string;
  onDismiss: () => void;
}) {
  return (
    <div
      role="alert"
      className="shrink-0 px-3 py-2 border-b border-subtle bg-red-500/5 flex items-center justify-between gap-2"
    >
      <span className="text-[10px] text-red-600">{message}</span>
      <button
        onClick={onDismiss}
        className="px-2 py-0.5 text-[10px] font-medium text-content-secondary hover:text-content-primary"
      >
        Dismiss
      </button>
    </div>
  );
}

function ConfirmRemoveBar({
  userId,
  onConfirm,
  onCancel,
  isPending,
}: {
  userId: string;
  onConfirm: () => void;
  onCancel: () => void;
  isPending: boolean;
}) {
  return (
    <div className="shrink-0 px-3 py-2 border-b border-subtle bg-red-500/5">
      <div className="flex items-center justify-between">
        <span className="text-[10px] text-red-600">
          Remove <span className="font-medium">{userId}</span> from workspace?
        </span>
        <div className="flex items-center gap-2">
          <button
            disabled={isPending}
            onClick={onConfirm}
            className="px-2 py-0.5 text-[10px] font-medium bg-red-500 text-white rounded hover:bg-red-600 disabled:opacity-50"
          >
            {isPending ? "Removing..." : "Confirm"}
          </button>
          <button
            onClick={onCancel}
            className="px-2 py-0.5 text-[10px] font-medium text-content-secondary hover:text-content-primary"
          >
            Cancel
          </button>
        </div>
      </div>
    </div>
  );
}
