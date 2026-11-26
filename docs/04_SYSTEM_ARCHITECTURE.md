# 04 — System Architecture

Scope: the platform's components, what each one does, how they talk to each other, how users sign in, and how GPU jobs are run.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status labels follow the [status labels](README.md#status-labels). Evidence IDs refer to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md). Container settings (ports, limits,
mounts, TLS renewal) are covered in [08 — Production deployment](08_PRODUCTION_DEPLOYMENT.md); the model itself in
[05 — Machine learning pipeline](05_MACHINE_LEARNING_PIPELINE.md).

---

## 1. Architecture at a glance

The whole platform runs on **one GPU server** as a Docker Compose project named `dinomaly`, with four containers:

| Container | Role | Image | Status |
|---|---|---|---|
| `proxy` | nginx: HTTPS entry point, serves the React app, forwards `/api/` to the backend | `dinomaly-proxy:v3` | VERIFIED |
| `backend` | FastAPI application: API, authentication, job scheduling, live updates | `dinomaly-backend:v3` | VERIFIED |
| `runner` | Claims queued jobs from the database and runs each one as a worker process on the GPU | `dinomaly-backend:v3` (same image, other entrypoint) | VERIFIED |
| `postgres` | PostgreSQL 16.14: accounts, sessions, clients/projects, job queue and history | `postgres:16.14-alpine` | VERIFIED |

Files (datasets, checkpoints, results) live on a host folder mounted into backend and runner; the pretrained backbone
weights are mounted read-only. There is no message broker, no cache server, no cloud service and no online inference
endpoint: the database is the job queue, and all model work is batch jobs (evidence PRD-01, PRD-14).

Diagram source: [diagrams/system_architecture.mmd](diagrams/system_architecture.mmd)

```mermaid
%% Dinomaly platform: active production architecture (verified 2026-11-08, images v3 = git 3c53ae3 + uncommitted changes)
flowchart LR
  user(["Browser<br/>React SPA"])

  subgraph host["Single GPU host (Docker Compose project 'dinomaly')"]
    direction LR
    proxy["proxy<br/>nginx 1.28<br/>TLS :8443 (host :8091)<br/>serves SPA build"]
    subgraph be["backend (one uvicorn process)"]
      direction TB
      api["FastAPI API<br/>auth, access, validation"]
      poller["queue poller<br/>(every 8 s)"]
      watcher["change watcher<br/>+ SSE event hub"]
    end
    subgraph rc["runner container (same image as backend)"]
      direction TB
      runner["runner loop<br/>python -m training.runner<br/>claims jobs, heartbeats"]
      workers["worker subprocess<br/>train_worker / evaluation_worker<br/>(one per job)"]
    end
    pg[("PostgreSQL 16.14<br/>volume dinomaly_pgdata")]
    gpu{{"NVIDIA V100 16 GB"}}
  end

  data[("Data root<br/>host /data/dinomaly<br/>= /dinomaly_data")]
  weights[("Backbone weights<br/>read-only /weights")]

  user -- "HTTPS (cookie session)" --> proxy
  proxy -- "/api/* (HTTP :8000)" --> api
  proxy -. "SSE /api/events" .-> watcher
  api --> pg
  poller --> pg
  watcher --> pg
  api --> data
  watcher --> data
  runner -- "claim: FOR UPDATE SKIP LOCKED" --> pg
  runner -- "spawn + kill process group" --> workers
  workers --> pg
  workers --> data
  workers --> weights
  workers --> gpu
  api -. "nvidia-smi (fit and readiness checks)" .-> gpu
```

---

## 2. Components and responsibilities

### 2.1 Browser application (React SPA) — VERIFIED

* React 19 + react-router, built with Vite into static files that nginx serves. Source: [frontend/src](../frontend/src).
* All calls are same-origin `fetch` requests to `/api/...` through [api/client.ts](../frontend/src/api/client.ts).
  A 401 sends the user to `/login`; a 403 `PASSWORD_CHANGE_REQUIRED` opens the forced password-change dialog.
