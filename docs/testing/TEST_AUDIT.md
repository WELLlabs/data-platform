# Test Audit: WELL Labs Open Data Portal

Prepared November 25, 2026, against `master` at commit `7c53f07` (release 0.8.13) with the uncommitted audit-logging work present in the working copy (`middleware/audit.py`, `tests/test_audit_actor.py`, and edits to `main.py`, `core/config.py`, `pyproject.toml`, and `uv.lock`). No production code, configuration, or database was changed during the audit. The existing test suites were run in a scratch environment outside the repository, with fake credentials and no network access to any database or bucket.

Companion documents: `TEST_MATRIX.md` (test cases), `TEST_ARCHITECTURE.md` (frameworks and structure), and `TEST_IMPLEMENTATION_PLAN.md` (order of work).

## 1. Summary

The portal has a working but narrow test base. Backend tests (152 cases) concentrate on raster handling, Cloud Optimised GeoTIFF (COG) detection, spreadsheet header detection, and multipart upload. Frontend tests (74 cases) cover sign-in, sign-up, dashboard, dataset listing, and the S3 upload client. Nothing tests the HTTP layer of the API: every router module except `upload.py` showed 0 per cent line coverage, and the permission services (`services/user.py`, `services/organization.py`, `services/dataset.py`) sat between 8 and 13 per cent.

The audit found two problems that need attention before any new tests are written.

| Ref | Severity | Finding |
|---|---|---|
| F-01 | Critical (security) | `DELETE /organizations/{org_id}` has no authentication or authorisation dependency. Any anonymous caller can delete an organisation that has no datasets. Organisation IDs are listed publicly by `GET /organizations/list_organizations`. |
| F-02 | Critical (functional) | `VisualizationService.access_file` on `master` references names that no longer exist (`native_key`, `sound_cog`, `self._serve`, `self._running_conversion`). Every file preview request raises `NameError` or `AttributeError` and returns HTTP 500. The existing tests in `tests/test_cog_skip.py` already fail (12 of 13) because of this. Static analysis (`ruff` rule F821) also flags it. |

Two further high-severity access-control gaps (F-18 and F-19 in Section 8) let a user who is not yet approved by any organisation read and edit pending datasets: sign-up accepts a role chosen by the caller, and changing organisation keeps the old role.

All four need a production fix, which is outside the scope of this audit. They are recorded here so that the fixes can be planned and so that the corresponding tests (ORG-07, VIS-01, AUTH-37, and USR-17 in the matrix) act as regression guards.

The highest-risk area, and the recommended first module to test, is **access control**: authentication dependencies, organisation and user administration, and dataset visibility across the five availability levels. Section 7 explains the ranking.

## 2. Repository structure

| Path | Purpose |
|---|---|
| `src/api/` | FastAPI backend (Python 3.13, SQLAlchemy 2 async, Alembic, Celery, boto3, DuckDB, GDAL tooling) |
| `src/api/routers/` | Nine routers: `auth`, `dataset`, `organization`, `search`, `stats`, `tag`, `upload`, `user`, `visualization` |
| `src/api/services/` | Business logic, one service per domain plus raster, conversion, COG, Typesense, and orphan-cleanup helpers |
| `src/api/models/` | 13 SQLAlchemy models (Section 5) |
| `src/api/migrations/versions/` | 12 Alembic revisions in a single linear chain from `b5c5fa9ab19a` to `20261119_file_uploaded_by` |
| `src/api/tasks/` | Celery tasks: `email.*` (seven email tasks), `cpu.*` (conversion and two scheduled clean-ups) |
| `src/api/middleware/` | Security headers, request logging, and (uncommitted) `fastapi-audit` actor resolution |
| `src/api/tests/` | 18 pytest modules, a placeholder `conftest.py`, and `fakes.py` (FakeRedis, FakeSession) |
| `src/web/` | React 19 single-page application on Create React App (CRA) 5, Bootstrap, Leaflet, MapLibre, D3 |
| `src/web/src/pages/__tests__/` and siblings | 14 Jest and React Testing Library suites |
| `docker-compose.dev.yml` | Nine services: `migrate`, `backend`, `frontend`, `db` (PostgreSQL 17), `redis` (7.4), `typesense` (31.0 release candidate), `email-worker`, `conversion-worker`, `titiler` |
| `.github/workflows/ghcr-release.yml` | Builds and publishes images on a GitHub release. It runs no tests. |
| `docs/` | Feature documentation (access control, authentication, upload job, edit dataset, raster preview, search, setup) |

