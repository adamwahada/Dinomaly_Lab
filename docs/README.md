# Dinomaly Platform — Technical Documentation

Internal engineering documentation for the Dinomaly anomaly-detection platform: what it is, how it is built, how it runs
in production, and how to reproduce it on another server.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

---

## What this application is

A self-hosted web platform for **training and evaluating unsupervised anomaly-detection models on images of industrial parts and products**.
A user prepares an image dataset of good samples (plus good and defective test images), trains a
[Dinomaly](https://github.com/guojiajeremy/Dinomaly) model on the server's GPU, evaluates it on a test split, and
inspects heatmaps, red-box overlays and metrics. The model learns only what a *good* sample looks like, so no defect
labels are needed for training.

**Problem it solves:** it turns a research algorithm, previously run by hand from scripts, into a shared tool. Datasets,
trainings, checkpoints and results are organised by client and project, and GPU jobs are queued so that two trainings
never fight for the single GPU.

**Who uses it:** internal engineers and data people working on client visual-inspection projects. There are two account
types: administrators, who manage accounts and are the only ones who can delete clients and projects, and regular
accounts, which can be restricted to specific clients or projects.

**What it is not:** there is no online inference API and no camera or line integration. Evaluation runs as batch jobs on
datasets stored on the server.

## Main capabilities

| Area | What you can do | Details |
|---|---|---|
| Accounts & access | Log in, change password, admin user management, per-account client/project restrictions | [03](03_FEATURES_AND_WORKFLOWS.md) |
| Clients & projects | Organise all work by client → project; each project has its own folder on disk | [03](03_FEATURES_AND_WORKFLOWS.md), [06](06_DATABASE_AND_STORAGE.md) |
| Datasets | Upload, split into the train/test layout, clone, colour-convert, merge, rename, multi-category datasets, previews | [03](03_FEATURES_AND_WORKFLOWS.md) |
| Training | Queue GPU trainings (backbone, size, iterations, batch, image/crop size), refused upfront if it would not fit in GPU memory, live progress and logs | [05](05_MACHINE_LEARNING_PIPELINE.md) |
| Checkpoints | List, tag, rename, download, archive, delete | [03](03_FEATURES_AND_WORKFLOWS.md) |
| Evaluation | Image and pixel metrics on a dataset's test split, optional YOLO-zone and green-board post-processing | [05](05_MACHINE_LEARNING_PIPELINE.md) |
| Visualisation | Heatmap and red-box galleries, confusion matrix, per-category thresholds | [05](05_MACHINE_LEARNING_PIPELINE.md) |
| Live updates | Pages refresh by themselves when jobs or data change (Server-Sent Events) | [04](04_SYSTEM_ARCHITECTURE.md) |

Implemented-but-broken or unused parts are listed honestly in [13_DEAD_CODE_AND_UNUSED_COMPONENTS.md](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md).
The main ones are DINOv3 small/large, the never-used checkpoint archive, and `input_mode: auto`, which always means RGB.

## Architecture at a glance

```mermaid
flowchart LR
  user["Browser<br/>React SPA"] -->|"HTTPS :8091"| proxy["proxy<br/>nginx: TLS, static UI, /api"]
  proxy -->|"HTTP :8000"| backend["backend<br/>FastAPI: API, queue, live updates"]
  backend --> db[("postgres<br/>PostgreSQL 16")]
  runner["runner<br/>claims GPU jobs"] --> db
  runner -->|"spawns"| workers["training / evaluation<br/>worker processes"]
  workers --> gpu["NVIDIA V100 16 GB"]
  backend --> data[("/data/dinomaly<br/>datasets, checkpoints, results")]
  workers --> data
  workers --> weights[("backbone weights<br/>read-only")]
```

All four boxes with a name in lower case are Docker Compose containers on a single server. The browser only ever talks
to the proxy. The backend schedules jobs in PostgreSQL. The runner picks them up and runs them on the GPU in separate
processes. Images, checkpoints and results are files on the host's data folder; the database holds accounts, projects,
the job queue and metadata. Full explanation: [04_SYSTEM_ARCHITECTURE.md](04_SYSTEM_ARCHITECTURE.md).

## How anomaly detection works (high level)

1. A frozen, pretrained **DINOv2** vision transformer encodes each image into feature maps.
2. A small trainable bottleneck and decoder learn to **reconstruct those features for good boards only**.
3. At test time, wherever the reconstruction differs from the encoder's features (1 − cosine similarity), the
   region is unusual. This gives a **pixel anomaly map**. The image score is the mean of the top 1% of map values.
4. A threshold chosen for best F1 on the test split turns scores into good/defective decisions. Optional
   post-processing keeps only anomalies inside YOLO-detected zones and on the green board area.

Step-by-step pipeline, parameters and outputs: [05_MACHINE_LEARNING_PIPELINE.md](05_MACHINE_LEARNING_PIPELINE.md).

## Technology stack

| Layer | Technology (actually used) |
|---|---|
| Frontend | React 19, React Router 8, TypeScript 7, Vite 8 (build) |
| Backend | Python 3.12, FastAPI 0.156 / Starlette / Pydantic 2, Uvicorn (1 process), SQLAlchemy 2.1, psycopg 3, Alembic |
| Database | PostgreSQL 16.14 (container) |
| ML / CV | PyTorch 2.9 (CUDA 12.8), Dinomaly + vendored DINOv2, scikit-learn, scikit-image, OpenCV, Pillow, Ultralytics YOLO (post-processing) |
| Infrastructure | Docker 29 + Compose, NVIDIA Container Toolkit, nginx 1.28 (inside the proxy container), Let's Encrypt via certbot + systemd timer |

Not used: Redis/Celery or any message queue, Kubernetes, Gunicorn, host-level nginx, cloud services, monitoring, CI/CD.
Full list with versions, and the installed-but-unused packages: [11_DEPENDENCIES_AND_TECH_STACK.md](11_DEPENDENCIES_AND_TECH_STACK.md).

## Where things live

| What | Where | Details |
|---|---|---|
| Database | PostgreSQL container `postgres`, Docker volume `dinomaly_pgdata`, not published on the host | [06](06_DATABASE_AND_STORAGE.md) |
| Datasets, checkpoints, experiments, evaluation results, YOLO models | Host `/data/dinomaly`, mounted at `/dinomaly_data` in the containers | [06](06_DATABASE_AND_STORAGE.md) |
| Backbone weights | Host folder mounted read-only at `/weights` | [06](06_DATABASE_AND_STORAGE.md), [09](09_REPRODUCTION_ON_NEW_SERVER.md) |
| Production settings, secrets, TLS | Host `/etc/dinomaly/` (never in git) | [07](07_CONFIGURATION_AND_ENVIRONMENT.md) |
| Database backups | Manual dumps in `/home/ubuntu/backups` on the **same disk**, with no off-site copy | [06](06_DATABASE_AND_STORAGE.md), [10](10_SECURITY_AND_TECHNICAL_DEBT.md) |

## How it is deployed

One Ubuntu server with one NVIDIA V100 runs the Compose project `dinomaly` from `deploy/compose.yaml`. It has four
containers: `proxy`, `backend`, `runner` and `postgres`. The app images carry an explicit version tag (currently `v3`),
and Postgres is pinned to `16.14-alpine`. Only HTTPS port 8091 is published, plus port 80 briefly during certificate
renewal. Database migrations are run by hand and never at startup. Details: [08_PRODUCTION_DEPLOYMENT.md](08_PRODUCTION_DEPLOYMENT.md);
day-to-day commands: [14_OPERATIONS_AND_TROUBLESHOOTING.md](14_OPERATIONS_AND_TROUBLESHOOTING.md);
moving to another server: [09_REPRODUCTION_ON_NEW_SERVER.md](09_REPRODUCTION_ON_NEW_SERVER.md).

> **Current risks to know before presenting or operating** (details in [10](10_SECURITY_AND_TECHNICAL_DEBT.md)):
> the server disk is 99% full, there is no automatic or off-site backup, and port 8091 is open to the Internet with no
> firewall.

## Getting started as a developer

1. Read this page, then [02_REPOSITORY_STRUCTURE.md](02_REPOSITORY_STRUCTURE.md) to find your way around the code.
2. Follow a feature end to end with [inventory/feature_code_mapping.md](inventory/feature_code_mapping.md) and
   [12_API_REFERENCE.md](12_API_REFERENCE.md).
3. Local development and backend tests (a throwaway PostgreSQL container, never production) are covered in
   [14_OPERATIONS_AND_TROUBLESHOOTING.md](14_OPERATIONS_AND_TROUBLESHOOTING.md) and `tests/README.md`.
4. Before deploying, read the deploy procedure in [08](08_PRODUCTION_DEPLOYMENT.md). Use a new image tag, take a database
   dump first, and recreate the runner only when no job is running.

## Documentation map

| # | Document | Read it for |
|---|---|---|
| 01 | [Project overview](01_PROJECT_OVERVIEW.md) | Purpose, users, capabilities, what is complete and what is not |
| 02 | [Repository structure](02_REPOSITORY_STRUCTURE.md) | Every folder and important module |
| 03 | [Features and workflows](03_FEATURES_AND_WORKFLOWS.md) | Each feature from the UI down to DB and files |
| 04 | [System architecture](04_SYSTEM_ARCHITECTURE.md) | Components, communication, auth, workers, storage |
| 05 | [Machine learning pipeline](05_MACHINE_LEARNING_PIPELINE.md) | Model, training, evaluation, thresholds, post-processing, visualisation |
| 06 | [Database and storage](06_DATABASE_AND_STORAGE.md) | Schema, migrations, file layout, backups |
| 07 | [Configuration and environment](07_CONFIGURATION_AND_ENVIRONMENT.md) | Every setting, its source and precedence |
| 08 | [Production deployment](08_PRODUCTION_DEPLOYMENT.md) | What actually runs in production and how |
| 09 | [Reproduction on a new server](09_REPRODUCTION_ON_NEW_SERVER.md) | Step-by-step rebuild and migration checklist |
| 10 | [Security and technical debt](10_SECURITY_AND_TECHNICAL_DEBT.md) | Risks, severity, recommendations, strengths |
| 11 | [Dependencies and tech stack](11_DEPENDENCIES_AND_TECH_STACK.md) | Technologies and their real role |
| 12 | [API reference](12_API_REFERENCE.md) | Every endpoint |
| 13 | [Dead code and unused components](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md) | What exists but is not used |
| 14 | [Operations and troubleshooting](14_OPERATIONS_AND_TROUBLESHOOTING.md) | Start/stop, logs, health, common failures |

**Inventories** (reference tables): [environment variables](inventory/environment_variables.md) ·
[hardcoded values](inventory/hardcoded_values.md) · [database schema](inventory/database_schema.md) ·
[Docker services](inventory/docker_services.md) · [feature → code](inventory/feature_code_mapping.md) ·
[dependency usage](inventory/dependency_usage.md) · [infrastructure usage](inventory/infrastructure_usage.md)

**Diagrams** (Mermaid, validated with mermaid-cli): [system architecture](diagrams/system_architecture.mmd) ·
[request lifecycle](diagrams/request_lifecycle.mmd) · [database ERD](diagrams/database_erd.mmd) ·
[ML pipeline](diagrams/ml_pipeline.mmd) · [production deployment](diagrams/production_deployment.mmd)

> **Working tree vs. commit:** production runs image `v3` = commit 3c53ae3 plus **uncommitted** changes to the platform code:
> a clean-up (`backend/`, tests, one tool; see [13](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md)), editing the images of a dataset
> ([03 §27](03_FEATURES_AND_WORKFLOWS.md#27-edit-the-images-of-a-dataset), migration `0013`) and the matrix and Scores view of
> visualisations ([03 §19](03_FEATURES_AND_WORKFLOWS.md#19-visualisation-gallery)). `dinomaly_core/` is identical to the
> official code (`v2` held a trimmed copy; `v3` restored it). Line numbers in these documents refer to the working tree, which
> is what `v3` contains. Commit the changes before anyone rebuilds from git.

## Status labels

Every component and claim in these documents carries one of these labels:

| Label | Meaning |
|---|---|
| **VERIFIED** | Confirmed at runtime: seen running in production, executed, or observed in production data or logs |
| **CODE VERIFIED** | Confirmed by tracing the source code end to end, but not observed at runtime |
| **CONFIGURED BUT UNUSED** | Present in configuration or selectable, but not active in production |
| **DECLARED BUT NOT RUNNING** | Declared (e.g. a service or unit) but not running |
| **DEVELOPMENT ONLY** | Used only for local development or tests, never in production |
| **LEGACY** | Older or superseded implementation kept in the repository |
| **DEAD CODE** | No execution path reaches it |
| **UNVERIFIED** | Not enough evidence either way |
| **NEEDS VERIFICATION** | A claim that must be checked before relying on it |

## Sources and evidence

These documents are built from the Phase 1 investigation in
[`reverse_engineering/phase1/`](../reverse_engineering/phase1/INVESTIGATION_SUMMARY.md). Evidence IDs such as PRD-14 or
ML-11 refer to its [evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md). Changes made after the Phase 1
review (runner recreated on `v1`, Postgres tag pinned, DINOv3 load test) are recorded in its
[addendum](../reverse_engineering/phase1/ADDENDUM_2026-11-08.md). Production was inspected read-only, except for those
owner-approved changes.

These documents are **internal**: they contain source paths, infrastructure details and security findings. They contain
no passwords, keys or tokens. Secrets are referenced only by file path.
