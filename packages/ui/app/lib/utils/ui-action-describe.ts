/**
 * Human descriptions for agent-driven UI actions.
 *
 * The UIAction tool's payload is a JSON string of `{action, ...params}`
 * commands — without translation the chat renders an opaque
 * "XylemWorkspaceUIAction — " card and the user can't tell what the agent
 * just did to their workspace.
 *
 * The tool result is a per-item report (Xylem validates dataset-bearing
 * actions server-side): a header line plus one numbered line per action,
 * either "N. <action> — UI action requested." or
 * "N. <action> — REJECTED: <reason>". `parseUIActionResult` turns that back
 * into structured outcomes so a rejection (e.g. a non-spatial dataset) is
 * visible in the trace rather than narrated as if it succeeded.
 */

import { VIEWPORT_LABELS } from '@/lib/types/viewport-types';

export interface ParsedUIAction {
  action: string;
  params: Record<string, unknown>;
}

/** Server-side validation outcome for a single action, by input order. */
export interface UIActionOutcome {
  /** 1-based position matching the request's action array. */
  index: number;
  status: 'requested' | 'rejected';
  /** Populated when status is 'rejected'. */
  reason?: string;
}

/**
 * Parse the UIAction tool's `actions` argument. Accepts the JSON-string
 * form the model emits and an already-parsed array.
 */
export function parseUIActionArgs(toolArgs: unknown): ParsedUIAction[] {
  if (!toolArgs || typeof toolArgs !== 'object') return [];
  const raw = (toolArgs as Record<string, unknown>).actions;
  let list: unknown = raw;
  if (typeof raw === 'string') {
    try {
      list = JSON.parse(raw);
    } catch {
      return [];
    }
  }
  if (!Array.isArray(list)) return [];
  return list
    .filter((a): a is Record<string, unknown> => !!a && typeof a === 'object')
    .map((a) => {
      const { action, ...params } = a;
      return { action: String(action ?? ''), params };
    })
    .filter((a) => a.action);
}

/** One human-readable line for a single UI action. */
export function describeUIAction(action: string, params: Record<string, unknown>): string {
  const str = (key: string) => {
    const v = params[key];
    return v == null ? '' : String(v);
  };
  switch (action) {
    case 'set_active_dataset':
      return `Activated dataset ${str('dataset_id') || '(unknown)'}`;
    case 'open_dataset':
      return `Opened dataset ${str('dataset_id') || '(unknown)'} in the explorer`;
    case 'open_document': {
      const blocks = Array.isArray(params.block_ids) ? params.block_ids.length : 0;
      const page = str('page');
      return (
        `Opened document ${str('document_id') || '(unknown)'}` +
        (page ? ` on page ${page}` : '') +
        (blocks ? ` with ${blocks} block${blocks === 1 ? '' : 's'} outlined` : '')
      );
    }
    case 'fit_to_data':
      return 'Fit the map to the data';
    case 'fit_to_bounds':
      return 'Framed the map on the relevant area';
    case 'set_map_view': {
      const lon = str('longitude');
      const lat = str('latitude');
      const zoom = str('zoom');
      return lon && lat
        ? `Moved the map to ${lat}, ${lon}${zoom ? ` (zoom ${zoom})` : ''}`
        : 'Moved the map view';
    }
    case 'set_layer_style': {
      const layer = str('dataset_id') || 'the layer';
      const parts: string[] = [];
      if (str('style')) parts.push(`as ${str('style')}`);
      if (str('color_field')) parts.push(`colored by ${str('color_field')}`);
      if (str('color')) parts.push(`in ${str('color')}`);
      if (params.opacity !== undefined) parts.push(`at ${Math.round(Number(params.opacity) * 100)}% opacity`);
      if (params.width !== undefined) parts.push(`${str('width')}px wide`);
      if (str('label_field')) parts.push(`labelled by ${str('label_field')}`);
      return parts.length ? `Styled ${layer} ${parts.join(', ')}` : `Styled ${layer}`;
    }
    case 'set_layer_visibility':
      return `${params.visible === false ? 'Hid' : 'Showed'} ${str('dataset_id') || 'a layer'} on the map`;
    case 'remove_layer':
      return `Removed ${str('dataset_id') || 'a layer'} from the map`;
    case 'hide_other_layers':
      return `Hid every map layer except ${str('dataset_id') || 'one'}`;
    case 'clear_layers':
      return str('keep_dataset_id')
        ? `Cleared the map except ${str('keep_dataset_id')}`
        : 'Cleared every map layer';
    case 'filter_dataset':
      return `Filtered ${str('dataset_id') || 'the dataset'} on ${str('column') || 'a column'}`;
    case 'set_temporal_range':
      return `Set the time range to ${str('start')} – ${str('end')}`;
    case 'select_features':
      return 'Selected features';
    case 'clear_selection':
      return 'Cleared the selection';
    case 'draw_annotation':
      return `Drew a ${str('shape_type') || 'shape'} on the map${params.label ? ` (“${str('label')}”)` : ''}`;
    case 'open_viewport':
    case 'ensure_viewport': {
      const type = str('viewport_type');
      const label = (VIEWPORT_LABELS as Record<string, string>)[type] ?? type;
      return `Opened the ${label || 'requested'} viewport`;
    }
    case 'close_viewport': {
      const type = str('viewport_type');
      const label = (VIEWPORT_LABELS as Record<string, string>)[type] ?? type;
      return `Closed the ${label || 'requested'} viewport`;
    }
    case 'open_plan':
      return `Opened plan ${str('plan_id')}`;
    case 'open_alert':
      return `Opened alert ${str('alert_id')}`;
    case 'open_chat':
      return 'Switched the chat viewport';
    case 'load_layout':
      return `Loaded the ${str('preset') || 'requested'} layout`;
    case 'refresh_datasets':
      return 'Refreshed the dataset list';
    case 'batch':
      return 'Applied several UI changes';
    default:
      return `UI action: ${action}`;
  }
}