## 3. Backend API inventory

The API is mounted with `root_path="/api"`; nginx strips the `/api` prefix, so the paths below are as FastAPI sees them. "Session" means the `auth_cookie` session resolved from Redis. "Optional" means the route works anonymously and widens access for a signed-in user or a valid `X-API-Key` header.

### 3.1 Authentication (`routers/auth.py`, prefix `/auth`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/auth/signin` | None | Form `email`, `password`; issues a random session token stored in Redis |
| POST | `/auth/signup` | None | Creates user, API key, contribution row; first user on the instance becomes superuser; first user of an organisation without a creator becomes admin (role 1) and verified |
| GET | `/auth/me` | Session | Current user |
| GET | `/auth/login-options` | None | Which sign-in methods are enabled |
| GET | `/auth/apikey` | Session | Reveals the caller's API key |
| GET | `/auth/google` | None | Starts OAuth; state stored in Redis for 600 seconds |
| GET | `/auth/google/callback` | None | Validates state, creates or signs in the Google user |
| GET, PUT | `/auth/complete-profile` | Session | Organisation selection for Google users |
| POST | `/auth/signout` | Session cookie | Destroys the Redis token |
| POST | `/auth/reset-password/validate` | None | Validates a reset token (audience `fastapi-users:reset`) |
| POST | `/auth/send-verify-email` | None | Queues a verification email; response does not reveal whether the email exists |
| POST | `/auth/changepassword` | Session | Requires current password; destroys the session token |
| POST | `/auth/forgot-password`, `/auth/reset-password` | None | Included from `fastapi-users` |
| POST | `/auth/request-verify-token`, `/auth/verify` | None | Included from `fastapi-users` |

### 3.2 Organisations (`routers/organization.py`, prefix `/organizations`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/organizations/` | Session, superuser only | Hidden from OpenAPI schema |
| GET | `/organizations/list_organizations` | None | Cached in Redis |
| GET | `/organizations/{org_id}` | Optional | Returns members including email addresses, to anonymous callers too |
| POST | `/organizations/{org_id}/members` | Session | Checks in `OrganizationService.add_member` |
| PUT | `/organizations/{org_id}` | Session, superuser or admin of that organisation | |
| GET | `/organizations/` | None | Search with filters |
| DELETE | `/organizations/{org_id}` | **None** | See F-01 |
| GET | `/organizations/validate/{org_id}` | None | |

### 3.3 Users and approvals (`routers/user.py`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/profile` | Optional | Returns email and role of any user to anonymous callers |
| PUT | `/edit_profile` | Session | |
| GET | `/pending_approvals` | Session, verified, role 1 or 2 | Role 1 gets users and datasets; role 2 gets datasets only |
| PUT | `/approve_user/{user_id}` and `/approve_user/{user_id}/{role}` | Session, verified, role 1, same organisation | |
| DELETE | `/reject_user/{user_id}` | Session, verified, role 1, same organisation, target pending | Cascades the user's datasets |
| PUT | `/change_user_role/{user_id}/{role}` | Session, verified, role 1, same organisation | Last-admin rule applies to self-change only |
| DELETE | `/delete_user/{user_id}` | Session, verified, role 1, same organisation | Cascades the user's datasets |
| PUT | `/approve_dataset/{dataset_id}` | Session, verified, role 1 or 2, same organisation | Reindexes Typesense |
| DELETE | `/reject_dataset/{dataset_id}` | Session, verified, role 1 or 2 or superuser, same organisation, dataset still pending | Deletes the dataset row and search documents; S3 objects remain |

### 3.4 Datasets (`routers/dataset.py`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/create_dataset` | Session | Stages a dataset in the Redis upload job; no database row yet |
| PUT | `/edit_dataset` | Session | Creator or owner; same-organisation approver while pending |
| POST, DELETE | `/dataset_owners` | Session | Owners, organisation admins, superusers |
| GET | `/dataset_info` | Optional | Pending-approval gate, then availability rules; cached in Redis for 300 seconds |
| GET | `/user_datasets`, `/user_dataset_counts` | Optional | Scoped by viewer |
| GET | `/datasets` | Optional | Approved datasets the viewer may see |
| DELETE | `/delete_dataset` | Session or API key | Creator, owner, organisation admin, superuser |

