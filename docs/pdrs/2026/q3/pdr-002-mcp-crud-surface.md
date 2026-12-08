# PDR-002: The MCP registry CRUD surface

> **Status:** Proposed
> **Date:** 2026-08-22
> **Author:** Duncan
> **Triggered by:** `upstream!526` (platform admin as a distinct authorization axis), and the admin-panel work that followed it

## Context

`upstream!526` established that platform role and workspace scope are different axes, and moved server register/unregister behind `require_platform_admin()`. That fixed the gate but left the surface behind it thin and, in one place, wrong:

- The user-facing MCP explorer (`data-sources-viewport.tsx`) renders `description`, `tool_count`, and `tools` — **none of which the API returns**. Expanding a server today shows its transport and nothing else. The tools list never appears.
- It swallows errors (`catch { return [] }`), so a 403 or a Xylem outage is indistinguishable from an empty registry.
- The admin panel added in `upstream!526` is a *second* component over the same data model, reachable only by admins.
- There is no way to update a server short of re-POSTing its whole registration, and no way to read one server's tools at all.

Two goals are in tension. Analysts need to explore the MCP data model to understand what an agent can do and why a tool behaved as it did. Operators need to change what the platform exposes. The naive resolution — two screens, or one screen full of `if (isAdmin)` — produces duplicated components that drift.

There is also an ownership problem that blocks tool curation outright. Tools are a *derived projection* of each MCP server's own `list_tools`: `refresh_server` and heartbeat re-introspection both call `put_tools`, which does `DELETE FROM mcp_tools WHERE server_id = $1` and reinserts whatever the server currently advertises. Any operator edit to those columns survives until the next refresh, then vanishes. This is the same failure mode as registering a server through the UI, which `register-servers.sh` prunes on the next deploy because it reconciles against the `servers.json` ConfigMap.

## Decision

### 1. Progressive disclosure, not two screens

The registry is presented as one explorer with layered facets, mirroring the data explorer (`DataObjectDetail`), which computes its tab list as **data** from capability predicates:

```ts
if (isQueryable) t.push({ key: "rows",   label: "Rows" });
if (isQueryable) t.push({ key: "schema", label: "Schema" });
t.push({ key: "metadata" }); t.push({ key: "lineage" }); t.push({ key: "export" });
```

`RowsTab` never asks whether the object is queryable — it would not have been mounted. Platform admin becomes one more predicate feeding the same list:

```ts
if (can("platform:admin")) t.push({ key: "operations", label: "Operations" });
```

One `if`, in one place, about capability rather than identity. As with `isQueryable`, the predicate is derived from server-provided data — never a UI-side role guess. That is the mistake `upstream!526` removed and it must not return.

### 2. Users see the contract; admins see the plumbing

The projection rule, stated once so future fields decide themselves: **a user needs to know what a server can do. They do not need to know where it lives or how it authenticates.**

| Layer | Route | Gate | Content |
|-------|-------|------|---------|
| L1 inventory | `GET /servers` | `read` | id, name, transport, tool_group, health_status, reachable tool_count |
| L2 tools | `GET /servers/{id}/tools` | `read` | effective definitions, input/output schemas, capabilities, hidden count |
| L2 health | `GET /servers/{id}/health` | `read` | status, last_seen, consecutive_failures |
| L3 operations | `GET /servers/{id}/operations` | `platform:admin` | endpoint, metadata, heartbeat config, auth strategy, registered_at, true tool total |

`tool_count` is what the caller can reach, so it differs legitimately between two callers on the same server; the true total is an operator concern and sits on L3. A hidden tool is withheld from L2 but counted, so an analyst can tell curation happened without seeing what was curated.

Authorization attaches to a **route**, not to fields inside a shared model. This is deliberate: field masking on one response forces either a Pydantic subclass (which `response_model` silently strips) or `exclude_none` (which would also drop legitimate nulls like `last_seen`). Facet-per-route also makes disclosure genuinely progressive — L1 stays cheap and a facet costs a request only when opened.

### 3. Tool definitions: observed state and desired state, side by side

`mcp_tools` gains one nullable column, `override_definition JSONB`. Every other column on that table is observed state, replaced wholesale on each refresh. The override is desired state, and `put_tools` carries it across the delete/reinsert.

The definition an agent sees is the introspected row with any non-null override keys applied on top:

