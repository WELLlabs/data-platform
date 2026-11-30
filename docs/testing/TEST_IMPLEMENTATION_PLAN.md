# Test Implementation Plan: WELL Labs Open Data Portal

Prepared November 25, 2026. Findings (F-nn, T-nn), ambiguous rules (AMB-nn), and abbreviations are defined in `TEST_AUDIT.md`; test IDs refer to `TEST_MATRIX.md`; structure and tools are described in `TEST_ARCHITECTURE.md`.

## 1. Recommended first module

**Access control** (authentication dependencies, organisation and user administration, and dataset visibility) should be tested first, for four reasons.

1. It holds the most serious open risks: an unauthenticated organisation delete (F-01), a self-assigned role at sign-up (F-18), role retention across organisations (F-19), and three places where search or download disagree with the documented visibility rules (F-04, F-06, F-07).
2. Its code is almost untested: routers at 0 per cent, permission services at 8 to 13 per cent, `core/availability.py` at 29 per cent.
3. Every other module relies on it. The personas, factories, login helper, and database fixture built for it are reused by the upload, download, preview, and search work that follows.
4. It needs only modest infrastructure: an in-process HTTP client, a disposable PostgreSQL, and a fake Redis.

The visualisation regression (F-02) is more visible to users but already has failing tests; it needs a code fix rather than new tests.

## 2. Decisions and fixes needed from the team

These are outside the testing work but block or shape it. None was acted on during the audit.

| Item | Type | Blocks | Suggested owner |
|---|---|---|---|
| F-01: add authentication and authorisation to `DELETE /organizations/{org_id}` | Production fix | ORG-07 passing | Backend |
| F-02: restore the body of `VisualizationService.access_file` | Production fix | VIS-01, VIS-02, VIS-10 passing | Backend |
| F-18: ignore client-supplied `role` at sign-up | Production fix | AUTH-37, USR-17 passing | Backend |
| F-19: reset or review `role` when a user changes organisation; consider checking `verified` in `check_if_high_role_by_id` | Production fix | USR-17 passing | Backend |
| AMB-01 to AMB-14 | Business decisions | Matrix cells marked "Pending decision" | Product and backend leads |
| S3 option A or B (`TEST_ARCHITECTURE.md` Section 7) | Decision, and under option A a small production change | Phase 7 | Backend lead |
| Adding a required test job before the release build | CI change | Phase 0 exit | Whoever owns the release workflow |

Until a production fix lands, the matching test is committed with `xfail(strict=True, reason="F-nn")`. Until an AMB item is decided, the affected cases are skipped with the AMB reference.

The order of the remaining production fixes, by risk: F-03 (search filter injection, after SRCH-03 confirms it), F-07 and F-06 (approval gate on download and fallback search, after AMB-01), F-04 (owners and Private datasets, after AMB-02), F-05 (search filter indentation), F-09 and F-10 (storage consistency), then F-11 to F-17.

## 3. Phases

Sizes are relative: S is a few days of one person's time, M about a week, L about two weeks. They are estimates for planning, not commitments.

### Phase 0: foundations (S)

Goal: a trustworthy, safe, green baseline that runs in CI.

| Work | Matrix or audit reference |
|---|---|
| Add `src/api/tests/__init__.py` so the project's `tests` package wins over the one installed by `fastapi-audit` | T-01 |
| Rewrite the root `conftest.py` to force every setting to a test value, block real AWS keys, and enable the network guard | T-03, SEC-03 |
| Add test dependencies to the `dev` group and lock them; document `uv sync --frozen` as the only install path | T-02 |
| Mark the 12 failing tests in `test_cog_skip.py` as `xfail(strict=True, reason="F-02")` | VIS-01, VIS-02 |
| Update the four stale pagination tests in `datasets.test.js` to the current control | FE-01 |
| Add `tests.yml` with `lint`, `backend` (existing tests only), and `frontend` jobs, plus coverage artefacts at the current baseline | SEC-02, T-04 |
| Add the route inventory check | SEC-01 |

Exit criteria: CI green on a pull request; `ruff` F821 reports only F-02 (allowlisted with its reference) and the model forward references; the route inventory flags F-01 as an expected failure; release workflow change agreed.

### Phase 1: access control (L)

Goal: every documented permission rule exercised through HTTP against real SQL.

| Work | Matrix references |
|---|---|
| Database fixture (container, Alembic upgrade, savepoint isolation, guard), `fakeredis` overrides, Celery recorder, `login_as`, factories, personas, visibility expectation table | DB-01, DB-06 |
| Authentication dependencies and identity precedence | DEP-01 to DEP-04 |
| Organisation routes | ORG-01 to ORG-12 |
| User administration and approvals, including privilege escalation | USR-01 to USR-17, AUTH-37 |
| Dataset information, listing, editing, owners, deletion (permission side) | DS-04, DS-06 to DS-15, DS-17 |
| Download and preview access matrix | DL-01, DL-02, DL-06, DL-07, VIS-03, VIS-04 |
| Visibility parity across the four encodings | SRCH-01, SRCH-02 |
| Cascade behaviour of organisation and user deletion | ORG-09, ORG-10, USR-06, USR-10, DB-03 |