### 3.5 Upload, download, and files (`routers/upload.py`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/create_upload_job` | Session, verified | Creates `job:{id}` in the upload-jobs Redis |
| POST | `/complete_upload_job` | Session, job creator | Verifies S3, inserts `datasets` and `files`, sends emails |
| GET | `/job_status/{job_id}` | Session, job creator | |
| GET | `/upload_url` | Session, job creator | Single presigned PUT, or multipart above 64 MiB |
| POST | `/check_files` | Session | At most 200 names per call |
| POST | `/upload_part_urls`, `/abort_multipart`, `/complete_multipart` | Session, job creator | At most 100 part URLs per request |
| GET | `/download_url` | Optional (session or API key) | Availability rules; no approval check |
| GET | `/download_dataset` | Optional | Streams a ZIP; nginx routes this path directly |
| POST | `/add_file` | Session | Stages a file event in the job |
| DELETE | `/delete_file` | Session or API key | Deletes from S3, then from the database |
| PUT | `/edit_file` | Session | |

### 3.6 Visualisation, search, tags, statistics, and health

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/access_file`, `/access_file/status`, `/access_file/schema` | Optional | Preview entry points; see F-02 |
| GET | `/access_file/table` | Optional | Paged rows through DuckDB, limit 1 to 500 |
| POST | `/access_file/chart` | Optional | Aggregation through DuckDB with quoted identifiers |
| GET | `/search` | Optional | Typesense when configured, PostgreSQL full-text search (FTS) otherwise |
| GET | `/tags/suggest`, `/tags`, `/topics` | Optional | |
| GET | `/homepage_stats` | None | Cached |
| GET | `/health`, `/branding`, `/api/branding` | None | |

In total the API exposes 70 route handlers.

## 4. Authentication and role-based permissions

Identity comes from two sources. Browsers use an HTTP-only `auth_cookie` whose value (`session:<random token>`) maps to a user ID in Redis, with a one-day sliding lifetime (`extend_session` is called on upload requests). Scripts send `X-API-Key`, a 32-character random key stored in plain text in `users.apikey`. Google sign-in uses OAuth with a Redis-stored state value.

Roles are integers on `users.role`: 0 (Member), 1 (Organisation admin), 2 (Reviewer). Two further flags matter: `users.verified` (organisation approval) and `users.is_superuser` (instance-wide). Dataset-level rights come from `datasets.creator` and the `dataset_owners` table.

The resolution logic is spread across at least four places, which makes it a priority for tests:

| Function | Location | Checks |
|---|---|---|
| `get_current_active_user` | `routers/upload.py` | Cookie, Redis token, user exists, `is_active`, profile complete |
| `get_current_active_user_optional` | `routers/dataset.py` | Cookie, Redis token, `is_active`; does not check profile completeness |
| `get_current_user_optional_for_download` | `routers/upload.py` | Cookie path checks `is_active`; API key path does not |
| `optional_api_key` | `utils/security.py` | Header only, never a query parameter |
| `viewer_can_see_dataset`, `approved_dataset_visibility_clause`, `search_visibility_sql` | `core/availability.py` | Three separate encodings of the same availability rules |
| `typesense_filter_by` | `services/typesense_index.py` | A fourth encoding, for Typesense |

Availability levels, as documented in `docs/access_control.md`: 0 Public, 1 Private (creator and superuser), 2 Organisation, 3 Admins (organisation admins, owners, creator, superuser), 4 Owners. Levels 1 to 4 apply only when the organisation is private; otherwise the API forces level 0. Members not yet approved by their organisation are treated as anonymous visitors.

## 5. Database models, relationships, and constraints

| Table | Key constraints | Foreign keys and delete behaviour |
|---|---|---|
| `users` | `apikey` unique; `email` unique (from `fastapi-users`) | `organization` → `organizations.id` SET NULL; `approved_by` → `users.id` SET NULL |
| `organizations` | `name` unique, 100 characters | `creator` |
| `datasets` | `availability` not null | `creator` → `users.id` **CASCADE**; `organization` → `organizations.id` **RESTRICT**; `approved_by` → `users.id` SET NULL |
| `dataset_owners` | Composite primary key (`dataset_id`, `user_id`) | Both CASCADE; `added_by` SET NULL |
| `files` | `file_key` unique | `dataset_id` CASCADE; `uploaded_by` SET NULL |
| `converted_files` | | `native_file_id` → `files` CASCADE |
| `file_access_log` | | `cloud_file_id`, `native_file_id` CASCADE; `user_id` SET NULL |
| `file_download_counts`, `file_download_logs` | | CASCADE to `files`, `datasets`, `users` |
| `tags` | `tag_name` unique | |
| `tag_dataset` | Composite primary key | Both CASCADE |
| `user_contributions` | `user_id` unique | `user_id` CASCADE; `organization_id` CASCADE (initial schema) |
| `global_search_index` | Unique (`dataset_id`, `file_id`) | Maintained by PostgreSQL triggers defined in migration `20260925_search_index`, which also needs the `pg_trgm` extension |
| `orphaned_s3_objects` | Primary key `file_id`, indexed `job_id` | |

Two behaviours depend on PostgreSQL and cannot be exercised with the existing `FakeSession`: the search-index triggers and the foreign-key delete rules. `ruff` reports the forward references inside model relationships (`"File"`, `"Tag"`, `"Dataset"`) as F821; these are false positives because they are string annotations.

## 6. Storage, background jobs, and external services

| Integration | Where | Notes for testing |
|---|---|---|
| Amazon S3 (Simple Storage Service) | `services/upload.py`, `upload_completion.py`, `orphan_cleanup.py`, `cog_check.py`, `zip_stream.py`, `tasks/cpu.py` | The client endpoint is hard-coded to `https://s3.{region}.amazonaws.com`. `moto` intercepts this in-process, but an S3-compatible local server (MinIO, LocalStack) cannot be used without a configurable endpoint. |
| DuckDB over S3 (`httpfs`) | `services/visualization.py` | DuckDB uses its own HTTP client, so `moto` cannot intercept it. |
| Redis (three roles) | Sessions and caches (`REDIS_URL`), upload jobs (`UPLOAD_JOBS_BACKEND`, with a Lua script for atomic appends), Celery broker | `FakeRedis` in `tests/fakes.py` has no Lua support. |
| Celery | Queues `default`, `email`, `cpu`, `dead_letter`; beat runs `cpu.purge_expired_converted_files` and `cpu.cleanup_orphaned_uploads` hourly | Email tasks retry and then route to `dead_letter`. |
| Brevo email API | `tasks/email.py` | Seven templates |
| Typesense | `services/typesense_index.py`, through `httpx` | Collection created at application start-up |
| Google OAuth | `routers/auth.py` | |
| TiTiler | Referenced by URL in preview payloads | |
| GDAL command-line tools and `rio-cogeo` | `tasks/cpu.py`, `services/conversion.py`, `services/raster_*` | Existing tests stub most calls |
| `fastapi-audit` (uncommitted) | `middleware/audit.py` | Creates its tables at start-up and writes a row per request to `AUDIT_CONTROL_DB_URL` or `POSTGRES_URL` |

