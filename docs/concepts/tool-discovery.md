# Tool Discovery & Invocation

How does a code-native agent find the tool it needs — an external data source
(earthquakes, weather, transit) or a trained ML capability — and invoke it? This
page contrasts the surface **before** and **after** the introspection redesign.

!!! note "What Before/After mean here"
    *Before* is the pre-redesign world: the agent found tools by keyword-searching a
    ranked registry (`catalog.search`) and then hand-carried the opaque
    qualified name it got back. *After* is the current surface: tools are
    introspectable Python objects — external sources under `data.sources`, trained
    model capabilities under `capabilities` — each enumerated (not searched) and
    resolved in-process. The `catalog` namespace was **removed** from the sandbox.

    The ranked search stack was **not deleted** — it is repurposed. Enumeration
    (`dir`) is the *default* discovery path, and ranked search is retained as an
    explicit fallback primitive: `data.sources.search(...)` /
    `capabilities.search(...)`. That search is **semantic** when tool embeddings
    are enabled (`tool_search_embeddings_enabled`, default **True**,
    `heartwood/models/xylem.py`) and **degrades to lexical** otherwise — so it is
    always available and never worse than the keyword-search surface it replaced, without a
    redeploy.

## Discovery — Before

The agent guessed a keyword, a ranked search matched it against a full-text +
semantic index, and it hand-carried the qualified name across turns. The
weakness: a query for `earthquake` never matches a source tagged only
`seismic`, and a hit still returns an opaque string the model must retype.

```mermaid
sequenceDiagram
    autonumber
    participant LLM as Agent (sandbox)
    participant CAT as catalog.* (SDK)
    participant XC as XylemClient
    participant REST as Xylem REST
    participant DS as DiscoveryService
    participant PG as Postgres registry
    participant EMB as Bedrock embeddings

    LLM->>CAT: catalog.search("earthquake")
    CAT->>XC: search_tools(query="earthquake")
    XC->>REST: GET /gateway/tools/search
    REST->>DS: search_tools(query, limit)
    DS->>PG: ranked query (tsquery + rank)
    PG->>EMB: embed("earthquake")
    EMB-->>PG: query vector
    PG-->>DS: cosine-blended ranked rows
    DS-->>REST: ranked one-liners
    REST-->>XC: results (may MISS "seismic")
    XC-->>CAT: [{qualified_name, relevance}, …]
    CAT-->>LLM: ranked names + one-liners
    LLM->>CAT: catalog.describe("esri-1_USGSSeismicDatav1")
    CAT-->>LLM: full input schema
    Note over LLM: Agent must retype the opaque<br/>qualified name on the next turn
```

## Discovery — After

Sources are live objects. The agent reaches for the natural word directly, and
resolution happens **in-process** against the already-enumerated set — matching
the requested word against each source's *own* slug, title, and description. No
query, no ranking, no index, no embeddings on this path.

```mermaid
sequenceDiagram
    autonumber
    participant LLM as Agent (sandbox)
    participant SRC as data.sources (SDK)
    participant INV as SDKToolInvoker
    participant XC as XylemClient
    participant REST as Xylem REST
    participant DS as DiscoveryService
    participant PG as Postgres registry

    Note over LLM,SRC: First access enumerates once, then cached
    LLM->>SRC: dir(data.sources) / data.sources.earthquake
    SRC->>INV: list_sources()
    INV->>XC: enumerate_tools(tool_group="data-layers")
    XC->>REST: GET /gateway/tools
    REST->>DS: enumerate_tools(tool_group)
    DS->>PG: filtered SELECT (no LIMIT, no rank)
    PG-->>DS: every authorized data-layer tool
    DS-->>REST: tools + tool_group + annotations
    REST-->>XC: results
    XC-->>INV: parsed ToolSearchResults
    INV-->>SRC: source handles (slug, title, description)
    Note over SRC: _resolve: exact slug → unique slug<br/>substring → unique metadata-token match
    SRC-->>LLM: SourceHandle (or self-heal naming candidates)
```

The resolution ladder is deterministic and unique-or-fail. It lives once in the
shared `ResolvingNamespace` base (`sdk/resolving.py`) that both `data.sources`
and `capabilities` extend:

