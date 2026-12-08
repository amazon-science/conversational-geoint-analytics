/**
 * Contract under test (lib/utils/ui-action-describe.ts):
 *
 * parseUIActionArgs(toolArgs) -> ParsedUIAction[]
 * - toolArgs is the UIAction tool's argument object; its `actions` field may
 *   be a JSON string (as the model emits) or an already-parsed array.
 * - Returns [] for: non-object/nullish toolArgs, unparseable JSON strings,
 *   non-array payloads.
 * - Each array entry that is a non-null object becomes
 *   { action: String(entry.action), params: <rest of the entry> }.
 * - Entries that are not objects, or whose action is missing/empty, are
 *   dropped.
 *
 * describeUIAction(action, params) -> string
 * - One human-readable line per known action, interpolating params with
 *   sensible fallbacks when params are missing (e.g. '(unknown)', 'the
 *   layer', 'default').
 * - set_map_view: "Moved the map to <lat>, <lon>" (note lat-first display)
 *   with optional "(zoom N)"; generic "Moved the map view" when coords
 *   missing.
 * - open_viewport/ensure_viewport/close_viewport: resolves viewport_type via
 *   VIEWPORT_LABELS (e.g. map -> "Map"), falls back to the raw type, then
 *   'requested'.
 * - Unknown actions -> "UI action: <action>".
 *
 * summariseUIActions(actions) -> string
 * - [] -> "No UI changes"; 1-2 actions joined by " · "; 3+ shows the first
 *   two plus "+N more".
 */

import {
  parseUIActionArgs,
  parseUIActionResult,
  describeUIAction,
  describeUIActionWithOutcome,
  summariseUIActions,
  type ParsedUIAction,
} from '@/lib/utils/ui-action-describe';

describe('parseUIActionArgs', () => {
  it('parses a JSON-string actions payload into action/params pairs', () => {
    const result = parseUIActionArgs({
      actions: JSON.stringify([
        { action: 'set_active_dataset', dataset_id: 'ds-1' },
        { action: 'fit_to_data' },
      ]),
    });
    expect(result).toEqual([
      { action: 'set_active_dataset', params: { dataset_id: 'ds-1' } },
      { action: 'fit_to_data', params: {} },
    ]);
  });

  it('accepts an already-parsed array', () => {
    const result = parseUIActionArgs({
      actions: [{ action: 'open_plan', plan_id: 'p-9', extra: 1 }],
    });
    expect(result).toEqual([
      { action: 'open_plan', params: { plan_id: 'p-9', extra: 1 } },
    ]);
  });

  it('returns [] for nullish or non-object toolArgs', () => {
    expect(parseUIActionArgs(null)).toEqual([]);
    expect(parseUIActionArgs(undefined)).toEqual([]);
    expect(parseUIActionArgs('actions')).toEqual([]);
    expect(parseUIActionArgs(42)).toEqual([]);
  });

  it('returns [] for malformed JSON strings', () => {
    expect(parseUIActionArgs({ actions: '{not json' })).toEqual([]);
  });

  it('returns [] when the payload is not an array', () => {
    expect(parseUIActionArgs({ actions: JSON.stringify({ action: 'x' }) })).toEqual([]);
    expect(parseUIActionArgs({ actions: 7 })).toEqual([]);
    expect(parseUIActionArgs({})).toEqual([]);
  });

  it('drops non-object entries and entries without an action', () => {
    const result = parseUIActionArgs({
      actions: [
        null,
        'string-entry',
        { no_action: true },
        { action: '', dataset_id: 'x' },
        { action: 'clear_selection' },
      ],
    });
    expect(result).toEqual([{ action: 'clear_selection', params: {} }]);
  });
});

