'use client';

import React, { createContext, useContext, useState } from 'react';
import { cn } from '@/lib/utils';
import { BookOpen, ChevronDown, ChevronUp, Code2, Wrench } from 'lucide-react';
import { Markdown } from '@/components/ui/markdown';
import { getToolRenderer } from './tool-renderers/registry';
import {
  describeUIActionWithOutcome,
  parseUIActionArgs,
  parseUIActionResult,
  summariseUIActions,
} from '@/lib/utils/ui-action-describe';
import type { ToolActivityEvent } from '@/lib/services/streaming-types';

/**
 * Summarise a tool result into a short one-liner for the collapsed view.
 */
function summariseResult(result: unknown): string {
  if (result == null) return 'No result';

  if (typeof result === 'string') {
    return result;
  }

  if (typeof result === 'object' && result !== null) {
    const obj = result as Record<string, unknown>;

    // Content array format (e.g. calculator)
    if (Array.isArray(obj.content) && obj.content.length > 0) {
      const first = obj.content[0] as Record<string, unknown>;
      if (first?.text) return String(first.text);
    }

    // Error objects (only if error value is truthy)
    if (obj.error && obj.error !== null) return `Error: ${String(obj.error)}`;
    if (obj.error_message && obj.error_message !== null) return `Error: ${String(obj.error_message)}`;

    // Tool result format: {status, duration_ms, dataset_ref, error}
    if (obj.status === 'complete' || obj.status === 'COMPLETE') {
      const parts: string[] = [];
      if (obj.duration_ms != null) parts.push(`${obj.duration_ms}ms`);
      if (obj.dataset_ref) parts.push(String(obj.dataset_ref));
      if (obj.tools_discovered) {
        const tools = obj.tools_discovered as unknown[];
        parts.push(`${tools.length} tools`);
      }
      return parts.length > 0 ? parts.join(' · ') : 'Complete';
    }

    if (Array.isArray(obj.datasets)) return `${obj.datasets.length} datasets`;
    if (Array.isArray(obj.tools)) return `Found ${obj.tools.length} tools`;
    if (Array.isArray(obj.results)) return `${obj.results.length} results`;

    try {
      return JSON.stringify(result);
    } catch {
      return 'Result available';
    }
  }

  return String(result);
}

/** Humanise a snake_case tool name. */
function formatToolName(name: string): string {
  if (!name) return 'Tool';
  return name
    .split(/[_-]/)
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join('');
}

/**
 * Display label for a tool activity. The code-native agent runs everything
 * through `execute_python`, so the raw name is an unhelpful wall of
 * "ExecutePython". Each call carries a human-readable `description` arg (e.g.
 * "Search for NWS tools in the catalog") — prefer that so the viewer reads as
 * a narrative of what the agent did. Falls back to the humanised tool name.
 */
function toolLabel(activity: ToolActivityEvent): string {
  if (activity.tool_name?.endsWith('execute_python')) {
    const description = (activity.call?.tool_args as Record<string, unknown> | undefined)
      ?.description;
    if (typeof description === 'string' && description.trim()) {
      return description.trim();
    }
  }
  // The UIAction tool's raw name ("XylemWorkspaceUIAction") says nothing;
  // label it by what it did to the workspace.
  if (isUIActionTool(activity)) {
    return 'Adjusted the workspace';
  }
  if (isSkillActivation(activity)) {
    return skillLabel(activity);
  }
  if (activity.tool_name === 'spawn') {
    return spawnLabel(activity);
  }
  // A literal template variable ("$FUNCTION_NAME") is the model mis-emitting
  // its tool-call syntax, not a real tool — say so instead of title-casing it.
  if (isTemplateName(activity.tool_name)) {
    return 'Malformed tool call';
  }
  return formatToolName(activity.tool_name);
}

/**
 * How many subagents a `spawn` call fanned out, read off its `tasks` argument.
 * Tense follows the result so the card reads correctly mid-flight.
 *
 * The spawn card sits directly above the worker sections it produced, so a bare
 * "Spawn" would be the one card in that story saying nothing about what it did.
 */
function spawnLabel(activity: ToolActivityEvent): string {
  const tasks = (activity.call?.tool_args as Record<string, unknown> | undefined)?.tasks;
  const count = Array.isArray(tasks) ? tasks.length : 0;
  const verb = activity.result === null ? 'Spawning' : 'Spawned';
  if (count === 0) return `${verb} subagents`;
  return `${verb} ${count} subagent${count === 1 ? '' : 's'}`;
}

/** True when this activity is an execute_python sandbox step. */
function isSandboxStep(activity: ToolActivityEvent): boolean {
  return !!activity.tool_name?.endsWith('execute_python');
}

