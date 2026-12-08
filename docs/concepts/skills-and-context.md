# Skills and context

Platform admins can change what every chat agent knows without a code change.
There are three things to manage:

| | Skill | Context block | Base prompt |
|---|---|---|---|
| What it is | An on-demand playbook | A standing instruction | The chat agent's core instructions |
| When the agent sees it | Name and description always; full text only after the agent activates it | Always, after the base prompt | Always, at the top of the system prompt |
| Cost when unused | One line in the prompt | Its full text on every model call | Its full text on every model call |
| Typical use | How to use a new connector, a multi-step analysis method | House rules: units, citation style, what never to do | Rewording how the agent works overall |

All three are managed in the `/admin` UI under **Skills**, **Context** and
**System Prompt**, or through Entmoot's admin API. Workspace owners can also save
skills for their own workspace; see [Workspace skills](#workspace-skills).

## Who owns what

Entmoot owns all three: they live in its schema (`entmoot.skills`,
`entmoot.context_blocks`, `entmoot.system_prompts`, plus
`entmoot.workspace_skills` for workspace skills) and its routes edit them. When the chat worker builds an agent, it reads the workspace's enabled
skills and context blocks directly from that database. The base prompt is
resolved when an execution is submitted.

```mermaid
sequenceDiagram
    autonumber
    participant Admin as Platform admin
    participant API as Entmoot API
    participant PG as Postgres (entmoot schema)
    participant W as Entmoot worker
    participant A as Chat agent

    Admin->>API: PATCH /api/v1/admin/skills/{name}
    API->>PG: compare-and-swap on revision
    Note over API: a user sends a message
    API->>PG: base prompt override?
    API->>W: job with the rendered base prompt
    W->>PG: enabled skills + context blocks
    W->>A: build agent: skills plugin + prompt with context
```

Spawned workers share the lead's copy of the skills and context. A chat
executor wired without a way to read them refuses to build the agent, so an
agent never runs without its skills and context.

### Loud failures

An agent missing its playbooks or running a broken prompt gives answers that
read as model error, so these fail loudly instead:

- If the built-in skills can't be seeded at startup (a malformed or oversized
  `SKILL.md`, an unknown SDK scope, an empty set, or the database refusing the
  write), Entmoot doesn't start. A rollout then stalls on the old pods rather
  than serving chats without the platform playbooks.
- If the base prompt override no longer renders, or renders to nothing but
  whitespace, submitting a chat returns `503 SYSTEM_PROMPT_INVALID`. The agent
  listing (`GET /agents`, `GET /agents/chat`) still answers and marks the chat
  agent with `base_prompt_state: invalid`. Saves are checked by
  rendering, but the override renders again for every execution, and its output
  can change after the save: a branch on `{{ current_date }}` can take a
  different path, and a release can change the variables. Fix or reset the
  override in **Admin → System Prompt**.

## Skills

A skill has a name (a lowercase slug), a description, markdown instructions,
and two pieces of wiring:

- `sdk_scopes`: the sandbox SDK namespaces the playbook teaches, such as
  `spatial` or `builds`. The agent is offered the skill only when every one of
  them is available in the session, and the live method signatures for those
  namespaces are appended to the instructions when the agent is built, so they
  arrive with the playbook when the agent activates it. A scope that names no
  sandbox namespace is refused with a 422 when the skill is saved. For a built-in nobody has
  edited, those namespaces are also left out of the always-on SDK catalogue,
  since the skill carries them. One exception: a skill may name `ui` to be
  offered only where `ui` exists, but its signatures stay in the always-on
  catalogue and are not appended to the playbook, since `ui.*` is used on nearly
  every turn; `document-viewing` is gated this way. A custom skill, or a
  built-in an admin has edited, never removes a namespace from the catalogue.
- `lead_only`: keeps the skill from spawned workers.

The description is the only part the agent reads before deciding to activate a
skill, so it has to name the situations the skill covers.

### Built-in skills

The built-in skills ship in the Entmoot package, in `src/entmoot/fangorn/entmoot/skills/<name>/SKILL.md`:
`spatial-analytics`, `script-authoring`, `artifact-authoring`, `document-qa`,
`document-viewing`, `automl` and `model-building`. Each
is an Agent Skills document: YAML front-matter with `name`, `description` and a
`metadata` mapping (`sdk-scopes`, `lead-only`), over a markdown body.

