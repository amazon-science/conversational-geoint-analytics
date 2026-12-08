# Bring your own connector

How to add one custom data connector to Fangorn — including an air-gapped site
that starts from only the bundled container images, deploys **none** of the
example connectors (ESRI, OGC, STAC…), and talks to an API that
needs an **mTLS client cert (an NPE cert)** and a **custom CA bundle**.

## First decide: do you even need to build anything?

| Your upstream | What to do | Build an image? |
|---|---|---|
| A REST API with an **OpenAPI 3.x spec** | Deploy an instance of the bundled **generic OpenAPI connector** (`roots-connectors-openapi`), pointed at your spec. | **No** — the bundled `fangorn-python` image already ships `roots-connectors-openapi`. |
| An **OpenSearch / Elasticsearch** source | Deploy an instance of the bundled **OpenSearch connector** (`roots-connectors-opensearch`). | **No.** |
| Anything else (bespoke protocol/response) | Write a small Roots package and layer it onto the bundled image. | **Yes** — one offline `docker build`. |

The generic OpenAPI path is the simplest and covers most "it's an API" cases;
the rest of this page uses it as the running example and calls out the
custom-package differences at the end.

The bundled connectors (OpenSearch/Elasticsearch, STAC, ESRI, OGC, …) need no
build: deploy an instance with its own env vars and register it. The
deploy-then-register flow below (Steps 1–3) is identical for them — only the
connector image and the `ROOTS_<TYPE>_*` env vars differ. For OpenSearch,
deploy the `roots-connectors-opensearch` connector and set its `ROOTS_OPENSEARCH_*`
config; everything after that (mTLS certs, registration) matches the
OpenAPI example verbatim.

## The two TLS layers (don't conflate them)

Your NPE requirement touches only the **connector → your upstream API** hop:

- **Trusting the upstream's server cert** → the platform **CA bundle** (Step 2).
  Ready out of the box.
- **Presenting your NPE client cert (mTLS)** → the connector's **client cert**
  (Step 2). Delivered by a per-server `clientCert` secret mount.

The other hop — **Xylem → your connector** — is plain in-cluster HTTP; the
connector authenticates inbound calls via Warden. It registers with
`auth_strategy: service` (the default) and never sees your NPE cert. So nothing
about the NPE cert appears in registration.

---

## Step 1 — deploy ONLY your connector, none of the examples

**Drop the public-internet examples in one flag.** In
`config/deployments/<env>.yaml`:

```yaml
connectors:
  externalDataEnabled: false   # disables every component tagged external:true
                               # (ESRI, OGC, STAC, the openapi example…)
```

**Register your connector as a component — untagged.** In
`packages/infrastructure/config/components.yaml`, add your key **without**
`external: true`:

```yaml
components:
  roots-openapi-myapi: {}       # NOT external — see the warning below
```

> ⚠️ `external: true` means **only** "reaches the public internet." Your API is
> internal/on-prem (even over mTLS), so it is **not** external. If you tag it
> `external: true`, the `externalDataEnabled: false` you just set will disable
> the very connector you're adding.

**Declare the server instance.** In `helm/fangorn/values.yaml` (or your
`clusters/<env>/values.yaml`), under the connector's type:

```yaml
roots:
  openapi:
    servers:
      - name: roots-openapi-myapi        # must match the components.yaml key
        displayName: "My API"
        routePath: myapi
        resources:
          requests: {cpu: "500m", memory: "512Mi"}
          limits:   {cpu: "500m", memory: "512Mi"}
        env:
          ROOTS_OPENAPI_SPEC_URL: "https://myapi.internal/openapi.json"
          ROOTS_OPENAPI_INCLUDE_METHODS: "get"   # read-only mount (optional)
```

