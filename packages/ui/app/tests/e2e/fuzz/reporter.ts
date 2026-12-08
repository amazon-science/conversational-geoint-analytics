import * as fs from 'fs';
import * as path from 'path';
import { ActionResult } from './actions';

export interface FuzzIssue {
  id: string;
  severity: 'crash' | 'error' | 'warning';
  title: string;
  description: string;
  route: string;
  actions: ActionResult[];
  consoleErrors: string[];
  screenshotPath?: string;
  timestamp: number;
  seed: number;
  actionIndex: number;
}

export interface FuzzReport {
  runId: string;
  seed: number;
  startedAt: string;
  completedAt: string;
  totalActions: number;
  issues: FuzzIssue[];
  routes: string[];
  summary: {
    crashes: number;
    errors: number;
    warnings: number;
  };
}

export class FuzzReporter {
  private issues: FuzzIssue[] = [];
  private outputDir: string;

  constructor(outputDir: string) {
    this.outputDir = outputDir;
    fs.mkdirSync(outputDir, { recursive: true });
    fs.mkdirSync(path.join(outputDir, 'screenshots'), { recursive: true });
  }

  addIssue(issue: FuzzIssue): void {
    const isDuplicate = this.issues.some(
      (existing) =>
        existing.title === issue.title && existing.route === issue.route,
    );
    if (!isDuplicate) {
      this.issues.push(issue);
    }
  }

  getIssues(): FuzzIssue[] {
    return this.issues;
  }

  generateReport(seed: number, totalActions: number, routes: string[], startedAt: Date): FuzzReport {
    const report: FuzzReport = {
      runId: `fuzz-${seed}-${Date.now()}`,
      seed,
      startedAt: startedAt.toISOString(),
      completedAt: new Date().toISOString(),
      totalActions,
      issues: this.issues,
      routes,
      summary: {
        crashes: this.issues.filter((i) => i.severity === 'crash').length,
        errors: this.issues.filter((i) => i.severity === 'error').length,
        warnings: this.issues.filter((i) => i.severity === 'warning').length,
      },
    };

    const jsonPath = path.join(this.outputDir, 'fuzz-report.json');
    fs.writeFileSync(jsonPath, JSON.stringify(report, null, 2));

    const htmlPath = path.join(this.outputDir, 'fuzz-report.html');
    fs.writeFileSync(htmlPath, this.renderHtml(report));

    return report;
  }

  private renderHtml(report: FuzzReport): string {
    const issueRows = report.issues
      .map(
        (issue) => `
      <tr class="issue-${issue.severity}">
        <td>${issue.severity.toUpperCase()}</td>
        <td>${escapeHtml(issue.title)}</td>
        <td><code>${escapeHtml(issue.route)}</code></td>
        <td>${escapeHtml(issue.description)}</td>
        <td>
          ${issue.screenshotPath ? `<a href="${issue.screenshotPath}">screenshot</a>` : '-'}
        </td>
        <td>
          <details>
            <summary>${issue.actions.length} actions</summary>
            <pre>${escapeHtml(JSON.stringify(issue.actions.slice(-5), null, 2))}</pre>
          </details>
        </td>
        <td>
          ${issue.consoleErrors.length > 0 ? `<details><summary>${issue.consoleErrors.length} errors</summary><pre>${escapeHtml(issue.consoleErrors.join('\n'))}</pre></details>` : '-'}
        </td>
      </tr>`,
      )
      .join('\n');

    return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Fuzz Report - ${report.runId}</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 2rem; background: #0d1117; color: #c9d1d9; }
    h1 { color: #58a6ff; }
    table { border-collapse: collapse; width: 100%; margin-top: 1rem; }
    th, td { border: 1px solid #30363d; padding: 0.5rem; text-align: left; vertical-align: top; }
    th { background: #161b22; }
    .issue-crash td:first-child { color: #f85149; font-weight: bold; }
    .issue-error td:first-child { color: #d29922; font-weight: bold; }
    .issue-warning td:first-child { color: #8b949e; }
    .summary { display: flex; gap: 2rem; margin: 1rem 0; }
    .stat { padding: 1rem; border-radius: 6px; background: #161b22; border: 1px solid #30363d; }
    .stat-crash { border-color: #f85149; }
    .stat-error { border-color: #d29922; }
    .stat-warning { border-color: #8b949e; }
    .stat h3 { margin: 0; }
    .stat p { margin: 0.5rem 0 0; font-size: 2rem; font-weight: bold; }
    pre { background: #161b22; padding: 0.5rem; border-radius: 4px; overflow-x: auto; font-size: 0.8rem; }
    code { background: #161b22; padding: 0.2rem 0.4rem; border-radius: 3px; }
    details summary { cursor: pointer; color: #58a6ff; }
    .meta { color: #8b949e; margin-bottom: 1rem; }
  </style>
</head>
<body>
  <h1>Fuzz Test Report</h1>
  <div class="meta">
    <p>Run ID: <code>${report.runId}</code> | Seed: <code>${report.seed}</code></p>
    <p>Started: ${report.startedAt} | Completed: ${report.completedAt}</p>
    <p>Total actions: ${report.totalActions} | Routes tested: ${report.routes.join(', ')}</p>
    <p><strong>Reproduce:</strong> <code>FUZZ_SEED=${report.seed} npm run test:e2e:fuzz</code></p>
  </div>

  <div class="summary">
    <div class="stat stat-crash"><h3>Crashes</h3><p>${report.summary.crashes}</p></div>
    <div class="stat stat-error"><h3>Errors</h3><p>${report.summary.errors}</p></div>
    <div class="stat stat-warning"><h3>Warnings</h3><p>${report.summary.warnings}</p></div>
  </div>

  ${report.issues.length === 0 ? '<p>No issues found.</p>' : `
  <table>
    <thead>
      <tr>
        <th>Severity</th>
        <th>Title</th>
        <th>Route</th>
        <th>Description</th>
        <th>Screenshot</th>
        <th>Actions</th>
        <th>Console</th>
      </tr>
    </thead>
    <tbody>
      ${issueRows}
    </tbody>
  </table>`}
</body>
</html>`;
  }
}

function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