/** True when this activity is the workspace UIAction effect tool. */
function isUIActionTool(activity: ToolActivityEvent): boolean {
  return !!activity.tool_name?.endsWith('_UIAction');
}

/**
 * True when this activity is a skill activation — the Strands AgentSkills
 * plugin's `skills` tool. Matched exactly, not by suffix: a hypothetical
 * `list_skills` is a different tool and must not borrow this presentation.
 */
function isSkillActivation(activity: ToolActivityEvent): boolean {
  return activity.tool_name === 'skills';
}

interface SkillActivation {
  /** Skill the call asked for; null when the model omitted the argument. */
  name: string | null;
  /**
   * loading — no result yet;
   * missing — the plugin refused the name, and says which exist;
   * failed  — the call errored before/around the plugin (bad args, exception);
   * loaded  — the playbook arrived.
   */
  status: 'loading' | 'loaded' | 'missing' | 'failed';
  /** The playbook markdown, the refusal/error text, or null when there is none. */
  body: string | null;
}

/**
 * The plugin's refusal for a name it does not have, which arrives as an
 * ordinary success string. Anchored to the whole template rather than matched
 * on "Available skills:" anywhere in the text, so a playbook is free to discuss
 * skills without an activation of it reading as a refusal. The plugin's other
 * refusal — an absent `skill_name` — opens with "Error:" and is caught by
 * `isErrorResult`, so only one upstream template has to stay in step.
 */
const SKILL_REJECTION = /^Skill '.*' not found\. Available skills:/;

/** A skill that loaded but carries no instructions, so has nothing to show. */
const SKILL_EMPTY = /^Skill '.*' activated \(no instructions available\)\.?$/;

/**
 * Classify a skill activation from its call and result.
 *
 * Activating a skill returns the ENTIRE playbook — tens of KB of markdown — as
 * an ordinary tool result, which is why this is presented as a statement with
 * the body behind a disclosure rather than through the generic result path. The
 * skill's name lives in the call arguments, so classification needs the whole
 * activity, not just the result.
 *
 * Three replies have to be told apart, and none of them arrives as an error
 * shape: the stream flattens a tool result to its text and discards the status
 * that marked it.
 *
 * - `missing` — the plugin refused the name. Ordinary prose, so the generic
 *   `classifyError` scores it a pass; left alone it reads as a successful load.
 * - `failed` — the call errored around the plugin (an absent `skill_name`, an
 *   exception inside the tool), arriving as a bare "Error: ...". Skills bypass
 *   `classifyError` (see `tallyActivities`), so without this branch a hard
 *   failure would also read as a load.
 * - `loaded` — the playbook, or the instruction-less acknowledgement.
 */
function skillActivation(activity: ToolActivityEvent): SkillActivation {
  const raw = (activity.call?.tool_args as Record<string, unknown> | undefined)
    ?.skill_name;
  const name = typeof raw === 'string' && raw.trim() ? raw.trim() : null;

  if (activity.result === null) {
    return { name, status: 'loading', body: null };
  }
  const result = activity.result.result;
  const text = (typeof result === 'string' ? result : summariseResult(result)).trim();

  if (SKILL_REJECTION.test(text)) {
    return { name, status: 'missing', body: text || null };
  }
  if (isErrorResult(text)) {
    return { name, status: 'failed', body: text || null };
  }
  return {
    name,
    status: 'loaded',
    body: SKILL_EMPTY.test(text) ? null : text || null,
  };
}

/** One-line statement for a skill activation, in the right tense. */
function skillLabel(activity: ToolActivityEvent): string {
  const { name, status } = skillActivation(activity);
  const subject = name ? `${name} skill` : 'skill';
  if (status === 'loading') return `Loading ${subject}`;
  if (status === 'missing') return name ? `No ${subject} available` : 'Skill not found';
  if (status === 'failed') return `Failed to load ${subject}`;
  return `Loaded ${subject}`;
}

/** True when the activation did not deliver a playbook, for either reason. */
function isSkillFailure(activity: ToolActivityEvent): boolean {
  const { status } = skillActivation(activity);
  return status === 'missing' || status === 'failed';
}

/**
 * Header summary for an execute_python step: child-call count plus an
 * explicit failure count when any child (or the step itself) errored —
 * users must be able to see an unsuccessful attempt without expanding.
 */
function stepSummary(activity: ToolActivityEvent): string | null {
  const children = activity.children ?? [];
  const failed =
    children.filter(
      (c) => c.result !== null && classifyError(c.result.result) === 'execution',
    ).length +
    (activity.result !== null &&
    classifyError(activity.result.result) === 'execution'
      ? 1
      : 0);
  if (children.length === 0) {
    return failed > 0 ? 'failed' : null;
  }
  const base = `${children.length} tool call${children.length === 1 ? '' : 's'}`;
  return failed > 0 ? `${base}, ${failed} failed` : base;
}

