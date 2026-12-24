# Operations Exception Triage Console

FastAPI + SQLAlchemy 2 (async) + LangGraph backend, with a Next.js 15 + React 19 frontend.
Stage 1 provides authentication and role-based access control. Stage 2 adds PostgreSQL,
Alembic migrations, persistent LangGraph PostgreSQL checkpoints, and Docker Compose.

## Architecture

```
Browser
  -> Next.js frontend (port 3000)
       -> /v1/* and /health/* proxy (server-side rewrite) -> FastAPI backend (port 8000)
                                                              -> PostgreSQL (port 5432, internal Docker network)
                                                                   - business + auth tables (Alembic)
                                                                   - LangGraph checkpoint tables (saver setup)
```

- The backend is the security authority. All authorization checks run on the backend.
- The frontend uses first-party cookies through the Next.js proxy.
- PostgreSQL is the primary database for the Dockerized application.
- SQLite stays available for local development and automated tests.
- Business data tables and LangGraph checkpoint tables can share one PostgreSQL
  database, but they use separate tables and separate connection paths.

## Project layout

```
backend/
  app/                  FastAPI application (auth, ingestion, workflow, policy, shared)
  alembic/              Alembic environment and migrations
  alembic.ini           Alembic configuration (URL comes from settings)
  scripts/              Explicit data migration utility
  tests/                Pytest suite (isolated SQLite/PostgreSQL test databases)
  Dockerfile            Multi-stage backend image
  docker-entrypoint.sh  Runs `alembic upgrade head`, then starts uvicorn
frontend/
  Dockerfile            Multi-stage Next.js standalone image
docker-compose.yml      PostgreSQL + backend + frontend
.env.example            Safe example environment values
```

## Environment variables

Copy `.env.example` to `.env` and replace the placeholder values. Never commit `.env`.

| Variable | Purpose | Default |
| --- | --- | --- |
| `POSTGRES_USER` | PostgreSQL container user | `opsex` |
| `POSTGRES_PASSWORD` | PostgreSQL container password (required in Compose) | none |
| `POSTGRES_DB` | PostgreSQL database name | `opsex` |
| `DATABASE_URL` | Backend database URL | local SQLite file |
| `DATABASE_POOL_SIZE` | SQLAlchemy pool size (PostgreSQL) | `5` |
| `DATABASE_MAX_OVERFLOW` | SQLAlchemy pool overflow (PostgreSQL) | `10` |
| `DATABASE_POOL_TIMEOUT_SECONDS` | Pool wait timeout | `30` |
| `DATABASE_POOL_RECYCLE_SECONDS` | Connection recycle time | `1800` |
| `AUTO_CREATE_SCHEMA` | Use `create_all()` for local SQLite only | `true` |
| `CHECKPOINT_DATABASE_URL` | Optional separate checkpoint URL | derived from `DATABASE_URL` |
| `CHECKPOINT_SQLITE_PATH` | SQLite checkpoint file path | `backend/opsexception_checkpoints.db` |
| `CHECKPOINT_POOL_MIN_SIZE` | psycopg checkpoint pool minimum | `1` |
| `CHECKPOINT_POOL_MAX_SIZE` | psycopg checkpoint pool maximum | `5` |
| `SESSION_SECRET_KEY` | JWT signing key, at least 32 chars in production | ephemeral in development |
| `ACCESS_TOKEN_TTL_MINUTES` | Access JWT lifetime | `15` |
| `REFRESH_TOKEN_TTL_DAYS` | Refresh token lifetime | `7` |
| `COOKIE_SECURE` | Force Secure cookies (production also forces it) | `false` |
| `ENVIRONMENT` | `development` or `production` | `development` |
| `BOOTSTRAP_ADMIN_EMAIL` | Optional first admin email | unset |
| `BOOTSTRAP_ADMIN_PASSWORD` | Optional first admin password (min 12 chars) | unset |
| `DEFAULT_TENANT_ID` | Tenant for bootstrap admin | `tenant_default` |
| `BACKEND_PORT` | Host port for backend in Compose | `8000` |
| `FRONTEND_PORT` | Host port for frontend in Compose | `3000` |
| `BACKEND_URL` | Backend URL used by Next.js build-time proxy | `http://127.0.0.1:8000` locally, `http://backend:8000` in Docker |

