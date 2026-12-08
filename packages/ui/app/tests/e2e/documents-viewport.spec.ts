import { test, expect, type Page, type Request } from '@playwright/test';
import {
  enterWorkspace,
  cleanupWorkspace,
  EnterWorkspaceError,
  ENTER_WORKSPACE_TIMEOUT_MS,
} from './flows/_invariants';

/**
 * Document Upload viewport E2E — the presigned upload, end to end, from a real
 * browser into the real content bucket.
 *
 * The browser's PUT to S3 is the one step of the flow no other layer covers:
 * the SDK, hook and viewport unit tests all mock it, and the Xylem component
 * tests (`test_blob_upload.py`) PUT from a server-side client, which is never
 * subject to CORS. A missing or wrong bucket CORS rule therefore breaks the
 * feature completely with every other suite green. Here the PUT is cross-origin
 * exactly as a user's is, so that breakage fails this test.
 *
 * The upload is judged by `/upload/complete` answering 200 — Xylem HEADs the
 * object in S3 before closing it, so a 200 proves the bytes landed. The spec
 * resolves on whichever hop decides first (presign, PUT, complete), so a
 * failure names the hop that broke instead of timing out. Then it checks
 * what the user sees: the document listed with a `complete` status. The test
 * deletes it through the pane, which removes the bytes as well as the row.
 */

// The smallest well-formed single-page PDF: header, catalog, page tree, one
// empty page, xref, trailer. Xylem does not inspect the bytes; a real PDF keeps
// the fixture honest for anything downstream that does.
const MINIMAL_PDF = Buffer.from(
  [
    '%PDF-1.4',
    '1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj',
    '2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj',
    '3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 72 72] >> endobj',
    'xref',
    '0 4',
    '0000000000 65535 f ',
    'trailer << /Size 4 /Root 1 0 R >>',
    '%%EOF',
    '',
  ].join('\n'),
);

const DOCUMENTS_LABEL = 'Document Upload';

/**
 * Switch the viewport with `id` to the type labelled `label` through its header
 * menu; return its scoped locator.
 */
async function switchViewportTo(page: Page, id: string, label: string) {
  const viewport = page.locator(`[data-viewport-id="${id}"]`);
  const header = viewport.locator('div[class*="group/header"]');
  await header.hover();
  await header.locator('button').first().click({ force: true });

  const menu = page.locator('[role="menu"]');
  await expect(menu).toBeVisible({ timeout: 5000 });
  const option = menu.locator(`[role="menuitem"]:has-text("${label}")`);
  await option.scrollIntoViewIfNeeded();
  await option.click();
  await expect(menu).not.toBeVisible();

  // The same slot, now rendering the new pane. Assert on the header bar, not
  // the subtree, so pane content cannot false-pass the label check.
  await expect(header).toContainText(label);
  return viewport;
}

/** Id of the first viewport the workspace rendered. */
async function firstViewportId(page: Page): Promise<string> {
  const first = page.locator('[data-viewport-id]').first();
  // enterWorkspace has already waited for a viewport to render, so this is a
  // check, not a wait — the default expect timeout, not another cold budget.
  await expect(first).toBeVisible();
  const id = await first.getAttribute('data-viewport-id');
  expect(id, 'viewport has no data-viewport-id').toBeTruthy();
  return id!;
}

/** Switch the first viewport to Document Upload; return its scoped locator. */
async function openDocumentsViewport(page: Page) {
  return switchViewportTo(page, await firstViewportId(page), DOCUMENTS_LABEL);
}

/** The first decisive event of an upload, in the order the hops run. */
type UploadOutcome =
  | { step: 'presign'; status: number }
  | { step: 'put-blocked'; error: string }
  | { step: 'put-refused'; status: number }
  | { step: 'complete'; status: number }
  | { step: 'timeout' };

const UPLOAD_OUTCOME_TIMEOUT_MS = 30_000;

/** How long the list may take to show a completed upload, or drop a deleted one. */
const LIST_UPDATE_TIMEOUT_MS = 15_000;

