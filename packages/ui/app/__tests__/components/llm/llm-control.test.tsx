/**
 * LLMControl contract (components/llm/llm-control.tsx)
 *
 * The platform's one routing policy as a viewport, PDR-002 style: facets
 * (routing | governance | gateway | discovery | history) computed as data
 * from `can('platform:admin')`. All five hang off the one predicate today, so
 * the contract's degenerate check is that a non-admin gets NO facet.
 *
 * The load-bearing behaviours, each mirroring a server-side validator or
 * concurrency rule in entmoot/domain/models/llm.py:
 *
 *  - Retain-on-omit: a routing-only save NEVER carries `model_policy` — that
 *    omission is what keeps the routing editor from clobbering governance.
 *  - Full-replacement echo: a governance-only save carries `primary` and
 *    `fallbacks` verbatim from the loaded settings, because omitting them
 *    would clear the chain.
 *  - Chain duplicates are rejected client-side on the composite ModelRef key
 *    (provider|region|project_id|model_id), before any network call.
 *  - Clearing the chain is two-step and sends `confirm_clear: true`; a plain
 *    save with a cleared chain never fires.
 *  - A 409 re-fetches the settings, names what changed, keeps the draft, and
 *    NEVER retries the PUT.
 *  - Governance duplicate selectors block the save client-side.
 *  - Discovery never auto-triggers; an absent cache renders "No discovery has
 *    run" with the refresh affordance. Completion is polled on `refreshed_at`
 *    advancing — `running` stays false throughout a successful poll, because
 *    the flag is per-replica.
 *  - History paginates on has_more/next_cursor, newest-first as given.
 *
 * Boundaries mocked: the entmoot client and the auth session (what
 * usePermissions resolves capability from). The llm-admin hooks and
 * react-query are real, so the wiring from capability to request is exercised.
 */

import React from "react";
import { render, screen, waitFor, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError, ruleSelector } from "@fangorn/core";
import type { ModelIdPolicyRule } from "@fangorn/core";

// --- Boundary mocks ---------------------------------------------------------

const mockGetLlmSettings = jest.fn();
const mockUpdateLlmSettings = jest.fn();
const mockListLlmSettingsHistory = jest.fn();
const mockListLlmModels = jest.fn();
const mockTriggerModelDiscovery = jest.fn();
const mockGetModelDiscoveryStatus = jest.fn();
const mockTestLlmModel = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    entmoot: {
      getLlmSettings: (...args: unknown[]) => mockGetLlmSettings(...args),
      updateLlmSettings: (...args: unknown[]) =>
        mockUpdateLlmSettings(...args),
      listLlmSettingsHistory: (...args: unknown[]) =>
        mockListLlmSettingsHistory(...args),
      listLlmModels: (...args: unknown[]) => mockListLlmModels(...args),
      triggerModelDiscovery: (...args: unknown[]) =>
        mockTriggerModelDiscovery(...args),
      getModelDiscoveryStatus: (...args: unknown[]) =>
        mockGetModelDiscoveryStatus(...args),
      testLlmModel: (...args: unknown[]) => mockTestLlmModel(...args),
    },
  }),
}));

// The session boundary. usePermissions -> useUserProfile -> useAuth, so `role`
// here is the only thing that grants the facets.
let mockRole = "admin";
jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: {
      id: "u-1",
      name: "Jane Doe",
      email: "jane@example.com",
      role: mockRole,
    },
    isAuthenticated: true,
    isLoading: false,
    logout: jest.fn(),
  }),
}));

import { LLMControl, LLMControlViewport } from "@/components/llm/llm-control";

// --- Fixtures ---------------------------------------------------------------

const REF_A = {
  provider: "bedrock_runtime",
  model_id: "anthropic.claude-sonnet",
  region: "us-east-1",
  project_id: null,
  routing_scope: "regional",
  geography: null,
};
const REF_B = { ...REF_A, model_id: "anthropic.claude-haiku" };
// The detail every revisioned admin route returns for a stale write.
const STALE_REVISION = JSON.stringify({
  message: "Expected revision 3 but store is at 4",
  expected_revision: 3,
  current_revision: 4,
});
const REF_C = { ...REF_A, model_id: "amazon.nova-lite" };
const REF_X = { ...REF_A, model_id: "legacy.model" };

const CAPS = { chat: true, seads: false, streaming: true, tool_use: true };

function discovered(ref: typeof REF_A, name: string, selectable = true) {
  return {
    ref,
    display_name: name,
    provider_name: "Amazon Bedrock",
    source_type: "foundation-model",
    capabilities: CAPS,
    availability: selectable ? "available" : "unauthorized",
    selectable,
    base_selectable: selectable,
    policy_action: "allow",
    policy_match: null,
    disabled_reasons: selectable ? [] : ["No model access grant"],
    discovered_at: "2026-09-01T09:00:00Z",
    stale: false,
    metadata: {},
  };
}

const MODEL_A = discovered(REF_A, "Claude Sonnet");
const MODEL_B = discovered(REF_B, "Claude Haiku");
const MODEL_C = discovered(REF_C, "Nova Lite");
const MODEL_X = discovered(REF_X, "Legacy Model", false);

const SELECTABLE = [MODEL_A, MODEL_B, MODEL_C];
const FULL = [MODEL_A, MODEL_B, MODEL_C, MODEL_X];

const RULE_1 = {
  model_id_pattern: "anthropic.*",
  action: "allow",
  provider: null,
  routing_scope: null,
  geography: null,
  region: null,
};
const RULE_2 = { ...RULE_1, model_id_pattern: "*", action: "deny" };

const SETTINGS = {
  primary: REF_A,
  fallbacks: [REF_B, REF_C],
  model_policy: { default_action: "deny", rules: [RULE_1, RULE_2] },
  revision: 3,
  updated_at: "2026-09-01T10:00:00Z",
  updated_by: "duncan",
};

const EMPTY_STATUS = {
  running: false,
  refreshed_at: null,
  model_count: null,
  stale: null,
  errors: {},
};

const T0 = "2026-09-01T10:00:00Z";
const T1 = "2026-09-01T10:05:00Z";

function renderControl() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <LLMControl />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockRole = "admin";
  mockGetLlmSettings.mockResolvedValue(SETTINGS);
  mockUpdateLlmSettings.mockResolvedValue({ ...SETTINGS, revision: 4 });
  mockListLlmModels.mockImplementation((selectable: boolean) =>
    Promise.resolve(selectable ? SELECTABLE : FULL),
  );
  mockListLlmSettingsHistory.mockResolvedValue({
    items: [],
    next_cursor: null,
    has_more: false,
  });
  mockGetModelDiscoveryStatus.mockResolvedValue({
    ...EMPTY_STATUS,
    refreshed_at: T0,
    model_count: 4,
  });
  mockTriggerModelDiscovery.mockResolvedValue({
    ...EMPTY_STATUS,
    refreshed_at: T0,
  });
  mockTestLlmModel.mockResolvedValue({
    ref: REF_A,
    success: true,
    latency_ms: 300,
    error: null,
    tool_use_unsupported: false,
  });
});

// A discovered model that is reachable (available) but held back from the
// routing picker on unverified tool use — the state the verify probe exists
// for, and the reason the routing facet showed no selectable models.
const UNVERIFIED = {
  ...discovered(
    { ...REF_A, model_id: "anthropic.claude-unverified" },
    "Claude Unverified",
    false,
  ),
  availability: "available",
  capabilities: { chat: false, seads: false, streaming: true, tool_use: false },
  disabled_reasons: [
    "Run a model test to verify the tool-use capability required by Entmoot",
  ],
};

// --- Facets as data -----------------------------------------------------------