## 7. Existing tests and conventions

### 7.1 Backend

The suite uses plain pytest. Asynchronous code is driven with `asyncio.run` inside synchronous tests; there is no `pytest-asyncio` or AnyIO plugin. S3 tests use `moto`'s `mock_aws`. Database and Redis are replaced by `FakeSession` and `FakeRedis`, which answer queued results rather than executing SQL. Test names describe behaviour in plain sentences (for example `test_a_failed_upload_does_not_block_the_files_that_worked`), which is a good convention to keep.

| Module | Cases | Area |
|---|---|---|
| `test_cog_check.py`, `test_cog_check_rio.py`, `test_cog_skip.py` | 32 | COG detection and preview reuse |
| `test_raster_georef.py`, `test_raster_inspect.py`, `test_raster_worker.py` | 30 | Raster georeferencing and the conversion worker |
| `test_conversion_guards.py`, `test_conversion_plan.py` | 13 | Conversion planning and identifier quoting |
| `test_spreadsheet_header.py` | 13 | Spreadsheet header detection |
| `test_upload_multipart.py`, `test_upload_completion.py` | 18 | Multipart upload and job completion |
| `test_orphan_cleanup.py` | 4 | Orphaned upload clean-up |
| `test_review_permissions.py` | 5 | Pure metadata-edit rule |
| `test_domains.py`, `test_filenames.py`, `test_temporal.py` | 15 | Email domains, filenames, dates |
| `test_dataset_download.py` | 2 | Single file versus ZIP |
| `test_audit_actor.py` (uncommitted) | 6 | Audit actor mapping |