/**
 * Everything the test does after `enterWorkspace`, sized from its own waits:
 * the upload outcome, the row appearing, the row going, plus 30s for switching
 * the viewport and `cleanupWorkspace`. Playwright charges beforeEach and
 * afterEach to the same per-test timeout, so this must sit ON TOP of the full
 * entry budget — borrowing generic slack let a slow-but-healthy cold entry eat
 * the upload's time and fail as a timeout instead of as the breakage this spec
 * is here to catch.
 */
const POST_ENTRY_BUDGET_MS =
  UPLOAD_OUTCOME_TIMEOUT_MS + 2 * LIST_UPDATE_TIMEOUT_MS + 30_000; // 90s

/** A PUT to another origin — the presigned upload to storage, never the API. */
function isStoragePut(req: Request, page: Page): boolean {
  return (
    req.method() === 'PUT' &&
    new URL(req.url()).origin !== new URL(page.url()).origin
  );
}

/**
 * Resolve as soon as ANY hop decides the upload, rather than waiting out a
 * timeout on `/upload/complete`: a browser-blocked PUT (CORS) never produces a
 * response at all, and the client then never calls complete, so waiting on
 * complete alone turns the one failure this spec exists to catch into an
 * opaque 30s timeout.
 */
function uploadOutcome(page: Page): Promise<UploadOutcome> {
  const never = new Promise<UploadOutcome>(() => {});
  const opts = { timeout: UPLOAD_OUTCOME_TIMEOUT_MS };
  // Losers keep waiting until the page closes; swallow their rejections.
  const guard = (p: Promise<UploadOutcome>) => p.catch(() => never);
  return Promise.race([
    guard(
      page
        .waitForResponse(
          (r) => r.url().includes('/upload/presign') && !r.ok(),
          opts,
        )
        .then((r) => ({ step: 'presign' as const, status: r.status() })),
    ),
    guard(
      page
        .waitForEvent('requestfailed', {
          // Only a PUT that never got a response was blocked. A PUT that
          // SUCCEEDED also fires requestfailed (net::ERR_ABORTED) once the
          // client drops its unread response body — uploadObject reads only
          // `response.ok` — so counting every requestfailed failed this spec
          // on uploads that worked. A CORS refusal is net::ERR_FAILED with
          // `response()` null.
          predicate: async (req) =>
            isStoragePut(req, page) && (await req.response()) === null,
          ...opts,
        })
        .then((req) => ({
          step: 'put-blocked' as const,
          error: req.failure()?.errorText ?? 'unknown',
        })),
    ),
    guard(
      page
        .waitForResponse((r) => isStoragePut(r.request(), page) && !r.ok(), opts)
        .then((r) => ({ step: 'put-refused' as const, status: r.status() })),
    ),
    guard(
      page
        .waitForResponse(
          (r) =>
            r.url().includes('/upload/complete') && r.request().method() === 'POST',
          opts,
        )
        .then((r) => ({ step: 'complete' as const, status: r.status() })),
    ),
    new Promise<UploadOutcome>((resolve) =>
      setTimeout(() => resolve({ step: 'timeout' }), UPLOAD_OUTCOME_TIMEOUT_MS),
    ),
  ]);
}

/** Name the hop that broke and its usual cause, for the assertion message. */
function describeOutcome(result: UploadOutcome, page: Page): string {
  const origin = new URL(page.url()).origin;
  switch (result.step) {
    case 'presign':
      return `POST /upload/presign answered ${result.status} — Xylem refused to open the upload`;
    case 'put-blocked':
      return (
        `the browser blocked the PUT to storage (${result.error}) — usually the ` +
        `content bucket's CORS rule does not admit this page's origin, ${origin} ` +
        `(storage-stack.ts dataBucketCorsOrigins)`
      );
    case 'put-refused':
      return `storage refused the PUT with ${result.status} — signature, content type or bucket policy`;
    case 'complete':
      return `POST /upload/complete answered ${result.status} — 409 means the bytes did not land`;
    case 'timeout':
      return `no upload hop resolved within ${UPLOAD_OUTCOME_TIMEOUT_MS}ms — did the file input reach the dropzone?`;
  }
}