describe('describeUIAction', () => {
  it.each<[string, Record<string, unknown>, string]>([
    ['set_active_dataset', { dataset_id: 'ds-1' }, 'Activated dataset ds-1'],
    ['set_active_dataset', {}, 'Activated dataset (unknown)'],
    ['open_dataset', { dataset_id: 'ds-2' }, 'Opened dataset ds-2 in the explorer'],
    ['open_dataset', {}, 'Opened dataset (unknown) in the explorer'],
    ['open_document', { document_id: 'doc-1' }, 'Opened document doc-1'],
    ['open_document', {}, 'Opened document (unknown)'],
    [
      'open_document',
      { document_id: 'doc-1', page: 3, block_ids: ['a', 'b'] },
      'Opened document doc-1 on page 3 with 2 blocks outlined',
    ],
    [
      'open_document',
      { document_id: 'doc-1', block_ids: ['a'] },
      'Opened document doc-1 with 1 block outlined',
    ],
    ['fit_to_data', {}, 'Fit the map to the data'],
    ['fit_to_bounds', { bbox: [1, 2, 3, 4] }, 'Framed the map on the relevant area'],
    ['set_layer_style', { dataset_id: 'ds-3', style: 'heatmap' }, 'Styled ds-3 as heatmap'],
    ['set_layer_style', {}, 'Styled the layer'],
    ['set_layer_style', { dataset_id: 'ds-3', color: '#e41a1c', width: 4 }, 'Styled ds-3 in #e41a1c, 4px wide'],
    ['set_layer_style', { dataset_id: 'ds-3', opacity: 0.25, label_field: 'mmsi' }, 'Styled ds-3 at 25% opacity, labelled by mmsi'],
    ['set_layer_visibility', { dataset_id: 'ds-3', visible: false }, 'Hid ds-3 on the map'],
    ['set_layer_visibility', { dataset_id: 'ds-3', visible: true }, 'Showed ds-3 on the map'],
    ['remove_layer', { dataset_id: 'ds-3' }, 'Removed ds-3 from the map'],
    ['hide_other_layers', { dataset_id: 'ds-3' }, 'Hid every map layer except ds-3'],
    ['clear_layers', {}, 'Cleared every map layer'],
    ['clear_layers', { keep_dataset_id: 'ds-3' }, 'Cleared the map except ds-3'],
    ['set_layer_style', { dataset_id: 'ds-3', style: 'points', color_field: 'cluster_id' }, 'Styled ds-3 as points, colored by cluster_id'],
    ['filter_dataset', { dataset_id: 'ds-4', column: 'speed' }, 'Filtered ds-4 on speed'],
    ['filter_dataset', {}, 'Filtered the dataset on a column'],
    ['set_temporal_range', { start: '2024-01-01', end: '2024-02-01' }, 'Set the time range to 2024-01-01 – 2024-02-01'],
    ['select_features', {}, 'Selected features'],
    ['clear_selection', {}, 'Cleared the selection'],
    ['open_plan', { plan_id: 'plan-1' }, 'Opened plan plan-1'],
    ['open_alert', { alert_id: 'al-1' }, 'Opened alert al-1'],
    ['open_chat', {}, 'Switched the chat viewport'],
    ['load_layout', { preset: 'analysis' }, 'Loaded the analysis layout'],
    ['load_layout', {}, 'Loaded the requested layout'],
    ['refresh_datasets', {}, 'Refreshed the dataset list'],
    ['batch', {}, 'Applied several UI changes'],
    ['some_new_action', {}, 'UI action: some_new_action'],
  ])('%s -> expected description', (action, params, expected) => {
    expect(describeUIAction(action, params)).toBe(expected);
  });

  describe('set_map_view', () => {
    it('renders lat, lon (display order) with zoom when all provided', () => {
      expect(
        describeUIAction('set_map_view', {
          longitude: -122.4,
          latitude: 37.8,
          zoom: 10,
        }),
      ).toBe('Moved the map to 37.8, -122.4 (zoom 10)');
    });

    it('omits zoom suffix when zoom missing', () => {
      expect(
        describeUIAction('set_map_view', { longitude: 1, latitude: 2 }),
      ).toBe('Moved the map to 2, 1');
    });

    it('falls back to a generic line when coordinates are missing', () => {
      expect(describeUIAction('set_map_view', {})).toBe('Moved the map view');
      expect(describeUIAction('set_map_view', { longitude: 5 })).toBe(
        'Moved the map view',
      );
    });
  });

  describe('draw_annotation', () => {
    it('includes shape type and quoted label when present', () => {
      expect(
        describeUIAction('draw_annotation', { shape_type: 'circle', label: 'AOI' }),
      ).toBe('Drew a circle on the map (“AOI”)');
    });

    it('falls back to "shape" and no label suffix', () => {
      expect(describeUIAction('draw_annotation', {})).toBe('Drew a shape on the map');
    });
  });

  describe('viewport actions', () => {
    it('resolves known viewport types to their labels', () => {
      expect(describeUIAction('open_viewport', { viewport_type: 'map' })).toBe(
        'Opened the Map viewport',
      );
      expect(describeUIAction('ensure_viewport', { viewport_type: 'explorer' })).toBe(
        'Opened the Explorer viewport',
      );
      expect(describeUIAction('close_viewport', { viewport_type: 'timeline' })).toBe(
        'Closed the Timeline viewport',
      );
    });

    it('falls back to the raw type for unknown viewports', () => {
      expect(
        describeUIAction('open_viewport', { viewport_type: 'custom-panel' }),
      ).toBe('Opened the custom-panel viewport');
      expect(
        describeUIAction('close_viewport', { viewport_type: 'custom-panel' }),
      ).toBe('Closed the custom-panel viewport');
    });

    it('falls back to "requested" when the type is missing', () => {
      expect(describeUIAction('open_viewport', {})).toBe(
        'Opened the requested viewport',
      );
      expect(describeUIAction('close_viewport', {})).toBe(
        'Closed the requested viewport',
      );
    });
  });
});

