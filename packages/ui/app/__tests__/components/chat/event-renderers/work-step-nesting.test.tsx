/**
 * Work-step rendering for the code-native (CEDAR sandbox) executor.
 *
 * The agent's real MCP calls happen inside execute_python; the SDK invoker
 * emits them with `source` = the enclosing step's tool_use_id. The stream
 * must nest those calls under the step's card (one representation of the
 * work, not three: code + sibling events + stdout re-quote), and legacy
 * events without `source` must nest by cedar- prefix + sequence containment.
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { EventStream } from '@/components/chat/event-stream';
import { useMessageStore } from '@/lib/store/message/message-slice';
import ToolActivityEventRenderer from '@/components/chat/event-renderers/tool-activity-event-renderer';
import type { ToolActivityEvent } from '@/lib/services/streaming-types';

jest.mock('jose', () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock('@/lib/services/notification-service', () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: jest.fn(),
}));

const messageId = 'resp-1';

function makeTimeline(events: any[]) {
  const eventsByType: Record<string, any[]> = {};
  const latestEventByType: Record<string, any> = {};
  events.forEach((e) => {
    (eventsByType[e.type] ??= []).push(e);
    latestEventByType[e.type] = e;
  });
  return { events, eventsByType, latestEventByType };
}

function mockStore(events: any[]) {
  const state = {
    eventTimeline: { [messageId]: makeTimeline(events) },
    isStreaming: false,
    currentStreamingId: null,
    messages: { [messageId]: { message_id: messageId, kind: 'response', parts: [] } },
    getResearchPhase: () => 'complete',
    isMessageResearching: () => false,
  };
  // event-stream calls useMessageStore() bare AND with a selector.
  (useMessageStore as unknown as jest.Mock).mockImplementation(
    (selector?: (s: any) => any) => (selector ? selector(state) : state),
  );
}

const outerCall = (seq: number, toolId: string, code: string, description: string) => ({
  type: 'tool_call',
  response_id: messageId,
  sequence: seq,
  timestamp: new Date(2026, 6, 5, 0, 0, seq).toISOString(),
  tool_name: 'execute_python',
  tool_id: toolId,
  tool_args: { code, description },
});

const outerReturn = (seq: number, toolId: string, result: string) => ({
  type: 'tool_return',
  response_id: messageId,
  sequence: seq,
  timestamp: new Date(2026, 6, 5, 0, 0, seq).toISOString(),
  tool_name: 'execute_python',
  tool_id: toolId,
  result,
});

const nestedCall = (
  seq: number,
  toolId: string,
  name: string,
  source: string | null,
) => ({
  type: 'tool_call',
  response_id: messageId,
  sequence: seq,
  timestamp: new Date(2026, 6, 5, 0, 0, seq).toISOString(),
  tool_name: name,
  tool_id: toolId,
  tool_args: { sql: 'SELECT 1' },
  source,
});

const nestedReturn = (
  seq: number,
  toolId: string,
  name: string,
  source: string | null,
) => ({
  type: 'tool_return',
  response_id: messageId,
  sequence: seq,
  timestamp: new Date(2026, 6, 5, 0, 0, seq).toISOString(),
  tool_name: name,
  tool_id: toolId,
  result: { id: 'cedar-ds1', title: 'Result', rows: 5 },
  source,
});

describe('EventStream work-step nesting', () => {
  it('nests source-stamped SDK calls under their execute_python step', () => {
    mockStore([
      outerCall(1, 'tooluse_A', 'data.query(...)', 'Fetch weather data'),
      nestedCall(2, 'cedar-abc', 'roots-platform-analytics_RunSQLQuery', 'tooluse_A'),
      nestedReturn(3, 'cedar-abc', 'roots-platform-analytics_RunSQLQuery', 'tooluse_A'),
      outerReturn(4, 'tooluse_A', 'done'),
    ]);

    render(<EventStream messageId={messageId} />);

    // One work-step card labeled by its description — the nested call is
    // inside it, not a sibling card.
    expect(screen.getByText('Fetch weather data')).toBeInTheDocument();
    // The nested tool must NOT create its own top-level activity: exactly
    // one disclosure header exists.
    const headers = screen.getAllByRole('button');
    const stepHeaders = headers.filter((b) =>
      b.textContent?.includes('Fetch weather data'),
    );
    expect(stepHeaders).toHaveLength(1);
    expect(
      screen.queryByText(/Used 2 tools/),
    ).not.toBeInTheDocument();
  });

  it('nests legacy cedar- events without source by sequence containment', () => {
    mockStore([
      outerCall(10, 'tooluse_B', 'x = 1', 'Legacy step'),
      nestedCall(11, 'cedar-old1', 'roots-platform-analytics_PreviewDataset', null),
      nestedReturn(12, 'cedar-old1', 'roots-platform-analytics_PreviewDataset', null),
      outerReturn(13, 'tooluse_B', 'ok'),
    ]);

    render(<EventStream messageId={messageId} />);

    expect(screen.getByText('Legacy step')).toBeInTheDocument();
    expect(screen.queryByText(/Used 2 tools/)).not.toBeInTheDocument();
  });

  it('dedupes repeated events for the same tool_id (resume replay)', () => {
    // A resumed stream can replay buffered events, putting the same
    // call/return in the timeline twice. Only one activity (and one child
    // row → one React key) may result.
    const call = nestedCall(2, 'cedar-dup', 'roots-platform-analytics_RunSQLQuery', 'tooluse_A');
    const ret = nestedReturn(3, 'cedar-dup', 'roots-platform-analytics_RunSQLQuery', 'tooluse_A');
    mockStore([
      outerCall(1, 'tooluse_A', 'data.query(...)', 'Fetch weather data'),
      call,
      { ...call },
      ret,
      { ...ret },
      outerReturn(4, 'tooluse_A', 'done'),
      outerReturn(4, 'tooluse_A', 'done'),
    ]);

    const consoleSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    render(<EventStream messageId={messageId} />);

    const keyErrors = consoleSpy.mock.calls.filter((args) =>
      String(args[0]).includes('same key'),
    );
    expect(keyErrors).toHaveLength(0);
    consoleSpy.mockRestore();

    // Still exactly one step card.
    expect(screen.getByText('Fetch weather data')).toBeInTheDocument();
  });

  it('renders an orphaned tool_return as an activity, not through the legacy path', () => {
    // A return with no matching call (call event dropped / outside a resume
    // window) must still surface in the unified activity UI.
    mockStore([
      nestedReturn(7, 'cedar-orphan', 'roots-platform-analytics_PreviewDataset', null),
    ]);

    render(<EventStream messageId={messageId} />);

    // Renders as a tool activity card with the humanised name.
    expect(screen.getByText('RootsPlatformAnalyticsPreviewDataset')).toBeInTheDocument();
  });

  it('nests an orphaned source-stamped return under its parent step', () => {
    mockStore([
      outerCall(1, 'tooluse_P', 'x = 1', 'Parent step'),
      outerReturn(4, 'tooluse_P', 'ok'),
      // Return whose call event went missing, but lineage survived.
      nestedReturn(3, 'cedar-orphan2', 'roots-platform-analytics_RunSQLQuery', 'tooluse_P'),
    ]);

    render(<EventStream messageId={messageId} />);

    // One card (the step) — the orphan is inside it, not a sibling.
    expect(screen.getByText('Parent step')).toBeInTheDocument();
    expect(screen.queryByText(/Used 2 tools/)).not.toBeInTheDocument();
  });

  it('keeps genuinely top-level tools as siblings', () => {
    mockStore([
      outerCall(1, 'tooluse_C', 'y = 2', 'Compute something'),
      outerReturn(2, 'tooluse_C', 'ok'),
      {
        type: 'tool_call',
        response_id: messageId,
        sequence: 3,
        timestamp: new Date(2026, 6, 5, 0, 0, 3).toISOString(),
        tool_name: 'xylem-workspace_UIAction',
        tool_id: 'tooluse_D',
        tool_args: { actions: '[]' },
      },
      {
        type: 'tool_return',
        response_id: messageId,
        sequence: 4,
        timestamp: new Date(2026, 6, 5, 0, 0, 4).toISOString(),
        tool_name: 'xylem-workspace_UIAction',
        tool_id: 'tooluse_D',
        result: 'Executed UI actions.',
      },
    ]);

    render(<EventStream messageId={messageId} />);

    // Both remain visible as top-level activities (one group of 2).
    expect(screen.getByText(/Used 2 tools/)).toBeInTheDocument();
  });
});

describe('ToolActivityEventRenderer work-step card', () => {
  function makeStepActivity(overrides: Partial<ToolActivityEvent> = {}): ToolActivityEvent {
    const call = outerCall(1, 'tooluse_A', "df = data.query('...')\nprint(df)", 'Fetch hazard data') as any;
    const ret = outerReturn(
      4,
      'tooluse_A',
      "<WorkspaceObject id='cedar-ds1' title='Hazards' rows=5>\n\nPreview:\nTotal rows: 5 | Showing first 5\n{'text': 'big dump'}\n\nFetched 5 hazards",
    ) as any;
    const childCall = nestedCall(2, 'cedar-abc', 'roots-platform-analytics_RunSQLQuery', 'tooluse_A') as any;
    const childRet = nestedReturn(3, 'cedar-abc', 'roots-platform-analytics_RunSQLQuery', 'tooluse_A') as any;
    return {
      type: 'tool_activity',
      response_id: messageId,
      sequence: 1,
      timestamp: call.timestamp,
      tool_id: 'tooluse_A',
      tool_name: 'execute_python',
      call,
      result: ret,
      children: [
        {
          type: 'tool_activity',
          response_id: messageId,
          sequence: 2,
          timestamp: childCall.timestamp,
          tool_id: 'cedar-abc',
          tool_name: 'roots-platform-analytics_RunSQLQuery',
          call: childCall,
          result: childRet,
        },
      ],
      ...overrides,
    };
  }

  it('renders description header with child count and nested rows on expand', () => {
    render(<ToolActivityEventRenderer event={makeStepActivity()} />);

    expect(screen.getByText('Fetch hazard data')).toBeInTheDocument();
    expect(screen.getByText(/1 tool call/)).toBeInTheDocument();

    // Expand the card → child row appears.
    fireEvent.click(screen.getByText('Fetch hazard data'));
    expect(screen.getByText('RootsPlatformAnalyticsRunSQLQuery')).toBeInTheDocument();
  });

  it('hides code behind a disclosure', () => {
    render(<ToolActivityEventRenderer event={makeStepActivity()} />);
    fireEvent.click(screen.getByText('Fetch hazard data'));

    expect(screen.queryByText(/data\.query/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Show code'));
    expect(screen.getByText(/data\.query/)).toBeInTheDocument();
  });

  it('dedupes WorkspaceObject reprs and preview dumps from stdout', () => {
    render(<ToolActivityEventRenderer event={makeStepActivity()} />);
    fireEvent.click(screen.getByText('Fetch hazard data'));

    // The agent's own print survives...
    expect(screen.getByText(/Fetched 5 hazards/)).toBeInTheDocument();
    // ...but the repr/preview the child row already covers is stripped.
    expect(screen.queryByText(/WorkspaceObject id=/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Total rows: 5/)).not.toBeInTheDocument();
  });

  it('stays auto-expanded while a child is still running (live stream)', () => {
    const running = makeStepActivity();
    running.children![0].result = null;
    render(<ToolActivityEventRenderer event={running} isStreaming />);

    // Auto-expanded (running): the child row is visible without a click.
    expect(screen.getByText('RootsPlatformAnalyticsRunSQLQuery')).toBeInTheDocument();
    expect(screen.getByText(/Running/)).toBeInTheDocument();
  });

  it('does not claim "running" after the stream has ended', () => {
    // Same unresolved child, but the generation is over (isStreaming=false):
    // the chat moved on and this call will never resolve. It must read as
    // "no result", not pulse "Running..." forever.
    const orphaned = makeStepActivity();
    orphaned.children![0].result = null;
    render(<ToolActivityEventRenderer event={orphaned} isStreaming={false} />);

    expect(screen.queryByText(/Running/)).not.toBeInTheDocument();
    expect(screen.getByText(/no result/i)).toBeInTheDocument();
  });

  it('shows proportional ok/failed metrics, not a lone failed badge', () => {
    // 2 children: one succeeds, one fails. The header must convey BOTH —
    // "mostly worked, one thing failed" reads very differently from "failed".
    const activity = makeStepActivity();
    const okChild = activity.children![0];
    const failChild = {
      ...okChild,
      tool_id: 'cedar-fail',
      call: { ...okChild.call, tool_id: 'cedar-fail' },
      result: {
        ...okChild.result!,
        tool_id: 'cedar-fail',
        result: { text: 'Error executing tool RunSQLQuery: boom' },
      },
    };
    activity.children = [okChild, failChild];
    render(<ToolActivityEventRenderer event={activity} />);

    // Succeeded count includes the step's own successful return (1) + ok child.
    expect(screen.getByText(/2 ok/)).toBeInTheDocument();
    // Badge AND step summary both name the failure — at least one match.
    expect(screen.getAllByText(/1 failed/).length).toBeGreaterThan(0);
  });

  it('shows a running count in the header while children stream', () => {
    const activity = makeStepActivity();
    activity.children![0].result = null;
    render(<ToolActivityEventRenderer event={activity} isStreaming />);

    expect(screen.getByText(/1 running/)).toBeInTheDocument();
  });

  it('keeps the ok tally after completion — chips must not vanish', () => {
    // Time-stable rule: a card that showed "1 ok · 1 running" while live
    // must show "2 ok" when done — not blink to nothing. Same for reloaded
    // history: multi-call groups always show their tallies.
    const done = makeStepActivity(); // step ok + 1 ok child = 2 tracked calls
    render(<ToolActivityEventRenderer event={done} isStreaming={false} />);

    expect(screen.getByText(/2 ok/)).toBeInTheDocument();
  });

  it('a single uniformly-successful call stays quiet', () => {
    const single = makeStepActivity();
    single.children = [];
    single.result!.result = 'all good';
    render(<ToolActivityEventRenderer event={single} isStreaming={false} />);

    expect(screen.queryByText(/1 ok/)).not.toBeInTheDocument();
    expect(screen.queryByText(/failed/)).not.toBeInTheDocument();
  });

  it('shows failure count in the collapsed header when a child errors', () => {
    const activity = makeStepActivity();
    activity.children![0].result!.result = {
      text: 'Error executing tool RunSQLQuery: upstream server exploded',
    };
    render(<ToolActivityEventRenderer event={activity} />);

    // Collapsed header already communicates the failure — no expand needed.
    expect(screen.getByText(/1 tool call, 1 failed/)).toBeInTheDocument();
  });

  it('shows a failed count when the step itself errors hard', () => {
    const activity = makeStepActivity();
    activity.children = [];
    activity.result!.result =
      'Traceback (most recent call last):\n  File "<execute_python>", line 3\nRuntimeError: boom';
    render(<ToolActivityEventRenderer event={activity} />);

    expect(screen.getAllByText(/1 failed|failed/).length).toBeGreaterThan(0);
  });

  it('renders UIAction calls as readable workspace changes', () => {
    const call = {
      type: 'tool_call',
      response_id: messageId,
      sequence: 1,
      timestamp: new Date().toISOString(),
      tool_name: 'xylem-workspace_UIAction',
      tool_id: 'tooluse_UI1',
      tool_args: {
        actions:
          '[{"action": "set_active_dataset", "dataset_id": "cedar-1"}, {"action": "fit_to_data"}]',
      },
    } as any;
    const ret = {
      type: 'tool_return',
      response_id: messageId,
      sequence: 2,
      timestamp: new Date().toISOString(),
      tool_name: 'xylem-workspace_UIAction',
      tool_id: 'tooluse_UI1',
      result: '',
    } as any;
    const activity: ToolActivityEvent = {
      type: 'tool_activity',
      response_id: messageId,
      sequence: 1,
      timestamp: call.timestamp,
      tool_id: 'tooluse_UI1',
      tool_name: 'xylem-workspace_UIAction',
      call,
      result: ret,
    };
    render(<ToolActivityEventRenderer event={activity} />);

    // Labeled by intent, not the raw tool name, and the summary says what
    // actually changed in the workspace.
    expect(screen.getByText('Adjusted the workspace')).toBeInTheDocument();
    expect(screen.queryByText('XylemWorkspaceUIAction')).not.toBeInTheDocument();
    expect(
      screen.getByText(/Activated dataset cedar-1 · Fit the map to the data/),
    ).toBeInTheDocument();
  });

  it('labels template-variable tool names as malformed calls', () => {
    const bogusCall = {
      type: 'tool_call',
      response_id: messageId,
      sequence: 1,
      timestamp: new Date().toISOString(),
      tool_name: '$FUNCTION_NAME',
      tool_id: 'tooluse_X',
      tool_args: {},
    } as any;
    const activity: ToolActivityEvent = {
      type: 'tool_activity',
      response_id: messageId,
      sequence: 1,
      timestamp: bogusCall.timestamp,
      tool_id: 'tooluse_X',
      tool_name: '$FUNCTION_NAME',
      call: bogusCall,
      result: null,
    };
    render(<ToolActivityEventRenderer event={activity} />);

    expect(screen.getByText('Malformed tool call')).toBeInTheDocument();
    expect(screen.queryByText('$FUNCTION_NAME')).not.toBeInTheDocument();
  });
});