test.describe('Document Upload viewport', () => {
  test.describe.configure({
    timeout: ENTER_WORKSPACE_TIMEOUT_MS + POST_ENTRY_BUDGET_MS,
  });

  let workspaceId: string | null = null;

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
    try {
      workspaceId = await enterWorkspace(page, 'E2E Document Upload');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
      throw e;
    }
  });

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  test('uploads a document straight to storage, lists it complete, and deletes it', async ({
    page,
  }, testInfo) => {
    // Make a failure say WHICH hop broke. A CORS refusal never produces a
    // response — it surfaces only as a failed request plus a console error.
    const failedRequests: string[] = [];
    const consoleErrors: string[] = [];
    page.on('requestfailed', (req) => {
      // Never record the URL's query string: a presigned URL is a credential.
      const url = new URL(req.url());
      failedRequests.push(
        `${req.method()} ${url.origin}${url.pathname} — ${req.failure()?.errorText}`,
      );
    });
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });

    const viewport = await openDocumentsViewport(page);
    const filename = `e2e-upload-${testInfo.testId}-${Date.now()}.pdf`;

    const outcome = uploadOutcome(page);
    await viewport.locator('[data-testid="documents-file-input"]').setInputFiles({
      name: filename,
      mimeType: 'application/pdf',
      buffer: MINIMAL_PDF,
    });

    let result: UploadOutcome = { step: 'timeout' };
    try {
      result = await outcome;
    } finally {
      await testInfo.attach('upload-diagnostics', {
        body: JSON.stringify({ result, failedRequests, consoleErrors }, null, 2),
        contentType: 'application/json',
      });
    }
    expect(result, describeOutcome(result, page)).toEqual({
      step: 'complete',
      status: 200,
    });

    // What the user sees: the document, listed, complete — and no error banner.
    const row = viewport.locator(
      `[data-testid="document-row"][data-document-title="${filename}"]`,
    );
    await expect(row).toBeVisible({ timeout: LIST_UPDATE_TIMEOUT_MS });
    await expect(row).toHaveAttribute('data-status', 'complete');
    await expect(viewport.getByText(/upload\(s\) failed|Upload failed/)).toHaveCount(0);

    // Delete through the pane; the row must go (Xylem removes bytes + row).
    await row.getByRole('button', { name: `Delete ${filename}` }).click();
    await expect(row).toHaveCount(0, { timeout: LIST_UPDATE_TIMEOUT_MS });
  });
});

// ---------------------------------------------------------------------------
// Document viewer: the original file, rendered in a real browser
// ---------------------------------------------------------------------------

/**
 * The artifacts viewport renders an uploaded PDF/PNG/JPEG from its presigned
 * download URL. Three things there can break only in a real browser, each with
 * every unit suite green (they mock `openPdf` and the hooks above it):
 *
 *  - the bundler resolving pdf.js's worker URL (a PDF never paints);
 *  - the bucket's CORS rule for GET, which pdf.js needs to fetch the bytes
 *    (the upload spec above only covers PUT);
 *  - the CSP: an <img> loading from S3 is blocked unless `img-src` names the S3
 *    host. The dev server's permissive CSP hides that, so the CSP half of this
 *    test bites in the production-build review/integ environments.
 *
 * Each document is uploaded, opened the way a user does (Explorer -> Open
 * Artifact), and judged by what is on screen: a PDF page canvas with a real
 * size, or an <img> the browser actually decoded (naturalWidth > 0, which a
 * blocked or failed load never has). Any CSP violation or failed request while
 * the viewer loads fails the test and is named in the message.
 */

