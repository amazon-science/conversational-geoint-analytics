/**
 * Contract of isPlatformWrite (tests/e2e/fuzz/platform-writes.ts): the fuzz
 * specs abort exactly the requests that would change platform-wide state —
 * writes to Entmoot's admin API and Xylem's gateway server registry — and let
 * every read, and every workspace-scoped write, through.
 */

import { isPlatformWrite } from '../../tests/e2e/fuzz/platform-writes';

const BASE = 'https://fangorn-review10.example.com';

describe('isPlatformWrite', () => {
  it.each([
    ['PUT', '/xylem/api/v1/gateway/servers/roots-mlops-training/tools/DeployRegisteredModel/override'],
    ['DELETE', '/xylem/api/v1/gateway/servers/roots-mlops-training/tools/DeployRegisteredModel/override'],
    ['DELETE', '/xylem/api/v1/gateway/servers/roots-mlops-training'],
    ['POST', '/xylem/api/v1/gateway/servers/roots-mlops-training/refresh'],
    ['POST', '/xylem/api/v1/gateway/servers'],
    ['PUT', '/entmoot/api/v1/admin/system-prompt'],
    ['POST', '/entmoot/api/v1/admin/system-prompt/reset'],
    ['PATCH', '/entmoot/api/v1/admin/skills/automl'],
    ['DELETE', '/entmoot/api/v1/admin/context-blocks/b1'],
    ['PUT', '/entmoot/api/v1/admin/llm/settings'],
    ['post', '/entmoot/api/v1/admin/skills'],
  ])('blocks %s %s', (method, path) => {
    expect(isPlatformWrite(method, `${BASE}${path}`)).toBe(true);
  });

  it.each([
    ['GET', '/xylem/api/v1/gateway/servers'],
    ['GET', '/xylem/api/v1/gateway/servers/roots-mlops-training/tools'],
    ['HEAD', '/entmoot/api/v1/admin/skills'],
    ['OPTIONS', '/entmoot/api/v1/admin/llm/settings'],
    ['GET', '/entmoot/api/v1/admin/system-prompt'],
  ])('lets the read %s %s through', (method, path) => {
    expect(isPlatformWrite(method, `${BASE}${path}`)).toBe(false);
  });

  it.each([
    ['POST', '/entmoot/api/v1/chat'],
    ['DELETE', '/entmoot/api/v1/scripts/s1'],
    ['POST', '/xylem/api/v1/gateway/mcp/'],
    ['POST', '/xylem/api/v1/objects/upload'],
    ['PUT', '/warden/api/v1/workspaces/w1'],
    ['POST', '/entmoot/api/v1/administrators-note'],
    ['POST', '/xylem/api/v1/gateway/serversfoo'],
  ])('lets the workspace-scoped write %s %s through', (method, path) => {
    expect(isPlatformWrite(method, `${BASE}${path}`)).toBe(false);
  });
});