Entmoot seeds them when it starts, beside its system agent templates, so every
rollout (an image-only roll included) brings the skill text that matches its
code. Replicas starting together take turns under an advisory lock. Entmoot
converges the stored skills on the shipped set:

- A built-in that isn't stored yet is inserted, unless a custom skill already
  holds its name: then the custom skill wins and the built-in is not installed
  (the seed log lists it as shadowed).
- A built-in an admin hasn't edited takes the new text.
- A built-in an admin has edited keeps the admin's text and is shown as
  **Modified**. Each row keeps the version it was last seeded with, so
  **Reset to default** restores the latest shipped text.
- A built-in that no longer ships is deleted, or kept as a custom skill
  (enabled or not, as it was) if an admin edited it.
- An admin can disable a built-in but not delete it. Toggling one doesn't mark
  it **Modified**, and a restart keeps the toggle.

The seed is all or nothing: one malformed or oversized document, or one that
names an unknown SDK scope, refuses the whole set and Entmoot fails to start.
The unit tests check the shipped set against the same rules, so a bad edit
fails CI first.

### Adding a skill for a new connector

1. Register the connector's MCP server as usual.
2. In **Admin → Skills**, create a skill. Write a description naming the
   questions it answers, and instructions that explain how to call the
   connector's tools from `execute_python`.
3. Leave `sdk_scopes` empty unless the playbook depends on a specific SDK
   namespace.

The next chat turn in any workspace picks it up. No deploy is needed.

To ship it with the platform instead, add
`src/entmoot/fangorn/entmoot/skills/<name>/SKILL.md`. The directory name must
match the front-matter `name`. Set `description`, and under `metadata` set
`sdk-scopes` as a space-separated string (required, and may be empty) and
optionally `lead-only` as `"true"` or `"false"`; the markdown body is the
instructions. It reaches a cluster when the new Entmoot image starts. If an
admin already created a custom skill with that name, the custom one stays and
the shipped one is skipped.

## Context blocks

A context block has a title, a markdown body, a position and an enabled flag.
Every enabled block is appended, in position order, to the system prompt of
every chat agent in a single `<platform_context>` section. That includes
custom agent definitions and spawned workers.

Every enabled block costs prompt space on every model call, so Entmoot caps
the combined length of their bodies. A save that would push the enabled total
over the cap is refused with a 422; Entmoot never truncates a block to fit. The
total is summed and the block written in one transaction under a lock, so two
admins saving at once can't together exceed the cap.

## Base prompt

The chat agent's base prompt ships as `prompts/system.xml.j2`. An admin can
replace it in **Admin → System Prompt**. The override is a template too, with
two variables, `{{ current_date }}` and `{{ current_year }}`. It renders in
Jinja's sandboxed mode with strict variables, so it can't reach Python internals,
and a misspelled variable fails the save with a 422 instead of rendering as
blank in every chat. A template that renders to nothing but whitespace is
refused the same way. **Reset to default** deletes the override and the shipped
prompt applies again. Custom agent definitions keep their own prompts and are
not affected.

An override records the shipped template it was saved against. When a release
changes the shipped prompt, `GET /admin/system-prompt` reports
`shipped_template_changed` and the pane flags the override: it may be missing
instructions the new code relies on. Compare it with the shipped prompt, which
`GET /admin/system-prompt` returns as `shipped_template` and the pane shows
read-only under **View shipped prompt** (Reset would delete the override), then
save it to mark it reviewed.

The override text is admin content: only `GET /admin/system-prompt` returns it.
The agent listing any workspace user can read (`GET /agents`,
`GET /agents/chat`) carries the shipped prompt for the chat agent and a
`base_prompt_state` of `shipped`, `overridden` or `invalid`. The agent itself
still runs with the override, so a user can ask it about its instructions;
don't treat an override as a secret store.

## Limits and configuration

