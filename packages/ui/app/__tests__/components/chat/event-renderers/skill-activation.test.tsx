/**
 * Skill activation rendering — contract tests (#566).
 *
 * Activating a skill returns the ENTIRE playbook (plus the appended live SDK
 * reference) as the `skills` tool result — tens of KB of markdown. Through the
 * generic result path that became a wall of pre-wrapped text that buried the
 * conversation. It must instead read as a one-line statement, with the playbook
 * behind a disclosure:
 *
 * - The label is a statement about what loaded ("Loaded X skill"), never the
 *   humanised tool name ("Skills"), and it is tense-correct while in flight.
 * - The playbook is NOT rendered until asked for — including while streaming,
 *   where every other running tool card auto-expands.
 * - Clicking reveals the playbook as rendered markdown.
 * - The header carries no result summary: it would either repeat the label or
 *   re-dump the playbook.
 * - A rejected activation (unknown name / missing argument) says so rather
 *   than reading as a successful load.
 * - Grouped with other tool calls, the row keeps the same presentation — the
 *   lead stream and a worker sub-stream share these components, so this is
 *   also what makes the two render identically.
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import ToolActivityEventRenderer, {
  ToolActivityGroupRenderer,
} from '@/components/chat/event-renderers/tool-activity-event-renderer';
import type { ToolActivityEvent } from '@/lib/services/streaming-types';

const messageId = 'resp-skill';
let seq = 0;

/** A long playbook, as the plugin really returns it. */
const PLAYBOOK = [
  '# Spatial analytics',
  '',
  'Build tracks first, then score deviation.',
  '',
  '## Pipeline',
  '1. segment_tracks(dataset)',
  '2. build_kde(tracks)',
  '3. find_hotspots(kde)',
].join('\n');

function makeActivity(
  toolName: string,
  result: unknown,
  opts: { toolArgs?: Record<string, unknown>; noResult?: boolean } = {},
): ToolActivityEvent {
  seq += 1;
  const toolId = `tool-${seq}`;
  const ts = new Date(2026, 7, 14, 0, 0, seq).toISOString();
  const call = {
    type: 'tool_call',
    response_id: messageId,
    sequence: seq,
    timestamp: ts,
    tool_name: toolName,
    tool_id: toolId,
    tool_args: opts.toolArgs ?? {},
  } as never;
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
      } as never);
  return {
    type: 'tool_activity',
    response_id: messageId,
    sequence: seq,
    timestamp: ts,
    tool_id: toolId,
    tool_name: toolName,
    call,
    result: ret,
  };
}

const skillActivity = (
  skillName: string | undefined,
  result: unknown,
  noResult = false,
) =>
  makeActivity('skills', result, {
    toolArgs: skillName === undefined ? {} : { skill_name: skillName },
    noResult,
  });

