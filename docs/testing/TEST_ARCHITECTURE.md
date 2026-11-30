# Test Architecture: WELL Labs Open Data Portal

Prepared November 25, 2026. Findings (F-nn, T-nn), ambiguous rules (AMB-nn), and abbreviations are defined in `TEST_AUDIT.md`; test IDs refer to `TEST_MATRIX.md`.

## 1. Principles

The architecture follows five rules.

1. **Test behaviour through the interfaces people and scripts use.** Most new backend tests send HTTP requests to the real FastAPI app with its real dependencies and middleware, replacing only infrastructure (Redis, S3, Typesense, email, Celery broker). Unit tests are kept for pure rules and algorithms, where they are cheaper and clearer.
2. **Use a real PostgreSQL wherever SQL decides the outcome.** Visibility clauses, search triggers, foreign-key cascades, and unique constraints cannot be checked against `FakeSession`, which answers queued results whatever the query (T-06). `FakeSession` remains suitable for the existing pure-logic tests.
3. **One source of truth for access rules in tests.** The expected visibility of every (viewer, dataset) pair is written once, from `docs/access_control.md`, and reused by dataset, download, preview, listing, and search tests. Cells that depend on an undecided rule are skipped with the AMB reference rather than given an invented answer.
4. **Nothing in a test run can reach production or real cloud resources.** Environment variables are forced to fake values before the app is imported, network access is blocked in the fast tiers, and database fixtures refuse any URL that is not a disposable test database.
5. **Known defects are recorded, not hidden.** A test that demonstrates a finding is marked `xfail(strict=True, reason="F-nn")`. The suite stays green, and the marker turns into a failure the day the code is fixed, prompting its removal.

## 2. Framework recommendations

| Layer | Tool | Status | Reason |
|---|---|---|---|
| Backend runner | pytest 8 | Present | Already used by 18 modules |
| Asynchronous tests | AnyIO pytest plugin (`@pytest.mark.anyio`) | Present through FastAPI's dependency on AnyIO | Avoids adding `pytest-asyncio`; existing tests that call `asyncio.run` keep working unchanged |
| HTTP client | `httpx.AsyncClient` with `ASGITransport` | `httpx` present | Runs requests in-process with dependency overrides; no server needed |
| S3 | `moto[s3]` (`mock_aws`) | Present | Intercepts boto3 calls even with the hard-coded regional endpoint |
| PostgreSQL and Redis containers | `testcontainers` (local) or GitHub Actions service containers (CI) | New | Disposable PostgreSQL 17 and Redis 7.4 matching `docker-compose.dev.yml` |
| Redis double | `fakeredis[lua]` | New | Replaces the hand-written `FakeRedis` for API tests; supports the Lua script used for atomic job appends |
| HTTP mocking | `respx` | New | Mocks Typesense and Google OAuth, both called through `httpx` |
| Property tests | Hypothesis | New | Visibility parity across four encodings of the access rules (SRCH-01, SRCH-02) |
| Time control | `time-machine` | New, optional | Token expiry, job TTL, clean-up windows |
| Coverage | `pytest-cov` (coverage.py) | New | Line and branch coverage with XML output |
| Network guard | `pytest-socket` | New | Blocks outbound connections in unit and API tiers |
| Static checks | `ruff` (rules F821, F841 to start) | New | Would have caught F-02 |
| Frontend runner | Jest through `react-scripts test` | Present | CRA 5 configuration already in use |
| Frontend rendering | React Testing Library 16, `@testing-library/user-event` | Present | Existing convention; `user-event` 13 can move to 14 later |
| Frontend API mocking | Existing `global.fetch` mocks in `src/testUtils.js`, extended with a route map | Present | Mock Service Worker version 2 needs extra polyfills under CRA 5's jsdom; not worth the friction now |
| End-to-end | Playwright Test (TypeScript) | New | Multi-browser, reliable file uploads, traces on failure |

Dependency handling: test packages go in the existing `dev` optional-dependency group of `src/api/pyproject.toml` and are locked in `uv.lock`. CI installs with `uv sync --frozen --extra dev --extra visualization` so that the lock file, not open version ranges, decides versions (T-02). Frontend test libraries stay where they are; moving them to `devDependencies` is optional housekeeping.

## 3. Backend test structure

