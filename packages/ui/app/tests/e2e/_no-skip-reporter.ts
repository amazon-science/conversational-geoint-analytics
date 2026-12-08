import type {
  FullResult,
  Reporter,
  TestCase,
  TestResult,
} from '@playwright/test/reporter';

/**
 * The unified E2E suite has an expected skip count of ZERO — every assertion
 * runs in every environment, parameterized on the active IdP. A skipped test
 * is a silent coverage hole masquerading as a pass, so any skip fails the run.
 */
export default class NoSkipReporter implements Reporter {
  private skipped: string[] = [];

  onTestEnd(test: TestCase, result: TestResult) {
    if (result.status === 'skipped') {
      this.skipped.push(test.titlePath().filter(Boolean).join(' › '));
    }
  }

  async onEnd(
    _result: FullResult,
  ): Promise<{ status: FullResult['status'] } | undefined> {
    if (this.skipped.length > 0) {
      console.error(
        `\n[no-skip] ${this.skipped.length} test(s) skipped — the unified suite forbids skips:\n` +
          this.skipped.map((t) => `  - ${t}`).join('\n'),
      );
      return { status: 'failed' };
    }
    return undefined;
  }
}