| Tier | Match | Example |
|------|-------|---------|
| 1 | exact slug | `usgs_seismic_data` |
| 2 | unique slug substring | `seismic` → `usgs_seismic_data` |
| 3 | unique metadata token (slug + title + description) | `earthquake` → the source whose description says "earthquake" |

Tier 3 is what closes the earthquake↔seismic gap — and because it reads the
source's **own** description, it generalizes to any production source with a
real description. There is no hardcoded per-source alias map in the SDK. An
ambiguous or unknown word raises and names the real candidates, so the agent
never resolves to the wrong source or dead-ends blind.

## Search — the ranked fallback

The resolution ladder above is in-process and unique-or-fail; it deliberately
leans on the agent to bridge vocabulary by scanning `dir()`. When that scan is
hard — a concept the agent can't map to a name at a glance, or a large
catalogue — `search()` is the escape hatch:

```python
data.sources.search("earthquake")  # → [<source usgs_seismic_data>, …] ranked
capabilities.search("crop yield")  # → [<capability …>] ranked
```

`search` runs a **ranked query** against the same `tool_group`, via the
gateway's `search_tools_page` (a page that keeps `has_more`) — **semantic** when tool embeddings are enabled,
**lexical** otherwise. Crucially it returns the *same* callable, introspectable
handles `dir` exposes (ordered by relevance), not opaque strings to retype:
`data.sources.search("earthquake")[0](where="mag >= 4")` fetches directly. This
is the one path that closes the earthquake↔seismic gap *without* relying on the
agent to make the leap — the semantic index makes it. Guidance to the agent:
prefer `dir`/`groups` first (complete, no ranking to mis-order); reach for
`search` when you have a concept but not the name.

Both namespaces inherit `search()` from `ResolvingNamespace`; each supplies only
its `tool_group` via `SDKToolInvoker.search_group_page(query, group)` — the ranked
sibling of the `enumerate_tools`-based `_enumerate_tool_group` that backs `dir`.

## Servers that are down

A server that is registered but not answering is not the same as a source that does not exist.

- A server whose tools are already registered stays listed, flagged `[server unreachable]` (or `[server degraded]`) in `repr()` and `help()`. Its calls will fail until it recovers.
- A server that failed introspection has no tools, so `dir()` cannot list it. `data.sources.unavailable()` (and `capabilities.unavailable()`) names it with when it last answered and its last error, and a missed name says the same. It comes from `GET /api/v1/gateway/tools/unavailable-servers`.
- `search()` returns a list that says `showing N; more available` when the query matched more than `limit`. `SearchTools` and `SearchDatasets` say so too.

## Capabilities discovery

A capability build, which a chat turn hands to a model-builder worker, registers an
ML capability (a trained model or a computation behind a KServe endpoint) as a tool
on the `capabilities` server — *dynamically*, at build
time, under a uuid-suffixed name (`weather_classifier_24d4b4be`). A code-native
agent cannot know that name ahead of time, and a capability has no first-class
SDK method. Before this surface existed the agent, asked to "predict weather,"
had no way to discover the tool and **invented** plausible names
(`weather_predict`, `predict_weather`) that did not exist.

`capabilities` closes that with the *same* pattern as `data.sources` — a second
`ResolvingNamespace` over a different `tool_group`:

```mermaid
sequenceDiagram
    autonumber
    participant LLM as Agent (sandbox)
    participant CAP as capabilities (SDK)
    participant INV as SDKToolInvoker
    participant XC as XylemClient
    participant REST as Xylem REST
    participant DS as DiscoveryService
    participant PG as Postgres registry

    Note over LLM,CAP: First access enumerates; dir() and a miss enumerate again
    LLM->>CAP: dir(capabilities) / capabilities.weather
    CAP->>INV: list_capabilities()
    INV->>XC: enumerate_tools(tool_group="capabilities")
    XC->>REST: GET /gateway/tools
    REST->>DS: enumerate_tools(tool_group)
    DS->>PG: filtered SELECT (no LIMIT, no rank)
    PG-->>DS: every authorized capability tool
    DS-->>INV: tools + tool_group + input_schema
    INV-->>CAP: capability handles (slug, title, description, schema)
    Note over CAP: same _resolve ladder as data.sources
    CAP-->>LLM: CapabilityHandle (or self-heal naming candidates)
    LLM->>CAP: capabilities.weather(temperature=22.1, humidity=45, …)
    Note over CAP: handle passes the schema's own fields straight through
```