```
src/api/tests/
  __init__.py                 # makes "tests" resolve to this package, not the one installed by fastapi-audit (T-01)
  conftest.py                 # environment isolation, network guard, AnyIO backend, safety checks (SEC-03)
  fakes.py                    # existing; kept for existing pure-logic tests
  factories.py                # organisation, user, dataset, file, owner builders (Section 5)
  support/
    personas.py               # the standard cast of viewers and datasets
    visibility_expectations.py# expected decision per (viewer, availability, approval) from docs/access_control.md
    queued_tasks.py           # capture of Celery send_task and apply_async calls
  test_*.py                   # existing 18 modules stay where they are
  unit/                       # pure functions: availability, security utilities, Typesense filter, route inventory
  api/                        # HTTP tests through ASGITransport; real PostgreSQL, fakeredis, moto
    conftest.py               # app, client, dependency overrides, login helper
  integration/                # real PostgreSQL, Redis, Typesense containers; migrations; cascades; triggers
    conftest.py               # container start-up and database guard (DB-06)
  tasks/                      # Celery task bodies with email, S3, and GDAL doubles
```

Markers registered in `pyproject.toml` under `[tool.pytest.ini_options]`, with `--strict-markers`: `api`, `integration`, `slow`. Unmarked tests are unit tests. The default local command runs unit and API tiers; integration runs when containers are available.

The existing modules are not moved. Moving them gains little and would make history harder to follow. New modules follow the folder layout above.

## 4. Environment isolation

`core/config.py` loads the repository-root `.env` at import time with `override=False` (T-03). Values already in the process environment therefore win, but any key that a test does not set is taken from a developer's `.env`, including real AWS, Typesense, and Google credentials. The root `conftest.py` must therefore, before any application import:

1. Set every key listed in `env.template` to an explicit test value (assignment, not `setdefault`). AWS keys become `testing`, `TYPESENSE_HOST` and Google credentials become empty, `DOMAIN` becomes `localhost`, and `S3_BUCKET` becomes `test-bucket`.
2. Abort the session if any AWS key in the environment differs from `testing`, or if `POSTGRES_URL` does not point at a local or container host with a database name ending in `_test` (SEC-03, DB-06).
3. Enable `pytest-socket` for unit and API tiers, allowing only Unix sockets and loopback addresses.

CI never has a `.env` file, so the same rules hold there by construction. No production hostname, bucket, or credential appears in any test file or fixture.

## 5. Shared fixtures and factories

### 5.1 Application and client (API tier)

The `app` fixture calls `create_app()` and installs dependency overrides:

| Dependency | Replacement |
|---|---|
| `get_session` | Session bound to the per-test transaction (Section 6) |
| `get_redis` | `fakeredis` instance, cleared per test |
| `get_upload_jobs_redis` | Separate `fakeredis` instance, cleared per test |
| `get_auth_service`, `get_user_db` | Built from the two overrides above |
| Celery `send_task`, task `apply_async` and `delay` | Recorder that appends (task name, arguments, queue) to a list the test can inspect |

The `client` fixture wraps the app in `httpx.AsyncClient(transport=ASGITransport(app), base_url="http://localhost")`. Paths are used without the `/api` prefix, as FastAPI sees them behind nginx. `ASGITransport` does not run start-up events, so Typesense collection creation is skipped (Typesense is disabled by default) and the audit tables are created once per session in the test database by the database fixture, with `AUDIT_CONTROL_DB_URL` set to that database.

A `login_as(user)` helper writes a session token for the user into the fake Redis and sets the cookie on the client. It is fast and is used by most tests; AUTH-01 to AUTH-07 cover the real sign-in route. An `api_key_for(user)` helper returns headers with `X-API-Key`.

`services/upload.py` caches its boto3 client in a module-level variable. An autouse fixture resets that cache and starts `mock_aws` with a bucket named `test-bucket` in `ap-south-1`, so no test can reuse a client created outside the mock.

### 5.2 Factories

Plain functions in `tests/factories.py`, each taking the session and keyword overrides and returning the flushed model. Plain functions are chosen over `factory_boy` or `polyfactory` because both fit asynchronous SQLAlchemy sessions awkwardly.

| Factory | Defaults |
|---|---|
| `make_org` | Unique name, `private=False`, both sign-in methods allowed |
| `make_user` | Unique email, role 0, `verified=True`, `is_active=True`, profile complete, unique API key, contribution row |
| `make_dataset` | Creator's organisation, availability 0, `approved=True` |
| `make_owner` | Adds a `dataset_owners` row |
| `make_file` | Key `{creator_id}/file-{n}.csv`, and when requested an object put into the moto bucket |

### 5.3 Personas

`support/personas.py` builds one standard cast per test that needs it, so access-control tests share vocabulary:

