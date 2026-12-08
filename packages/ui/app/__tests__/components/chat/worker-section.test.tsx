/**
 * WorkerSection — collapsed-header contract (#566, on #609's structure).
 *
 * Subagent sections stay collapsed by default, so the header is the ONLY thing
 * a user sees while a subagent works. Everything it must convey without being
 * opened is pinned here:
 *
 * - the source_id label, which is what keeps two same-role workers distinct
 *   (#609) and what the e2e specs select on;
 * - live vs terminal status, and the reload case where a "running" group on a
 *   non-streaming response is finished work, not live work;
 * - progress: top-level tool calls when there are any, else nothing — a raw
 *   event count would report streamed content deltas, and a subagent that has
 *   done nothing must not claim it has;
 * - the goal, ellipsizable with the full text available on hover;
 * - children render only once expanded.
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { WorkerSection } from '@/components/chat/worker-section';
import type { WorkerEventGroup } from '@/lib/utils/worker-partition';

function group(overrides: Partial<WorkerEventGroup> = {}): WorkerEventGroup {
  return {
    sourceId: 'scout#1',
    role: 'scout',
    goal: 'survey the harbour',
    status: 'running',
    firstSequence: 1,
    firstTimestamp: '2026-08-14T00:00:01Z',
    events: [],
    ...overrides,
  };
}

function renderSection(
  props: Partial<React.ComponentProps<typeof WorkerSection>> = {},
) {
  return render(
    <WorkerSection
      worker={props.worker ?? group()}
      toolCount={props.toolCount ?? 0}
      isStreaming={props.isStreaming}
    >
      <div>WORKER-BODY</div>
    </WorkerSection>,
  );
}

describe('WorkerSection header', () => {
  it('labels the section with the source_id and exposes it as a data hook', () => {
    // The ordinal is what distinguishes two workers of the same role, so the
    // label must carry the full source_id, not just the role.
    const { container } = renderSection({
      worker: group({ sourceId: 'scout#2', role: 'scout' }),
    });
    expect(screen.getByText('scout#2')).toBeInTheDocument();
    expect(
      container.querySelector('[data-worker-source-id="scout#2"]'),
    ).not.toBeNull();
  });

  it('keeps children hidden until expanded, then shows them', () => {
    renderSection();
    expect(screen.queryByText('WORKER-BODY')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('scout#1'));
    expect(screen.getByText('WORKER-BODY')).toBeInTheDocument();
    fireEvent.click(screen.getByText('scout#1'));
    expect(screen.queryByText('WORKER-BODY')).not.toBeInTheDocument();
  });

  it('stays collapsed while the worker is actively streaming', () => {
    // The reason the header carries a progress signal at all. The sibling tool
    // card auto-expands while running, so following that lead here (e.g.
    // `useState(isStreaming)`) is the realistic regression — and it would make
    // a multi-worker fan-out dump every subagent's output into the transcript
    // mid-turn.
    renderSection({
      worker: group({ status: 'running' }),
      isStreaming: true,
      toolCount: 2,
    });
    expect(screen.queryByText('WORKER-BODY')).not.toBeInTheDocument();
    // ...while still reporting what it is doing.
    expect(screen.getByText('2 tools')).toBeInTheDocument();
  });

  it('right-aligns the meta for a worker with no goal', () => {
    // The goal span is rendered unconditionally so the progress and chevron
    // stay right-aligned; making it conditional silently changes that layout.
    const { container } = renderSection({
      worker: group({ goal: '' }),
      toolCount: 1,
    });
    const spacer = container.querySelector('.flex-1.min-w-0');
    expect(spacer).not.toBeNull();
    expect(spacer!.textContent).toBe('');
    expect(screen.getByText('1 tool')).toBeInTheDocument();
  });

  it('clamps a long goal to one line without letting it dictate the layout', () => {
    const goal = 'a'.repeat(200);
    renderSection({ worker: group({ goal }) });
    const el = screen.getByText(goal);
    // The full text stays reachable on hover.
    expect(el).toHaveAttribute('title', goal);
    expect(el.className).toContain('min-w-0');
    // One line, but NOT via `truncate`: that sets `white-space: nowrap`, whose
    // min-content width is the whole string, so any flex ancestor missing
    // `min-w-0` gets stretched past the viewport and every message in the
    // conversation is clipped mid-word. Clamping leaves white-space normal.
    expect(el.className).toContain('line-clamp-1');
    expect(el.className).not.toContain('truncate');
  });

  describe('progress', () => {
    it('counts tool calls when the worker has made any', () => {
      renderSection({ toolCount: 3 });
      expect(screen.getByText('3 tools')).toBeInTheDocument();
    });

    it('uses the singular for a single tool call', () => {
      renderSection({ toolCount: 1 });
      expect(screen.getByText('1 tool')).toBeInTheDocument();
    });

    it('reports nothing for a prose-only worker rather than a raw event count', () => {
      // The tempting fallback is `worker.events.length`, but that counts
      // streamed content deltas: a worker that wrote one paragraph would
      // advertise "312 events" over a body showing one block — the same
      // header/body disagreement the tool count exists to avoid.
      renderSection({ toolCount: 0, isStreaming: true });
      expect(screen.queryByText(/\d+ (tool|event)/)).not.toBeInTheDocument();
    });

    it('reports nothing for a worker that has produced nothing yet', () => {
      renderSection({ toolCount: 0 });
      expect(screen.queryByText(/tool|event/)).not.toBeInTheDocument();
    });
  });

  describe('status', () => {
    it('pulses while the worker is live', () => {
      const { container } = renderSection({
        worker: group({ status: 'running' }),
        isStreaming: true,
      });
      expect(container.querySelector('.animate-ping')).not.toBeNull();
    });

    it('treats a running group on a settled response as finished, not live', () => {
      // Reloaded history carries no worker_end bracket, so the group's status
      // stays "running" forever. It must not pulse on a response that ended.
      const { container } = renderSection({
        worker: group({ status: 'running' }),
        isStreaming: false,
      });
      expect(container.querySelector('.animate-ping')).toBeNull();
      expect(container.querySelector('.bg-success')).not.toBeNull();
    });

    it('marks a failed worker on the card and the dot', () => {
      const { container } = renderSection({
        worker: group({ status: 'failed' }),
        isStreaming: true,
      });
      expect(container.querySelector('.bg-error')).not.toBeNull();
      expect(
        container.querySelector('[data-worker-source-id]')?.className,
      ).toContain('border-error/40');
    });

    it('marks a completed worker as successful', () => {
      const { container } = renderSection({
        worker: group({ status: 'completed' }),
        isStreaming: true,
      });
      expect(container.querySelector('.bg-success')).not.toBeNull();
      expect(container.querySelector('.animate-ping')).toBeNull();
    });
  });
});
