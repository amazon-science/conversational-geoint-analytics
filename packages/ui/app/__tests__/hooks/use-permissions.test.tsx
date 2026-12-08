/**
 * Contract under test — hooks/use-permissions.ts
 *
 * usePermissions() answers what the current principal MAY DO as a capability
 * set rather than a role, so a gated surface asks `can('platform:admin')`
 * instead of branching on `isAdmin`.
 *
 * - `can('platform:admin')` is true iff useUserProfile().isAdmin, which is
 *   `session.user.role === 'admin'` — a claim Warden resolved server-side.
 * - It is false for a workspace member, and false for an unauthenticated
 *   session (no user, so no capability).
 * - Admin-ness is NEVER re-derived in the browser. A member carrying
 *   admin-sounding groups or an internal email domain holds nothing: the UI
 *   did derive it once, recognised more admins than the gate did, and that
 *   code was deleted for it.
 * - `isLoading` passes through from the profile, so a caller gating a
 *   destructive affordance can wait rather than assume — and nothing is
 *   granted while the answer is still unknown.
 * - `capabilities` exposes the granted set itself, for descriptors that filter
 *   over many capabilities rather than asking about one.
 * - The returned object is memoised on (isAdmin, isLoading). Call sites put it
 *   in effect and useMemo deps — ServerExplorer computes its facet list from
 *   `can(...)` — so a fresh object every render would thrash them.
 *
 * The auth session is the mocked boundary. The real useUserProfile sits between
 * it and the hook, so the role -> capability wiring is exercised end to end
 * rather than stubbed at the seam it is supposed to protect.
 */

import { renderHook } from "@testing-library/react";

// --- Boundary mocks ---------------------------------------------------------

// The session (network) boundary. useUserProfile reads this hook, so `role`
// here is the only thing that may grant a capability.
type MockUser = {
  id?: string;
  name?: string;
  email?: string;
  role?: string;
  groups?: string[];
};

let mockUser: MockUser | null = null;
let mockIsLoading = false;

jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: mockUser,
    isAuthenticated: !!mockUser,
    isLoading: mockIsLoading,
    logout: jest.fn(),
  }),
}));

import { usePermissions } from "@/hooks/use-permissions";

const MEMBER: MockUser = {
  id: "u-1",
  name: "Jane Doe",
  email: "jane@example.com",
  role: "user",
  groups: ["analysts"],
};
const ADMIN: MockUser = { ...MEMBER, id: "u-2", role: "admin" };

beforeEach(() => {
  mockUser = MEMBER;
  mockIsLoading = false;
});

describe("usePermissions capability grants", () => {
  it("grants platform:admin when the session role is admin", () => {
    mockUser = ADMIN;

    const { result } = renderHook(() => usePermissions());

    expect(result.current.can("platform:admin")).toBe(true);
    expect(result.current.capabilities.has("platform:admin")).toBe(true);
  });

  it("grants nothing to a workspace member", () => {
    const { result } = renderHook(() => usePermissions());

    expect(result.current.can("platform:admin")).toBe(false);
    expect(result.current.capabilities.size).toBe(0);
  });

  it("grants nothing when there is no session at all", () => {
    mockUser = null;

    const { result } = renderHook(() => usePermissions());

    expect(result.current.can("platform:admin")).toBe(false);
    expect(result.current.capabilities.size).toBe(0);
  });

  it("does not infer admin from group membership or an email domain", () => {
    // The shape of the bug that was deleted: a member whose groups and email
    // read like an operator's, but whose server-resolved role does not.
    mockUser = {
      ...MEMBER,
      email: "jane@amazon.com",
      groups: ["platform-admins", "fangorn-operators", "admin"],
      role: "user",
    };

    const { result } = renderHook(() => usePermissions());

    expect(result.current.can("platform:admin")).toBe(false);
  });

  it("does not grant admin for an admin-adjacent role name", () => {
    // Warden writes exactly "admin" for a platform admin. Anything else is a
    // custom role and holds no platform authority.
    mockUser = { ...MEMBER, role: "workspace-admin" };

    const { result } = renderHook(() => usePermissions());

    expect(result.current.can("platform:admin")).toBe(false);
  });
});

describe("usePermissions loading passthrough", () => {
  it("reports isLoading while the profile is still resolving", () => {
    mockUser = null;
    mockIsLoading = true;

    const { result } = renderHook(() => usePermissions());

    expect(result.current.isLoading).toBe(true);
    // Nothing is granted before the answer is known.
    expect(result.current.can("platform:admin")).toBe(false);
  });

  it("reports isLoading false once the profile has resolved", () => {
    mockUser = ADMIN;

    const { result } = renderHook(() => usePermissions());

    expect(result.current.isLoading).toBe(false);
  });
});

describe("usePermissions memoisation", () => {
  it("returns a stable object while the inputs do not change", () => {
    const { result, rerender } = renderHook(() => usePermissions());
    const first = result.current;

    rerender();

    expect(result.current).toBe(first);
  });

  it("returns a new capability set when the role resolves to admin", () => {
    mockIsLoading = true;
    mockUser = null;
    const { result, rerender } = renderHook(() => usePermissions());
    const whileLoading = result.current;
    expect(whileLoading.can("platform:admin")).toBe(false);

    mockIsLoading = false;
    mockUser = ADMIN;
    rerender();

    expect(result.current).not.toBe(whileLoading);
    expect(result.current.can("platform:admin")).toBe(true);
    expect(result.current.isLoading).toBe(false);
  });
});