The chart sets the connector's Warden URL (`ROOTS_<TYPE>_WARDEN_URL`) and its S3
bucket (`ROOTS_<TYPE>_S3_BUCKET`) itself, so leave both out of `env`. The render
fails if `env` sets either one. A container that lists a name twice keeps the
last value, but a `helm upgrade` that renders the name once deletes it from the
pod; the deploy script handles that move (see
[Troubleshooting](verification-and-teardown.md#a-container-lost-an-env-var-after-an-upgrade)).

(For a custom package, the type key is your connector's name and you supply
`command`/`port` on the entry, since the chart has no built-in defaults for an
unknown type.)

---

## Step 2 — provide your CA bundle + NPE client cert (the certs manifest)

Don't create these secrets by hand — a hand-made secret is owned by nothing, so
a redeploy or another controller can reset it to a broken state (the highside
"randomly resets" failure). Instead **declare** the files once and let the deploy
materialize them **deterministically and immutably**.

Drop the PEM files in a `certs/` directory (git-ignored — the private key must
never be committed) and declare them in `config/deployments/<target>-certs.yaml`
(copy from `certs.example.yaml`):

```yaml
# config/deployments/<target>-certs.yaml
caBundle:
  secretName: npe-ca-bundle          # == trust.caBundleSecretName (below)
  file: ca.pem                       # under config/deployments/certs/
clientCerts:
  - secretName: myapi-npe-cert       # == the server's clientCert.secretName
    certFile: myapi.crt
    keyFile: myapi.key
```
```yaml
# config/deployments/<target>.yaml — point the platform at the CA bundle
trust:
  caBundleSecretName: npe-ca-bundle
```
```yaml
# the server entry from Step 1 — attach the client cert
      - name: roots-openapi-myapi
        clientCert:
          secretName: myapi-npe-cert   # certKey/keyKey/mountPath default to
                                        # tls.crt / tls.key / /etc/fangorn/client-cert
```

On deploy, `helm-deploy-fangorn.sh` runs `materialize-certs.sh`, which creates
each secret from those files *before* helm mounts it. Preview without deploying:

```bash
packages/infrastructure/scripts/materialize-certs.sh \
  --manifest packages/infrastructure/config/deployments/<target>-certs.yaml \
  --certs-dir packages/infrastructure/config/deployments/certs --dry-run
```

**Why it can't silently reset to a broken state:**
- **Deterministic** — every deploy re-materializes the secret from the files, so
  a clobbered/reset cert is *healed* by the next deploy instead of caused by it.
  The committed manifest + the files are the single source of truth. This heals
  the *secret*; a **running** pod keeps its already-mounted copy (a `subPath`
  secret mount is not refreshed by kubelet) until it restarts — rotation does not
  yet roll pods, which is a tracked follow-up.
- **Immutable** — the secret is created `immutable: true`, so no controller can
  rewrite its data in place; a rotation must delete it first (visible, blockable).
- **Fail-loud** — the OpenAPI and STAC connectors validate the mounted cert/CA
  at startup via `fangorn.heartwood.mcp.verify_tls_material` (parses cert+key, checks
  they match), which they reach through the one-call `config.mtls_cert()`
  accessor; a custom connector opts in the same way. A missing, empty,
  truncated, or mismatched file makes that pod **not-Ready immediately** with a
  clear message — instead of running and failing TLS opaquely per request
  (which is what "randomly broken" looks like).

The CA bundle is mounted into **every** pod and sets `SSL_CERT_FILE` /
`REQUESTS_CA_BUNDLE` / `AWS_CA_BUNDLE` / `NODE_EXTRA_CA_CERTS`; `httpx` honours
`SSL_CERT_FILE`, so the upstream server cert is trusted with no per-connector
config. The client cert sets `ROOTS_<TYPE>_CLIENT_CERT_PATH` / `_KEY_PATH`;
those fields are inherited by **every** connector config (from
`MCPServerSettings`), but a connector only presents the cert if it passes them
to its HTTP client — the OpenAPI and STAC connectors do (via
`config.mtls_cert()`), and a custom connector opts in the same one way.

> The CA file **replaces** the trust store — it does not union with public
> roots. Make `ca.pem` a **full bundle** covering every host the connector
> calls, or its other TLS calls break.

> By hand instead? You can `kubectl create secret generic npe-ca-bundle
> --from-file=ca.pem=…` / `kubectl create secret tls myapi-npe-cert --cert=…
> --key=…` (the chart consumes them by name) — but those are the un-owned secrets
> prone to the reset above. Prefer the manifest.

---

## Step 3 — deploy and register

Redeploy the platform chart, then register the connector with Xylem:

```bash
make register-servers-job     # in-cluster Job; required when auth is an
                              # externally-managed Keycloak (the air-gap case)
```

It reads your `servers[]` entry from the `fangorn-server-registry` ConfigMap,
waits for the pod's `/health`, and POSTs to `/api/v1/gateway/servers`. Your
connector is exposed to agents in `data.sources` only once its registry entry
carries `tool_group: data-layers` (set on the server's registry block — see the
server-list step above); a new connector *type* that omits it registers but
never appears in `dir(data.sources)`. Confirm it registered:

The platform image has no `curl`, so run Python inside the pod. The route
needs a bearer token with the `read` scope (`$TOKEN`) and returns a page,
`{"items": [...], "next_cursor": ..., "has_more": ...}`, so print the ids from
`items`:

```bash
kubectl exec -n fangorn-platform deploy/fangorn-xylem -- env TOKEN="$TOKEN" \
  python -c "import json, os, urllib.request as u; r = u.Request('http://localhost:8000/api/v1/gateway/servers', headers={'Authorization': 'Bearer ' + os.environ['TOKEN']}); print(*[s['id'] for s in json.load(u.urlopen(r))['items']], sep='\n')"
```

---

## Key knobs (reference)

| Concern | Where | Field / flag |
|---|---|---|
| Drop the example connectors | deployment config | `connectors.externalDataEnabled: false` |
| Register your connector | `components.yaml` (untagged) + `values.yaml` `roots.<type>.servers[]` | component key = server `name` |
| Provide CA + NPE cert files | `config/deployments/<target>-certs.yaml` + `certs/` (git-ignored) | `materialize-certs.sh` (immutable, deterministic) |
| Trust upstream server cert | deployment config | `trust.caBundleSecretName` → `global.caBundle` |
| Present NPE client cert | server entry | `clientCert.secretName` (+ `certKey`/`keyKey`/`mountPath`) |
| Fail loud on a broken cert | connector startup | `fangorn.heartwood.mcp.verify_tls_material` (pod not-Ready if cert/CA is missing/empty/mismatched) |
| Upstream base URL / spec | server `env` | `ROOTS_OPENAPI_SPEC_URL`, `ROOTS_OPENAPI_BASE_URL_OVERRIDE` |
| Non-cert upstream auth | server entry | `openapiCredentials.secretName` (api_key/basic/bearer) |
| Register in-cluster | `make register-servers-job` | — |

## Writing a custom connector package (a new connector *type*)

Only if your upstream fits **neither** generic connector (not OpenAPI-describable
and not OpenSearch-shaped). This is more work than the generic paths above,
because a new connector *type* is not yet auto-discovered by the chart — you add
it to several hardcoded per-type blocks by hand. (Making this dynamic so a new
type needs **zero** chart edits, and a shared HTTP-client factory for mTLS, are
both tracked as follow-ups.)

Copy `packages/roots/connectors/fangorn/roots/connectors/opensearch/` as the reference: a small MCP app that
authenticates to Warden, fetches data, and persists a `WorkspaceObject`. For an
NPE upstream you write **no config**: `client_cert_path` / `client_key_path` are
already on the `MCPServerSettings` base your config subclasses, so in your
lifespan call `cert = config.mtls_cert()` — one accessor that validates the
mounted cert/CA (fail-loud, pod not-Ready on a broken mount) and returns the
`(cert, key)` tuple or `None` — and pass `cert=cert` to your `httpx.AsyncClient`.
The `clientCert` chart block + certs manifest (Step 2) then deliver the files
with no extra wiring.

**The exact edits for a new type `<t>` (each is a separate, copy-paste block —
`packages/roots/AGENTS.md` → "Adding a Server" is the authoritative list):**

1. `packages/roots/<domain>/fangorn/roots/<domain>/<t>/` — the package (`server.py` +
   `app.py` + `tools/` + `config.py`), in the domain it belongs to (a generic
   connector goes in `connectors`); add `roots-<t> = "fangorn.roots.<domain>.<t>.server:main"`
   under `[project.scripts]` in `packages/roots/<domain>/pyproject.toml`, and any
   distribution the connector imports under `dependencies`. In `app.py`'s lifespan,
   before the first outbound request, call `cert = config.mtls_cert()` (validates
   the mounted cert/CA, fail-loud) and pass `cert=cert` to your HTTP client. If
   any tool takes a `WorkspaceObject`, call
   `install_location_guard(app, bucket=…, data_prefix=DataPrefixSettings().data_prefix)`
   in `create_app()` — `ROOTS_DATA_PREFIX`, rendered by the chart; the
   architecture test `packages/tests/architecture/test_roots_location_guard_installed.py`
   enforces the call.
2. `packages/infrastructure/config/components.yaml` — add the `<t>` component key
   (untagged unless it reaches the public internet — see the `external` note).
3. `packages/infrastructure/helm/fangorn/values.yaml` — a `roots.<t>.servers[]`
   entry (with `clientCert` / `env` as needed).
4. `packages/infrastructure/helm/fangorn/templates/_helpers.tpl` — a `typeDefaults`
   block for `<t>` in `fangorn.mcpServer` (`command`, `port`, `s3EnvVar`). Skip
   this and the pod renders with an empty S3 env-var name.
5. **Both** iteration blocks — miss either and the connector is half-wired:
   - `helm/fangorn/templates/mcp-servers.yaml` → Deployment + Service.
   - `helm/fangorn/templates/configmaps.yaml` `fangorn.serverRegistryServers` →
     `servers.json`, i.e. **registration**. Its registry entry must set
     `tool_group: data-layers` for a data source — omit the tag and the type
     registers but never appears in `dir(data.sources)`. (Omitting the whole
     block is the exact bug that left `opensearch` deploying-but-never-registering;
     `helm/tests/test_connector_registration.py` now fails a type that deploys
     without a registry entry or with the wrong `tool_group`.)
6. `packages/infrastructure/helm/gateway/templates/` — add `<t>` to **both**
   `$serverTypes` lists (`httproutes.yaml` and `backendtrafficpolicy.yaml`); a
   route without a matching policy inherits Envoy's 15s timeout. Both render
   only with `roots.exposeDirectRoutes` (off by default); Xylem reaches the
   connector on its in-cluster Service either way.
   `helm/tests/test_gateway_roots_policies.py` pins the two lists equal.
7. Tests: `packages/roots/<domain>/tests/<t>/` and an integration entry under
   `packages/tests/integration/components/roots/<t>/`.

Then deploy + register (Step 3) as above. Until the chart
iteration is made dynamic, run `uv run pytest
packages/infrastructure/helm/tests/test_connector_registration.py` after adding
the type — it fails loudly if the deploy and registry blocks drift.
