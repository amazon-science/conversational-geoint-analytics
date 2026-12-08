"use client";

import { useMemo, useState } from "react";
import {
    AlertTriangle,
    ArrowDown,
    ArrowUp,
    Check,
    ChevronDown,
    ChevronRight,
    Brain,
    Loader2,
    Plus,
    RefreshCw,
    Star,
    Trash2,
} from "lucide-react";
import {
    LLMProvider,
    ModelAvailability,
    ModelPolicyAction,
    ModelRoutingScope,
    modelRefKey,
    ruleMatchesRef,
    ruleSelector,
} from "@fangorn/core";
import type {
    DiscoveredModel,
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
    ModelDiscoveryRegionScope,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelRef,
    OpenAIGatewayConfig,
} from "@fangorn/core";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { cn } from "@/lib/utils";
import { isRevisionConflict } from "@/lib/react-query";
import { usePermissions } from "@/hooks/use-permissions";
import {
    DISCOVERY_POLL_TIMEOUT_MS,
    useDiscoveryPolling,
    useLlmModels,
    useLlmSettings,
    useLlmSettingsHistory,
    useTestLlmModel,
    useTriggerModelDiscovery,
    useUpdateLlmSettings,
} from "@/hooks/use-llm-admin";

/**
 * LLM Control — the platform's one routing policy, as a viewport.
 *
 * Facets are computed as data from capability predicates, the same shape as
 * the MCP explorer's facet list. Today every facet hangs off the one
 * `platform:admin` predicate (this viewport only mounts in the platform-scoped
 * /admin registry), which is degenerate on purpose: a narrower capability can
 * split the list later without touching a call site, and nothing below ever
 * asks who the caller is.
 *
 * Independence contract between the two editors: the routing facet's PUT never
 * carries `model_policy` (the request's one retain-on-omit field), and the
 * governance facet's PUT echoes the chain verbatim from the freshest settings
 * read — `primary`/`fallbacks` are full replacements, so omitting them would
 * clear the chain. `expected_revision` guards the race either way.
 */

type Facet = "routing" | "governance" | "gateway" | "discovery" | "history";

const AVAILABILITY_STYLES: Record<string, string> = {
    available: "bg-success/15 text-success-text",
    unavailable: "bg-destructive/15 text-destructive-text",
    unauthorized: "bg-warning/15 text-warning-text",
    unsupported: "bg-muted text-muted-foreground",
    stale: "bg-warning/15 text-warning-text",
    legacy: "bg-muted text-muted-foreground",
};

function AvailabilityPill({ value }: { value: string }) {
    return (
        <span
            className={cn(
                "inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-medium",
                AVAILABILITY_STYLES[value] ?? AVAILABILITY_STYLES.unsupported,
            )}
        >
            {value}
        </span>
    );
}

function ErrorNote({ error }: { error: unknown }) {
    if (!error) return null;
    return (
        <p className="text-[11px] text-destructive-text px-1 py-0.5">
            {(error as Error).message}
        </p>
    );
}

function Row({
    label,
    value,
    mono,
}: {
    label: string;
    value: string;
    mono?: boolean;
}) {
    return (
        <div className="flex gap-2">
            <span className="w-[120px] shrink-0 text-content-tertiary">
                {label}
            </span>
            <span
                className={cn(
                    "flex-1 break-all text-content-secondary",
                    mono && "font-mono",
                )}
            >
                {value}
            </span>
        </div>
    );
}