describe('skill activation — one-line statement, not a wall of markdown', () => {
  it('labels the activation by what loaded, not by the tool name', () => {
    render(
      <ToolActivityEventRenderer
        event={skillActivity('spatial-analytics', PLAYBOOK)}
      />,
    );
    expect(
      screen.getByText('Loaded spatial-analytics skill'),
    ).toBeInTheDocument();
    expect(screen.queryByText('Skills')).not.toBeInTheDocument();
  });

  it('does not render the playbook until asked', () => {
    render(
      <ToolActivityEventRenderer
        event={skillActivity('spatial-analytics', PLAYBOOK)}
      />,
    );
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
    expect(screen.queryByText(/segment_tracks/)).not.toBeInTheDocument();
  });

  it('offers no disclosure at all while the activation is in flight', () => {
    // An in-flight activation has nothing to disclose yet. This is what keeps a
    // playbook from being auto-opened: every other running tool card expands
    // itself, and the body would open with it if `hasDetail` said yes.
    render(
      <ToolActivityGroupRenderer
        activities={[skillActivity('script-authoring', null, true)]}
        isStreaming
      />,
    );
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
    expect(screen.queryByTestId('lucide-chevronup')).not.toBeInTheDocument();
    expect(screen.queryByTestId('lucide-chevrondown')).not.toBeInTheDocument();
  });

  it('keeps the playbook closed inside a group that auto-expanded mid-stream', () => {
    // The dominant real shape: the agent activates a skill (resolved) and then
    // runs code (still running) in the same group. An unresolved sibling makes
    // the GROUP auto-expand, so the only thing keeping the playbook off screen
    // is the row's own collapsed default. Nothing else guards it — the
    // expanded-body guard covers the unresolved case, not this one — so a row
    // that followed the card's `!allDone` rule would dump the whole document
    // into the transcript un-asked, mid-turn.
    render(
      <ToolActivityGroupRenderer
        activities={[
          skillActivity('spatial-analytics', PLAYBOOK),
          makeActivity('run_sql_query', null, { noResult: true }),
        ]}
        isStreaming
      />,
    );

    // The group is open (its rows are on screen) …
    expect(screen.getByText('Loaded spatial-analytics skill')).toBeInTheDocument();
    // … but the playbook is not.
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
    expect(screen.queryByText(/segment_tracks/)).not.toBeInTheDocument();

    // Still reachable on demand.
    fireEvent.click(screen.getByText('Loaded spatial-analytics skill'));
    expect(screen.getByTestId('markdown').textContent).toContain('segment_tracks');
  });

  it('stays collapsed once the playbook has arrived', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[skillActivity('script-authoring', PLAYBOOK)]}
        isStreaming
      />,
    );
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
    // Collapsed, but the playbook IS reachable.
    expect(screen.getByTestId('lucide-chevrondown')).toBeInTheDocument();
  });

  it('reveals the playbook as rendered markdown when clicked', () => {
    render(
      <ToolActivityEventRenderer
        event={skillActivity('spatial-analytics', PLAYBOOK)}
      />,
    );
    fireEvent.click(screen.getByText('Loaded spatial-analytics skill'));
    const md = screen.getByTestId('markdown');
    expect(md.textContent).toContain('segment_tracks');
    expect(md.textContent).toContain('Spatial analytics');
  });

  it('carries no result summary in the header, even for a SHORT result', () => {
    // A long playbook is suppressed anyway by the generic one-line/80-char
    // rule, so only a short result exercises the skill branch — and the
    // plugin's real short replies are exactly these.
    render(
      <ToolActivityEventRenderer
        event={skillActivity(
          'empty-skill',
          "Skill 'empty-skill' activated (no instructions available).",
        )}
      />,
    );
    expect(screen.getByText('Loaded empty-skill skill')).toBeInTheDocument();
    // The em-dash summary tail is how every other card appends its result.
    expect(screen.queryByText(/—/)).not.toBeInTheDocument();
    expect(screen.queryByText(/no instructions available/)).not.toBeInTheDocument();
    // Nothing to disclose, so no affordance to open.
    expect(screen.queryByTestId('lucide-chevrondown')).not.toBeInTheDocument();
  });

  it('reads as in-flight before the result arrives', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[skillActivity('spatial-analytics', null, true)]}
        isStreaming
      />,
    );
    expect(
      screen.getByText('Loading spatial-analytics skill'),
    ).toBeInTheDocument();
  });

  it('falls back to an unnamed subject when the model omitted the argument', () => {
    render(
      <ToolActivityEventRenderer
        event={skillActivity(undefined, PLAYBOOK)}
      />,
    );
    expect(screen.getByText('Loaded skill')).toBeInTheDocument();
  });

  it('does not report an unknown skill as loaded', () => {
    render(
      <ToolActivityEventRenderer
        event={skillActivity(
          'no-such-skill',
          "Skill 'no-such-skill' not found. Available skills: spatial-analytics",
        )}
      />,
    );
    expect(screen.getByText('No no-such-skill skill available')).toBeInTheDocument();
    expect(screen.queryByText(/^Loaded/)).not.toBeInTheDocument();
  });

  it('loads a playbook that quotes the refusal, rather than reading as one', () => {
    // A refusal is told apart by how the result OPENS, not by the words
    // "Available skills:" appearing in it. A playbook that documents the skills
    // tool — which one teaching skill authoring plausibly does — would otherwise
    // report itself as missing the very skill it just delivered.
    const playbook = [
      '# Script authoring',
      '',
      'Load a playbook with `skills(skill_name)`. A name the plugin does not',
      "have is refused: \"Skill 'x' not found. Available skills: script-authoring\".",
    ].join('\n');
    render(
      <ToolActivityEventRenderer
        event={skillActivity('script-authoring', playbook)}
      />,
    );
    expect(screen.getByText('Loaded script-authoring skill')).toBeInTheDocument();
    expect(
      screen.queryByText('No script-authoring skill available'),
    ).not.toBeInTheDocument();
    // Classified as a playbook, so the body is markdown — not refusal prose.
    fireEvent.click(screen.getByText('Loaded script-authoring skill'));
    expect(screen.getByTestId('markdown').textContent).toContain('Script authoring');
  });

  it('shows the rejection reason on expand, as plain text not markdown', () => {
    render(
      <ToolActivityEventRenderer
        event={skillActivity(
          'no-such-skill',
          "Skill 'no-such-skill' not found. Available skills: spatial-analytics",
        )}
      />,
    );
    fireEvent.click(screen.getByText('No no-such-skill skill available'));
    expect(
      screen.getByText(/Available skills: spatial-analytics/),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
  });

  it('says how many subagents a spawn fanned out, in the right tense', () => {
    // The spawn card sits directly above the worker sections it produced, and a
    // bare "Spawn" is the only card in that story that doesn't say what it did.
    const tasks = { tasks: [{ role: 'alpha', goal: 'a' }, { role: 'beta', goal: 'b' }] };
    render(
      <ToolActivityEventRenderer
        event={makeActivity('spawn', '{"workers":[]}', { toolArgs: tasks })}
      />,
    );
    expect(screen.getByText('Spawned 2 subagents')).toBeInTheDocument();
    expect(screen.queryByText('Spawn')).not.toBeInTheDocument();
  });

  it('uses the singular and the in-flight tense for one running subagent', () => {
    render(
      <ToolActivityGroupRenderer
        activities={[
          makeActivity('spawn', null, {
            toolArgs: { tasks: [{ role: 'scout', goal: 'g' }] },
            noResult: true,
          }),
        ]}
        isStreaming
      />,
    );
    expect(screen.getByText('Spawning 1 subagent')).toBeInTheDocument();
  });

  it('marks the refused row itself, not just the group header', () => {
    // The badge and border are group-level. Inside an expanded group the row's
    // own status dot must read as a failure too, or someone scanning rows sees a
    // neutral bullet beside "No X skill available". Exactly one row is at fault,
    // so exactly one dot may be red.
    const { container } = render(
      <ToolActivityGroupRenderer
        activities={[
          skillActivity(
            'no-such-skill',
            "Skill 'no-such-skill' not found. Available skills: spatial-analytics",
          ),
          makeActivity('run_sql_query', 'Retrieved 12 rows'),
        ]}
      />,
    );
    // Collapsed groups render no rows; open it.
    fireEvent.click(screen.getByText('Used 2 tools'));
    expect(screen.getByText('No no-such-skill skill available')).toBeInTheDocument();

    // One row is at fault, so exactly one dot may be red. Zero means the
    // refused row rendered a neutral bullet.
    expect(container.querySelectorAll('span.rounded-full.bg-error')).toHaveLength(1);
  });

  it('reports a failure when the model omitted the argument', () => {
    // The plugin's other refusal, returned for an empty skill_name. It opens
    // with "Error:", so the generic error path claims it and no second template
    // has to be matched — a malformed call is a failure, not a missing skill.
    render(
      <ToolActivityEventRenderer
        event={skillActivity(
          '',
          'Error: skill_name is required. Available skills: spatial-analytics',
        )}
      />,
    );
    expect(screen.getByText('Failed to load skill')).toBeInTheDocument();
    expect(screen.queryByText(/^Loaded/)).not.toBeInTheDocument();
  });

  it('counts a rejected activation as a failure, not a success', () => {
    // The rejection is prose, so the generic classifier reads it as a success:
    // without special-casing, a failed activation renders as a neutral card and
    // adds to the green "N ok" tally — the opposite affordance to the truth.
    render(
      <ToolActivityGroupRenderer
        activities={[
          skillActivity(
            'no-such-skill',
            "Skill 'no-such-skill' not found. Available skills: spatial-analytics",
          ),
          makeActivity('run_sql_query', 'Retrieved 12 rows'),
        ]}
      />,
    );
    expect(screen.getByText('1 failed')).toBeInTheDocument();
    expect(screen.queryByText('2 ok')).not.toBeInTheDocument();
  });

  // Not every reply comes from the plugin body. Strands' tool decorator returns
  // an error result for anything failing around it, and the stream flattens it
  // to a bare "Error: ..." string with the status field dropped. Every other
  // tool gets this caught by classifyError; skills bypass that, so these are
  // the shapes that would otherwise render green as "Loaded X skill".
  const FRAMEWORK_ERRORS: Array<[string, string]> = [
    [
      'a missing required argument',
      'Error: Validation failed for input parameters: skill_name Field required',
    ],
    ['an exception inside the tool', 'Error: RuntimeError - sandbox unavailable'],
    [
      'a tool-execution wrapper error',
      'Error executing tool skills: KeyError: instructions',
    ],
  ];

  it.each(FRAMEWORK_ERRORS)(
    'reports %s as a failure, not a successful load',
    (_label, result) => {
      render(
        <ToolActivityGroupRenderer
          activities={[
            skillActivity('spatial-analytics', result),
            makeActivity('run_sql_query', 'Retrieved 12 rows'),
          ]}
        />,
      );
      expect(screen.getByText('1 failed')).toBeInTheDocument();
      expect(screen.queryByText('2 ok')).not.toBeInTheDocument();
      expect(screen.queryByText(/^Loaded/)).not.toBeInTheDocument();
    },
  );

  it('renders a framework error as plain text, never as a document', () => {
    render(
      <ToolActivityEventRenderer
        event={skillActivity(
          'spatial-analytics',
          'Error: RuntimeError - sandbox unavailable',
        )}
      />,
    );
    const label = screen.getByText('Failed to load spatial-analytics skill');
    fireEvent.click(label);
    expect(screen.getByText(/sandbox unavailable/)).toBeInTheDocument();
    // A traceback is not authored content; rendering it as markdown would
    // present a hard failure as a playbook.
    expect(screen.queryByTestId('markdown')).not.toBeInTheDocument();
  });

  it('turns the card border red for a failed activation', () => {
    const { container } = render(
      <ToolActivityEventRenderer
        event={skillActivity(
          'no-such-skill',
          "Skill 'no-such-skill' not found. Available skills: spatial-analytics",
        )}
      />,
    );
    expect(container.firstElementChild?.className).toContain('border-error/40');
  });

  it('marks the activation with a book, not the generic tool wrench', () => {
    render(
      <ToolActivityEventRenderer
        event={skillActivity('spatial-analytics', PLAYBOOK)}
      />,
    );
    expect(screen.getByTestId('lucide-bookopen')).toBeInTheDocument();
    expect(screen.queryByTestId('lucide-wrench')).not.toBeInTheDocument();
  });

  it('offers no disclosure for an instruction-less skill inside a group', () => {
    // The standalone card covers this too; the grouped row is a separate path.
    render(
      <ToolActivityGroupRenderer
        activities={[
          skillActivity(
            'empty-skill',
            "Skill 'empty-skill' activated (no instructions available).",
          ),
          makeActivity('run_sql_query', 'Retrieved 12 rows'),
        ]}
      />,
    );
    fireEvent.click(screen.getByText('Used 2 tools'));
    const row = screen.getByText('Loaded empty-skill skill');
    // Only the other tool's row is expandable, so exactly one chevron.
    expect(screen.getAllByTestId('lucide-chevrondown')).toHaveLength(1);
    fireEvent.click(row);
    expect(screen.queryByText(/no instructions available/)).not.toBeInTheDocument();
  });

  it('does not lend its presentation to a different tool whose name ends in "skills"', () => {
    render(
      <ToolActivityEventRenderer
        event={makeActivity('list_skills', 'spatial-analytics, script-authoring', {
          toolArgs: { skill_name: 'spatial-analytics' },
        })}
      />,
    );
    expect(screen.getByText('ListSkills')).toBeInTheDocument();
    expect(screen.queryByText(/^Loaded/)).not.toBeInTheDocument();
  });

  it('degrades without lying when the result was offloaded, not a playbook', () => {
    // The lead composes a ContextOffloader that can replace a large tool result
    // with a stub before it reaches the stream. The skill really did load, so
    // the statement stays true; what must not happen is reporting it as a
    // rejection or crashing on the unexpected shape.
    const offloaded =
      '[Offloaded: 1 blocks, ~5000 tokens]\nRetrieve with the reference below.\n\n# Spatial analytics\n\n[Stored references:]\n  ref-123';
    render(
      <ToolActivityEventRenderer
        event={skillActivity('spatial-analytics', offloaded)}
      />,
    );
    expect(
      screen.getByText('Loaded spatial-analytics skill'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByText('Loaded spatial-analytics skill'));
    expect(screen.getByTestId('markdown').textContent).toContain('Offloaded');
  });

  it('keeps the same presentation when grouped with other tool calls', () => {
    // The common real shape: the agent activates a skill, then runs code. The
    // group renders one row per activity through the shared row component.
    render(
      <ToolActivityGroupRenderer
        activities={[
          skillActivity('spatial-analytics', PLAYBOOK),
          makeActivity('run_sql_query', 'Retrieved 12 rows'),
        ]}
      />,
    );
    // A completed group collapses to its header; open it to see the rows.
    fireEvent.click(screen.getByText('Used 2 tools'));

    const skillRow = screen.getByText('Loaded spatial-analytics skill');
    expect(skillRow).toBeInTheDocument();
    // The other tool keeps its summary; the skill row has none to dump.
    expect(screen.getByText(/— Retrieved 12 rows/)).toBeInTheDocument();
    expect(screen.queryByText(/segment_tracks/)).not.toBeInTheDocument();

    fireEvent.click(skillRow);
    expect(screen.getByTestId('markdown').textContent).toContain(
      'segment_tracks',
    );
  });
});
