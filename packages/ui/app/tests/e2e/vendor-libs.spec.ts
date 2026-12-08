import { test, expect } from '@playwright/test';

/**
 * Verify vendored JS libraries are accessible and load correctly.
 *
 * These tests don't require authentication — they hit static assets
 * served from public/vendor/. If these fail, artifact rendering with
 * Plotly/D3/Chart.js will silently break.
 */

test.describe('Vendored library loading', () => {
  test('plotly.js is served from /vendor/', async ({ request }) => {
    const response = await request.get('/vendor/plotly.min.js');
    expect(response.status()).toBe(200);
    const contentType = response.headers()['content-type'] || '';
    expect(contentType).toContain('javascript');
    const body = await response.text();
    expect(body.length).toBeGreaterThan(100_000);
    expect(body).toContain('Plotly');
  });

  test('d3.js is served from /vendor/', async ({ request }) => {
    const response = await request.get('/vendor/d3.min.js');
    expect(response.status()).toBe(200);
    const body = await response.text();
    expect(body.length).toBeGreaterThan(50_000);
  });

  test('chart.js is served from /vendor/', async ({ request }) => {
    const response = await request.get('/vendor/chart.min.js');
    expect(response.status()).toBe(200);
    const body = await response.text();
    expect(body.length).toBeGreaterThan(50_000);
  });

  test('vendored d3.js loads and executes in an iframe sandbox', async ({ page }) => {
    // Navigate to a public path that serves HTML. We use page.route() to serve
    // a minimal document at a /vendor/ subpath (public, no auth redirect) so the
    // test doesn't depend on `/` — which now 302s to the IdP unauthenticated.
    await page.route('**/vendor/__test-harness.html', (route) =>
      route.fulfill({ contentType: 'text/html', body: '<html><body></body></html>' }),
    );
    await page.goto('/vendor/__test-harness.html');

    const result = await page.evaluate(async () => {
      const res = await fetch('/vendor/d3.min.js');
      const d3Source = await res.text();

      const iframe = document.createElement('iframe');
      iframe.sandbox.add('allow-scripts');
      iframe.srcdoc = `
        <html><head>
          <script>${d3Source}<\/script>
        </head><body>
          <script>
            if (typeof d3 !== 'undefined' && d3.select) {
              window.parent.postMessage('LOADED', '*');
            } else {
              window.parent.postMessage('MISSING', '*');
            }
          <\/script>
        </body></html>
      `;
      document.body.appendChild(iframe);

      return new Promise<string>((resolve) => {
        const timeout = setTimeout(() => resolve('TIMEOUT'), 15000);
        window.addEventListener('message', (e) => {
          if (e.data === 'LOADED' || e.data === 'MISSING') {
            clearTimeout(timeout);
            resolve(e.data as string);
          }
        });
      });
    });

    expect(result).toBe('LOADED');
  });

  test('vendored plotly.js renders Plotly 2 chart code in an iframe sandbox', async ({ page }) => {
    await page.route('**/vendor/__test-harness.html', (route) =>
      route.fulfill({ contentType: 'text/html', body: '<html><body></body></html>' }),
    );
    await page.goto('/vendor/__test-harness.html');

    const result = await page.evaluate(async () => {
      const res = await fetch('/vendor/plotly.min.js');
      const plotlySource = await res.text();

      const iframe = document.createElement('iframe');
      iframe.sandbox.add('allow-scripts');
      iframe.srcdoc = `
        <html><head>
          <script>${plotlySource}<\/script>
        </head><body>
          <div id="chart" style="width:600px;height:400px"></div>
          <script>
            Plotly.newPlot('chart', [{ x: [1, 2, 3], y: [2, 1, 3] }], {
              title: 'Chart title',
              titlefont: { size: 30 },
              xaxis: { title: 'X axis' },
            }).then(() => {
              const legacyTraces = [
                { type: 'scattermapbox', lat: [0], lon: [0] },
                { type: 'heatmapgl', z: [[1, 2], [3, 4]] },
              ];
              window.parent.postMessage({
                title: document.querySelector('.gtitle')?.textContent ?? null,
                titleSize: document.querySelector('.gtitle')?.style.fontSize ?? null,
                xaxis: document.querySelector('.xtitle')?.textContent ?? null,
                legacyTraceErrors: (Plotly.validate(legacyTraces, {}) ?? []).length,
              }, '*');
            });
          <\/script>
        </body></html>
      `;
      document.body.appendChild(iframe);

      return new Promise<unknown>((resolve) => {
        const timeout = setTimeout(() => resolve('TIMEOUT'), 15000);
        window.addEventListener('message', (e) => {
          clearTimeout(timeout);
          resolve(e.data);
        });
      });
    });

    expect(result).toEqual({
      title: 'Chart title',
      titleSize: '30px',
      xaxis: 'X axis',
      legacyTraceErrors: 0,
    });
  });
});
