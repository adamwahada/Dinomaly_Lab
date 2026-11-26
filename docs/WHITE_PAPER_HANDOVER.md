# Dinomaly Lab

Reference document for whoever takes over the platform. State as of 16 November 2026: production on images `v7`,
database schema `0013`. Detailed documentation lives in `docs/` (see section 11).

## 1. What it is

A self-hosted web platform to **train, evaluate and visualise unsupervised anomaly-detection models** (Dinomaly) on
images of industrial parts. The model learns only what a *good* part looks like and flags what differs, so no defect
labels are needed for training.

- **Users:** internal engineers and data people; two account types, administrator and member.
- **Organisation:** all work belongs to a client → project; each project has its own folder on disk.
- **Scope:** batch training and evaluation on datasets stored on the server. One server, one NVIDIA V100 (16 GB).
- **Not in scope today:** online inference, camera or line integration, model comparison views, several GPUs.

## 2. How it works

```
Browser ──HTTPS :8091──> proxy (nginx: TLS, built React UI)
                            │ /api
                            ▼
                         backend (FastAPI) ──SQL──> postgres 16
                            │                           ▲
                            │                           │ claims jobs
                            │                        runner ──> workers ──> GPU
                            │                           │   (train / evaluate / visualise)
                            └──> /data/dinomaly <───────┘   shared data folder
```

- **Four containers** (Docker Compose project `dinomaly`): `proxy`, `backend`, `runner`, `postgres`.
- **The backend never runs ML.** It validates a request and writes a job row. The **runner** claims the next job from
  PostgreSQL (`SELECT … FOR UPDATE SKIP LOCKED`) and starts a worker process. Backend and runner talk only through the
  database and the shared data folder, so restarting the web side never stops a training.
- **One training at a time, one evaluation at a time.** Trainings are queued and start when the GPU has enough free
  memory. Evaluations and visualisations are not queued: one runs at a time, alongside a training only if the GPU has
  room, otherwise the request answers "busy" (409).
- **Live updates:** the browser keeps one Server-Sent Events stream (`/api/events`); pages refresh by themselves.

## 3. How a training is created

![How a training is created, step by step](diagrams/training_flow.png)

1. **Form (steps 1–3).** The user picks a ready dataset and the settings. While typing, the page asks the backend
   whether the run fits in GPU memory and shows the largest batch size that fits.
2. **Request (steps 4–6).** "Train" sends `POST /api/train`. The backend checks the dataset (it has `train/good`), the
   sizes, that the backbone's weights are on the server and that the run fits in memory, then writes a `training_jobs`
   row with status **waiting** at the end of the queue.
3. **Start (steps 7–9).** At once, then every 8 seconds, the backend looks whether the job can start: nothing else
   runs on the GPU, the queue is not frozen and the GPU has enough free memory. It then picks a unique checkpoint name,
   creates the experiment folder `experiments/<dataset>_vN/` with its `config.json`, and marks the job **starting**.
4. **Claim (steps 10–12).** The runner claims the job (one runner per job), starts the training worker as its own
   process on the GPU, and the worker marks the job **running**.
5. **Training (steps 13–15).** The worker writes `train.log` and `progress.json` in the experiment folder; the runner
   reports every few seconds that the process is alive; the page shows progress and log, refreshed every 3 seconds.
6. **End (steps 16–18).** The checkpoint is published as `checkpoints/<name>.pth` with a `<name>.json` of its settings,
   and the job is marked **finished**. A crash marks it **failed**; "Stop" marks it **stopped**.

| Status | Meaning |
|---|---|
| waiting / frozen | in the queue / held in the queue |
| starting | chosen to run, experiment folder created, waiting for the runner |
| running | the worker is training on the GPU |
| stopping → stopped | stop asked → process ended, nothing published |
| finished / failed | checkpoint published / error recorded on the job |

## 4. How an evaluation or a visualisation runs (inference)

There is no online inference: the platform's inference is a **batch run of a checkpoint on a dataset's test images**. An
*evaluation* turns the scores into metrics; a *visualisation* turns them into pictures and a decision per image. Both
follow the same path.

![How an evaluation or a visualisation runs, step by step](diagrams/evaluation_flow.png)

1. **Choice (steps 1–3).** On a checkpoint, the user picks a dataset of the project and the options: post-processing
   (YOLO zones, green board); for a visualisation also the drawing (heatmap or red boxes), the threshold (best-F1 or own
   value, per category) and how many images. The page shows whether the GPU has room.
2. **Request (steps 4–7).** The backend checks the dataset (train/test layout), the options (post-processing only on RGB
   datasets), that no other evaluation runs and that the GPU has the measured need plus a margin free; a training that
   started less than 3 minutes ago must settle first. If not, it answers 409 "busy" and nothing is queued. Otherwise it
   creates `checkpoints/evaluations/<checkpoint>/evaluation_vN/` (or `visualization_vN/`) with its `config.json` and an
   `evaluation_jobs` row with status **starting**.
3. **Claim (steps 8–10).** As for a training: the runner claims the job, starts the evaluation worker on the GPU, the job
   is **running**.
