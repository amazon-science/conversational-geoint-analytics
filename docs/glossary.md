# Glossary

Names you will meet before anything defines them.

This page is **binding on the code**, not just a reader aid. Where a concept has one
name here, the code uses that name and no synonym. `packages/tests/docs/` enforces
the mechanical parts. If you need a new term, add it here first.

## The services

The components are named after parts of a tree. The metaphor is the only reason
they're called this; it carries no technical meaning.

| Name | What it is |
|---|---|
| **Heartwood** | The shared library every service imports — domain models, the MCP framework, the DuckDB pool, logging, tracing. Not deployed. |
| **Warden** | Authorization. Validates callers, resolves workspace membership, mints execution tokens, owns the audit trail. |
| **Xylem** | Data and tool coordination. Owns the object catalogue, the tool registry, and the one atomic path that invokes a tool and records what it produced. |
| **Roots** | The fleet of MCP servers that do domain work — querying ArcGIS, running spatial statistics, training a model. Mostly stateless; `roots-mlops-capabilities` owns its own Postgres schema, and `esri`/`ogc` run as multi-instance fleets. |
| **Entmoot** | Agent orchestration. Runs the agent loop, streams events, owns script and alert state. |

## The concepts

| Term | What it means |
|---|---|
| **Workspace** | The isolation boundary. Every object, tool call, and query is scoped to one. See [Workspaces](concepts/workspaces.md). |
| **Workspace object** | The universal data primitive — a dataset, document, model, or capability. Workspace-scoped, dimensioned, and carrying a `DataStructure` (`STRUCTURED` / `UNSTRUCTURED` / `BLOB`) that says how to read it, not what domain it is. |
| **Dimensional metadata** | Six correlation axes (tabular, spatial, temporal, imagery, model, capability) that objects carry, so two datasets can be related without per-pair integration code. |
| **Script** | A saved unit of agent-authored Python that can be re-run or scheduled. The script *is* the workflow — there is no separate graph. |
| **Monitor / alert** | A named thing a script watches. The script declares its own verdict (`alerts.alarm(...)`); nothing re-evaluates it afterwards. |
| **Capability** | A fitted model behind a KServe endpoint, registered as a named MCP tool any agent or script can call. Built in chat; served by `roots-mlops-capabilities`. |
| **Skill** | An on-demand playbook the chat agent activates mid-turn. Platform admins manage skills in Entmoot (`/api/v1/admin/skills`); the built-ins ship with Entmoot and are seeded at startup ([Skills and context](concepts/skills-and-context.md#built-in-skills)). Only its name and description sit in the system prompt — progressive disclosure, so a long playbook costs nothing on turns that don't need it. |
| **Context block** | A platform-managed standing instruction (`/api/v1/admin/context-blocks`). Every enabled block is appended to every chat agent's system prompt, workers included. |
| **Notes** | A conversation-scoped research board (`notes` SDK scope, Valkey key `notes:{workspace_id}:{user_id}:{session_id}`, so one user's chat never reads another's board) that a chat lead and its spawned workers can append to, attributed by role. Chat's default scopes leave it out. Backend-only today — no UI. |
| **Viewport** | A UI panel that renders one kind of workspace object. Names are in `ViewportType` (`packages/ui/core`). Pluggable. |

## One concept, one name

Each row is a name the code used to carry twice. The left column is the only name
now in use; the right records what it replaced, so a search for the old name lands
here.

| Use this | Not this | Why |
|---|---|---|
| `ObjectCatalogueService` | ~~`AgentDataStore`~~ | A module existed only to re-export the class under a second name. Two names, one class, and the docs picked whichever. |
| `WorkspaceObject` | ~~`WorkspaceOutput`~~ | An import alias gave the core primitive a second name inside one roots server. |
| `ToolInvocationResult` | ~~`InvokeToolResponse`~~ | Same, on Xylem's invoke route. |
| `ErrorCode` | ~~`EC`~~ | A two-letter alias in seven places, for a type whose full name is already short. |
| `artifacts.*` | ~~`reports.*`~~ | `reports` was renamed to `artifacts`. The old name survives **only** so scripts saved before the rename still render as graphs — it is not callable, and nothing new may use it. |

## Words that mean more than one thing

These are genuinely distinct concepts that happen to share a word. The code
disambiguates them by type; this table exists so prose can too. Do not "unify" them.

| Word | Meaning A | Meaning B | Meaning C |
|---|---|---|---|
| **capability** | A trained model exposed as an MCP tool (the usual sense) | One of the five dimensional axes (`CapabilityInfo`) | The name of an integration-test stage |
| **tool group** | A coarse label on a registered *server* (`mcp_servers.tool_group`), used to scope discovery | Entmoot's per-agent `ToolGroup` model — a different thing entirely | — |
| **dimension** | One of the six correlation axes on a workspace object | One of the LLM judge's scoring dimensions in the eval harness | Mathematical dimensionality, in `fangorn.roots.geospatial.science` |
| **catalogue** | Xylem's object catalogue (the data) | Xylem's tool registry is *not* this — say "registry" | — |

## The acronyms

| Acronym | Expansion and meaning |
|---|---|
| **MCP** | Model Context Protocol. The uniform contract every tool speaks; the reason adding a data source doesn't change the platform. |
| **CEDAR** | The name of the sandboxed-Python SDK the agent writes code against. **It is not an execution mode**, and it is unrelated to *AWS Cedar*, the policy language (which an ADR separately evaluates for authorization — different thing entirely). |
| **AutoML** | Not a mode or a service — the name of the chat skill (`automl`) that hands a capability build to a model-builder worker, which submits it for the platform to train and ship. See [the AutoML-skill ADR](adrs/2026/q3/automl-skill.md). |
| **Model-builder** | The spawn role that designs one capability build and submits it with `automl.submit`. It follows the `model-building` skill and is the only agent holding the `automl` scope; the chat lead follows its build with `builds.status()`. |
| **SEADS** | The retired capability-build execution mode — a proper noun the repo never expanded. Its workflow is now the `automl` chat skill ([the AutoML-skill ADR](adrs/2026/q3/automl-skill.md), which supersedes [SEADS](adrs/2026/q2/seads.md) and [SEADS steward](adrs/2026/q2/seads-steward.md)). The term survives only in historical records — the q2 ADRs, the q3 ADRs that supersede them, and dated investigations — and as a legacy compatibility key in code (the viewport and agent-id migrations that map the old `seads` id to `capabilities`). New code and prose should say *capability build* or the `automl` skill. |
| **ASPEN** | The historical name for the plans-and-scheduling work. Scripts and the scheduler came out of it; there is no service called Aspen and no code should reference the name. |
| **PDR / ADR** | Product / Architecture Decision Record. ADRs cover technical architecture, PDRs cover product intent. |
| **OMTAD** | The default maritime AIS source for the demo data builder. The repo never expands it — treat it as a proper noun. Only two demos use it; the other four use **DMA** (Danish Maritime Authority AIS) and say why on the page. |
| **DMA** | Danish Maritime Authority — the AIS source four of the six demos use. |
| **BFF** | Backend-for-frontend — here, the Next.js route handlers that sit between the browser and the platform API. |

## Execution modes

Two, and only two (`ExecutionMode` in `src/entmoot/fangorn/entmoot/domain/models/agent.py`):

| Mode | What runs |
|---|---|
| **CHAT** | An interactive agent that writes and runs sandboxed Python, discovering tools by introspection. |
| **SCRIPT** | A saved script's source, re-run without an LLM. |

Building a capability is **not** a mode. It is a CHAT turn in which the agent
activates the `automl` skill and hands the build to a model-builder worker; the
platform then runs the build as its own job.