Database URLs can use `postgresql://` or `postgresql+asyncpg://`. The backend
normalizes them to the async `asyncpg` driver. Passwords with reserved URL
characters must be URL-encoded.

## PostgreSQL setup (local, without Docker)

1. Create a PostgreSQL database and user.
2. Set `DATABASE_URL`, for example:
   `postgresql+asyncpg://opsex:your-password@127.0.0.1:5432/opsex`
3. Install backend dependencies:
   `cd backend && .venv/Scripts/python.exe -m pip install -e ".[dev]"` (Windows) or
   `python -m pip install -e ".[dev]"`.
4. Apply migrations: `cd backend && alembic upgrade head`.
5. Optional bootstrap admin: set `BOOTSTRAP_ADMIN_EMAIL` and
   `BOOTSTRAP_ADMIN_PASSWORD`, or run
   `python -m app.auth.bootstrap --email admin@example.test --tenant-id tenant_default`.
6. Start the backend: `uvicorn app.main:app --host 127.0.0.1 --port 8000`.
7. Start the frontend with `BACKEND_URL=http://127.0.0.1:8000 npm run dev`.

Startup checks the database connection with `SELECT 1`. If PostgreSQL is not
reachable, startup stops with a clear error and no database credentials in the log.

## Docker setup

1. Copy the example environment file and edit secrets:
   `cp .env.example .env`
2. Start all services:
   `docker compose up --build`
3. Open `http://localhost:3000`.
4. Check health:
   - Frontend: `http://localhost:3000`
   - Backend: `http://localhost:8000/health/live` and `/health/ready`
   - PostgreSQL has no host port. It is reachable only on the Compose network.

Startup order:

1. PostgreSQL starts and becomes healthy (`pg_isready`).
2. Backend starts, runs `alembic upgrade head`, verifies the database, bootstraps
   the admin if configured, and opens checkpoints.
3. Backend becomes healthy (`/health/ready`).
4. Frontend starts and proxies `/v1/*` to `http://backend:8000`.

### Stop and restart without losing data

PostgreSQL stores data in the named Docker volume `postgres_data` (actual name is
`<compose-project>_postgres_data`).

- Stop services and keep data: `docker compose down`
- Start again with the same data: `docker compose up`
- Restart one service: `docker compose restart backend`
- Check data: `docker compose exec postgres psql -U opsex -d opsex -c "\dt"`

Do **not** run `docker compose down -v` unless you intend to delete the PostgreSQL
volume and all Docker database data.

Warnings:

- `ENVIRONMENT=development` in `.env.example` lets plain HTTP on localhost store
  cookies. Use `ENVIRONMENT=production` only behind HTTPS, because production forces
  Secure cookies.
- `BACKEND_URL` is read at Next.js build time. If you change the backend hostname,
  rebuild the frontend image with a new build argument.
- `BOOTSTRAP_ADMIN_PASSWORD` is read on every startup, but the bootstrap creates a
  user only when the `users` table is empty.

## Alembic migrations

Alembic uses `Base.metadata` from `app.shared.models` and the database URL from
`DATABASE_URL` (or `backend/.env`).

Commands from `backend/`:

- Upgrade: `alembic upgrade head`
- Downgrade one revision: `alembic downgrade -1`
- Downgrade all: `alembic downgrade base`
- Current revision: `alembic current`
- History: `alembic history`
- Check metadata drift: `alembic check`
- Create a new revision: `alembic revision --autogenerate -m "describe change"`

The initial migration `0001_initial` creates:

