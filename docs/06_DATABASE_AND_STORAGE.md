# 06 — Database and Storage

Where every category of platform data lives (PostgreSQL vs files), how the database is accessed, migrated, backed up and restored.
Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status labels follow the [status labels](README.md#status-labels). Evidence IDs (DB-, STO-, PRD-, USR-) refer to the
[evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md). The column-level schema is in
[inventory/database_schema.md](inventory/database_schema.md); configuration keys are in
[07_CONFIGURATION_AND_ENVIRONMENT.md](07_CONFIGURATION_AND_ENVIRONMENT.md); container/volume definitions are in
[08_PRODUCTION_DEPLOYMENT.md](08_PRODUCTION_DEPLOYMENT.md).

## Summary

* **One database engine: PostgreSQL 16.14** in the `postgres` Compose container, image `postgres:16.14-alpine`
  (pinned 2026-11-08; the running container uses that exact image, id `57c72fd2`, evidence PRD-15). VERIFIED.
* The database holds **accounts, sessions, clients/projects, access rules, the job queue and job history, tags and
  archive flags** — about 9 MB. VERIFIED.
* **All images, checkpoints, experiments, evaluation results, visualisations and YOLO models are files** in one
  bind-mounted data root: host `/data/dinomaly` → container `/dinomaly_data` (28 GB). VERIFIED.
* Rows store **container paths** (`/dinomaly_data/...`), so any new server must mount its data root at `/dinomaly_data`.
* **No scheduled backup and no off-site copy** (owner-confirmed, USR-01). Manual `pg_dump` files sit on the same disk;
  the data root is effectively unbacked. The disk is 99 % full (5.4 GB free on 2026-11-08).

---

## 1. Engine and connection management

| Aspect | Value | Evidence | Status |
|---|---|---|---|
| Engine | PostgreSQL 16.14 (`postgres --version` in the container) | [compose.yaml:29-50](../deploy/compose.yaml#L29-L50); PRD-15 | VERIFIED |
| Other databases (SQLite, MySQL, Redis, MongoDB) | none; only `.gitignore` patterns mention SQLite | grep | not used |
| Database / role | `dinomaly` / `dinomaly` (`POSTGRES_DB`, `POSTGRES_USER`) | [compose.yaml:33-36](../deploy/compose.yaml#L33-L36) | VERIFIED |
| Network address | `postgres:5432` on the Compose network `platform` only; **not published on the host** | YAML `database.host/port`; `ss -ltn` | VERIFIED |
| Password | file `/etc/dinomaly/db_password` → Compose secret `/run/secrets/dinomaly_db_password`; read by `DatabaseConfig.password()` | [config_loader.py:149-166](../backend/app/config_loader.py#L149-L166) | VERIFIED (value never read) |
| Driver | SQLAlchemy 2.1.5 + psycopg 3.3.6, URL fixed to `postgresql+psycopg` | [config_loader.py:162-166](../backend/app/config_loader.py#L162-L166) | VERIFIED |
| Engine | `create_engine(url, pool_pre_ping=True)` — default `QueuePool` (5 connections + 10 overflow per process) | [engine.py:14-15](../backend/app/db/engine.py#L14-L15) | CODE VERIFIED |
| Sessions | `sessionmaker(expire_on_commit=False)`; unit of work `transaction()` = `with factory() as s, s.begin()` | [engine.py:18-25](../backend/app/db/engine.py#L18-L25) | CODE VERIFIED |
| Who connects | backend (engine at startup, [main.py:141-142](../backend/app/main.py#L141-L142)), runner ([training/runner.py:196-201](../training/runner.py#L196-L201)), every worker process ([training/workers/common.py:25-26](../training/workers/common.py#L25-L26)), Alembic ([migrations/env.py:20-40](../backend/migrations/env.py#L20-L40)), the `manage_users` CLI | source; `pg_stat_activity` showed connections from the two app containers | VERIFIED |
| Limits | `max_connections = 100`; container limit 1 CPU / 1 GiB | `SHOW`, compose | VERIFIED |
| Health check | `pg_isready -U dinomaly -d dinomaly` every 10 s; backend and runner wait for it (`depends_on: service_healthy`) | [compose.yaml:41-45](../deploy/compose.yaml#L41-L45) | VERIFIED |

### Concurrency and locking

* **Queue changes serialise on one row.** `queue_state` has a single row (`id = 1`); every queue mutation and every
  destructive asset operation takes `SELECT … FOR UPDATE` on it
  ([job_repository.py:33](../backend/app/repositories/job_repository.py#L33)). CODE VERIFIED.
* **The runner claims jobs with `FOR UPDATE OF <model> SKIP LOCKED`** ([training/runner.py:116](../training/runner.py#L116)),
  so a second runner would not take the same job. Only one runner runs in production. CODE VERIFIED.
* Clients are locked with `FOR UPDATE OF clients` when their projects change
  ([project_repository.py:42](../backend/app/repositories/project_repository.py#L42)).
* Job execution and the GPU queue are explained in [04_SYSTEM_ARCHITECTURE.md](04_SYSTEM_ARCHITECTURE.md).

## 2. Schema overview (15 tables)

```mermaid
erDiagram
    users ||--o{ users : "created_by (SET NULL)"
    users ||--o{ login_sessions : "user_id (CASCADE)"
    users ||--o{ access_denials : "user_id (CASCADE)"
    users |o--o{ clients : "created_by (SET NULL)"
    users |o--o{ projects : "created_by (SET NULL)"
    users |o--o{ checkpoint_archives : "archived_by (SET NULL)"
    clients ||--o{ projects : "client_id (RESTRICT)"
    clients ||--o{ access_denials : "client_id (CASCADE)"
    projects |o--o{ access_denials : "project_id NULL = whole client (CASCADE)"
    projects ||--o{ training_jobs : "project_id (RESTRICT)"
    projects ||--o{ evaluation_jobs : "project_id (RESTRICT)"
    projects ||--o{ session_tags : "project_id (RESTRICT)"
    projects ||--o{ checkpoint_archives : "project_id (CASCADE)"
    projects ||--o{ dataset_trash : "project_id (CASCADE)"
    projects ||--o{ dataset_image_events : "project_id (CASCADE)"
    users |o--o{ dataset_trash : "trashed_by (SET NULL)"
    users |o--o{ dataset_image_events : "user_id (SET NULL)"
    training_jobs |o--o| queue_state : "current_job_id (SET NULL)"

    users {
        int id PK
        varchar email UK "lower-case check"
        varchar name "unique lower(name) where not deleted"
        text password_hash "scrypt$N$r$p$salt$hash"
        bool is_admin
        bool is_active
        bool must_change_password
        int created_by FK
        timestamptz created_at
        timestamptz last_login_at
        timestamptz deleted_at "soft delete"
    }
    login_sessions {
        int id PK
        int user_id FK
        varchar token_hash UK "HMAC-SHA256 of cookie token"
        timestamptz created_at
        timestamptz last_seen_at
        timestamptz expires_at
        bool persistent
        varchar user_agent
        varchar ip
    }
    login_failures {
        int id PK
        varchar key "client address|e-mail"
        timestamptz at
    }
    app_settings {
        varchar key PK
        jsonb value
    }
    clients {
        int id PK
        varchar name "unique lower(name)"
        varchar slug "folder name, unique lower(slug)"
        text description
        varchar status "active | archived"
        int created_by FK
        timestamptz created_at
        timestamptz updated_at
        jsonb metadata
    }
    projects {
        int id PK
        int client_id FK
        varchar name "unique per client"
        varchar slug "folder name, unique per client"
        text description
        varchar status "active | archived"
        int created_by FK
        timestamptz created_at
        timestamptz updated_at
        jsonb metadata
    }
    access_denials {
        int id PK
        int user_id FK
        int client_id FK
        int project_id FK "nullable"
    }
    queue_state {
        int id PK "single row id=1"
        bool frozen
        timestamptz updated_at
        varchar current_job_id FK
    }
    training_jobs {
        varchar id PK
        int project_id FK
        varchar status
        int position
        jsonb config
        jsonb created_by
        text requested_checkpoint_name
        text resolved_checkpoint_name
        text experiment_dir "container path"
        text log_path
        text progress_path
        text checkpoint_copy
        text checkpoint_name
        text checkpoint_saved
        int pid
        text runner_id
        timestamptz heartbeat_at
        int exit_code
        timestamptz created_at
        timestamptz started_at
        timestamptz finished_at
        text error
    }
    evaluation_jobs {
        int id PK
        int project_id FK
        varchar kind "evaluation | visualization"
        varchar status
        text checkpoint
        text checkpoint_name
        text dataset_path "container path"
        text output_dir "container path"
        text log_path
        jsonb metrics
        int pid
        text runner_id
        timestamptz heartbeat_at
        int exit_code
        timestamptz started_at
        timestamptz finished_at
        text error
    }
    checkpoint_archives {
        int project_id PK,FK
        varchar name PK ".pth file name"
        timestamptz archived_at
        int archived_by FK
    }
    dataset_trash {
        varchar id PK
        int project_id FK
        varchar dataset
        varchar category
        varchar kind
        varchar image_name
        varchar from_group
        varchar mask_name
        bigint bytes
        varchar state
        int trashed_by FK
        timestamptz trashed_at
    }
    dataset_image_events {
        bigint id PK
        int project_id FK
        varchar dataset
        varchar image_name
        varchar action
        varchar from_group
        varchar to_group
        varchar mask_note
        varchar trash_id
        int user_id FK
        timestamptz created_at
    }
    session_tags {
        int project_id PK,FK
        text experiment_name PK
        jsonb tags
        timestamptz updated_at
        jsonb updated_by
    }
    alembic_version {
        varchar version_num PK "0013"
    }
```

Source file: [diagrams/database_erd.mmd](diagrams/database_erd.mmd) (validated with mermaid-cli).

| Table | Purpose | Rows (2026-11-08) | Model |
|---|---|---|---|
| `users` | accounts (e-mail login, admin flag, soft delete) | 3 | [models.py:19](../backend/app/db/models.py#L19) |
| `login_sessions` | sign-ins; only a keyed hash of the cookie token is stored | 1 | [models.py:45](../backend/app/db/models.py#L45) |
| `login_failures` | failed sign-ins for the rate limit | 0 | [models.py:62](../backend/app/db/models.py#L62) |
| `app_settings` | admin switches; only `user_creation_enabled` exists (default `true` when no row) | 0 | [models.py:72](../backend/app/db/models.py#L72) |
| `clients` | customers; `slug` = folder name | 2 | [models.py:84](../backend/app/db/models.py#L84) |
| `projects` | ownership boundary for files and jobs; `slug` = folder name | 2 | [models.py:112](../backend/app/db/models.py#L112) |
| `access_denials` | per-account deny list (default: access to everything) | 1 | [models.py:140](../backend/app/db/models.py#L140) |
| `queue_state` | single lock row; frozen flag; current training | 1 | [models.py:159](../backend/app/db/models.py#L159) |
| `training_jobs` | training queue and history | 10 | [models.py:173](../backend/app/db/models.py#L173) |
| `evaluation_jobs` | evaluations and visualisations (`kind`) | 19 | [models.py:209](../backend/app/db/models.py#L209) |
| `checkpoint_archives` | "archived" flag per `.pth` (never used so far) | 0 | [models.py:237](../backend/app/db/models.py#L237) |
| `session_tags` | tags on experiment folders | 1 | [models.py:249](../backend/app/db/models.py#L249) |
| `dataset_trash` | entries of datasets' deleted boxes (image or mask, state in the box / restored / wiped) | 0 | [models.py](../backend/app/db/models.py) |
| `dataset_image_events` | history of image moves, deletions, restores and wipes | 0 | [models.py](../backend/app/db/models.py) |
| `alembic_version` | migration state (`0013`) | 1 | Alembic |

> **Since v3 (migration `0013`, 2026-11-08):** two more tables. `dataset_trash` (one row per entry of a dataset's deleted box: image or mask name, original group, size, who and when, state `in_box` / `restored` / `wiped`) and `dataset_image_events` (history of moves, deletions, restores and wipes of images: who, when, from group → to group, mask note). Both belong to a project (`ON DELETE CASCADE`) and name the dataset by folder name; a dataset rename rewrites them, deleting a dataset removes its box rows and keeps its history. The files of the box are in `<dataset>/.trash/<id>/` (hidden). See [03 §27](03_FEATURES_AND_WORKFLOWS.md#27-edit-the-images-of-a-dataset).

Relationships in one sentence each:

* A **client** has many **projects** (RESTRICT: a client with projects cannot be removed; clients are archived instead).
* A **project** owns its **training jobs, evaluation jobs, session tags** (RESTRICT) and **checkpoint archive flags**
  (CASCADE). Deleting a project deletes those rows explicitly first ([asset_service.py:257-295](../backend/app/services/asset_service.py#L257-L295)).
* A **user** has **login sessions** and **access denials** (CASCADE); `created_by`/`archived_by` references are SET NULL.
* **queue_state.current_job_id** points to the training shown as current (SET NULL).

Legacy note: the earlier file-based state (`current_job.json`, `evaluation_job.json`, `tags.json`) was replaced by
these tables; the model docstrings still mention it ([models.py:159-210](../backend/app/db/models.py#L159-L210)). LEGACY (format retired).

Indexes: every foreign key used for filtering is indexed (`ix_*_project_id`, `ix_*_user_id`, `ix_projects_client_id`),
plus `status` and `started_at` on both job tables, `expires_at` on sessions, `key`/`at` on login failures, and the
case-insensitive functional unique indexes on names and slugs. Full list: [inventory/database_schema.md](inventory/database_schema.md).

## 3. Migrations

| Aspect | Value | Evidence | Status |
|---|---|---|---|
| Tool | Alembic 1.20.0; [backend/alembic.ini](../backend/alembic.ini) (`script_location = %(here)s/migrations`) | file | VERIFIED |
| Connection | [migrations/env.py:20-22](../backend/migrations/env.py#L20-L22): URL from the platform YAML unless the caller passes `database_url` (tests) | source | CODE VERIFIED |
| Revisions | `0001` … `0013`, linear ([versions/](../backend/migrations/versions/)) | listing | VERIFIED |
| Production state | `alembic_version = 0013` = repository head | `SELECT` (2026-11-08) | VERIFIED |
| Applied at startup? | **No.** `create_app()` never calls Alembic ([main.py](../backend/app/main.py)); migrations are a manual deploy step | source; [deploy/README.md](../deploy/README.md) | CODE VERIFIED |

Command (from the repository root on the server; runs a one-off backend container against the production database):

```sh
DC="docker compose --env-file /etc/dinomaly/dashboard.docker.env -f deploy/compose.yaml"
$DC run --rm --entrypoint alembic backend -c backend/alembic.ini upgrade head
```

Take a dump first (§6). Migrations that touch the job tables should run with no job running.

Known caveat: migrations `0005`–`0008` were edited after they had been applied in production (the legacy admin e-mail
moved into the env variable `DINOMALY_LEGACY_ADMIN_EMAIL`). The resulting schema is identical, but a fresh install runs
code that is not byte-identical to what built production. LOW risk. See
[inventory/environment_variables.md](inventory/environment_variables.md) for that variable's inconsistent defaults.

## 4. Where each category of data lives

Container paths are what the code and the database use; host paths are the production values (set by the Compose env
file, see [07](07_CONFIGURATION_AND_ENVIRONMENT.md)).

| Data | Storage | Container path | Host path (production) | Status |
|---|---|---|---|---|
| Accounts, sessions, login failures, admin settings | PostgreSQL | `/var/lib/postgresql/data` | Docker volume `dinomaly_pgdata` (`/var/lib/docker/volumes/dinomaly_pgdata/_data`) | VERIFIED |
| Clients, projects, access denials | PostgreSQL + one folder per project | `/dinomaly_data/<client slug>/<project slug>/` | `/data/dinomaly/<client>/<project>/` | VERIFIED |
| Job queue and history, metrics copy, tags, archive flags | PostgreSQL | — | volume `dinomaly_pgdata` | VERIFIED |
| Datasets (images, masks) | files | `…/<project>/datasets/<name>/` | size depends on the data (the largest consumer after checkpoints) | VERIFIED |
| Upload and dataset-operation staging | hidden folders `.upload-*`, `.splitting-*`, `.cloning-*`, `.converting-*`, `.copying-*`, `.replaced-*` inside `datasets/` | same | same | CODE VERIFIED (none present now) |
| Trained checkpoints | `<name>.pth` + sidecar `<name>.json` | `…/<project>/checkpoints/` | about 1 GB per ViT-base checkpoint | VERIFIED |
| Training sessions (experiments) | `<dataset>_vN/{config.json, train.log, progress.json}` | `…/<project>/experiments/` | small (config and logs) | VERIFIED |
| Evaluation results | `evaluation_vN/{config.json, metrics.json, metrics.csv, individual_scores.csv, test.log}` (+ gated / per-category files when used) | `…/checkpoints/evaluations/<checkpoint>/` | one folder per run | VERIFIED |
| Visualisations | `visualization_vN/{config.json, visualization.json, records.json, panels/*.jpg, test.log}` | same folder | one folder per run | VERIFIED |
| YOLO zone models | `*.pt` + hidden `.<model>.classes.json` cache | `…/<project>/yolo_models/` | copied in by hand | VERIFIED |
| Image preview cache | `*.webp` | `/dinomaly_data/.platform/views/` (YAML `paths.state` + `views`, [project_scope.py:29](../backend/app/api/project_scope.py#L29)) | `/data/dinomaly/.platform/views/` (~19 MB) | VERIFIED |
| Pretrained backbone weights | `.pth` files, read-only | `/weights` | `/home/ubuntu/Dinomaly2_Lab/dinomaly_core/backbones/weights` (2.0 GB; DINOv2 S/B/L, DINOv3 S/B; git-ignored) | VERIFIED |
| Application configuration | YAML | `/config/platform.yaml` (ro) | `/etc/dinomaly/platform.yaml` | VERIFIED |
| Secrets | files | `/run/secrets/dinomaly_db_password`, `/run/secrets/dinomaly_session_secret` | `/etc/dinomaly/db_password`, `/etc/dinomaly/session_secret` (mode 600) | VERIFIED (values not read) |
| TLS certificate | PEM files | `/tls/fullchain.pem`, `/tls/privkey.pem` (proxy, ro) | `/etc/dinomaly/tls/` | VERIFIED |
| Container logs | Docker json-file, 20 MB × 5 per container | — | `/var/lib/docker/containers/…` | VERIFIED |
| Job logs | `train.log` / `test.log` files beside the results | data root | data root | VERIFIED |
| Runner liveness | `/tmp/runner-alive` (mtime) | runner tmpfs | — | VERIFIED |
| Temporary files, caches | tmpfs `/tmp` (512 MiB backend/runner, 64 MiB proxy); `HOME=/tmp/home` (torch hub cache — the DINOv3 loader copies its 327 MB weight file there, ML-11); `MPLCONFIGDIR=/tmp/matplotlib` | `/tmp` | lost at restart | VERIFIED |
| Database dumps | manual `pg_dump -Fc` files | — | `/home/ubuntu/backups/` (same disk) | VERIFIED |

### Project folder layout

Defined by [storage.py:1-115](../backend/app/storage.py#L1-L115) (`ProjectStorage`, `PROJECT_FOLDERS`):

```text
/dinomaly_data/                        (host: /data/dinomaly)
├── .platform/views/                   preview cache (paths.state)
└── <client slug>/<project slug>/
    ├── datasets/<name>/               train/good, test/good, test/<defect>, ground_truth/<defect>
    │   └── <name>/<category>/…        multi-category datasets (+ hidden .dinomaly-categories.json marker)
    ├── checkpoints/<name>.pth|.json
    │   └── evaluations/<checkpoint>/{evaluation_vN, visualization_vN}/
    ├── experiments/<dataset>_vN/
    └── yolo_models/*.pt
```

* Slugs are made from the names at creation (letters, digits, `.`, `_`, `-`; max 64) and **never change**, so renaming a
  client or project never moves files ([storage.py:28-43](../backend/app/storage.py#L28-L43)).
* `datasets`, `checkpoints`, `experiments` are reserved client slugs (pre-project layout,
  [storage.py:21-23](../backend/app/storage.py#L21-L23)).
* Every path is resolved and checked to stay inside the data root (`inside()`, [storage.py:59-60](../backend/app/storage.py#L59-L60)).
* New project folders copy the data root's mode bits ([storage.py:78-87](../backend/app/storage.py#L78-L87)).

### Permissions on the data root

`/data/dinomaly`: owner `ubuntu`, group `dinomaly`, mode `2775` (setgid) with default ACL `g:dinomaly:rwx`. Containers
run as uid/gid `1000:1000` (`DINOMALY_UID/GID`). This lets both the containers and terminal users in the `dinomaly`
group write into project folders. VERIFIED (`ls -la`, `getfacl`).

### Path portability

* `training_jobs.experiment_dir/log_path/progress_path`, `evaluation_jobs.dataset_path/output_dir/log_path` and the
  checkpoint sidecar JSON files contain **container paths** (`/dinomaly_data/...`). VERIFIED (DB values).
* Therefore the host folder can move anywhere (`DINOMALY_DATA_HOST_PATH`), but the **container mount point must remain
  `/dinomaly_data`** — or stored paths would need rewriting. See [09_REPRODUCTION_ON_NEW_SERVER.md](09_REPRODUCTION_ON_NEW_SERVER.md).
* The host path is only displayed in the UI through `paths.data_display_root` (`/data/dinomaly`).

## 5. Retention and deletion

Nothing on the data root is deleted automatically except abandoned upload staging. All other deletes are explicit actions.

| What | When it is removed | Code | Status |
|---|---|---|---|
| Abandoned upload staging folders | older than 24 h; swept in that project when the next upload starts | [upload_service.py:65](../backend/app/services/upload_service.py#L65), [:214-228](../backend/app/services/upload_service.py#L214-L228), [:242](../backend/app/services/upload_service.py#L242) | CODE VERIFIED |
| Expired / idle login sessions | at each successful login (`expires_at <= now` or idle longer than `session_idle_days`) | [auth_repository.py:87-90](../backend/app/repositories/auth_repository.py#L87-L90), [auth_service.py:100](../backend/app/services/auth_service.py#L100) | CODE VERIFIED |
| Old login failures | older than `login_window_seconds`, cleared on the next failed attempt; cleared for the key on success | [auth_service.py:86](../backend/app/services/auth_service.py#L86), [:99](../backend/app/services/auth_service.py#L99) | CODE VERIFIED |
| Dataset | admin delete (folder removed) | [asset_service.py:135](../backend/app/services/asset_service.py#L135) | CODE VERIFIED |
| Checkpoint | admin delete: `.pth`, sidecar `.json`, **its whole `evaluations/<checkpoint>/` folder** and its archive row; refused while a job uses it | [asset_service.py:178-208](../backend/app/services/asset_service.py#L178-L208) | CODE VERIFIED |
| Experiment / run / single evaluation / visualisation | admin delete actions | [asset_service.py:210-255](../backend/app/services/asset_service.py#L210-L255), [evaluation_service.py:252](../backend/app/services/evaluation_service.py#L252), [visualization_service.py:83](../backend/app/services/visualization_service.py#L83), [queue_service.py:431](../backend/app/services/queue_service.py#L431) | CODE VERIFIED |
| Project | admin delete with exact-name confirmation if it holds anything: folder renamed to `.deleting-*`, rows deleted in one transaction, then the folder removed; rolled back if the DB part fails | [asset_service.py:257-295](../backend/app/services/asset_service.py#L257-L295) | CODE VERIFIED |
| Client | only when it has no projects (otherwise archived) | [project_service.py:253](../backend/app/services/project_service.py#L253) | CODE VERIFIED |
| User | **soft delete**: row kept, e-mail anonymised, hash replaced, sessions removed | [account_service.py:196-209](../backend/app/services/account_service.py#L196-L209) | CODE VERIFIED |
| Checkpoint "archive" | only a DB flag; the file stays | [checkpoint_archive_service.py](../backend/app/services/checkpoint_archive_service.py) | CODE VERIFIED (0 rows) |
| Preview cache, job history rows, container logs | never pruned by the app (logs rotate via Docker: 5 × 20 MB) | — | CODE VERIFIED |

Deleted files are **not recoverable** except from backups ([README.md:144](../README.md#L144)), and there is no file backup (§6).

## 6. Backup and restore

### Current reality (VERIFIED, USR-01)

| Item | State |
|---|---|
| Scheduled DB backup (cron, systemd timer) | **none** |
| Manual DB dumps | `pg_dump` custom-format files in `/home/ubuntu/backups/` taken before each deploy, e.g. `dinomaly-db-pre-v2-20261108-1710.dump` (latest, ~43 KB). Same disk as production. |
| Data root backup | **none**. A hard-link copy `dinomaly-data-pre-projects-20261023-0257/` exists but shares inodes with the live files, so it does not protect against in-place corruption and is outdated |
| Off-site / off-host copy | **none** (owner-confirmed) |
| Backbone weights | only copy is in `/home/ubuntu/Dinomaly2/…/weights` (re-downloadable from the publishers) |
| `/etc/dinomaly` (config, secrets, TLS) | only on the host; older copies `*.pre-*` beside the files |
| Restore ever tested | UNVERIFIED (no evidence of a restore drill) |

Risk: a single disk failure loses the database, all checkpoints and all datasets. Severity and recommendations:
[10_SECURITY_AND_TECHNICAL_DEBT.md](10_SECURITY_AND_TECHNICAL_DEBT.md).

### Commands valid for this deployment

Run from the repository root on the server. `-T` disables the TTY so the redirect produces a clean binary file.

```sh
DC="docker compose --env-file /etc/dinomaly/dashboard.docker.env -f deploy/compose.yaml"

# Database dump (custom format, same as the existing files)
$DC exec -T postgres pg_dump -U dinomaly -d dinomaly -Fc \
  > /home/ubuntu/backups/dinomaly-db-<label>-$(date -u +%Y%m%d-%H%M%S).dump

# Check a dump is readable (lists its contents; changes nothing)
$DC exec -T postgres pg_restore -l < /home/ubuntu/backups/<file>.dump

# Data root and configuration (copy to ANOTHER machine/disk; <BACKUP_HOST> is a placeholder)
rsync -aHAX /data/dinomaly/ <BACKUP_HOST>:/backups/dinomaly-data/
sudo rsync -a /etc/dinomaly/ <BACKUP_HOST>:/backups/etc-dinomaly/   # contains secrets: keep the target private
```

The `pg_restore -l` check was run read-only against the latest dump on 2026-11-08 (13 table-data entries). VERIFIED.
The runbook's plain-SQL variant (`pg_dump … > file.sql`, [deploy/README.md:130](../deploy/README.md#L130)) is also valid.

Restore into the production database (**destructive**; not exercised during the investigation — NEEDS VERIFICATION
before relying on it). Only with no job queued or running:

```sh
$DC stop backend runner proxy
$DC exec -T postgres pg_restore -U dinomaly -d dinomaly --clean --if-exists --no-owner \
  < /home/ubuntu/backups/<file>.dump
$DC up -d backend runner proxy
```

Restoring the database without the matching data root (or vice versa) leaves rows pointing at missing files or files
without rows; restore both from the same point in time. Restoring onto a new server: [09_REPRODUCTION_ON_NEW_SERVER.md](09_REPRODUCTION_ON_NEW_SERVER.md).
Operational procedures: [14_OPERATIONS_AND_TROUBLESHOOTING.md](14_OPERATIONS_AND_TROUBLESHOOTING.md).

## 7. Persistence risks

| ID | Risk | Severity | Evidence |
|---|---|---|---|
| DS-1 | Disk 99 % full (5.4 GB free); checkpoints ~1 GB each; DB, data root, Docker images share one filesystem; uploads need 6 GiB free ([upload_service.py:60](../backend/app/services/upload_service.py#L60)) | Critical | `df` |
| DS-2 | No scheduled or off-site DB backup | High | USR-01 |
| DS-3 | Data root (28 GB) has no backup | High | listing, USR-01 |
| DS-4 | ~~Weights lived inside another repository's folder~~ — resolved 2026-11-09: they are now in this repository's git-ignored weights folder | Low | STO-02 |
| DS-5 | Stored container paths tie data to the `/dinomaly_data` mount point | Low | DB values |
