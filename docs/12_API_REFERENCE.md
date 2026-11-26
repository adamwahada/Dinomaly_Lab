# API Reference

Every HTTP endpoint the FastAPI backend exposes under `/api`: conventions, authentication, request and response shapes,
handlers, frontend callers and status.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status labels follow the [status labels](README.md#status-labels). Evidence IDs point to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md). How the API fits into the system is in
[04_SYSTEM_ARCHITECTURE.md](04_SYSTEM_ARCHITECTURE.md); which feature uses which endpoint is in
[03_FEATURES_AND_WORKFLOWS.md](03_FEATURES_AND_WORKFLOWS.md) and [inventory/feature_code_mapping.md](inventory/feature_code_mapping.md).

---

## 1. Overview

| Fact | Value | Evidence |
|---|---|---|
| Endpoints | **96** method + path pairs in 16 routers in the deployed `v3` (90 in `v1`, 89 in `v2`: `GET /api/people` was removed, then 7 routes for editing dataset images were added, §3.17), plus a catch-all router (`/api/{path}` for GET, POST, PATCH, DELETE) = 100 pairs | route table counted in the `v2` image (2026-11-08); decorators in [`backend/app/api/routes/`](../backend/app/api/routes/) |
| Assembly | [`api/router.py:14-15`](../backend/app/api/router.py#L14-L15) includes the routers in this order: health, auth, users, clients, assets, logs, dataset_images, datasets, uploads, training, queue, evaluations, sessions, checkpoints, visualizations, events, fallback (fallback must stay last) | source |
| Mounting | `app.include_router(api_router)` in [`main.py:204`](../backend/app/main.py#L204); no path prefix is added there, every router carries its own `/api...` prefix | source |
| OpenAPI / Swagger / ReDoc | **Disabled** (`docs_url=None, redoc_url=None, openapi_url=None`, [`main.py:184`](../backend/app/main.py#L184)). This document is the only API description | source |
| Transport | Browser → nginx proxy (TLS, host port 8091) → backend `http://backend:8000`. nginx forwards `Host`, `X-Forwarded-Proto: https`, `X-Forwarded-For` ([`nginx.conf:41-43`](../deploy/proxy/nginx.conf#L41-L43)) | VERIFIED (production config identical to repo, evidence INF-*) |
| Online inference | **None.** No endpoint scores a single uploaded image; evaluation and visualisation are queued batch jobs on stored datasets | evidence API-05 |
| Client | The React SPA only, via [`frontend/src/api/client.ts`](../frontend/src/api/client.ts) (`credentials: "same-origin"`, line 48). No other API consumer exists in the repository | CODE VERIFIED |

### 1.1 Routing through nginx

nginx has dedicated `location` blocks that change limits for some endpoints ([`deploy/proxy/nginx.conf`](../deploy/proxy/nginx.conf)):

| nginx location | Endpoints | Body limit | Read timeout | Other |
|---|---|---|---|---|
| `~ ^/api/datasets/upload/[0-9a-f]{16}/file$` (L37) | upload one file | 4 GB | 900 s | streamed |
| `= /api/events` (L52) | SSE stream | – | 1 h | `proxy_buffering off` |
| `= /api/checkpoints/download` (L67) | checkpoint download | – | 900 s | `proxy_buffering off` |
| `~ ^/api/(split\|datasets/(clone\|convert\|merge))$` (L80) | long dataset operations | 1 MB | 900 s | |
| `/api/` (L89) | everything else | 1 MB | 300 s | |

---

## 2. Common conventions

### 2.1 Authentication and guards

Authentication is a server-side session behind an HttpOnly cookie. There are no API keys, bearer tokens, JWT or OAuth
(see [10_SECURITY_AND_TECHNICAL_DEBT.md](10_SECURITY_AND_TECHNICAL_DEBT.md) for the security assessment).

* **Cookie:** `dinomaly_session`, set by `POST /api/auth/login` as
  `dinomaly_session=<token>; Path=/; [Max-Age=<session_max_age_days in s>;] HttpOnly; Secure; SameSite=Strict`
  ([`auth.py:20-23`](../backend/app/api/routes/auth.py#L20-L23)). `Max-Age` is set only when `remember` is true;
  otherwise the cookie ends with the browser. Only an HMAC-SHA256 hash of the token is stored in the database
  ([`auth_service.py:63-64`](../backend/app/services/auth_service.py#L63-L64)).
* **Session lifetime (production YAML, VERIFIED):** at most 7 days after sign-in (`auth.session_max_age_days`), ended
  after 3 days unused (`auth.session_idle_days`).
* **Guards.** Every `/api` route declares exactly one guard dependency from
  [`api/dependencies.py`](../backend/app/api/dependencies.py). At start-up
  [`check_route_guards`](../backend/app/main.py#L52-L74) refuses to start the app if a route has no guard, or if a
  route using a method other than GET/HEAD lacks an `acting_*` (same-origin) guard. Only the three `PUBLIC_ROUTES`
  ([`main.py:49`](../backend/app/main.py#L49)) are exempt.

| Guard (this document's short name) | Function | Who passes | Refusal |
|---|---|---|---|
| **public** | – (listed in `PUBLIC_ROUTES`) | anyone | – |
| **session** | `session_user` ([L67](../backend/app/api/dependencies.py#L67)) | any signed-in account, *including* one that must still replace a temporary password | 401 `NOT_SIGNED_IN` |
| **user** | `current_user` ([L73](../backend/app/api/dependencies.py#L73)) | signed-in account without a pending password change | 401 `NOT_SIGNED_IN`, 403 `PASSWORD_CHANGE_REQUIRED` |
| **admin** | `require_admin` ([L82](../backend/app/api/dependencies.py#L82)) | as **user**, and `isAdmin` | + 403 `ADMIN_ONLY` |
| **acting session / acting user / acting admin** | `acting_session_user`, `acting_user`, `acting_admin` ([L89-101](../backend/app/api/dependencies.py#L89-L101)) | as above, **and** the request is same-origin | + 403 "Cross-origin requests are not allowed." |

**Origin check** ([`same_origin`, L37-43](../backend/app/api/dependencies.py#L37-L43)): the `Origin` header must be
present and equal `<scheme>://<Host>`, where the scheme is `https` when the request arrived over HTTPS (directly or via a
trusted proxy forwarding `X-Forwarded-Proto`). A request without `Origin` is refused. Together with `SameSite=Strict`
this is the CSRF protection.

### 2.2 Project scoping and access restrictions

* Every dataset, checkpoint, session, training, evaluation, visualisation, upload and log route names a project
  (`project_id` in the query or JSON body, or `{project_id}` in the path). It is resolved by
  [`scope()`](../backend/app/api/project_scope.py#L23-L25) → `ProjectService.scope`
  ([`project_service.py:346`](../backend/app/services/project_service.py#L346)); the services then only see that
  project's folders.
* Errors from `scope`: 400 `PROJECT_REQUIRED` (missing or not a number), 404 (unknown project), 403 `ACCESS_DENIED`
  (the account is denied this project or its client), and, for routes that create new assets (`new_assets=True`),
  409 `PROJECT_ARCHIVED` when the project or its client is archived.
* **Access model:** by default every account may use every project. An administrator can deny whole clients or single
  projects per account (`PUT /api/admin/users/{id}/access`). Denied clients/projects are left out of lists and refused by
  id ([`api/access.py`](../backend/app/api/access.py)). Queue, GPU and job responses are *masked* for restricted
  accounts: other projects' waiting jobs and running job are removed, and dataset names of other projects' GPU processes
  become `"another project"` (`visible_snapshot`, `mask_gpu_report`, [L33-86](../backend/app/api/access.py#L33-L86)).
* Whole-queue actions (reorder, freeze, unfreeze) need an **unrestricted** account (403 `ACCESS_DENIED` otherwise,
  [`require_unrestricted`, L21-25](../backend/app/api/access.py#L21-L25)).

### 2.3 Request bodies

* JSON bodies are read by [`json_object`](../backend/app/api/dependencies.py#L108-L118): at most **64 KiB**
  (`MAX_BODY_BYTES`), must be a JSON object; an empty body counts as `{}`. Violations → 400.
* Most bodies are **not** declared as Pydantic models in the route signature: handlers read fields from the dict, and a
  few use small Pydantic classes with `from_payload()` constructors
  ([`schemas/auth.py`](../backend/app/schemas/auth.py), [`schemas/projects.py`](../backend/app/schemas/projects.py)).
  Field names in this document are taken from those readers.
* Field names are mixed case by history: account fields are camelCase (`isAdmin`, `newPassword`), everything else is
  snake_case (`project_id`, `batch_size`).
* The only non-JSON request body is the upload file (`application/octet-stream`).

### 2.4 Error format

All errors are JSON: `{"error": "<human-readable message>", "code": "<STABLE_CODE>"?, ...extra}`
([`api/errors.py`](../backend/app/api/errors.py)).

| Source | Status | Body |
|---|---|---|
| `ApiError` raised by routes/guards | as raised | `{"error", ...extra}` (e.g. `code`, `gpu`) |
| `AccountError`, `ProjectError` from services | as raised | `{"error", "code"}` |
| `ValueError`, `LookupError`, `OSError`, `TypeError`, `RuntimeError`, `ArithmeticError` (anything unhandled of these kinds) | **400** | `{"error": str(exception)}` — the raw exception text reaches the client (listed as a low finding in [10_SECURITY_AND_TECHNICAL_DEBT.md](10_SECURITY_AND_TECHNICAL_DEBT.md)) |
| FastAPI path-parameter validation (e.g. non-integer `{user_id}`) | 422 | FastAPI default body (`{"detail": [...]}`) — not converted to the `error` shape |
| Unknown `/api` path (catch-all) | 401 signed out / 404 signed in | `{"error": "Not found"}` |

Frequently used codes: `NOT_SIGNED_IN`, `PASSWORD_CHANGE_REQUIRED`, `ADMIN_ONLY`, `ACCESS_DENIED`, `PROJECT_REQUIRED`,
`PROJECT_ARCHIVED`, `BAD_CREDENTIALS`, `ACCOUNT_DISABLED`, `TOO_MANY_ATTEMPTS`, `IN_USE`, `DATASET_BUSY`,
`PROJECT_HAS_ASSETS`, `DOES_NOT_FIT`, `CHECKPOINT_NOT_FOUND`, `FOLDER_NOT_FOUND`. The frontend reacts to 401 (redirect to
`/login`) and `PASSWORD_CHANGE_REQUIRED` (password dialog) in [`client.ts:54-67`](../frontend/src/api/client.ts#L54-L67).

### 2.5 Response headers

Added to every response by the `security_headers` middleware ([`main.py:187-195`](../backend/app/main.py#L187-L195)) unless
the route set them: `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
`X-Frame-Options: DENY`, a restrictive `Content-Security-Policy`, and `Strict-Transport-Security: max-age=31536000` on
HTTPS. Image and download endpoints override `Cache-Control` (noted per endpoint).

### 2.6 Login rate limiting

[`AuthService.login`](../backend/app/services/auth_service.py#L66-L100): failures are counted per key
`"<client IP>|<normalised e-mail>"` in the `login_failures` table. After `auth.login_max_failures` failures within
`auth.login_window_seconds` the login answers **429 `TOO_MANY_ATTEMPTS`** with the remaining minutes in the message.
Production YAML (VERIFIED): **5 failures per 300 s**. Unknown e-mails are verified against a dummy hash so the response
time does not reveal whether an account exists. A success clears that key's failures. The client IP is the real browser IP
because uvicorn trusts `X-Forwarded-For` only from `server.trusted_proxies` (the Compose subnet) — see
[07_CONFIGURATION_AND_ENVIRONMENT.md](07_CONFIGURATION_AND_ENVIRONMENT.md).

### 2.7 Side effects of GET requests

`GET /api/job`, `GET /api/checkpoint`, `GET /api/sessions` (via `QueueService.current_job`) and `GET /api/evaluation`
take the queue row lock and can mark a dead job as failed and start the next waiting one
([`queue_service.py:273-283`](../backend/app/services/queue_service.py#L273-L283)) — evidence API-04. This is intentional
(the UI polls them) but means these GETs are not read-only.

### 2.8 Live updates trigger

The `PokeAfterChanges` middleware ([`main.py:102-128`](../backend/app/main.py#L102-L128)) wakes the change watcher after
every successful (2xx/3xx) non-GET `/api/` request, so other browsers receive the change on `GET /api/events` within
moments. See §3.15.

---

## 3. Endpoints by router

Column legend: **Guard** per §2.1; **Scope** = project scoping per §2.2 (`scope` = existing project, `scope+new` = also
refuses archived projects); **Handler** = decorator line; **Frontend** = the file that calls it (paths relative to
`frontend/src/`). Unless a row says otherwise the status is **CODE VERIFIED** (traced from the frontend call through the
route to the service). Endpoints with production log or data evidence are noted in
[08_PRODUCTION_DEPLOYMENT.md](08_PRODUCTION_DEPLOYMENT.md).

### 3.1 Health — [`routes/health.py`](../backend/app/api/routes/health.py), prefix `/api/health`

| Method | Path | Purpose | Guard | Response | Handler | Frontend | Status |
|---|---|---|---|---|---|---|---|
| GET | `/api/health/live` | process is up | public | `{"status": "ok"}` | [L13](../backend/app/api/routes/health.py#L13) | none | CODE VERIFIED; no consumer in the repository (available for external supervisors) |
| GET | `/api/health/ready` | DB reachable and data root present | public | 200 `{"status": "ready", "checks": {"database": "ok", "data_root": "ok"}}`; **503** `{"status": "not_ready", "checks": {...: "unavailable"\|"missing"}}` | [L18](../backend/app/api/routes/health.py#L18) | none | VERIFIED — used by the backend container healthcheck ([`Dockerfile.backend:34`](../deploy/Dockerfile.backend#L34)); answers 200 in production |

### 3.2 Auth (own account) — [`routes/auth.py`](../backend/app/api/routes/auth.py), prefix `/api/auth`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend |
|---|---|---|---|---|---|---|---|
| POST | `/api/auth/login` | sign in | public (but HTTPS + same-origin enforced in the handler) | `{"email", "password", "remember"?: bool = true}` (`username` accepted as an alias of `email`) | `{"user": User}` + `Set-Cookie` | [L26](../backend/app/api/routes/auth.py#L26) | `pages/LoginPage.tsx` |
| POST | `/api/auth/logout` | end this session | acting session | – | `{"ok": true}` + clearing `Set-Cookie` | [L44](../backend/app/api/routes/auth.py#L44) | `app/auth.tsx` |
| GET | `/api/auth/me` | who am I | session | – | `{"user": User}` | [L50](../backend/app/api/routes/auth.py#L50) | `app/auth.tsx` |
| POST | `/api/auth/password` | change own password (also the forced first change) | acting session | `{"currentPassword", "newPassword", "confirmPassword"}` | `{"user": User}`; other sessions of the account are ended, this one is kept | [L55](../backend/app/api/routes/auth.py#L55) | `components/PasswordForms.tsx` |
| GET | `/api/auth/sessions` | own active sign-ins | user | – | `{"sessions": [{"id", "createdAt", "lastSeenAt", "expiresAt", "ip", "userAgent", "persistent", "current"}]}` | [L64](../backend/app/api/routes/auth.py#L64) | `pages/AccountPage.tsx` |
| DELETE | `/api/auth/sessions/{session_id}` | sign out one of own sessions | acting user | path `session_id: int` | `{"ok": true}` | [L69](../backend/app/api/routes/auth.py#L69) | `pages/AccountPage.tsx` |

**`User` object** ([`account_service.public_user`, L57-68](../backend/app/services/account_service.py#L57-L68)):
`{"id", "email", "name", "isAdmin", "isActive", "mustChangePassword", "createdAt", "lastLoginAt"}` — never a password or
hash.

**Login errors:** 400 (bad JSON), **426** "Sign-in is available only over HTTPS." (request did not arrive over HTTPS),
403 cross-origin, 401 `BAD_CREDENTIALS`, 403 `ACCOUNT_DISABLED`, 429 `TOO_MANY_ATTEMPTS` (§2.6).
**Password change errors:** 400 `WEAK_PASSWORD`, 400 `WRONG_PASSWORD`, 400 `PASSWORD_MISMATCH`
([`account_service.py:75,187,195`](../backend/app/services/account_service.py#L187)).

### 3.3 Users and access administration — [`routes/users.py`](../backend/app/api/routes/users.py), prefix `/api`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend | Status |
|---|---|---|---|---|---|---|---|---|
| GET | `/api/people` | names for "created by" labels, deleted accounts included | user | – | `{"people": [...]}` | was `users.py:14` at 3c53ae3 | **none** | **DEAD CODE** (no caller anywhere; evidence API-02): removed 2026-11-08, live since image v2 (code not yet committed) |
| GET | `/api/admin/users` | list accounts | admin | – | `{"users": [User]}` | [L14](../backend/app/api/routes/users.py#L14) | `pages/UsersPage.tsx` | |
| POST | `/api/admin/users` | create an account (temporary password) | acting admin | `{"email", "password", "name", "isAdmin"?: bool}` | **201** `{"user": User}` (`mustChangePassword: true`) | [L19](../backend/app/api/routes/users.py#L19) | `pages/UsersPage.tsx` | 403 `USER_CREATION_DISABLED` when switched off in settings; 409 `EMAIL_TAKEN`, `NAME_TAKEN`; 400 `WEAK_PASSWORD` |
| PATCH | `/api/admin/users/{user_id}` | edit e-mail, name, active, admin | acting admin | any of `{"email", "name", "isActive", "isAdmin"}` (booleans must be real booleans) | `{"user": User}` | [L29](../backend/app/api/routes/users.py#L29) | `pages/UsersPage.tsx` | 409 `LAST_ADMIN` (only active administrator), `SELF_BAN` (disabling yourself), `EMAIL_TAKEN`, `NAME_TAKEN` |
| POST | `/api/admin/users/{user_id}/password` | set a temporary password | acting admin | `{"password"}` | `{"user": User}` | [L38](../backend/app/api/routes/users.py#L38) | `pages/UsersPage.tsx` | |
| DELETE | `/api/admin/users/{user_id}` | delete an account | acting admin | – | `{"ok": true}` | [L45](../backend/app/api/routes/users.py#L45) | `pages/UsersPage.tsx` | soft delete (row kept, e-mail freed); 409 `SELF_DELETE`, `LAST_ADMIN` |
| GET | `/api/admin/settings` | platform settings | admin | – | `{"userCreationEnabled": bool}` | [L51](../backend/app/api/routes/users.py#L51) | `pages/UsersPage.tsx` | |
| PATCH | `/api/admin/settings` | change settings | acting admin | `{"userCreationEnabled"?: bool}` | `{"userCreationEnabled": bool}` | [L56](../backend/app/api/routes/users.py#L56) | `pages/UsersPage.tsx` | |
| GET | `/api/admin/access` | per-account count of denied clients/projects | admin | – | `{"access": {"<user id>": counts}}` (accounts without denials absent) | [L68](../backend/app/api/routes/users.py#L68) | `pages/UsersPage.tsx` | |
| GET | `/api/admin/users/{user_id}/access` | access matrix of one account | admin | – | clients × projects matrix from `AccessService.matrix` | [L74](../backend/app/api/routes/users.py#L74) | `components/AccessDialog.tsx` | |
| PUT | `/api/admin/users/{user_id}/access` | replace the account's denials | acting admin | `{"deniedClients": [int], "deniedProjects": [int]}` | the updated matrix | [L79](../backend/app/api/routes/users.py#L79) | `components/AccessDialog.tsx` | the only PUT in the API |

### 3.4 Clients, projects and run history — [`routes/clients.py`](../backend/app/api/routes/clients.py), prefix `/api`

Record bodies (create and update) are read by `RecordInput`
([`schemas/projects.py:58-69`](../backend/app/schemas/projects.py#L58-L69)): `name` (required on create, ≤ 120
characters, whitespace collapsed), `description` (≤ 4000, `""` clears), `status` (`active` | `archived`), `metadata`
(JSON object ≤ 16 KiB). List filters: `q` (text search), `status` (`active` | `archived` | `all`/empty).

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend | Status |
|---|---|---|---|---|---|---|---|---|
| GET | `/api/clients` | list visible clients | user | query `q`, `status` | `{"clients": [...]}` | [L42](../backend/app/api/routes/clients.py#L42) | `pages/ClientsPage.tsx`, `pages/ProjectPage.tsx`, `components/RecordModals.tsx` | |
| POST | `/api/clients` | create a client | acting user | record body | **201** `{"client"}` | [L47](../backend/app/api/routes/clients.py#L47) | `components/RecordModals.tsx` | |
| GET | `/api/clients/{client_id}` | client detail | user | – | `{"client"}` | [L53](../backend/app/api/routes/clients.py#L53) | `pages/ClientsPage.tsx` | |
| PATCH | `/api/clients/{client_id}` | edit | acting user | record body (partial) | `{"client"}` | [L58](../backend/app/api/routes/clients.py#L58) | `components/RecordModals.tsx` | |
| POST | `/api/clients/{client_id}/archive` | archive | acting user | – | `{"client"}` | [L64](../backend/app/api/routes/clients.py#L64) | `pages/ClientsPage.tsx` | |
| POST | `/api/clients/{client_id}/reactivate` | reactivate | acting user | – | `{"client"}` | [L70](../backend/app/api/routes/clients.py#L70) | `pages/ClientsPage.tsx` | |
| DELETE | `/api/clients/{client_id}` | delete a client **without projects** | acting admin | – | `{"ok": true}` | [L76](../backend/app/api/routes/clients.py#L76) | `pages/ClientsPage.tsx` | |
| GET | `/api/projects` | list visible projects | user | query `client_id`, `q`, `status`, `accepting=1` (only projects that can take new assets) | `{"projects": [...]}` | [L86](../backend/app/api/routes/clients.py#L86) | `app/project.tsx`, `pages/QueuePage.tsx`, `components/RecordModals.tsx` | |
| POST | `/api/projects` | create a project | acting user | record body + `client_id` (or `clientId`) | **201** `{"project"}` | [L96](../backend/app/api/routes/clients.py#L96) | `components/RecordModals.tsx` | creates the project folders under the data root |
| POST | `/api/clients/{client_id}/projects` | create a project under a client | acting user | record body | **201** `{"project"}` | [L104](../backend/app/api/routes/clients.py#L104) | **none** | **tests only** (`tests/backend/test_clients_projects.py`, `test_access.py`; evidence API-03) — duplicate of `POST /api/projects` |
| GET | `/api/projects/{project_id}` | project detail | user | – | `{"project"}` | [L111](../backend/app/api/routes/clients.py#L111) | `app/project.tsx` | |
| PATCH | `/api/projects/{project_id}` | edit | acting user | record body (partial) | `{"project"}` | [L116](../backend/app/api/routes/clients.py#L116) | `components/RecordModals.tsx` | |
| POST | `/api/projects/{project_id}/archive` | archive | acting user | – | `{"project"}` | [L122](../backend/app/api/routes/clients.py#L122) | `pages/ProjectPage.tsx`, `pages/ClientsPage.tsx` | |
| POST | `/api/projects/{project_id}/reactivate` | reactivate | acting user | – | `{"project"}` | [L128](../backend/app/api/routes/clients.py#L128) | `pages/ProjectPage.tsx`, `pages/ClientsPage.tsx` | |
| DELETE | `/api/projects/{project_id}` | delete a project **and all its files** | acting admin | query `confirm` = the exact project name when it has data | `{"ok": true, ...deleted summary}` | [L134](../backend/app/api/routes/clients.py#L134) | `pages/ClientsPage.tsx` | 409 `PROJECT_HAS_ASSETS` without `confirm`; 409 `IN_USE` if a job uses it |
| GET | `/api/runs` | training and evaluation history, newest first | user | query `project_id`, `client_id` (both optional) | `{"runs": [TrainingRun], "evaluations": [EvaluationRun]}` (restricted accounts: other projects removed) | [L143](../backend/app/api/routes/clients.py#L143) | `pages/ProjectPage.tsx` | |

`TrainingRun` = the queue job summary ([`queue_service.py:98-124`](../backend/app/services/queue_service.py#L98-L124):
`id, project, status, created_at, created_by, dataset_path, dataset, backbone, family, size, requested_checkpoint_name,
checkpoint_name, total_iters, batch_size, image_size, crop_size, lc, input_mode, dropout, loose_ratio, seed, workers,
config`) plus `started_at, finished_at, error, experiment_dir, checkpoint_saved`
([L490-497](../backend/app/services/queue_service.py#L490-L497)).

### 3.5 Asset deletion and renaming — [`routes/assets.py`](../backend/app/api/routes/assets.py), prefix `/api/projects/{project_id}`

All **acting admin** + `scope`. Deleting is permanent. Anything used by a waiting or running job is refused with 409
`IN_USE`; a dataset with another operation in progress gives 409 `DATASET_BUSY`
([`asset_service.py`](../backend/app/services/asset_service.py)). Frontend: deletions through
`lib/useAssetDelete.tsx` (called from `DatasetsPage`, `CheckpointsPage`, `SessionsPage`, `ProjectPage`), renames through
`components/RenameDialog.tsx`.

| Method | Path | Purpose | Request | Response | Handler |
|---|---|---|---|---|---|
| DELETE | `.../datasets/{name}` | delete a dataset folder | – | `{"ok": true, ...}` | [L22](../backend/app/api/routes/assets.py#L22) |
| DELETE | `.../checkpoints/{name}` | delete a checkpoint (`.pth` + sidecar + its evaluations) | – | `{"ok": true, ...}` | [L27](../backend/app/api/routes/assets.py#L27) |
| DELETE | `.../sessions/{name}` | delete a training session (experiment folder) | – | `{"ok": true, ...}` | [L32](../backend/app/api/routes/assets.py#L32) |
| DELETE | `.../runs/{job_id}` | delete a finished training record | – | `{"ok": true, ...}` | [L37](../backend/app/api/routes/assets.py#L37) |
| DELETE | `.../evaluations/{evaluation_id}` | delete an evaluation record | path `evaluation_id: int` | `{"ok": true, ...}` | [L42](../backend/app/api/routes/assets.py#L42) |
| POST | `.../datasets/{name}/rename` | rename a dataset; runs, sessions, checkpoint details and evaluations that name it follow | `{"new_name"}` | `{"ok": true, ...}` | [L48](../backend/app/api/routes/assets.py#L48) |
| POST | `.../checkpoints/{name}/rename` | rename a checkpoint; runs, sessions and evaluations follow | `{"new_name"}` | `{"ok": true, ...}` | [L56](../backend/app/api/routes/assets.py#L56) |

### 3.6 Logs — [`routes/logs.py`](../backend/app/api/routes/logs.py), prefix `/api/projects/{project_id}`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend |
|---|---|---|---|---|---|---|---|
| GET | `.../runs/{job_id}/log` | end of a training log | user + scope | query `download=1` for the whole file | `{"name", ...tail}` or the file (`text/plain`, attachment) | [L20](../backend/app/api/routes/logs.py#L20) | `components/LogDialog.tsx` |
| GET | `.../evaluations/{evaluation_id}/log` | end of an evaluation/visualisation log | user + scope | query `download=1` | as above | [L27](../backend/app/api/routes/logs.py#L27) | `components/LogDialog.tsx` |

### 3.7 Datasets — [`routes/datasets.py`](../backend/app/api/routes/datasets.py), prefix `/api`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend |
|---|---|---|---|---|---|---|---|
| GET | `/api/browse` | list a folder of the project's datasets (or the anomaly review view) | user + scope | query `project_id`, `path`, `review=anomalies` | folder listing + `project` | [L15](../backend/app/api/routes/datasets.py#L15) | `pages/DatasetsPage.tsx` |
| GET | `/api/ready` | datasets with a usable train/test layout | user + scope | query `project_id` | `{"project", "datasets": [...]}` | [L28](../backend/app/api/routes/datasets.py#L28) | `pages/TrainPage.tsx`, `pages/CheckpointsPage.tsx` |
| GET | `/api/dataset-image` | WebP preview of an image (or its mask) | user + scope | query `project_id`, `path`, `mask` | `image/webp`, `Cache-Control: private, max-age=86400` | [L34](../backend/app/api/routes/datasets.py#L34) | `pages/DatasetsPage.tsx` |
| POST | `/api/split` | split a source folder into an MVTec-style train/test dataset | acting user + scope+new | `{"project_id", "source", "destination_name", "train_percent", "seed"?: 1, "good_folder"?, "bad_folder"?, "replace_original"?}` | split summary | [L44](../backend/app/api/routes/datasets.py#L44) | `components/SplitDialog.tsx` |
| POST | `/api/datasets/clone` | independent copy of a dataset | acting user + scope+new | `{"project_id", "source", "name"}` | `{"ok": true, ...}` | [L57](../backend/app/api/routes/datasets.py#L57) | `components/CloneDialog.tsx` |
| POST | `/api/datasets/convert` | colour-convert a **clone** in place | acting user + scope+new | `{"project_id", "name", "mode": "hsv"\|"hs"\|"lab_a"\|"hue"}` | `{"ok": true, ...}` | [L66](../backend/app/api/routes/datasets.py#L66) | `components/ConvertDialog.tsx` |
| POST | `/api/datasets/merge` | merge datasets of the same structure into a new one | acting user + scope+new | `{"project_id", "sources": [names], "name", "dry_run"?: bool}` | `{"ok": true, ...}` (merged and skipped sources with reasons) | [L75](../backend/app/api/routes/datasets.py#L75) | `components/MergeDialog.tsx` |

Notes: `replace_original: true` on split additionally requires an administrator (it deletes the original;
[L51-53](../backend/app/api/routes/datasets.py#L51-L53)). Split, clone, convert and merge run in a thread pool and can take
minutes (nginx allows 900 s). Dataset layouts are described in [05_MACHINE_LEARNING_PIPELINE.md](05_MACHINE_LEARNING_PIPELINE.md).

### 3.8 Uploads — [`routes/uploads.py`](../backend/app/api/routes/uploads.py), prefix `/api/datasets/upload`

Three-step protocol: start → one request per file → finish (or abort). All **acting user** + scope+new.

| Method | Path | Purpose | Request | Response | Handler | Frontend |
|---|---|---|---|---|---|---|
| POST | `/api/datasets/upload` | start an upload into a new dataset folder | `{"project_id", "name"}` | `{"upload_id": "<16 hex>", "limits": {"max_files", "max_total_bytes", "max_image_bytes", "max_json_bytes", "image_types"}}` | [L24](../backend/app/api/routes/uploads.py#L24) | `components/DatasetUpload.tsx` |
| POST | `/api/datasets/upload/{token}/file` | upload one file | query `project_id`, `path` (place in the dataset); **raw body**, `Content-Type: application/octet-stream` (else **415**) | per-file result | [L35](../backend/app/api/routes/uploads.py#L35) | `app/uploads.tsx` |
| POST | `/api/datasets/upload/{token}/finish` | finalise | `{"project_id"}` | `{"dataset": ...}` | [L47](../backend/app/api/routes/uploads.py#L47) | `app/uploads.tsx` |
| DELETE | `/api/datasets/upload/{token}` | abort and remove partial files | query `project_id` | `{"ok": true}` | [L54](../backend/app/api/routes/uploads.py#L54) | `app/uploads.tsx` |

Limits ([`upload_service.py:47-63`](../backend/app/services/upload_service.py#L47-L63)): 20 000 files, 4 GiB total,
40 MiB per image, 2 MiB per JSON manifest, 60 Mpx per image, images `.jpg .jpeg .png .bmp .tif .tiff .webp` (content
checked against the extension), path ≤ 400 characters, depth ≤ 8. The upload also refuses to start when the data disk has
less than **6 GiB** free after the upload (hardcoded `MIN_FREE_BYTES`,
[`upload_service.py:60`](../backend/app/services/upload_service.py#L60); see [06_DATABASE_AND_STORAGE.md](06_DATABASE_AND_STORAGE.md)).
The same limits are duplicated in nginx and the frontend (see [inventory/hardcoded_values.md](inventory/hardcoded_values.md)).

### 3.9 Training and GPU — [`routes/training.py`](../backend/app/api/routes/training.py), prefix `/api`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend |
|---|---|---|---|---|---|---|---|
| GET | `/api/defaults` | training options from the YAML, and the project's folders | user (+ scope when `project_id` given) | query `project_id`? | `{"defaults", "families", "sizes", "input_modes", "dataset_root", "checkpoint_root", "project"?}` | [L15](../backend/app/api/routes/training.py#L15) | `pages/TrainPage.tsx` |
| GET | `/api/training/estimate` | GPU memory a run needs, whether it fits, largest batch that fits | user | query `family`, `size`, `image_size`, `crop_size`, `batch_size` (YAML defaults when empty) | `{"backbone", ...fit_check}` | [L34](../backend/app/api/routes/training.py#L34) | `pages/TrainPage.tsx` |
| GET | `/api/gpu` | GPU status (nvidia-smi), processes, readiness | user | query `fresh=1` to bypass the cache | GPU report + `readiness` (masked for restricted accounts) | [L55](../backend/app/api/routes/training.py#L55) | `pages/TrainPage.tsx`, `pages/CheckpointsPage.tsx` |
| GET | `/api/job` | current training job and the queue | user | – | `{"job": Job\|null, "queue": QueueSnapshot}` | [L62](../backend/app/api/routes/training.py#L62) | `pages/TrainPage.tsx` |
| POST | `/api/train` | queue a training run | acting user + scope+new | TrainRequest (below) | `{"queued", "started", "job", "queue_job", "queue"}` | [L68](../backend/app/api/routes/training.py#L68) | `pages/TrainPage.tsx` |
| POST | `/api/stop` | stop the current training | acting user (+ access to its project) | `{}` | `{"job", "queue"}` | [L76](../backend/app/api/routes/training.py#L76) | `pages/TrainPage.tsx` |
| POST | `/api/delete` | stop the current run and delete its experiment folder | acting user (+ access to its project) | `{"experiment_dir"}` (must be the running job's folder) | `{"deleted", "job", "queue"}` | [L87](../backend/app/api/routes/training.py#L87) | `pages/TrainPage.tsx` |

**TrainRequest** (validated by `validate_run`,
[`training/execution/train.py`](../training/execution/train.py)): `project_id`, `dataset_path` (inside the project's
datasets), `family` (`dinov2reg` | `dinov3`, from YAML `training.families`), `size` (`small` | `base` | `large`),
`input_mode` (YAML `training.input_modes`), `lc` (layer grouping), `total_iters`, `batch_size`, `image_size`,
`crop_size` (both multiples of the patch size, crop ≤ image), `checkpoint_name`, and optional `dropout`, `loose_ratio`,
`seed`, `workers`. Missing values take the YAML defaults.

**Training errors:** 400 validation messages; 400 `DOES_NOT_FIT` when the measured GPU memory table says the settings
would run out of memory ([`queue_service.py:296-297`](../backend/app/services/queue_service.py#L296-L297)); 400
"DINOv3 large weights are not on this server…" ([`train.py:134-135`](../training/execution/train.py#L134-L135)).
**DINOv3 small is accepted by the API but fails in the worker at model load** (weight size mismatch; evidence ML-11,
see [05_MACHINE_LEARNING_PIPELINE.md](05_MACHINE_LEARNING_PIPELINE.md)).

**QueueSnapshot** ([`queue_service.py:250-261`](../backend/app/services/queue_service.py#L250-L261)):
`{"frozen", "updated_at", "jobs": [TrainingRun-like summaries], "active": {status, started_at, experiment_dir,
checkpoint_name, dataset_path, dataset, backbone, created_by, queue_job_id, project, progress, config}|null,
"readiness": {...}}`.

### 3.10 Queue — [`routes/queue.py`](../backend/app/api/routes/queue.py), prefix `/api/queue`

All return the (masked) QueueSnapshot. Frontend: `pages/QueuePage.tsx`.

| Method | Path | Purpose | Guard | Request | Handler |
|---|---|---|---|---|---|
| GET | `/api/queue` | waiting jobs, active job, readiness | user | – | [L25](../backend/app/api/routes/queue.py#L25) |
| POST | `/api/queue/reorder` | reorder waiting jobs | acting user, **unrestricted** | `{"job_ids": [ids]}` (alias `ids`) | [L30](../backend/app/api/routes/queue.py#L30) |
| POST | `/api/queue/cancel` | cancel a waiting job | acting user + access to the job's project | `{"id"}` | [L40](../backend/app/api/routes/queue.py#L40) |
| POST | `/api/queue/freeze-job` | hold one waiting job | acting user + job access | `{"id"}` | [L47](../backend/app/api/routes/queue.py#L47) |
| POST | `/api/queue/unfreeze-job` | release one job | acting user + job access | `{"id"}` | [L54](../backend/app/api/routes/queue.py#L54) |
| POST | `/api/queue/freeze` | stop starting new jobs | acting user, **unrestricted** | `{}` | [L61](../backend/app/api/routes/queue.py#L61) |
| POST | `/api/queue/unfreeze` | resume the queue (and try to start the next job) | acting user, **unrestricted** | `{}` | [L68](../backend/app/api/routes/queue.py#L68) |

### 3.11 Evaluations — [`routes/evaluations.py`](../backend/app/api/routes/evaluations.py), prefix `/api`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend |
|---|---|---|---|---|---|---|---|
| GET | `/api/evaluation` | current evaluation/visualisation job | user | – | `{"job": EvaluationJob\|null (null if another project's), "training_active": bool}` | [L17](../backend/app/api/routes/evaluations.py#L17) | `pages/CheckpointsPage.tsx` |
| GET | `/api/evaluation/readiness` | can this checkpoint be evaluated now | user + scope | query `project_id`, `checkpoint`, `zones=1` | `{"ready", "reason", "need_mib", "required_mib", "free_mib"}` | [L26](../backend/app/api/routes/evaluations.py#L26) | `pages/CheckpointsPage.tsx` |
| GET | `/api/yolo-models` | the project's YOLO zone detectors and their classes | user + scope | query `project_id` | `{"models": [...]}` | [L35](../backend/app/api/routes/evaluations.py#L35) | `pages/CheckpointsPage.tsx` |
| POST | `/api/evaluate` | start an evaluation | acting user + scope+new | EvaluateRequest (below) | `{"job": EvaluationJob}` | [L41](../backend/app/api/routes/evaluations.py#L41) | `pages/CheckpointsPage.tsx` |
| POST | `/api/evaluation/stop` | stop the current evaluation/visualisation | acting user (+ access to its project) | `{}` | `{"job"}` | [L52](../backend/app/api/routes/evaluations.py#L52) | `pages/CheckpointsPage.tsx`, `components/VisualizePanel.tsx` |
| DELETE | `/api/projects/{project_id}/checkpoints/{checkpoint}/evaluations/{name}` | delete a saved evaluation folder | acting admin + scope | – | `{"ok": true, ...}` | [L60](../backend/app/api/routes/evaluations.py#L60) | `pages/CheckpointsPage.tsx` |

**EvaluateRequest** ([`evaluation_service.start`, L88-126](../backend/app/services/evaluation_service.py#L88-L126)):
`project_id`, `checkpoint` (file name in the project's checkpoints), `dataset_path` (a project dataset with `train/good`,
`test/good`, `test/bad`), optional `postprocess`:
`{"zones"?: {"model": "<file in yolo_models/>", "confidence"?: 0.01–0.99, "classes"?: [names]}, "green"?: bool,
"closing_radius"?: 0–15 (default 3), "closing_iterations"?: 1–5 (default 2)}`
([`dataset_ops/postprocess.py`](../dataset_ops/postprocess.py)). A request may not name a model *path*; the platform
resolves it. Post-processing is refused on colour-converted datasets.

**Errors:** **409** with `{"error", "gpu": GPU report}` when the GPU has no room (`EvaluationConflict`); 400 for
validation. With `workers.mode: runner` (production) the returned job has status `starting` until the runner claims it.

### 3.12 Training sessions — [`routes/sessions.py`](../backend/app/api/routes/sessions.py), prefix `/api`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend | Status |
|---|---|---|---|---|---|---|---|---|
| GET | `/api/sessions` | the project's training sessions (experiment folders) | user + scope | query `project_id` | `{"project", "checkpoint_root", "sessions": [...]}` | [L13](../backend/app/api/routes/sessions.py#L13) | `pages/SessionsPage.tsx` | GET with side effect (§2.7) |
| GET | `/api/session` | one session's detail (config, progress, log tail, tags) | user + scope | query `project_id`, `name` | session detail | [L20](../backend/app/api/routes/sessions.py#L20) | `pages/SessionsPage.tsx` | |
| GET | `/api/session/tags` | one session's tags | user + scope | query `project_id`, `name` | `{"tags": [...]}` | [L25](../backend/app/api/routes/sessions.py#L25) | **none** | **tests only** (`tests/backend/test_project_assets.py:167`; evidence API-03) — tags come with `GET /api/session` |
| POST | `/api/session/tags` | replace a session's tags (allowed in archived projects) | acting user + scope | `{"project_id", "name", "tags": [strings]}` | `{"tags": [...]}` | [L30](../backend/app/api/routes/sessions.py#L30) | `pages/SessionsPage.tsx` | |

### 3.13 Checkpoints — [`routes/checkpoints.py`](../backend/app/api/routes/checkpoints.py), prefix `/api`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend |
|---|---|---|---|---|---|---|---|
| GET | `/api/checkpoints` | the project's checkpoints (archived ones included, flagged) | user + scope | query `project_id` | `{"project", "checkpoint_root", "checkpoints": [{..., "archived", "archived_at"}]}` | [L18](../backend/app/api/routes/checkpoints.py#L18) | `pages/CheckpointsPage.tsx`, `components/DatasetCheckpoints.tsx` |
| GET | `/api/checkpoints/download` | download the `.pth` file | user + scope | query `project_id`, `name` | `application/octet-stream` attachment, streamed, `Cache-Control: private, no-store` | [L37](../backend/app/api/routes/checkpoints.py#L37) | `lib/checkpointLinks.ts` |
| POST | `/api/checkpoints/archive` | hide a checkpoint from the default list (file kept) | acting user + scope+new | `{"project_id", "name"}` | `{"ok": true, "name", "archived": true}` | [L45](../backend/app/api/routes/checkpoints.py#L45) | `pages/CheckpointsPage.tsx` |
| POST | `/api/checkpoints/unarchive` | undo | acting user + scope+new | `{"project_id", "name"}` | `{"ok": true, "name", "archived": false}` | [L55](../backend/app/api/routes/checkpoints.py#L55) | `pages/CheckpointsPage.tsx` |
| GET | `/api/checkpoint` | checkpoint detail: sidecar metadata, evaluations, current evaluation job | user + scope | query `project_id`, `name` | detail + `project`, `evaluation_job`, `training_active` | [L64](../backend/app/api/routes/checkpoints.py#L64) | `pages/CheckpointsPage.tsx` |

Unknown checkpoint → 404 `CHECKPOINT_NOT_FOUND`. Archive/unarchive are implemented and wired in the UI, but production has
never used them (evidence: `checkpoint_archives` table empty; see [06_DATABASE_AND_STORAGE.md](06_DATABASE_AND_STORAGE.md)).
`GET /api/checkpoint` has the side effect described in §2.7.

### 3.14 Visualisations — [`routes/visualizations.py`](../backend/app/api/routes/visualizations.py), prefix `/api`

| Method | Path | Purpose | Guard | Request | Response | Handler | Frontend |
|---|---|---|---|---|---|---|---|
| POST | `/api/visualize` | start a heatmap or red-box rendering of a checkpoint's test images | acting user + scope+new | `{"project_id", "checkpoint", "dataset_path", "mode": "heatmap"\|"boxes", "threshold"?: number > 0, "thresholds"?: {"<category>": number}, "limit"?: int ≥ 1}` | `{"job"}` (409 + `gpu` when no room) | [L24](../backend/app/api/routes/visualizations.py#L24) | `components/VisualizePanel.tsx` |
| GET | `/api/visualizations` | saved visualisations of a checkpoint | user + scope | query `project_id`, `checkpoint` | `{"visualizations": [...]}` | [L35](../backend/app/api/routes/visualizations.py#L35) | `components/VisualizePanel.tsx` |
| GET | `/api/visualization` | one visualisation result (`visualization.json`: images, scores, threshold, matrix, per-category thresholds) | user + scope | query `project_id`, `checkpoint`, `name` | result object | [L40](../backend/app/api/routes/visualizations.py#L40) | `pages/VisualizationPage.tsx` |
| GET | `/api/visualization-image` | one rendered panel | user + scope | query `project_id`, `checkpoint`, `name`, `panel` | `image/jpeg`, `Cache-Control: private, max-age=86400` | [L46](../backend/app/api/routes/visualizations.py#L46) | `pages/VisualizationPage.tsx` |
| DELETE | `/api/projects/{project_id}/checkpoints/{checkpoint}/visualizations/{name}` | delete a saved visualisation (refused while it is being written) | acting admin + scope | – | `{"ok": true, ...}` | [L53](../backend/app/api/routes/visualizations.py#L53) | `components/VisualizePanel.tsx` |

Visualisations are stored as `evaluation_jobs` rows with `kind = 'visualization'` and share the single evaluation GPU slot
([`evaluation_service.py:138-207`](../backend/app/services/evaluation_service.py#L138-L207)). Per-category `thresholds` must
name categories of the dataset. History: visualisations produced before 2026-11-08 (when the runner still ran an older
image) contain no `matrix`/`thresholds` keys; the page handles their absence.

### 3.15 Live updates (SSE) — [`routes/events.py`](../backend/app/api/routes/events.py)

| Method | Path | Guard | Response | Handler | Frontend |
|---|---|---|---|---|---|
| GET | `/api/events` | user | `text/event-stream` (`Cache-Control: no-cache, no-store`, `X-Accel-Buffering: no`) | [L75](../backend/app/api/routes/events.py#L75) | `app/live.tsx` (`EventSource`) |

Stream protocol ([`event_stream`, L31-72](../backend/app/api/routes/events.py#L31-L72)):

1. `retry: 3000`, then `event: hello` `{"last_id"}`.
2. If the browser sent `Last-Event-ID`: missed changes are replayed, or `event: resync` when they are no longer held.
3. `event: change` with `id: <n>` and data `{"type", "project_id", "client_id", "name", "user_id"?}`. Changes only *name* a
   resource; the browser reloads through the normal API. Types emitted by
   [`services/change_feed.py`](../backend/app/services/change_feed.py): `client.created|updated|deleted`,
   `project.created|updated|deleted`, `dataset.created`, `checkpoint.created|updated|deleted|ready`,
   `session.updated`, `training.created|updated|deleted|completed|failed`,
   `evaluation.created|updated|deleted|completed|failed`, `user.created|updated|deleted`, `access.updated`.
   Each subscriber only receives changes its access allows.
4. Every 20 s without changes: a `: keep-alive` comment, after re-checking the session and access; `event: bye` and close
   when the account may no longer use the platform (signed out, disabled, deleted, or password change pending).
5. `event: resync` when a subscriber's queue overflows.

The browser keeps **one** stream per browser (shared between tabs with Web Locks and BroadcastChannel; see
[04_SYSTEM_ARCHITECTURE.md](04_SYSTEM_ARCHITECTURE.md)). nginx keeps it open up to 1 h, after which `EventSource`
reconnects with `Last-Event-ID`.

### 3.17 Dataset images (live since v3) — [`routes/dataset_images.py`](../backend/app/api/routes/dataset_images.py), prefix `/api/projects/{project_id}/datasets/{dataset}`

See [03 §27](03_FEATURES_AND_WORKFLOWS.md#27-edit-the-images-of-a-dataset). `items` are image paths relative to the project's datasets folder, as `GET /api/browse` lists them (for example `DS/test/good/a.png`). Groups are `train/good`, `test/good`, `test/bad`.

| Method | Path | What it does | Guard | Request | Response |
|---|---|---|---|---|---|
| POST | `/images/move` | move images to another group of the same dataset | acting user + scope+new | `{"items": [...], "to": group}` | `{"ok", "moved": [{relative, name, from, to, category, mask: none/kept/removed, new_relative}], "skipped": [{relative, reason}]}` |
| POST | `/images/delete` | move images and their masks to the deleted box | acting user + scope+new | `{"items": [...]}` | `{"ok", "trashed": [{relative, name, trash_id, from, category, mask}], "skipped": [...]}` |
| GET | `/images/history` | moves, deletions, restores and wipes, newest first | user + scope | query `limit` (≤ 500), `offset` | `{"dataset", "total", "events": [{id, action, image, category, from, to, mask_note, user, at}]}` |
| GET | `/trash` | the deleted box | user + scope | – | `{"dataset", "entries": [{id, name, category, from, kind, has_mask, trashed_by, trashed_at, bytes, preview}], "total_bytes"}` |
| GET | `/trash/{id}/image` | WebP preview of a box entry | user + scope | – | `image/webp` |
| POST | `/trash/restore` | put entries back where they were | acting user + scope+new | `{"ids": [...]}` or `{"all": true}` | `{"ok", "restored": [id], "skipped": [{id, name, reason}]}` |
| POST | `/trash/purge` | wipe entries from the server for good | **acting admin** + scope | `{"ids": [...]}` or `{"all": true}` | `{"ok", "purged", "files", "bytes"}` |

Errors: 400 `INVALID_GROUP`, `NO_IMAGES`, `TOO_MANY`, `NO_ENTRIES`, `INVALID_SOURCE`; 404 `DATASET_NOT_FOUND`; 409 `DATASET_NOT_READY`, `NO_TRAINING_IMAGES` (it would empty `train/good`), `IN_USE`, `PROJECT_ARCHIVED`. `GET /api/browse` also returns `image_edit` (`{dataset, category, group, targets, trash}` or `null`).

### 3.16 Catch-all — [`routes/fallback.py`](../backend/app/api/routes/fallback.py)

| Method | Path | Guard | Response | Handler |
|---|---|---|---|---|
| GET | `/api/{path:path}` | user | 401 signed out, otherwise **404** `{"error": "Not found"}` | [L13](../backend/app/api/routes/fallback.py#L13) |
| POST, PATCH, DELETE | `/api/{path:path}` | acting user | 401/403 as the guard decides, otherwise 404 | [L18](../backend/app/api/routes/fallback.py#L18) |

Purpose: unknown API paths reveal nothing to signed-out clients (scanner probes get 401). `PUT` is not covered by the
catch-all; an unknown PUT path gets the framework's default answer — NEEDS VERIFICATION (not exercised).

---

## 4. Status summary

| Status | Endpoints |
|---|---|
| CODE VERIFIED, called by the frontend | 92 of 96 |
| VERIFIED in production by infrastructure | `GET /api/health/ready` (container healthcheck, 200) |
| No consumer in the repository (kept for supervisors) | `GET /api/health/live` |
| Tests only (no frontend caller) | `POST /api/clients/{client_id}/projects`, `GET /api/session/tags` (evidence API-03) |
| **DEAD CODE** | `GET /api/people` (evidence API-02): removed 2026-11-08, live since image v2 (code not yet committed) |
| Not present | any single-image/online inference endpoint; OpenAPI/Swagger UI; WebSockets |

The dead and test-only routes are also listed in [13_DEAD_CODE_AND_UNUSED_COMPONENTS.md](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md).

## 5. Calling the API outside the browser

There is no supported machine client. For manual checks an engineer can reproduce what the browser does: `POST
/api/auth/login` over HTTPS with `Origin: https://<SERVER_IP>:<PORT>` and a matching `Host`, keep the returned cookie, and
send the same `Origin` header on every non-GET request. Example (replace placeholders; the password is prompted, never put
it on the command line or in files):

```bash
BASE=https://<SERVER_IP>:8091
read -rs -p "Password: " PW; echo
curl -sk -c /tmp/dinomaly.cookies -H "Origin: $BASE" -H 'Content-Type: application/json' \
  --data "$(jq -n --arg e '<EMAIL>' --arg p "$PW" '{email:$e,password:$p,remember:false}')" "$BASE/api/auth/login"
unset PW
curl -sk -b /tmp/dinomaly.cookies "$BASE/api/queue"
curl -sk -b /tmp/dinomaly.cookies -H "Origin: $BASE" -X POST "$BASE/api/auth/logout"; rm -f /tmp/dinomaly.cookies
```

The example needs `jq`. `-k` is needed only if the certificate does not validate for the address used. Health checks need no session:
`curl -sk https://<SERVER_IP>:8091/api/health/ready`.
