/**
 * AppBanner / AppBannerFooter contract (components/app-banner.tsx)
 *
 * A persistent, display-only banner driven entirely by runtime config:
 *  - No text configured (the default) renders no banner.
 *  - Configured text renders on the configured background color, or a neutral
 *    gray when no color is set.
 *  - The text color is chosen for contrast against a hex background.
 *  - The footer renders only when bannerFooter is enabled.
 *
 * The runtime-config provider is real; the banner reads it via context.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

import { AppBanner, AppBannerFooter } from "@/components/app-banner";
import { RuntimeConfigProvider } from "@/components/providers/runtime-config-provider";
import {
  DEFAULT_RUNTIME_CONFIG,
  type PublicRuntimeConfig,
} from "@/lib/runtime-config";

function renderBanner(overrides: Partial<PublicRuntimeConfig> = {}) {
  return render(
    <RuntimeConfigProvider config={{ ...DEFAULT_RUNTIME_CONFIG, ...overrides }}>
      <AppBanner />
    </RuntimeConfigProvider>,
  );
}

function renderFooter(overrides: Partial<PublicRuntimeConfig> = {}) {
  return render(
    <RuntimeConfigProvider config={{ ...DEFAULT_RUNTIME_CONFIG, ...overrides }}>
      <AppBannerFooter />
    </RuntimeConfigProvider>,
  );
}

describe("AppBanner", () => {
  it("renders no banner with the default config", () => {
    const { container } = renderBanner();
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when the text is blank", () => {
    const { container } = renderBanner({ bannerText: "   " });
    expect(container).toBeEmptyDOMElement();
  });

  it("renders the configured text and color", () => {
    renderBanner({ bannerText: "STAGING", bannerColor: "#c8102e" });
    const banner = screen.getByRole("note", { name: "STAGING" });
    expect(banner).toHaveTextContent("STAGING");
    expect(banner).toHaveStyle({
      backgroundColor: "#c8102e",
      color: "#ffffff",
    });
  });

  it("renders on a neutral gray when no color is set", () => {
    renderBanner({ bannerText: "DEVELOPMENT" });
    expect(screen.getByRole("note", { name: "DEVELOPMENT" })).toHaveStyle({
      backgroundColor: "#4b5563",
      color: "#ffffff",
    });
  });

  it("falls back to the neutral gray when the color is blank", () => {
    renderBanner({ bannerText: "DEVELOPMENT", bannerColor: "   " });
    expect(screen.getByRole("note", { name: "DEVELOPMENT" })).toHaveStyle({
      backgroundColor: "#4b5563",
    });
  });

  it.each([
    ["#fce83a", "#000000"],
    ["#ff8c00", "#000000"],
    ["#fff", "#000000"],
    ["#007a33", "#ffffff"],
    ["#0033a0", "#ffffff"],
    ["red", "#ffffff"],
  ])("picks a legible text color on %s", (bannerColor, color) => {
    renderBanner({ bannerText: "DEMO", bannerColor });
    expect(screen.getByRole("note", { name: "DEMO" })).toHaveStyle({ color });
  });

  it("grows with wrapped text instead of clipping it (min-height, not fixed height; WCAG 1.4.10)", () => {
    renderBanner({ bannerText: "A LONG DEPLOYMENT BANNER THAT MAY WRAP" });
    const bar = screen.getByRole("note");
    expect(bar).toHaveClass("min-h-5");
    expect(bar).not.toHaveClass("h-5");
  });
});

describe("AppBannerFooter", () => {
  it("renders nothing when the footer is disabled", () => {
    const { container } = renderFooter({
      bannerText: "STAGING",
      bannerFooter: false,
    });
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when enabled but no text is set", () => {
    const { container } = renderFooter({ bannerFooter: true });
    expect(container).toBeEmptyDOMElement();
  });

  it("renders the same banner when the footer is enabled", () => {
    renderFooter({
      bannerText: "STAGING",
      bannerColor: "#0033a0",
      bannerFooter: true,
    });
    expect(screen.getByRole("note", { name: "STAGING" })).toHaveStyle({
      backgroundColor: "#0033a0",
    });
  });
});