describe("LLMControl facets", () => {
  it("offers the five facets to a platform admin", async () => {
    renderControl();

    expect(
      await screen.findByRole("button", { name: "routing" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "governance" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "gateway" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "discovery" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "history" }),
    ).toBeInTheDocument();
  });

  it("offers nothing platform to a non-admin and never asks the API", async () => {
    mockRole = "user";
    renderControl();

    expect(
      await screen.findByText(/Platform administrator capability required/),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "routing" }),
    ).not.toBeInTheDocument();
    // Every route here 403s a non-admin; the surface must not provoke it.
    expect(mockGetLlmSettings).not.toHaveBeenCalled();
    expect(mockListLlmModels).not.toHaveBeenCalled();
  });
});

// --- Routing ------------------------------------------------------------------

describe("LLMControl routing", () => {
  it("saves a reordered chain WITHOUT a model_policy key (governance retained on omit)", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", {
        name: `Move ${REF_B.model_id} down`,
      }),
    );
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    const payload = mockUpdateLlmSettings.mock.calls[0][0];
    expect(payload).toEqual({
      expected_revision: 3,
      primary: REF_A,
      fallbacks: [REF_C, REF_B],
    });
    // The retain-on-omit contract: the key itself must be absent, not null.
    expect("model_policy" in payload).toBe(false);
    expect("confirm_clear" in payload).toBe(false);
  });

  it("rejects a duplicate chain member inline, before any network call", async () => {
    const user = userEvent.setup();
    renderControl();

    // Claude Haiku is already fallback 1 — same composite ModelRef key.
    await user.click(
      await screen.findByRole("button", { name: "Add Claude Haiku" }),
    );

    expect(
      await screen.findByText(/already in the routing chain/),
    ).toBeInTheDocument();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  it("blocks saving fallbacks without a primary and says so", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "Remove primary" }),
    );

    expect(
      await screen.findByText(/Fallbacks require a primary model/),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save routing" })).toBeDisabled();
  });

  it("gates clearing the chain behind the explicit confirm, sending confirm_clear", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "Remove primary" }),
    );
    await user.click(
      screen.getByRole("button", { name: `Remove ${REF_B.model_id}` }),
    );
    await user.click(
      screen.getByRole("button", { name: `Remove ${REF_C.model_id}` }),
    );

    // A cleared chain replaces Save with the two-step clear; the first click
    // only arms it.
    expect(
      screen.queryByRole("button", { name: "Save routing" }),
    ).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Clear routing chain" }),
    );
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Confirm clear" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings).toHaveBeenCalledWith({
      expected_revision: 3,
      primary: null,
      fallbacks: [],
      confirm_clear: true,
    });
  });

  it("abandons an armed clear on cancel", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "Remove primary" }),
    );
    await user.click(
      screen.getByRole("button", { name: `Remove ${REF_B.model_id}` }),
    );
    await user.click(
      screen.getByRole("button", { name: `Remove ${REF_C.model_id}` }),
    );
    await user.click(
      screen.getByRole("button", { name: "Clear routing chain" }),
    );
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "Clear routing chain" }),
    ).toBeInTheDocument();
  });

  it("on a 409 re-fetches, names what changed, and never retries the PUT", async () => {
    const conflicted = {
      ...SETTINGS,
      primary: REF_C,
      fallbacks: [REF_B],
      revision: 4,
      updated_by: "other-admin",
    };
    mockUpdateLlmSettings.mockRejectedValue(
      new ApiError(STALE_REVISION, 409),
    );
    // First read serves revision 3; the post-conflict invalidation re-fetch
    // serves the other admin's revision 4.
    mockGetLlmSettings
      .mockResolvedValueOnce(SETTINGS)
      .mockResolvedValue(conflicted);
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", {
        name: `Move ${REF_B.model_id} down`,
      }),
    );
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    expect(
      await screen.findByText(/Another admin changed the policy first/),
    ).toBeInTheDocument();
    // The banner names what moved: revision, author, and the chain.
    expect(await screen.findByText(/revision 3\s*→\s*4/)).toBeInTheDocument();
    expect(screen.getByText(/updated by other-admin/)).toBeInTheDocument();
    expect(
      screen.getByText(/the primary\/fallback chain changed/),
    ).toBeInTheDocument();
    // Re-fetched, never re-fired.
    expect(mockGetLlmSettings.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(mockUpdateLlmSettings).toHaveBeenCalledTimes(1);

    // The banner's reload is the only offered action: the save is disabled
    // (the re-fetched revision would otherwise let a second click clobber the
    // other admin's change) and discard is withheld.
    expect(screen.getByRole("button", { name: "Save routing" })).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "Discard edits" }),
    ).not.toBeInTheDocument();
  });
});

// --- Governance -----------------------------------------------------------------

describe("LLMControl governance", () => {
  async function openGovernance(user: ReturnType<typeof userEvent.setup>) {
    await user.click(
      await screen.findByRole("button", { name: "governance" }),
    );
    await screen.findByLabelText("Default action");
  }

  it("echoes the loaded chain verbatim when saving governance only", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.selectOptions(screen.getByLabelText("Default action"), "allow");
    await user.click(screen.getByRole("button", { name: "Save governance" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    const payload = mockUpdateLlmSettings.mock.calls[0][0];
    expect(payload).toEqual({
      expected_revision: 3,
      // Full-replacement fields echoed from the loaded settings — omitting
      // them would clear the chain.
      primary: REF_A,
      fallbacks: [REF_B, REF_C],
      model_policy: { default_action: "allow", rules: [RULE_1, RULE_2] },
    });
  });

  it("blocks a duplicate selector client-side, with no PUT", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    // Identical selector tuple to RULE_1: same pattern, no narrowing fields.
    await user.type(
      screen.getByLabelText("Model ID pattern"),
      "anthropic.*",
    );
    await user.selectOptions(screen.getByLabelText("Rule action"), "allow");
    await user.click(screen.getByRole("button", { name: /Add rule/ }));
    await user.click(screen.getByRole("button", { name: "Save governance" }));

    expect(await screen.findByText(/duplicate selector/)).toBeInTheDocument();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  it("rejects a pattern outside the AWS model-ID charset before it joins the table", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.type(screen.getByLabelText("Model ID pattern"), "bad pattern!");
    await user.click(screen.getByRole("button", { name: /Add rule/ }));

    expect(
      await screen.findByText(/AWS model-ID characters plus \* and \?/),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save governance" })).toBeDisabled();
  });

  it("on a governance-only 409 names the governance change and disables the save", async () => {
    // The other admin changed only model_policy: same chain, new rules.
    const conflicted = {
      ...SETTINGS,
      model_policy: { default_action: "allow", rules: [RULE_2] },
      revision: 4,
      updated_by: "other-admin",
    };
    mockUpdateLlmSettings.mockRejectedValue(
      new ApiError(STALE_REVISION, 409),
    );
    mockGetLlmSettings
      .mockResolvedValueOnce(SETTINGS)
      .mockResolvedValue(conflicted);
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.selectOptions(screen.getByLabelText("Default action"), "allow");
    await user.click(screen.getByRole("button", { name: "Save governance" }));

    expect(
      await screen.findByText(/Another admin changed the policy first/),
    ).toBeInTheDocument();
    // The banner diffs governance, not just the chain — which did not move.
    expect(
      await screen.findByText(/the model governance policy changed/),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/the primary\/fallback chain changed/),
    ).not.toBeInTheDocument();
    // Only offered action is the reload: the save is disabled with the draft
    // kept on screen, and the PUT never re-fires.
    expect(
      screen.getByRole("button", { name: "Save governance" }),
    ).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "Discard edits" }),
    ).not.toBeInTheDocument();
    expect(mockUpdateLlmSettings).toHaveBeenCalledTimes(1);
  });
});

// --- Governance assistance --------------------------------------------------------
//
// The rule form's free-text inputs carry suggestion datalists seeded from the
// FULL discovery snapshot, and a live preview evaluates the in-progress rule
// with the same matcher the server uses (ruleMatchesRef mirrors
// model_governance._rule_matches). Rule rows show first-match attribution —
// "decides N" — not raw would-match counts, so a rule shadowed by an earlier
// one reads as decides 0.

