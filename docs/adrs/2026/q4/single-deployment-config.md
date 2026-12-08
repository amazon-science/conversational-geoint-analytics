# One deployment configuration model

> **Status:** Accepted
> **Component:** Infrastructure
> **Author:** Platform Team
> **Created:** 2026-10-12

## Context

Nine independent places decide what one environment deploys. Each has its own
format, its own reader, and no shared schema:

| # | Place | Holds |
|---|-------|-------|
| 1 | `config/deployments/<env>.yaml` | Topology, edge, identity, network |
| 2 | `aws/cdk.json` context | SAML federation, legacy domain |
| 3 | `config/components.yaml` | Features and component enablement |
| 4 | `clusters/<env>/values.yaml` | Sizing, MCP servers, per-env Helm values |
| 5 | `clusters/<env>/*.yaml` (envsubst) | Namespaces, service accounts, ExternalSecrets |
| 6 | SSM parameters (~25 scalars + edge) | What CDK provisioned |
| 7 | `FANGORN_*` env vars, `export_infra_vars` | Transport between the above |
| 8 | `values.yaml.tpl`, `values-<env>.yaml{,.tpl}` | Hand-mapped Helm values |
| 9 | Chart `values.yaml` | Defaults |

The same fact is restated in several of them, each consumer re-derives what the
producer meant, and nothing can answer "what is this environment configured as?"
in one place. A configuration wizard over this layout would only hide the
sprawl.

## Decision

Build **`packages/configuration/`**: one package that owns every configuration
object an environment has, and is the only code that reads, writes, validates or
renders them.

### What it is

- **One data model.** Each configuration object (deployment, edge, features,
  servers, sizing, provisioned outputs, …) has a typed schema with a
  `schemaVersion`. Defaults and layering (profile → tier → environment) live in
  the model, not in consumers.
- **Stores behind one interface.** `read`, `write`, `list` and `delete` an object
  in a store:
  - **SSM** is the record of a deployed environment, under
    `/fangorn/<env>/config/<object>`. Parameter versions give history, and CDK
    writes its provisioned outputs as an object in the same space.
  - **Files** (`config/deployments/<env>.yaml`) are the portable, reviewable form,
    used for import/export, code review, CI and air-gapped installs.
- **CRUD.** A CLI (`fangorn config get | set | list | delete | diff`) and a
  library API over the model. `diff` compares a file with SSM, or two
  environments.
- **Migrations.** Every schema change ships a `vN → vN+1` function. The package
  migrates stored objects on read and can rewrite them (`fangorn config
  migrate`), so an environment configured under an older schema keeps deploying.
  Migrations are tested against fixtures of every prior version.
- **Renderers.** The model renders what each downstream tool needs: CDK context,
  each chart's Helm values, and cluster manifests. Nothing else maps
  configuration. There is no bash, jq or envsubst.

### What happens to the nine places

| # | Becomes |
|---|---------|
| 1, 2, 3, 4 | Objects in the model (file and SSM forms) |
| 5, 8 | Renderer output; the files are deleted |
| 6 | A store (SSM); CDK writes one outputs object instead of scalars |
| 7 | Deleted; consumers call the package |
| 9 | Chart defaults; the only configuration that stays in a chart |

### Who uses it

Deploy scripts, preflight, `render_invariants.py` and CI call the package, so
what is checked is what ships. A **configuration wizard** is a front end on the
same model: it walks an operator through an environment, writes objects through
the package, and runs the existing deploy phases. It is not part of the admin
panel, which does not exist at bootstrap and must not hold account-admin
credentials. Settings the platform can change live belong in the admin panel and
leave this model.

## Consequences

- One answer to "what is this environment configured as": `fangorn config get`.
- Schema changes are routine: write the migration, ship it.
- Running `helm upgrade` by hand without rendered values is unsupported.
  `helm rollback` is unaffected.
- The rollout is ordered: CDK must publish its outputs object once before the
  deploy can read it.
- The work lands as a series of changes, each moving one place into the package,
  tracked in the *Single Deployment Configuration Model* epic.

## Open questions

- **Authority between stores.** When the file and SSM differ, which wins? The
  likely answer is: a deploy publishes the file to SSM, and the wizard and CLI
  write SSM and export a file for review. This must be settled before the first
  write path ships.
- **SSM limits.** Parameters cap at 8 KB (advanced tier), so large objects are
  split per object or per section.

## Alternatives considered

- **A bash/jq values library** (built on `refactor/unify-helm-values`). It removed
  the templates, but added a second, stringly-typed resolver.
- **Extending `values-generator.ts` in place.** Closer, but it has no store, no
  CRUD and no migrations. It becomes the core of the package rather than a
  sibling of it.
- **A wizard over the current layout.** It would write to nine places, hiding the
  problem rather than removing it.
