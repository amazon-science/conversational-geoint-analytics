"use client";

import { useMemo, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  EyeOff,
  Loader2,
  RefreshCw,
  Server,
  Trash2,
  Wrench,
} from "lucide-react";
import { qualifiedToolName } from "@fangorn/core";
import type {
  HealthStatus,
  ServerContract,
  ServerTool,
  ToolOverride,
  ToolOverrideRequest,
} from "@fangorn/core";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { cn } from "@/lib/utils";
import { usePermissions } from "@/hooks/use-permissions";
import { useToolLimitEdits } from "@/hooks/use-tool-admin";
import {
  RateLimitField,
  ToolControlWriteNote,
  limitBadge,
} from "@/components/mcp/tool-limit-controls";
import {
  useDeleteToolOverride,
  useMcpServers,
  usePutToolOverride,
  useRefreshServer,
  useServerOperations,
  useServerTools,
  useUnregisterServer,
  useUnscopedToolsAudit,
} from "@/hooks/use-mcp-servers";

/**
 * The MCP registry explorer — one component for every profile.
 *
 * Both surfaces render this: the data-sources viewport and /admin. What differs
 * is not the component but the *facets* it offers, computed once from capability
 * predicates in the same way `DataObjectDetail` computes its tab list:
 *
 *     if (isQueryable) t.push({ key: "rows" });      // data explorer
 *     if (can('platform:admin')) t.push('operations') // here
 *
 * So there is no `if (isAdmin)` scattered through the rows. A facet either
 * exists for this caller or it does not, and its component never asks.
 *
 * The backend enforces all of it independently — the tool facet withholds
 * curated tools, the operations facet is platform-admin gated, and curation
 * writes pick their gate from the tool's own scope. Nothing here is a security
 * boundary; it is the affordance layer over one.
 */

const HEALTH_STYLES: Record<string, string> = {
  healthy: "bg-success/15 text-success-text",
  degraded: "bg-warning/15 text-warning-text",
  unreachable: "bg-destructive/15 text-destructive-text",
  unknown: "bg-muted text-muted-foreground",
};

type Facet = "tools" | "operations";

function HealthPill({ status }: { status: HealthStatus }) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-medium",
        HEALTH_STYLES[status] ?? HEALTH_STYLES.unknown,
      )}
    >
      {status}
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

/**
 * The capability vocabulary heartwood derives from MCP tool annotations
 * (`ToolAnnotations.to_capabilities`). The editor offers exactly these as a
 * boolean suite; there is no free-text entry because no other tag is ever
 * produced at the introspection boundary.
 */
const CAPABILITY_SUITE = [
  { tag: "read-only", label: "Read-only", hint: "readOnlyHint" },
  { tag: "safe", label: "Safe (non-destructive)", hint: "destructiveHint: false" },
  { tag: "idempotent", label: "Idempotent", hint: "idempotentHint" },
] as const;

/**
 * Inline editor over one tool's override document.
 *
 * The PUT REPLACES the whole override, so every save re-sends `hidden` —
 * editing a description must not un-hide the tool — and a field the operator
 * did not touch re-sends its existing override verbatim, so saving one field
 * must not revert another. That verbatim re-send is what keeps API-expressible
 * states this editor cannot produce — a deliberate blank (""), a pin equal to
 * today's introspected value — alive across an unrelated save. For a field the
 * operator DID change: an emptied field or one set back to the introspected
 * value is OMITTED from the body, because absence means "keep what the server
 * advertises" while "" would deliberately blank it (heartwood's merge
 * semantics), and pinning the upstream value would be a spurious override.
 *
 * Capabilities are the fixed vocabulary heartwood derives from MCP tool
 * annotations (`ToolAnnotations.to_capabilities`), so they edit as a boolean
 * suite, not free text: `read-only` ← readOnlyHint, `safe` ← destructiveHint
 * false, `idempotent` ← idempotentHint (openWorldHint yields no tag). All
 * boxes off IS authorable here — it sends a deliberate `[]` when the server
 * advertises tags. A tag outside the vocabulary (API-expressible only) is
 * shown, kept, and re-sent with every save so curating the known tags cannot
 * drop it.
 *
 * The input schema is deliberately not editable. A curated title or
 * description only changes how a tool reads; a curated schema changes what
 * calls validate against it, and a mismatch with what the server actually
 * accepts breaks every caller. The schema shows read-only, and an existing
 * schema override (API-expressible, just not authorable here) is re-sent
 * verbatim like any other untouched field.
 */