Result of a run on November 25, 2026: 152 collected, 140 passed, 12 failed (all in `test_cog_skip.py`, caused by F-02). Line coverage of production code was 31 per cent (7,602 statements, 5,252 not executed).

| Area | Line coverage |
|---|---|
| All routers except `upload.py` | 0 per cent |
| `routers/upload.py` | 30 per cent |
| `services/user.py` | 8 per cent |
| `services/organization.py` | 12 per cent |
| `services/dataset.py` | 13 per cent |
| `services/typesense_index.py` | 15 per cent |
| `services/search.py`, `services/stats.py`, `services/tag.py` | 0 per cent |
| `services/auth.py` | 22 per cent |
| `core/availability.py` | 29 per cent |
| `tasks/email.py` | 20 per cent |
| `services/cog_check.py`, `raster_georef.py`, `raster_inspect.py`, `zip_stream.py` | 90 to 98 per cent |

### 7.2 Frontend

Jest and React Testing Library run through `react-scripts test`. Tests mock `global.fetch` with helpers in `src/testUtils.js` (`jsonResponse`, `makeDataset`, `makeDatasets`). There is no `devDependencies` block; testing libraries sit in `dependencies`.

Result of a run on November 25, 2026: 14 suites, 74 tests, 70 passed, 4 failed (all in `datasets.test.js`: the tests look for a "Next" button that the current pagination no longer renders). Line coverage was 37.7 per cent. The pages with the most logic had almost none: `DatasetInfo.jsx` 0.4 per cent (677 measured lines), `Approvals.jsx` 0.5 per cent, `Search.jsx`, `CompleteProfile.jsx`, `TableChartViewer.jsx`, and `VectorMapViewer.jsx` 0 per cent, `FilePreview.jsx` 7.6 per cent, and the password and email-verification pages under 3 per cent.

### 7.3 Test infrastructure problems found

| Ref | Problem | Effect |
|---|---|---|
| T-01 | The uncommitted dependency `fastapi-audit` installs a top-level Python package named `tests`. `src/api/tests/` has no `__init__.py`, so `from tests.fakes import ...` resolves to the wrong package. | Five test modules fail to import under pytest's default import mode. They import with `--import-mode=importlib`. |
| T-02 | `pyproject.toml` declares `brevo-python>=1.2.0` without an upper bound. Version 5 renamed its module. | Installing from `pyproject.toml` instead of `uv.lock` breaks every module that imports `tasks.email`. Only `uv sync --frozen` works. |
| T-03 | `core/config.py` loads the repository-root `.env` at import time. `tests/conftest.py` uses `os.environ.setdefault` and does not set AWS keys. | A developer's real AWS credentials, Typesense key, and Google secret enter the test process. A test that forgets `mock_aws` would reach real S3. |
| T-04 | No continuous integration (CI) test job. The release workflow builds images without running tests. | F-02 shipped with failing tests already in the repository. |
| T-05 | No HTTP-level tests (`httpx` `AsyncClient` or `TestClient`) and no real database tests. | Route wiring, dependency injection, and SQL are untested. |
| T-06 | `FakeSession` returns queued results regardless of the query. | Tests built on it pass even when the SQL is wrong, so it suits pure logic only. |

## 8. Other findings from code review

Findings are stated as observed in code. Where the intended behaviour is unclear, the item also appears in Section 9 and the matrix leaves the expected result open.

