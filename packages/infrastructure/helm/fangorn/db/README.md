# Database Migrations

Uses [dbmate](https://github.com/amacneil/dbmate) for versioned schema migrations.

## Quick Start

```bash
# Install dbmate (single binary, no dependencies)
brew install dbmate          # macOS
curl -fsSL -o /usr/local/bin/dbmate https://github.com/amacneil/dbmate/releases/latest/download/dbmate-linux-amd64 && chmod +x /usr/local/bin/dbmate  # Linux

# Run migrations against local dev cluster
export DATABASE_URL="postgres://postgres:postgres@localhost:5432/fangorn?sslmode=disable"
cd packages/infrastructure/helm/fangorn/db
dbmate up
```

## How It Works

- Migrations are plain SQL files in `migrations/` with `-- migrate:up` / `-- migrate:down` markers
- Each migration runs as superuser with `SET ROLE` to ensure table ownership
- Applied migrations are tracked in `public.schema_migrations`
- Files are timestamp-ordered: `YYYYMMDDHHMMSS_description.sql`

## Creating a New Migration

```bash
cd packages/infrastructure/helm/fangorn/db
dbmate new description_of_change
# Edit the generated file in migrations/
```

## Schema Authority

`migrations/` is the only authoritative schema. `templates/db-init-job.yaml`
mounts the role/schema bootstrap and MLflow bootstrap, then runs `dbmate up`.
Do not recreate per-service schema snapshots under `sql/`; they are not part of
the deployment path and drift from the ordered migrations.

## Per-Schema Pattern

All migrations use `SET ROLE {service}_user` and `SET search_path TO {schema}`
at the top. This ensures tables are owned by the correct service user when
applied via the superuser DSN.
