# Fangorn UI

The analyst-facing web app: chat, map, datasets, scripts, and alerts. Next.js
App Router + React, served at `localhost:3000/` through the Envoy Gateway
alongside the platform services.

- Package name: `chat-workbench-ui` (npm workspace)
- Wider system: [Web UI container](../../../docs/architecture/containers/ui.md)
  and [Web UI component](../../../docs/architecture/components/ui.md)

## Tech stack

| Concern | Choice |
|---|---|
| Framework | Next.js 16 (App Router), React 19, TypeScript |
| Styling | Tailwind CSS 4, Radix primitives |
| Server state | React Query (`@tanstack/react-query`) |
| Client state | Zustand |
| Auth | Better Auth — server-side sessions in HttpOnly cookies |
| Map | deck.gl + react-map-gl |
| Tests | jest (unit), Playwright (E2E) |

## Getting started

The UI is normally run **inside the cluster**, where Next.js dev mode gives you
HMR against the real backend:

```bash
make dev              # from the repo root — brings up everything
```

Edit anything under `packages/ui/app/` and the browser updates. That is the
expected loop; see [Local development](../../../docs/deployment/local-development.md).

To run just the dev server against an already-running platform:

```bash
cd packages/ui/app
npm install           # or `npm install` at the repo root for all workspaces
npm run dev
```

## Layout

```
packages/ui/app/
├── app/            # App Router routes and layouts
├── components/     # React components (chat, map, datasets, header, ui primitives)
├── hooks/          # Shared hooks
├── lib/            # API clients, auth, Zustand stores, env parsing
├── auth.ts         # Better Auth server config export
├── proxy.ts        # CSP headers + protected-route cookie checks (Next.js 16)
├── __tests__/      # jest unit tests
└── tests/          # Playwright E2E specs
```

## How state is organised

Three layers, chosen by what owns the truth:

```mermaid
graph TD
    Components["React components"]

    Components --> RQ["React Query<br/>server state: datasets,<br/>messages, scripts"]
    Components --> Z["Zustand<br/>client state: UI settings,<br/>map view, notifications"]
    Components --> Ctx["React Context<br/>session and theme"]

    RQ --> API["Platform API<br/>(xylem, entmoot, warden)"]
    Z --> Browser["Browser storage"]
```

- **React Query** — anything the backend owns. Handles caching, refetching, and
  mutations.
- **Zustand** — anything only the browser owns. Slices live in `lib/store/`.
- **React Context** — session and theme: global, rarely changing.

Live plan/chat updates arrive over Server-Sent Events rather than polling; the
event pipeline and how to add a notification source are documented in
[`AGENTS.md`](../../../AGENTS.md).

### How data is fetched

Components never call the backend directly. They call a hook, the hook uses React
Query, and React Query goes through the typed SDK client in `lib/sdk/`:

```mermaid
graph LR
    C["Component"] -->|calls| H["Hook<br/>(hooks/use-*.ts)"]
    H -->|useQuery / useMutation| RQ["React Query"]
    RQ -->|typed client| SDK["lib/sdk/"]
    SDK -->|HTTP| API["Platform API"]
```

Keeping that order means caching, invalidation, and error handling live in one
layer instead of being reinvented per component.

## Authentication

Better Auth runs **server-side** in the Next.js app. The browser never holds a
token: it holds an HttpOnly session cookie, and route handlers under
`app/api/auth/` exchange it for upstream credentials.

```mermaid
sequenceDiagram
    participant User
    participant UI as Next.js (server)
    participant IdP as Keycloak / Cognito

    User->>UI: Sign in
    UI->>IdP: OIDC authorization redirect
    IdP-->>UI: Authorization code
    UI->>IdP: Exchange code for tokens (server-side)
    UI-->>User: Sets HttpOnly session cookie
    User->>UI: Subsequent requests carry the cookie
    UI->>UI: proxy.ts checks the cookie on protected routes
```

Keycloak is the local IdP (`analyst/analyst`, `admin/admin`); AWS environments
use Cognito. Because the cookie is HttpOnly, it must be set by a server
response — client-side `document.cookie` cannot create a valid session.

## Commands

```bash
npm run dev            # Next.js dev server (HMR)
npm run build          # production build
npm run lint           # eslint
npm run test           # jest
npm run test:e2e       # Playwright (needs a running cluster)
npm run test:e2e:headed
```

## Deployment

The UI ships as a container in the `fangorn` Helm chart
(`packages/infrastructure/helm/fangorn/templates/ui.yaml`) and runs as a pod in
the `fangorn-platform` namespace on k3s locally and EKS in AWS. Envoy Gateway
routes `/` to it. See [Deployment](../../../docs/deployment/index.md).