* Live updates: [app/live.tsx](../frontend/src/app/live.tsx) opens **one** `EventSource("/api/events")` per browser
  ([live.tsx:44](../frontend/src/app/live.tsx#L44)). Tabs elect a leader with the Web Locks API and share events over a
  `BroadcastChannel` ([live.tsx:96-123](../frontend/src/app/live.tsx#L96-L123)), so ten open tabs still use one stream.
* The SPA holds no business logic that the backend does not re-check; it never touches the database or files directly.
  Details: [03 — Features and workflows](03_FEATURES_AND_WORKFLOWS.md).

### 2.2 Reverse proxy (nginx in the `proxy` container) — VERIFIED

* Terminates TLS on container port 8443 (published on the host as 8091) — [nginx.conf:22](../deploy/proxy/nginx.conf#L22).
* Serves the SPA with `try_files $uri /index.html` ([nginx.conf:110](../deploy/proxy/nginx.conf#L110)) and long-cached
  `/assets/` ([nginx.conf:101](../deploy/proxy/nginx.conf#L101)).
* Forwards `/api/` to `backend:8000` over plain HTTP on the internal Compose network, with route-specific limits:

| nginx location | Purpose | Special settings |
|---|---|---|
| `^/api/datasets/upload/<16 hex>/file$` ([L37](../deploy/proxy/nginx.conf#L37)) | dataset file upload | streamed body up to 4 GB, 900 s timeouts |
| `= /api/events` ([L52](../deploy/proxy/nginx.conf#L52)) | Server-Sent Events | buffering off, 1 h read timeout |
| `= /api/checkpoints/download` ([L67](../deploy/proxy/nginx.conf#L67)) | checkpoint download | buffering off |
| `^/api/(split\|datasets/(clone\|convert\|merge))$` ([L80](../deploy/proxy/nginx.conf#L80)) | long dataset operations | 900 s read timeout |
| `/api/` ([L89](../deploy/proxy/nginx.conf#L89)) | everything else | 300 s, 1 MB body |

* The upstream is a static `upstream backend { server backend:8000; }` ([nginx.conf:19](../deploy/proxy/nginx.conf#L19)),
  resolved once when nginx starts.
* nginx is the **only** published port of the stack. There is no nginx (or any other proxy) on the host itself
  (see [08](08_PRODUCTION_DEPLOYMENT.md) and [inventory/infrastructure_usage.md](inventory/infrastructure_usage.md)).

### 2.3 Backend (FastAPI in the `backend` container) — VERIFIED

One Python process (`python -m backend.app`) runs uvicorn with **exactly one worker**
([\_\_main\_\_.py:33-43](../backend/app/__main__.py#L33-L43)). The single process is deliberate: the queue poller,
the change watcher, the SSE hub and in-progress upload sessions are all in-process state
("the queue and legacy job state are not multi-process safe", [\_\_main\_\_.py:33](../backend/app/__main__.py#L33)).

Inside that process:

| Part | What it does | Code |
|---|---|---|
| HTTP API | ~96 endpoints under `/api/`: auth, users, clients/projects, datasets, uploads, training queue, evaluations, checkpoints, visualisations, logs, events | [api/router.py](../backend/app/api/router.py), reference in [12 — API reference](12_API_REFERENCE.md) |
| Service layer | business rules; one service object per area, built at start-up on `app.state` | [main.py:139-182](../backend/app/main.py#L139-L182), [services/](../backend/app/services) |
| Repositories + ORM | SQLAlchemy 2 models and queries | [db/models.py](../backend/app/db/models.py), [repositories/](../backend/app/repositories) |
| Queue poller thread | calls `queue.advance()` every `gpu.queue_poll_seconds` (8 s in production) to start the next waiting training when the GPU is free | [main.py:77-89](../backend/app/main.py#L77-L89), started at [main.py:170](../backend/app/main.py#L170) |
| Change watcher thread | every 2 s (or immediately after a write) compares a snapshot of DB rows and project folders and publishes change events | [change_feed.py:223](../backend/app/services/change_feed.py#L223), [scan at :262](../backend/app/services/change_feed.py#L262) |
| SSE event hub | pushes those events to each open `/api/events` stream the account may see | [routes/events.py](../backend/app/api/routes/events.py), [change_feed.py:73](../backend/app/services/change_feed.py#L73) |
| Worker launcher | `RunnerHandoff` in production: only marks the job `starting` for the runner | [main.py:158-159](../backend/app/main.py#L158-L159), [worker_launcher.py:119](../backend/app/services/worker_launcher.py#L119) |

What the backend does **not** do:

* It runs no model code. It imports only small helpers from `dinomaly_core.runner` (dataset summaries, path helpers);
  it calls `nvidia-smi` only to report GPU memory and decide whether a job fits (evidence ML pipeline report §9).
* It serves no static files (no `StaticFiles` mount); nginx does.
* It runs no database migrations at start-up; Alembic is run by hand ([06](06_DATABASE_AND_STORAGE.md)).
* It exposes no OpenAPI/Swagger page: `docs_url`, `redoc_url` and `openapi_url` are disabled
  ([main.py:184](../backend/app/main.py#L184)).

### 2.4 Runner (`runner` container) — VERIFIED

Same image as the backend, started with `python -m training.runner` ([compose.yaml:96](../deploy/compose.yaml#L96)).
Its loop ([training/runner.py:105-109](../training/runner.py#L105-L109)) runs every `workers.runner_poll_seconds`:

1. **claim** — selects jobs with `status='starting'` and no `runner_id` using
   `FOR UPDATE … SKIP LOCKED` ([runner.py:116](../training/runner.py#L116)), sets `runner_id` and `heartbeat_at`,
   and spawns the worker. Two job kinds: training → `train_worker`, evaluation (and visualisation, which is an
   evaluation row with `kind='visualization'`) → `evaluation_worker` ([runner.py:40](../training/runner.py#L40)).
2. **reap** — records exit codes; a process that died while its row still says running becomes `failed`, with an
   out-of-memory hint for exit code −9/137 ([runner.py:146](../training/runner.py#L146)).
3. **enforce_stops** — when the user asked to stop, sends SIGTERM then SIGKILL to the worker's process group
   ([runner.py:164](../training/runner.py#L164)).
4. **heartbeat** — updates `heartbeat_at` and touches `/tmp/runner-alive`, which the Compose health check requires to
   be younger than 30 s ([runner.py:135](../training/runner.py#L135), [compose.yaml:116](../deploy/compose.yaml#L116)).

At start-up `recover()` marks jobs left by an earlier runner as failed or stopped
([runner.py:86](../training/runner.py#L86)); the 2026-11-08 restart logged "0 job(s) of an earlier runner recorded as
ended" (evidence PRD-14).

### 2.5 Worker subprocesses — VERIFIED

Each job is a separate process: `python -m training.workers.<worker> --job-id <id>`, in its own process group, output
appended to the job's log file ([worker_launcher.py:89-96](../backend/app/services/worker_launcher.py#L89-L96)).
The environment adds the weights folder, the YAML path and the project's checkpoint/experiment folders
([worker_launcher.py:25](../backend/app/services/worker_launcher.py#L25), [:33](../backend/app/services/worker_launcher.py#L33)).
The worker loads the model on the GPU, writes results to the data root and updates its job row. When the process
exits, its GPU memory is released. Pipeline details: [05](05_MACHINE_LEARNING_PIPELINE.md).

### 2.6 PostgreSQL — VERIFIED

PostgreSQL 16.14 in its own container, data in the Docker volume `dinomaly_pgdata`, reachable only on the internal
Compose network (no host port). 15 tables at Alembic revision 0013. It holds accounts, sessions, login-failure
counters, settings, clients, projects, access denials, the queue state, training/evaluation jobs, checkpoint archive
marks and session tags. Images and model files are **not** in the database. Full schema:
[06 — Database and storage](06_DATABASE_AND_STORAGE.md), [inventory/database_schema.md](inventory/database_schema.md).

### 2.7 Data root and weights — VERIFIED

| Mount (container path) | Host source | Used by | Access |
|---|---|---|---|
| `/dinomaly_data` | `/data/dinomaly` | backend, runner | read-write |
| `/weights` | backbone weights folder of the older `Dinomaly2` checkout | backend, runner | read-only |
| `/config/platform.yaml` | `/etc/dinomaly/platform.yaml` | backend, runner | read-only |
| `/host/proc` | host `/proc` | backend, runner | read-only (GPU process names) |

Per project, files live under `<data_root>/<client slug>/<project slug>/{datasets, checkpoints, experiments, yolo_models}`
([storage.py:1](../backend/app/storage.py#L1), [storage.py:59-76](../backend/app/storage.py#L59-L76)). Database rows store
container paths (`/dinomaly_data/...`), so the data root must keep that mount point on any new server
([09](09_REPRODUCTION_ON_NEW_SERVER.md)).

---

## 3. Communication and data flows

| From → To | Protocol | What travels |
|---|---|---|
| Browser → nginx | HTTPS (TLS on host port 8091) | SPA files, JSON API calls, uploads, SSE stream, downloads |
| nginx → backend | HTTP on the Compose network (`backend:8000`) | `/api/*` with `X-Forwarded-*` headers |
| backend → PostgreSQL | psycopg 3 (SQLAlchemy pool, `pool_pre_ping`) | all state |
| runner / workers → PostgreSQL | psycopg 3 | claim, heartbeat, status, metrics |
| backend → data root | file system | dataset browsing, uploads, clone/convert/merge/split, previews, deletes |
| workers → data root | file system | read datasets, write checkpoints, experiment logs, evaluation and visualisation folders |
| workers → weights | file system (read-only) | pretrained encoder weights |
| backend / workers → GPU | `nvidia-smi` (backend), CUDA (workers) | memory reports; model execution |

The backend and the runner never call each other. They coordinate **only through the database**: the backend writes a
job row, the runner claims it, and both read its status. The browser learns about changes through SSE.

### 3.1 Request lifecycle

Diagram source: [diagrams/request_lifecycle.mmd](diagrams/request_lifecycle.mmd)

```mermaid
%% Request lifecycle: ordinary API call, live updates (SSE), and job submission to the runner
sequenceDiagram
  autonumber
  participant B as Browser (SPA)
  participant N as nginx (proxy)
  participant F as FastAPI (backend)
  participant S as Service layer
  participant D as PostgreSQL
  participant W as Change watcher / SSE hub
  participant R as Runner
  participant K as Worker subprocess

  Note over B,D: 1. Ordinary API call (e.g. POST /api/train)
  B->>N: HTTPS request + dinomaly_session cookie + Origin
  N->>F: proxy_pass http://backend:8000 (X-Forwarded-*)
  F->>F: middleware: security headers, PokeAfterChanges
  F->>D: guard: HMAC(token) lookup in login_sessions
  F->>F: same-origin check (writes), project scope + access denials
  F->>S: route handler calls service
  S->>D: validate, GPU fit check, insert training_jobs (waiting)
  S-->>F: result
  F-->>N: JSON (errors as {"error": ...})
  N-->>B: response
  F->>W: 2xx/3xx write -> poke (rescan now)

  Note over B,W: 2. Live updates
  B->>N: GET /api/events (one stream per browser, shared by tabs)
  N->>F: unbuffered, 1 h read timeout
  W->>D: snapshot DB + data folders (every 2 s or when poked)
  W-->>B: event "change" (type, project, name)
  B->>N: re-fetch the affected list through the normal API

  Note over S,K: 3. Job execution (workers.mode = runner)
  S->>D: queue poller: next job -> status starting
  R->>D: SELECT ... FOR UPDATE SKIP LOCKED, set runner_id
  R->>K: python -m training.workers.<worker> --job-id N
  K->>D: status running ... finished / failed, metrics
  R->>D: heartbeat_at, exit code, stop enforcement
```

Step notes:

* **Middleware** ([main.py:187-205](../backend/app/main.py#L187-L205)): `security_headers` adds CSP, `X-Frame-Options`,
  `nosniff`, `no-store` and HSTS on HTTPS; `PokeAfterChanges` ([main.py:102](../backend/app/main.py#L102)) wakes the change
  watcher after every successful non-GET `/api/` request. There is no CORS middleware: the API is same-origin only.
* **Errors**: handled errors return `{"error": message, ...}`; `ValueError`, `OSError` and similar map to 400
  ([api/errors.py](../backend/app/api/errors.py)). FastAPI validation errors keep the default `{"detail": ...}` shape.
* **Live updates carry no data**, only *what* changed (type, project, name); the browser then reloads that list through
  the normal access-checked API ([change_feed.py:1-11](../backend/app/services/change_feed.py#L1-L11)).
  The stream re-checks the session every 20 s heartbeat without extending it
  ([events.py:23](../backend/app/api/routes/events.py#L23), [events.py:85-89](../backend/app/api/routes/events.py#L85-L89)).

---

## 4. Authentication and authorisation — CODE VERIFIED, login VERIFIED in production

The platform has its own account system (no OAuth, LDAP, JWT or external identity provider). Nobody can sign up;
administrators create accounts, and the first administrator is created with a command-line tool
([backend/cli/manage_users.py](../backend/cli/manage_users.py)).

| Mechanism | Implementation | Code |
|---|---|---|
| Password hashing | scrypt, N = 2^15, r = 8, p = 1, 16-byte salt | [passwords.py:15-17](../backend/app/services/passwords.py#L15-L17) |
| Login | HTTPS required (426 otherwise), same-origin check, rate limit 5 failures per 300 s per IP+email (429) | [auth.py:30-32](../backend/app/api/routes/auth.py#L30-L32), [auth_service.py:70-80](../backend/app/services/auth_service.py#L70-L80) |
| Session token | random `token_urlsafe(32)` sent to the browser; the database stores only **HMAC-SHA256(secret, token)** | [auth_service.py:63-64](../backend/app/services/auth_service.py#L63-L64), [:101-103](../backend/app/services/auth_service.py#L101-L103) |
| Cookie | `dinomaly_session`, `HttpOnly; Secure; SameSite=Strict`; persistent only with "Keep me logged in" | [auth.py:17-23](../backend/app/api/routes/auth.py#L17-L23) |
| Session lifetime | 7 days maximum, ends after 3 idle days; ended on ban, password reset, delete | [auth_service.py:110-127](../backend/app/services/auth_service.py#L110-L127) |
| Forced password change | accounts with a temporary password can only call `me`, `password`, `logout` | [dependencies.py:67-79](../backend/app/api/dependencies.py#L67-L79) |
| Roles | `is_admin` and `is_active` only | [db/models.py](../backend/app/db/models.py) |
| CSRF protection | every write requires an `Origin` header matching the request's scheme and host, plus `SameSite=Strict` | [dependencies.py:37](../backend/app/api/dependencies.py#L37) |
| Guard coverage | **the app refuses to start** if any `/api` route lacks a sign-in guard, or a write route lacks the same-origin guard; only login and the two health checks are public | [main.py:49-74](../backend/app/main.py#L49-L74), called at [main.py:205](../backend/app/main.py#L205) |

**Per-account access.** By default every account sees every client and project. An administrator can deny whole
clients or single projects to an account (table `access_denials`); administrators are never restricted
([access_service.py:1-7](../backend/app/services/access_service.py#L1-L7), [:62-64](../backend/app/services/access_service.py#L62-L64)).
Every project-scoped request goes through `scope()` ([project_scope.py:23-25](../backend/app/api/project_scope.py#L23-L25)),
which returns 403 `ACCESS_DENIED` for denied projects, 404 for unknown ones and 409 `PROJECT_ARCHIVED` when new assets
are created in an archived project. Lists, GPU reports, queue snapshots and SSE events are filtered the same way.

Security weaknesses (e.g. weak suggested temporary passwords, Internet exposure) are in
[10 — Security and technical debt](10_SECURITY_AND_TECHNICAL_DEBT.md).

---

## 5. Background work: queue, GPU guard and job execution

### 5.1 Job lifecycle

```text
training:   waiting ──(queue poller: GPU free, nothing else running)──> starting ──(runner claim)──> running ──> finished | failed | stopped
evaluation: ─────────────(API: GPU readiness check passes)─────────────> starting ──(runner claim)──> running ──> finished | failed | stopped
```

* **Trainings are strictly one at a time.** `_try_advance` does nothing while any training or evaluation is active or
  the queue is frozen ([queue_service.py:238-249](../backend/app/services/queue_service.py#L238-L249)).
* **Evaluations and visualisations** start straight from the API when the GPU has room; one at a time. One may run next
  to a training only when its measured memory need (plus margins) fits and the training started at least 180 s ago
  ([gpu_service.py:310](../backend/app/services/gpu_service.py#L310)).
* **Queue controls**: reorder, freeze/unfreeze the whole queue or a single job, cancel, stop (API in [12](12_API_REFERENCE.md)).

### 5.2 GPU memory guard — CODE VERIFIED

At submission, `fit_check` ([gpu_service.py:227](../backend/app/services/gpu_service.py#L227)) estimates the training's
peak GPU memory from a table **measured on the V100-16GB** ([training_memory.py](../backend/app/services/training_memory.py))
and refuses settings that cannot fit with 400 `DOES_NOT_FIT`, suggesting the largest batch that would fit
([queue_service.py:292-297](../backend/app/services/queue_service.py#L292-L297)). Before launching, `readiness`
([gpu_service.py:260](../backend/app/services/gpu_service.py#L260)) queries `nvidia-smi`, fails closed if it cannot, and
waits while outside processes hold the GPU. The GPU is shared with processes outside the platform (an unrelated YOLO
process was using 498 MiB on 2026-11-08). On a different GPU model the tables must be re-measured ([09](09_REPRODUCTION_ON_NEW_SERVER.md)).

### 5.3 Failure handling

| Situation | What happens | Code |
|---|---|---|
| Python exception in a worker (including CUDA out-of-memory) | job `failed`, traceback in the job log | [train_worker.py](../training/workers/train_worker.py), [evaluation_worker.py](../training/workers/evaluation_worker.py) |
| Worker killed (e.g. host OOM) | runner reaps it: `failed` with an OOM hint | [runner.py:146](../training/runner.py#L146) |
| No runner picks the job up within 90 s | backend fails it: "No runner picked up this job" | [worker_launcher.py:131](../backend/app/services/worker_launcher.py#L131) |
| Runner heartbeat older than 30 s | backend treats the job as dead | same |
| User stops a job | row set to `stopping`; runner kills the process group (no in-loop stop hook) | [runner.py:164](../training/runner.py#L164) |
| Runner restarted | `recover()` closes jobs claimed by the previous runner | [runner.py:86](../training/runner.py#L86) |

Some GET endpoints (`/api/job`, `/api/checkpoint`, `/api/sessions`) take the queue lock and can mark a dead job failed
or start the next job — a deliberate self-healing design, but GETs are not side-effect free
([queue_service.py:273](../backend/app/services/queue_service.py#L273); see [10](10_SECURITY_AND_TECHNICAL_DEBT.md)).

---

## 6. Alternative worker mode: inline — CONFIGURED BUT UNUSED

The code supports a second way to run jobs: with `workers.mode: inline` (the **code default**,
[config_loader.py:139](../backend/app/config_loader.py#L139)), the backend's `WorkerLauncher` starts the worker
processes itself as children of the backend and reaps them in threads; no runner is needed
([worker_launcher.py:82](../backend/app/services/worker_launcher.py#L82)). Production sets `workers.mode: runner` in
`/etc/dinomaly/platform.yaml` (VERIFIED), so this path is inactive. It is kept as a rollback option (stop the runner, set
`inline`, recreate the backend) and is what the host-side development config falls back to.

```mermaid
%% INACTIVE in production: inline worker mode (workers.mode = inline)
flowchart LR
  api["backend API + queue poller"] -- "WorkerLauncher.spawn()" --> w["worker subprocess<br/>child of the backend"]
  w --> pg[("PostgreSQL")]
  w --> gpu{{"GPU"}}
  classDef inactive stroke-dasharray: 5 5,color:#777
  class api,w,pg,gpu inactive
```

Other inactive pieces (unused routes, the GPU reservation in the backend being used only for `nvidia-smi`, rollback
images) are listed in [13 — Dead code and unused components](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md).

---

## 7. Boundaries and design constraints

| Constraint | Why it matters | Where |
|---|---|---|
| Exactly one backend process | poller, watcher, SSE hub and upload sessions are in memory | [\_\_main\_\_.py:33](../backend/app/__main__.py#L33) |
| Backend and runner must run the **same image** | the runner executes the ML code the UI expects; between 2026-10-27 and 2026-11-08 the runner ran an older image and visualisation confusion matrices were missing (resolved, evidence PRD-04, PRD-14) | [compose.yaml:57,95](../deploy/compose.yaml#L57) |
| Recreate backend and proxy together | nginx resolves `backend` once at start; a new backend IP gives 502 until nginx restarts | [14 — Operations](14_OPERATIONS_AND_TROUBLESHOOTING.md) |
| Never recreate the runner while a job runs | the job is killed and marked failed by `recover()` | [runner.py:86](../training/runner.py#L86) |
| Data root mounted at `/dinomaly_data` | DB rows store container paths | [06](06_DATABASE_AND_STORAGE.md) |
| Single GPU, device `cuda` | no multi-GPU scheduling, no CPU fallback for jobs | [05](05_MACHINE_LEARNING_PIPELINE.md) |
| Trusted proxy subnet `172.30.91.0/24` | must equal `server.trusted_proxies`, or the backend refuses HTTPS logins (426) | [compose.yaml:162-163](../deploy/compose.yaml#L162-L163), [07](07_CONFIGURATION_AND_ENVIRONMENT.md) |