function ToolOverrideEditor({
  serverId,
  entry,
  onClose,
}: {
  serverId: string;
  entry: ServerTool;
  onClose: () => void;
}) {
  const putOverride = usePutToolOverride();
  const introspected = entry.introspected;
  const override = entry.override;
  const seedSchema = override?.input_schema ?? introspected?.input_schema;

  const [title, setTitle] = useState(
    override?.title ?? introspected?.title ?? "",
  );
  const [description, setDescription] = useState(
    override?.description ?? introspected?.description ?? "",
  );
  const seedCaps = override?.capabilities ?? introspected?.capabilities ?? [];
  const knownTags = CAPABILITY_SUITE.map((c) => c.tag) as string[];
  // Tags outside the MCP-derived vocabulary have no checkbox; they ride along
  // on every save so curating the known tags cannot drop them.
  const extraCaps = seedCaps.filter((t) => !knownTags.includes(t));
  const [checkedCaps, setCheckedCaps] = useState<string[]>(
    seedCaps.filter((t) => knownTags.includes(t)),
  );

  // Canonical order matches heartwood's to_capabilities so an untouched suite
  // round-trips byte-identically.
  const currentCaps = [
    ...knownTags.filter((t) => checkedCaps.includes(t)),
    ...extraCaps,
  ];

  const save = () => {
    const body: ToolOverrideRequest = {
      hidden: override?.hidden === true,
    };

    const sameSet = (a: string[], b: string[]) =>
      a.length === b.length && a.every((v) => b.includes(v));

    if (override?.title != null && title === override.title) {
      body.title = override.title;
    } else if (title !== "" && title !== (introspected?.title ?? "")) {
      body.title = title;
    }

    if (override?.description != null && description === override.description) {
      body.description = override.description;
    } else if (
      description !== "" &&
      description !== (introspected?.description ?? "")
    ) {
      body.description = description;
    }

    if (override?.input_schema != null) {
      body.input_schema = override.input_schema;
    }

    if (
      override?.capabilities != null &&
      sameSet(currentCaps, override.capabilities)
    ) {
      body.capabilities = override.capabilities;
    } else if (!sameSet(currentCaps, introspected?.capabilities ?? [])) {
      // Unlike the text fields, an all-off suite is a deliberate [] — with
      // checkboxes there is no "cleared" state distinct from "none apply".
      body.capabilities = currentCaps;
    }

    putOverride.mutate(
      { serverId, toolName: entry.definition.name, override: body },
      { onSuccess: onClose },
    );
  };

  return (
    <div className="mt-1 rounded border border-border/60 p-2 space-y-1.5">
      <div className="grid grid-cols-2 gap-2 text-[10px]">
        <div className="min-w-0 space-y-1.5">
          <p className="font-medium text-content-secondary">
            Server advertises
          </p>
          <p className="text-content-tertiary">
            <span className="font-medium">Title:</span>{" "}
            {introspected?.title || "(none)"}
          </p>
          <p className="text-content-tertiary">
            <span className="font-medium">Description:</span>{" "}
            {introspected?.description || "(nothing)"}
          </p>
          <pre className="overflow-x-auto rounded bg-muted/50 p-2 text-[9px] text-content-secondary">
            {introspected?.input_schema
              ? JSON.stringify(introspected.input_schema, null, 2)
              : "(no schema)"}
          </pre>
          <p className="text-content-tertiary">
            <span className="font-medium">Capabilities:</span>{" "}
            {(introspected?.capabilities ?? []).join(", ") || "(none)"}
          </p>
        </div>

        <div className="min-w-0 space-y-1.5">
          <p className="font-medium text-content-secondary">Effective</p>
          <label className="block">
            <span className="mb-0.5 block text-[9px] font-medium uppercase tracking-wide text-content-tertiary">
              Title
            </span>
            <input
              aria-label="Effective title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Title"
              className="w-full rounded border border-control bg-transparent px-1.5 py-0.5 text-[10px]"
            />
          </label>
          <label className="block">
            <span className="mb-0.5 block text-[9px] font-medium uppercase tracking-wide text-content-tertiary">
              Description
            </span>
            <textarea
              aria-label="Effective description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Description"
              rows={3}
              className="w-full rounded border border-control bg-transparent px-1.5 py-0.5 text-[10px]"
            />
          </label>
          <div>
            <span className="mb-0.5 block text-[9px] font-medium uppercase tracking-wide text-content-tertiary">
              Input schema (read-only)
            </span>
            <pre
              aria-label="Effective input schema"
              className="max-h-32 overflow-auto rounded bg-muted/50 p-2 font-mono text-[9px] text-content-secondary"
            >
              {seedSchema ? JSON.stringify(seedSchema, null, 2) : "(no schema)"}
            </pre>
          </div>
          <fieldset aria-label="Effective capabilities">
            <legend className="mb-0.5 block text-[9px] font-medium uppercase tracking-wide text-content-tertiary">
              Capabilities
            </legend>
            <div className="space-y-0.5">
              {CAPABILITY_SUITE.map((cap) => (
                <label
                  key={cap.tag}
                  className="flex items-center gap-1.5 text-[10px] text-content-secondary"
                  title={`MCP annotation: ${cap.hint}`}
                >
                  <input
                    type="checkbox"
                    checked={checkedCaps.includes(cap.tag)}
                    onChange={(e) =>
                      setCheckedCaps((prev) =>
                        e.target.checked
                          ? [...prev, cap.tag]
                          : prev.filter((t) => t !== cap.tag),
                      )
                    }
                    className="h-3 w-3 accent-primary"
                  />
                  {cap.label}
                  <span className="text-[9px] text-content-tertiary">
                    ({cap.hint})
                  </span>
                </label>
              ))}
            </div>
            {extraCaps.length > 0 && (
              <p className="mt-0.5 text-[9px] text-content-tertiary">
                Kept as-is (not in the MCP vocabulary):{" "}
                {extraCaps.join(", ")}
              </p>
            )}
          </fieldset>
        </div>
      </div>

      <div className="flex items-center gap-2">
        <button
          disabled={putOverride.isPending}
          onClick={save}
          className="text-[10px] px-2 py-0.5 rounded bg-primary/15 text-primary-text disabled:opacity-50"
        >
          {putOverride.isPending ? "Saving..." : "Save"}
        </button>
        <button
          onClick={onClose}
          className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary"
        >
          Cancel
        </button>
      </div>
      <ErrorNote error={putOverride.error} />
    </div>
  );
}