`list_sources` and `list_capabilities` share one engine —
`SDKToolInvoker._enumerate_tool_group(group)` — differing only in the
`tool_group` literal (`data-layers` vs `capabilities`). The capabilities server
is tagged `tool_group "capabilities"` in the helm configmap so its
dynamically-registered tools inherit the group and surface here (guarded by a
contract test). Two things differ from `data.sources`. A `CapabilityHandle`
takes the capability's *own* input-schema fields as keyword arguments
(`temperature=…`), not the fixed `layer`/`location`/`where` knobs a data source
takes. And the set can grow while a turn runs, because a build registers its
capability then: `dir(capabilities)` lists afresh on every call, and a name the
cached list lacks is looked up once more before it fails.

## Invocation — Before

The agent hand-typed the qualified name and any dataset-id strings. Asked to
retype a dataset id, the model would sometimes grab the Bedrock tool-use id (`tooluse_…`) it could see
in context instead of the workspace dataset id — the id-transcription bug this
redesign removes.

```mermaid
sequenceDiagram
    autonumber
    participant LLM as Agent (sandbox)
    participant INV as SDKToolInvoker
    participant GW as Xylem gateway
    participant W as Warden
    participant R as Roots server

    LLM->>INV: tools.call("esri-1_USGSSeismicDatav1", {...})
    Note over LLM,INV: qualified name hand-typed from a prior turn
    INV->>GW: POST /gateway/tools/{server}/{tool}/invoke
    GW->>W: check_resource_permission
    W-->>GW: allow
    GW->>R: MCP tool call
    R-->>GW: WorkspaceObject metadata
    GW-->>INV: compact summary
    INV-->>LLM: dataset id string (must be retyped → transcription risk)
```

## Invocation — After

The source handle carries its own qualified name, and handle-based calls pass
the `WorkspaceObject` itself — `artifacts.get`/`update`/`delete` extract the real
`.id` (`artifacts.py::_extract_id`), so the agent never transcribes an id. The
underlying invoke path is unchanged.

```mermaid
sequenceDiagram
    autonumber
    participant LLM as Agent (sandbox)
    participant SRC as data.sources / artifacts
    participant INV as SDKToolInvoker
    participant GW as Xylem gateway
    participant W as Warden
    participant R as Roots server

    LLM->>SRC: data.sources.earthquake(where="mag >= 4")
    Note over SRC: handle already holds its qualified_name
    SRC->>INV: invoke(qualified_name, args)
    INV->>GW: POST /gateway/tools/{server}/{tool}/invoke
    GW->>W: check_resource_permission
    W-->>GW: allow
    GW->>R: MCP tool call
    R-->>GW: WorkspaceObject metadata
    GW-->>INV: compact summary
    INV-->>LLM: WorkspaceObject handle (chain .sql(), .summarize())
    LLM->>SRC: artifacts.get(handle)
    Note over SRC: _extract_id pulls the real .id from the handle<br/>— no id string retyped
```

## Why the change

| Dimension | Before | After |
|-----------|--------|-------|
| Discovery | keyword search over a ranked index (`catalog.*`) | introspection over live objects (`data.sources`, `capabilities`; `dir`, `groups()`), with ranked `search()` as an explicit fallback |
| Vocabulary gap | `earthquake` misses a `seismic` source | resolves via the source's own description; `search()` (semantic, else lexical) bridges the rest |
| Capabilities | undiscoverable → agent invents tool names | `dir(capabilities)` + metadata resolution |
| Where knowledge lives | ranking index + query heuristics | with the tool (ships to production untouched) |
| Cross-turn state | opaque qualified-name string | handle in scope |
| Id transcription | agent retypes ids, and sometimes retypes the wrong one | handle-based, ids never retyped |
| Determinism | ranked, may truncate under LIMIT | filtered SELECT, no LIMIT, no rank |

See also [Execution Flow](execution-flow.md) for the full request path an agent
message travels.
