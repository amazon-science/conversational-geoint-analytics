# Tool authorization enforcement is on the wrong substrate

**Date:** 2026-07-13
**Status:** Resolved — option (a) implemented same day (see §6)
**Affected:** Entmoot `tool_groups`/`strict_groups`, Xylem `allowed_server_ids` enforcement, Warden `ResourcePermission` (built but unused)
**Trigger:** STAC-connector bug — chat agents silently couldn't discover or invoke `roots-stac` tools

> **Since superseded.** §6's resolution denied chat the model-authoring servers.
> That deny direction has since been reversed — chat is now the authoring path and
> carries no deny-list; the surviving boundary is a *saved script*'s
> (`SCRIPT_DENIED_TOOL_PATTERNS`), which is interactive-versus-scheduled rather
> than chat-versus-ML. See
> [AutoML as a chat skill](../adrs/2026/q3/automl-skill.md). The §1–§5 analysis of
> where authorization belongs is unaffected.

## TL;DR

`tool_groups` / `strict_groups` in Entmoot, enforced by `allowed_server_ids` in
Xylem, is a hand-rolled AuthZ system that was bolted directly onto the
Entmoot→Xylem call path in June. It duplicates — and bypasses — the AuthZ
model Warden already has (`ResourcePermission`, `list_tool_grants`,
`check_permission`). Fangorn is currently supposed to be AuthN-only (Warden
proves *who* you are; nothing yet decides *what you may reach* as policy).
This enforcement layer quietly turned that AuthN-only system into a
partially-AuthZ one, using hardcoded Python lists as the policy store instead
of Warden's grant tables. The STAC-connector bug (chat couldn't see
`roots-stac` tools) was a direct symptom: one of those hardcoded lists was
missing an entry, and nothing caught it because there's no source of truth to
diff against.

This doc lays out what got built, when, why it drifted from the original
intent, and what "remove it" likely touches.

---

## 1. What exists today

### 1.1 The three moving pieces

**`AgentDefinition.tool_groups: list[ToolGroup]`**
(`src/entmoot/entmoot/domain/models/agent.py:114-124`)

Per-agent list of server names the agent's sandbox may reach. Populated three
ways:

- Hardcoded in `entmoot/application/builtin_agents.py` for the `chat` builtin
  agent (13 servers listed by name, one `ToolGroup(...)` literal per server)
- Hardcoded in each `entmoot/templates/*.py` (`TreebeardTemplate`,
  `GeospatialAnalystTemplate`, etc.) via `default_tool_groups` properties
- User-supplied on `AgentCreateRequest` for custom agents created via
  `POST /agents`

**`AgentDefinition.strict_groups: bool`**
(`agent.py:119-124`) — `True` by default. Docstring: *"Enforce tool group
boundaries at invocation time. When True, tools outside assigned groups are
denied. When False, groups are advisory (discovery-only filtering)."*

**Enforcement in Xylem**
(`src/xylem/xylem/domain/services/invocation.py:177-183` and the streaming
twin at `~432`):

```python
if tool_call_meta and tool_call_meta.allowed_server_ids is not None:
    if server_id not in tool_call_meta.allowed_server_ids:
        raise ToolGroupDeniedError(tool_name, server_id)
```

Same filter applied at discovery time in
`src/xylem/xylem/domain/services/discovery.py:105` (`SearchTools`/
`ListRegisteredServers` silently drop any tool whose server isn't in
`allowed_server_ids` — no error, just absent from results).

### 1.2 How the value actually gets to Xylem

There is no authorization *decision* anywhere in this path — it's pure data
threading:

```
AgentDefinition.tool_groups (Python literal in builtin_agents.py / templates)
  → ChatExecutor._create_agent: allowed_ids = [g.name for g in tool_groups]
  → SandboxFactory(allowed_server_ids=allowed_ids)
  → SandboxSDK invoker (catalog.search / tools.call)
  → XylemClient.invoke_tool(allowed_server_ids=...)
  → ToolCallMeta.allowed_server_ids (MCP _meta.client field)
  → Xylem InvocationService / DiscoveryService: enforce or filter
```