/**
 * The override document that sets `hidden` and carries every other curated
 * field forward. The PUT REPLACES the whole override, so hiding a tool must not
 * un-edit it — the mirror of the editor's "editing must not un-hide". Shared by
 * the per-tool toggle and the server-wide bulk action so they cannot diverge.
 */
function overrideWithHidden(
  prev: ToolOverride | null | undefined,
  hidden: boolean,
): ToolOverrideRequest {
  const body: ToolOverrideRequest = { hidden };
  if (prev?.title != null) body.title = prev.title;
  if (prev?.description != null) body.description = prev.description;
  if (prev?.input_schema != null) body.input_schema = prev.input_schema;
  if (prev?.capabilities != null) body.capabilities = prev.capabilities;
  return body;
}

/**
 * One tool row.
 *
 * Curation controls follow the API's own `curatable_by_me`, which it derives
 * from the same predicate the write routes are gated on. Nothing here
 * recomputes that rule, so the control appears exactly when the write would
 * succeed — advertising one that 403s, or hiding one the caller may use, are
 * both failures this field exists to prevent.
 */
function ToolRow({
  serverId,
  entry,
}: {
  serverId: string;
  entry: ServerTool;
}) {
  const [expanded, setExpanded] = useState(false);
  const [editing, setEditing] = useState(false);
  const putOverride = usePutToolOverride();
  const deleteOverride = useDeleteToolOverride();
  const { can } = usePermissions();
  // The rate limit lives in the platform tool controls, not the registry, so
  // it follows platform-admin capability rather than `curatable_by_me` (which
  // a workspace owner can hold for a workspace-scoped tool).
  const isOperator = can("platform:admin");
  const limits = useToolLimitEdits(isOperator);

  const tool = entry.definition;
  const qualifiedName = qualifiedToolName(serverId, tool.name);
  const toolLimit = limits.settings?.tool_rate_limits?.[qualifiedName];
  const isHidden = entry.override?.hidden === true;
  const isCurated = Boolean(entry.override);
  const pending = putOverride.isPending || deleteOverride.isPending;
  const curatable = entry.curatable_by_me;

  // The PUT REPLACES the whole override document, so the visibility toggle
  // must carry every curated field forward — hiding a tool must not un-edit
  // it, the mirror of the editor's "editing must not un-hide".
  const toggleHidden = () => {
    putOverride.mutate({
      serverId,
      toolName: tool.name,
      override: overrideWithHidden(entry.override, !isHidden),
    });
  };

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
        <Wrench className="h-[10px] w-[10px] text-content-tertiary shrink-0" />
        <span className="truncate flex-1 font-medium text-content-secondary">
          {tool.name}
        </span>
        {isHidden && (
          <span
            className="inline-flex items-center gap-1 text-[9px] text-warning-text shrink-0"
            title="Withheld from agents by an operator"
          >
            <EyeOff className="h-[9px] w-[9px]" />
            hidden
          </span>
        )}
        {toolLimit !== undefined && (
          <span
            className="text-[9px] text-primary-text shrink-0"
            title="Per-user rate limit set in the platform tool controls"
          >
            {limitBadge(toolLimit)}
          </span>
        )}
        {isCurated && !isHidden && (
          <span
            className="text-[9px] text-primary-text shrink-0"
            title={`Curated by ${entry.override?.updated_by ?? "an operator"}`}
          >
            curated
          </span>
        )}
      </button>

      {expanded && (
        <div className="pl-[26px] pr-2 pb-2 space-y-1.5">
          <p className="text-[10px] text-content-tertiary">
            {tool.description || "No description."}
          </p>

          {/* The advertised original, so an operator can see what changed. */}
          {entry.introspected &&
            entry.introspected.description !== tool.description && (
              <p className="text-[10px] text-content-tertiary">
                <span className="font-medium">Server advertises:</span>{" "}
                {entry.introspected.description || "(nothing)"}
              </p>
            )}

          {tool.input_schema &&
            Object.keys(tool.input_schema).length > 0 && (
              <details className="text-[10px]">
                <summary className="cursor-pointer text-content-tertiary">
                  Input schema
                </summary>
                <pre className="mt-1 overflow-x-auto rounded bg-muted/50 p-2 text-[9px] text-content-secondary">
                  {JSON.stringify(tool.input_schema, null, 2)}
                </pre>
              </details>
            )}

          {curatable && (
            <div className="flex items-center gap-2 pt-0.5">
              <button
                disabled={pending}
                onClick={toggleHidden}
                className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
              >
                {isHidden ? "Show to agents" : "Hide from agents"}
              </button>
              <button
                disabled={pending}
                onClick={() => setEditing(!editing)}
                className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
                title="Edit what agents are told about this tool"
              >
                Edit
              </button>
              {isCurated && (
                <button
                  disabled={pending}
                  onClick={() =>
                    deleteOverride.mutate({ serverId, toolName: tool.name })
                  }
                  className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
                  title="Revert to exactly what the server advertises"
                >
                  Reset
                </button>
              )}
            </div>
          )}

          {curatable && editing && (
            <ToolOverrideEditor
              serverId={serverId}
              entry={entry}
              onClose={() => setEditing(false)}
            />
          )}

          {isOperator && limits.settings && (
            <RateLimitField
              key={`${qualifiedName}:${toolLimit ?? "default"}:${limits.settings.rate_limit_defaults.tool}`}
              label={`Rate limit for ${tool.name}`}
              current={toolLimit}
              defaultValue={limits.settings.rate_limit_defaults.tool}
              disabled={limits.isPending}
              onSet={(value) => limits.setToolLimit(qualifiedName, value)}
              onReset={() => limits.setToolLimit(qualifiedName, null)}
            />
          )}
          {isOperator && <ToolControlWriteNote error={limits.error} />}

          <ErrorNote error={putOverride.error ?? deleteOverride.error} />
        </div>
      )}
    </div>
  );
}