/** A single-page PDF with a correct xref table and a visible filled square. */
function buildPdf(): Buffer {
  const content = '0.2 0.4 0.8 rg 20 20 160 160 re f';
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R /Resources << >> >>',
    `<< /Length ${content.length} >>\nstream\n${content}\nendstream`,
  ];
  let body = '%PDF-1.4\n';
  const offsets: number[] = [];
  objects.forEach((obj, i) => {
    offsets.push(body.length);
    body += `${i + 1} 0 obj\n${obj}\nendobj\n`;
  });
  const xrefAt = body.length;
  body += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const off of offsets) body += `${String(off).padStart(10, '0')} 00000 n \n`;
  body += `trailer << /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xrefAt}\n%%EOF\n`;
  return Buffer.from(body, 'latin1');
}

// A valid 16x16 solid-colour PNG.
const PNG_16X16 = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAFklEQVR4nGPQqDhBEmIY1TCqYfhqAADDSmgQBaIOewAAAABJRU5ErkJggg==',
  'base64',
);

const VIEWER_DOCUMENTS = [
  { kind: 'PDF', ext: 'pdf', mimeType: 'application/pdf', buffer: buildPdf() },
  { kind: 'PNG', ext: 'png', mimeType: 'image/png', buffer: PNG_16X16 },
] as const;

/** Budget for the viewer steps that follow entry and the upload itself. */
const VIEWER_RENDER_TIMEOUT_MS = 20_000;
const VIEWER_POST_ENTRY_BUDGET_MS =
  UPLOAD_OUTCOME_TIMEOUT_MS + 3 * LIST_UPDATE_TIMEOUT_MS + VIEWER_RENDER_TIMEOUT_MS + 30_000;