```
{ "hidden": bool, "title": str, "description": str,
  "input_schema": object, "capabilities": [str],
  "updated_by": str, "updated_at": timestamptz }
```

This resolves the ownership conflict without lying to the caller. An operator can reword a description an agent keeps misreading, narrow an input schema, or withhold a tool entirely — and the edit survives the next refresh because it never occupied a column that refresh owns. Upstream stays the source of truth for what *exists*; the platform owns what is *exposed*.

`NULL` means no override and is the default, so an untouched deployment behaves exactly as before.

### 4. Every tool write is a platform act

An earlier revision of this record gated override writes on the tool's own workspace stamp — unscoped tools on `platform:admin`, workspace-stamped ones on `write` in the owning workspace — so that an analyst could curate their own capability without being made an administrator. **Superseded in review.** Curation is now one axis: `platform:admin`, whatever the stamp.

The reason is what a tool definition *is*. It is not the tool's data, which workspace isolation already scopes; it is the description and schema every agent that can reach the tool is told to reason about. Rewording one changes agent behaviour for every caller who can see it, and a workspace `owner`'s `manage` is authority over that workspace's contents, not over what the platform tells agents. The two are different powers, and the whole point of the platform-admin axis is to stop the second being inferred from the first.

| Write | Gate |
|-------|------|
| `PUT`/`DELETE .../tools/{tool}/override` | `platform:admin` |
| `POST /servers/{id}/refresh` | `platform:admin` |
| `POST /servers/{id}/refresh/self` | `write`, and only for a server the registry marks `self_publishing` |

Two consequences worth stating:

- **The gate sits on the route**, before the tool is looked up. The scope-dependent version loaded the tool first, so a foreign-workspace tool answered 404 while an own-workspace one answered 403 — and the difference disclosed which workspace a tool belonged to. Every non-admin now gets the same 403 whether or not the tool exists.
- **Refresh is not non-destructive.** It wipes the server's whole tool projection (`DELETE FROM mcp_tools WHERE server_id = $1`) and rebuilds it from whatever the target answers *this* caller, then returns that set. Under the `write` gate it originally shipped with, any workspace member could replace a platform-global projection, and for `roots-mlops-capabilities` — whose `list_tools` enumerates the entire dynamic registry — read back every other tenant's capability definitions. `refresh/self` preserves the one legitimate non-admin case (an analyst's `RegisterCapability` publishing its own change) by accepting only a `self_publishing` server and narrowing its response to the caller's workspace.

Known gap: `refresh/self` authenticates the analyst, not the server, because `roots-mlops-capabilities` forwards the inbound user's token and every roots server shares one ServiceAccount. Deriving the target from a service identity needs per-server identities first.

### 5. Gateway-registered tools only

Curation applies to tools in Xylem's registry — the ones the gateway routes. It
does **not** reach Entmoot's in-process tools (`entmoot-local_*`: `SaveScript`,
`ScheduleScript`, `ExecuteScript` and friends), which are served by the agent
runtime and never appear in `mcp_tools`.

This is a domain boundary, not an implementation gap. Xylem is the data and tool
gateway and curates what it serves; Entmoot owns the agent domain, and its local
tools are tightly coupled to agent performance — a description reworded through a
platform admin screen could change agent behaviour with no owner in the loop.
An operator wanting to change those is asking Entmoot for a different agent, not
asking the gateway to hide a data source.

Practical consequence: `entmoot-local_SaveScript` is the single most
eval-referenced tool name in the repo (23 scenarios), and it is entirely out of
scope here — so the eval exposure of this feature is smaller than a raw
reference count suggests.

### 6. What this is not

`override.hidden` is **not** per-tool authorization. It removes a tool from every agent's menu, platform-wide or workspace-wide. Per-principal tool grants remain future work (PDR-001, "Tool access", SEADS P4). Keeping these apart matters: a visibility toggle that grows per-principal exceptions becomes a half-built grants system with none of Warden's auditing.

Relation to [PDR-001](../q2/pdr-001-workspace-isolation-boundary.md): that record makes **tool visibility** a function of `mcp_tools.workspace_id`. Overrides add a second, orthogonal input to the same axis — curation — leaving data access and tool access untouched.

## The full surface

**Servers**