function ToolsFacet({ server }: { server: ServerContract }) {
  const { data, isLoading, error } = useServerTools(server.id);

  if (isLoading) {
    return (
      <div className="flex h-16 items-center justify-center">
        <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
      </div>
    );
  }
  if (error) return <ErrorNote error={error} />;
  if (!data || data.tools.length === 0) {
    return (
      <p className="px-2 py-2 text-[10px] text-content-tertiary">
        No tools{data && data.hidden_count > 0 ? " visible to you" : ""}.
        {data && data.hidden_count > 0 && (
          <> {data.hidden_count} withheld by an operator.</>
        )}
      </p>
    );
  }

  return (
    <div>
      {data.tools.map((entry) => (
        <ToolRow
          key={entry.definition.name}
          serverId={server.id}
          entry={entry}
        />
      ))}
      {data.hidden_count > 0 && (
        // Counted rather than silently omitted: a shorter list with no
        // explanation makes an agent's refusal to use a tool undiagnosable.
        <p className="px-2 py-1 text-[9px] text-content-tertiary">
          {data.hidden_count} tool{data.hidden_count === 1 ? "" : "s"} withheld
          by an operator.
        </p>
      )}
    </div>
  );
}

/**
 * The operations facet.
 *
 * `enabled` is threaded from the caller rather than hardcoded true. Today this
 * component only mounts for an operator, so the flag looks redundant — but it is
 * the thing that stops a non-admin firing a request Xylem answers 403 to, and if
 * this is ever rendered unconditionally that guard has to already be wired.
 */