test.describe('Document viewer', () => {
  test.describe.configure({
    timeout: ENTER_WORKSPACE_TIMEOUT_MS + VIEWER_POST_ENTRY_BUDGET_MS,
  });

  let workspaceId: string | null = null;

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies({ name: 'fangorn_session_data' });
    await page.context().clearCookies({ name: '__Secure-fangorn_session_data' });
    // Collect CSP violations where they are raised: the page. A console error
    // alone can be missed or reworded; the event is the platform's own signal.
    await page.addInitScript(() => {
      (window as unknown as { __cspViolations: string[] }).__cspViolations = [];
      document.addEventListener('securitypolicyviolation', (e) => {
        (window as unknown as { __cspViolations: string[] }).__cspViolations.push(
          `${e.violatedDirective} blocked ${e.blockedURI.split('?')[0]}`,
        );
      });
    });
    try {
      workspaceId = await enterWorkspace(page, 'E2E Document Viewer');
    } catch (e) {
      if (e instanceof EnterWorkspaceError) workspaceId = e.workspaceId;
      throw e;
    }
  });

  test.afterEach(async ({ page }) => {
    await cleanupWorkspace(page, workspaceId);
    workspaceId = null;
  });

  for (const doc of VIEWER_DOCUMENTS) {
    test(`renders an uploaded ${doc.kind} in Artifacts with no CSP violation or failed request`, async ({
      page,
    }, testInfo) => {
      const viewportId = await firstViewportId(page);
      const filename = `e2e-viewer-${testInfo.testId}-${Date.now()}.${doc.ext}`;

      // 1. Upload it through the real pane and require the bytes to have landed.
      const documents = await switchViewportTo(page, viewportId, DOCUMENTS_LABEL);
      const outcome = uploadOutcome(page);
      await documents.locator('[data-testid="documents-file-input"]').setInputFiles({
        name: filename,
        mimeType: doc.mimeType,
        buffer: doc.buffer,
      });
      const uploaded = await outcome;
      expect(uploaded, describeOutcome(uploaded, page)).toEqual({
        step: 'complete',
        status: 200,
      });
      const row = documents.locator(
        `[data-testid="document-row"][data-document-title="${filename}"]`,
      );
      await expect(row).toBeVisible({ timeout: LIST_UPDATE_TIMEOUT_MS });
      await expect(row).toHaveAttribute('data-status', 'complete');

      // 2. From here on, record anything that would break the viewer. A request
      //    the app itself cancels (pdf.js dropping a range request, a superseded
      //    image) reports net::ERR_ABORTED and is not a failure; a CORS refusal
      //    is net::ERR_FAILED and a CSP block net::ERR_BLOCKED_BY_CSP.
      const failures: string[] = [];
      page.on('requestfailed', (req) => {
        const reason = req.failure()?.errorText ?? 'unknown';
        if (reason === 'net::ERR_ABORTED') return;
        // Never record the query string: a presigned URL is a credential.
        const url = new URL(req.url());
        failures.push(`requestfailed ${req.method()} ${url.origin}${url.pathname} — ${reason}`);
      });
      page.on('console', (msg) => {
        if (msg.type() === 'error' && /Content Security Policy|Refused to/i.test(msg.text())) {
          failures.push(`console: ${msg.text().split('?')[0]}`);
        }
      });

      // 3. Open it the way a user does: Explorer -> the document -> Open Artifact.
      const explorer = await switchViewportTo(page, viewportId, 'Explorer');
      await explorer.getByText(filename, { exact: true }).first().click();
      await explorer.getByRole('button', { name: 'Open Artifact' }).click();
      const artifacts = page
        .locator('[data-viewport-id]')
        .filter({
          has: page.locator('div[class*="group/header"]', { hasText: 'Artifacts' }),
        })
        .first();
      await expect(artifacts).toBeVisible({ timeout: VIEWER_RENDER_TIMEOUT_MS });

      // 4. Judge what is on screen, not that an element exists.
      if (doc.kind === 'PDF') {
        const canvas = artifacts.locator('canvas[aria-label$="page 1"]');
        await expect(canvas, 'PDF page 1 canvas').toBeVisible({
          timeout: VIEWER_RENDER_TIMEOUT_MS,
        });
        // pdf.js sets the backing store only once it has laid the page out, so a
        // 300x150 default canvas (no render ever started) is not a pass.
        await expect
          .poll(
            async () => {
              const box = await canvas.boundingBox();
              const backing = await canvas.evaluate((c: HTMLCanvasElement) => c.width);
              return !!box && box.width > 0 && box.height > 0 && backing > 0;
            },
            { message: 'PDF canvas has a non-zero rendered size', timeout: VIEWER_RENDER_TIMEOUT_MS },
          )
          .toBe(true);
        await expect(artifacts.getByText('Page 1 / 1')).toBeVisible();
      } else {
        const img = artifacts.locator('img').first();
        await expect(img, 'document <img>').toBeVisible({ timeout: VIEWER_RENDER_TIMEOUT_MS });
        // naturalWidth is 0 until the browser has fetched AND decoded the image,
        // so it is false for a CSP-blocked, CORS-blocked or expired URL.
        await expect
          .poll(() => img.evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth), {
            message: 'document <img> was fetched and decoded',
            timeout: VIEWER_RENDER_TIMEOUT_MS,
          })
          .toBeGreaterThan(0);
        const box = await img.boundingBox();
        expect(box && box.width > 0 && box.height > 0, 'image has a rendered size').toBe(true);
      }
      await expect(artifacts.getByText('Failed to load document')).toHaveCount(0);

      // 5. Nothing was blocked or refused on the way.
      const violations = await page.evaluate(
        () => (window as unknown as { __cspViolations: string[] }).__cspViolations,
      );
      await testInfo.attach('viewer-diagnostics', {
        body: JSON.stringify({ violations, failures }, null, 2),
        contentType: 'application/json',
      });
      expect(violations, 'CSP violations while loading the document').toEqual([]);
      expect(failures, 'failed requests while loading the document').toEqual([]);

      // 6. Delete it through the pane so the bytes go too, not just the workspace.
      const pane = await switchViewportTo(page, viewportId, DOCUMENTS_LABEL);
      const again = pane.locator(
        `[data-testid="document-row"][data-document-title="${filename}"]`,
      );
      await again.getByRole('button', { name: `Delete ${filename}` }).click();
      await expect(again).toHaveCount(0, { timeout: LIST_UPDATE_TIMEOUT_MS });
    });
  }
});