| Persona | Definition |
|---|---|
| `anonymous` | No cookie, no key |
| `pending_a` | Member of organisation A, `verified=False` |
| `member_a`, `admin_a`, `reviewer_a` | Roles 0, 1, 2 in organisation A, verified |
| `owner_a` | Member of A added as owner of every A dataset |
| `creator_a` | Member of A who created every A dataset |
| `member_b`, `admin_b` | Roles 0 and 1 in organisation B |
| `superuser` | `is_superuser=True` |

Organisation A is private, so all five availability levels are meaningful. Each level has one approved and one pending dataset. `support/visibility_expectations.py` holds the expected decision for each persona, level, and approval state as a table transcribed from `docs/access_control.md`; cells governed by AMB-01, AMB-02, or AMB-04 carry a skip reason instead of a value. DS-09, DL-01, VIS-03, DS-13, and the parity tests SRCH-01 and SRCH-02 all iterate over this one table.

## 6. Isolated test database strategy

| Tier | Database | Lifetime | Isolation per test |
|---|---|---|---|
| Unit | None | | |
| API | PostgreSQL 17 container, database `portal_test` | One container per session; schema from `alembic upgrade head` once | Outer transaction with `join_transaction_mode="create_savepoint"`, rolled back after the test; service `commit()` calls release savepoints only |
| Integration | Same container image, separate database `portal_integration_test` | One per session | Tables truncated after each test, because concurrency and trigger tests need real commits across connections |

Building the schema through Alembic instead of `metadata.create_all` means every API run also checks that the migration chain applies (DB-01) and that the `pg_trgm` extension and search triggers exist.

Locally, `testcontainers` starts the containers. In CI, GitHub Actions service containers provide them and the URL arrives through `TEST_DATABASE_URL`. Both paths go through the same guard: loopback or container host only, database name ending in `_test`, and no match with any URL the developer's `.env` contains (the guard checks the environment, which the root `conftest.py` has already overwritten, and never reads `.env` itself).

The production database is never involved. The development database from `docker-compose.dev.yml` is not used either, because tests truncate tables.

## 7. Mocking strategy for S3 and external services

| Service | Unit and API tiers | Integration tier | End-to-end |
|---|---|---|---|
| S3 through boto3 | `moto` `mock_aws`, bucket `test-bucket` | `moto` | Needs a decision (below) |
| DuckDB reading S3 through `httpfs` | Not intercepted by `moto`. Test the SQL builders and run DuckDB against local fixture files by overriding the source path | Same | Covered once the S3 decision is made |
| Redis sessions and caches | `fakeredis` | Redis 7.4 container | Redis container |
| Redis upload jobs (Lua) | `fakeredis[lua]` | Redis container (UP-12) | Redis container |
| Celery | Recorder of queued tasks; task bodies called directly in `tests/tasks/` | Optional worker started with `celery.contrib.testing.worker.start_worker` against the Redis container | Workers running in the stack |
| Brevo email | `TransactionalEmailsApi.send_transac_email` patched; payload asserted | Same | Email worker not started; links read from the queued Celery message (E2E-06) |
| Typesense | Disabled (`TYPESENSE_HOST` empty), or `respx` routes that record `filter_by` (SRCH-05, SRCH-09) | Typesense container pinned to the version in `docker-compose.dev.yml` (SRCH-03, SRCH-07) | Container |
| Google OAuth | `respx` routes for the token and user-information endpoints | Same | Not tested (E2E-07) |
| GDAL command-line tools, `rio-cogeo` | Existing `monkeypatch` stubs | Optional job in the conversion-worker image with the raster fixtures in `tests/fixtures/rasters/` | Conversion worker in the stack |
| TiTiler | Not called by the backend; URL only | | Container |

**S3 for end-to-end tests.** The browser uploads directly to presigned S3 URLs, and the backend's S3 endpoint is hard-coded to AWS. Two options exist, and the choice belongs to the team:

| Option | What it needs | Trade-off |
|---|---|---|
| A (recommended) | A small production change: an optional `S3_ENDPOINT_URL` setting, unset in production, used by `UploadService` and DuckDB. The stack then runs MinIO. | No cloud resources or credentials in tests; needs approval as a code change |
| B | A dedicated sandbox bucket in a separate AWS account or with an IAM user limited to that bucket, a one-day lifecycle rule, and credentials stored only as a GitHub environment secret for the end-to-end job | No code change; real cloud cost and a credential to manage |

Unit and API tests use `moto` under either option, as the brief requires.

## 8. Frontend test structure

