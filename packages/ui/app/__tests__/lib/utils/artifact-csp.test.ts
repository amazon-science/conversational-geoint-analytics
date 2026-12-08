/**
 * Artifact iframe CSP injection.
 *
 * srcdoc iframes inherit the parent page's CSP, whose connect-src allows AWS
 * endpoints — an exfiltration channel for prompt-injected beacon scripts in
 * agent-authored artifacts. withArtifactCsp injects a document-level meta CSP
 * that blocks every network request (artifacts are self-contained by contract).
 */

import {
  ARTIFACT_IFRAME_CSP,
  withArtifactCsp,
} from '@/lib/utils/artifact-csp';

describe('ARTIFACT_IFRAME_CSP', () => {
  it('blocks all network by default and never allows remote fetch', () => {
    expect(ARTIFACT_IFRAME_CSP).toContain("default-src 'none'");
    // No source list may re-open the network: no http(s), no 'self'.
    expect(ARTIFACT_IFRAME_CSP).not.toMatch(/https?:/);
    expect(ARTIFACT_IFRAME_CSP).not.toContain("'self'");
  });

  it('keeps inline chart scripts and styles working', () => {
    expect(ARTIFACT_IFRAME_CSP).toContain("script-src 'unsafe-inline'");
    expect(ARTIFACT_IFRAME_CSP).toContain("style-src 'unsafe-inline'");
  });
});

describe('withArtifactCsp', () => {
  it('injects the meta tag right after <head> when present', () => {
    const html =
      '<!DOCTYPE html><html><head><title>R</title></head><body>x</body></html>';
    const out = withArtifactCsp(html);
    expect(out).toContain('http-equiv="Content-Security-Policy"');
    // Meta must land inside head, before existing head content.
    expect(out.indexOf('Content-Security-Policy')).toBeLessThan(
      out.indexOf('<title>'),
    );
  });

  it('handles a head tag with attributes', () => {
    const out = withArtifactCsp('<html><head lang="en"><style></style></head></html>');
    expect(out.indexOf('Content-Security-Policy')).toBeLessThan(
      out.indexOf('<style>'),
    );
  });

  it('prepends for fragment documents without a head', () => {
    const out = withArtifactCsp('<div><h1>Report</h1></div>');
    expect(out.startsWith('<meta http-equiv="Content-Security-Policy"')).toBe(
      true,
    );
    expect(out).toContain('<h1>Report</h1>');
  });

  it('does not mistake <header> for <head> (prepends, not body-injects)', () => {
    // A semantic-HTML fragment with a <header> but no real <head>: the meta
    // must NOT land inside <header> in the body (http-equiv CSP there is
    // ignored by the browser — a silent no-op).
    const out = withArtifactCsp('<header><h1>R</h1></header><main>x</main>');
    expect(out.startsWith('<meta http-equiv="Content-Security-Policy"')).toBe(
      true,
    );
    // The meta precedes <header>, i.e. it was prepended, not injected after it.
    expect(out.indexOf('Content-Security-Policy')).toBeLessThan(
      out.indexOf('<header>'),
    );
  });

  it('injects exactly one meta tag', () => {
    const out = withArtifactCsp('<html><head></head><body></body></html>');
    expect(out.match(/Content-Security-Policy/g)).toHaveLength(1);
  });
});