describe("LLMControl governance assistance", () => {
  async function openGovernance(user: ReturnType<typeof userEvent.setup>) {
    await user.click(
      await screen.findByRole("button", { name: "governance" }),
    );
    await screen.findByLabelText("Default action");
  }

  it("seeds the model-id and region datalists from the full catalog", async () => {
    const user = userEvent.setup();
    const { container } = renderControl();
    await openGovernance(user);

    await waitFor(() =>
      expect(
        container.querySelectorAll("#llm-rule-model-id-options option"),
      ).toHaveLength(4),
    );
    const ids = [
      ...container.querySelectorAll("#llm-rule-model-id-options option"),
    ].map((o) => (o as HTMLOptionElement).value);
    // Sorted distinct values — includes the non-selectable legacy model,
    // because deny rules are written for exactly those rows.
    expect(ids).toEqual([
      "amazon.nova-lite",
      "anthropic.claude-haiku",
      "anthropic.claude-sonnet",
      "legacy.model",
    ]);
    const regions = [
      ...container.querySelectorAll("#llm-rule-region-options option"),
    ].map((o) => (o as HTMLOptionElement).value);
    expect(regions).toEqual(["us-east-1"]);
  });

  it("previews which discovered models the draft rule matches, in catalog order", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.type(screen.getByLabelText("Model ID pattern"), "anthropic.*");

    expect(
      await screen.findByText(
        "This rule matches 2 of 4 discovered models: anthropic.claude-sonnet, anthropic.claude-haiku",
      ),
    ).toBeInTheDocument();
  });

  it("selector dimensions participate in the preview and can zero it out", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.type(screen.getByLabelText("Model ID pattern"), "*");
    expect(
      await screen.findByText(/This rule matches 4 of 4 discovered models/),
    ).toBeInTheDocument();

    // Every fixture model is us-east-1, so narrowing to another region warns.
    await user.type(screen.getByLabelText("Rule region"), "us-west-2");
    expect(
      await screen.findByText(
        "This rule matches none of the discovered models — check the pattern and selectors.",
      ),
    ).toBeInTheDocument();
  });

  it("shows first-match attribution per rule and for the default action", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    // RULE_1 (anthropic.*) decides sonnet+haiku; RULE_2 (*) decides the rest
    // by first match, and nothing falls through to the default.
    expect(await screen.findAllByText("decides 2")).toHaveLength(2);
    expect(
      screen.getByText(/currently decides 0 of 4 discovered models/),
    ).toBeInTheDocument();
  });
});

// --- Gateway ---------------------------------------------------------------

describe("LLMControl gateway", () => {
  async function openGateway(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: "gateway" }));
    await screen.findByLabelText("Base URL");
  }

  it("renders the not-configured state when no gateway is stored", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGateway(user);

    expect(screen.getByText(/Not configured/)).toBeInTheDocument();
    expect(screen.getByLabelText("Base URL")).toHaveValue("");
    expect(
      screen.queryByRole("button", { name: /Remove gateway/ }),
    ).not.toBeInTheDocument();
  });

  it("saves base URL and newline-separated model ids, echoing the chain verbatim", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGateway(user);

    await user.type(
      screen.getByLabelText("Base URL"),
      "https://litellm.example.com/v1",
    );
    await user.type(
      screen.getByLabelText(/Model IDs/),
      "gemma-3-27b-it\nqwen3-32b",
    );
    await user.click(screen.getByRole("button", { name: "Save gateway" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    const payload = mockUpdateLlmSettings.mock.calls[0][0];
    expect(payload).toEqual({
      expected_revision: 3,
      // Full-replacement fields echoed from the loaded settings — omitting
      // them would clear the chain.
      primary: REF_A,
      fallbacks: [REF_B, REF_C],
      openai_gateway: {
        base_url: "https://litellm.example.com/v1",
        model_ids: ["gemma-3-27b-it", "qwen3-32b"],
      },
    });
  });

  it("blocks saving a whitespace-only base URL client-side, with no PUT", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGateway(user);

    await user.type(screen.getByLabelText("Base URL"), "   ");
    await user.click(screen.getByRole("button", { name: "Save gateway" }));

    expect(await screen.findByText(/Base URL is required/)).toBeInTheDocument();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  it("renders a stored gateway and removes it with an explicit null, chain intact", async () => {
    mockGetLlmSettings.mockResolvedValue({
      ...SETTINGS,
      openai_gateway: {
        base_url: "https://litellm.example.com/v1",
        model_ids: ["gemma-3-27b-it"],
      },
    });
    const user = userEvent.setup();
    renderControl();
    await openGateway(user);

    expect(screen.getByLabelText("Base URL")).toHaveValue(
      "https://litellm.example.com/v1",
    );
    expect(screen.getByLabelText(/Model IDs/)).toHaveValue("gemma-3-27b-it");

    await user.click(
      await screen.findByRole("button", { name: /Remove gateway/ }),
    );

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    const payload = mockUpdateLlmSettings.mock.calls[0][0];
    expect(payload).toEqual({
      expected_revision: 3,
      primary: REF_A,
      fallbacks: [REF_B, REF_C],
      openai_gateway: null,
    });
  });

  it("on a 409 names the conflict and disables the save, keeping the draft", async () => {
    mockUpdateLlmSettings.mockRejectedValue(
      new ApiError(STALE_REVISION, 409),
    );
    mockGetLlmSettings
      .mockResolvedValueOnce(SETTINGS)
      .mockResolvedValue({ ...SETTINGS, revision: 4, updated_by: "other-admin" });
    const user = userEvent.setup();
    renderControl();
    await openGateway(user);

    await user.type(
      screen.getByLabelText("Base URL"),
      "https://litellm.example.com/v1",
    );
    await user.click(screen.getByRole("button", { name: "Save gateway" }));

    expect(
      await screen.findByText(/Another admin changed the policy first/),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save gateway" })).toBeDisabled();
    // The draft is kept on screen, not discarded by the failed attempt.
    expect(screen.getByLabelText("Base URL")).toHaveValue(
      "https://litellm.example.com/v1",
    );
  });
});

// --- Discovery ------------------------------------------------------------------

describe("LLMControl discovery", () => {
  it("renders the never-ran empty state with the refresh affordance and never auto-triggers", async () => {
    mockListLlmModels.mockResolvedValue([]);
    mockGetModelDiscoveryStatus.mockResolvedValue(EMPTY_STATUS);
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "discovery" }),
    );

    expect(
      await screen.findByText(/No discovery has run/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Refresh this region/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Refresh all regions/ }),
    ).toBeInTheDocument();
    // Discovery is admin-triggered by design — never fired by a render.
    expect(mockTriggerModelDiscovery).not.toHaveBeenCalled();
  });

  it("distinguishes a completed-but-empty discovery from one that never ran", async () => {
    mockListLlmModels.mockResolvedValue([]);
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "discovery" }),
    );

    expect(
      await screen.findByText(/Discovery found no models/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/No discovery has run/)).not.toBeInTheDocument();
  });

  it("shows the full catalog: names, provider, availability, capabilities, disabled reasons", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "discovery" }),
    );

    expect(await screen.findByText("Legacy Model")).toBeInTheDocument();
    expect(mockListLlmModels).toHaveBeenCalledWith(false);
    // "unauthorized" and "not selectable" now also appear as filter options,
    // so assert presence via getAllByText rather than a single match.
    expect(screen.getAllByText("unauthorized").length).toBeGreaterThan(0);
    expect(screen.getByText("No model access grant")).toBeInTheDocument();
    expect(screen.getAllByText("selectable").length).toBeGreaterThan(0);
    expect(screen.getAllByText("not selectable").length).toBeGreaterThan(0);
  });

  it("withholds the refresh triggers until the status baseline has loaded", async () => {
    // An unresolved status GET means no baseline: a trigger now would arm
    // polling on null, which the 202's echoed old refreshed_at immediately
    // "advances" — reporting completion against the stale catalog.
    mockGetModelDiscoveryStatus.mockImplementation(
      () => new Promise(() => {}),
    );
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "discovery" }),
    );

    expect(
      await screen.findByRole("button", { name: /Refresh this region/ }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: /Refresh all regions/ }),
    ).toBeDisabled();
  });

  it("polls on refreshed_at advancing — never on running — then refetches the catalog", async () => {
    jest.useFakeTimers();
    try {
      const user = userEvent.setup({
        advanceTimers: (ms) => jest.advanceTimersByTime(ms),
      });
      renderControl();

      await user.click(
        await screen.findByRole("button", { name: "discovery" }),
      );
      const allRegions = await screen.findByRole("button", {
        name: /Refresh all regions/,
      });

      // After the trigger the status stays at T0 (running:false throughout —
      // the per-replica flag must not drive anything), then advances to T1.
      mockGetModelDiscoveryStatus
        .mockResolvedValueOnce({ ...EMPTY_STATUS, refreshed_at: T0 })
        .mockResolvedValueOnce({ ...EMPTY_STATUS, refreshed_at: T0 })
        .mockResolvedValue({ ...EMPTY_STATUS, refreshed_at: T1 });
      const modelCallsBefore = mockListLlmModels.mock.calls.length;

      await user.click(allRegions);
      await waitFor(() =>
        expect(mockTriggerModelDiscovery).toHaveBeenCalledWith("all-regions"),
      );

      // Bounded ticks until the advanced snapshot lands and the catalog is
      // invalidated (observed as a fresh listLlmModels call).
      for (
        let tick = 0;
        tick < 8 && mockListLlmModels.mock.calls.length === modelCallsBefore;
        tick++
      ) {
        await act(async () => {
          await jest.advanceTimersByTimeAsync(3_050);
        });
      }
      expect(mockListLlmModels.mock.calls.length).toBeGreaterThan(
        modelCallsBefore,
      );

      // Polling stopped: further time brings no further status requests.
      const statusCalls = mockGetModelDiscoveryStatus.mock.calls.length;
      await act(async () => {
        await jest.advanceTimersByTimeAsync(3_050 * 3);
      });
      expect(mockGetModelDiscoveryStatus).toHaveBeenCalledTimes(statusCalls);
    } finally {
      jest.useRealTimers();
    }
  });
});

