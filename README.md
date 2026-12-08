# Fangorn Platform

An intelligence analytics ecosystem for geospatial analysis workflows.

This repository accompanies the paper
[Fangorn: A Conversational Platform for Geospatial Intelligence Analytics](https://www.amazon.science/publications/fangorn-a-conversational-platform-for-geospatial-intelligence-analytics-demo)
(ACM SIGSPATIAL 2026, Demo Track).

This code is being released solely for academic and scientific reproducibility purposes, in support of the methods and findings described in the associated publication. Pull requests are not being accepted in order to maintain the code exactly as it was used in the paper.

The code is licensed under CC-BY-NC-4.0 (see [LICENSE](LICENSE)).

## Overview

Fangorn lets analysts run geospatial analyses through natural-language requests to an agent, which calls GIS, data and ML tools on their behalf.

The platform follows a forest metaphor. Each component depends only on the ones above it:

- **Heartwood** — Foundation (config, logging, models, MCP framework, shared DuckDB pool)
- **Warden** — Authorization (workspaces, users, tokens)
- **Xylem** — Data transport (catalogue, DuckDB query engine, MCP gateway, analytics)
- **Roots** — External integrations as MCP servers (ESRI, OGC, STAC, Location, geospatial, analytics, ML)
- **Entmoot** — Agent orchestration

## Quick start

Fangorn runs as a whole platform in a local k3s cluster — that is the primary
development environment, not an optional extra.

**Linux x86_64 with passwordless `sudo`.** `make build` imports images via
`sudo k3s ctr` and the port-forward helper uses `setsid`, so macOS needs a Linux
VM or an EC2 instance.

```bash
git clone <this repo's clone URL> fangorn
cd fangorn

uv sync --all-packages --all-groups   # both flags, always
npm install

aws s3 mb s3://fangorn-dev-local-$USER   # local dev uses REAL S3
make setup-env                            # copies .env.template to .env
$EDITOR .env                              # set S3_BUCKET (and S3_REGION)
make build dev                            # ~18 min first time, then hot reload
```

Open <http://localhost:3000/> and sign in as `analyst` / `analyst`.

`make setup-env` only scaffolds `.env`; it does **not** prompt and it does not set
your credentials. `make dev` refuses to start while `S3_BUCKET` is still the
template placeholder. Local dev also uses **real Bedrock**, so the model in `.env`
must be enabled in your account and region.

Prerequisites (Docker, k3s, Helm, uv, node, `jq`, `yq`, `envsubst`), the full `.env`
walkthrough, credential rotation, and teardown are in
**[Local development](docs/deployment/local-development.md)** — kept in one place
so this page can't drift from it.

### Day to day

```bash
make status          # pod status across all namespaces
make logs-xylem      # tail one service (logs-entmoot, logs-warden, …)
make restart-entmoot # restart one deployment
make refresh-creds   # rotate AWS credentials when they expire
make redeploy        # clean + deploy
make help            # every target, grouped
```

Tests: `uv run pytest` for Python, `npm run test` for the UI. Layers and markers
are described in [Testing](docs/architecture/containers/testing.md).

## Project Structure

```
fangorn/
├── src/                    # Python workspace packages
│   ├── heartwood/         # Foundation
│   ├── warden/            # Authorization
│   ├── xylem/             # Data transport
│   ├── roots/             # Contracts the Roots domain packages share
│   └── entmoot/           # Agent orchestration
├── packages/              # Roots domains, UI, infrastructure, tests
│   └── roots/             # External integrations, one package per domain
├── docs/                  # Documentation (MkDocs)
└── pyproject.toml         # Workspace configuration
```

## Documentation

Full documentation is available via MkDocs:

```bash
# Start local docs server
uv run mkdocs serve

# Access at http://localhost:8000
```

Key documentation sections:

- [Deployment](docs/deployment/index.md) — standing up an AWS environment
- [Installing on your own Kubernetes](docs/deployment/own-cluster.md) — k3s or any cluster you run, from a registry you load
- [Local development](docs/deployment/local-development.md) — the k3s iteration loop
- [Architecture](docs/architecture/c4-model.md) — C4 model, containers, components
- [Concepts](docs/concepts/index.md) — workspaces, execution flow, trust boundaries

### Deploying to AWS

The quick start above covers **local k3s only**. To stand up a real AWS
environment (a new account, a new region), the operator-facing surface is a single
config file per environment:

```bash
TARGET=my-region make new-env    # scaffolds clusters/my-region/, the deployment
                                 # config, and the environment's own gateway values
                                 # file (the gateway deploy no longer inherits
                                 # another environment's — a missing one is an error)
$EDITOR packages/infrastructure/config/deployments/my-region.yaml

# Check the resolved config before creating anything (no AWS calls):
cd packages/infrastructure/aws
npx tsx lib/outputs/values-generator.ts --env my-region --env-contract

TARGET=my-region make bootstrap-env-check     # validate tools, creds, overlay
TARGET=my-region make bootstrap-env-dry-run   # show what each phase would do
TARGET=my-region make bootstrap-env           # deploy
```

`packages/infrastructure/config/deployments/template.yaml` documents every
deployment choice inline.
Options whose support has not landed yet are refused at resolve time with the
tracking issue named, so a config never silently deploys something other than
what it describes. Full detail: [`packages/infrastructure/AGENTS.md`](packages/infrastructure/AGENTS.md)
and [`packages/infrastructure/scripts/README.md`](packages/infrastructure/scripts/README.md).

## Development

[CONTRIBUTING.md](CONTRIBUTING.md) describes the development workflow, code quality
standards and testing guidelines used to build this code. Pull requests are not
being accepted (see above).

## License

Licensed under CC-BY-NC-4.0 — see [LICENSE](LICENSE).
