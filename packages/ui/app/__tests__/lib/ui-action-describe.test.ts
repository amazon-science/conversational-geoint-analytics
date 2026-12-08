/**
 * Human descriptions for agent-driven UIAction tool calls — the chat card
 * must say what the agent did to the workspace, not "XylemWorkspaceUIAction".
 */

import {
  describeUIAction,
  parseUIActionArgs,
  summariseUIActions,
} from '@/lib/utils/ui-action-describe';

describe('parseUIActionArgs', () => {
  it('parses the JSON-string form the model emits', () => {
    const args = {
      actions:
        '[{"action": "set_active_dataset", "dataset_id": "cedar-1"}, {"action": "fit_to_data"}]',
    };
    const parsed = parseUIActionArgs(args);
    expect(parsed).toEqual([
      { action: 'set_active_dataset', params: { dataset_id: 'cedar-1' } },
      { action: 'fit_to_data', params: {} },
    ]);
  });

  it('accepts an already-parsed array', () => {
    const parsed = parseUIActionArgs({
      actions: [{ action: 'clear_selection' }],
    });
    expect(parsed).toEqual([{ action: 'clear_selection', params: {} }]);
  });

  it('returns empty for malformed input', () => {
    expect(parseUIActionArgs(null)).toEqual([]);
    expect(parseUIActionArgs({ actions: 'not json' })).toEqual([]);
    expect(parseUIActionArgs({ actions: '{"not": "array"}' })).toEqual([]);
    expect(parseUIActionArgs({})).toEqual([]);
  });
});

describe('describeUIAction', () => {
  it.each([
    ['set_active_dataset', { dataset_id: 'cedar-1' }, 'Activated dataset cedar-1'],
    ['fit_to_data', {}, 'Fit the map to the data'],
    ['set_map_view', { longitude: -122.4, latitude: 37.8, zoom: 10 }, 'Moved the map to 37.8, -122.4 (zoom 10)'],
    ['ensure_viewport', { viewport_type: 'map' }, 'Opened the Map viewport'],
    ['set_temporal_range', { start: '2026-01-01', end: '2026-02-01' }, 'Set the time range to 2026-01-01 – 2026-02-01'],
    ['load_layout', { preset: 'analysis' }, 'Loaded the analysis layout'],
  ])('%s → readable line', (action, params, expected) => {
    expect(describeUIAction(action, params as Record<string, unknown>)).toBe(expected);
  });

  it('falls back to naming unknown actions', () => {
    expect(describeUIAction('mystery_action', {})).toBe('UI action: mystery_action');
  });
});

describe('summariseUIActions', () => {
  it('joins up to two actions inline', () => {
    const s = summariseUIActions([
      { action: 'set_active_dataset', params: { dataset_id: 'cedar-1' } },
      { action: 'fit_to_data', params: {} },
    ]);
    expect(s).toBe('Activated dataset cedar-1 · Fit the map to the data');
  });

  it('truncates longer lists with a count', () => {
    const s = summariseUIActions([
      { action: 'fit_to_data', params: {} },
      { action: 'clear_selection', params: {} },
      { action: 'refresh_datasets', params: {} },
      { action: 'clear_selection', params: {} },
    ]);
    expect(s).toContain('+2 more');
  });

  it('handles an empty list', () => {
    expect(summariseUIActions([])).toBe('No UI changes');
  });
});
