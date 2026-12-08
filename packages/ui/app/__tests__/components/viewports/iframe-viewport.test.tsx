import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockUseAuth = jest.fn();
jest.mock("@/hooks/auth", () => ({
  useAuth: () => mockUseAuth(),
}));

jest.mock("@/hooks/use-iframe-bridge", () => ({
  useIFrameBridge: jest.fn(() => ({ sendMessage: jest.fn() })),
}));

import { IFrameViewport } from "@/components/viewports/iframe-viewport";

function renderViewport(state?: Record<string, unknown>) {
  return render(<IFrameViewport id="test-viewport" state={state} />);
}

describe("IFrameViewport", () => {
  beforeEach(() => {
    mockUseAuth.mockReturnValue({ isAuthenticated: true, isLoading: false });
  });

  describe("identity gate (identityRequired)", () => {
    it("blocks rendering when not authenticated (default identityRequired=true)", () => {
      mockUseAuth.mockReturnValue({ isAuthenticated: false, isLoading: false });
      renderViewport({
        url: "https://grafana.internal/d/abc",
        allowedOrigins: ["https://grafana.internal"],
      });
      expect(screen.getByText("Authentication required")).toBeInTheDocument();
    });

    it("shows loading spinner while auth is resolving", () => {
      mockUseAuth.mockReturnValue({ isAuthenticated: false, isLoading: true });
      renderViewport({
        url: "https://grafana.internal/d/abc",
        allowedOrigins: ["https://grafana.internal"],
      });
      expect(screen.queryByText("Authentication required")).not.toBeInTheDocument();
      expect(screen.queryByTitle("Embedded content")).not.toBeInTheDocument();
    });

    it("renders iframe when authenticated", () => {
      renderViewport({
        url: "https://grafana.internal/d/abc",
        allowedOrigins: ["https://grafana.internal"],
      });
      expect(screen.getByTitle("Embedded content")).toBeInTheDocument();
      expect(screen.getByTitle("Embedded content")).toHaveAttribute(
        "src",
        "https://grafana.internal/d/abc",
      );
    });

    it("skips identity gate when identityRequired=false", () => {
      mockUseAuth.mockReturnValue({ isAuthenticated: false, isLoading: false });
      renderViewport({
        url: "https://public.example.com/widget",
        allowedOrigins: ["https://public.example.com"],
        identityRequired: false,
      });
      expect(screen.getByTitle("Embedded content")).toBeInTheDocument();
    });
  });

  describe("URL validation", () => {
    it("shows placeholder when no URL configured", () => {
      renderViewport({});
      expect(screen.getByText("No URL configured")).toBeInTheDocument();
    });

    it("blocks javascript: protocol", () => {
      renderViewport({
        url: "javascript:alert(1)",
        allowedOrigins: ["https://example.com"],
      });
      expect(
        screen.getByText("Blocked: URL uses a disallowed protocol"),
      ).toBeInTheDocument();
    });

    it("blocks data: protocol", () => {
      renderViewport({
        url: "data:text/html,<script>alert(1)</script>",
        allowedOrigins: ["https://example.com"],
      });
      expect(
        screen.getByText("Blocked: URL uses a disallowed protocol"),
      ).toBeInTheDocument();
    });

    it("allows https URLs", () => {
      renderViewport({
        url: "https://mlflow.internal/experiments",
        allowedOrigins: ["https://mlflow.internal"],
      });
      expect(screen.getByTitle("Embedded content")).toHaveAttribute(
        "src",
        "https://mlflow.internal/experiments",
      );
    });

    it("allows relative paths", () => {
      renderViewport({
        url: "/mlflow",
        allowedOrigins: ["http://localhost:3000"],
      });
      expect(screen.getByTitle("Embedded content")).toHaveAttribute("src", "/mlflow");
    });
  });

  describe("origin allowlist", () => {
    it("blocks when no allowedOrigins configured", () => {
      renderViewport({ url: "https://example.com" });
      expect(screen.getByText("No allowed origins configured")).toBeInTheDocument();
    });

    it("blocks when allowedOrigins is empty array", () => {
      renderViewport({ url: "https://example.com", allowedOrigins: [] });
      expect(screen.getByText("No allowed origins configured")).toBeInTheDocument();
    });
  });

  describe("sandbox hardening", () => {
    it("applies default sandbox when none specified", () => {
      renderViewport({
        url: "https://example.com/app",
        allowedOrigins: ["https://example.com"],
      });
      const iframe = screen.getByTitle("Embedded content");
      expect(iframe).toHaveAttribute(
        "sandbox",
        "allow-scripts allow-same-origin allow-forms",
      );
    });

    it("applies custom sandbox tokens", () => {
      renderViewport({
        url: "https://example.com/app",
        allowedOrigins: ["https://example.com"],
        sandbox: "allow-scripts allow-popups",
      });
      const iframe = screen.getByTitle("Embedded content");
      expect(iframe).toHaveAttribute("sandbox", "allow-scripts allow-popups");
    });

    it("strips dangerous sandbox tokens", () => {
      renderViewport({
        url: "https://example.com/app",
        allowedOrigins: ["https://example.com"],
        sandbox: "allow-scripts allow-top-navigation allow-modals",
      });
      const iframe = screen.getByTitle("Embedded content");
      expect(iframe).toHaveAttribute("sandbox", "allow-scripts");
    });
  });

  describe("security attributes", () => {
    it("sets referrerPolicy to no-referrer", () => {
      renderViewport({
        url: "https://example.com/app",
        allowedOrigins: ["https://example.com"],
      });
      const iframe = screen.getByTitle("Embedded content");
      expect(iframe).toHaveAttribute("referrerPolicy", "no-referrer");
    });

    it("sets allow to empty string", () => {
      renderViewport({
        url: "https://example.com/app",
        allowedOrigins: ["https://example.com"],
      });
      const iframe = screen.getByTitle("Embedded content");
      expect(iframe).toHaveAttribute("allow", "");
    });
  });

  describe("custom title", () => {
    it("uses provided title", () => {
      renderViewport({
        url: "https://example.com/app",
        allowedOrigins: ["https://example.com"],
        title: "MLFlow Dashboard",
      });
      expect(screen.getByTitle("MLFlow Dashboard")).toBeInTheDocument();
    });
  });
});
