# Roots contracts tests

Unit tests for the `roots` contracts package — storage, Arrow, paging, geometry,
the workspace data layout and location guard, S3 and schema helpers. No cluster
required. Each Roots server is tested in its domain package instead
(`packages/roots/<domain>/tests/<server>/`), and the cross-server invariants in
`packages/tests/architecture/test_roots_*.py`.

```bash
uv run pytest src/roots/tests/                          # the contracts
uv run pytest packages/roots/geospatial/tests/esri/ -v  # one server
make unit-roots                                         # contracts and every domain
```

## Conventions

Per the repo standard: no `conftest.py` here, fixtures live at the top of the file
that uses them, and tests must not share mutable state. These tests never import a
domain package. Use `@pytest.mark.asyncio` for async tests and
`@pytest.mark.parametrize` rather than loops. Tests that need a live cluster belong
in `packages/tests/integration/`, never here.