Exit criteria: all P0 and P1 cases above present; findings F-01, F-04, F-06, F-07, F-18, F-19 each demonstrated by at least one strict `xfail` test; `core/availability.py` and the authentication dependencies at 100 per cent branch coverage; backend coverage threshold raised to the new measured value.

### Phase 2: upload pipeline and storage consistency (M)

Goal: dataset creation and removal leave PostgreSQL, Redis, S3, and Typesense in agreement.

| Work | Matrix references |
|---|---|
| Job, presign, add-file, check-files, completion, expiry, double completion | UP-01 to UP-13, DS-01 to DS-03 |
| File edit and delete, including S3 and database failure paths | UP-15 to UP-17, DS-15, DS-16 |
| Rejected dataset storage | USR-13 |
| Download counts and presigned URL contents | DL-03 to DL-05 |

Exit criteria: P0 and P1 cases present; F-09 and F-10 demonstrated; storage-consistency expectations agreed for the "recovery to be agreed" cells.

### Phase 3: search (M)

Goal: search never shows more than the dataset page allows, and filters work.

| Work | Matrix references |
|---|---|
| Typesense filter unit tests with `respx` | SRCH-05, SRCH-06, SRCH-09 |
| Typesense container tests, including the injection probe | SRCH-03, SRCH-07, SRCH-13 |
| PostgreSQL full-text search and triggers | SRCH-04, SRCH-08, DS-05 |
| API bounds and characterisation | SRCH-10 to SRCH-12, TAG-01, STAT-01 |

Exit criteria: F-03 confirmed or ruled out; F-05 demonstrated; `backend-integration` job running with Typesense in CI.

### Phase 4: preview, background tasks, and migrations (M)

Goal: previews and Celery tasks behave under failure, and the migration chain is checked both ways.

| Work | Matrix references |
|---|---|
| Preview service and API bounds (after the F-02 fix) | VIS-05 to VIS-11 |
| Email tasks: escaping, retries, dead-letter routing, log hygiene | JOB-01 to JOB-04 |
| Conversion and clean-up tasks | JOB-05 to JOB-07 |
| Migrations down and up, model drift, data step, constraints | DB-02, DB-04, DB-05 |

Exit criteria: P0 and P1 cases present; the `xfail` markers for F-02 removed once the fix is merged.

### Phase 5: authentication flows (M)

Goal: sign-up, sign-in, OAuth, password, and verification flows covered, including enumeration and session behaviour.

| Work | Matrix references |
|---|---|
| Sessions, sign-in, sign-out, password change | AUTH-01 to AUTH-10, AUTH-34, AUTH-36 |
| Sign-up rules and validation | AUTH-11 to AUTH-19 |
| API key handling | AUTH-20, AUTH-21 |
| Google OAuth with `respx` | AUTH-22 to AUTH-27 |
| Password reset and email verification | AUTH-28 to AUTH-33 |
| Rate limiting, once AMB-13 is decided | AUTH-35 |
| Middleware and error handling | SEC-04 to SEC-08 |

Exit criteria: P1 cases present; F-12 and F-13 demonstrated.

### Phase 6: frontend critical pages (M)

Goal: the pages where people approve, edit, delete, and preview show the right controls and handle errors.

| Work | Matrix references |
|---|---|
| Shared helpers (`renderWithProviders`, `mockFetchRoutes`, `privileges`) | |
| Dataset page | FE-02 to FE-05 |
| Approvals, navigation, route guard | FE-06 to FE-08 |
| Search, file preview, table and chart viewer | FE-09 to FE-11 |
| Account pages, organisation page, create-dataset flow, auth context | FE-12 to FE-15 |

Exit criteria: `DatasetInfo.jsx` and `Approvals.jsx` at 70 per cent line coverage; frontend threshold raised.

### Phase 7: end-to-end journeys (M, after the S3 decision)

Goal: the main journeys work across browser, API, workers, storage, and search.

| Work | Matrix references |
|---|---|
| Test stack, seed script, Playwright configuration | |
| Journeys | E2E-01 to E2E-06 |

Exit criteria: nightly run green for a week; then E2E-02 and E2E-03 added to the checks required before a release.

### Phase 8: hardening (S, ongoing)

Secret scanning (SEC-09), mutation testing of `core/availability.py`, a GDAL-enabled integration job for real raster fixtures, and raising coverage thresholds as each fix lands.

## 4. Sequence at a glance

| Phase | Depends on | Can run alongside |
|---|---|---|
| 0 Foundations | Nothing | |
| 1 Access control | Phase 0 | Phase 6 helpers |
| 2 Upload and storage | Phase 1 fixtures | Phase 3 |
| 3 Search | Phase 1 fixtures | Phase 2 |
| 4 Preview, tasks, migrations | Phase 1 fixtures; F-02 fix for the preview part | Phase 5 |
| 5 Authentication flows | Phase 1 fixtures | Phase 4 |
| 6 Frontend | Phase 0 | Any backend phase |
| 7 End-to-end | S3 decision; Phases 1 and 2 | |
| 8 Hardening | Phase 1 | |

## 5. Working conventions

Test names describe behaviour in a sentence, as in the existing suite. Each test states one rule; access-matrix tests are parametrised over the shared persona table rather than copied. A test that captures a finding carries the finding's reference in its `xfail` reason, and a test that depends on an open rule carries the AMB reference in its skip reason. No test creates, reads, or deletes anything outside its own disposable database, fake Redis, and mocked bucket.