Tests stay co-located in `__tests__` folders beside the code, as today. `src/testUtils.js` gains three helpers:

| Helper | Purpose |
|---|---|
| `renderWithProviders(ui, { user, route })` | Wraps the component in `AuthContext` and a `MemoryRouter` at the given route |
| `mockFetchRoutes(map)` | Maps method and path patterns to responses, and records calls for assertions; replaces ad hoc `mockImplementation` chains |
| `privileges(overrides)` | Builds the `privileges` object returned by `/dataset_info` for FE-02 |

Component tests assert what a person sees and can do (roles, labels, enabled state), not implementation details. Fixture data reuses `makeDataset` and the same persona names as the backend so that a failing case can be traced across layers.

## 9. End-to-end test structure

```
e2e/
  package.json                # Playwright only; separate from src/web
  playwright.config.ts        # base URL from E2E_BASE_URL, default http://localhost:3000; refuses non-local hosts
  docker-compose.test.yml     # test stack: database, Redis, Typesense, backend, workers, frontend (and MinIO under option A)
  fixtures/
    seed.ts                   # creates personas and organisations through the API or a seed script against the test database
    files/                    # small CSV, GeoTIFF, PDF, and a generated 70 MiB file for the multipart path
  tests/
    onboarding.spec.ts
    publish.spec.ts
    access-control.spec.ts
    preview.spec.ts
    delete.spec.ts
    password-reset.spec.ts
```

The stack is built from the same Dockerfiles as release images, with a test-only compose file, so production configuration files are not touched. Every run starts from an empty database and bucket. Playwright keeps traces and screenshots for failed tests as CI artefacts.

## 10. Continuous integration

A new workflow, `.github/workflows/tests.yml`, runs on pull requests, on pushes to `master` and the development branch, and as a reusable workflow (`workflow_call`).

| Job | Runs | Needs | Time budget |
|---|---|---|---|
| `lint` | `ruff check` with rules F821 and F841 on `src/api` (excluding migrations and virtual environments) | Python | Under 1 minute |
| `backend` | `uv sync --frozen --extra dev --extra visualization`, then `pytest -m "not integration"` with coverage | PostgreSQL 17 service container | Under 5 minutes |
| `backend-integration` | `pytest -m integration` | PostgreSQL 17, Redis 7.4, Typesense service containers | Under 10 minutes |
| `frontend` | `npm ci`, then `CI=true npm test -- --watchAll=false --coverage` | Node | Under 5 minutes |
| `e2e` | Playwright against the test stack | Docker; option A or B from Section 7 | Nightly and on demand at first |

Two changes connect this to releases. The release workflow (`ghcr-release.yml`) should call `tests.yml` and make the image builds depend on it, so that no image is published from a commit with failing tests (T-04). Branch protection on `master` should require the `lint`, `backend`, and `frontend` jobs.

The workflow needs no secrets apart from the automatic `GITHUB_TOKEN`, except the end-to-end job under option B, whose credential is limited to the sandbox bucket and stored as an environment secret. No job reads a `.env` file, and none references the production site or database.

## 11. Coverage reporting

Backend: `pytest-cov` with branch coverage, measured on `routers`, `services`, `core`, `middleware`, `utils`, and `tasks`, reported to the terminal (missing lines) and to `coverage.xml`. Frontend: Jest `--coverage`, with `collectCoverageFrom` excluding `index.js`, `reportWebVitals.js`, and the build folder. Both reports are uploaded as workflow artefacts; a hosted service is optional.

Thresholds start at the measured baseline (backend 31 per cent of lines, frontend 37 per cent) and rise at the end of each phase in `TEST_IMPLEMENTATION_PLAN.md`, so coverage can only go up. Module targets matter more than the overall figure:

| Module | Target |
|---|---|
| `core/availability.py` | 100 per cent of branches |
| The three authentication dependencies (Section 4 of `TEST_AUDIT.md`) | 100 per cent of branches |
| Permission functions in `services/user.py`, `services/dataset.py`, `services/organization.py` | 90 per cent of lines |
| `routers/user.py`, `routers/organization.py`, `routers/dataset.py` | 85 per cent of lines |
| `services/typesense_index.py` (`typesense_filter_by`, `typesense_search`) | 90 per cent of branches |
| `DatasetInfo.jsx`, `Approvals.jsx` | 70 per cent of lines |

Coverage shows what has not been exercised; it does not show that assertions are meaningful. Once access control reaches its targets, mutation testing of `core/availability.py` (for example with `mutmut`) is a cheap check that the parity tests would notice a changed rule.