// --- Discovery table (headers / router column / filters / sort) --------------------

describe("LLMControl discovery table", () => {
  async function openDiscovery(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: "discovery" }));
    await screen.findByText("Claude Sonnet");
  }

  it("renders sortable column headers and a capabilities header", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    for (const col of ["Model", "Router", "Availability", "Status"]) {
      expect(
        screen.getByRole("button", { name: `Sort by ${col}` }),
      ).toBeInTheDocument();
    }
    expect(screen.getByText("Capabilities")).toBeInTheDocument();
  });

  it("names each model's invocation router, keeping the word that identifies it", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    // The fixtures are all bedrock_runtime. The label must read "bedrock", not
    // "runtime": both routers share the bedrock_ prefix, so stripping it drops
    // the identifying word and leaves two labels split only by a suffix.
    expect(screen.getAllByText("bedrock").length).toBeGreaterThan(0);
    expect(screen.queryByText("runtime")).not.toBeInTheDocument();
  });

  it("offers every supported router in the filter, not only the discovered one", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    // The routers are a closed set, so an absent option would read as an
    // absent router rather than as a snapshot that found none of them.
    const options = Array.from(
      (
        (await screen.findByLabelText(
          "Filter by router",
        )) as HTMLSelectElement
      ).options,
    ).map((o) => [o.value, o.textContent]);
    expect(options).toEqual([
      ["all", "all"],
      ["bedrock_mantle", "bedrock-mantle"],
      ["bedrock_runtime", "bedrock"],
      ["openai_compatible", "openai-compatible"],
    ]);
  });

  it("filters the table by selectable", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    await user.selectOptions(
      screen.getByLabelText("Filter by selectable"),
      "not",
    );
    // The non-selectable Legacy Model stays; the selectable Claude Sonnet goes.
    expect(screen.getByText("Legacy Model")).toBeInTheDocument();
    expect(screen.queryByText("Claude Sonnet")).not.toBeInTheDocument();
  });

  it("filters the table by availability", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    await user.selectOptions(
      screen.getByLabelText("Filter by availability"),
      "unauthorized",
    );
    // Only the unauthorized Legacy Model remains.
    expect(screen.getByText("Legacy Model")).toBeInTheDocument();
    expect(screen.queryByText("Claude Sonnet")).not.toBeInTheDocument();
    expect(screen.queryByText("Nova Lite")).not.toBeInTheDocument();
  });

  it("sorts rows by model name and reverses on a second click", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    // Selectable set: Claude Sonnet, Claude Haiku, Nova Lite. Default sort is
    // name ascending → Haiku precedes Sonnet in the DOM.
    const following = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(
      screen
        .getByText("Claude Haiku")
        .compareDocumentPosition(screen.getByText("Claude Sonnet")) & following,
    ).toBeTruthy();

    // Descending flips the order.
    await user.click(screen.getByRole("button", { name: "Sort by Model" }));
    expect(
      screen
        .getByText("Claude Sonnet")
        .compareDocumentPosition(screen.getByText("Claude Haiku")) & following,
    ).toBeTruthy();
  });
});

// --- Model verification -----------------------------------------------------------
//
// The routing picker filters on `selectable`, and Bedrock discovery leaves
// tool-capable models unselectable until a live probe verifies tool use. The
// discovery facet offers that probe ("Verify tool use") only where it can
// help — available-but-unselectable — and a pass invalidates the catalog so
// the promoted model reaches the picker.

describe("LLMControl model verification", () => {
  async function openDiscovery(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: "discovery" }));
  }

  it("offers verify only for available-but-unselectable models", async () => {
    // FULL fixture: A/B/C available+selectable (no button), X unauthorized
    // (terminal — no button), UNVERIFIED available+unselectable (button).
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(selectable ? SELECTABLE : [...FULL, UNVERIFIED]),
    );
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    await screen.findByText("Claude Unverified");
    // Exactly one row exposes the probe.
    const verifyButtons = screen.getAllByRole("button", {
      name: /Verify tool use/,
    });
    expect(verifyButtons).toHaveLength(1);
    expect(
      screen.getByRole("button", {
        name: "Verify tool use for Claude Unverified",
      }),
    ).toBeInTheDocument();
    // The unauthorized legacy model gets no probe — it would only ever fail.
    expect(
      screen.queryByRole("button", { name: "Verify tool use for Legacy Model" }),
    ).not.toBeInTheDocument();
  });

  it("probes the model's ref and refetches the catalog on a passing verdict", async () => {
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(selectable ? SELECTABLE : [...FULL, UNVERIFIED]),
    );
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    await screen.findByText("Claude Unverified");
    const callsBefore = mockListLlmModels.mock.calls.length;
    await user.click(
      screen.getByRole("button", {
        name: "Verify tool use for Claude Unverified",
      }),
    );

    // The probe runs against exactly this model's ref.
    await waitFor(() =>
      expect(mockTestLlmModel).toHaveBeenCalledWith(UNVERIFIED.ref),
    );
    // A pass invalidates the catalog — observed as a fresh listLlmModels call.
    await waitFor(() =>
      expect(mockListLlmModels.mock.calls.length).toBeGreaterThan(callsBefore),
    );
  });

  it("shows the reason on a failed probe and does NOT refetch the catalog", async () => {
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(selectable ? SELECTABLE : [...FULL, UNVERIFIED]),
    );
    mockTestLlmModel.mockResolvedValue({
      ref: UNVERIFIED.ref,
      success: false,
      latency_ms: 120,
      error: "model does not support tool use",
      tool_use_unsupported: true,
    });
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);

    await screen.findByText("Claude Unverified");
    const callsBefore = mockListLlmModels.mock.calls.length;
    await user.click(
      screen.getByRole("button", {
        name: "Verify tool use for Claude Unverified",
      }),
    );

    // The failed verdict surfaces inline; the model stays unselectable and the
    // catalog is not refetched (no state changed server-side).
    expect(await screen.findByText("no tool use")).toBeInTheDocument();
    expect(mockListLlmModels.mock.calls.length).toBe(callsBefore);
  });
});