/**
 * A tool name that looks like an unexpanded template variable (e.g. the model
 * emitting "$FUNCTION_NAME" literally). These are model errors, not tools —
 * flag them instead of rendering them as legitimate calls.
 */
function isTemplateName(name: string | undefined): boolean {
  return !!name && /^\$[A-Z_]+$/.test(name);
}

type ErrorKind = 'none' | 'validation' | 'handled' | 'execution';

const VALIDATION_PATTERNS = [
  'validation error',
  'field required',
  'input_type=',
  'type=missing',
  'type=string_type',
  'expected required',
  'invalid input',
];

const HANDLED_PATTERNS = [
  'already subscribed',
  'invocation_error',
  'schema_mismatch',
  'query_error',
  'dataset_not_found',
  'data_unavailable',
  'tool_not_found',
];

function classifyError(result: unknown): ErrorKind {
  const text = typeof result === 'string' ? result : JSON.stringify(result || '');
  const lower = text.toLowerCase();

  if (!isErrorResult(result)) return 'none';

  for (const pattern of VALIDATION_PATTERNS) {
    if (lower.includes(pattern)) return 'validation';
  }

  for (const pattern of HANDLED_PATTERNS) {
    if (lower.includes(pattern)) return 'handled';
  }

  return 'execution';
}

function isErrorResult(result: unknown): boolean {
  if (typeof result === 'string') {
    try {
      const parsed = JSON.parse(result);
      return isErrorResult(parsed);
    } catch {
      const l = result.toLowerCase().trimStart();
      return (
        l.startsWith('error') ||
        l.startsWith('exception') ||
        l.startsWith('traceback')
      );
    }
  }
  if (typeof result === 'object' && result !== null) {
    const obj = result as Record<string, unknown>;
    // MCP tool errors arrive as {text: "Error executing tool X: ..."} — the
    // dominant failure shape on the stream. Without this branch they were
    // classified as successes.
    if (typeof obj.text === 'string') {
      const l = obj.text.toLowerCase().trimStart();
      if (l.startsWith('error') || l.startsWith('exception') || l.startsWith('traceback')) {
        return true;
      }
    }
    return (
      (obj.error != null && obj.error !== '' && obj.error !== false) ||
      (obj.errorType != null && obj.errorType !== '') ||
      (obj.error_type != null && obj.error_type !== '') ||
      (obj.exception != null && obj.exception !== '') ||
      (obj.error_message != null && obj.error_message !== '') ||
      obj.status === 'error' ||
      obj.status === 'failed'
    );
  }
  return false;
}

// --- Grouped disclosure (multiple tool activities) ---

/**
 * Flat success/failure/running tallies over a set of activities INCLUDING
 * their nested SDK children — the top-line rollup users see collapsed.
 *
 * "Running" requires the stream to still be live: an activity whose return
 * never arrived (dropped event, agent moved on) must not pulse forever once
 * the generation has ended — after that it counts as `incomplete`.
 */
interface ActivityStats {
  succeeded: number;
  failed: number;
  running: number;
  incomplete: number;
  softRecovered: number;
}

function tallyActivities(
  activities: ToolActivityEvent[],
  isStreaming: boolean,
): ActivityStats {
  const stats: ActivityStats = {
    succeeded: 0,
    failed: 0,
    running: 0,
    incomplete: 0,
    softRecovered: 0,
  };
  const visit = (a: ToolActivityEvent) => {
    if (a.result === null) {
      if (isStreaming) stats.running += 1;
      else stats.incomplete += 1;
    } else if (isSkillActivation(a)) {
      // Skills classify themselves: a refusal is prose that classifyError reads
      // as a pass, which would tally a failed activation green.
      if (isSkillFailure(a)) stats.failed += 1;
      else stats.succeeded += 1;
    } else {
      const kind = classifyError(a.result.result);
      if (kind === 'execution') stats.failed += 1;
      else if (kind === 'validation' || kind === 'handled') stats.softRecovered += 1;
      else stats.succeeded += 1;
    }
    (a.children ?? []).forEach(visit);
  };
  activities.forEach(visit);
  return stats;
}

/**
 * Whether the parent message is still streaming. Consumed by nested rows so
 * an activity whose return never arrived stops pulsing "Running..." once the
 * generation has ended (it will never resolve — the chat moved on).
 */
const StreamLiveContext = createContext(false);

/** Row-level status for an unresolved activity, stream-aware. */
function pendingLabel(isLive: boolean): string {
  return isLive ? 'Running...' : 'No result';
}