4. **Scoring (step 11 and the loop).** The worker loads the checkpoint and, for every test image: resize and crop as in
   training → encoder and decoder → anomaly map → optional post-processing (zones, green board) → image score (mean of the
   top 1 % of the map).
5. **Results (steps 12–15).**
   - *Evaluation:* scores are compared with the real classes and the masks → `metrics.json`, `metrics.csv`,
     `individual_scores.csv` (per category too); a copy of the metrics is stored on the job row.
   - *Visualisation:* the threshold gives each image a decision (good or bad) → one picture per image, original next to
     result, in `panels/`, plus `records.json` (class, score, decision per image) and `visualization.json` (summary).
6. **Viewing (steps 16–17).** Evaluation results are listed under the checkpoint with their settings. A visualisation
   opens as a gallery with filters, the confusion matrix (TN, FP, FN, TP with percentages) and the ranked score table.

## 5. Functions

| Area | What a user can do |
|---|---|
| Accounts | Sign in (e-mail + password), see and end own sessions; admins create, ban, reset and delete accounts |
| Access | Hide whole clients or single projects from a member account (deny-list) |
| Clients & projects | Create, edit, archive (read-only), delete (admins, confirmed) |
| Datasets | Browse, upload (zip, images, folder), split good/bad → train/test, clone, colour-convert (HSV, HS, Lab-a, hue), merge, rename, multi-category datasets |
| Image editing | Move images between `train/good`, `test/good`, `test/bad`; delete to a deleted box; restore; wipe (admins); full history |
| Training | Choose backbone, size, input mode, iterations, batch, image/crop size; memory guard refuses runs that cannot fit; live progress and log |
| Queue & GPU | Reorder, freeze, inspect jobs; GPU panel names every process using the GPU |
| Sessions | Experiment folders with status, configuration, log, tags |
| Checkpoints | List, inspect settings, download, rename, archive, delete |
| Evaluation | Image and pixel metrics on a test split; optional YOLO-zone and green-board post-processing |
| Visualisation | Heatmap or red-box gallery, thresholds (best-F1 or manual, per category), confusion matrix with %, ranked score table; same post-processing as evaluation |

## 6. Machine-learning core

1. **Data:** MVTec layout — `train/good`, `test/good`, `test/bad`, optional masks in `ground_truth/bad`.
2. **Model:** a frozen DINO encoder (Vision Transformer, 8 layers tapped) → noisy MLP bottleneck → decoder of 8
   linear-attention blocks. Only the bottleneck and decoder are trained, on good images only.
3. **Score:** anomaly map = 1 − cosine similarity between encoder and decoder features, blurred; image score = mean of
   the top 1 % of pixels.
4. **Metrics:** image AUROC, AP, F1; pixel AUROC, AP, F1, AUPRO; best-F1 threshold (reported).
5. **Post-processing (optional):** keep anomalies only inside zones found by a YOLO model (N boxes per class), ignore
   plain green board areas.
6. **Backbones available:** DINOv2-reg small, base, large; DINOv3 small, base. DINOv3 large has no weights.

## 7. Code map

| Folder | Role |
|---|---|
| `frontend/` | React 19 + TypeScript SPA, built by Vite; pages in `src/pages`, API wrapper `src/api/client.ts` |
| `backend/app/api/` | FastAPI routes (16 routers + a catch-all, 96 endpoints) and guards (signed-in, admin, same-origin, project scope) |
| `backend/app/services/` | Business logic: datasets, uploads, queue, GPU, checkpoints, evaluation, visualisation, accounts |
| `backend/app/db/models.py` | **The database tables** (SQLAlchemy); changes need a migration in `backend/migrations/versions/` |
| `backend/cli/` | Operator tools: `manage_users` (first admin, password reset), `measure_training_memory` |
| `training/` | Runner service, workers, training/evaluation execution, terminal commands |
| `dataset_ops/` | Dataset layout, split, clone, convert, merge, masks, image groups, YOLO zones, post-processing |
| `dinomaly_core/` | The Dinomaly model code, kept as published; `runner.py` and `visualization.py` are the platform's entry points into it |
| `deploy/` | Compose file, Dockerfiles, nginx config, certificate renewal |
| `tests/backend/` | 364 backend tests (pytest, real PostgreSQL) |

## 8. Data, storage and configuration

**Database (PostgreSQL, ~9 MB):** 14 application tables, 13 Alembic migrations (head `0013`).

| Group | Tables |
|---|---|
| Accounts & access | `users`, `login_sessions`, `login_failures`, `access_denials`, `app_settings` |
| Organisation | `clients`, `projects` (every work row belongs to a project) |
| Jobs | `training_jobs`, `evaluation_jobs`, `queue_state` |
| Results & tags | `checkpoint_archives`, `session_tags` |
| Dataset edits | `dataset_trash`, `dataset_image_events` |

Training settings and metrics are stored as JSON columns; rows reference files by **container path** (`/dinomaly_data/…`).

**Files:**