// --- History --------------------------------------------------------------------

describe("LLMControl history", () => {
  const entry = (id: number, revision: number) => ({
    id,
    revision,
    primary: REF_A,
    fallbacks: [REF_B],
    model_policy: { default_action: "deny", rules: [RULE_1] },
    action: "update",
    changed_at: "2026-09-01T10:00:00Z",
    changed_by: "duncan",
  });

  it("renders newest-first pages and loads more only while has_more", async () => {
    mockListLlmSettingsHistory.mockImplementation((cursor?: string) =>
      Promise.resolve(
        cursor === "cursor-2"
          ? { items: [entry(1, 4)], next_cursor: null, has_more: false }
          : {
              items: [entry(3, 6), entry(2, 5)],
              next_cursor: "cursor-2",
              has_more: true,
            },
      ),
    );
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "history" }));

    // Rendered in the order the API returned — newest first.
    expect(await screen.findByText("rev 6")).toBeInTheDocument();
    const revisions = screen
      .getAllByText(/^rev \d+$/)
      .map((el) => el.textContent);
    expect(revisions).toEqual(["rev 6", "rev 5"]);

    await user.click(screen.getByRole("button", { name: "Load more" }));

    expect(await screen.findByText("rev 4")).toBeInTheDocument();
    expect(mockListLlmSettingsHistory).toHaveBeenCalledWith("cursor-2", 50);
    // Exhausted: the affordance goes away rather than offering a dead click.
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Load more" }),
      ).not.toBeInTheDocument(),
    );
  });

  it("expands an entry to its chain and governance summary", async () => {
    mockListLlmSettingsHistory.mockResolvedValue({
      items: [entry(3, 6)],
      next_cursor: null,
      has_more: false,
    });
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "history" }));
    await user.click(await screen.findByText("rev 6"));

    expect(screen.getByText(REF_A.model_id)).toBeInTheDocument();
    expect(screen.getByText("1 rule(s), default deny")).toBeInTheDocument();
  });
});

// --- Routing edit mechanics -------------------------------------------------
//
// The chain editor's local-draft model: a draft mirrors the loaded settings
// until an edit makes it dirty. These cover the edit verbs themselves — adding,
// reordering at the boundaries, discarding, and recovering from a conflict —
// which the save-shape tests above take for granted.

describe("LLMControl routing edits", () => {
  const REF_D = { ...REF_A, model_id: "amazon.nova-pro" };
  const MODEL_D = discovered(REF_D, "Nova Pro");

  beforeEach(() => {
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(
        selectable ? [...SELECTABLE, MODEL_D] : [...FULL, MODEL_D],
      ),
    );
  });

  it("appends an added model as the last fallback when a primary exists", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "Add Nova Pro" }));
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0]).toEqual({
      expected_revision: 3,
      primary: REF_A,
      fallbacks: [REF_B, REF_C, REF_D],
    });
  });

  it("an added model becomes the primary when the chain has none", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "Remove primary" }));
    await user.click(screen.getByRole("button", { name: "Add Nova Pro" }));
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0]).toEqual({
      expected_revision: 3,
      primary: REF_D,
      fallbacks: [REF_B, REF_C],
    });
  });

  it("clears the duplicate-add error once a distinct model is added", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "Add Claude Haiku" }),
    );
    expect(
      await screen.findByText(/already in the routing chain/),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Add Nova Pro" }));

    expect(
      screen.queryByText(/already in the routing chain/),
    ).not.toBeInTheDocument();
  });

  it("a move past either end of the fallback list is a no-op", async () => {
    const user = userEvent.setup();
    renderControl();

    // Fallbacks are [B, C]: B cannot rise, C cannot fall.
    await user.click(
      await screen.findByRole("button", { name: `Move ${REF_B.model_id} up` }),
    );
    await user.click(
      screen.getByRole("button", { name: `Move ${REF_C.model_id} down` }),
    );

    // Neither click dirtied the draft, so there is nothing to discard or save.
    expect(
      screen.queryByRole("button", { name: "Discard edits" }),
    ).not.toBeInTheDocument();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  it("discarding edits restores the loaded chain and re-disables the save", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: `Move ${REF_B.model_id} down` }),
    );
    const following = Node.DOCUMENT_POSITION_FOLLOWING;
    const rowFor = (ref: typeof REF_A) =>
      screen.getByRole("button", { name: `Remove ${ref.model_id}` });
    const precedes = (first: typeof REF_A, second: typeof REF_A) =>
      Boolean(rowFor(first).compareDocumentPosition(rowFor(second)) & following);

    // The edit put C ahead of B.
    expect(precedes(REF_C, REF_B)).toBe(true);

    await user.click(screen.getByRole("button", { name: "Discard edits" }));

    // Back to the loaded order, and with no draft there is nothing to save.
    expect(precedes(REF_B, REF_C)).toBe(true);
    expect(screen.getByRole("button", { name: "Save routing" })).toBeDisabled();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  it("reloading the other admin's version drops the draft and re-enables the save", async () => {
    const conflicted = { ...SETTINGS, revision: 4, updated_by: "other-admin" };
    mockUpdateLlmSettings.mockRejectedValue(
      new ApiError(STALE_REVISION, 409),
    );
    mockGetLlmSettings
      .mockResolvedValueOnce(SETTINGS)
      .mockResolvedValue(conflicted);
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: `Move ${REF_B.model_id} down` }),
    );
    await user.click(screen.getByRole("button", { name: "Save routing" }));
    await screen.findByText(/Another admin changed the policy first/);

    await user.click(
      screen.getByRole("button", { name: "Reload their version" }),
    );

    await waitFor(() =>
      expect(
        screen.queryByText(/Another admin changed the policy first/),
      ).not.toBeInTheDocument(),
    );
    // The draft is gone, so there is nothing left to discard and the save is
    // inert again — the reloaded revision is the new baseline.
    expect(
      screen.queryByRole("button", { name: "Discard edits" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save routing" })).toBeDisabled();
  });

  it("reports a non-conflict save failure inline", async () => {
    mockUpdateLlmSettings.mockRejectedValue(
      new ApiError("primary model is not selectable", 422),
    );
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: `Move ${REF_B.model_id} down` }),
    );
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    expect(
      await screen.findByText("primary model is not selectable"),
    ).toBeInTheDocument();
  });

  it("labels the armed clear as pending while the PUT is in flight", async () => {
    mockUpdateLlmSettings.mockImplementation(() => new Promise(() => {}));
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "Remove primary" }));
    await user.click(
      screen.getByRole("button", { name: `Remove ${REF_B.model_id}` }),
    );
    await user.click(
      screen.getByRole("button", { name: `Remove ${REF_C.model_id}` }),
    );
    await user.click(screen.getByRole("button", { name: /Clear routing chain/ }));
    await user.click(screen.getByRole("button", { name: "Confirm clear" }));

    expect(await screen.findByText("Clearing...")).toBeInTheDocument();
  });
});

// --- Governance rule-table mechanics ----------------------------------------
//
// Each guard below mirrors a server-side field validator on ModelIdPolicyRule,
// so a rule the client accepts is one the API would accept. The reorder and
// remove verbs are what make first-match ordering editable at all.