| Op | Route | Gate | Status |
|----|-------|------|--------|
| Create / upsert | `POST /servers` | `platform:admin` | exists |
| List | `GET /servers` | `read` | exists — needs L1 projection |
| Read one | `GET /servers/{id}` | `read` | exists — needs contract projection |
| Update | `PATCH /servers/{id}` | `platform:admin` | **new** — today requires re-POSTing the whole registration |
| Delete | `DELETE /servers/{id}` | `platform:admin` | exists |
| Operations facet | `GET /servers/{id}/operations` | `platform:admin` | **new** |
| Health | `GET /servers/{id}/health` | `read` | exists |
| Refresh | `POST /servers/{id}/refresh` | `platform:admin` | exists — was `write` |
| Self-refresh | `POST /servers/{id}/refresh/self` | `write`, `self_publishing` servers only | **new** |

**Tools — observed state.** No create, update, or delete: the MCP server owns these, and `refresh` is the write path.

| Op | Route | Gate | Status |
|----|-------|------|--------|
| List | `GET /servers/{id}/tools` | `read` | **new** |
| Read one | `GET /servers/{id}/tools/{tool}` | `read` | **new** |

**Tool overrides — desired state.** The curation surface.

| Op | Route | Gate | Status |
|----|-------|------|--------|
| Upsert | `PUT /servers/{id}/tools/{tool}/override` | `platform:admin` | **new** |
| Revert | `DELETE /servers/{id}/tools/{tool}/override` | `platform:admin` | **new** |
| Read | folded into the tool read — returns introspected, override, and effective | `read` | **new** |

A bulk `PUT /servers/{id}/tools` is deliberately omitted. Overrides make wholesale replacement unnecessary, and a route that overwrites a server's entire tool set is a footgun next to a refresh that will overwrite it back.

## Implementation plan

Each phase is independently shippable and leaves the system working.

**Phase 1 — foundation (no API change, ships dark)**
- `db/migrations/20260822000001_mcp_tool_override_definition.sql` *(written)* — the migration is the authoritative schema; per-service schema snapshots are not part of the deployment path
- `ToolOverride` model and `ToolDefinition.with_override()` in heartwood — pure, unit-tested
- `put_tools` carries overrides across its delete/reinsert
- add `get_tool` to the `ServerRegistry` port (the Postgres implementation already has it; the port does not declare it)

**Phase 2 — read facets**
- `GET /servers/{id}/tools`, `GET /servers/{id}/tools/{tool}`
- L1 / contract / operations projections; `GET /servers/{id}/operations`
- `tools_editable: bool` on the server record, derived server-side. It means "the tool *set* is Xylem's to change" — true only for a declared (`no_introspect`) server. It is **not** the gate for curating an individual tool: an override applies to an introspected server's tools too, which is the whole reason curation lives in its own column

**Phase 3 — curation writes**
- `put_tool_override` / `delete_tool_override` on port and store
- override routes gated on `platform:admin`, regardless of workspace stamp
- hidden enforced across `enumerate_tools`, `search_tools`, and the MCP passthrough surface
- embeddings recomputed from **effective** text, one tool at a time

**Phase 4 — server update**
- `PATCH /servers/{id}` + `update_server` on the store

**Phase 5 — UI**
- `usePermissions()` capability seam, server-sourced
- one `<ServerExplorer>` built on `EntityList` / `EntityListBadge`, with facet tabs computed as data
- editable Tools facet gated on capability alone, *not* on `tools_editable` — see the correction below
- both the data-sources viewport and `/admin` render it; delete `components/admin/server-registry.tsx`
- fix the swallowed error and the three dead fields

## Correction, from building it

`tools_editable` and "may this tool be curated" are different questions, and the
first cut of the explorer conflated them. It gated its curation controls on
`tools_editable`, and because no real registered server is declared, every server
reported `false` — so the controls were hidden on exactly the servers an operator
would want to curate.

Caught by reading the live inventory, not by the tests: the unit fixture happened
to be a declared server, so it reported `true` and the gate looked correct.
Curation controls are now gated on capability alone.

The general shape of the mistake is worth remembering: a flag whose name reads
like a permission (`*_editable`) but whose meaning is structural will eventually
be used as a permission by someone who did not read its docstring — including its
author, three hours later.

## Update: `tools_editable` and `no_introspect` retired

A registered server's tools are now only what its endpoint answers, so no
request can plant tools or set `no_introspect`, and the declared server that
`tools_editable` described no longer exists. Both are gone: every refresh
re-reads the endpoint, and migration `20261102000001_retire_no_introspect.sql`
removed the key from existing rows, which are introspected on their next
refresh.