/**
 * Compact status tallies for the collapsed header.
 *
 * Visibility rule (deterministic, time-stable): show the tallies whenever
 * the group tracks MORE THAN ONE call, or anything non-successful exists.
 * The count must never change shape as a function of the outcome or of
 * when you look — a card streaming "3 ok · 1 running" keeps "4 ok" after
 * completion rather than blinking to nothing, and a reloaded historic
 * message shows the same chips a live one would. Only a single uniformly
 * successful call stays quiet (its summary line already says everything).
 */
const ActivityStatsBadges: React.FC<{ stats: ActivityStats }> = ({ stats }) => {
  const total =
    stats.succeeded + stats.failed + stats.running + stats.incomplete + stats.softRecovered;
  const hasNonSuccess =
    stats.failed > 0 || stats.incomplete > 0 || stats.running > 0;
  if (total <= 1 && !hasNonSuccess) {
    return null;
  }
  return (
    <span className="flex items-center gap-1 flex-shrink-0">
      {stats.succeeded > 0 && (
        <span className="text-[9px] px-1.5 py-0.5 rounded bg-success/10 text-success-text font-medium">
          {stats.succeeded} ok
        </span>
      )}
      {stats.softRecovered > 0 && (
        <span className="text-[9px] px-1.5 py-0.5 rounded bg-amber-400/10 text-amber-600 font-medium">
          {stats.softRecovered} retried
        </span>
      )}
      {stats.failed > 0 && (
        <span className="text-[9px] px-1.5 py-0.5 rounded bg-error/10 text-error-text font-medium">
          {stats.failed} failed
        </span>
      )}
      {stats.incomplete > 0 && (
        <span className="text-[9px] px-1.5 py-0.5 rounded bg-muted text-content-tertiary font-medium">
          {stats.incomplete} no result
        </span>
      )}
      {stats.running > 0 && (
        <span className="text-[9px] px-1.5 py-0.5 rounded bg-accent/10 text-primary-text font-medium">
          {stats.running} running
        </span>
      )}
    </span>
  );
};

interface ToolActivityGroupProps {
  activities: ToolActivityEvent[];
  isLatest?: boolean;
  /** Whether the parent message is still streaming. When false, unresolved
   * activities render as incomplete instead of pulsing "running" forever. */
  isStreaming?: boolean;
  className?: string;
}