| Ref | Severity | Finding | Location |
|---|---|---|---|
| F-18 | High | `POST /auth/signup` accepts `role` from the request body (`UserCreate.role`, validated only as `>= 0`) and stores it. The web form sends 0, but a direct API call can register with role 1, 2, or any larger number. `check_if_high_role_by_id` treats any role above 0 as high and does not check `verified`, so before any approval such a user passes the "organisation admin" path of the `/dataset_info` pending gate and `can_edit_metadata`, which lets them read and edit the metadata of every pending dataset in the organisation they named. Routes that check `verified` (approve, reject, pending approvals) still refuse them. | `schemas/user.py`, `services/auth.py` line 242, `services/user.py` line 385, `services/dataset.py` line 506 |
| F-19 | High | `edit_profile` resets `verified` when a user changes organisation but keeps `role`. An Admin or Reviewer who moves to another organisation gets the same pre-approval access to that organisation's pending datasets as in F-18. | `routers/user.py`, `UserController.edit_profile` |
| F-03 | High (suspected) | `organization_id` from the `/search` query string is inserted into the Typesense `filter_by` expression without validation. A value such as `x \|\| availability:>=0` would be joined with `&&`, and Typesense gives `&&` higher precedence than `\|\|`, which could return unapproved and restricted datasets. Needs confirmation against a disposable Typesense instance (SRCH-05). | `typesense_filter_by` |
| F-04 | High | Typesense visibility includes `owner_ids:={user}` for every availability level. For Private (1) datasets, `viewer_can_see_dataset` and the documentation allow only the creator and superusers, so an added owner would find a Private dataset in search but be refused on `/dataset_info`. | `typesense_filter_by` versus `core/availability.py` |
| F-05 | High | In `typesense_search`, the `if extra_filters:` block and the tag and topic filters are indented inside `if end_date is not None:`. Start-date, tag, and topic filters are ignored unless an end date is also sent. | `services/typesense_index.py`, around line 537 |
| F-06 | Medium | The PostgreSQL FTS fallback (`search_visibility_sql`) does not filter on `approved`. When Typesense is not configured or unavailable, pending datasets appear in search results. The Typesense path does filter on `approved:true`. | `core/availability.py`, `services/search.py` |
| F-07 | Medium | `/download_url`, `/download_dataset`, and `/access_file*` apply availability rules but not the approval gate that `/dataset_info` applies. A pending Public dataset's files can be fetched by anyone holding a file ID. | `UploadController._accessible_file_for_read`, `download_dataset_zip` |
| F-08 | Medium | `GET /organizations/{org_id}` and `GET /profile` return email addresses of members (including pending members) to anonymous callers. | `OrganizationService.get_organization_with_details`, `UserController.get_profile` |
| F-09 | Medium | Rejecting or deleting a user cascades the deletion of every dataset they created (foreign key CASCADE), but removes neither the S3 objects nor the Typesense documents. `reject_dataset` removes the Typesense documents but not the S3 objects. | `services/user.py` |
| F-10 | Medium | `delete_file` and `delete_dataset` delete from S3 before deleting the database row. A database failure after the S3 delete leaves a record pointing at a missing object; a failure part-way through a dataset leaves it half deleted. | `routers/upload.py`, `routers/dataset.py` |
| F-11 | Medium | No rate limiting on `/auth/signin`, `/auth/signup`, `/auth/send-verify-email`, or `/auth/forgot-password`. | Application-wide |
| F-12 | Medium | `AuthService.sign_in` returns immediately when the email is unknown, despite the comment "always hash". Response time can reveal whether an account exists. | `services/auth.py`, line 88 |
| F-13 | Low to medium | The session cookie is set without the `Secure` flag. nginx redirects HTTP to HTTPS, which reduces but does not remove the exposure on a first plain-HTTP request. | `AuthService.session_cookie` |
| F-14 | Low (latent) | The API-key path in `get_current_user_optional_for_download` does not check `is_active`. No code path currently sets `is_active` to false, so this matters only if deactivation is introduced. | `routers/upload.py` |
| F-15 | Low | `parse_availability` turns any invalid value into Public (0), so a malformed request fails open. | `core/availability.py` |
| F-16 | Low | A self-signed `localhost` certificate and its private key (`src/web/nginx/privkey.pem`, expired March 2024) are tracked in the repository, which is public. No production secret is exposed, but scanners will flag it. | `src/web/nginx/` |
| F-17 | Low | `docs/auth.md` still describes a deterministic session token (`session:{user.id}`); the code now uses a random token. | `docs/auth.md` |

## 9. Ambiguous business rules

The following questions have no single answer in code or documentation. The test matrix marks related cases as "Pending decision (AMB-n)" instead of assuming an outcome.