function formatWhen(value: string | null | undefined): string {
    if (!value) return "never";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

function Spinner() {
    return (
        <div className="flex h-16 items-center justify-center">
            <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
        </div>
    );
}

/** A model's chain identity, printable: region-qualified model id. */
function refLabel(ref: ModelRef): string {
    return `${ref.model_id} (${ref.region})`;
}

function sameChain(
    a: { primary?: ModelRef | null; fallbacks?: ModelRef[] },
    b: { primary?: ModelRef | null; fallbacks?: ModelRef[] },
): boolean {
    const keyOf = (r: ModelRef | null | undefined) =>
        r ? modelRefKey(r) : null;
    if (keyOf(a.primary) !== keyOf(b.primary)) return false;
    const af = (a.fallbacks ?? []).map(modelRefKey);
    const bf = (b.fallbacks ?? []).map(modelRefKey);
    return af.length === bf.length && af.every((k, i) => k === bf[i]);
}

/** A rule's full identity: what it matches (the selector) plus what it does. */
function ruleFingerprint(rule: ModelIdPolicyRule): string {
    return `${rule.action}|${ruleSelector(rule)}`;
}

function sameGovernance(
    a: Pick<LLMSettings, "model_policy">,
    b: Pick<LLMSettings, "model_policy">,
): boolean {
    if (
        (a.model_policy?.default_action ?? null) !==
        (b.model_policy?.default_action ?? null)
    ) {
        return false;
    }
    const ar = (a.model_policy?.rules ?? []).map(ruleFingerprint);
    const br = (b.model_policy?.rules ?? []).map(ruleFingerprint);
    return ar.length === br.length && ar.every((k, i) => k === br[i]);
}

/**
 * The 409 banner. Keeps the user's draft on screen, names what moved under
 * them, and offers exactly one action: adopt the server's version. A blind
 * force-save is deliberately not offered — that would be the clobber the
 * revision check exists to prevent.
 */
function ConflictBanner({
    lastSeen,
    current,
    onReload,
}: {
    lastSeen: LLMSettings | null;
    current: LLMSettings | undefined;
    onReload: () => void;
}) {
    return (
        <div className="rounded border border-warning/50 bg-warning/10 px-2 py-1.5 space-y-1 text-[10px]">
            <p className="flex items-center gap-1 font-medium text-warning-text">
                <AlertTriangle className="h-3 w-3" />
                Another admin changed the policy first — your edit was not
                applied.
            </p>
            {current && (
                <ul className="text-content-secondary space-y-0.5">
                    <li>
                        revision {lastSeen?.revision ?? "?"} →{" "}
                        {current.revision}
                    </li>
                    {current.updated_by && (
                        <li>updated by {current.updated_by}</li>
                    )}
                    {current.updated_at && (
                        <li>at {formatWhen(current.updated_at)}</li>
                    )}
                    {lastSeen && !sameChain(lastSeen, current) && (
                        <li>the primary/fallback chain changed</li>
                    )}
                    {lastSeen && !sameGovernance(lastSeen, current) && (
                        <li>the model governance policy changed</li>
                    )}
                </ul>
            )}
            <button
                onClick={onReload}
                className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary"
            >
                Reload their version
            </button>
        </div>
    );
}

// ---------------------------------------------------------------------------
// Routing facet
// ---------------------------------------------------------------------------

type ChainDraft = { primary: ModelRef | null; fallbacks: ModelRef[] };

/**
 * The governance denial mark, rendered identically on the picker row and on
 * the chain rows so a model that appears in both reads the same reason.
 *
 * `reason` is the deciding rule described readably; null means the policy's
 * default action did the denying, which names no rule.
 */
function DenialMark({ reason }: { reason: string | null }) {
    return (
        <span
            className="shrink-0 text-[9px] text-destructive-text"
            title={
                reason
                    ? `Denied by the governance rule ${reason}`
                    : "Denied by the governance default action"
            }
        >
            {`denied by ${reason ?? "policy default"}`}
        </span>
    );
}

function RoutingFacet({
    enabled,
    actionsReady,
}: {
    enabled: boolean;
    actionsReady: boolean;
}) {
    const settingsQuery = useLlmSettings(enabled);
    const modelsQuery = useLlmModels(true, enabled);
    const update = useUpdateLlmSettings();

    const settings = settingsQuery.data;
    // null draft = mirror the loaded settings; non-null = dirty local edits.
    const [draft, setDraft] = useState<ChainDraft | null>(null);
    // The settings snapshot the draft is based on — what the 409 banner diffs
    // the re-fetched policy against.
    const [lastSeen, setLastSeen] = useState<LLMSettings | null>(null);
    const [addError, setAddError] = useState<string | null>(null);
    const [confirmClear, setConfirmClear] = useState(false);

    if (settingsQuery.isLoading || modelsQuery.isLoading) return <Spinner />;
    if (settingsQuery.error) return <ErrorNote error={settingsQuery.error} />;
    if (!settings) return null;

    const chain: ChainDraft = draft ?? {
        primary: settings.primary ?? null,
        fallbacks: settings.fallbacks ?? [],
    };
    const dirty = draft !== null;
    const chainKeys = new Set(
        [...(chain.primary ? [chain.primary] : []), ...chain.fallbacks].map(
            modelRefKey,
        ),
    );
    // While a conflict is unresolved the banner's reload is the only offered
    // action: every save path is disabled, because the re-fetched revision
    // would let a second click PUT the stale draft over the other admin's
    // change.
    const conflict = isRevisionConflict(update.error);
    // Server contract: fallbacks require a primary. Block the save and say so
    // rather than letting the PUT 422.
    const orphanedFallbacks =
        chain.primary === null && chain.fallbacks.length > 0;
    const clearing = chain.primary === null && chain.fallbacks.length === 0;

    const candidates = modelsQuery.data ?? [];
    const rules = settings.model_policy?.rules ?? [];
    // `policy_match` is the deciding rule's positional selector — the server
    // joins ModelIdPolicyRule.selector on "|", so it reads as `*|||global|`.
    // Match it back to the loaded policy and describe that rule the way the
    // governance editor does. An unmatched selector (the policy moved since
    // this catalog was annotated) keeps the raw string rather than inventing a
    // description; null means no rule decided it at all.
    const denialReason = (model: DiscoveredModel): string | null => {
        if (!model.policy_match) return null;
        const rule = rules.find((r) => ruleSelector(r) === model.policy_match);
        return rule ? describeRule(rule) : model.policy_match;
    };
    // Governance can deny a model that is already in the chain — adding a rule
    // does not rewrite the chain. Mark those rows from the same verdict the
    // picker reads, so the contradiction is visible here rather than surfacing
    // as a 503 at execution. Carrying the reason (not just the key) is what
    // makes a chain row name the same rule the picker names. A chain member
    // absent from the snapshot carries no verdict, so it goes unmarked rather
    // than guessed at.
    const deniedKeys = new Map<string, string | null>(
        candidates
            .filter((m) => m.policy_action === ModelPolicyAction.DENY)
            .map((m) => [modelRefKey(m.ref), denialReason(m)]),
    );
    const deniedNote = (ref: ModelRef) => {
        const key = modelRefKey(ref);
        if (!deniedKeys.has(key)) return null;
        return <DenialMark reason={deniedKeys.get(key) ?? null} />;
    };

    // Every edit path goes through here: the first edit captures the settings
    // snapshot the draft is based on, which the 409 banner diffs against.
    const beginEdit = (next: ChainDraft) => {
        if (draft === null) setLastSeen(settings);
        setDraft(next);
    };

    const addToChain = (model: DiscoveredModel) => {
        if (chainKeys.has(modelRefKey(model.ref))) {
            setAddError(`${refLabel(model.ref)} is already in the routing chain`);
            return;
        }
        setAddError(null);
        setConfirmClear(false);
        beginEdit(
            chain.primary === null
                ? { primary: model.ref, fallbacks: chain.fallbacks }
                : {
                      primary: chain.primary,
                      fallbacks: [...chain.fallbacks, model.ref],
                  },
        );
    };

    // Name the primary directly, from a chain row or from the picker. The ref
    // is dropped from the fallbacks first, so promoting an existing member
    // moves it rather than duplicating it; the outgoing primary takes the head
    // of the fallbacks so nothing leaves the chain by accident.
    const setPrimary = (ref: ModelRef) => {
        const key = modelRefKey(ref);
        if (chain.primary && modelRefKey(chain.primary) === key) return;
        if (deniedKeys.has(key)) {
            setAddError(
                `${refLabel(ref)} is denied by the governance policy — allow it ` +
                    `there before routing to it`,
            );
            return;
        }
        setAddError(null);
        setConfirmClear(false);
        const remaining = chain.fallbacks.filter((f) => modelRefKey(f) !== key);
        beginEdit({
            primary: ref,
            fallbacks: chain.primary
                ? [chain.primary, ...remaining]
                : remaining,
        });
    };

    const moveFallback = (index: number, delta: -1 | 1) => {
        const next = [...chain.fallbacks];
        const target = index + delta;
        if (target < 0 || target >= next.length) return;
        [next[index], next[target]] = [next[target], next[index]];
        beginEdit({ primary: chain.primary, fallbacks: next });
    };

    const save = (request: LLMSettingsUpdateRequest) => {
        update.mutate(request, {
            onSuccess: (updated) => {
                setDraft(null);
                setLastSeen(updated);
                setConfirmClear(false);
            },
        });
    };

    return (
        <div className="px-2 py-2 space-y-2 text-[10px]">
            {conflict && (
                <ConflictBanner
                    lastSeen={lastSeen}
                    current={settings}
                    onReload={() => {
                        setDraft(null);
                        setLastSeen(settings);
                        setConfirmClear(false);
                        update.reset();
                    }}
                />
            )}

            <div className="space-y-1">
                <p className="font-medium text-content-secondary">
                    Routing chain — revision {settings.revision}
                </p>
                {chain.primary ? (
                    <div className="flex items-center gap-2 h-[26px] px-2 rounded bg-muted/40">
                        <span className="w-[60px] shrink-0 text-content-tertiary">
                            Primary
                        </span>
                        <span className="flex-1 truncate font-mono text-content-secondary">
                            {refLabel(chain.primary)}
                        </span>
                        {deniedNote(chain.primary)}
                        <button
                            aria-label="Remove primary"
                            onClick={() => {
                                setConfirmClear(false);
                                beginEdit({
                                    primary: null,
                                    fallbacks: chain.fallbacks,
                                });
                            }}
                            className="text-destructive-text hover:bg-destructive/10 rounded p-0.5"
                        >
                            <Trash2 className="h-3 w-3" />
                        </button>
                    </div>
                ) : (
                    <p className="px-2 text-content-tertiary">
                        No primary model — the routing chain is cleared.
                    </p>
                )}
                {chain.fallbacks.map((ref, index) => (
                    <div
                        key={modelRefKey(ref)}
                        className="flex items-center gap-2 h-[26px] px-2 rounded bg-muted/20"
                    >
                        <span className="w-[60px] shrink-0 text-content-tertiary">
                            Fallback {index + 1}
                        </span>
                        <span className="flex-1 truncate font-mono text-content-secondary">
                            {refLabel(ref)}
                        </span>
                        {deniedNote(ref)}
                        <button
                            aria-label={`Set ${ref.model_id} as primary`}
                            disabled={!actionsReady}
                            onClick={() => setPrimary(ref)}
                            className="text-content-tertiary hover:text-content-primary disabled:opacity-30 rounded p-0.5"
                        >
                            <Star className="h-3 w-3" />
                        </button>
                        <button
                            aria-label={`Move ${ref.model_id} up`}
                            disabled={index === 0}
                            onClick={() => moveFallback(index, -1)}
                            className="text-content-tertiary hover:text-content-primary disabled:opacity-30 rounded p-0.5"
                        >
                            <ArrowUp className="h-3 w-3" />
                        </button>
                        <button
                            aria-label={`Move ${ref.model_id} down`}
                            disabled={index === chain.fallbacks.length - 1}
                            onClick={() => moveFallback(index, 1)}
                            className="text-content-tertiary hover:text-content-primary disabled:opacity-30 rounded p-0.5"
                        >
                            <ArrowDown className="h-3 w-3" />
                        </button>
                        <button
                            aria-label={`Remove ${ref.model_id}`}
                            onClick={() =>
                                beginEdit({
                                    primary: chain.primary,
                                    fallbacks: chain.fallbacks.filter(
                                        (_, i) => i !== index,
                                    ),
                                })
                            }
                            className="text-destructive-text hover:bg-destructive/10 rounded p-0.5"
                        >
                            <Trash2 className="h-3 w-3" />
                        </button>
                    </div>
                ))}
                {addError && (
                    <p className="px-2 text-[10px] text-destructive-text">
                        {addError}
                    </p>
                )}
                {orphanedFallbacks && (
                    <p className="px-2 text-[10px] text-warning-text">
                        Fallbacks require a primary model — pick a primary or
                        remove the fallbacks before saving.
                    </p>
                )}
            </div>

            <div className="flex items-center gap-2">
                {clearing && dirty ? (
                    confirmClear ? (
                        <>
                            <button
                                disabled={
                                    !actionsReady || conflict || update.isPending
                                }
                                onClick={() =>
                                    save({
                                        expected_revision: settings.revision,
                                        primary: null,
                                        fallbacks: [],
                                        confirm_clear: true,
                                    })
                                }
                                className="text-[10px] px-2 py-0.5 rounded bg-destructive/15 text-destructive-text disabled:opacity-50"
                            >
                                {update.isPending
                                    ? "Clearing..."
                                    : "Confirm clear"}
                            </button>
                            <button
                                onClick={() => setConfirmClear(false)}
                                className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary"
                            >
                                Cancel
                            </button>
                        </>
                    ) : (
                        <button
                            disabled={!actionsReady || conflict}
                            onClick={() => setConfirmClear(true)}
                            className="text-[10px] px-2 py-0.5 rounded bg-muted text-destructive-text hover:bg-destructive/10 disabled:opacity-50"
                        >
                            Clear routing chain
                        </button>
                    )
                ) : (
                    <button
                        disabled={
                            !actionsReady ||
                            conflict ||
                            !dirty ||
                            orphanedFallbacks ||
                            update.isPending
                        }
                        onClick={() =>
                            // model_policy omitted entirely: retain-on-omit is
                            // what lets this editor never clobber governance.
                            save({
                                expected_revision: settings.revision,
                                primary: chain.primary,
                                fallbacks: chain.fallbacks,
                            })
                        }
                        className="text-[10px] px-2 py-0.5 rounded bg-primary/15 text-primary-text disabled:opacity-50"
                    >
                        {update.isPending ? "Saving..." : "Save routing"}
                    </button>
                )}
                {dirty && !conflict && !update.isPending && (
                    <button
                        onClick={() => {
                            setDraft(null);
                            setAddError(null);
                            setConfirmClear(false);
                        }}
                        className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary"
                    >
                        Discard edits
                    </button>
                )}
            </div>
            {!conflict && <ErrorNote error={update.error} />}

            <div className="space-y-0.5">
                <p className="font-medium text-content-secondary">
                    Selectable models
                </p>
                {candidates.length === 0 ? (
                    <p className="px-2 text-content-tertiary">
                        No selectable models — run discovery first.
                    </p>
                ) : (
                    candidates.map((model) => {
                        const denied =
                            model.policy_action === ModelPolicyAction.DENY;
                        return (
                            <div
                                key={modelRefKey(model.ref)}
                                className="flex items-center gap-2 h-[26px] px-2 hover:bg-muted/40 rounded"
                            >
                                <span className="flex-1 truncate text-content-secondary">
                                    {model.display_name}
                                </span>
                                <span className="font-mono text-content-tertiary truncate max-w-[220px]">
                                    {refLabel(model.ref)}
                                </span>
                                {denied && (
                                    <DenialMark
                                        reason={
                                            deniedKeys.get(
                                                modelRefKey(model.ref),
                                            ) ?? null
                                        }
                                    />
                                )}
                                <button
                                    aria-label={`Add ${model.display_name}`}
                                    disabled={!actionsReady || denied}
                                    onClick={() => addToChain(model)}
                                    className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
                                >
                                    <Plus className="h-3 w-3" />
                                    Add
                                </button>
                                <button
                                    aria-label={`Set ${model.display_name} as primary`}
                                    disabled={!actionsReady || denied}
                                    onClick={() => setPrimary(model.ref)}
                                    className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
                                >
                                    <Star className="h-3 w-3" />
                                    Primary
                                </button>
                            </div>
                        );
                    })
                )}
            </div>
        </div>
    );
}

// ---------------------------------------------------------------------------
// Governance facet
// ---------------------------------------------------------------------------

const PATTERN_CHARSET = /^[a-zA-Z0-9._:/?*-]+$/;
const GEOGRAPHY_RE = /^[a-z0-9-]+$/;
const REGION_RE = /^[a-z]{2}(?:-gov)?-[a-z0-9-]+-\d+$/;
const MAX_RULES = 200;

type PolicyDraft = {
    default_action: (typeof ModelPolicyAction)[keyof typeof ModelPolicyAction];
    rules: ModelIdPolicyRule[];
};

function describeRule(rule: ModelIdPolicyRule): string {
    const selectors = [
        rule.provider,
        rule.routing_scope,
        rule.geography,
        rule.region,
    ].filter(Boolean);
    return selectors.length > 0
        ? `${rule.model_id_pattern} [${selectors.join(", ")}]`
        : rule.model_id_pattern;
}

/** Distinct, sorted non-empty values — the seed for a suggestion datalist. */
function distinct(values: (string | null | undefined)[]): string[] {
    return [...new Set(values.filter((v): v is string => Boolean(v)))].sort();
}

function GovernanceFacet({
    enabled,
    actionsReady,
}: {
    enabled: boolean;
    actionsReady: boolean;
}) {
    const settingsQuery = useLlmSettings(enabled);
    // The FULL discovery snapshot (not just selectable) feeds the assistance:
    // suggestion datalists and match previews. Governance rules exist largely
    // to deny models, so previewing against selectable-only would hide exactly
    // the rows a deny rule is written for.
    const modelsQuery = useLlmModels(false, enabled);
    const update = useUpdateLlmSettings();
    const settings = settingsQuery.data;

    const [draft, setDraft] = useState<PolicyDraft | null>(null);
    const [lastSeen, setLastSeen] = useState<LLMSettings | null>(null);
    const [formError, setFormError] = useState<string | null>(null);
    const [saveError, setSaveError] = useState<string | null>(null);

    // New-rule form state.
    const [pattern, setPattern] = useState("");
    const [action, setAction] = useState<PolicyDraft["default_action"]>(
        ModelPolicyAction.ALLOW,
    );
    const [provider, setProvider] = useState("");
    const [routingScope, setRoutingScope] = useState("");
    const [geography, setGeography] = useState("");
    const [region, setRegion] = useState("");

    if (settingsQuery.isLoading) return <Spinner />;
    if (settingsQuery.error) return <ErrorNote error={settingsQuery.error} />;
    if (!settings) return null;

    const policy: PolicyDraft = draft ?? {
        default_action: settings.model_policy?.default_action ?? "deny",
        rules: settings.model_policy?.rules ?? [],
    };
    const dirty = draft !== null;
    // While a conflict is unresolved the banner's reload is the only offered
    // action: the save is disabled, because the re-fetched revision would let
    // a second click PUT the stale draft over the other admin's change.
    const conflict = isRevisionConflict(update.error);

    // Every edit path goes through here: the first edit captures the settings
    // snapshot the draft is based on, which the 409 banner diffs against.
    const beginEdit = (next: PolicyDraft) => {
        if (draft === null) setLastSeen(settings);
        setDraft(next);
    };

    // One builder feeds both the add path and the live match preview, so what
    // the preview evaluates is exactly the rule that would be added.
    const formRule = (): ModelIdPolicyRule => ({
        model_id_pattern: pattern,
        action,
        provider: (provider || null) as ModelIdPolicyRule["provider"],
        routing_scope: (routingScope ||
            null) as ModelIdPolicyRule["routing_scope"],
        geography: geography || null,
        region: region || null,
    });

    const catalog = modelsQuery.data ?? [];
    // Draft-rule preview: which discovered models the in-progress rule matches,
    // before ordering is applied (it would be appended last).
    const patternValid =
        pattern.length >= 1 &&
        pattern.length <= 512 &&
        PATTERN_CHARSET.test(pattern);
    const draftMatches =
        patternValid && catalog.length > 0
            ? catalog.filter((m) => ruleMatchesRef(formRule(), m.ref))
            : [];
    // First-match attribution, mirroring evaluate_model_access: each model is
    // decided by the FIRST rule that matches it, or by the default action. A
    // per-rule "would match" count would over-report rules shadowed by earlier
    // ones.
    const decidedBy = policy.rules.map(() => 0);
    let decidedByDefault = 0;
    for (const model of catalog) {
        const index = policy.rules.findIndex((rule) =>
            ruleMatchesRef(rule, model.ref),
        );
        if (index === -1) decidedByDefault += 1;
        else decidedBy[index] += 1;
    }

    const addRule = () => {
        if (!patternValid) {
            setFormError(
                "model_id_pattern supports AWS model-ID characters plus * and ? (1-512 chars)",
            );
            return;
        }
        if (geography && !GEOGRAPHY_RE.test(geography)) {
            setFormError("geography must match [a-z0-9-]+");
            return;
        }
        if (region && !REGION_RE.test(region)) {
            setFormError("region must be an AWS region, e.g. us-east-1");
            return;
        }
        if (policy.rules.length >= MAX_RULES) {
            setFormError(`Governance supports at most ${MAX_RULES} rules`);
            return;
        }
        setFormError(null);
        setSaveError(null);
        beginEdit({
            default_action: policy.default_action,
            rules: [...policy.rules, formRule()],
        });
        setPattern("");
        setGeography("");
        setRegion("");
    };

    const moveRule = (index: number, delta: -1 | 1) => {
        const next = [...policy.rules];
        const target = index + delta;
        if (target < 0 || target >= next.length) return;
        [next[index], next[target]] = [next[target], next[index]];
        beginEdit({ default_action: policy.default_action, rules: next });
    };

    const saveGovernance = () => {
        // Mirrors ModelGovernancePolicy's unique-selector validator: two rules
        // with an identical selector tuple are ambiguous under first-match.
        const selectors = policy.rules.map(ruleSelector);
        if (new Set(selectors).size !== selectors.length) {
            setSaveError(
                "Governance rules contain a duplicate selector — remove or narrow one of the identical rules.",
            );
            return;
        }
        setSaveError(null);
        // The chain is echoed verbatim from the last-read settings because
        // primary/fallbacks are full replacements. A cleared chain still
        // requires confirm_clear on ANY PUT — the validator fires whenever
        // primary is null, governance-only saves included.
        const request: LLMSettingsUpdateRequest = {
            expected_revision: settings.revision,
            primary: settings.primary ?? null,
            fallbacks: settings.fallbacks ?? [],
            model_policy: policy as ModelGovernancePolicy,
            ...(settings.primary == null ? { confirm_clear: true } : {}),
        };
        update.mutate(request, {
            onSuccess: (updated) => {
                setDraft(null);
                setLastSeen(updated);
            },
        });
    };

    return (
        <div className="px-2 py-2 space-y-2 text-[10px]">
            {conflict && (
                <ConflictBanner
                    lastSeen={lastSeen}
                    current={settings}
                    onReload={() => {
                        setDraft(null);
                        setLastSeen(settings);
                        update.reset();
                    }}
                />
            )}

            <div className="flex items-center gap-2">
                <label
                    htmlFor="llm-default-action"
                    className="text-content-tertiary"
                >
                    Default action
                </label>
                <select
                    id="llm-default-action"
                    value={policy.default_action}
                    onChange={(e) =>
                        beginEdit({
                            default_action: e.target
                                .value as PolicyDraft["default_action"],
                            rules: policy.rules,
                        })
                    }
                    className="text-[10px] bg-muted rounded px-1 py-0.5"
                >
                    <option value={ModelPolicyAction.ALLOW}>allow</option>
                    <option value={ModelPolicyAction.DENY}>deny</option>
                </select>
                <span className="text-content-tertiary">
                    applies when no rule matches (first match wins)
                    {catalog.length > 0 &&
                        ` — currently decides ${decidedByDefault} of ${catalog.length} discovered models`}
                </span>
            </div>

            <div className="space-y-0.5">
                {policy.rules.length === 0 ? (
                    <p className="px-2 text-content-tertiary">
                        No rules — every model gets the default action.
                    </p>
                ) : (
                    policy.rules.map((rule, index) => (
                        <div
                            // Index-qualified: a draft can transiently hold a
                            // duplicate selector (the save-time validation is
                            // what rejects it), so the selector alone is not a
                            // unique key.
                            key={`${index}:${ruleSelector(rule)}`}
                            className="flex items-center gap-2 h-[26px] px-2 rounded bg-muted/20"
                        >
                            <span className="w-[30px] shrink-0 text-content-tertiary tabular-nums">
                                {index + 1}.
                            </span>
                            <span
                                className={cn(
                                    "w-[40px] shrink-0 font-medium",
                                    rule.action === "allow"
                                        ? "text-success-text"
                                        : "text-destructive-text",
                                )}
                            >
                                {rule.action}
                            </span>
                            <span className="flex-1 truncate font-mono text-content-secondary">
                                {describeRule(rule)}
                            </span>
                            {catalog.length > 0 && (
                                <span
                                    className={cn(
                                        "shrink-0 tabular-nums",
                                        decidedBy[index] === 0
                                            ? "text-warning-text"
                                            : "text-content-tertiary",
                                    )}
                                    title={
                                        decidedBy[index] === 0
                                            ? "No discovered model is decided by this rule — it is either shadowed by an earlier rule or matches nothing."
                                            : `First-match decision for ${decidedBy[index]} discovered model(s)`
                                    }
                                >
                                    decides {decidedBy[index]}
                                </span>
                            )}
                            <button
                                aria-label={`Move rule ${index + 1} up`}
                                disabled={index === 0}
                                onClick={() => moveRule(index, -1)}
                                className="text-content-tertiary hover:text-content-primary disabled:opacity-30 rounded p-0.5"
                            >
                                <ArrowUp className="h-3 w-3" />
                            </button>
                            <button
                                aria-label={`Move rule ${index + 1} down`}
                                disabled={index === policy.rules.length - 1}
                                onClick={() => moveRule(index, 1)}
                                className="text-content-tertiary hover:text-content-primary disabled:opacity-30 rounded p-0.5"
                            >
                                <ArrowDown className="h-3 w-3" />
                            </button>
                            <button
                                aria-label={`Remove rule ${index + 1}`}
                                onClick={() =>
                                    beginEdit({
                                        default_action: policy.default_action,
                                        rules: policy.rules.filter(
                                            (_, i) => i !== index,
                                        ),
                                    })
                                }
                                className="text-destructive-text hover:bg-destructive/10 rounded p-0.5"
                            >
                                <Trash2 className="h-3 w-3" />
                            </button>
                        </div>
                    ))
                )}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
                <input
                    aria-label="Model ID pattern"
                    placeholder="model-id pattern (* and ?)"
                    value={pattern}
                    onChange={(e) => setPattern(e.target.value)}
                    list="llm-rule-model-id-options"
                    className="text-[10px] bg-muted rounded px-1.5 py-0.5 w-[180px] font-mono"
                />
                <datalist id="llm-rule-model-id-options">
                    {distinct(catalog.map((m) => m.ref.model_id)).map((id) => (
                        <option key={id} value={id} />
                    ))}
                </datalist>
                <select
                    aria-label="Rule action"
                    value={action}
                    onChange={(e) =>
                        setAction(e.target.value as PolicyDraft["default_action"])
                    }
                    className="text-[10px] bg-muted rounded px-1 py-0.5"
                >
                    <option value={ModelPolicyAction.ALLOW}>allow</option>
                    <option value={ModelPolicyAction.DENY}>deny</option>
                </select>
                <select
                    aria-label="Rule provider"
                    value={provider}
                    onChange={(e) => setProvider(e.target.value)}
                    className="text-[10px] bg-muted rounded px-1 py-0.5"
                >
                    <option value="">any provider</option>
                    {Object.values(LLMProvider).map((value) => (
                        <option key={value} value={value}>
                            {routerLabel(value)}
                        </option>
                    ))}
                </select>
                <select
                    aria-label="Rule routing scope"
                    value={routingScope}
                    onChange={(e) => setRoutingScope(e.target.value)}
                    className="text-[10px] bg-muted rounded px-1 py-0.5"
                >
                    <option value="">any scope</option>
                    {Object.values(ModelRoutingScope).map((value) => (
                        <option key={value} value={value}>
                            {value}
                        </option>
                    ))}
                </select>
                <input
                    aria-label="Rule geography"
                    placeholder="geography"
                    value={geography}
                    onChange={(e) => setGeography(e.target.value)}
                    list="llm-rule-geography-options"
                    className="text-[10px] bg-muted rounded px-1.5 py-0.5 w-[80px] font-mono"
                />
                <datalist id="llm-rule-geography-options">
                    {distinct(catalog.map((m) => m.ref.geography)).map((g) => (
                        <option key={g} value={g} />
                    ))}
                </datalist>
                <input
                    aria-label="Rule region"
                    placeholder="region"
                    value={region}
                    onChange={(e) => setRegion(e.target.value)}
                    list="llm-rule-region-options"
                    className="text-[10px] bg-muted rounded px-1.5 py-0.5 w-[90px] font-mono"
                />
                <datalist id="llm-rule-region-options">
                    {distinct(catalog.map((m) => m.ref.region)).map((r) => (
                        <option key={r} value={r} />
                    ))}
                </datalist>
                <button
                    disabled={!actionsReady}
                    onClick={addRule}
                    className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
                >
                    <Plus className="h-3 w-3" />
                    Add rule
                </button>
            </div>
            {formError && (
                <p className="text-[10px] text-destructive-text">{formError}</p>
            )}
            {pattern.length > 0 && patternValid && catalog.length > 0 && (
                <p
                    className={cn(
                        "text-[10px]",
                        draftMatches.length === 0
                            ? "text-warning-text"
                            : "text-content-tertiary",
                    )}
                >
                    {draftMatches.length === 0
                        ? "This rule matches none of the discovered models — check the pattern and selectors."
                        : `This rule matches ${draftMatches.length} of ${catalog.length} discovered models: ` +
                          draftMatches
                              .slice(0, 3)
                              .map((m) => m.ref.model_id)
                              .join(", ") +
                          (draftMatches.length > 3 ? ", …" : "")}
                </p>
            )}

            <div className="flex items-center gap-2">
                <button
                    disabled={
                        !actionsReady || conflict || !dirty || update.isPending
                    }
                    onClick={saveGovernance}
                    className="text-[10px] px-2 py-0.5 rounded bg-primary/15 text-primary-text disabled:opacity-50"
                >
                    {update.isPending ? "Saving..." : "Save governance"}
                </button>
                {dirty && !conflict && !update.isPending && (
                    <button
                        onClick={() => {
                            setDraft(null);
                            setSaveError(null);
                        }}
                        className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary"
                    >
                        Discard edits
                    </button>
                )}
            </div>
            {saveError && (
                <p className="text-[10px] text-destructive-text">{saveError}</p>
            )}
            {!conflict && <ErrorNote error={update.error} />}
        </div>
    );
}

// ---------------------------------------------------------------------------
// Discovery facet
// ---------------------------------------------------------------------------

const CAPABILITY_KEYS = ["chat", "seads", "streaming", "tool_use"] as const;

// Shared grid template so the header and every row lay out on the SAME columns
// (fixed widths + one flexible name column); the table scrolls horizontally
// rather than reflowing per row, so columns stay aligned table-wide.
const DISCOVERY_GRID =
    "grid grid-cols-[minmax(160px,1fr)_92px_130px_96px_180px] gap-2 items-center";

/**
 * The provider field IS the invocation router, so it is named, not derived.
 * The two bedrock routers share the `bedrock_` prefix, so stripping it would
 * drop the word that identifies them and leave labels distinguished only by a
 * suffix; each router is therefore given an explicit, human-readable name.
 */
const ROUTER_LABELS: Record<string, string> = {
    [LLMProvider.BEDROCK_RUNTIME]: "bedrock",
    [LLMProvider.BEDROCK_MANTLE]: "bedrock-mantle",
    [LLMProvider.OPENAI_COMPATIBLE]: "openai-compatible",
};

function routerLabel(provider: string): string {
    return ROUTER_LABELS[provider] ?? provider;
}

type DiscoverySortKey = "model" | "router" | "availability" | "selectable";
type SortDir = "asc" | "desc";

function sortValue(model: DiscoveredModel, key: DiscoverySortKey): string {
    switch (key) {
        case "model":
            return model.display_name.toLowerCase();
        case "router":
            return model.ref.provider;
        case "availability":
            return model.availability;
        case "selectable":
            // selectable first under asc.
            return model.selectable ? "0" : "1";
    }
}

function SortableHeader({
    label,
    sortKey,
    active,
    dir,
    onSort,
}: {
    label: string;
    sortKey: DiscoverySortKey;
    active: boolean;
    dir: SortDir;
    onSort: (key: DiscoverySortKey) => void;
}) {
    return (
        <button
            type="button"
            aria-label={`Sort by ${label}`}
            onClick={() => onSort(sortKey)}
            className={cn(
                "flex items-center gap-0.5 text-left font-medium uppercase tracking-wide",
                active ? "text-content-secondary" : "text-content-tertiary",
            )}
        >
            {label}
            {active &&
                (dir === "asc" ? (
                    <ArrowUp className="h-2.5 w-2.5" />
                ) : (
                    <ArrowDown className="h-2.5 w-2.5" />
                ))}
        </button>
    );
}

/**
 * One discovered-model row, laid out on the shared column grid.
 *
 * A model discovery marks `available` but not `selectable` is almost always
 * held back by unverified tool use: Bedrock's catalog does not declare tool
 * support, so selectability waits on a live probe. The Status column offers
 * that probe ("Verify tool use") for exactly that state; a pass promotes the
 * model (the mutation invalidates the catalog, so the row re-renders as
 * selectable), a fail shows the returned reason without mutating anything.
 * Terminal states (unsupported/legacy/unauthorized) get no button — a probe
 * there only fails — and show their disabled reason instead.
 */
function DiscoveryModelRow({
    model,
    actionsReady,
}: {
    model: DiscoveredModel;
    actionsReady: boolean;
}) {
    const test = useTestLlmModel();
    const verifiable =
        !model.selectable && model.availability === ModelAvailability.AVAILABLE;
    // A failed probe changes no catalog state, so its verdict lives only here.
    const failed = test.data && !test.data.success ? test.data : null;
    // A pass whose mark the server deferred (a discovery refresh held the
    // catalog lock) leaves the model unselectable, and no refresh will promote
    // it — only another probe can, so say so rather than show a silent pass.
    const deferred =
        test.data?.success === true &&
        test.data.verification_persisted === false;
    const reason =
        (model.disabled_reasons?.length ?? 0) > 0
            ? model.disabled_reasons?.join("; ")
            : undefined;

    return (
        <div
            className={cn(
                DISCOVERY_GRID,
                "min-h-[30px] px-2 rounded hover:bg-muted/40",
            )}
        >
            {/* Model */}
            <span className="min-w-0 truncate text-content-secondary">
                {model.display_name}
                {model.stale && (
                    <span className="ml-1 text-[9px] text-warning-text">stale</span>
                )}
            </span>
            {/* Router */}
            <span
                className="min-w-0 truncate font-mono text-[9px] text-content-tertiary"
                title={`Invocation router: ${model.ref.provider} (${model.provider_name})`}
            >
                {routerLabel(model.ref.provider)}
            </span>
            {/* Capabilities */}
            <span className="flex min-w-0 gap-1 overflow-hidden">
                {CAPABILITY_KEYS.filter((key) => model.capabilities?.[key]).map(
                    (key) => (
                        <span
                            key={key}
                            className="rounded bg-muted px-1 text-[9px] text-content-tertiary"
                        >
                            {key}
                        </span>
                    ),
                )}
            </span>
            {/* Availability */}
            <AvailabilityPill value={model.availability} />
            {/* Status / Action */}
            <span className="flex min-w-0 items-center gap-1">
                {model.selectable ? (
                    <span className="text-[9px] text-success-text">selectable</span>
                ) : verifiable ? (
                    <>
                        <button
                            aria-label={`Verify tool use for ${model.display_name}`}
                            disabled={!actionsReady || test.isPending}
                            onClick={() => test.mutate(model.ref)}
                            className="inline-flex shrink-0 items-center gap-1 rounded bg-muted px-1.5 py-0.5 text-[9px] text-content-secondary hover:text-content-primary disabled:opacity-50"
                        >
                            {test.isPending ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                                <Check className="h-3 w-3" />
                            )}
                            {test.isPending ? "Testing..." : "Verify tool use"}
                        </button>
                        {failed && (
                            <span
                                className="min-w-0 truncate text-[9px] text-destructive-text"
                                title={
                                    failed.tool_use_unsupported
                                        ? "The model rejected the tool-use contract Entmoot requires."
                                        : (failed.error ?? "Probe failed")
                                }
                            >
                                {failed.tool_use_unsupported
                                    ? "no tool use"
                                    : (failed.error ?? "probe failed")}
                            </span>
                        )}
                        {deferred && (
                            <span
                                className="min-w-0 truncate text-[9px] text-warning-text"
                                title="The probe passed, but a discovery refresh was in flight so the result was not saved. Verify again once discovery finishes."
                            >
                                not saved, re-probe
                            </span>
                        )}
                        {test.error != null && (
                            <span
                                className="text-[9px] text-destructive-text"
                                title={(test.error as Error).message}
                            >
                                test failed
                            </span>
                        )}
                    </>
                ) : (
                    <>
                        <span className="shrink-0 text-[9px] text-content-tertiary">
                            not selectable
                        </span>
                        {reason && (
                            <span
                                className="min-w-0 truncate text-[9px] text-content-tertiary"
                                title={reason}
                            >
                                {reason}
                            </span>
                        )}
                    </>
                )}
            </span>
        </div>
    );
}