export const ToolActivityGroupRenderer: React.FC<ToolActivityGroupProps> = ({
  activities,
  isLatest = false,
  isStreaming = false,
  className = '',
}) => {
  const stats = tallyActivities(activities, isStreaming);
  const hasExecutionError = stats.failed > 0;
  const hasSoftError = stats.softRecovered > 0;
  // "Done" for display purposes: nothing is actively running. Incomplete
  // activities on an ended stream are settled (they'll never resolve).
  const allDone = stats.running === 0;

  // For single-tool groups, show inline summary in the header only if it fits one line
  const singleActivity = activities.length === 1 ? activities[0] : null;
  const singleIsStep = !!singleActivity && isSandboxStep(singleActivity);
  const singleIsUIAction = !!singleActivity && isUIActionTool(singleActivity);
  const singleIsSkill = !!singleActivity && isSkillActivation(singleActivity);

  // Auto-expand while running; collapse once done (long results). Skills need
  // no exemption: resolved they are `allDone`, unresolved they have no body.
  const [manualOverride, setManualOverride] = useState<boolean | null>(null);
  const isExpanded = manualOverride !== null ? manualOverride : !allDone;

  const singleRenderer = singleActivity?.result && !singleIsStep && !singleIsUIAction && !singleIsSkill
    ? getToolRenderer(singleActivity.tool_name, singleActivity.result.result)
    : null;
  const singleSummaryRaw = singleActivity
    ? singleIsStep
      ? stepSummary(singleActivity)
      : singleIsUIAction
        ? summariseUIActions(
            parseUIActionArgs(singleActivity.call?.tool_args),
            parseUIActionResult(singleActivity.result?.result),
          )
        : singleIsSkill
          ? // The label already says what loaded.
            null
          : singleRenderer
            ? singleRenderer.summary(singleActivity.tool_name, singleActivity.result?.result)
            : singleActivity.result
              ? summariseResult(singleActivity.result.result)
              : pendingLabel(isStreaming)
    : null;
  const summaryIsCompact = singleSummaryRaw != null && !singleSummaryRaw.includes('\n') && singleSummaryRaw.length <= 80;
  const singleSummary = summaryIsCompact ? singleSummaryRaw : null;

  const hasDetail = (() => {
    if (!singleActivity) return true; // Multi-tool always has details
    if (singleIsStep) return true; // Work steps always expand (code + children)
    if (singleIsSkill) return skillActivation(singleActivity).body !== null;
    if (singleIsUIAction) {
      // Expandable when there are more actions than the one-line summary
      // shows, or when any action was rejected server-side — a lone rejection
      // must be inspectable, not hidden behind a success-looking header.
      if (parseUIActionArgs(singleActivity.call?.tool_args).length > 2) return true;
      return parseUIActionResult(singleActivity.result?.result).some(
        (o) => o.status === 'rejected',
      );
    }
    if (!singleActivity.result) return false;
    if (!summaryIsCompact) return true;
    const rawResult = singleActivity.result.result;
    if (singleRenderer) {
      return singleRenderer.detail(singleActivity.tool_name, rawResult) !== null;
    }
    const summaryText = summariseResult(rawResult);
    return formatResultAsMarkdown(summaryText) !== null;
  })();

  const label = singleActivity
    ? toolLabel(singleActivity)
    : `Used ${activities.length} tools`;

  return (
    <StreamLiveContext.Provider value={isStreaming}>
    <div
      className={cn(
        'rounded-lg border transition-colors overflow-hidden min-w-0',
        'bg-card border-subtle',
        hasExecutionError && 'border-error/40',
        hasSoftError && !hasExecutionError && 'border-amber-400/40',
        isLatest && !hasExecutionError && !hasSoftError && 'border-medium',
        className,
      )}
    >
      <button
        type="button"
        onClick={() => hasDetail && setManualOverride(isExpanded ? false : true)}
        className={cn(
          'flex w-full items-center gap-2 px-3 py-2 text-xs',
          hasDetail && 'hover:bg-surface-tertiary/50 cursor-pointer',
          'transition-colors rounded-lg select-none',
        )}
      >
        {!allDone ? (
          <span className="relative flex h-3.5 w-3.5 items-center justify-center flex-shrink-0">
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-accent opacity-40" />
            <span className="relative inline-flex h-2 w-2 rounded-full bg-accent" />
          </span>
        ) : singleIsSkill ? (
          <BookOpen className="h-3.5 w-3.5 text-content-tertiary flex-shrink-0" />
        ) : (
          <Wrench className="h-3.5 w-3.5 text-content-tertiary flex-shrink-0" />
        )}

        <span className="text-content-secondary font-medium">{label}</span>

        {/* Outcome metrics — legible while collapsed. Proportional, not
            binary: "12 ✓ · 1 ✗" reads very differently from a lone "failed"
            badge when most of the work succeeded. Only shown when there is
            something beyond uniform success to report. */}
        <ActivityStatsBadges stats={stats} />

        {singleSummary && allDone && (
          <span className="text-content-tertiary break-all">
            — {singleSummary}
          </span>
        )}

        <span className="flex-grow" />

        {hasDetail && (
          isExpanded ? (
            <ChevronUp className="h-3.5 w-3.5 text-content-tertiary flex-shrink-0" />
          ) : (
            <ChevronDown className="h-3.5 w-3.5 text-content-tertiary flex-shrink-0" />
          )
        )}
      </button>

      {/* Expanded: detail content (skip empty container when a single plain
          tool has no result yet — a work step shows its children live) */}
      {isExpanded &&
        !(singleActivity && !singleIsStep && singleActivity.result === null) && (
        <div className="px-3 pb-2.5 pt-0.5 space-y-1 overflow-hidden">
          {singleActivity ? (
            singleIsStep ? (
              <WorkStepDetail activity={singleActivity} />
            ) : singleIsUIAction ? (
              <UIActionDetail activity={singleActivity} />
            ) : singleIsSkill ? (
              <SkillDetail activity={singleActivity} />
            ) : (
              <ToolLineItemDetail activity={singleActivity} />
            )
          ) : (
            activities.map((activity) =>
              isSandboxStep(activity) ? (
                <WorkStepLineItem key={activity.tool_id} activity={activity} />
              ) : (
                <ToolLineItem key={activity.tool_id} activity={activity} />
              ),
            )
          )}
        </div>
      )}
    </div>
    </StreamLiveContext.Provider>
  );
};

// --- Work step (execute_python) detail: children + code + output ---------

/**
 * Strip stdout lines that merely re-quote what the nested tool rows already
 * show: WorkspaceObject reprs and preview dumps. The step's own prints (the
 * agent's computed values) stay. When children exist, this keeps the card
 * from saying the same thing three times (code → child rows → stdout).
 */