| Ref | Question | What the code does now |
|---|---|---|
| AMB-01 | May anyone download or preview files of a pending (unapproved) dataset whose availability is Public? | Allowed by download and preview endpoints; refused by `/dataset_info` |
| AMB-02 | May an added owner (not the creator) see a Private (1) dataset? | Refused by `/dataset_info` and listing; allowed by Typesense search |
| AMB-03 | Should an invalid availability value be rejected with HTTP 400, or saved as Public? | Saved as Public |
| AMB-04 | May a creator whose organisation membership is not yet approved see their own non-public dataset? | Refused, because `effective_viewer` treats them as anonymous |
| AMB-05 | Are member email addresses meant to be public? | Returned to anonymous callers by organisation and profile endpoints |
| AMB-06 | When a user is rejected or deleted, should their datasets be deleted, transferred, or block the deletion? Should S3 objects and search documents go too? | Database rows cascade; S3 objects and Typesense documents remain |
| AMB-07 | When a dataset is rejected, should its S3 objects be deleted? | Not deleted |
| AMB-08 | Should the first person to sign up for an organisation without a creator automatically become its verified admin? What should happen when two sign up at the same moment? | Automatic; no locking observed |
| AMB-09 | Who may delete an organisation, and what happens to its members and datasets? | Anyone (F-01); members' `organization` set to null; blocked with an error if datasets exist |
| AMB-10 | Should a Reviewer's (role 2) own datasets be approved automatically? | Datasets created by any role above 0 are approved automatically |
| AMB-11 | May an organisation admin change the role of, or delete, a superuser in the same organisation? May an admin demote the last other admin? | Last-admin rule applies only when admins change themselves |
| AMB-12 | Should an API key of an inactive user still authenticate? | Yes on download and preview paths (F-14) |
| AMB-13 | What are the intended limits for sign-in attempts and verification emails? Is a sliding one-day session the intended policy? | No limits; sliding session |
| AMB-14 | On client instances, should the first account created become a superuser? | Yes, for both password and Google sign-up |

## 10. Risk ranking

Risk combines the impact of a defect (data exposure, data loss, broken core workflow) with the current lack of tests.

| Rank | Module | Impact | Current coverage | Main reasons |
|---|---|---|---|---|
| 1 | Access control: authentication dependencies, organisation and user administration, dataset visibility | Data exposure, data loss | 0 to 29 per cent | F-01, F-04, F-06, F-07, F-08, F-18, F-19; rules encoded in four places |
| 2 | Visualisation and preview | Core workflow broken | 28 per cent; existing tests failing | F-02 |
| 3 | Upload pipeline and deletion (S3, Redis jobs, completion, clean-up) | Data loss, storage leaks | 30 to 57 per cent | F-09, F-10; multi-system consistency |
| 4 | Search (Typesense and PostgreSQL FTS) | Data exposure, wrong results | 0 to 15 per cent | F-03, F-05, F-06 |
| 5 | Authentication flows (sign-in, sign-up, OAuth, reset, verify) | Account takeover, enumeration | 0 to 22 per cent | F-11, F-12, F-13 |
| 6 | Migrations and database constraints | Data loss on deploy | None | Cascades, triggers, 12 revisions |
| 7 | Celery tasks (email, conversion, clean-up) | Silent failures | 20 to 29 per cent | Retries, dead-letter routing |
| 8 | Frontend critical pages | Broken workflows, wrong controls shown | 0 to 1 per cent on key pages | `DatasetInfo.jsx`, `Approvals.jsx` |

**Recommendation:** start with access control. It carries the most serious exposure, every other module depends on its dependencies and helpers, and it can be tested with modest infrastructure (an HTTP client against the app, a disposable PostgreSQL, and a fake Redis). The visualisation regression (rank 2) already has failing tests; it needs a code fix, not new tests, so it does not compete for the first slot.

## 11. Abbreviations

| Abbreviation | Expansion |
|---|---|
| API | Application programming interface |
| ASGI | Asynchronous Server Gateway Interface |
| CI | Continuous integration |
| COG | Cloud Optimised GeoTIFF |
| CRA | Create React App |
| CRS | Coordinate reference system |
| E2E | End-to-end |
| FTS | Full-text search |
| GDAL | Geospatial Data Abstraction Library |
| GHCR | GitHub Container Registry |
| CSV | Comma-separated values |
| HTML | Hypertext Markup Language |
| HTTP | Hypertext Transfer Protocol |
| IAM | AWS Identity and Access Management |
| JSON | JavaScript Object Notation |
| JWT | JSON Web Token |
| OAuth | Open Authorization |
| PDF | Portable Document Format |
| PII | Personally identifiable information |
| RBAC | Role-based access control |
| S3 | Amazon Simple Storage Service |
| SQL | Structured Query Language |
| TTL | Time to live |
| URL | Uniform Resource Locator |
| UUID | Universally unique identifier |