/**
 * Extract the raw report text from a UIAction tool result. The result may be
 * the plain string Xylem returns, or the MCP `{content: [{text}]}` envelope.
 * Returns null when there is no usable text (e.g. result not yet available).
 */
function uiActionResultText(result: unknown): string | null {
  if (typeof result === 'string') return result;
  if (result && typeof result === 'object') {
    const content = (result as Record<string, unknown>).content;
    if (Array.isArray(content)) {
      const text = content
        .map((c) => (c && typeof c === 'object' ? (c as Record<string, unknown>).text : undefined))
        .filter((t): t is string => typeof t === 'string')
        .join('\n');
      if (text) return text;
    }
    const text = (result as Record<string, unknown>).text;
    if (typeof text === 'string') return text;
  }
  return null;
}

// "1. set_active_dataset — UI action requested." /
// "2. filter_dataset — REJECTED: <reason>" / "3. REJECTED: <reason>".
// The em dash and action name are optional so malformed-item lines
// ("N. REJECTED: ...") still parse.
const OUTCOME_LINE = /^\s*(\d+)\.\s*(?:.+?\s+—\s+)?(REJECTED:\s*(.+)|.*\bUI action requested\b.*)$/;

/**
 * Parse Xylem's per-item UIAction report into structured outcomes keyed by
 * input-order index. Returns an empty array when the result is absent or is a
 * whole-batch error (no per-item lines) — callers fall back to request args.
 */
export function parseUIActionResult(result: unknown): UIActionOutcome[] {
  const text = uiActionResultText(result);
  if (!text) return [];
  const outcomes: UIActionOutcome[] = [];
  for (const line of text.split('\n')) {
    const m = OUTCOME_LINE.exec(line);
    if (!m) continue;
    const index = Number(m[1]);
    if (m[3] != null) {
      outcomes.push({ index, status: 'rejected', reason: m[3].trim() });
    } else {
      outcomes.push({ index, status: 'requested' });
    }
  }
  return outcomes;
}

/** One human line for an action, annotated with its server-side outcome. */
export function describeUIActionWithOutcome(
  action: ParsedUIAction,
  outcome: UIActionOutcome | undefined,
): string {
  const base = describeUIAction(action.action, action.params);
  if (outcome?.status === 'rejected') {
    return `${base} — rejected: ${outcome.reason ?? 'not applied'}`;
  }
  return base;
}

/**
 * Compact summary for a whole UIAction tool call. When server-side outcomes
 * are provided, a rejected count is surfaced so the collapsed header does not
 * imply success the browser never granted.
 */
export function summariseUIActions(
  actions: ParsedUIAction[],
  outcomes: UIActionOutcome[] = [],
): string {
  if (actions.length === 0) return 'No UI changes';
  const byIndex = new Map(outcomes.map((o) => [o.index, o]));
  const rejected = outcomes.filter((o) => o.status === 'rejected').length;
  const lines = actions.map((a, i) => describeUIActionWithOutcome(a, byIndex.get(i + 1)));
  const summary =
    lines.length <= 2
      ? lines.join(' · ')
      : `${lines[0]} · ${lines[1]} · +${lines.length - 2} more`;
  return rejected > 0 && lines.length > 2 ? `${summary} (${rejected} rejected)` : summary;
}