function dedupedStepOutput(activity: ToolActivityEvent): string | null {
  const raw = activity.result?.result;
  if (typeof raw !== 'string' || !raw.trim()) return null;
  if (!activity.children?.length) return raw.trim();

  const lines = raw.split('\n');
  const kept: string[] = [];
  let skippingPreview = false;
  for (const line of lines) {
    // WorkspaceObject repr — the child row already shows the compact ref.
    if (/^<WorkspaceObject\b/.test(line.trim())) continue;
    // Preview blocks are dataframe dumps of a child call's result.
    if (/^\s*(Preview|Total rows)\b/.test(line) || /^\{'text':/.test(line.trim())) {
      skippingPreview = true;
      continue;
    }
    if (skippingPreview) {
      // A blank line ends a preview block; table rows/continuation stay skipped.
      if (line.trim() === '') skippingPreview = false;
      continue;
    }
    kept.push(line);
  }
  const out = kept.join('\n').replace(/\n{3,}/g, '\n\n').trim();
  return out || null;
}

const WorkStepChildRow: React.FC<{ child: ToolActivityEvent }> = ({ child }) => {
  const [expanded, setExpanded] = useState(false);
  const isLive = useContext(StreamLiveContext);
  const hasResult = child.result !== null;
  const rawResult = hasResult ? child.result!.result : null;
  const renderer = hasResult ? getToolRenderer(child.tool_name, rawResult) : null;
  const errorKind = hasResult && !renderer ? classifyError(rawResult) : 'none';
  const isError = errorKind === 'execution';
  const isSoftError = errorKind === 'validation' || errorKind === 'handled';
  const summary = renderer
    ? renderer.summary(child.tool_name, rawResult)
    : hasResult
      ? summariseResult(rawResult)
      : pendingLabel(isLive);
  const compact = summary && !summary.includes('\n') && summary.length <= 100
    ? summary
    : null;
  const detail = (() => {
    if (!hasResult) return null;
    if (renderer) return renderer.detail(child.tool_name, rawResult);
    const md = formatResultAsMarkdown(summariseResult(rawResult));
    if (md) return <Markdown content={md} />;
    if (!compact) {
      return (
        <div className="whitespace-pre-wrap break-all max-h-[200px] overflow-auto">
          {summary}
        </div>
      );
    }
    return null;
  })();

  return (
    <div className="text-xs py-0.5 min-w-0">
      <div
        className={cn('flex items-start gap-2 min-w-0', detail && 'cursor-pointer')}
        onClick={() => detail && setExpanded(!expanded)}
      >
        <span
          className={cn(
            'mt-1.5 h-1.5 w-1.5 rounded-full flex-shrink-0',
            isSoftError ? 'bg-amber-400' :
            isError ? 'bg-error' :
            hasResult ? 'bg-content-tertiary' :
            isLive ? 'bg-accent animate-pulse' : 'bg-content-tertiary/50',
          )}
        />
        <div className="min-w-0 flex-1">
          <span className="font-medium text-content-primary">
            {formatToolName(child.tool_name)}
          </span>
          {(compact || !hasResult) && (
            <span
              className={cn(
                'text-content-tertiary break-all',
                isSoftError && 'text-amber-600',
                isError && 'text-error-text',
              )}
            >
              {' — '}
              {compact ?? pendingLabel(isLive)}
            </span>
          )}
        </div>
        {detail && (
          <span className="text-content-tertiary mt-0.5 flex-shrink-0">
            {expanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
          </span>
        )}
      </div>
      {expanded && detail && (
        <div className={cn('ml-4 mt-1 text-[11px]', isError && 'text-error-text')}>
          {detail}
        </div>
      )}
    </div>
  );
};

/**
 * Expanded body of an execute_python work step: the nested SDK calls the
 * code made (one row each), the code itself behind a disclosure, and the
 * step's own stdout with child-duplicated content stripped.
 */
const WorkStepDetail: React.FC<{ activity: ToolActivityEvent }> = ({ activity }) => {
  const [showCode, setShowCode] = useState(false);
  const isLive = useContext(StreamLiveContext);
  const code = (activity.call?.tool_args as Record<string, unknown> | undefined)?.code;
  const children = activity.children ?? [];
  const output = dedupedStepOutput(activity);
  const outputIsError =
    activity.result !== null && classifyError(activity.result.result) !== 'none';

  return (
    <div className="space-y-1.5 min-w-0">
      {children.length > 0 && (
        <div>
          {children.map((child) => (
            <WorkStepChildRow key={child.tool_id} child={child} />
          ))}
        </div>
      )}

      {typeof code === 'string' && code.trim() && (
        <div>
          <button
            type="button"
            onClick={() => setShowCode(!showCode)}
            className="flex items-center gap-1.5 text-[10px] text-content-tertiary hover:text-content-secondary transition-colors select-none"
          >
            <Code2 className="h-3 w-3" />
            {showCode ? 'Hide code' : 'Show code'}
          </button>
          {showCode && (
            <div className="mt-1 text-[11px] [&_pre]:max-h-[300px] [&_pre]:overflow-auto">
              <Markdown content={'```python\n' + code.trim() + '\n```'} />
            </div>
          )}
        </div>
      )}

      {output && (
        <div
          className={cn(
            'text-[11px] text-content-secondary whitespace-pre-wrap break-all max-h-[200px] overflow-auto',
            outputIsError && 'text-error-text',
          )}
        >
          {output}
        </div>
      )}
      {!activity.result && children.length === 0 && (
        <div className="text-[11px] text-content-tertiary">
          {pendingLabel(isLive)}
        </div>
      )}
    </div>
  );
};

/** Work step rendered as a line item inside a multi-activity group. */
const WorkStepLineItem: React.FC<{ activity: ToolActivityEvent }> = ({ activity }) => {
  const [expanded, setExpanded] = useState(false);
  const isLive = useContext(StreamLiveContext);
  const done =
    activity.result !== null &&
    (activity.children ?? []).every((c) => c.result !== null);
  const summary = stepSummary(activity);
  const hasFailure = !!summary && summary.includes('failed');

  return (
    <div className="text-xs py-0.5 min-w-0">
      <div
        className="flex items-start gap-2 min-w-0 cursor-pointer"
        onClick={() => setExpanded(!expanded)}
      >
        <span
          className={cn(
            'mt-1.5 h-1.5 w-1.5 rounded-full flex-shrink-0',
            hasFailure ? 'bg-error' :
            done ? 'bg-content-tertiary' :
            isLive ? 'bg-accent animate-pulse' : 'bg-content-tertiary/50',
          )}
        />
        <div className="min-w-0 flex-1">
          <span className="font-medium text-content-primary">
            {toolLabel(activity)}
          </span>
          {summary && (
            <span className={cn('text-content-tertiary', hasFailure && 'text-error-text')}>
              {' — '}
              {summary}
            </span>
          )}
        </div>
        <span className="text-content-tertiary mt-0.5 flex-shrink-0">
          {expanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
        </span>
      </div>
      {expanded && (
        <div className="ml-4 mt-1">
          <WorkStepDetail activity={activity} />
        </div>
      )}
    </div>
  );
};

// --- Skill detail: the activated playbook, rendered ---------------------

/**
 * Expanded body of a skill activation: the playbook as rendered markdown,
 * scroll-capped so a long one can't run away with the transcript. A rejected
 * activation shows the plugin's reason as plain text instead.
 */
const SkillDetail: React.FC<{ activity: ToolActivityEvent }> = ({ activity }) => {
  const { status, body } = skillActivation(activity);
  if (!body) return null;
  if (status === 'missing' || status === 'failed') {
    return (
      <div className="text-[11px] text-error-text whitespace-pre-wrap break-words">
        {body}
      </div>
    );
  }
  return (
    <div className="text-[11px] max-h-[320px] overflow-auto [&_pre]:max-h-[200px] [&_pre]:overflow-auto">
      <Markdown content={body} />
    </div>
  );
};

// --- UIAction detail: one line per workspace change --------------------

const UIActionDetail: React.FC<{ activity: ToolActivityEvent }> = ({ activity }) => {
  const actions = parseUIActionArgs(activity.call?.tool_args);
  if (actions.length === 0) return null;
  const byIndex = new Map(
    parseUIActionResult(activity.result?.result).map((o) => [o.index, o]),
  );
  return (
    <div className="space-y-0.5">
      {actions.map((a, i) => {
        const outcome = byIndex.get(i + 1);
        const rejected = outcome?.status === 'rejected';
        return (
          <div key={`${a.action}-${i}`} className="flex items-start gap-2 text-xs py-0.5">
            <span
              className={cn(
                'mt-1.5 h-1.5 w-1.5 rounded-full flex-shrink-0',
                rejected ? 'bg-error' : 'bg-content-tertiary',
              )}
            />
            <span className={cn('text-content-secondary', rejected && 'text-error-text')}>
              {describeUIActionWithOutcome(a, outcome)}
            </span>
          </div>
        );
      })}
    </div>
  );
};

// --- Detail-only view for single-tool expanded state (no name/summary duplication) ---

const ToolLineItemDetail: React.FC<{ activity: ToolActivityEvent }> = ({ activity }) => {
  const hasResult = activity.result !== null;
  if (!hasResult) return null;
  const rawResult = activity.result!.result;
  const renderer = getToolRenderer(activity.tool_name, rawResult);
  const summary = summariseResult(rawResult);
  const markdown = !renderer ? formatResultAsMarkdown(summary) : null;
  const errorKind = classifyError(rawResult);
  const isError = errorKind !== 'none';

  if (renderer) {
    return <>{renderer.detail(activity.tool_name, rawResult)}</>;
  }
  if (markdown) {
    return (
      <div className={cn('text-[11px] [&_pre]:max-h-[200px] [&_pre]:overflow-auto', isError && 'text-error-text')}>
        <Markdown content={markdown} />
      </div>
    );
  }
  // Show plain text summary when it's too long to fit inline in the header
  if (summary && summary.length > 80) {
    return (
      <div className={cn('text-[11px] text-content-secondary whitespace-pre-wrap break-all max-h-[200px] overflow-auto', isError && 'text-error-text')}>
        {summary}
      </div>
    );
  }
  return null;
};

// --- Single tool line item inside the disclosure ---

function formatResultAsMarkdown(text: string): string | null {
  const trimmed = text.trimStart();
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      const parsed = JSON.parse(trimmed);
      return '```json\n' + JSON.stringify(parsed, null, 2) + '\n```';
    } catch {
      return null;
    }
  }
  return null;
}

const ToolLineItem: React.FC<{ activity: ToolActivityEvent }> = ({ activity }) => {
  const [expanded, setExpanded] = useState(false);
  const isLive = useContext(StreamLiveContext);
  const hasResult = activity.result !== null;
  const isUIAction = isUIActionTool(activity);
  const isSkill = isSkillActivation(activity);
  const rawResult = hasResult ? activity.result!.result : null;
  const renderer = hasResult && !isUIAction && !isSkill
    ? getToolRenderer(activity.tool_name, rawResult)
    : null;
  const errorKind =
    hasResult && !renderer && !isSkill ? classifyError(rawResult) : 'none';
  // Skills classify themselves, so the row's dot still reddens for a failure.
  const isError =
    errorKind === 'execution' || (isSkill && hasResult && isSkillFailure(activity));
  const isSoftError = errorKind === 'validation' || errorKind === 'handled';
  const summary = isSkill
    ? null
    : isUIAction
      ? summariseUIActions(
          parseUIActionArgs(activity.call?.tool_args),
          parseUIActionResult(rawResult),
        )
      : renderer
        ? renderer.summary(activity.tool_name, rawResult)
        : hasResult ? summariseResult(rawResult) : pendingLabel(isLive);
  const markdown = !renderer && !isUIAction && summary !== null
    ? formatResultAsMarkdown(summary)
    : null;
  const skillBody = isSkill ? skillActivation(activity).body : null;
  const canExpand = isSkill ? skillBody !== null : hasResult;

  return (
    <div className="text-xs py-0.5 min-w-0">
      <div
        className={cn('flex items-start gap-2 min-w-0', canExpand && 'cursor-pointer')}
        onClick={() => canExpand && setExpanded(!expanded)}
      >
        <span
          className={cn(
            'mt-1.5 h-1.5 w-1.5 rounded-full flex-shrink-0',
            isSoftError ? 'bg-amber-400' :
            isError ? 'bg-error' :
            hasResult ? 'bg-content-tertiary' :
            isLive ? 'bg-accent animate-pulse' : 'bg-content-tertiary/50',
          )}
        />

        <div className="min-w-0 flex-1">
          <span className="font-medium text-content-primary">
            {toolLabel(activity)}
          </span>
          {isSoftError && (
            <span className="text-[9px] ml-1 px-1 py-0.5 rounded bg-amber-400/10 text-amber-600">
              retrying
            </span>
          )}
          {summary !== null && (
            <span className={cn(
              'text-content-tertiary break-all',
              isSoftError && 'text-amber-600',
              isError && !isSoftError && 'text-error-text',
            )}>
              {' \u2014 '}
              {summary}
            </span>
          )}
        </div>

        {canExpand && (
          <span className="text-content-tertiary mt-0.5 flex-shrink-0">
            {expanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
          </span>
        )}
      </div>

      {expanded && canExpand && (
        <div className="ml-4">
          {isSkill ? (
            <SkillDetail activity={activity} />
          ) : isUIAction ? (
            <UIActionDetail activity={activity} />
          ) : renderer ? (
            renderer.detail(activity.tool_name, rawResult)
          ) : markdown ? (
            <div className={cn('mt-1 text-[11px] [&_pre]:max-h-[200px] [&_pre]:overflow-auto', isError && 'text-error-text')}>
              <Markdown content={markdown} />
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
};

// --- Default export (single activity, also handles grouped via events prop) ---

interface ToolActivityRendererProps {
  event: ToolActivityEvent;
  events?: ToolActivityEvent[];
  isLatest?: boolean;
  isStreaming?: boolean;
  className?: string;
  isGrouped?: boolean;
}

const ToolActivityEventRenderer: React.FC<ToolActivityRendererProps> = ({
  event,
  events,
  isLatest = false,
  isStreaming = false,
  className = '',
  isGrouped = false,
}) => {
  const activities = isGrouped && events && events.length > 0 ? events : [event];

  return (
    <ToolActivityGroupRenderer
      activities={activities}
      isLatest={isLatest}
      isStreaming={isStreaming}
      className={className}
    />
  );
};

ToolActivityEventRenderer.displayName = 'ToolActivityEventRenderer';

export default ToolActivityEventRenderer;
