---
name: roots-contracts-guide
description: The Roots contracts package — what every Roots domain package shares.
---
# Roots contracts (`src/roots`)

`fangorn.roots.core` (distribution `fangorn-roots-core`, code in
`src/roots/fangorn/roots/core/`) is the base every Roots domain package
(`packages/roots/<domain>/`, guide: `packages/roots/AGENTS.md`) builds on. It holds
only what two or more domains share, and no server:

| Module | What it is |
|---|---|
| `fangorn.roots.core.storage` | The dataset storage layer (`BaseStorage`, `DatasetStorage`, `IcebergStorage`, `DocumentStorage`, `StorageFactory`): persist, read, incremental pages, dimensions |
| `fangorn.roots.core.arrow`, `fangorn.roots.core.paging`, `fangorn.roots.core.truncation` | What storage is built on: GeoJSON→Arrow, capped page fetches, the truncation notice |
| `fangorn.roots.core.geometry` | CRS transforms, buffering, bounds, WKT helpers — always `[longitude, latitude]` |
| `fangorn.roots.core.data_prefix`, `fangorn.roots.core.workspace_location` | The workspace data layout and the location guard every server taking a `WorkspaceObject` installs |
| `fangorn.roots.core.inline_data` | Inline result blocks a tool returns beside a persisted dataset |
| `fangorn.roots.core.s3` | S3 URI helpers |
| `fangorn.roots.core.schema_fields` | JSON Schema → Pydantic field specs and the `x-fangorn-feature-order` extension, for the dynamic-tool servers |

The package's public names are exported from `fangorn/roots/core/__init__.py`. It is
`fangorn.roots.core`, not `fangorn.roots`: `fangorn.roots` is a namespace level the
domain distributions contribute to, so it holds no modules and no `__init__.py`.

## Rules

- **A module comes here only when a second domain needs it.** Moving one in is a
  reviewed change, never an import across domains. A module one domain uses lives
  in that domain (`fangorn.roots.<domain>.common` when two of its servers share it).
- **`fangorn.roots.core` imports no domain package and no
  `fangorn.roots.geospatial.science`**, and no Roots package imports
  `fangorn.entmoot` or `fangorn.xylem`; the import-linter config in
  `pyproject.toml` here covers every Roots package (`cd src/roots && uv run
  lint-imports`; pre-commit and CI run it).
- **Dependencies are declared, not inherited.** This package's `pyproject.toml`
  lists exactly the distributions its modules import, plus the PostgreSQL drivers
  the Iceberg catalog loads by DSN;
  `packages/tests/architecture/test_roots_declared_dependencies.py` fails on an
  undeclared import or an unused declaration.

## Tests

Unit tests are in `src/roots/tests/`, and never import a domain package; a
behaviour seen through a server is tested in that domain's `tests/`.