- Auth: `users`, `tenant_memberships`, `user_sessions`, `refresh_tokens`
- Business: `vendors`, `purchase_orders`, `invoices`, `approval_tasks`,
  `idempotency_keys`, `outbox_messages`, `audit_events`, `trace_spans`

All indexes, unique constraints, and foreign keys match the SQLAlchemy models.
`alembic check` returns no diff on an upgraded database.

`Base.metadata.create_all()` is used only for local SQLite development. The backend
never calls it for PostgreSQL; the Docker backend always runs Alembic before uvicorn.

## Database initialization

- PostgreSQL: initialize an empty database by running `alembic upgrade head`.
  Docker does this automatically on backend startup.
- SQLite development: `AUTO_CREATE_SCHEMA=true` lets startup create missing local
  tables for the SQLite file. Existing SQLite files and records are not deleted.
- LangGraph checkpoints: the official LangGraph saver creates its own tables
  (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`)
  at startup. These tables are independent of Alembic.

## Checkpoint architecture

- PostgreSQL (Docker and production): `langgraph-checkpoint-postgres`
  `AsyncPostgresSaver` with a bounded `psycopg_pool.AsyncConnectionPool`.
  Initialization opens the pool, runs `setup()`, and closes on shutdown.
- SQLite (local development and tests): `langgraph-checkpoint-sqlite` `SqliteSaver`
  on the file configured by `CHECKPOINT_SQLITE_PATH`.
- Thread IDs are `"{tenant_id}:{invoice_id}"`. Human-in-the-loop pauses store the
  interrupt state in checkpoint storage, so approvals survive backend restarts.
- Python 3.10 note: async `interrupt()` in LangGraph needs Python 3.11 or later.
  Local SQLite development uses the sync saver path. The Docker backend uses
  Python 3.12 with the async PostgreSQL saver path.

### Business transactions and checkpoints

Business data (invoices, approval tasks, audit events, trace spans) is committed in
SQLAlchemy transactions. LangGraph checkpoints are written by the checkpointer on a
separate connection, not in the same transaction.

Consequences:

- Evaluation writes the checkpoint first and commits the business approval task
  after. Resolving an approval resumes the checkpoint first and commits the business
  status after.
- A crash between these writes can leave a checkpoint and business rows out of step.
  Re-running evaluation for the same invoice reuses the graph thread and can produce
  a new approval task. Treat approval resolution as the durable step and check audit
  events and trace spans when recovering.
- Never point two running backends with different business databases at the same
  checkpoint thread. Keep `DATABASE_URL` and checkpoint storage paired.
- Do not copy checkpoint tables into a different environment by hand. Checkpoints
  include serializer metadata tied to the workflow state shape.

## SQLite development configuration

The default `DATABASE_URL` points to `backend/opsexception_dev.db`, and the default
checkpoint file is `backend/opsexception_checkpoints.db`. Existing files are kept.
No command in this project deletes or rewrites them.

Run tests with isolated databases only. The test suite uses in-memory or temporary
SQLite files and temporary checkpoints. It never opens the development databases for
writes.

For local SQLite development:

```
cd backend
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Existing SQLite data migration procedure

Creating PostgreSQL does not move SQLite data. Migration is an explicit, separate
step.

1. Stop writes to the application (stop the backend).
2. Back up the source SQLite files:
   `backend/opsexception_dev.db`, `backend/opsexception_checkpoints.db` (and
   `-wal`/`-shm` files if present).
3. Start a fresh PostgreSQL database and apply schema:
   `cd backend && DATABASE_URL=postgresql+asyncpg://... alembic upgrade head`
4. Validate first with a dry run:
   `python scripts/migrate_sqlite_to_postgres.py --source opsexception_dev.db --target postgresql://opsex:password@host:5432/opsex --dry-run`
5. Run the real copy:
   `python scripts/migrate_sqlite_to_postgres.py --source opsexception_dev.db --target postgresql://opsex:password@host:5432/opsex`
6. Verify:
   - The script prints source and target row counts and rolls back on any mismatch.
   - It refuses a target that already has rows in copied tables.
   - Check counts with `psql`: `SELECT count(*) FROM invoices;` and compare with the
     printed values.
   - Sign in and check invoices, approvals, and audit events.
7. The source SQLite file is opened read-only and stays unchanged.

What is copied: `users` and `tenant_memberships` if present in the source, plus
`vendors`, `purchase_orders`, `invoices`, `approval_tasks`, `idempotency_keys`,
`outbox_messages`, `audit_events`, and `trace_spans`.

What is not copied:

- `user_sessions` and `refresh_tokens` (users sign in again).
- LangGraph checkpoint tables. Pending approval tasks need their checkpoint data to
  resume. Resolve pending approvals before migration, or handle those invoices again
  in the new environment.
- Checkpoint files and database files themselves. Keep the originals as backups.

If the source database has no authentication tables, bootstrap an admin in the new
environment with `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` or
`python -m app.auth.bootstrap`.

## Testing

Run from `backend/`:

- Full suite: `.venv/Scripts/python.exe -m pytest -q`
- Lint: `.venv/Scripts/python.exe -m ruff check app tests`

The suite covers SQLite compatibility, database URL and pool configuration, Alembic
upgrade/downgrade/`alembic check`, schema completeness, constraints and indexes,
record persistence across reopen, checkpoint persistence across reopen, auth and
RBAC, tenant isolation, ingestion, idempotency, workflow evaluation, approval
resolution, and audit/trace events.

### PostgreSQL tests

PostgreSQL tests are skipped unless you provide an isolated test database:

```
TEST_POSTGRES_DATABASE_URL=postgresql+asyncpg://opsex:password@127.0.0.1:5432/opsex_test
```

The PostgreSQL migration test runs `alembic downgrade base`, which removes tables.
Never point `TEST_POSTGRES_DATABASE_URL` at a database with real data.
Async LangGraph checkpoint tests require Python 3.11 or later.

## Troubleshooting

- **Backend exits with "Database connection failed"**: check `DATABASE_URL` and that
  PostgreSQL is healthy (`docker compose ps`, `docker compose logs postgres`).
- **Backend container restarts after `alembic upgrade head`**: read
  `docker compose logs backend`. Check the password URL encoding and that the
  database user can create tables.
- **Login appears to work but session disappears on refresh**: production forces
  Secure cookies. Use HTTPS or set `ENVIRONMENT=development` for local HTTP.
- **Frontend gets 404 or 502 from `/v1/*`**: confirm backend health and rebuild the
  frontend after changing `BACKEND_URL` (it is baked into Next.js rewrites at build).
- **Port already in use**: change `BACKEND_PORT` or `FRONTEND_PORT` in `.env`.
- **Data disappears after `docker compose down`**: check you did not use `-v`.
  Inspect volumes with `docker volume ls`.
- **`alembic check` reports drift**: create a new migration instead of editing the
  initial migration after it was applied to a shared database.
- **Tests fail with "Called get_config outside of a runnable context"**: async
  LangGraph interrupts need Python 3.11+. Use the SQLite sync path locally or run
  inside the Python 3.12 Docker backend.
- **Docker build fails with "invalid file request ..." while loading the build
  context**: on Windows, Docker BuildKit can reject OneDrive cloud-placeholder files
  (reparse points). Pin or move the project to a local folder, or build with the
  classic builder: `DOCKER_BUILDKIT=0 docker compose up --build`.

## Known limitations

- Docker Compose runs migrations in the backend entrypoint. Multiple backend
  replicas starting at once could race on migrations; run migrations as a separate
  job before scaling out.
- PostgreSQL is not published to the host by default. Use `docker compose exec` or a
  temporary port mapping if you need direct access.
- The migration script does not copy sessions, refresh tokens, or LangGraph
  checkpoints.
- Checkpoint writes and business commits are not a single atomic transaction (see
  "Business transactions and checkpoints").
- No login rate limiting, account lockout, MFA, or password reset yet.