describe("LLMControl governance rule edits", () => {
  async function openGovernance(user: ReturnType<typeof userEvent.setup>) {
    await user.click(
      await screen.findByRole("button", { name: "governance" }),
    );
    await screen.findByLabelText("Default action");
  }

  it("rejects a geography outside [a-z0-9-]+", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.type(screen.getByLabelText("Model ID pattern"), "amazon.*");
    await user.type(screen.getByLabelText("Rule geography"), "US East");
    await user.click(screen.getByRole("button", { name: /Add rule/ }));

    expect(
      await screen.findByText(/geography must match/),
    ).toBeInTheDocument();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  it("rejects a region that is not an AWS region", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.type(screen.getByLabelText("Model ID pattern"), "amazon.*");
    await user.type(screen.getByLabelText("Rule region"), "useast1");
    await user.click(screen.getByRole("button", { name: /Add rule/ }));

    expect(
      await screen.findByText(/region must be an AWS region/),
    ).toBeInTheDocument();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  // Opening governance mounts all 200 rule rows (~560ms of this test's ~1.4s
  // on one core in jsdom), and the test needs them all on screen to check that
  // the 201st is refused. Under the full suite's parallel workers and coverage
  // on a loaded CI runner that took it past jest's 5s default (upstream and
  // fork pipelines, 2026-10-20), so it gets its own budget rather than a
  // smaller fixture that would stop testing the ceiling.
  it("refuses a rule beyond the 200-rule ceiling", async () => {
    const rules = Array.from({ length: 200 }, (_, i) => ({
      ...RULE_1,
      model_id_pattern: `pattern-${i}.*`,
    }));
    mockGetLlmSettings.mockResolvedValue({
      ...SETTINGS,
      model_policy: { default_action: "deny", rules },
    });
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.type(screen.getByLabelText("Model ID pattern"), "amazon.*");
    await user.click(screen.getByRole("button", { name: /Add rule/ }));

    expect(
      await screen.findByText(/at most 200 rules/),
    ).toBeInTheDocument();
  }, 20_000);

  it("reordering rules changes first-match order in the saved policy", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    // RULE_2 is the catch-all deny; promoting it ahead of RULE_1 shadows the
    // anthropic allow, which is exactly what first-match ordering decides.
    await user.click(screen.getByRole("button", { name: "Move rule 1 down" }));
    await user.click(screen.getByRole("button", { name: "Save governance" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0].model_policy.rules).toEqual([
      RULE_2,
      RULE_1,
    ]);
  });

  it("the rule list's end positions offer no reorder", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    // The first rule cannot rise and the last cannot fall.
    expect(screen.getByRole("button", { name: "Move rule 1 up" })).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Move rule 2 down" }),
    ).toBeDisabled();
  });

  it("removing a rule saves the remaining rules in order", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.click(screen.getByRole("button", { name: "Remove rule 1" }));
    await user.click(screen.getByRole("button", { name: "Save governance" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0].model_policy).toEqual({
      default_action: "deny",
      rules: [RULE_2],
    });
  });

  it("discarding governance edits restores the removed rule", async () => {
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.click(screen.getByRole("button", { name: "Remove rule 1" }));
    expect(
      screen.queryByRole("button", { name: "Move rule 2 down" }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Discard edits" }));

    expect(
      screen.getByRole("button", { name: "Move rule 2 down" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Save governance" }),
    ).toBeDisabled();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  it("an empty rule list says the default action decides everything", async () => {
    mockGetLlmSettings.mockResolvedValue({
      ...SETTINGS,
      model_policy: { default_action: "allow", rules: [] },
    });
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    expect(
      await screen.findByText(/every model gets the default action/),
    ).toBeInTheDocument();
  });

  it("labels a narrowed rule with its selector dimensions", async () => {
    mockGetLlmSettings.mockResolvedValue({
      ...SETTINGS,
      model_policy: {
        default_action: "deny",
        rules: [
          {
            ...RULE_1,
            provider: "bedrock_runtime",
            region: "us-east-1",
          },
        ],
      },
    });
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    expect(
      await screen.findByText("anthropic.* [bedrock_runtime, us-east-1]"),
    ).toBeInTheDocument();
  });

  it("reloading the other admin's governance drops the draft", async () => {
    mockUpdateLlmSettings.mockRejectedValue(
      new ApiError(STALE_REVISION, 409),
    );
    mockGetLlmSettings.mockResolvedValueOnce(SETTINGS).mockResolvedValue({
      ...SETTINGS,
      revision: 4,
      model_policy: { default_action: "allow", rules: [RULE_1] },
    });
    const user = userEvent.setup();
    renderControl();
    await openGovernance(user);

    await user.click(screen.getByRole("button", { name: "Remove rule 1" }));
    await user.click(screen.getByRole("button", { name: "Save governance" }));
    await screen.findByText(/Another admin changed the policy first/);
    expect(
      screen.getByText(/the model governance policy changed/),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Reload their version" }),
    );

    await waitFor(() =>
      expect(
        screen.queryByText(/Another admin changed the policy first/),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole("button", { name: "Discard edits" }),
    ).not.toBeInTheDocument();
  });
});

// --- Discovery table sorting and filtering ----------------------------------

describe("LLMControl discovery table (columns)", () => {
  async function openDiscovery(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: "discovery" }));
  }

  it("sorts by each column, and switching column resets to ascending", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);
    await screen.findByText("Claude Sonnet");

    const following = Node.DOCUMENT_POSITION_FOLLOWING;
    const precedes = (first: string, second: string) =>
      Boolean(
        screen
          .getByText(first)
          .compareDocumentPosition(screen.getByText(second)) & following,
      );

    // Flip Model to descending, then switch column — the new column starts
    // ascending rather than inheriting the previous direction.
    await user.click(screen.getByRole("button", { name: "Sort by Model" }));
    expect(precedes("Claude Sonnet", "Claude Haiku")).toBe(true);

    // Every model shares one router, so router asc falls back to stable order.
    await user.click(screen.getByRole("button", { name: "Sort by Router" }));
    expect(precedes("Claude Sonnet", "Claude Haiku")).toBe(true);

    await user.click(screen.getByRole("button", { name: "Sort by Availability" }));
    expect(screen.getByText("Claude Sonnet")).toBeInTheDocument();

    // Status sorts selectable first; with the full catalog the unauthorized
    // legacy model lands last.
    await user.selectOptions(screen.getByLabelText("Filter by selectable"), "all");
    await user.click(screen.getByRole("button", { name: "Sort by Status" }));
    await screen.findByText("Legacy Model");
    expect(precedes("Claude Sonnet", "Legacy Model")).toBe(true);
  });

  it("says so when the filters exclude every model", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);
    await screen.findByText("Claude Sonnet");

    // No model is both unauthorized and selectable — the filters compose.
    await user.selectOptions(
      screen.getByLabelText("Filter by availability"),
      "unauthorized",
    );
    await user.selectOptions(
      screen.getByLabelText("Filter by selectable"),
      "selectable",
    );

    expect(
      await screen.findByText(/No models match the current filters/),
    ).toBeInTheDocument();
  });

  it("filters the table by router", async () => {
    const user = userEvent.setup();
    renderControl();
    await openDiscovery(user);
    await screen.findByText("Claude Sonnet");

    await user.selectOptions(
      screen.getByLabelText("Filter by router"),
      "bedrock_runtime",
    );

    expect(screen.getByText("Claude Sonnet")).toBeInTheDocument();
  });
});

// --- Probe verdict rendering ------------------------------------------------

