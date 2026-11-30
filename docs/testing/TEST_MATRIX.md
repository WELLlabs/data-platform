# Test Matrix: WELL Labs Open Data Portal

Prepared November 25, 2026. Findings (F-nn), ambiguous rules (AMB-nn), and abbreviations are defined in `TEST_AUDIT.md`.

## How to read this matrix

**Test types.** Unit: a function or class with collaborators faked. API: an in-process HTTP request to the FastAPI app through `httpx` (Redis faked, PostgreSQL real where SQL matters). Integration: real PostgreSQL, Redis, or Typesense in disposable containers. Property: generated inputs checked against an invariant (Hypothesis). Static: lint or inventory check with no execution. Component: React component rendered with React Testing Library. E2E: browser journey against a disposable full stack (Playwright).

**Priorities.** P0: security or data-loss risk, or a known regression; must pass before any release. P1: core workflow or permission rule. P2: secondary behaviour, edge cases, robustness. P3: low risk or cosmetic.

**Expected result.** Taken from code, docstrings, or `docs/`. Where those disagree or say nothing, the cell reads "Pending decision (AMB-nn)" and the test should be written only after the rule is agreed. Where current code is known to differ from the expected result, the finding is cited, and the test is expected to fail until the code is fixed.

**Existing test.** "None" means no test exercises the behaviour. A file name means it is covered, at least in part.

**Proposed file paths.** Backend paths are relative to `src/api/tests/`, frontend paths to `src/web/src/`, and E2E paths to `e2e/`.

## Summary

| Module | Cases | P0 | P1 | P2 | P3 |
|---|---|---|---|---|---|
| SEC: cross-cutting security and safety | 9 | 3 | 1 | 4 | 1 |
| DEP: authentication dependencies | 4 | 1 | 3 | 0 | 0 |
| AUTH: authentication flows | 37 | 1 | 20 | 15 | 1 |
| ORG: organisations | 12 | 2 | 7 | 2 | 1 |
| USR: user administration and approvals | 17 | 7 | 9 | 1 | 0 |
| DS: datasets | 17 | 5 | 10 | 2 | 0 |
| UP: upload pipeline and file changes | 17 | 4 | 8 | 5 | 0 |
| DL: download | 7 | 2 | 2 | 3 | 0 |
| VIS: visualisation and preview | 11 | 3 | 4 | 4 | 0 |
| SRCH: search | 13 | 3 | 5 | 2 | 3 |
| TAG and STAT: tags and statistics | 2 | 0 | 0 | 1 | 1 |
| JOB: Celery tasks | 7 | 0 | 3 | 3 | 1 |
| DB: migrations and constraints | 6 | 1 | 3 | 2 | 0 |
| FE: frontend components | 15 | 1 | 10 | 4 | 0 |
| E2E: end-to-end journeys | 7 | 2 | 3 | 1 | 1 |
| **Total** | **181** | **35** | **88** | **49** | **9** |

