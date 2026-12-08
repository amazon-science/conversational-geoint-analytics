/**
 * Contract for app/admin/layout.tsx (AdminLayout):
 *
 * - Renders admin chrome (Fangorn link + "Platform admin" label + UserMenu)
 *   for every state, so a denied user still has a way out.
 * - Renders children ONLY when the profile has resolved AND isAdmin is true.
 * - While isLoading, shows a loading state and NOT the children — an admin
 *   must not see "access required" flash before their role resolves, and a
 *   non-admin must not see the children flash before the redirect lands.
 * - When resolved and not an admin, shows the "Admin access required" denial
 *   and pushes the user to "/" (useAdminGuard). The denial is cosmetic: real
 *   enforcement is Xylem's require_platform_admin.
 * - Deliberately does NOT render the workspace shell (no workspace picker,
 *   layout selector, or floating viewport) — nothing under /admin is
 *   workspace-scoped.
 */
import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

import AdminLayout from "@/app/admin/layout";

const mockPush = jest.fn();
jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: mockPush, replace: jest.fn() }),
}));

let mockProfile = { isAdmin: false, isLoading: false };
jest.mock("@/hooks/use-user-profile", () => ({
  useUserProfile: () => mockProfile,
}));

jest.mock("@/components/header/user-menu", () => ({
  UserMenu: () => <div data-testid="user-menu">menu</div>,
}));

beforeEach(() => {
  jest.clearAllMocks();
  mockProfile = { isAdmin: false, isLoading: false };
});

function renderLayout() {
  return render(
    <AdminLayout>
      <p>registry body</p>
    </AdminLayout>,
  );
}

describe("AdminLayout chrome", () => {
  it("renders the platform-admin header and user menu for an admin", () => {
    mockProfile = { isAdmin: true, isLoading: false };
    renderLayout();

    expect(screen.getByText("Platform admin")).toBeInTheDocument();
    expect(screen.getByTestId("user-menu")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /fangorn/i })).toHaveAttribute(
      "href",
      "/home",
    );
  });

  it("still renders the header when access is denied", () => {
    renderLayout();

    expect(screen.getByText("Platform admin")).toBeInTheDocument();
    expect(screen.getByTestId("user-menu")).toBeInTheDocument();
  });
});

describe("AdminLayout gating", () => {
  it("renders children for an admin and does not redirect", () => {
    mockProfile = { isAdmin: true, isLoading: false };
    renderLayout();

    expect(screen.getByText("registry body")).toBeInTheDocument();
    expect(screen.queryByText(/admin access required/i)).not.toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
  });

  it("hides children and redirects a non-admin to the root route", () => {
    renderLayout();

    expect(screen.queryByText("registry body")).not.toBeInTheDocument();
    expect(screen.getByText(/admin access required/i)).toBeInTheDocument();
    expect(mockPush).toHaveBeenCalledWith("/");
  });

  it("shows loading — not the denial and not the children — while the role resolves", () => {
    mockProfile = { isAdmin: false, isLoading: true };
    renderLayout();

    expect(screen.getByText(/loading/i)).toBeInTheDocument();
    expect(screen.queryByText("registry body")).not.toBeInTheDocument();
    expect(screen.queryByText(/admin access required/i)).not.toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
  });

  it("reveals children once an admin's role resolves", () => {
    mockProfile = { isAdmin: false, isLoading: true };
    const { rerender } = renderLayout();
    expect(screen.queryByText("registry body")).not.toBeInTheDocument();

    mockProfile = { isAdmin: true, isLoading: false };
    rerender(
      <AdminLayout>
        <p>registry body</p>
      </AdminLayout>,
    );

    expect(screen.getByText("registry body")).toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
  });
});
