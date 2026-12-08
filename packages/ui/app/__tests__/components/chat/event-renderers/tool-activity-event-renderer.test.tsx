/**
 * ToolActivityEventRenderer — contract tests.
 *
 * Complementary to work-step-nesting.test.tsx (which covers execute_python
 * step nesting). This file exercises the renderer's observable contract for
 * plain (non-step) tools and multi-tool groups:
 *
 * - The card header shows a humanised tool label (snake_case → PascalCase),
 *   or "Used N tools" for a grouped card.
 * - A completed single tool shows a one-line result summary inline in the
 *   header when it fits (≤80 chars, single line): result shapes covered are
 *   plain strings, {content:[{text}]}, {error}/{error_message},
 *   {status:'complete', duration_ms, dataset_ref, tools_discovered},
 *   {datasets|tools|results: []}, generic objects (JSON stringified), and
 *   primitives.
 * - The header only offers an expand chevron when there is real detail:
 *   long summaries expand to a plain-text block, JSON results expand to a
 *   markdown code block, registry-matched tools expand to their custom
 *   detail card; a short plain-string result is not expandable.
 * - Errors are surfaced without expanding: execution errors count toward a
 *   "N failed" badge; validation/handled errors count as "N retried"
 *   (soft-recovered). A single uniformly successful call shows no badges.
 * - Multi-tool groups list one row per tool; each row with a result can be
 *   toggled open to reveal its detail (markdown / renderer / UIAction list).
 * - A tool with no result reads "Running..." only while the stream is live
 *   (isStreaming), and "No result" once the generation has ended.
 * - UIAction tools are labeled "Adjusted the workspace" and summarised by
 *   what they changed; >2 actions expand to a full per-action list.
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import ToolActivityEventRenderer, {
  ToolActivityGroupRenderer,
} from '@/components/chat/event-renderers/tool-activity-event-renderer';
import type { ToolActivityEvent } from '@/lib/services/streaming-types';

const messageId = 'resp-1';
let seq = 0;

function makeActivity(
  toolName: string,
  result: unknown,
  opts: {
    toolArgs?: Record<string, unknown>;
    noResult?: boolean;
    children?: ToolActivityEvent[];
  } = {},
): ToolActivityEvent {
  seq += 1;
  const toolId = `tool-${seq}`;
  const ts = new Date(2026, 6, 5, 0, 0, seq).toISOString();
  const call = {
    type: 'tool_call',
    response_id: messageId,
    sequence: seq,
    timestamp: ts,
    tool_name: toolName,
    tool_id: toolId,
    tool_args: opts.toolArgs ?? {},
  } as any;
  const ret = opts.noResult
    ? null
    : ({
        type: 'tool_return',
        response_id: messageId,
        sequence: seq + 100,
        timestamp: ts,
        tool_name: toolName,
        tool_id: toolId,
        result,
      } as any);
  return {
    type: 'tool_activity',
    response_id: messageId,
    sequence: seq,
    timestamp: ts,
    tool_id: toolId,
    tool_name: toolName,
    call,
    result: ret,
    ...(opts.children ? { children: opts.children } : {}),
  };
}

describe('single plain tool — header label and inline summary', () => {
  it('humanises a snake_case tool name and shows a short string result inline', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('fetch_weather_data', 'Retrieved 12 stations')}
      />,
    );
    expect(screen.getByText('FetchWeatherData')).toBeInTheDocument();
    expect(screen.getByText(/— Retrieved 12 stations/)).toBeInTheDocument();
  });

  it('falls back to "Tool" for an empty tool name', () => {
    render(<ToolActivityEventRenderer event={makeActivity('', 'ok')} />);
    expect(screen.getByText('Tool')).toBeInTheDocument();
  });

  it('summarises a content-array result by its first text block', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('calculator_tool', {
          content: [{ text: 'The answer is 4' }, { text: 'ignored' }],
        })}
      />,
    );
    expect(screen.getByText(/— The answer is 4/)).toBeInTheDocument();
    expect(screen.queryByText(/ignored/)).not.toBeInTheDocument();
  });

  it('summarises a {status: complete} result with duration, ref and tool count', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('run_pipeline', {
          status: 'complete',
          duration_ms: 123,
          dataset_ref: 'ds://x',
          tools_discovered: ['a', 'b'],
        })}
      />,
    );
    expect(screen.getByText(/— 123ms · ds:\/\/x · 2 tools/)).toBeInTheDocument();
  });

  it('summarises a bare COMPLETE status as "Complete"', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('run_pipeline', { status: 'COMPLETE' })}
      />,
    );
    expect(screen.getByText(/— Complete/)).toBeInTheDocument();
  });

  it('summarises dataset/tool/result collections by their counts', () => {
    const { unmount } = render(
      <ToolActivityEventRenderer
        event={makeActivity('list_things', { datasets: [1, 2, 3] })}
      />,
    );
    expect(screen.getByText(/— 3 datasets/)).toBeInTheDocument();
    unmount();

    const { unmount: u2 } = render(
      <ToolActivityEventRenderer
        event={makeActivity('discover_tools', { tools: [1] })}
      />,
    );
    expect(screen.getByText(/— Found 1 tools/)).toBeInTheDocument();
    u2();

    render(
      <ToolActivityEventRenderer
        event={makeActivity('search_things', { results: [1, 2] })}
      />,
    );
    expect(screen.getByText(/— 2 results/)).toBeInTheDocument();
  });

  it('stringifies a primitive result', () => {
    render(<ToolActivityEventRenderer event={makeActivity('count_rows', 42)} />);
    expect(screen.getByText(/— 42/)).toBeInTheDocument();
  });

  it('shows "No result" for a null tool result value', () => {
    render(
      <ToolActivityEventRenderer event={makeActivity('fetch_thing', null)} />,
    );
    expect(screen.getByText(/— No result/)).toBeInTheDocument();
  });

  it('labels execute_python without a description by the humanised name', () => {
    render(
      <ToolActivityEventRenderer event={makeActivity('execute_python', 'ok')} />,
    );
    expect(screen.getByText('ExecutePython')).toBeInTheDocument();
  });
});

describe('single plain tool — error surfacing without expanding', () => {
  it('marks an {error} result as failed with an inline error summary', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('flaky_tool', { error: 'boom' })}
      />,
    );
    expect(screen.getByText(/— Error: boom/)).toBeInTheDocument();
    expect(screen.getByText('1 failed')).toBeInTheDocument();
    expect(screen.queryByText(/ok/)).not.toBeInTheDocument();
  });

  it('marks an {error_message} result as failed', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('flaky_tool', { error_message: 'nope' })}
      />,
    );
    expect(screen.getByText(/— Error: nope/)).toBeInTheDocument();
    expect(screen.getByText('1 failed')).toBeInTheDocument();
  });

  it('a lone validation error is soft — never a "failed" badge', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity(
          'strict_tool',
          'Error: 1 validation error for Args\nquery Field required',
        )}
      />,
    );
    // Soft errors on a solitary call stay quiet: not "failed", and a single
    // soft recovery doesn't warrant a badge either.
    expect(screen.queryByText('1 failed')).not.toBeInTheDocument();
    expect(screen.queryByText('1 retried')).not.toBeInTheDocument();
  });

  it('badges a validation error as "retried" (not failed) in a multi-call group', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('good_tool', 'fine'),
          makeActivity('strict_tool', {
            error: '1 validation error for Args: field required',
          }),
        ]}
      />,
    );
    expect(screen.getByText('1 retried')).toBeInTheDocument();
    expect(screen.getByText('1 ok')).toBeInTheDocument();
    expect(screen.queryByText('1 failed')).not.toBeInTheDocument();
  });

  it('badges a handled error pattern as "retried" in a multi-call group', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('good_tool', 'fine'),
          makeActivity('subscribe_thing_v2', {
            error: 'already subscribed to this alert',
          }),
        ]}
      />,
    );
    expect(screen.getByText('1 retried')).toBeInTheDocument();
    expect(screen.queryByText('1 failed')).not.toBeInTheDocument();
  });

  it('a single successful call shows no status badges at all', () => {
    render(
      <ToolActivityEventRenderer event={makeActivity('quiet_tool', 'done')} />,
    );
    expect(screen.queryByText(/1 ok/)).not.toBeInTheDocument();
    expect(screen.queryByText(/failed/)).not.toBeInTheDocument();
    expect(screen.queryByText(/retried/)).not.toBeInTheDocument();
  });
});

describe('single plain tool — expandability contract', () => {
  it('a short plain-string result is not expandable (no detail beyond the header)', () => {
    render(
      <ToolActivityEventRenderer event={makeActivity('tiny_tool', 'done')} />,
    );
    // Clicking the header must not reveal a detail section.
    fireEvent.click(screen.getByRole('button'));
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
    // The summary appears exactly once (header) — no duplicated detail block.
    expect(screen.getAllByText(/done/)).toHaveLength(1);
  });

  it('a long string result expands to a plain-text detail block', () => {
    const long =
      'Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor incididunt ut labore.';
    render(<ToolActivityEventRenderer event={makeActivity('long_tool', long)} />);

    // Too long for the header — no inline summary there.
    expect(screen.queryByText(/— Lorem ipsum/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('LongTool'));
    expect(screen.getByText(/Lorem ipsum dolor sit amet/)).toBeInTheDocument();
    // Collapse again removes it.
    fireEvent.click(screen.getByText('LongTool'));
    expect(screen.queryByText(/Lorem ipsum/)).not.toBeInTheDocument();
  });

  it('a compact JSON string result expands into a formatted JSON block', () => {
    render(
      <ToolActivityEventRenderer event={makeActivity('json_tool', '{"a":1}')} />,
    );
    fireEvent.click(screen.getByText('JsonTool'));
    const md = screen.getByTestId('markdown');
    expect(md.textContent).toContain('"a": 1');
    expect(md.textContent).toContain('```json');
  });

  it('an unresolved single tool is not expandable and shows no empty detail', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('pending_tool', undefined, { noResult: true })}
        isStreaming={false}
      />,
    );
    expect(screen.getByText(/— No result/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('PendingTool'));
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
  });

  it('a running single tool auto-expands nothing but hides the inline summary', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('slow_tool', undefined, { noResult: true })}
        isStreaming
      />,
    );
    // Not done: the header shows no "— ..." summary while running.
    expect(screen.queryByText(/— Running/)).not.toBeInTheDocument();
    expect(screen.getByText('1 running')).toBeInTheDocument();
  });
});

describe('single tool — registry-matched custom renderer', () => {
  const dsResult = {
    id: 'cedar-ds9',
    title: 'Hazards',
    size: 1234,
    structure: 'structured',
  };

  it('uses the renderer summary in the header and its detail card on expand', () => {
    render(
      <ToolActivityEventRenderer event={makeActivity('persist_output', dsResult)} />,
    );
    // Renderer summary, not the JSON stringification.
    expect(screen.getByText(/"Hazards" — 1,234 rows — structured/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('PersistOutput'));
    // Header and detail card must agree on the count and its formatting, so the
    // same reading appears in both once expanded.
    expect(screen.getByText('Hazards')).toBeInTheDocument();
    expect(screen.getAllByText(/1,234 rows/)).toHaveLength(2);
  });
});

describe('UIAction tool', () => {
  const uiActivity = (actions: unknown[], result = 'Executed UI actions.') =>
    makeActivity('xylem-workspace_UIAction', result, {
      toolArgs: { actions: JSON.stringify(actions) },
    });

  it('is not expandable at ≤2 actions — the summary already says it all', () => {
    render(
      <ToolActivityEventRenderer
        event={uiActivity([{ action: 'fit_to_data' }])}
      />,
    );
    expect(screen.getByText('Adjusted the workspace')).toBeInTheDocument();
    expect(screen.getByText(/— Fit the map to the data/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Adjusted the workspace'));
    // No per-action detail list appears.
    expect(screen.getAllByText(/Fit the map to the data/)).toHaveLength(1);
  });

  it('summarises >2 actions with "+N more" and expands to the full list', () => {
    render(
      <ToolActivityEventRenderer
        event={uiActivity([
          { action: 'set_active_dataset', dataset_id: 'cedar-1' },
          { action: 'fit_to_data' },
          { action: 'open_dataset', dataset_id: 'cedar-2' },
        ])}
      />,
    );
    expect(
      screen.getByText(/Activated dataset cedar-1 · Fit the map to the data · \+1 more/),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByText('Adjusted the workspace'));
    // The third, previously elided action is now visible.
    expect(
      screen.getByText(/Opened dataset cedar-2 in the explorer/),
    ).toBeInTheDocument();
  });

  it('makes a lone rejected action expandable and shows the reason on expand', () => {
    render(
      <ToolActivityEventRenderer
        event={uiActivity(
          [{ action: 'set_active_dataset', dataset_id: 'cedar-1' }],
          '1. set_active_dataset — REJECTED: dataset has no spatial dimension.',
        )}
      />,
    );
    // A single action would normally be inline-only; the rejection makes it
    // expandable so the reason is inspectable rather than hidden.
    const reason =
      /Activated dataset cedar-1 — rejected: dataset has no spatial dimension\./;
    // Collapsed: the rejection appears only in the header summary.
    expect(screen.getAllByText(reason)).toHaveLength(1);
    // Expanding adds the inspectable detail row — same text, now in two places.
    fireEvent.click(screen.getByText('Adjusted the workspace'));
    expect(screen.getAllByText(reason)).toHaveLength(2);
  });

  it('surfaces a rejected count in the collapsed summary for a >2-action batch', () => {
    // The rejection is on the 3rd action so the first two (which form the
    // collapsed summary) stay short — the summary is otherwise elided as
    // too long to render inline, and the (N rejected) suffix with it.
    render(
      <ToolActivityEventRenderer
        event={uiActivity(
          [
            { action: 'set_active_dataset', dataset_id: 'cedar-1' },
            { action: 'fit_to_data' },
            { action: 'set_active_dataset', dataset_id: 'cedar-2' },
          ],
          [
            'UI action request processed: 2 requested, 1 rejected (in input order).',
            '1. set_active_dataset — UI action requested.',
            '2. fit_to_data — UI action requested.',
            '3. set_active_dataset — REJECTED: dataset has no spatial dimension.',
          ].join('\n'),
        )}
      />,
    );
    expect(screen.getByText(/\(1 rejected\)/)).toBeInTheDocument();
  });
});

describe('multi-tool group', () => {
  it('labels the card "Used N tools" and tallies successes', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('tool_a', 'ok a')}
        events={[makeActivity('tool_a', 'ok a'), makeActivity('tool_b', 'ok b')]}
        isGrouped
      />,
    );
    expect(screen.getByText('Used 2 tools')).toBeInTheDocument();
    expect(screen.getByText('2 ok')).toBeInTheDocument();
    // Collapsed by default when everything is done — rows hidden.
    expect(screen.queryByText('ToolA')).not.toBeInTheDocument();
  });

  it('ignores the events prop when isGrouped is false', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('solo_tool', 'just me')}
        events={[makeActivity('tool_a', 'a'), makeActivity('tool_b', 'b')]}
      />,
    );
    expect(screen.getByText('SoloTool')).toBeInTheDocument();
    expect(screen.queryByText(/Used 2 tools/)).not.toBeInTheDocument();
  });

  it('lists one row per tool with name and summary when expanded', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('tool_a', 'result a'),
          makeActivity('tool_b', 'result b'),
        ]}
      />,
    );
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.getByText('ToolA')).toBeInTheDocument();
    expect(screen.getByText(/— result a/)).toBeInTheDocument();
    expect(screen.getByText('ToolB')).toBeInTheDocument();
    expect(screen.getByText(/— result b/)).toBeInTheDocument();
  });

  it('expands a row with a JSON-object result into a formatted detail block', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('tool_a', { answer: 7 }),
          makeActivity('tool_b', 'plain'),
        ]}
      />,
    );
    fireEvent.click(screen.getByText('Used 2 tools'));
    // Compact JSON summary is shown inline...
    expect(screen.getByText(/— \{"answer":7\}/)).toBeInTheDocument();
    // ...and expanding the row reveals the pretty-printed block.
    fireEvent.click(screen.getByText('ToolA'));
    expect(screen.getByTestId('markdown').textContent).toContain('"answer": 7');
    // Toggle closed again.
    fireEvent.click(screen.getByText('ToolA'));
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
  });

  it('shows a "retrying" chip on a soft-errored row', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('tool_ok', 'fine'),
          makeActivity('tool_soft', 'Error: invalid input for field q'),
        ]}
      />,
    );
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.getByText('retrying')).toBeInTheDocument();
    expect(screen.getByText('1 retried')).toBeInTheDocument();
  });

  it('renders a UIAction row with its workspace-change detail on expand', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('tool_a', 'ok'),
          makeActivity('xylem-workspace_UIAction', '', {
            toolArgs: {
              actions:
                '[{"action": "set_active_dataset", "dataset_id": "cedar-9"}]',
            },
          }),
        ]}
      />,
    );
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.getByText('Adjusted the workspace')).toBeInTheDocument();
    expect(screen.getAllByText(/Activated dataset cedar-9/)).toHaveLength(1);
    fireEvent.click(screen.getByText('Adjusted the workspace'));
    // Summary + detail row both name the change now.
    expect(screen.getAllByText(/Activated dataset cedar-9/)).toHaveLength(2);
  });

  it('renders a registry-matched row via its custom renderer', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('persist_output', {
            id: 'cedar-ds1',
            title: 'Ships',
            size: 10,
          }),
          makeActivity('tool_b', 'ok'),
        ]}
      />,
    );
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.getByText(/"Ships" — 10 rows/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('PersistOutput'));
    expect(screen.getByText('Ships')).toBeInTheDocument();
  });

  it('an unresolved row reads "Running..." while live and "No result" after', () => {
    const activities = [
      makeActivity('tool_a', 'ok'),
      makeActivity('tool_pending', undefined, { noResult: true }),
    ];
    const { unmount } = render(
      <ToolActivityGroupRenderer activities={activities} isStreaming />,
    );
    // Auto-expanded while running.
    expect(screen.getByText(/Running\.\.\./)).toBeInTheDocument();
    expect(screen.getByText('1 running')).toBeInTheDocument();
    unmount();

    render(<ToolActivityGroupRenderer activities={activities} isStreaming={false} />);
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.queryByText(/Running/)).not.toBeInTheDocument();
    expect(screen.getByText(/— No result/)).toBeInTheDocument();
    expect(screen.getByText('1 no result')).toBeInTheDocument();
  });

  it('a user can collapse an auto-expanded running group', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('tool_a', 'ok'),
          makeActivity('tool_pending', undefined, { noResult: true }),
        ]}
        isStreaming
      />,
    );
    expect(screen.getByText('ToolA')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.queryByText('ToolA')).not.toBeInTheDocument();
  });
});

describe('work step inside a multi-tool group (WorkStepLineItem)', () => {
  function stepWithChild(): ToolActivityEvent {
    const child = makeActivity('roots-platform-analytics_RunSQLQuery', 'child ok');
    return makeActivity('execute_python', 'stdout here', {
      toolArgs: { code: "df = data.query('x')", description: 'Crunch numbers' },
      children: [child],
    });
  }

  it('renders the step description with a child-call summary, expandable to detail', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[stepWithChild(), makeActivity('tool_b', 'ok')]}
      />,
    );
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.getByText('Crunch numbers')).toBeInTheDocument();
    expect(screen.getByText(/— 1 tool call/)).toBeInTheDocument();
    // Child rows are hidden until the line item is expanded.
    expect(screen.queryByText('RootsPlatformAnalyticsRunSQLQuery')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('Crunch numbers'));
    expect(screen.getByText('RootsPlatformAnalyticsRunSQLQuery')).toBeInTheDocument();
    expect(screen.getByText('Show code')).toBeInTheDocument();

    // Toggle back closed.
    fireEvent.click(screen.getByText('Crunch numbers'));
    expect(screen.queryByText('RootsPlatformAnalyticsRunSQLQuery')).not.toBeInTheDocument();
  });

  it('flags a failed step line item', () => {
    const step = stepWithChild();
    step.children![0].result!.result = 'Traceback (most recent call last): boom';
    render(
      <ToolActivityGroupRenderer
        activities={[step, makeActivity('tool_b', 'ok')]}
      />,
    );
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.getByText(/— 1 tool call, 1 failed/)).toBeInTheDocument();
  });
});

describe('work step child rows — detail rendering', () => {
  function stepWith(childResult: unknown): ToolActivityEvent {
    const child = makeActivity('nested_tool', childResult);
    return makeActivity('execute_python', 'print output', {
      toolArgs: { code: 'x = 1', description: 'Step with child' },
      children: [child],
    });
  }

  it('expands a JSON-object child result into a formatted block', () => {
    render(<ToolActivityEventRenderer event={stepWith({ rows: 3 })} />);
    fireEvent.click(screen.getByText('Step with child'));
    fireEvent.click(screen.getByText('NestedTool'));
    expect(screen.getByTestId('markdown').textContent).toContain('"rows": 3');
  });

  it('expands a long child string into a plain-text block (not shown inline)', () => {
    const long = 'z'.repeat(150);
    render(<ToolActivityEventRenderer event={stepWith(long)} />);
    fireEvent.click(screen.getByText('Step with child'));
    // Too long for the inline summary.
    expect(screen.queryByText(/— z+/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('NestedTool'));
    expect(screen.getByText(long)).toBeInTheDocument();
  });

  it('a short plain child result is inline-only (no expandable detail)', () => {
    render(<ToolActivityEventRenderer event={stepWith('tiny')} />);
    fireEvent.click(screen.getByText('Step with child'));
    expect(screen.getByText(/— tiny/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('NestedTool'));
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
    expect(screen.getAllByText(/tiny/)).toHaveLength(1);
  });
});