## Consequences

**Invariants that must hold, or this breaks quietly**

1. **Every tool write path goes through `_stamp_default_workspace` and `_notify_tools_changed()`.** This bug happened once: a heartbeat re-introspection that skipped `RegistryService._stamp_default_workspace` made tool scoping depend on write-path timing. Two new write paths are two new chances to reintroduce it, so stamping and notification belong inside the service method, not at each call site.
2. **The MCP passthrough surface must serve effective definitions.** If only REST merges overrides, curation does nothing to the thing it exists to control — the agent's tool menu.
3. **Embeddings must track effective text.** `put_tools` embeds the whole set before opening its transaction; a single-tool upsert must embed only that tool. Skip it and semantic search matches the introspected description while the agent reads the override — near-undetectable divergence.
4. **Hidden tools must drop out of lexical *and* semantic search.** A hidden tool surfacing in search results is the leak this feature is supposed to prevent.
5. **Eval ground truth moves with curation.** Hiding or re-describing a tool changes what an agent can reach, and `packages/tests/eval/datasets/*.yaml` must be updated in the same change (root `CLAUDE.md`).

    The mechanism is softer than a failed assertion, which makes it worse rather than better. `expected_tools` has no deterministic matcher: its consumers are the LLM-judge prompt and `auditor/classifier.py`. A curated tool therefore does not break a test — the judge simply sees "expected X, X never called" and marks down `tool_selection`. Non-deterministic, and invisible to unit CI because evals only run against a live cluster.

    Highest-exposure names, by reference count: `roots-platform-analytics_RunSQLQuery` (19 scenarios across 4 datasets, and the terminal step of most SQL goldens) and `xylem-workspace_SearchTools` (5, plus it is hardcoded in the thrash-detection classifier — hiding the tool-discovery tool would also break lazy loading for every scenario reaching a tool it does not eagerly hold).

    Separately, ~22 of the 76 tool-bearing scenarios already carry an unmatchable `expected_tools` entry **today**, before this feature: 13 references to the retired `discover_tools` meta-tool, a non-existent `roots-geospatial-spatial-analytics_DensityAnalysis`, seven bare server IDs used as tool names, and one prose sentinel. Mostly in the auto-proposed `candidate_scenarios.yaml`. That is pre-existing drift, not caused here, but it means eval scores are already noisier than they look.

**Tests**

| Layer | Covers |
|-------|--------|
| heartwood unit | merge precedence, `hidden`, empty-string override vs absent key |
| xylem unit | projections, gate selection by tool scope, 404/403 paths |
| `packages/tests/migrations/` | the column and partial index apply, and `put_tools` preserves overrides against a real PostgreSQL |
| `packages/tests/integration/` | **the defining test: an override survives `POST /refresh`**; facet gates per profile; a hidden tool is absent from the agent-facing tool list |
| eval datasets | any golden scenario whose tools are curated |

**Cost.** Phases 1–4 are roughly a day each with tests; phase 5 is larger because it also deletes a duplicate and fixes two shipped bugs. Nothing here blocks `upstream!526`, which is already verified.

## Resolved questions

Settled 2026-08-22.

**1. `tool_count` is role-dependent.** L1 reports the count the caller can actually reach — workspace-filtered, free from the existing enumeration, and honest for an analyst deciding what an agent can do. The server's true total belongs on the Operations facet, where an operator needs to see tools scoped to workspaces they are not in.

Consequence worth stating: two callers legitimately see different counts for the same server, so the number is not a fixture. Tests must assert it against the caller's own reachable set rather than a literal.

**2. Hiding is part of an admin's ownership of tool configuration.** The `hidden` flag is theirs to set as ordinary CRUD over tool config, not an exceptional action needing separate ceremony.

A non-admin sees that curation happened without seeing the curated tool: the tool is withheld, and the facet reports the hidden **count**. A silently shorter list makes an agent's refusal inexplicable to the analyst watching it — "3 tools, 1 hidden by an operator" is diagnosable, "3 tools" is not.

**3. Tool curation needs no audit event for now.** `updated_by` / `updated_at` in the override document give the last writer, which is enough at this stage. Routing tool curation into Warden's audit store stays available if curation later becomes contested, and should be reconsidered if `hidden` ever grows per-principal exceptions — at which point it has become authorization and belongs behind Warden anyway (see *What this is not*).
