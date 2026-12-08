/**
 * Human-readable narration for UI flow tests.
 *
 * TypeScript port of packages/tests/integration/fixtures/_narrate.py — same
 * intent and format (ASCII separators, truncation, one block per turn) so the
 * UI and API flow suites read the same way. A flow test is most useful when the
 * captured output tells the STORY of what happened, not just pass/fail.
 * Playwright surfaces console output for failing tests, so this narration is
 * exactly what you read when a flow breaks.
 */

const BANNER = '='.repeat(72);
const RULE = '-'.repeat(72);
const TRUNC = 600;

function truncate(text: string, limit: number): string {
  const t = text.replace(/\s+/g, ' ').trim();
  return t.length <= limit ? t : `${t.slice(0, limit - 3)}...`;
}

/** Upfront banner naming the flow and the steps it will exercise. */
export function describeFlow(name: string, ...steps: string[]): void {
  const lines = ['', BANNER, `FLOW: ${name}`];
  if (steps.length) {
    lines.push(RULE, 'Sequence:');
    steps.forEach((s, i) => lines.push(`  ${i + 1}. ${truncate(s, 200)}`));
  }
  lines.push(BANNER);
  console.log(lines.join('\n'));
}

/** One block describing a single agent turn: what the user said and what the agent replied. */
export function turn(index: number, userMessage: string, assistantText: string): void {
  console.log(
    [
      '',
      `--- Turn ${index} ${RULE.slice(`--- Turn ${index} `.length)}`,
      `USER: ${truncate(userMessage, 300)}`,
      `AGENT: ${truncate(assistantText || '(empty)', TRUNC)}`,
    ].join('\n'),
  );
}

/** Print the observed UI state at a checkpoint, for reading alongside the turn. */
export function observed(state: Record<string, unknown>): void {
  console.log(`OBSERVED: ${truncate(JSON.stringify(state), 400)}`);
}
