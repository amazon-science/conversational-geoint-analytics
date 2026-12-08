import type { Artifact } from '@/lib/store/chat-ui-slice';

/**
 * Remove a single markdown code fence wrapping an artifact's entire payload.
 *
 * Display-layer counterpart of the persist-side strip in the roots-platform-artifacts
 * SaveArtifact tool (heartwood document_validation.strip_enclosing_fence):
 * artifacts persisted before that guard still carry ```html … ``` wrappers,
 * which the HTML viewer would otherwise render as literal fence lines inside
 * the iframe. Only an OUTERMOST fence is wrapper noise; for markdown artifacts
 * a fence is stripped only when tagged markdown/md — a report may legitimately
 * start with a real code block.
 */
export function stripEnclosingFence(
  content: string,
  type: Artifact['type'],
): string {
  const stripped = content.trim();
  if (!stripped.startsWith('```')) return content;
  const lines = stripped.split('\n');
  if (lines.length < 2 || lines[lines.length - 1].trim() !== '```') {
    return content;
  }
  const fenceLang = lines[0].slice(3).trim().toLowerCase();
  if (type === 'markdown' && fenceLang !== 'markdown' && fenceLang !== 'md') {
    return content;
  }
  return lines.slice(1, -1).join('\n');
}