describe("LLMControl probe verdicts", () => {
  async function openDiscoveryWithUnverified(
    user: ReturnType<typeof userEvent.setup>,
  ) {
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(selectable ? SELECTABLE : [...FULL, UNVERIFIED]),
    );
    renderControl();
    await user.click(await screen.findByRole("button", { name: "discovery" }));
    await screen.findByText("Claude Unverified");
  }

  it("shows a provider error verbatim when tool use was not the problem", async () => {
    mockTestLlmModel.mockResolvedValue({
      ref: UNVERIFIED.ref,
      success: false,
      latency_ms: 90,
      error: "AccessDeniedException",
      tool_use_unsupported: false,
    });
    const user = userEvent.setup();
    await openDiscoveryWithUnverified(user);

    await user.click(
      screen.getByRole("button", {
        name: "Verify tool use for Claude Unverified",
      }),
    );

    expect(await screen.findByText("AccessDeniedException")).toBeInTheDocument();
  });

  it("falls back to a generic label when a failed verdict carries no error", async () => {
    mockTestLlmModel.mockResolvedValue({
      ref: UNVERIFIED.ref,
      success: false,
      latency_ms: 90,
      error: null,
      tool_use_unsupported: false,
    });
    const user = userEvent.setup();
    await openDiscoveryWithUnverified(user);

    await user.click(
      screen.getByRole("button", {
        name: "Verify tool use for Claude Unverified",
      }),
    );

    expect(await screen.findByText("probe failed")).toBeInTheDocument();
  });

  it("asks for a re-probe when a passing verdict's mark was not persisted", async () => {
    // The probe passed but a discovery refresh held the catalog lock, so the
    // server wrote no mark: the model stays unselectable and no refresh will
    // promote it. The pass must not read as done.
    mockTestLlmModel.mockResolvedValue({
      ref: UNVERIFIED.ref,
      success: true,
      latency_ms: 90,
      error: null,
      tool_use_unsupported: false,
      verification_persisted: false,
    });
    const user = userEvent.setup();
    await openDiscoveryWithUnverified(user);

    await user.click(
      screen.getByRole("button", {
        name: "Verify tool use for Claude Unverified",
      }),
    );

    expect(await screen.findByText("not saved, re-probe")).toBeInTheDocument();
  });

  it("distinguishes a transport failure from a failed verdict", async () => {
    mockTestLlmModel.mockRejectedValue(new ApiError("gateway timeout", 504));
    const user = userEvent.setup();
    await openDiscoveryWithUnverified(user);

    await user.click(
      screen.getByRole("button", {
        name: "Verify tool use for Claude Unverified",
      }),
    );

    expect(await screen.findByText("test failed")).toBeInTheDocument();
  });

  it("marks the probe pending while it runs", async () => {
    mockTestLlmModel.mockImplementation(() => new Promise(() => {}));
    const user = userEvent.setup();
    await openDiscoveryWithUnverified(user);

    await user.click(
      screen.getByRole("button", {
        name: "Verify tool use for Claude Unverified",
      }),
    );

    expect(await screen.findByText("Testing...")).toBeInTheDocument();
  });
});

// --- Load failures ----------------------------------------------------------

describe("LLMControl load failures", () => {
  it("surfaces a settings read failure instead of an empty editor", async () => {
    mockGetLlmSettings.mockRejectedValue(
      new ApiError("settings unavailable", 503),
    );
    renderControl();

    expect(
      await screen.findByText("settings unavailable"),
    ).toBeInTheDocument();
  });

  it("surfaces a discovery read failure on the discovery facet", async () => {
    mockListLlmModels.mockRejectedValue(new ApiError("catalog unavailable", 503));
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "discovery" }));

    expect(
      await screen.findByText("catalog unavailable"),
    ).toBeInTheDocument();
  });

  it("surfaces a history read failure on the history facet", async () => {
    mockListLlmSettingsHistory.mockRejectedValue(
      new ApiError("history unavailable", 503),
    );
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "history" }));

    expect(
      await screen.findByText("history unavailable"),
    ).toBeInTheDocument();
  });
});

// --- Viewport adapter -------------------------------------------------------

describe("LLMControlViewport", () => {
  it("renders the control, taking no viewport state", async () => {
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false, gcTime: 0 },
        mutations: { retry: false },
      },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <LLMControlViewport {...({} as never)} />
      </QueryClientProvider>,
    );

    expect(
      await screen.findByRole("button", { name: "routing" }),
    ).toBeInTheDocument();
  });
});

// --- Degenerate policy states -----------------------------------------------
//
// A history entry and a conflict comparison both have to read a policy that is
// empty rather than absent: a cleared chain, no governance rules at all, and a
// timestamp the browser cannot parse.

describe("LLMControl degenerate states", () => {
  it("renders a history entry that cleared the chain and carried no governance", async () => {
    mockListLlmSettingsHistory.mockResolvedValue({
      items: [
        {
          id: 9,
          revision: 7,
          primary: null,
          fallbacks: null,
          model_policy: null,
          action: "clear",
          changed_at: "not-a-timestamp",
          changed_by: "duncan",
        },
      ],
      next_cursor: null,
      has_more: false,
    });
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "history" }));
    await user.click(await screen.findByText("rev 7"));

    expect(screen.getByText("(cleared)")).toBeInTheDocument();
    expect(screen.getByText("0 rule(s), default deny")).toBeInTheDocument();
    // An unparseable timestamp is shown as given rather than as "Invalid Date".
    expect(screen.getAllByText("not-a-timestamp").length).toBeGreaterThan(0);
  });

  it("compares a chain against a cleared one with no governance on either side", async () => {
    // No governance policy and no attribution on either revision: the banner
    // has to read an absent policy as empty rather than as a change.
    const bare = {
      primary: REF_A,
      fallbacks: [],
      model_policy: null,
      revision: 3,
      updated_at: null,
      updated_by: null,
    };
    mockUpdateLlmSettings.mockRejectedValue(
      new ApiError(STALE_REVISION, 409),
    );
    mockGetLlmSettings
      .mockResolvedValueOnce(bare)
      .mockResolvedValue({ ...bare, primary: null, revision: 4 });
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "Remove primary" }));
    await user.click(
      screen.getByRole("button", { name: "Clear routing chain" }),
    );
    await user.click(screen.getByRole("button", { name: "Confirm clear" }));

    await screen.findByText(/Another admin changed the policy first/);
    // The other admin cleared the primary — that is a chain change. Governance
    // is absent on both sides, so it is not named, and with no updated_by /
    // updated_at there are no attribution lines.
    expect(
      screen.getByText(/the primary\/fallback chain changed/),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/the model governance policy changed/),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/updated by/)).not.toBeInTheDocument();
    expect(screen.queryByText(/^at /)).not.toBeInTheDocument();
  });

  it("styles an availability value it does not recognise", async () => {
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(
        selectable
          ? SELECTABLE
          : [...FULL, { ...MODEL_X, availability: "quota_exceeded" }],
      ),
    );
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "discovery" }));
    await user.selectOptions(
      await screen.findByLabelText("Filter by selectable"),
      "all",
    );

    // The badge, not the filter option that shares the text.
    expect(
      await screen.findByText("quota_exceeded", { selector: "span" }),
    ).toBeInTheDocument();
  });
});

// --- Governance save over a cleared chain ------------------------------------

describe("LLMControl governance over a cleared chain", () => {
  it("carries confirm_clear on a governance-only save when there is no primary", async () => {
    // The server's validator fires on ANY PUT with a null primary, so a
    // governance edit has to opt in even though it never touched the chain.
    mockGetLlmSettings.mockResolvedValue({
      ...SETTINGS,
      primary: null,
      fallbacks: [],
    });
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "governance" }));
    await user.selectOptions(
      await screen.findByLabelText("Default action"),
      "allow",
    );
    await user.click(screen.getByRole("button", { name: "Save governance" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0]).toEqual({
      expected_revision: 3,
      primary: null,
      fallbacks: [],
      model_policy: { default_action: "allow", rules: [RULE_1, RULE_2] },
      confirm_clear: true,
    });
  });

  it("surfaces a settings read failure on the governance facet too", async () => {
    mockGetLlmSettings.mockRejectedValue(
      new ApiError("settings unavailable", 503),
    );
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "governance" }));

    expect(
      await screen.findByText("settings unavailable"),
    ).toBeInTheDocument();
  });
});

// --- Naming the primary -----------------------------------------------------
//
// The chain is one ranked list, so choosing a primary has to work from either
// surface: a model already in the chain moves up to primary rather than being
// duplicated, and a model from the picker can go straight in at the top. In
// both cases the outgoing primary becomes the first fallback, so naming a new
// primary never silently drops the old one out of the chain.