function OperationsFacet({
  serverId,
  enabled,
}: {
  serverId: string;
  enabled: boolean;
}) {
  const { data, isLoading, error } = useServerOperations(serverId, enabled);
  const refresh = useRefreshServer();
  const unregister = useUnregisterServer();
  const [confirmRemove, setConfirmRemove] = useState(false);

  if (isLoading) {
    return (
      <div className="flex h-16 items-center justify-center">
        <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
      </div>
    );
  }
  if (error) return <ErrorNote error={error} />;
  if (!data) return null;

  return (
    <div className="px-2 py-2 space-y-1.5 text-[10px]">
      <Row label="Endpoint" value={data.endpoint} mono />
      <Row label="Transport" value={data.transport} />
      <Row
        label="Heartbeat"
        value={
          data.heartbeat_enabled
            ? `every ${data.heartbeat_interval_seconds}s`
            : "disabled"
        }
      />
      <Row label="Failures" value={String(data.consecutive_failures)} />
      <Row label="Registered" value={formatWhen(data.registered_at)} />
      <Row label="Tools (all scopes)" value={String(data.total_tool_count)} />
      {data.metadata && Object.keys(data.metadata).length > 0 && (
        <details>
          <summary className="cursor-pointer text-content-tertiary">
            Metadata
          </summary>
          <pre className="mt-1 overflow-x-auto rounded bg-muted/50 p-2 text-[9px]">
            {JSON.stringify(data.metadata, null, 2)}
          </pre>
        </details>
      )}

      <div className="flex items-center gap-2 pt-1">
        <button
          disabled={refresh.isPending}
          onClick={() => refresh.mutate(serverId)}
          className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
          title="Re-read this server's advertised tools"
        >
          <RefreshCw
            className={cn("h-3 w-3", refresh.isPending && "animate-spin")}
          />
          Refresh
        </button>
        {/*
          A chart-managed server is not the API's to remove. register-servers.sh
          upserts every declared server on each deploy and prunes rows it does
          not declare, so an unregister here succeeds and is then silently
          reversed — the operator is left believing they removed something. Say
          where it is actually declared instead of offering the action.
        */}
        {data.declaratively_managed ? (
          <span
            className="text-[10px] text-content-tertiary"
            title="Declared in the Helm chart (packages/infrastructure/config/components.yaml). register-servers.sh re-creates it on every deploy, so unregistering here would be undone."
          >
            Declared by the Helm chart — remove it there
          </span>
        ) : confirmRemove ? (
          <>
            <button
              disabled={unregister.isPending}
              onClick={() => unregister.mutate(serverId)}
              className="text-[10px] px-2 py-0.5 rounded bg-destructive/15 text-destructive-text disabled:opacity-50"
            >
              {unregister.isPending ? "Removing..." : "Confirm remove"}
            </button>
            <button
              onClick={() => setConfirmRemove(false)}
              className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary"
            >
              Cancel
            </button>
          </>
        ) : (
          <button
            onClick={() => setConfirmRemove(true)}
            className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-muted text-destructive-text hover:bg-destructive/10"
          >
            <Trash2 className="h-3 w-3" />
            Unregister
          </button>
        )}
      </div>

      {/*
        What the destructive re-introspection changed. The diff is null when
        the tools facet was never loaded — then only the count is a claim we
        can make.
      */}
      {refresh.isSuccess && refresh.data && (
        <div className="space-y-0.5 text-[10px] text-content-tertiary">
          <p>
            Re-introspected: {refresh.data.result.tool_count} tool
            {refresh.data.result.tool_count === 1 ? "" : "s"}
          </p>
          {refresh.data.added !== null &&
            refresh.data.removed !== null &&
            (refresh.data.added.length === 0 &&
            refresh.data.removed.length === 0 ? (
              <p>No tool changes.</p>
            ) : (
              <>
                {refresh.data.added.length > 0 && (
                  <p className="text-success-text">
                    +{refresh.data.added.length} added:{" "}
                    {refresh.data.added.join(", ")}
                  </p>
                )}
                {refresh.data.removed.length > 0 && (
                  <p className="text-warning-text">
                    −{refresh.data.removed.length} removed:{" "}
                    {refresh.data.removed.join(", ")}
                  </p>
                )}
              </>
            ))}
        </div>
      )}

      <ErrorNote error={refresh.error ?? unregister.error} />
    </div>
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
      <span className="w-[120px] shrink-0 text-content-tertiary">{label}</span>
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

function ServerEntry({ server }: { server: ServerContract }) {
  const [expanded, setExpanded] = useState(false);
  const { can } = usePermissions();
  const isOperator = can("platform:admin");
  const limits = useToolLimitEdits(isOperator);
  const serverLimit = limits.settings?.server_rate_limits?.[server.id];

  // The registry's own per-tool "Hide from agents", applied to every tool of
  // this server. An operator's list keeps withheld tools in it, so the counts
  // are the true ones. Same query the tools facet reads, so it is shared.
  const toolsQuery = useServerTools(isOperator ? server.id : null);
  const putOverride = usePutToolOverride();
  const [bulk, setBulk] = useState<{
    running: boolean;
    failed: number;
    attempted: number;
  } | null>(null);
  const operableTools = (toolsQuery.data?.tools ?? []).filter(
    (entry) => entry.curatable_by_me,
  );
  const hiddenTools = operableTools.filter(
    (entry) => entry.override?.hidden === true,
  );
  const allHidden =
    operableTools.length > 0 && hiddenTools.length === operableTools.length;

  // One PUT per tool that is not already in the target state, one at a time.
  // A failure does not stop the rest: the outcome is reported as a count and
  // the tools already changed stay changed.
  const setAllHidden = async (hidden: boolean) => {
    const targets = operableTools.filter(
      (entry) => (entry.override?.hidden === true) !== hidden,
    );
    let failed = 0;
    setBulk({ running: true, failed: 0, attempted: targets.length });
    for (const entry of targets) {
      try {
        await putOverride.mutateAsync({
          serverId: server.id,
          toolName: entry.definition.name,
          override: overrideWithHidden(entry.override, hidden),
        });
      } catch {
        failed += 1;
      }
    }
    setBulk({ running: false, failed, attempted: targets.length });
  };

  // The facet list, computed once from capability — the whole reason no row
  // below asks who the caller is.
  const facets = useMemo<Facet[]>(() => {
    const list: Facet[] = ["tools"];
    if (isOperator) list.push("operations");
    return list;
  }, [isOperator]);

  const [facet, setFacet] = useState<Facet>("tools");

  return (
    <div className="border-b border-border last:border-0">
      <button
        type="button"
        aria-expanded={expanded}
        className="w-full flex items-center gap-1.5 h-[28px] px-2 text-left hover:bg-muted/40"
        onClick={() => setExpanded(!expanded)}
      >
        {expanded ? (
          <ChevronDown className="h-[10px] w-[10px] shrink-0" />
        ) : (
          <ChevronRight className="h-[10px] w-[10px] shrink-0" />
        )}
        <Server className="h-[11px] w-[11px] text-primary-text shrink-0" />
        <span className="truncate flex-1 text-[11px] font-medium text-foreground">
          {server.name || server.id}
        </span>
        {hiddenTools.length > 0 && (
          <span
            className="inline-flex items-center gap-1 text-[9px] text-warning-text shrink-0"
            title="Tools withheld from agents by an operator"
          >
            <EyeOff className="h-[9px] w-[9px]" />
            {allHidden
              ? "all hidden"
              : `${hiddenTools.length} of ${operableTools.length} hidden`}
          </span>
        )}
        {serverLimit !== undefined && (
          <span
            className="text-[9px] text-primary-text shrink-0"
            title="Per-user rate limit for every tool on this server"
          >
            {limitBadge(serverLimit)}
          </span>
        )}
        <span className="text-[9px] text-content-tertiary shrink-0 tabular-nums">
          {server.tool_count} tool{server.tool_count === 1 ? "" : "s"}
        </span>
        <HealthPill status={server.health_status} />
      </button>

      {expanded && (
        <div className="bg-surface-accent/20">
          {isOperator && (
            <div className="px-2 pt-1.5 space-y-1 text-[10px]">
              {operableTools.length > 0 && (
                <div className="flex items-center gap-2">
                  {!allHidden && (
                    <button
                      type="button"
                      disabled={bulk?.running}
                      onClick={() => setAllHidden(true)}
                      className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
                    >
                      Hide all tools from agents
                    </button>
                  )}
                  {hiddenTools.length > 0 && (
                    <button
                      type="button"
                      disabled={bulk?.running}
                      onClick={() => setAllHidden(false)}
                      className="text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50"
                    >
                      Show all tools to agents
                    </button>
                  )}
                </div>
              )}
              {bulk && !bulk.running && bulk.failed > 0 && (
                <p role="alert" className="text-destructive-text">
                  {bulk.failed} of {bulk.attempted} tool
                  {bulk.attempted === 1 ? "" : "s"} could not be updated; the
                  rest were left as they are.
                </p>
              )}
              {limits.settings && (
                <RateLimitField
                  key={`${server.id}:${serverLimit ?? "default"}:${limits.settings.rate_limit_defaults.server}`}
                  label={`Rate limit for server ${server.id}`}
                  current={serverLimit}
                  defaultValue={limits.settings.rate_limit_defaults.server}
                  disabled={limits.isPending}
                  onSet={(value) => limits.setServerLimit(server.id, value)}
                  onReset={() => limits.setServerLimit(server.id, null)}
                />
              )}
              <ToolControlWriteNote error={limits.error} />
            </div>
          )}
          {facets.length > 1 && (
            <div className="flex gap-1 px-2 pt-1.5">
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
          )}

          {facet === "tools" ? (
            <ToolsFacet server={server} />
          ) : (
            <OperationsFacet serverId={server.id} enabled={isOperator} />
          )}
        </div>
      )}
    </div>
  );
}

/**
 * The scoping audit — GET /gateway/tools/audit/unscoped, per server.
 *
 * `enabled` gates the request exactly as on the operations facet: the endpoint
 * is not the caller's to read unless the facet was offered. Xylem gates the
 * route on platform admin (`require_platform_admin()`), so its own 403 is
 * surfaced verbatim rather than second-guessed here.
 */
function AuditFacet({ enabled }: { enabled: boolean }) {
  const { data, isLoading, error } = useUnscopedToolsAudit(enabled);

  if (isLoading) {
    return (
      <div className="flex h-16 items-center justify-center">
        <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
      </div>
    );
  }
  if (error) return <ErrorNote error={error} />;
  if (!data) return null;

  const entries = Object.entries(data.by_server);

  return (
    <div className="px-2 py-2 space-y-1.5 text-[10px]">
      <p className="text-content-secondary">
        {data.unscoped_count} of {data.total_tools} tools unscoped
      </p>
      {entries.length === 0 ? (
        <p className="text-content-tertiary">No unscoped tools.</p>
      ) : (
        entries.map(([serverId, tools]) => (
          <div key={serverId} className="flex gap-2">
            <span className="w-[140px] shrink-0 truncate font-medium text-content-secondary">
              {serverId}
            </span>
            <span className="w-[32px] shrink-0 tabular-nums text-content-tertiary">
              {tools.length}
            </span>
            <span className="flex-1 break-all text-content-tertiary">
              {tools.join(", ")}
            </span>
          </div>
        ))
      )}
    </div>
  );
}

type RegistryFacet = "servers" | "audit";

export function ServerExplorer({ title = "MCP servers" }: { title?: string }) {
  const {
    data,
    isLoading,
    error,
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage,
  } = useMcpServers();
  const servers = useMemo(
    () => data?.pages.flatMap((page) => page.items) ?? [],
    [data],
  );

  const { can } = usePermissions();
  const isOperator = can("platform:admin");

  // The same computed-facet pattern as ServerEntry, one level up: the audit
  // exists for an operator or it does not, and its component never asks.
  const facets = useMemo<RegistryFacet[]>(() => {
    const list: RegistryFacet[] = ["servers"];
    if (isOperator) list.push("audit");
    return list;
  }, [isOperator]);
  const [facet, setFacet] = useState<RegistryFacet>("servers");

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <div className="flex items-center h-[26px] px-2 border-b border-border shrink-0">
        <Server className="h-[10px] w-[10px] text-content-tertiary mr-1.5" />
        <span className="text-[10px] font-medium text-content-secondary">
          {title}
        </span>
        {facets.length > 1 && (
          <div className="flex gap-1 ml-2">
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
        )}
        {!isLoading && !error && (
          <span className="ml-auto text-[9px] text-content-tertiary">
            {servers.length} server{servers.length === 1 ? "" : "s"}
          </span>
        )}
      </div>

      <div className="flex-1 overflow-y-auto">
        {facet === "audit" ? (
          <AuditFacet enabled={isOperator} />
        ) : isLoading ? (
          <div className="flex h-20 items-center justify-center">
            <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
          </div>
        ) : error ? (
          // Surfaced, not swallowed. This used to resolve to [], so a 403 or a
          // Xylem outage was indistinguishable from an empty registry.
          <div className="flex flex-col items-center gap-1.5 py-10 px-4 text-center">
            <AlertTriangle className="h-4 w-4 text-destructive-text" />
            <p className="text-[11px] text-destructive-text">
              Could not load the MCP registry
            </p>
            <p className="text-[10px] text-content-tertiary">
              {(error as Error).message}
            </p>
          </div>
        ) : servers.length === 0 ? (
          <div className="flex flex-col items-center gap-1.5 py-10 text-content-tertiary">
            <Server className="h-4 w-4 opacity-50" />
            <p className="text-[11px]">No MCP servers registered.</p>
          </div>
        ) : (
          servers.map((server) => (
            <ServerEntry key={server.id} server={server} />
          ))
        )}
      </div>

      {facet === "servers" && hasNextPage && (
        <button
          onClick={() => fetchNextPage()}
          disabled={isFetchingNextPage}
          className="shrink-0 flex items-center justify-center gap-1 px-2 py-1 text-[10px] text-content-secondary border-t border-border hover:bg-muted/40 disabled:opacity-50"
        >
          {isFetchingNextPage && (
            <Loader2 className="h-3 w-3 animate-spin text-content-tertiary" />
          )}
          Load more ({servers.length} shown)
        </button>
      )}
    </div>
  );
}

/**
 * Viewport adapter for the platform-admin pane.
 *
 * The explorer takes no viewport state — it always shows the whole registry —
 * so this only adapts the signature. Registered as the `mcp-registry` viewport
 * with `scope: "platform"`, which is what keeps it out of the workspace shell
 * while the same component keeps serving `data-sources` there.
 */
export function ServerExplorerViewport(_props: ViewportProps) {
  return <ServerExplorer title="MCP Registry" />;
}