| Setting | Default | Applies to |
|---|---|---|
| `ENTMOOT_SKILL_DESCRIPTION_MAX_CHARS` | 2000 | Each skill description |
| `ENTMOOT_SKILL_INSTRUCTIONS_MAX_CHARS` | 100000 | Each skill's instructions |
| `ENTMOOT_CONTEXT_MAX_CHARS` | 20000 | All enabled context blocks combined |
| `ENTMOOT_SYSTEM_PROMPT_MAX_CHARS` | 100000 | A base prompt override |
| `ENTMOOT_WORKSPACE_SKILLS_MAX` | 50 | Skills saved in one workspace, enabled or not |

Edits use optimistic concurrency. Every save carries the `expected_revision` it
was based on, and a stale one gets a 409 with the current revision, so two
admins can't overwrite each other without noticing. Revisions come from one
Postgres sequence shared by all four tables, so a revision is never reused,
even after a skill is deleted and re-created or the base prompt is reset and
saved again. The shipped base prompt is revision 0.

## API

All paths are under Entmoot's `/api/v1`. The `/admin` routes require a platform
admin:

| Method | Path | Use |
|---|---|---|
| GET, POST | `/admin/skills` | List, create a custom skill |
| PATCH, DELETE | `/admin/skills/{name}` | Edit or toggle, delete a custom skill |
| POST | `/admin/skills/{name}/reset` | Restore a built-in's seeded version |
| GET, POST | `/admin/context-blocks` | List, create |
| PATCH, DELETE | `/admin/context-blocks/{block_id}` | Edit or toggle, delete (`block_id` is a UUID) |
| GET, PUT | `/admin/system-prompt` | Read the effective base prompt, override it |
| POST | `/admin/system-prompt/reset` | Restore the shipped base prompt |

The `/skills` routes act on the workspace of the request (the
`X-Fangorn-Workspace` header, as for agents and scripts):

| Method | Path | Scope | Use |
|---|---|---|---|
| GET | `/skills` | `read` | The enabled platform skills, then the workspace's, and `can_manage` |
| GET | `/skills/{name}` | `read` | A workspace skill, else an enabled platform skill |
| POST | `/skills` | `manage` | Save a workspace skill |
| PATCH, DELETE | `/skills/{name}` | `manage` | Edit or toggle, delete a workspace skill |

## Workspace skills

Every workspace gets the enabled platform skills. A workspace's owners can add
their own: the same fields as a platform skill (name, description, markdown
instructions, `sdk_scopes`, `lead_only`, `enabled`), offered to the chat agent in
every session in that workspace and in no other. The UI shows them in the
workspace's **Skills** pane.

- **Who can write.** Saving, editing and deleting need the workspace `manage`
  scope, which only owners hold. Members and viewers can list and read the set,
  so they can see which skills their agent has. A skill is only text for the
  agent: it grants no tools or data, and is still offered only when the
  session has every SDK scope it names.
- **Platform skills are read-only here.** The listing shows them without their
  instructions; only platform admins see or edit those, in `/admin`.
- **Names.** A workspace skill can't take a name a platform skill holds, enabled
  or not: the save is a 409 `SKILL_NAME_TAKEN`, as is a name the workspace
  already uses. If a platform admin later adds a skill with the same name, the
  platform skill wins: the workspace skill stays stored but is not offered, and
  the listing marks it `shadowed`. Rename it to bring it back.
- **Limits.** The skill size limits above apply, and a workspace holds at most
  `ENTMOOT_WORKSPACE_SKILLS_MAX` skills; one more is a 422
  `WORKSPACE_SKILL_LIMIT`. Every enabled skill's description sits in every chat
  prompt in the workspace, so disable what is not in use.
- **Concurrency and audit.** Edits carry `expected_revision` like the admin
  routes, and a stale one is a 409 with the current revision. Each write records
  the principal (`created_by`, `updated_by`) and logs one `Admin write` line with
  the workspace id.
- **Catalogue.** Like a platform admin's custom skill, a workspace skill never
  removes a namespace from the always-on SDK catalogue.

At run time the merge happens in `SkillService.effective(workspace_id)`: the
enabled platform skills, then the workspace's enabled skills whose names no
platform skill holds. The executor only renders what it returns.

Turning a platform skill off for one workspace, sharing skills across
workspaces, and agents writing skills are not supported.

## Evals

Eval ground truth assumes the shipped skill text and the shipped base prompt. On
a cluster where an admin has edited or disabled either, eval scores reflect
that cluster's configuration.
