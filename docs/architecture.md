# Phase 1 Architecture

## Goal

Establish a production-minded foundation that later GitHub and AI-maintenance phases can extend without replacing core infrastructure. Phase 1 deliberately stops at application scaffolding, persistence, health checks, logging, and tests.

## Layering

```text
app/main.py                 Application factory, lifespan, middleware, error handling
app/api/v1/router.py        HTTP endpoints and response contracts
app/schemas/health.py       Pydantic response models
app/services/               Reserved for domain services in later phases
app/models/user.py          SQLAlchemy model
app/db/session.py           Engine, session factory, get_db, init_db
app/db/base.py              Declarative Base
app/core/config.py          Pydantic Settings
app/core/logging.py         Logging configuration
```

Dependencies point inward: API modules use schemas, the database dependency, and settings; models depend only on `Base`; database modules do not import API modules. This keeps the graph acyclic.

## Application lifecycle

`create_app()` builds the FastAPI instance and is used by the module-level `app` object. Keeping a factory makes the lifespan database initializer optional for tests: tests call `create_app(initialize_database=False)` and override `get_db` with a temporary engine.

Application startup logs the environment and creates metadata tables. Initialization failures are logged and re-raised, preventing a half-started application. Shutdown disposes the engine. `init_db()` is intentionally small and isolated so Alembic can replace metadata creation later.

## Database

- One module-level engine and one `sessionmaker` are created from validated settings.
- `get_db()` yields a session and closes it in `finally`.
- SQLite uses `check_same_thread=False` because FastAPI may execute sync dependencies in a thread pool.
- A SQLAlchemy `connect` event runs `PRAGMA foreign_keys=ON` for every SQLite connection.
- Relative SQLite file paths are resolved against `backend/` using `pathlib`, avoiding working-directory surprises.
- The `User` model uses SQLAlchemy 2.x typed mappings. `id` is a UUID string, `email` is unique and indexed, and `created_at` is set by Python in UTC.
- SQLite is synchronous by design for Phase 1. Introducing an async database driver would add complexity without current benefit.

## Configuration and security

- Pydantic Settings loads `backend/.env`, with environment variables taking precedence.
- `.env` files, SQLite databases, virtual environments, caches, and coverage output are ignored by Git.
- `GROQ_API_KEY` is a `SecretStr`; there is no AI call in this phase.
- Production mode fails fast unless `DEBUG=false` and a Groq key is present.
- API errors expose generic messages, never tracebacks, SQL, credentials, or connection details.
- Request logs include method, path, status, latency, and request ID, but not request bodies or query strings.
- Client-supplied request IDs are accepted only if short and limited to safe characters.

## Testing strategy

The test suite uses a temporary file-backed SQLite database per test rather than the development database. Fixtures create the schema with the same engine factory used by the application, then override FastAPI's `get_db` dependency. This exercises real SQLAlchemy behavior, including uniqueness constraints and foreign-key pragmas, without mocks.

The test client enters the lifespan context so startup/shutdown behavior is exercised, while automatic development-schema creation is disabled.

## Deliberate exclusions

Phase 1 does not include authentication, migrations, background workers, GitHub clients, AI integration, async database sessions, or deployment orchestration. Those concerns should be added only with their respective product phases.