function DiscoveryFacet({
    enabled,
    actionsReady,
}: {
    enabled: boolean;
    actionsReady: boolean;
}) {
    const modelsQuery = useLlmModels(false, enabled);
    // Completion polling lives in the leaf hook: it arms on the baseline
    // observed before the trigger, stops when refreshed_at advances (never on
    // the per-replica `running`), invalidates the catalog, and times out as
    // its safety valve.
    const { statusQuery, polling, pollTimedOut, armPolling } =
        useDiscoveryPolling(enabled);
    const trigger = useTriggerModelDiscovery();

    // Filters default to "all" so the table shows the full snapshot until the
    // operator narrows it. Sort defaults to model name, ascending.
    const [routerFilter, setRouterFilter] = useState("all");
    const [availabilityFilter, setAvailabilityFilter] = useState("all");
    const [selectableFilter, setSelectableFilter] = useState("all");
    const [sortKey, setSortKey] = useState<DiscoverySortKey>("model");
    const [sortDir, setSortDir] = useState<SortDir>("asc");

    const toggleSort = (key: DiscoverySortKey) => {
        if (key === sortKey) {
            setSortDir((d) => (d === "asc" ? "desc" : "asc"));
        } else {
            setSortKey(key);
            setSortDir("asc");
        }
    };

    const status = statusQuery.data;
    // The poll baseline must come from a loaded status snapshot: a trigger
    // fired while the initial status GET is still in flight would capture a
    // null baseline that the 202's echoed (old, non-null) refreshed_at
    // immediately "advances", disarming the poll against the stale catalog.
    const refreshDisabled =
        !actionsReady || statusQuery.isLoading || trigger.isPending || polling;

    if (modelsQuery.isLoading) return <Spinner />;
    if (modelsQuery.error) return <ErrorNote error={modelsQuery.error} />;

    const models = modelsQuery.data ?? [];
    const neverRan = models.length === 0 && !status?.refreshed_at;

    // The routers are a closed set, so all of them are offered whether or not
    // the snapshot holds one: "mantle discovered nothing" is a useful answer,
    // and an absent option reads as an absent router. A provider seen in a
    // stale snapshot but no longer in the enum still gets an option, so its
    // rows stay filterable.
    const routerOptions = [
        ...new Set([
            ...Object.values(LLMProvider),
            ...models.map((m) => m.ref.provider),
        ]),
    ].sort();
    // Availability is open-ended (the provider names the reason), so those
    // options do come from the snapshot.
    const availabilityOptions = [
        ...new Set(models.map((m) => m.availability)),
    ].sort();

    const visibleModels = models
        .filter((m) => routerFilter === "all" || m.ref.provider === routerFilter)
        .filter(
            (m) =>
                availabilityFilter === "all" ||
                m.availability === availabilityFilter,
        )
        .filter(
            (m) =>
                selectableFilter === "all" ||
                (selectableFilter === "selectable" ? m.selectable : !m.selectable),
        )
        .slice()
        .sort((a, b) => {
            const cmp = sortValue(a, sortKey).localeCompare(sortValue(b, sortKey));
            return sortDir === "asc" ? cmp : -cmp;
        });

    const refresh = (scope: ModelDiscoveryRegionScope) => {
        const baseline = status?.refreshed_at ?? null;
        trigger.mutate(scope, {
            onSuccess: () => armPolling(baseline),
        });
    };

    const refreshControls = (
        <div className="flex items-center gap-2">
            <button
                disabled={refreshDisabled}
                onClick={() => refresh("single-region")}
                className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
            >
                <RefreshCw className={cn("h-3 w-3", polling && "animate-spin")} />
                Refresh this region
            </button>
            <button
                disabled={refreshDisabled}
                onClick={() => refresh("all-regions")}
                className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
            >
                <RefreshCw className={cn("h-3 w-3", polling && "animate-spin")} />
                Refresh all regions
            </button>
            {polling && (
                <span className="text-[10px] text-content-tertiary">
                    Discovery running — waiting for the snapshot to advance...
                </span>
            )}
        </div>
    );

    return (
        <div className="px-2 py-2 space-y-2 text-[10px]">
            <div className="space-y-1">
                <Row label="Last refresh" value={formatWhen(status?.refreshed_at)} />
                {status?.model_count != null && (
                    <Row label="Models" value={String(status.model_count)} />
                )}
                {status?.stale && (
                    <p className="text-warning-text">
                        The snapshot is stale — refresh to re-probe providers.
                    </p>
                )}
                {status?.errors &&
                    Object.entries(status.errors).map(([key, message]) => (
                        <p key={key} className="flex items-start gap-1 text-warning-text">
                            <AlertTriangle className="h-3 w-3 shrink-0 mt-[1px]" />
                            <span>
                                {key}: {message}
                            </span>
                        </p>
                    ))}
                {pollTimedOut && (
                    <p className="text-warning-text">
                        {`The refresh has not completed after ` +
                            `${DISCOVERY_POLL_TIMEOUT_MS / 60_000} minutes — it ` +
                            `may still be running on another replica, or it ` +
                            `failed (a failed refresh never advances the ` +
                            `snapshot). You can trigger it again.`}
                    </p>
                )}
            </div>

            {refreshControls}
            <ErrorNote error={trigger.error} />

            {neverRan ? (
                <p className="py-4 text-center text-content-tertiary">
                    No discovery has run. Trigger a refresh to populate the
                    model catalog.
                </p>
            ) : models.length === 0 ? (
                <p className="py-4 text-center text-content-tertiary">
                    Discovery found no models.
                </p>
            ) : (
                <div className="space-y-1">
                    {/* Filters */}
                    <div className="flex flex-wrap items-center gap-1.5">
                        <label className="flex items-center gap-1 text-content-tertiary">
                            Router
                            <select
                                aria-label="Filter by router"
                                value={routerFilter}
                                onChange={(e) => setRouterFilter(e.target.value)}
                                className="rounded bg-muted px-1 py-0.5"
                            >
                                <option value="all">all</option>
                                {routerOptions.map((p) => (
                                    <option key={p} value={p}>
                                        {routerLabel(p)}
                                    </option>
                                ))}
                            </select>
                        </label>
                        <label className="flex items-center gap-1 text-content-tertiary">
                            Availability
                            <select
                                aria-label="Filter by availability"
                                value={availabilityFilter}
                                onChange={(e) =>
                                    setAvailabilityFilter(e.target.value)
                                }
                                className="rounded bg-muted px-1 py-0.5"
                            >
                                <option value="all">all</option>
                                {availabilityOptions.map((a) => (
                                    <option key={a} value={a}>
                                        {a}
                                    </option>
                                ))}
                            </select>
                        </label>
                        <label className="flex items-center gap-1 text-content-tertiary">
                            Selectable
                            <select
                                aria-label="Filter by selectable"
                                value={selectableFilter}
                                onChange={(e) =>
                                    setSelectableFilter(e.target.value)
                                }
                                className="rounded bg-muted px-1 py-0.5"
                            >
                                <option value="all">all</option>
                                <option value="selectable">selectable</option>
                                <option value="not">not selectable</option>
                            </select>
                        </label>
                    </div>

                    {/* Table: shared grid template keeps header + rows aligned;
                        the whole table scrolls horizontally when the panel is
                        narrower than the fixed columns. */}
                    <div className="overflow-x-auto">
                        <div className="min-w-[640px]">
                            <div
                                className={cn(
                                    DISCOVERY_GRID,
                                    "h-[24px] border-b border-border px-2 text-[9px]",
                                )}
                            >
                                <SortableHeader
                                    label="Model"
                                    sortKey="model"
                                    active={sortKey === "model"}
                                    dir={sortDir}
                                    onSort={toggleSort}
                                />
                                <SortableHeader
                                    label="Router"
                                    sortKey="router"
                                    active={sortKey === "router"}
                                    dir={sortDir}
                                    onSort={toggleSort}
                                />
                                <span className="font-medium uppercase tracking-wide text-content-tertiary">
                                    Capabilities
                                </span>
                                <SortableHeader
                                    label="Availability"
                                    sortKey="availability"
                                    active={sortKey === "availability"}
                                    dir={sortDir}
                                    onSort={toggleSort}
                                />
                                <SortableHeader
                                    label="Status"
                                    sortKey="selectable"
                                    active={sortKey === "selectable"}
                                    dir={sortDir}
                                    onSort={toggleSort}
                                />
                            </div>
                            {visibleModels.length === 0 ? (
                                <p className="py-4 text-center text-content-tertiary">
                                    No models match the current filters.
                                </p>
                            ) : (
                                visibleModels.map((model) => (
                                    <DiscoveryModelRow
                                        key={modelRefKey(model.ref)}
                                        model={model}
                                        actionsReady={actionsReady}
                                    />
                                ))
                            )}
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}

// ---------------------------------------------------------------------------
// History facet
// ---------------------------------------------------------------------------

function HistoryEntryRow({ entry }: { entry: LLMSettingsHistoryEntry }) {
    const [expanded, setExpanded] = useState(false);
    return (
        <div className="border-b border-border/50 last:border-0">
            <button
                type="button"
                aria-expanded={expanded}
                className="w-full flex items-center gap-1.5 h-[26px] px-2 text-left text-[11px] hover:bg-muted/40"
                onClick={() => setExpanded(!expanded)}
            >
                {expanded ? (
                    <ChevronDown className="h-[9px] w-[9px] shrink-0" />
                ) : (
                    <ChevronRight className="h-[9px] w-[9px] shrink-0" />
                )}
                <span className="w-[70px] shrink-0 tabular-nums text-content-tertiary">
                    rev {entry.revision}
                </span>
                <span className="w-[80px] shrink-0 text-content-secondary">
                    {entry.action}
                </span>
                <span className="flex-1 truncate text-content-secondary">
                    {entry.changed_by}
                </span>
                <span className="text-[9px] text-content-tertiary shrink-0">
                    {formatWhen(entry.changed_at)}
                </span>
            </button>
            {expanded && (
                <div className="pl-[26px] pr-2 pb-2 space-y-1 text-[10px]">
                    <Row
                        label="Primary"
                        value={entry.primary?.model_id ?? "(cleared)"}
                        mono
                    />
                    <Row
                        label="Fallbacks"
                        value={String(entry.fallbacks?.length ?? 0)}
                    />
                    <Row
                        label="Governance"
                        value={`${entry.model_policy?.rules?.length ?? 0} rule(s), default ${entry.model_policy?.default_action ?? "deny"}`}
                    />
                </div>
            )}
        </div>
    );
}

/**
 * One fetched history page. Each page owns its query (react-query caches per
 * cursor, so earlier pages stay rendered without duplicated state), and only
 * the LAST page offers "Load more" — and only while it reports has_more, so
 * the list never renders a prefix that looks complete.
 */
function HistoryPage({
    cursor,
    enabled,
    isFirst,
    isLast,
    onLoadMore,
}: {
    cursor: string | undefined;
    enabled: boolean;
    isFirst: boolean;
    isLast: boolean;
    onLoadMore: (nextCursor: string) => void;
}) {
    const query = useLlmSettingsHistory(cursor, enabled);
    const page = query.data;

    if (query.isLoading) return isLast ? <Spinner /> : null;
    if (query.error) return <ErrorNote error={query.error} />;
    if (!page) return null;

    return (
        <>
            {isFirst && page.items.length === 0 && (
                <p className="px-2 py-4 text-center text-[10px] text-content-tertiary">
                    No policy changes recorded.
                </p>
            )}
            {page.items.map((entry) => (
                <HistoryEntryRow key={entry.id} entry={entry} />
            ))}
            {isLast && page.has_more && page.next_cursor && (
                <button
                    onClick={() => onLoadMore(page.next_cursor as string)}
                    className="m-2 text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary"
                >
                    Load more
                </button>
            )}
        </>
    );
}

function HistoryFacet({ enabled }: { enabled: boolean }) {
    // The accumulated cursor trail — one HistoryPage per fetched cursor.
    const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);

    return (
        <div>
            {cursors.map((cursor, index) => (
                <HistoryPage
                    key={cursor ?? "first"}
                    cursor={cursor}
                    enabled={enabled}
                    isFirst={index === 0}
                    isLast={index === cursors.length - 1}
                    onLoadMore={(nextCursor) =>
                        setCursors((prev) => [...prev, nextCursor])
                    }
                />
            ))}
        </div>
    );
}

// ---------------------------------------------------------------------------
// Gateway facet
// ---------------------------------------------------------------------------

type GatewayDraft = { base_url: string; model_ids: string };

/** Parse the textarea's newline/comma-separated ids into the stored list. */
function parseModelIds(raw: string): string[] {
    return raw
        .split(/[\n,]/)
        .map((id) => id.trim())
        .filter((id) => id.length > 0);
}

function gatewayToDraft(gateway: OpenAIGatewayConfig | null | undefined): GatewayDraft {
    return {
        base_url: gateway?.base_url ?? "",
        model_ids: (gateway?.model_ids ?? []).join("\n"),
    };
}

function GatewayFacet({
    enabled,
    actionsReady,
}: {
    enabled: boolean;
    actionsReady: boolean;
}) {
    const settingsQuery = useLlmSettings(enabled);
    const update = useUpdateLlmSettings();
    const settings = settingsQuery.data;

    // null draft = mirror the loaded settings; non-null = dirty local edits.
    const [draft, setDraft] = useState<GatewayDraft | null>(null);
    const [lastSeen, setLastSeen] = useState<LLMSettings | null>(null);
    const [formError, setFormError] = useState<string | null>(null);

    if (settingsQuery.isLoading) return <Spinner />;
    if (settingsQuery.error) return <ErrorNote error={settingsQuery.error} />;
    if (!settings) return null;

    const stored = gatewayToDraft(settings.openai_gateway);
    const gateway = draft ?? stored;
    const dirty = draft !== null;
    const conflict = isRevisionConflict(update.error);
    const isConfigured = settings.openai_gateway != null;

    const beginEdit = (next: GatewayDraft) => {
        if (draft === null) setLastSeen(settings);
        setDraft(next);
    };

    // Shared by both save paths — only the openai_gateway value differs.
    // openai_gateway is retain-on-omit (like model_policy), so an explicit
    // value (object or null) must always be sent, never left out. The chain
    // is echoed verbatim from the last-read settings — primary/fallbacks are
    // full replacements on every PUT — and a cleared chain still requires
    // confirm_clear regardless of which facet is saving.
    const saveGateway = (gatewayValue: OpenAIGatewayConfig | null) => {
        setFormError(null);
        const request: LLMSettingsUpdateRequest = {
            expected_revision: settings.revision,
            primary: settings.primary ?? null,
            fallbacks: settings.fallbacks ?? [],
            openai_gateway: gatewayValue,
            ...(settings.primary == null ? { confirm_clear: true } : {}),
        };
        update.mutate(request, {
            onSuccess: (updated) => {
                setDraft(null);
                setLastSeen(updated);
            },
        });
    };

    const save = () => {
        const baseUrl = gateway.base_url.trim();
        if (!baseUrl) {
            setFormError(
                "Base URL is required — clear the gateway with “Remove gateway” instead of saving an empty URL.",
            );
            return;
        }
        saveGateway({ base_url: baseUrl, model_ids: parseModelIds(gateway.model_ids) });
    };

    const removeGateway = () => saveGateway(null);

    return (
        <div className="px-2 py-2 space-y-2 text-[10px]">
            {conflict && (
                <ConflictBanner
                    lastSeen={lastSeen}
                    current={settings}
                    onReload={() => {
                        setDraft(null);
                        setLastSeen(settings);
                        setFormError(null);
                        update.reset();
                    }}
                />
            )}

            <p className="text-content-tertiary">
                Points the <code>openai_compatible</code> provider at an
                OpenAI-spec gateway — e.g. a LiteLLM proxy fronting an
                enterprise-sanctioned model — so the agent can route to it
                instead of Bedrock.{" "}
                {isConfigured ? (
                    <>Overrides the deployment&apos;s env-configured gateway.</>
                ) : (
                    <>
                        Not configured — the provider defers to whatever the
                        deployment&apos;s env config carries (or is inert).
                    </>
                )}{" "}
                The API key and any mTLS client certificate stay on the
                deployment&apos;s own configuration; they are never stored or
                shown here.
            </p>

            <div className="space-y-1">
                <label
                    htmlFor="llm-gateway-base-url"
                    className="block text-content-tertiary"
                >
                    Base URL
                </label>
                <input
                    id="llm-gateway-base-url"
                    type="text"
                    value={gateway.base_url}
                    disabled={!actionsReady}
                    onChange={(e) =>
                        beginEdit({ ...gateway, base_url: e.target.value })
                    }
                    placeholder="https://litellm.example.com/v1"
                    className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-[10px] text-content-primary disabled:opacity-50"
                />
            </div>

            <div className="space-y-1">
                <label
                    htmlFor="llm-gateway-model-ids"
                    className="block text-content-tertiary"
                >
                    Model IDs (one per line; empty defers to the
                    gateway&apos;s <code>/models</code> listing)
                </label>
                <textarea
                    id="llm-gateway-model-ids"
                    value={gateway.model_ids}
                    disabled={!actionsReady}
                    onChange={(e) =>
                        beginEdit({ ...gateway, model_ids: e.target.value })
                    }
                    placeholder="gemma-3-27b-it"
                    rows={3}
                    className="w-full rounded border border-border bg-background px-2 py-1 font-mono text-[10px] text-content-primary disabled:opacity-50"
                />
            </div>

            {formError && <p className="text-destructive">{formError}</p>}
            {!conflict && <ErrorNote error={update.error} />}

            <div className="flex items-center gap-2">
                <button
                    disabled={!actionsReady || conflict || !dirty || update.isPending}
                    onClick={save}
                    className="text-[10px] px-2 py-0.5 rounded bg-primary/15 text-primary disabled:opacity-50"
                >
                    {update.isPending ? "Saving..." : "Save gateway"}
                </button>
                {dirty && !conflict && !update.isPending && (
                    <button
                        onClick={() => {
                            setDraft(null);
                            setFormError(null);
                        }}
                        className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary"
                    >
                        Discard edits
                    </button>
                )}
                {isConfigured && !dirty && (
                    <button
                        disabled={!actionsReady || conflict || update.isPending}
                        onClick={removeGateway}
                        className="text-[10px] px-2 py-0.5 rounded bg-muted text-destructive hover:bg-destructive/10 disabled:opacity-50"
                    >
                        Remove gateway (revert to env config)
                    </button>
                )}
            </div>
        </div>
    );
}

// ---------------------------------------------------------------------------
// The viewport
// ---------------------------------------------------------------------------

export function LLMControl({ title = "LLM Control" }: { title?: string }) {
    const { can, isLoading: permissionsLoading } = usePermissions();
    const isOperator = can("platform:admin");
    // Destructive affordances (save/refresh/clear) wait for a resolved answer:
    // rendering an action that then 403s is worse than a briefly disabled one.
    const actionsReady = !permissionsLoading;

    // Facets as data. All four hang off the one predicate today — degenerate,
    // but it keeps the pattern: a narrower capability can split this list
    // without any call-site changing, and no facet ever asks who the caller is.
    const facets = useMemo<Facet[]>(() => {
        const list: Facet[] = [];
        if (isOperator) {
            list.push("routing", "governance", "gateway", "discovery", "history");
        }
        return list;
    }, [isOperator]);

    const [facet, setFacet] = useState<Facet>("routing");

    return (
        <div className="flex flex-col h-full overflow-hidden">
            <div className="flex items-center h-[26px] px-2 border-b border-border shrink-0">
                <Brain className="h-[10px] w-[10px] text-content-tertiary mr-1.5" />
                <span className="text-[10px] font-medium text-content-secondary">
                    {title}
                </span>
            </div>

            {facets.length === 0 ? (
                // Fail closed: no capability, nothing actionable.
                <p className="px-2 py-4 text-[10px] text-content-tertiary">
                    Platform administrator capability required.
                </p>
            ) : (
                <>
                    <div className="flex gap-1 px-2 pt-1.5 shrink-0">
                        {facets.map((key) => (
                            <button
                                key={key}
                                onClick={() => setFacet(key)}
                                className={cn(
                                    "text-[10px] px-2 py-0.5 rounded capitalize",
                                    facet === key
                                        ? "bg-primary/15 text-primary-text"
                                        : "text-content-tertiary hover:text-content-secondary",
                                )}
                            >
                                {key}
                            </button>
                        ))}
                    </div>

                    <div className="flex-1 overflow-y-auto">
                        {facet === "routing" && (
                            <RoutingFacet
                                enabled={isOperator}
                                actionsReady={actionsReady}
                            />
                        )}
                        {facet === "governance" && (
                            <GovernanceFacet
                                enabled={isOperator}
                                actionsReady={actionsReady}
                            />
                        )}
                        {facet === "gateway" && (
                            <GatewayFacet
                                enabled={isOperator}
                                actionsReady={actionsReady}
                            />
                        )}
                        {facet === "discovery" && (
                            <DiscoveryFacet
                                enabled={isOperator}
                                actionsReady={actionsReady}
                            />
                        )}
                        {facet === "history" && (
                            <HistoryFacet enabled={isOperator} />
                        )}
                    </div>
                </>
            )}
        </div>
    );
}

/**
 * Viewport adapter for the platform-admin pane. The control takes no viewport
 * state — there is exactly one platform policy — so this only adapts the
 * signature. Registered as the `llm-control` viewport with `scope: "platform"`,
 * which keeps it out of the workspace shell entirely.
 */
export function LLMControlViewport(_props: ViewportProps) {
    return <LLMControl />;
}