## SEC: cross-cutting security and safety

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| SEC-01 | Security | Every route that changes state (POST, PUT, DELETE) depends on an authentication dependency, except an explicit allowlist (sign-in, sign-up, sign-out, password reset and verification routes, OAuth callback) | Static | P0 | Inventory passes; currently fails for `DELETE /organizations/{org_id}` (F-01) | None | `unit/test_route_inventory.py` |
| SEC-02 | Security | Lint for undefined names and unused assignments (`ruff` F821, F841) on production code, ignoring string forward references in models | Static | P0 | No errors; currently fails on `services/visualization.py` (F-02) | None | CI step (no file) |
| SEC-03 | Safety | Test suite refuses to start when the database URL is not a disposable test database, or when real AWS credentials are present in the environment | Unit | P0 | Session aborts with a clear message | None | `conftest.py` |
| SEC-04 | Security | Security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Strict-Transport-Security`, `Referrer-Policy`, `Content-Security-Policy`) on API responses | API | P2 | Headers present with values set in `middleware/security.py` | None | `api/test_middleware.py` |
| SEC-05 | Security | Request with a `Host` header outside `localhost`, `127.0.0.1`, and the configured `DOMAIN` | API | P2 | HTTP 400 from `TrustedHostMiddleware` | None | `api/test_middleware.py` |
| SEC-06 | Security | Cross-origin request from an origin not in the allowed list, with credentials | API | P2 | `Access-Control-Allow-Origin` not echoed | None | `api/test_middleware.py` |
| SEC-07 | Security | Unexpected server error on any route | API | P2 | Generic `detail`; no stack trace, SQL, or file path in the body | None | `api/test_error_handling.py` |
| SEC-08 | Security | Audit middleware: actor resolution, redaction of `apikey`, `cookie`, `session`, `hashed_password`; no rows for `/branding` | Unit, API | P1 | As configured in `build_audit_config` | `test_audit_actor.py` (actor mapping only) | `api/test_audit_middleware.py` |
| SEC-09 | Security | Secret scan of the repository history | Static | P3 | No live secrets; known self-signed test key (F-16) allowlisted or removed | None | CI step (gitleaks) |

## DEP: authentication dependencies

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| DEP-01 | Auth dependency | `get_current_active_user` with no cookie, unknown token, token whose stored value is not a UUID, user deleted, `is_active` false, profile incomplete | Unit | P0 | 401, 401, 401 (not 500), 401, 403, 403 respectively | None | `unit/test_auth_dependencies.py` |
| DEP-02 | Auth dependency | `get_current_active_user_optional` under the same six conditions | Unit | P1 | Returns `None` without raising; incomplete profile still returns the user (current behaviour, to confirm) | None | `unit/test_auth_dependencies.py` |
| DEP-03 | Auth dependency | `get_current_user_optional_for_download`: valid cookie; invalid cookie plus valid API key; invalid key; key of an inactive user | Unit | P1 | Session user; key user; `None`; inactive case Pending decision (AMB-12) | None | `unit/test_auth_dependencies.py` |
| DEP-04 | Auth dependency | Cookie and API key both present for different users on `/dataset_info`, `/delete_dataset`, `/download_url` | API | P1 | Session identity used on every route, as documented in `check_dataset_permission` | None | `api/test_identity_precedence.py` |

## AUTH: authentication flows

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| AUTH-01 | Sign-in | Valid email and password | API | P1 | 200, `UserRead` body without API key, `auth_cookie` set `HttpOnly` and `SameSite=Lax`, Redis key with TTL equal to `COOKIE_MAX_AGE_SECONDS` | None | `api/test_auth_session.py` |
| AUTH-02 | Sign-in | Wrong password | API | P1 | 401, no cookie, no Redis key | None | `api/test_auth_session.py` |
| AUTH-03 | Sign-in | Unknown email | API | P1 | 401 with the same body as AUTH-02 | None | `api/test_auth_session.py` |
| AUTH-04 | Sign-in | Blank email or password; email made empty by sanitisation | API | P2 | 400 | None | `api/test_auth_session.py` |
| AUTH-05 | Session | Two sign-ins by the same user | Unit | P1 | Two different tokens, neither derived from the user ID | None | `unit/test_auth_service.py` |
| AUTH-06 | Session | `/auth/me` with no cookie, unknown token, token of a deleted user | API | P1 | 401 in each case | None | `api/test_auth_session.py` |
| AUTH-07 | Session | Sign-out, then reuse of the old cookie | API | P1 | Redis key deleted, cookie cleared, reuse returns 401 | None | `api/test_auth_session.py` |
| AUTH-08 | Password change | Wrong current password | API | P1 | Request rejected with a 4xx status; stored hash unchanged | None | `api/test_password_change.py` |
| AUTH-09 | Password change | Correct current password | API | P1 | Hash updated; presenting session token destroyed; old password no longer signs in | None | `api/test_password_change.py` |
| AUTH-10 | Password change | Other active sessions of the same user after a change | API | P2 | Pending decision (AMB-13); current code destroys only the presenting session | None | `api/test_password_change.py` |
| AUTH-11 | Sign-up | Valid request for an organisation that already has a creator | API | P1 | 201; role 0; `verified` false; unique 32-character API key; `user_contributions` row; verification email and admin notification queued | None | `api/test_signup.py` |
| AUTH-12 | Sign-up | Duplicate email | API | P1 | 409; no extra rows | None | `api/test_signup.py` |
| AUTH-13 | Sign-up | Email outside `ALLOWED_EMAIL_DOMAIN` or the organisation's domains | API | P2 | 400 "Email domain is not allowed" | `test_domains.py` (helper only) | `api/test_signup.py` |
| AUTH-14 | Sign-up | First user on an empty instance, then a second user | API | P1 | First becomes superuser, second does not; whether this suits client instances is Pending decision (AMB-14) | None | `api/test_signup.py` |
| AUTH-15 | Sign-up | First user of an organisation with no creator | API | P1 | Current: role 1, `verified` true, no verification email; intended rule Pending decision (AMB-08) | None | `api/test_signup.py` |
| AUTH-16 | Sign-up | Two concurrent sign-ups to the same organisation with no creator | Integration | P2 | Pending decision (AMB-08); at minimum, exactly one organisation creator recorded | None | `integration/test_signup_concurrency.py` |
| AUTH-17 | Sign-up | Failure while inserting the contribution row | API | P2 | No `users` row left without its `user_contributions` row (intent stated in code comment "rollback on failure") | None | `api/test_signup.py` |
| AUTH-18 | Sign-up | Field limits: full name over 50 characters, designation over 25, required fields blank after trimming | API | P2 | 400 or 422 with field detail | None | `api/test_signup.py` |
| AUTH-19 | Sign-up | Names containing characters removed by `sanitize_input` (apostrophe, ampersand, parentheses) | Unit | P3 | Characterisation of current output; whether names like "O'Brien" may be altered is for the team to confirm | None | `unit/test_security_utils.py` |
| AUTH-20 | API key | `GET /auth/apikey` with session; with `X-API-Key` only | API | P1 | Key returned with session; 401 with header only | None | `api/test_apikey.py` |
| AUTH-21 | API key | Key sent as `?apikey=` query parameter on any route | API | P1 | Ignored; caller treated as anonymous | None | `api/test_apikey.py` |
| AUTH-22 | Google OAuth | `GET /auth/google` | API | P2 | Redirect containing `state`; Redis key `oauth:google:{state}` with 600-second TTL | None | `api/test_oauth_google.py` |
| AUTH-23 | Google OAuth | Callback with missing code or state, unknown state, reused state | API | P1 | 400 "Missing OAuth code or state"; 400 "Invalid or expired OAuth state"; reuse rejected because the state is deleted on first read | None | `api/test_oauth_google.py` |
| AUTH-24 | Google OAuth | Callback for an email outside the allowed domains | API | P2 | Sign-in refused; no user created | None | `api/test_oauth_google.py` |
| AUTH-25 | Google OAuth | Callback for a new Google user | API | P2 | `is_verified` true, `verified` false, organisation null, redirected to complete profile | None | `api/test_oauth_google.py` |
| AUTH-26 | Profile completion | User with no organisation calls a route that uses `get_current_active_user` | API | P1 | 403 "Complete your profile before continuing" | None | `api/test_complete_profile.py` |
| AUTH-27 | Profile completion | Google user chooses an organisation with `allow_google` false | API | P2 | Rejected | `test_domains.py` (helper only) | `api/test_complete_profile.py` |
| AUTH-28 | Password reset | `forgot-password` for a known and an unknown email | API | P1 | Identical status and body; email task queued only for the known address | None | `api/test_password_reset.py` |
| AUTH-29 | Password reset | Reset with an expired token, a token of the wrong audience, a tampered token, a valid token | API | P1 | First three rejected; valid token changes the password | None | `api/test_password_reset.py` |
| AUTH-30 | Password reset | Reuse of a reset token after the password has changed | API | P1 | Rejected (password fingerprint check in `fastapi-users`) | None | `api/test_password_reset.py` |
| AUTH-31 | Password reset | `POST /auth/reset-password/validate` with percent-encoded and plain tokens | API | P2 | Both decoded once and validated; no double decoding | None | `api/test_password_reset.py` |
| AUTH-32 | Email verification | `/auth/verify` with valid, expired, and wrong-audience tokens | API | P1 | Valid sets `is_verified`; others 400 | None | `api/test_email_verification.py` |
| AUTH-33 | Email verification | `send-verify-email` for an unknown email | API | P2 | Generic response; no task queued | None | `api/test_email_verification.py` |
| AUTH-34 | Sign-in | Work done for unknown versus known email | Unit | P2 | Password hash verification runs in both cases, as the code comment intends; currently returns early (F-12) | None | `unit/test_auth_service.py` |
| AUTH-35 | Sign-in | Repeated failed sign-ins, repeated verification-email requests | API | P2 | Pending decision (AMB-13); no limit today (F-11) | None | `api/test_rate_limits.py` |
| AUTH-36 | Session | `Secure` flag on the session cookie when served over HTTPS | API | P2 | Flag set (F-13 records that it is missing) | None | `api/test_auth_session.py` |
| AUTH-37 | Sign-up | Request body includes `role: 1`, `role: 2`, `role: 99` | API | P0 | Stored role is 0 regardless of input; currently the supplied role is stored (F-18) | None | `api/test_signup.py` |

## ORG: organisations

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| ORG-01 | Organisation create | Superuser, admin, member, anonymous | API | P1 | 201 for superuser and list cache invalidated; 403 for admin and member; 401 anonymous | `createOrg.permissions.test.js` (frontend only) | `api/test_organizations.py` |
| ORG-02 | Organisation create | Duplicate name | API | P2 | Rejected with a client error; no second row (unique `name`) | None | `api/test_organizations.py` |
| ORG-03 | Organisation update | Admin of that organisation, admin of another, member, superuser | API | P1 | 200, 403, 403, 200 | `organization.permissions.test.js` (frontend only) | `api/test_organizations.py` |
| ORG-04 | Organisation update | List cache after update | API | P2 | `list_organizations` returns the new name | None | `api/test_organizations.py` |
| ORG-05 | Organisation read | Anonymous `GET /organizations/{id}` | API | P1 | Member email exposure Pending decision (AMB-05); privileges all false | None | `api/test_organizations.py` |
| ORG-06 | Organisation read | Privilege flags by session and by API key for admin, superuser, member | API | P1 | `edit` true for admin and superuser; `create` true for superuser only | None | `api/test_organizations.py` |
| ORG-07 | Organisation delete | Anonymous `DELETE /organizations/{id}` | API | P0 | 401 and nothing deleted; currently succeeds (F-01) | None | `api/test_organizations.py` |
| ORG-08 | Organisation delete | Member and admin of the organisation | API | P0 | Rejected for members; whether admins may delete is Pending decision (AMB-09) | None | `api/test_organizations.py` |
| ORG-09 | Organisation delete | Organisation that still has datasets | Integration | P1 | No rows deleted (foreign key RESTRICT); response is a handled error, not HTTP 500; further handling Pending decision (AMB-09) | None | `integration/test_cascade_deletes.py` |
| ORG-10 | Organisation delete | Effect on members and `user_contributions` | Integration | P1 | Pending decision (AMB-09); current schema sets `users.organization` to null and cascades contributions | None | `integration/test_cascade_deletes.py` |
| ORG-11 | Members | `POST /organizations/{id}/members` by member, by admin of another organisation, with role 3, for an unknown email, for a user in another organisation | API | P1 | 403 "Only organization admins can add members"; 403; 400 "Invalid role"; "No account exists for that email"; "That user already belongs to another organization" | None | `api/test_organization_members.py` |
| ORG-12 | Organisation search | `limit` 0 or 101; `validate/{id}` for unknown ID | API | P3 | 422 for limits; not-found response for unknown ID | None | `api/test_organizations.py` |

## USR: user administration and approvals

Rules for USR-01 to USR-12 come from `docs/access_control.md` and the service code.

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| USR-01 | Pending approvals | Role 1, role 2, role 0, unverified user | API | P1 | `users` and `datasets`; `datasets` only; 403 "Unauthorized to access pending approvals"; 403 verification message | None | `api/test_approvals.py` |
| USR-02 | Pending approvals | Pending users and datasets in two organisations | API | P0 | Each admin sees only their own organisation's items | None | `api/test_approvals.py` |
| USR-03 | Approve user | Role path 0, 1, 2; role 3; invalid UUID; caller not role 1; target in another organisation; unknown target | API | P0 | Role and `verified` set, email task queued with action `accepted`; 400 "assigned_role must be 0, 1, or 2"; 400; 403; 403; 404 | None | `api/test_user_admin.py` |
| USR-04 | Approve user | `PUT /approve_user/{id}` without role | API | P1 | Role 0 | None | `api/test_user_admin.py` |
| USR-05 | Reject user | Pending target; verified target; self; other organisation | API | P0 | Contribution and user rows deleted, email with action `rejected`; 400; 403; 403 | None | `api/test_user_admin.py` |
| USR-06 | Reject user | Pending user who created datasets | Integration | P1 | Pending decision (AMB-06); current: datasets cascade, S3 objects and Typesense documents remain (F-09) | None | `integration/test_cascade_deletes.py` |
| USR-07 | Change role | Valid change; role 3; other organisation; sole admin demoting self | API | P0 | Role updated and email with action `updated`; 400 with role message; 403; 400 "Organization should have atleast one Admin" | None | `api/test_user_admin.py` |
| USR-08 | Change role | Admin changes a superuser's role; admin demotes the only other admin | API | P1 | Pending decision (AMB-11) | None | `api/test_user_admin.py` |
| USR-09 | Delete user | Same organisation; sole admin deleting self; other organisation; unknown | API | P0 | Rows deleted and email with action `deleted`; 400; 403; 404 | None | `api/test_user_admin.py` |
| USR-10 | Delete user | User who created datasets | Integration | P1 | Pending decision (AMB-06); same current behaviour as USR-06 | None | `integration/test_cascade_deletes.py` |
| USR-11 | Approve dataset | Role 1 and role 2 in the same organisation; role 0; other organisation; unknown; invalid UUID | API | P0 | `approved` true, `approved_by` set, cache key `dataset:{id}` removed, Typesense reindexed; 403; 403 "outside your organization"; 404; 400 | None | `api/test_dataset_approval.py` |
| USR-12 | Reject dataset | Pending dataset in same organisation by role 1 or 2; approved dataset; other organisation; unverified caller | API | P1 | Dataset deleted and search documents removed; 400 "Approved datasets cannot be rejected from the queue" (status to confirm); 403; 403 "Verified account required" | None | `api/test_dataset_approval.py` |
| USR-13 | Reject dataset | S3 objects of a rejected dataset | Integration | P1 | Pending decision (AMB-07); currently left in the bucket | None | `integration/test_storage_consistency.py` |
| USR-14 | Profile | Own profile, another user's profile, API key of the profile owner | API | P1 | `privileges.edit` true only for the owner (session or own key); email exposure Pending decision (AMB-05) | `profile.role.test.js` (frontend only) | `api/test_profile.py` |
| USR-15 | Edit profile | Change email to one already used; change email outside allowed domains; change organisation | API | P1 | 409 "Email already in use"; rejected; `verified` reset to false | `test_domains.py` (helper only) | `api/test_profile.py` |
| USR-16 | Edit profile | Field limits and blank required fields | API | P2 | 400 with the messages in `UserController.edit_profile` | None | `api/test_profile.py` |
| USR-17 | Privilege escalation | Unverified user with role above 0 (by sign-up, F-18, or after moving organisation, F-19) opens and edits a pending dataset of that organisation | API | P0 | Refused until an admin approves them; currently allowed | None | `api/test_privilege_escalation.py` |

## DS: datasets

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| DS-01 | Create dataset | Unknown job; job of another user; second dataset in the same job | API | P1 | 404; 403; 409 | None | `api/test_create_dataset.py` |
| DS-02 | Create dataset | Availability 1 to 4 for a public organisation; for a private organisation | API | P1 | Forced to 0; kept | None | `api/test_create_dataset.py` |
| DS-03 | Create dataset | Creator with role 0, 1, 2, superuser | API | P1 | Role 0 pending; role 1 auto-approved with `approved_by`; role 2 Pending decision (AMB-10) | None | `api/test_create_dataset.py` |
| DS-04 | Edit dataset | Creator; owner; same-organisation member; same-organisation approver while pending and after approval; approver from another organisation | API | P0 | 200; 200; 403; 200 then 403; 403 | `test_review_permissions.py` (pure rule only) | `api/test_edit_dataset.py` |
| DS-05 | Edit dataset | Availability change | Integration | P1 | Cache invalidated; `global_search_index` row updated by trigger; Typesense document updated | None | `integration/test_search_sync.py` |
| DS-06 | Owners | Add by owner, admin, superuser, member; target in another organisation; duplicate | API | P1 | Allowed for first three with transfer email queued; 403 for member; rejected; 409 | None | `api/test_dataset_owners.py` |
| DS-07 | Owners | Remove the creator; remove another owner | API | P1 | Creator removal refused; other owner removed and cache invalidated | None | `api/test_dataset_owners.py` |
| DS-08 | Dataset info | Pending dataset viewed by creator (role 0), same-organisation role 1 and role 2, other members, anonymous | API | P0 | Allowed, allowed, allowed, 403 "Dataset is still pending approval.", 403 | None | `api/test_dataset_info_access.py` |
| DS-09 | Dataset info | Approved dataset at each availability level, viewed by anonymous, unapproved member, member of same and other organisation, admin of same and other organisation, reviewer, owner, creator, superuser | API, Property | P0 | Matches the table in `docs/access_control.md`; owner at Private Pending decision (AMB-02); unapproved creator Pending decision (AMB-04) | None | `api/test_dataset_info_access.py`, `unit/test_availability_rules.py` |
| DS-10 | Dataset info | Cached payload requested by a viewer without access | API | P0 | 403; cache never bypasses the access check | None | `api/test_dataset_info_access.py` |
| DS-11 | Dataset info | Privilege flags `approval`, `manage_owners`, `edit`, `add_file` for each viewer type | API | P1 | As documented in `docs/access_control.md` | None | `api/test_dataset_info_access.py` |
| DS-12 | Dataset info | Malformed and unknown dataset ID | API | P2 | Client error for malformed; not found for unknown | None | `api/test_dataset_info_access.py` |
| DS-13 | Listing | `/datasets` for each viewer type; `limit` 0 and 51; `topic` filter | API | P1 | Only approved datasets the viewer may see; 422 for limits; filtered by topic | `datasets.test.js` (frontend only) | `api/test_dataset_listing.py` |
| DS-14 | Listing | `/user_datasets` and `/user_dataset_counts` for another user's datasets | API | P1 | Only datasets the viewer may see under DS-08 and DS-09; counts agree with the list | `dashboard.test.js` (frontend only) | `api/test_dataset_listing.py` |
| DS-15 | Delete dataset | Creator, owner, same-organisation admin, superuser, reviewer, member, API key of creator | API | P0 | Allowed for creator, owner, admin, superuser, and key; 403 for reviewer and member; S3 objects, rows, Typesense documents removed; cache invalidated; contributions decremented | None | `api/test_delete_dataset.py` |
| DS-16 | Delete dataset | S3 failure on the second of three files; database failure after S3 deletes | Integration | P1 | No database row refers to a missing S3 object afterwards; recovery behaviour to be agreed (F-10) | None | `integration/test_storage_consistency.py` |
| DS-17 | Availability | `parse_availability` with `None`, `True`, `"abc"`, `-1`, `5` | Unit | P2 | Current: 0, 2, 0, 0, 0; whether invalid input should be rejected is Pending decision (AMB-03) | None | `unit/test_availability_rules.py` |

## UP: upload pipeline and file changes

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| UP-01 | Upload job | Unverified and verified user create a job | API | P1 | 403; job and events keys with TTL `UPLOAD_JOB_CACHE_AGE_SECONDS` | None | `api/test_upload_job.py` |
| UP-02 | Upload URL | Invalid job ID, unknown job, job of another user | API | P1 | 400, 404, 403 | `test_upload_multipart.py` (part URLs only) | `api/test_upload_url.py` |
| UP-03 | Upload URL | Filename with path segments, changed extension, duplicate key | API | P1 | Basename only; rejected; 409 "This file is already uploaded in some dataset." with dataset ID | `test_filenames.py` (helper only) | `api/test_upload_url.py` |
| UP-04 | Upload URL | Successful presign | API | P1 | `orphaned_s3_objects` row with status `initiated`; key `{user_id}/{filename}` | None | `api/test_upload_url.py` |
| UP-05 | Multipart | Threshold, part plan, size limit, owner check, 100-URL cap, completion, abort, expiry | Unit, API | P1 | As in existing tests | `test_upload_multipart.py` (16 cases) | Existing |
| UP-06 | Add file | File ID not issued for this job; job of another user; dataset the caller may not add to | API | P1 | Rejected with the status codes in `UploadController.add_file` | None | `api/test_add_file.py` |
| UP-07 | Add file | Licence outside the allowed list; `temporal_from` after `temporal_to` | API | P2 | Licence defaults to "CC BY: Attribution"; date order rejected | `test_temporal.py` (parsing only) | `api/test_add_file.py` |
| UP-08 | Complete job | Job with a dataset and two files present in S3 | Integration | P0 | Dataset and file rows inserted together; orphan rows finalised; approval email queued when not auto-approved; Typesense indexed | `test_upload_completion.py` (partial) | `integration/test_upload_completion_db.py` |
| UP-09 | Complete job | One staged file missing from S3 | Unit | P1 | Other files succeed; missing file reported | `test_upload_completion.py` | Existing |
| UP-10 | Complete job | Completed twice, and by a user other than the job creator | API | P0 | No duplicate rows on repeat; 403 for other user | None | `api/test_upload_job.py` |
| UP-11 | Complete job | After the job TTL has expired | API | P2 | Clear error; no rows inserted | None | `api/test_upload_job.py` |
| UP-12 | Upload job | Two concurrent `create_dataset` calls on one job (Lua atomic append) | Integration | P2 | One succeeds, one 409 | None | `integration/test_upload_job_redis.py` |
| UP-13 | Check files | 201 entries; names belonging to another user | API | P2 | 400 "Too many files"; `exists` false for other users' keys | None | `api/test_upload_url.py` |
| UP-14 | Orphan clean-up | Abandoned, recent, and unfinished multipart uploads | Unit | P2 | Only abandoned removed; multipart aborted | `test_orphan_cleanup.py` (4 cases) | Existing |
| UP-15 | Edit file | Creator, owner, same-organisation approver while pending, member; rename keeping and changing the extension | API | P1 | Allowed, allowed, allowed, 403; rename kept, extension change rejected | `test_filenames.py` (helper only) | `api/test_edit_file.py` |
| UP-16 | Delete file | Creator, owner, admin, superuser, reviewer, anonymous | API | P0 | Allowed for first four; 403 for reviewer; 401 anonymous; S3 object and converted copies removed, row deleted, Typesense document removed, cache invalidated | None | `api/test_delete_file.py` |
| UP-17 | Delete file | S3 delete fails; database delete fails after S3 delete | Integration | P0 | Row kept and 502 when S3 fails (route docstring); second case F-10, recovery to be agreed | None | `integration/test_storage_consistency.py` |

## DL: download

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| DL-01 | Download URL | Viewer and availability matrix from DS-09 | API, Property | P0 | Presigned URL exactly when `viewer_can_see_dataset` allows; 403 "Download permission is not granted." otherwise | None | `api/test_download_access.py` |
| DL-02 | Download URL | File of a pending Public dataset, anonymous caller | API | P0 | Pending decision (AMB-01); currently allowed (F-07) | None | `api/test_download_access.py` |
| DL-03 | Download URL | Object missing from S3 | API | P2 | 404 "File does not exist" | None | `api/test_download_access.py` |
| DL-04 | Download URL | Presigned URL contents | Unit | P2 | GET on the exact key, expiry `S3_DOWNLOAD_EXP_TIME_MINS` | None | `unit/test_upload_service.py` |
| DL-05 | Download count | Successful download | Integration | P2 | Download count for the file incremented by one | None | `integration/test_download_counts.py` |
| DL-06 | Dataset ZIP | One file, several files, access refused, dataset without files | API | P1 | Raw bytes; ZIP; 403; 404 | `test_dataset_download.py` (format only) | `api/test_download_access.py` |
| DL-07 | Download | API key in the query string instead of the header | API | P1 | Treated as anonymous | None | `api/test_download_access.py` |

## VIS: visualisation and preview

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| VIS-01 | Preview | `access_file` for a cloud-native format and for a format that needs conversion | Unit | P0 | Payload returned; currently `NameError` and `AttributeError` (F-02) | `test_cog_skip.py` (failing) | Existing |
| VIS-02 | Preview | Reuse order documented in the November 3 deployment log: earlier COG verdict, existing converted copy, running conversion, single conversion | Unit | P0 | As in `test_cog_skip.py` | `test_cog_skip.py` (12 cases failing) | Existing |
| VIS-03 | Preview | Viewer and availability matrix from DS-09 on `/access_file`, `/schema`, `/table`, `/chart` | API | P0 | Same decision as DL-01 on every preview route | None | `api/test_preview_access.py` |
| VIS-04 | Preview | File of a pending dataset | API | P1 | Pending decision (AMB-01) | None | `api/test_preview_access.py` |
| VIS-05 | Preview | Two viewers open the same unconverted file at once | Integration | P1 | One conversion task queued (per-file lock described in the deployment log) | None | `integration/test_conversion_lock.py` |
| VIS-06 | Table | `limit` 0 and 501; negative `offset` | API | P2 | 422 | None | `api/test_preview_access.py` |
| VIS-07 | Chart | Column names with quotes, semicolons, control characters | Unit, API | P1 | Identifiers quoted or rejected; no SQL error text returned | `test_conversion_plan.py` (`quote_ident` only) | `api/test_preview_chart.py` |
| VIS-08 | Preview | Archives, executables, unknown formats | Unit | P2 | No viewer offered | `test_conversion_plan.py` | Existing |
| VIS-09 | Preview | Processing record older than the conversion time limit | Unit | P2 | Treated as stale and retried | `test_conversion_plan.py` (window only) | `unit/test_visualization_service.py` |
| VIS-10 | Preview | Failed conversion while the page polls `/access_file/status` | Unit | P1 | Failure status reported | `test_cog_skip.py` (failing) | Existing |
| VIS-11 | Clean-up | `purge_expired_converted_files` with `AUTO_REMOVE_CONVERTED_FILES` on and off | Unit | P2 | Expired records and objects removed only when enabled | None | `tasks/test_cpu_tasks.py` |

## SRCH: search

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| SRCH-01 | Visibility parity | `typesense_filter_by` against `viewer_can_see_dataset` for generated viewers and datasets | Property | P0 | Same decision for every pair; currently differs for owners of Private datasets (F-04, AMB-02) | None | `unit/test_visibility_parity.py` |
| SRCH-02 | Visibility parity | `search_visibility_sql` and `approved_dataset_visibility_clause` against `viewer_can_see_dataset` on real rows | Integration, Property | P0 | Same decision for every pair | None | `integration/test_visibility_parity_db.py` |
| SRCH-03 | Filter injection | `organization_id` values that are not UUIDs, including `x \|\| availability:>=0` | Integration | P0 | Rejected or ignored; results never widen (F-03) | None | `integration/test_typesense_live.py` |
| SRCH-04 | Fallback search | PostgreSQL FTS with a pending Public dataset | Integration | P1 | Pending dataset excluded, matching the Typesense path (F-06; confirm intent) | None | `integration/test_search_fts.py` |
| SRCH-05 | Filters | Tags, topics, and start date sent without an end date | Unit | P1 | Each filter present in the Typesense `filter_by`; currently dropped (F-05) | None | `unit/test_typesense_filter.py` |
| SRCH-06 | Fallback | Typesense configured but unreachable | Unit | P1 | Falls back to PostgreSQL; same response shape | None | `unit/test_search_service.py` |
| SRCH-07 | Index sync | Approve, edit, delete dataset; delete file | Integration | P1 | Typesense documents created, updated, removed accordingly | None | `integration/test_search_sync.py` |
| SRCH-08 | Index triggers | Insert, update, delete on `datasets` and `files` | Integration | P1 | `global_search_index` rows follow, as described in `docs/search.md` | None | `integration/test_search_fts.py` |
| SRCH-09 | Token cleaning | `_safe_typesense_token` with backticks, backslashes, 200 characters | Unit | P2 | Characters removed; truncated to 120 | None | `unit/test_typesense_filter.py` |
| SRCH-10 | Search API | Invalid API key | API | P3 | 404 "Invalid API key" (current behaviour) | None | `api/test_search_api.py` |
| SRCH-11 | Search API | `limit` 0 and 101, negative `offset` | API | P3 | 422 | None | `api/test_search_api.py` |
| SRCH-12 | Search API | Query terms containing characters removed by `sanitize_input` | API | P3 | Characterisation of results for quoted and ampersand terms | None | `api/test_search_api.py` |
| SRCH-13 | Search API | Anonymous search with organisation and date filters | API | P2 | Only approved Public datasets of that organisation within the date window | None | `api/test_search_api.py` |

## TAG and STAT: tags and statistics

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| TAG-01 | Tags | `/tags/suggest`, `/tags`, `/topics` anonymously and signed in | API | P3 | 200 with lists; no restricted dataset counts leaked to anonymous callers (to confirm against `TagService`) | None | `api/test_tags.py` |
| STAT-01 | Statistics | `/homepage_stats` before and after a dataset is approved or deleted | API | P2 | Counts only Public approved datasets; cache invalidated after changes | None | `api/test_stats.py` |

## JOB: Celery tasks

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| JOB-01 | Email | Each of the seven email tasks with a dataset title or name containing HTML | Unit | P1 | Correct template; user values escaped in the HTML body | None | `tasks/test_email_tasks.py` |
| JOB-02 | Email | Brevo error on every attempt | Unit | P1 | Retries up to `CELERY_TASK_MAX_RETRIES`, then one message routed to `dead_letter`; no re-routing from `dead_letter` | None | `tasks/test_email_tasks.py` |
| JOB-03 | Email | Log output of verification and reset tasks | Unit | P1 | No raw token in any log line | None | `tasks/test_email_tasks.py` |
| JOB-04 | Routing | Task routes and beat schedule | Unit | P3 | `email.*` to `email`, `cpu.*` to `cpu`; two hourly beat entries | None | `tasks/test_celery_config.py` |
| JOB-05 | Conversion | Success, failure, GDAL missing | Unit | P2 | Record `available`, `failed`, clear error | `test_conversion_guards.py`, `test_raster_worker.py` (partial) | `tasks/test_cpu_tasks.py` |
| JOB-06 | Clean-up | `cleanup_orphaned_uploads` with `AUTO_REMOVE_ORPHANED_UPLOADS` off and with `ORPHANED_UPLOAD_EXPIRY_HOURS` boundaries | Unit | P2 | Nothing removed when off; boundary respected | `test_orphan_cleanup.py` (service only) | `tasks/test_cpu_tasks.py` |
| JOB-07 | Conversion | Same `convert_file` message delivered twice (late acknowledgement) | Unit | P2 | Second run does not create a second converted object | None | `tasks/test_cpu_tasks.py` |

## DB: migrations and constraints

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| DB-01 | Migrations | `alembic upgrade head` on empty PostgreSQL 17; downgrade to base; upgrade again | Integration | P1 | All steps succeed | None | `integration/test_migrations.py` |
| DB-02 | Migrations | Models compared with the migrated schema | Integration | P1 | No differences reported by Alembic autogenerate | None | `integration/test_migrations.py` |
| DB-03 | Constraints | Foreign-key delete rules listed in `TEST_AUDIT.md` Section 5 | Integration | P1 | Each rule behaves as declared | None | `integration/test_db_constraints.py` |
| DB-04 | Constraints | Duplicate `users.email`, `users.apikey`, `files.file_key`, `tags.tag_name`, `organizations.name`, owner pair | Integration | P2 | Integrity error for each | None | `integration/test_db_constraints.py` |
| DB-05 | Migrations | Data step in `20261102_raster_georef` on sample rows | Integration | P2 | Rows updated as the migration describes | None | `integration/test_migrations.py` |
| DB-06 | Safety | Integration fixtures pointed at a non-test database | Unit | P0 | Fixture refuses to connect (see SEC-03) | None | `integration/conftest.py` |

## FE: frontend components

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| FE-01 | Datasets page | Pagination tests that look for a "Next" button | Component | P1 | Updated to the current pagination control; all pass | `datasets.test.js` (4 failing) | Existing |
| FE-02 | Dataset page | Controls shown for each privilege flag (`approval`, `manage_owners`, `edit`, `add_file`) and for a 403 pending response | Component | P0 | Each control appears only with its flag; pending message shown on 403 | None | `pages/__tests__/datasetInfo.privileges.test.js` |
| FE-03 | Dataset page | Approve: confirm, request, reload; API error | Component | P1 | `PUT` sent once; error message shown | None | `pages/__tests__/datasetInfo.approve.test.js` |
| FE-04 | Dataset page | Delete dataset and delete file with confirmation; API error | Component | P1 | Requests sent only after confirmation; error shown | None | `pages/__tests__/datasetInfo.delete.test.js` |
| FE-05 | Dataset page | Owners modal: add, remove, creator row without remove control | Component | P1 | Correct requests; creator not removable | None | `pages/__tests__/datasetInfo.owners.test.js` |
| FE-06 | Approvals page | Users section only when `users` key present; approve with selected role; reject; dataset row navigation; empty state | Component | P1 | As documented in `docs/access_control.md` | None | `pages/__tests__/approvals.test.js` |
| FE-07 | Navigation | Approvals link for role 0, 1, 2 | Component | P2 | Shown only when role above 0 | None | `components/__tests__/siteNavbar.test.js` |
| FE-08 | Route guard | Unverified user opens `/create-dataset`, `/add-file`, `/approvals` | Component | P1 | Blocked by `RequireOrgApproval` | None | `components/__tests__/requireOrgApproval.test.js` |
| FE-09 | Search page | Query, organisation, date, tag, and topic filters; facets; empty and error states | Component | P1 | Request parameters match the controls; states rendered | None | `pages/__tests__/search.test.js` |
| FE-10 | File preview | Status polling while processing; failure; viewer chosen from payload | Component | P1 | Polls until available or failed; correct viewer | None | `pages/__tests__/filePreview.test.js` |
| FE-11 | Table and chart viewer | Column pickers and chart request body | Component | P2 | Request body uses the chosen columns | None | `components/visualize/__tests__/TableChartViewer.test.js` |
| FE-12 | Account pages | Reset password, verify email, change password, forgot password, complete profile: success, invalid token, API error | Component | P1 | Correct requests and messages | None | `pages/__tests__/accountFlows.test.js` |
| FE-13 | Organisation page | Member edit modal for pending and verified members | Component | P2 | Approve and Reject for pending; Change and Delete for verified | `organization.permissions.test.js` (partial) | Existing, extended |
| FE-14 | Create dataset | Job creation, per-file upload, completion, one file failing | Component | P1 | Remaining files complete; failure shown per file | `createDataset.optional.test.js`, `s3Upload.test.js` (partial) | `pages/__tests__/createDataset.flow.test.js` |
| FE-15 | Auth context | `/auth/me` returns 401 | Component | P2 | Stored user cleared; signed-out state | None | `contexts/__tests__/authContext.test.js` |

## E2E: end-to-end journeys

| Test ID | Module | Scenario | Test Type | Priority | Expected Result | Existing Test | Proposed Test File |
|---|---|---|---|---|---|---|---|
| E2E-01 | Onboarding | Sign up, admin approves with a role, member signs in and sees "Create dataset" | E2E | P1 | Journey completes | None | `tests/onboarding.spec.ts` |
| E2E-02 | Publishing | Create a dataset with a small CSV and a file above 64 MiB, submit, approver approves, anonymous visitor finds it in listing and search | E2E | P0 | Journey completes; multipart path used for the large file | None | `tests/publish.spec.ts` |
| E2E-03 | Access control | Organisation-level dataset viewed by another organisation's member and by an anonymous visitor through listing, search, dataset page, and download | E2E | P0 | Not visible anywhere | None | `tests/access-control.spec.ts` |
| E2E-04 | Preview | CSV as table and chart, GeoTIFF on the map, PDF | E2E | P1 | Each renders | None | `tests/preview.spec.ts` |
| E2E-05 | Deletion | Delete a file, then the dataset | E2E | P1 | No longer downloadable or searchable | None | `tests/delete.spec.ts` |
| E2E-06 | Password reset | Request reset, open link from captured email, set new password, sign in | E2E | P2 | Journey completes | None | `tests/password-reset.spec.ts` |
| E2E-07 | Google sign-in | Real Google sign-in | E2E | P3 | Excluded from E2E; covered by AUTH-22 to AUTH-25 with mocked Google endpoints | None | Not planned |