describe("LLMControl setting the primary", () => {
  const REF_D = { ...REF_A, model_id: "amazon.nova-pro" };
  const MODEL_D = discovered(REF_D, "Nova Pro");

  beforeEach(() => {
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(
        selectable ? [...SELECTABLE, MODEL_D] : [...FULL, MODEL_D],
      ),
    );
  });

  it("promotes a fallback and demotes the old primary to first fallback", async () => {
    const user = userEvent.setup();
    renderControl();

    // Fallbacks are [B, C]; promote C from the second slot.
    await user.click(
      await screen.findByRole("button", {
        name: `Set ${REF_C.model_id} as primary`,
      }),
    );
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0]).toEqual({
      expected_revision: 3,
      primary: REF_C,
      // A moves down to the head; C is gone from the fallbacks, not duplicated.
      fallbacks: [REF_A, REF_B],
    });
  });

  it("names a picker model as primary without dropping the old one", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "Set Nova Pro as primary" }),
    );
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0]).toEqual({
      expected_revision: 3,
      primary: REF_D,
      fallbacks: [REF_A, REF_B, REF_C],
    });
  });

  it("promoting from the picker moves a model already in the chain", async () => {
    const user = userEvent.setup();
    renderControl();

    // Claude Haiku is fallback 1 — the picker's promote must move it, not
    // duplicate it onto the composite key the server rejects.
    await user.click(
      await screen.findByRole("button", { name: "Set Claude Haiku as primary" }),
    );
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0]).toEqual({
      expected_revision: 3,
      primary: REF_B,
      fallbacks: [REF_A, REF_C],
    });
  });

  it("naming the current primary again is a no-op", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "Set Claude Sonnet as primary" }),
    );

    // Nothing changed, so there is no draft to save or discard.
    expect(screen.getByRole("button", { name: "Save routing" })).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "Discard edits" }),
    ).not.toBeInTheDocument();
  });

  it("fills an empty primary slot without disturbing the fallbacks", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(await screen.findByRole("button", { name: "Remove primary" }));
    // The orphaned-fallbacks warning names this exact remedy.
    expect(
      screen.getByText(/Fallbacks require a primary model/),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Set Nova Pro as primary" }),
    );
    await user.click(screen.getByRole("button", { name: "Save routing" }));

    await waitFor(() => expect(mockUpdateLlmSettings).toHaveBeenCalled());
    expect(mockUpdateLlmSettings.mock.calls[0][0]).toEqual({
      expected_revision: 3,
      primary: REF_D,
      fallbacks: [REF_B, REF_C],
    });
  });

  it("clears a duplicate-add error once a primary is named", async () => {
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", { name: "Add Claude Haiku" }),
    );
    expect(
      await screen.findByText(/already in the routing chain/),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Set Nova Pro as primary" }),
    );

    expect(
      screen.queryByText(/already in the routing chain/),
    ).not.toBeInTheDocument();
  });
});

// --- Governance and routing agree -------------------------------------------
//
// Governance decides whether the platform MAY route to a model; `selectable`
// decides whether it CAN. Both verdicts ship on every discovered model, so the
// routing editor must not offer a model the policy denies — a chain built from
// one saves cleanly and then fails at submission, where filter_allowed_refs
// drops it and the execution 503s.
//
// `policy_match` is the deciding rule's positional selector, so the operator
// reads the rule described (`* [global]`), not the joined tuple
// (`*||global||`), and reads the SAME description wherever the model appears.

describe("LLMControl governance and routing agreement", () => {
  const REF_OPENAI = {
    ...REF_A,
    model_id: "openai.gpt-oss-120b",
    routing_scope: "global",
  };
  // The rule that does the denying, present in the loaded policy so the picker
  // can name it. Its selector is what the server sends as `policy_match`.
  const RULE_DENY_GLOBAL = {
    ...RULE_1,
    model_id_pattern: "*",
    action: "deny",
    routing_scope: "global",
  };
  const GOV_SETTINGS = {
    ...SETTINGS,
    model_policy: {
      default_action: "deny",
      rules: [RULE_1, RULE_DENY_GLOBAL],
    },
  };
  const DENY_SELECTOR = ruleSelector(RULE_DENY_GLOBAL as ModelIdPolicyRule);
  const DENY_LABEL = "denied by * [global]";
  const DENIED = {
    ...discovered(REF_OPENAI, "GPT OSS 120B"),
    policy_action: "deny",
    policy_match: DENY_SELECTOR,
  };

  beforeEach(() => {
    mockGetLlmSettings.mockResolvedValue(GOV_SETTINGS);
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(selectable ? [...SELECTABLE, DENIED] : [...FULL, DENIED]),
    );
  });

  it("names the rule that denied a model and withholds both pick actions", async () => {
    renderControl();

    expect(await screen.findByText(DENY_LABEL)).toBeInTheDocument();
    // The positional selector never reaches the operator.
    expect(screen.queryByText(`denied by ${DENY_SELECTOR}`)).toBeNull();
    expect(
      screen.getByRole("button", { name: "Add GPT OSS 120B" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Set GPT OSS 120B as primary" }),
    ).toBeDisabled();
  });

  it("falls back to the raw selector when no loaded rule matches it", async () => {
    // The policy moved after the catalog was annotated: naming a rule that is
    // no longer there would be a lie, so the selector shows through.
    mockGetLlmSettings.mockResolvedValue({
      ...GOV_SETTINGS,
      model_policy: { default_action: "deny", rules: [RULE_1] },
    });
    renderControl();

    expect(
      await screen.findByText(`denied by ${DENY_SELECTOR}`),
    ).toBeInTheDocument();
  });

  it("says so when the governance default did the denying", async () => {
    mockListLlmModels.mockImplementation((selectable: boolean) =>
      Promise.resolve(
        selectable
          ? [...SELECTABLE, { ...DENIED, policy_match: null }]
          : [...FULL, { ...DENIED, policy_match: null }],
      ),
    );
    renderControl();

    // No rule decided it, so there is no selector to name.
    expect(
      await screen.findByText("denied by policy default"),
    ).toBeInTheDocument();
  });

  it("leaves an allowed model fully pickable", async () => {
    renderControl();

    await screen.findByText(DENY_LABEL);
    expect(
      screen.getByRole("button", { name: "Add Claude Haiku" }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "Set Claude Sonnet as primary" }),
    ).toBeEnabled();
  });

  it("marks a chain member a later deny rule invalidated", async () => {
    // Adding a rule does not rewrite the chain, so a stored primary can be
    // denied. The contradiction has to be visible here, not at execution.
    mockGetLlmSettings.mockResolvedValue({
      ...GOV_SETTINGS,
      primary: REF_OPENAI,
      fallbacks: [REF_B],
    });
    renderControl();

    // Once on the chain row, once on the picker row — the same reason, so the
    // operator is not told "denied by governance" in one place and given the
    // deciding rule in the other.
    await waitFor(() =>
      expect(screen.getAllByText(DENY_LABEL)).toHaveLength(2),
    );
  });

  it("refuses to promote a denied fallback and says why", async () => {
    mockGetLlmSettings.mockResolvedValue({
      ...GOV_SETTINGS,
      primary: REF_A,
      fallbacks: [REF_OPENAI],
    });
    const user = userEvent.setup();
    renderControl();

    await user.click(
      await screen.findByRole("button", {
        name: `Set ${REF_OPENAI.model_id} as primary`,
      }),
    );

    expect(
      await screen.findByText(/denied by the governance policy/),
    ).toBeInTheDocument();
    // The draft never formed, so there is nothing to save.
    expect(screen.getByRole("button", { name: "Save routing" })).toBeDisabled();
    expect(mockUpdateLlmSettings).not.toHaveBeenCalled();
  });

  it("leaves an allowed chain member unmarked", async () => {
    renderControl();

    // Only the picker row is marked; no chain row (primary REF_A, fallbacks
    // REF_B/REF_C) picks up a denial.
    expect(await screen.findByText(DENY_LABEL)).toBeInTheDocument();
    expect(screen.getAllByText(DENY_LABEL)).toHaveLength(1);
  });
});