| Host path | In containers | Content |
|---|---|---|
| `/data/dinomaly/<client>/<project>/` | `/dinomaly_data/…` | `datasets/`, `checkpoints/` (+ `evaluations/`), `experiments/`, `yolo_models/` |
| `/home/ubuntu/Dinomaly2_Lab/dinomaly_core/backbones/weights/` | `/weights` (read-only) | Backbone weights; git- and docker-ignored |
| `/etc/dinomaly/` | read-only | `dashboard.docker.env` (image tag, ports, paths), `platform.yaml` (app settings), secret files, TLS |
| Docker volume `dinomaly_pgdata` | postgres | The database |

**Authentication:** server-side sessions. The browser holds a random token in an HttpOnly, Secure, SameSite=Strict
cookie; the database stores only its keyed hash. Passwords are scrypt hashes. Sessions last 7 days at most, 3 days idle.
Changes require a same-origin request. There are **no API tokens** for machines yet.

## 9. Operating it

**Access:** `https://<SERVER_IP>:8091`. Certificate: Let's Encrypt IP certificate (6 days), renewed by the systemd timer
`dinomaly-cert-renew.timer` (needs port 80 during renewal).

**Compose shortcut:** `DC="docker compose --env-file /etc/dinomaly/dashboard.docker.env -f deploy/compose.yaml"`

**Deploying a new version `vN`:**
1. Check nothing runs: no training or evaluation in status running.
2. Dump the database:
   `$DC exec -T postgres pg_dump -U dinomaly -d dinomaly -Fc > ~/backups/dinomaly-db-pre-vN-$(date -u +%Y%m%d-%H%M).dump`
3. Build. The backend image is a **thin layer** on the previous tag (a full build needs ~25 GB of disk):
   ```
   FROM dinomaly-backend:v<N-1>
   RUN rm -rf /app/backend /app/training /app/dataset_ops /app/dinomaly_core
   COPY backend /app/backend
   COPY training /app/training
   COPY dataset_ops /app/dataset_ops
   COPY dinomaly_core /app/dinomaly_core
   ```
   `docker build -f <that file> -t dinomaly-backend:vN .`, then `DINOMALY_IMAGE_TAG=vN $DC build proxy`.
4. Back up the env file (`cp -p /etc/dinomaly/dashboard.docker.env{,.pre-vN}`) and set `DINOMALY_IMAGE_TAG=vN`.
5. If there is a migration: rehearse it on a restored copy of the dump, then
   `$DC run --rm --no-deps --entrypoint alembic backend -c backend/alembic.ini upgrade head`.
6. `$DC up -d --no-deps backend proxy runner` (Postgres is never recreated).
7. Verify: three containers healthy, UI answers 200, `alembic_version`, row counts unchanged, no errors in the logs.

**Rollback:** restore `dashboard.docker.env.pre-vN`, run step 6 again (previous images are kept). A migration is undone
with `alembic downgrade <previous>`.

**Tests:** backend — `DINOMALY_TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5436/postgres python -m pytest
tests/backend -q` against the throwaway container `dinomaly-projects-test-pg` (one session at a time). Frontend — no Node
on the host: run `tsc --noEmit && vite build` inside a `node:24` container.

**Accounts from the terminal:** `python -m backend.cli.manage_users add | list | disable | enable | password`, run inside
the backend container.

## 10. Rules to keep

1. **Never stop or recreate the runner while a job runs.** Backend and proxy can be recreated at any time.
2. **Dump the database before any deploy**, rehearse migrations on a copy, keep the previous image tag and env file.
3. **No secrets in the repository, YAML, env files, logs or docs.** Docs use `<SERVER_IP>`.
4. **Do not change the Dinomaly algorithm** in `dinomaly_core/`; platform features go in `backend/`, `training/`, `dataset_ops/`.
5. **Store dataset images upright with no EXIF orientation flag.** Dinomaly ignores EXIF while YOLO and the browser apply
   it, so a flagged image is seen in two different directions.
6. **Keep the `/dinomaly_data` mount point** when moving data: database rows store container paths.
7. **No customer or project specifics** in documentation or slides.

## 11. Where to look

| Need | Document |
|---|---|
| Overview and index | `docs/README.md` |
| Every function, workflow | `docs/03_FEATURES_AND_WORKFLOWS.md`, `docs/RFC-0001_PLATFORM_FUNCTIONALITIES.md` |
| Architecture | `docs/04_SYSTEM_ARCHITECTURE.md` |
| ML pipeline | `docs/05_MACHINE_LEARNING_PIPELINE.md` |
| Database and storage | `docs/06_DATABASE_AND_STORAGE.md`, `docs/inventory/database_schema.md` |
| Configuration | `docs/07_CONFIGURATION_AND_ENVIRONMENT.md` |
| Deployment, new server | `docs/08_PRODUCTION_DEPLOYMENT.md`, `docs/09_REPRODUCTION_ON_NEW_SERVER.md` |
| Security, technical debt | `docs/10_SECURITY_AND_TECHNICAL_DEBT.md` |
| API | `docs/12_API_REFERENCE.md` |
| Day-to-day operations | `docs/14_OPERATIONS_AND_TROUBLESHOOTING.md` |
| Repository | `github.com/adamwahada/Dinomaly_Lab` (branch `main`) |