describe('summariseUIActions', () => {
  const a = (action: string, params: Record<string, unknown> = {}): ParsedUIAction => ({
    action,
    params,
  });

  it('reports "No UI changes" for an empty list', () => {
    expect(summariseUIActions([])).toBe('No UI changes');
  });

  it('joins one or two descriptions with a middot separator', () => {
    expect(summariseUIActions([a('fit_to_data')])).toBe('Fit the map to the data');
    expect(summariseUIActions([a('fit_to_data'), a('clear_selection')])).toBe(
      'Fit the map to the data · Cleared the selection',
    );
  });

  it('truncates three or more actions to the first two plus a count', () => {
    expect(
      summariseUIActions([
        a('fit_to_data'),
        a('clear_selection'),
        a('refresh_datasets'),
        a('select_features'),
      ]),
    ).toBe('Fit the map to the data · Cleared the selection · +2 more');
  });

  it('appends a rejected count when 3+ actions include a rejection', () => {
    const actions = [
      a('set_active_dataset', { dataset_id: 'ds-1' }),
      a('fit_to_data'),
      a('clear_selection'),
    ];
    const outcomes = parseUIActionResult(
      [
        'UI action request processed: 2 requested, 1 rejected (in input order).',
        "1. set_active_dataset — REJECTED: dataset 'ds-1' has no spatial dimension.",
        '2. fit_to_data — UI action requested.',
        '3. clear_selection — UI action requested.',
      ].join('\n'),
    );
    expect(summariseUIActions(actions, outcomes)).toContain('(1 rejected)');
  });
});

describe('parseUIActionResult', () => {
  it('returns [] when the result is absent or has no per-item lines', () => {
    expect(parseUIActionResult(null)).toEqual([]);
    expect(parseUIActionResult(undefined)).toEqual([]);
    expect(
      parseUIActionResult("Error: 'actions' is an empty array — nothing to do."),
    ).toEqual([]);
  });

  it('parses requested and rejected items in input order from a string result', () => {
    const text = [
      'UI action request processed: 1 requested, 1 rejected (in input order).',
      '1. set_active_dataset — UI action requested.',
      "2. filter_dataset — REJECTED: dataset 'ds-x' was not found in the workspace.",
    ].join('\n');
    expect(parseUIActionResult(text)).toEqual([
      { index: 1, status: 'requested' },
      { index: 2, status: 'rejected', reason: "dataset 'ds-x' was not found in the workspace." },
    ]);
  });

  it('unwraps the MCP content envelope', () => {
    const result = {
      content: [{ type: 'text', text: '1. set_map_view — UI action requested.' }],
    };
    expect(parseUIActionResult(result)).toEqual([{ index: 1, status: 'requested' }]);
  });

  it('parses a malformed-item rejection line with no action name', () => {
    expect(parseUIActionResult('1. REJECTED: item is not an action object.')).toEqual([
      { index: 1, status: 'rejected', reason: 'item is not an action object.' },
    ]);
  });
});

describe('describeUIActionWithOutcome', () => {
  const action: ParsedUIAction = {
    action: 'set_active_dataset',
    params: { dataset_id: 'ds-1' },
  };

  it('returns the plain description when requested or outcome is absent', () => {
    expect(describeUIActionWithOutcome(action, undefined)).toBe('Activated dataset ds-1');
    expect(describeUIActionWithOutcome(action, { index: 1, status: 'requested' })).toBe(
      'Activated dataset ds-1',
    );
  });

  it('appends the rejection reason when rejected', () => {
    expect(
      describeUIActionWithOutcome(action, {
        index: 1,
        status: 'rejected',
        reason: 'no spatial dimension.',
      }),
    ).toBe('Activated dataset ds-1 — rejected: no spatial dimension.');
  });
});