Grepped the whole tree: **neither Xylem nor Entmoot calls Warden's
permissions API anywhere.** `list_tool_grants`, `check_permission`,
`check_permissions_batch` exist fully implemented in
`src/warden/warden/permissions/store.py` with a real Postgres-backed
`resource_permissions` table (subject_type `agent`, resource_type `tool`,
action `execute`, wildcards, expiry, revocation) — and are called from
nowhere outside Warden's own tests. The `ResourcePermission` model
(`src/warden/warden/models/permissions.py`) is clearly the intended policy
store for exactly this question ("can subject X perform action Y on resource
Z"). It's fully built and completely disconnected from the enforcement that's
actually running.

---

## 2. How this drifted — the commit history

| Date | Commit | What happened |
|------|--------|----------------|
| earlier | `f765c683` etc. | `ToolGroup` exists purely as a **context-loading** hint — which tool schemas to eagerly pre-load into an LLM's context window at boot. Has an `eager: bool` field. Not authorization; a token-budget optimization. |
| 2026-06-02 | **`664214b6`** — *"fix(xylem,entmoot): enforce tool group boundaries at invocation time"* | The real turn. Adds `ToolGroupDeniedError` to heartwood, adds `strict_groups` to `AgentDefinition`, adds the hard `raise ToolGroupDeniedError` check to Xylem's `InvocationService` and the discovery filter to `registry.py`. First appearance of `strict_groups: bool = False` (advisory-only) as the initial default. 995 lines, 29 files — this is a deliberate, large feature, not a drive-by. |
| 2026-06-03 | **`f4b62797`** — *"fix(entmoot): revert strict_groups default to True"* | One day later: flips the default from advisory (`False`) to hard-deny (`True`). Commit message: *"The advisory-only default breaks existing test assertions and changes behaviour for all agents. The relaxation belongs with the skills work where tool group boundaries are redesigned holistically."* — i.e., this was explicitly meant to be a **stopgap**, with the real design deferred to "the skills work." |
| — | *(never happened)* | Grepped for any later commit that revisits `strict_groups` design, or wires Warden's permission model into this path. Nothing. "The skills work" (which did land — see `f765c683` "skills-based agent architecture") never touched this. The stopgap became permanent by default, not by decision. |
| 2026-07-02 | `f206ecdf` — *"retire discover namespace, eager flag; lock ML exclusion"* | Cleans up the **other** meaning of `tool_groups` — removes `ToolGroup.eager` (the old context-preloading flag), explicitly reframing `tool_groups` as *"purely an authorization scope"* now that code-native chat doesn't preload schemas. This is the commit that fully commits the model to being an AuthZ mechanism in name, docstrings, and intent — cementing what `664214b6`/`f4b62797` had already made true in behavior. |
| 2026-07-13 | STAC fix (this investigation's trigger) | STAC connector's `roots-stac` found missing from `builtin_agents.py`'s hardcoded list — chat agents silently couldn't discover or invoke any STAC tool. Root cause: no structural link between "a new roots server was registered" and "the hardcoded authorization lists got updated." |

### 2.1 Why "eager" made this messier to reason about

Before `664214b6`, `ToolGroup` already existed but meant something narrower
and more defensible: which tool schemas to eagerly load into context at agent
boot (a token-budget/performance concern, gated by `ToolGroup.eager`). That's
a reasonable thing for Entmoot to own — it's about *how Entmoot talks to the
LLM*, not about *what the LLM is allowed to touch*.

`664214b6` repurposed the **same field** (`tool_groups`) to also mean
authorization scope, without renaming or splitting it. For about a month, one
field carried two genuinely different concerns (context-loading hint +
security boundary) simultaneously. `f206ecdf` (July 2) cleaned up the
leftover `eager` flag and updated docstrings to say `tool_groups` is "purely"
authorization now — but by then the security semantics had already been
load-bearing for a month, the field had never been renamed, and no design
review connected it to Warden. The cleanup made the *documentation* honest
about what the field had become; it didn't revisit *whether* it should have
become that.

---

## 3. Why this is a design problem, not just a missed list entry

1. **No single source of truth.** `roots-stac`'s absence from
   `builtin_agents.py` wasn't caught by any test, lint, or runtime check
   because there's nothing to diff the hardcoded list against — no manifest
   of "all servers that should be reachable," no Warden grant to consult. The
   list is the only record of intent, and it's trivially forgettable
   (confirmed `roots-nyctransit` has the same gap in the same file).

2. **AuthZ decisions living in the wrong service.** Entmoot decides scope
   (`tool_groups` on `AgentDefinition`) and Xylem enforces it
   (`ToolGroupDeniedError`), but neither consults Warden, which is supposed to
   be the authority on authorization. This means:
   - Changing an agent's allowed servers requires an Entmoot code change +
     deploy, not a policy change.
   - There's no audit trail, no per-user/per-workspace grant, no expiry — all
     things Warden's `ResourcePermission` already models and none of which
     the current mechanism can do (it's a static list baked into source).
   - Any future actual AuthZ rollout has to either (a) route through this
     existing mechanism awkwardly, or (b) rip it out — better to know now
     which.

3. **Silent failure mode, not loud.** Denial at invocation time raises
   `ToolGroupDeniedError` (loud-ish, but only if the agent tries the tool).
   Denial at *discovery* time (`SearchTools`) just silently omits the tool
   from results — from the agent's perspective, and the user's, the tool
   simply doesn't exist. That's how the STAC bug presented: not an error
   message, just "nothing happens" / "the agent doesn't know STAC exists."

4. **Explicitly known to be provisional, but never revisited.** The June 3
   revert commit says outright that the design was meant to be redone
   "holistically" as part of "the skills work." That work landed
   (`f765c683` and after) but never touched this. It's not that no one
   noticed the debt — it was flagged in the commit message and then dropped.

---

## 4. Scope of "remove it" — what touches what

Not attempted — this is a writeup, not a plan to execute. For scoping
discussion, here's what commit `664214b6` touched and what a removal would
need to unwind or replace:

**Hard-deny enforcement to strip out:**

- `src/xylem/xylem/domain/services/invocation.py` — the two
  `allowed_server_ids` checks (`invoke_tool`, `invoke_tool_stream`)
- `src/xylem/xylem/domain/services/discovery.py` / `registry.py` — the
  `allowed_server_ids` filtering in search/list
- `src/heartwood/heartwood/exceptions/tools.py` — `ToolGroupDeniedError`
  (check for other consumers first)
- `src/heartwood/heartwood/models/tool_call_meta.py` — `allowed_server_ids`
  field

**Entmoot-side scope plumbing to strip out (or repurpose):**

- `AgentDefinition.tool_groups` / `strict_groups`
  (`entmoot/domain/models/agent.py`)
- `entmoot/application/builtin_agents.py` — the hardcoded
  `ToolGroup(...)` list for `chat`
- Every `entmoot/templates/*.py` `default_tool_groups` property
- `GatewayToolProvider` (`chat/tool_provider.py`) — strict/advisory branching
- `SandboxFactory` / SDK invoker `allowed_server_ids` threading
  (`infrastructure/sandbox/factory.py`, `sdk/invoker.py`)
- `XylemClient` (`infrastructure/clients/xylem.py`) — `allowed_server_ids`
  params on `invoke_tool`/`search_tools`/streaming calls

**Tests that encode the current (to-be-removed) behavior:**

- `src/xylem/tests/gateway/test_tool_group_enforcement.py`
- `src/xylem/tests/mcp/test_search_scope_unification.py`
- `src/xylem/tests/test_catalogue_service.py` (partial)
- `src/entmoot/tests/application/test_strict_groups.py`
- `src/entmoot/tests/infrastructure/test_xylem_search_scope.py`
- `src/entmoot/tests/frameworks/chat/test_effect_tool_provider.py` (partial)
- `src/entmoot/tests/frameworks/chat/test_builtin_agents.py` — extended for
  the STAC fix; would need rethinking entirely, not just reverting, since its
  whole premise is "these are the servers chat is scoped to"
- `src/entmoot/tests/frameworks/chat/test_chat_no_mlops.py` — added in
  `f206ecdf` specifically to prove MLNamespace boundaries hold even if
  `tool_groups` config is wrong; this one encodes an actual product intent
  (chat can't author models) that needs to survive in *some* form even if the
  mechanism changes

**Open question for the team:** if `strict_groups` enforcement is removed,
does *anything* currently depend on chat being unable to reach
`roots-mlops`/`roots-kserve` (the SEADS-owns-model-authoring boundary from
`f206ecdf`) for reasons beyond "the list didn't include it"? That boundary
was explicitly product intent, not accidental — removing the mechanism
without another way to express it would regress that.

---

## 5. Recommendation shape (not a plan — just naming the fork)

Two honest paths once the team looks at this:

- **(a) Rip out the enforcement, keep `tool_groups` as pure hint/organization**
  (closer to its pre-`664214b6` role), and treat "everyone can reach every
  registered server" as the current reality until real AuthZ is built on
  Warden's existing model.
- **(b) Keep enforcement but move the source of truth to Warden** — Xylem
  still enforces (it's already the right enforcement point), but the scope it
  checks against comes from `check_permission`/`list_tool_grants`, not a
  Python literal in Entmoot.

Given the "we aren't enforcing permissions yet" framing, (a) sounds like the
better fit for where the system actually is today — but that's the team's
call, not mine to make unilaterally.

---

## 6. Resolution (2026-07-13): option (a) implemented

Tool-group enforcement was removed the same day. What changed:

**Enforcement stripped:**

- `ToolGroupDeniedError` and `ErrorCode.TOOL_GROUP_DENIED` removed from
  heartwood; `ToolCallMeta.allowed_server_ids` removed.
- Xylem: both invocation-time checks removed
  (`domain/services/invocation.py`), discovery filtering removed
  (`discovery.py`, gateway facade, REST `/tools/search` param, MCP
  `SearchTools` param + `_resolve_search_scope`), and the 403 handlers in
  `api/rest/routes/invoke.py`.
- Entmoot: `strict_groups` removed from `AgentDefinition` /
  `AgentCreateRequest` / `AgentUpdateRequest`; `allowed_server_ids`
  threading removed from `ChatExecutor`, `GatewayToolProvider`,
  `SandboxFactory`, `SDKToolInvoker`, `build_sdk_namespaces`, SEADS
  `AgentFactory`, `XylemClient`, and `IToolGateway`.

**What `tool_groups` is now:** advisory metadata on `AgentDefinition`
(documentation/UI/prompt use), explicitly documented as NOT an authorization
boundary. The chat builtin's hardcoded 13-server list is gone — chat's
`tool_groups` is empty and the agent reaches every registered server the
moment it registers with Xylem. This closes the roots-stac failure class
structurally: there is no allow-list to forget to update.

**The SEADS-owns-model-authoring boundary survives** on a different, already
existing mechanism: `CHAT_DENIED_TOOL_PATTERNS` (the sandbox invoker
deny-list) gained server-prefix patterns `roots-mlops_` / `roots-kserve_`,
denying chat every tool on those servers — not just the destructive ones.
The invoker's `search`/`describe` now screen the same patterns, so a denied
tool is never advertised and then refused at call time (the loud-vs-silent
asymmetry §3.3 complained about, resolved in the deny direction). SEADS
keeps the empty-deny default. `test_chat_no_mlops.py` (namespace-level) and
the rewritten `test_builtin_agents.py` + extended `test_invoker_deny.py`
(deny-list-level) pin this.

**Warden's `ResourcePermission` machinery is untouched** — still built,
still unused. When real AuthZ lands, Xylem's invocation service remains the
natural enforcement point; the scope should come from
`check_permission`/`list_tool_grants` (option (b)'s shape) rather than a new
client-supplied field.

**Note for a future Warden rollout:** the removed design had a
now-documented flaw worth not repeating — the scope rode on
`ToolCallMeta.allowed_server_ids`, a *client-supplied* field, so any caller
that simply omitted it got unrestricted access. Enforcement that trusts the
caller to declare its own restriction is advisory, not authorization. A
Warden-backed check must resolve scope server-side from the authenticated
principal.
