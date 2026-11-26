# 02 — Repository Structure

The folder hierarchy of `/home/ubuntu/Dinomaly2_Lab`, what each module is responsible for, and whether it ends up in
production.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status labels follow [status labels](README.md#status-labels). Evidence IDs refer to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md).

---

## 1. Repository facts

| Item | Value |
|---|---|
| Branch / HEAD | `main` @ `3c53ae3` (2026-10-28) |
| Origin | GitHub `adamwahada/Dinomaly_Lab` (8 commits, all from 2026-10-27/28) |
| Tracked files | 307 (≈43 600 lines excluding images/JSON) |
| Languages | Python 3.12.3 (backend, workers, ML), TypeScript/React (frontend), nginx config, YAML, shell |
| Uncommitted changes (2026-11-08) | Postgres image pinned to `postgres:16.14-alpine` in [deploy/compose.yaml:31](../deploy/compose.yaml#L31), [deploy/README.md](../deploy/README.md) and [tests/README.md](../tests/README.md) (evidence PRD-15); untracked `reverse_engineering/`, `docs/` and the two instruction files |

## 2. What goes into production

Two images are built from the repository ([08_PRODUCTION_DEPLOYMENT.md](08_PRODUCTION_DEPLOYMENT.md)):

| Image | Built from | Contains | Used by containers |
|---|---|---|---|
| `dinomaly-backend:v3` | [deploy/Dockerfile.backend](../deploy/Dockerfile.backend) | `backend/`, `training/`, `dataset_ops/`, `dinomaly_core/` ([Dockerfile.backend:26-29](../deploy/Dockerfile.backend#L26-L29)) + `requirements.txt` packages | `backend`, `runner` |
| `dinomaly-proxy:v3` | [deploy/Dockerfile.frontend](../deploy/Dockerfile.frontend) | the built `frontend/` (static files) + [deploy/proxy/nginx.conf](../deploy/proxy/nginx.conf) | `proxy` |

**Not in any image:** `tests/`, `config/`, the backbone weights (excluded by
[.dockerignore](../.dockerignore) and mounted at run time instead), docs, and the reverse-engineering reports.

## 3. Top-level map

```text
Dinomaly2_Lab/
├── backend/          FastAPI application, DB models, migrations, admin CLI      → image (backend + runner)
├── training/         runner service, job workers, shared run setup, terminal CLIs → image
├── dataset_ops/      dataset layout, split, clone, merge, conversions, previews,
│                     post-processing (YOLO zones, green mask)                    → image
├── dinomaly_core/    Dinomaly model, training/evaluation loop, metrics,
│                     visualisation, vendored DINOv2/DINOv3                       → image
├── frontend/         React single-page app                                        → proxy image (built)
├── deploy/           Compose file, Dockerfiles, nginx config, env example,
│                     TLS renewal script + systemd units, runbook                  → used by the operator
├── config/           platform.example.yaml (tracked); platform.yaml (gitignored) → not in image
├── tests/            backend pytest suite (needs a throwaway Postgres)            → not in image
├── README.md, requirements.txt, requirements-test.txt, .python-version, .gitignore, .dockerignore
├── docs/             this documentation
└── reverse_engineering/  Phase 1 investigation reports (untracked)
```

| Path | Responsibility | In production image | Status |
|---|---|---|---|
| [README.md](../README.md) | Platform overview, environment contract, terminal commands, known limits | – | Documentation; some statements are stale (e.g. "ultralytics unused"), see [13](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md) |
| [requirements.txt](../requirements.txt) | Full pinned package snapshot (PyTorch cu128 index, FastAPI stack, ultralytics, …) | installed | VERIFIED; ≈62 packages not needed in production ([11](11_DEPENDENCIES_AND_TECH_STACK.md)) |
| [requirements-test.txt](../requirements-test.txt) | pytest, httpx | no | DEVELOPMENT ONLY |
| [.python-version](../.python-version) | `3.12.3`; the backend Dockerfile checks it | build check | VERIFIED |
| [.gitignore](../.gitignore), [.dockerignore](../.dockerignore) | Keep data, weights, checkpoints, secrets, server config out of git and images | – | VERIFIED |
| `reverse_engineer_phase1.md`, `reverse_engineer_phase2.md` | Instructions for this documentation work (untracked) | – | n/a |

## 4. `backend/` — web application

### 4.1 `backend/app/` (core)

| File | Responsibility |
|---|---|
| [`__main__.py`](../backend/app/__main__.py) | Entry point `python -m backend.app`: loads settings, refuses unsafe binding, starts uvicorn with **one worker** ([__main__.py:33-43](../backend/app/__main__.py#L33-L43)) |
| [`main.py`](../backend/app/main.py) | `create_app()`: services, worker launcher (runner hand-off or inline), queue poller thread, change watcher, middleware, route-guard check at startup ([main.py:52-74](../backend/app/main.py#L52-L74)) |
| [`config_loader.py`](../backend/app/config_loader.py) | Loads and validates the platform YAML (`DINOMALY_CONFIG`) — see [07](07_CONFIGURATION_AND_ENVIRONMENT.md) |
| [`storage.py`](../backend/app/storage.py) | Project folder layout `<data_root>/<client slug>/<project slug>/{datasets,checkpoints,experiments,yolo_models}` |
| [`db/models.py`](../backend/app/db/models.py), [`db/engine.py`](../backend/app/db/engine.py) | SQLAlchemy tables and engine (schema in [06](06_DATABASE_AND_STORAGE.md)) |
| [`schemas/auth.py`](../backend/app/schemas/auth.py), [`schemas/projects.py`](../backend/app/schemas/projects.py) | Pydantic request models |
| `schemas/datasets.py` | Split request model, had **no importer** (DEAD CODE): file removed 2026-11-08, live since image v2 (code not yet committed) |

### 4.2 `backend/app/api/` (HTTP layer)

| File | Responsibility |
|---|---|
| [`router.py`](../backend/app/api/router.py) | Assembles the 17 routers; the `/api/*` fallback must stay last |
| [`dependencies.py`](../backend/app/api/dependencies.py) | Guards: body size, same-origin check, signed-in user, admin |
| [`access.py`](../backend/app/api/access.py) | Per-request access object; masking of GPU, queue and job data for restricted accounts |
| [`project_scope.py`](../backend/app/api/project_scope.py) | Resolves `project_id` to the project's folders and per-project services |
| [`errors.py`](../backend/app/api/errors.py) | Error shape `{"error": message}` and exception mapping |
| [`routes/`](../backend/app/api/routes) | `health, auth, users, clients, assets, logs, datasets, uploads, training, queue, evaluations, sessions, checkpoints, visualizations, events, fallback` — 96 endpoints, see [12_API_REFERENCE.md](12_API_REFERENCE.md) |

### 4.3 `backend/app/services/` (business logic, 24 modules)

| Module | Responsibility (from the module docstring) |
|---|---|
| [`auth_service.py`](../backend/app/services/auth_service.py) | Sign-in policy: password checks, server-side sessions, throttling |
| [`passwords.py`](../backend/app/services/passwords.py) | scrypt hashing and password rules |
| [`account_service.py`](../backend/app/services/account_service.py) | Account rules shared by the API and the CLI |
| [`access_service.py`](../backend/app/services/access_service.py) | Who may see which clients and projects |
| [`project_service.py`](../backend/app/services/project_service.py) | Clients and projects, and the project scope of every asset operation |
| [`dataset_service.py`](../backend/app/services/dataset_service.py) | Dataset browsing, previews, splitting |
| [`upload_service.py`](../backend/app/services/upload_service.py) | Uploads (zip, loose images, folders), checked before anything is kept |
| [`clone_service.py`](../backend/app/services/clone_service.py) | Dataset clones and colour conversions |
| [`merge_service.py`](../backend/app/services/merge_service.py) | Merging datasets into a new one |
| [`rename_service.py`](../backend/app/services/rename_service.py), [`references.py`](../backend/app/services/references.py) | Renaming datasets/checkpoints and rewriting every record that names them |
| [`asset_service.py`](../backend/app/services/asset_service.py) | Deleting datasets, checkpoints, sessions, run records, whole projects |
| [`queue_service.py`](../backend/app/services/queue_service.py) | Training queue: enqueue, launch when the GPU is ready, stop, delete |
| [`worker_launcher.py`](../backend/app/services/worker_launcher.py) | `RunnerHandoff` (production) or `WorkerLauncher` (inline child processes — CONFIGURED BUT UNUSED) |
| [`gpu_service.py`](../backend/app/services/gpu_service.py), [`training_memory.py`](../backend/app/services/training_memory.py) | GPU status from `nvidia-smi` + host `/proc`; measured memory tables for the fit check |
| [`evaluation_service.py`](../backend/app/services/evaluation_service.py) | Evaluation and visualisation job lifecycle |
| [`visualization_service.py`](../backend/app/services/visualization_service.py) | Reading saved visualisation runs and panels |
| [`checkpoint_service.py`](../backend/app/services/checkpoint_service.py), [`checkpoint_archive_service.py`](../backend/app/services/checkpoint_archive_service.py) | Checkpoint metadata, evaluations, archive marks |
| [`session_service.py`](../backend/app/services/session_service.py) | Training sessions (experiment folders) and tags |
| [`log_service.py`](../backend/app/services/log_service.py) | Run/evaluation log files |
| [`yolo_models.py`](../backend/app/services/yolo_models.py) | A project's YOLO `.pt` files and their classes |
| [`change_feed.py`](../backend/app/services/change_feed.py) | Live updates: change watcher + SSE event hub |

### 4.4 Other backend folders

| Path | Responsibility | Status |
|---|---|---|
| [`backend/app/repositories/`](../backend/app/repositories) | SQL access: `auth_repository`, `job_repository` (queue row lock), `project_repository`, `tag_repository` | VERIFIED |
| [`backend/migrations/`](../backend/migrations) + [`backend/alembic.ini`](../backend/alembic.ini) | Alembic env and 13 revisions `0001_baseline` … `0013_dataset_images`; run **manually** | VERIFIED (production at 0012, evidence DB-01, DB-04) |
| [`backend/cli/manage_users.py`](../backend/cli/manage_users.py) | Operator CLI: `add`, `list`, `disable`, `enable`, `password` | Operator tool (in image) |
| [`backend/cli/measure_training_memory.py`](../backend/cli/measure_training_memory.py) | Regenerates the GPU memory table in `training_memory.py` | Maintenance tool (manual, in image) |

## 5. `training/` — job execution

| Path | Responsibility | Status |
|---|---|---|
| [`training/runner.py`](../training/runner.py) | **Runner service** (`python -m training.runner`): claims queued jobs from PostgreSQL, spawns worker processes, heartbeats, handles stop requests | VERIFIED (production `runner` container) |
| [`training/workers/`](../training/workers) | `train_worker.py`, `evaluation_worker.py`, `common.py`: one process per job (`python -m training.workers.<worker> --job-id ID`) | VERIFIED |
| [`training/execution/`](../training/execution) | `train.py` (validate run, create experiment folder), `evaluate.py` (evaluation setup) shared by workers and CLIs | VERIFIED |
| [`training/cli/`](../training/cli) | Terminal commands `train`, `train_lc3`, `evaluate`, `visualize`, `prepare_dataset` | In the image but never called there; host terminal use only |

## 6. `dataset_ops/` — dataset and post-processing operations

| Module | Responsibility | Used by |
|---|---|---|
| [`layout.py`](../dataset_ops/layout.py) | Dataset states ("ready", "needs_split", "other"), good/bad folder names, path containment | backend, workers |
| [`split.py`](../dataset_ops/split.py) | Copy good/bad folders into `train/good`, `test/good`, `test/bad` (+ masks) | backend split |
| [`masks.py`](../dataset_ops/masks.py) | Match ground-truth masks; draw masks from bounding boxes | split, uploads |
| [`clone.py`](../dataset_ops/clone.py), [`merge.py`](../dataset_ops/merge.py) | Clone marker and permissions; merge rules | backend |
| [`conversion/`](../dataset_ops/conversion) | Colour conversions `hsv`, `hs`, `lab_a`, `hue` ([modes.py](../dataset_ops/conversion/modes.py)) | backend convert |
| [`previews.py`](../dataset_ops/previews.py) | WebP previews cached by file identity | backend browse |
| [`postprocess.py`](../dataset_ops/postprocess.py) | Gating of anomaly maps by YOLO zones + green mask + closing | evaluation worker |
| [`yolo_zones.py`](../dataset_ops/yolo_zones.py) | YOLO zone detection; `classes` subcommand used by the backend in a subprocess | evaluation worker, backend |
| [`categories.py`](../dataset_ops/categories.py) | Turn a folder of ready datasets into one multi-category dataset (writes `.dinomaly-categories.json`) | **terminal only** |

## 7. `dinomaly_core/` — the model

| Path | Responsibility | Status |
|---|---|---|
| [`runner.py`](../dinomaly_core/runner.py) | `build_model`, data loading, `train_model`, `evaluate_model`, gated evaluation, checkpoint I/O, older CLI visualiser | VERIFIED (production core) |
| [`models/uad.py`](../dinomaly_core/models/uad.py), [`models/vision_transformer.py`](../dinomaly_core/models/vision_transformer.py), [`models/vit_encoder.py`](../dinomaly_core/models/vit_encoder.py), [`models/utils.py`](../dinomaly_core/models/utils.py) | Dinomaly model, decoder blocks, backbone loader | VERIFIED |
| [`dataset.py`](../dinomaly_core/dataset.py) | `get_data_transforms` and `MVTecDataset` (test images + masks) are used ([runner.py:25](../dinomaly_core/runner.py#L25)); the other upstream dataset classes (MVTec3D, RealIAD, Drone, MANTA, Mini) are not | MVTecDataset VERIFIED; rest DEAD CODE |
| [`utils.py`](../dinomaly_core/utils.py) | Anomaly maps, metrics (AUROC, AP, F1, AUPRO), thresholds | VERIFIED |
| [`visualization.py`](../dinomaly_core/visualization.py) | Heatmap/red-box gallery renderer used by `POST /api/visualize` | VERIFIED (code in runner since 2026-11-08) |
| [`optimizers/`](../dinomaly_core/optimizers) | Only `StableAdamW` is used; the 8 others are upstream code kept as is (`dinomaly_core` follows the official repository) | StableAdamW VERIFIED |
| [`adeval/`](../dinomaly_core/adeval) | Imported at module load, never used on the platform path. **Must stay**: removing it breaks the platform's import | DEAD CODE (functionally), keep |
| [`dinov2/`](../dinomaly_core/dinov2) | Vendored DINOv2 (Apache-2.0), the production backbone | VERIFIED |
| [`dinov3/`](../dinomaly_core/dinov3) | Vendored DINOv3; base loads, small/large broken, never trained | CONFIGURED BUT UNUSED (evidence ML-11) |
| `backbones/weights/` (gitignored) | Local Lab copy of two DINOv2 weight files; **not** used by production (production mounts another folder at `/weights`) | DEVELOPMENT ONLY |

Model details: [05_MACHINE_LEARNING_PIPELINE.md](05_MACHINE_LEARNING_PIPELINE.md). Unused upstream code:
[13_DEAD_CODE_AND_UNUSED_COMPONENTS.md](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md).

## 8. `frontend/` — React single-page app

| Path | Responsibility |
|---|---|
| [`package.json`](../frontend/package.json), [`vite.config.ts`](../frontend/vite.config.ts), [`tsconfig.json`](../frontend/tsconfig.json), [`index.html`](../frontend/index.html) | Build setup (React 19.3, react-router 8.4, Vite 8.3, TypeScript 7.0); dev-server `/api` proxy |
| [`src/main.tsx`](../frontend/src/main.tsx) | Entry: `BrowserRouter` + `App` |
| [`src/app/`](../frontend/src/app) | `App.tsx` (routes, [App.tsx:44-66](../frontend/src/app/App.tsx#L44-L66)), `auth.tsx` (session, guards), `live.tsx` (SSE), `project.tsx` (current project), `uploads.tsx` (background uploads) |
| [`src/api/`](../frontend/src/api) | `client.ts` (fetch wrapper, relative `/api` URLs), `types.ts` |
| [`src/pages/`](../frontend/src/pages) | 11 pages: Login, Clients (+ ClientDetail), Project, Train, Datasets, Checkpoints, Visualization, Sessions, Queue, Account, Users |
| [`src/components/`](../frontend/src/components) | 30 components: dialogs (Split, Clone, Convert, Merge, Rename, Delete, Access, Log, Upload, Record), panels (GpuSummary, VisualizePanel, ReadyDatasets, DatasetCheckpoints), layout (AppLayout, Sidebar, Modal, ConfirmDialog/ConfirmModal, Tooltip, Toast, …) |
| [`src/lib/`](../frontend/src/lib) | `usePolling`, `useAssetDelete`, `checkpointLinks`, `clipboard`, `format` |
| [`public/`](../frontend/public) | Favicons; `logo-dinomaly-lab.png` is referenced nowhere (DEAD CODE asset) |

There are no frontend tests ([FRONTEND_ANALYSIS](../reverse_engineering/phase1/FRONTEND_ANALYSIS.md)).

## 9. `deploy/` and `config/`

| Path | Responsibility | Status |
|---|---|---|
| [`deploy/compose.yaml`](../deploy/compose.yaml) | The 4 services `postgres`, `backend`, `runner`, `proxy` | VERIFIED (running) |
| [`deploy/Dockerfile.backend`](../deploy/Dockerfile.backend), [`deploy/Dockerfile.frontend`](../deploy/Dockerfile.frontend) | Image builds | VERIFIED |
| [`deploy/proxy/nginx.conf`](../deploy/proxy/nginx.conf) | TLS, SPA serving, `/api` proxying (identical inside the proxy container) | VERIFIED |
| [`deploy/dashboard.docker.env.example`](../deploy/dashboard.docker.env.example) | Template for `/etc/dinomaly/dashboard.docker.env`; does not mention `DINOMALY_IMAGE_TAG` | VERIFIED (template) |
| [`deploy/renew-dinomaly-cert.sh`](../deploy/renew-dinomaly-cert.sh), [`deploy/dinomaly-cert-renew.timer`](../deploy/dinomaly-cert-renew.timer) | Let's Encrypt renewal | VERIFIED (installed) |
| [`deploy/dinomaly-cert-renew.service`](../deploy/dinomaly-cert-renew.service) | systemd unit **template**; not installable as is (the installed copy is hand-edited) | LEGACY template |
| [`deploy/README.md`](../deploy/README.md) | Operator runbook. Its intro still says "Three Compose services" and that the backend starts workers as child processes, both outdated by the runner service | Documentation (partly stale) |
| [`config/platform.example.yaml`](../config/platform.example.yaml) | Documented YAML template | VERIFIED (template) |
| `config/platform.yaml` (gitignored) | Local host config for terminal commands; not a production config. **Deleted 2026-11-08** (nothing used it; production reads `/etc/dinomaly/platform.yaml`). Recreate from `platform.example.yaml` if you run the CLI from a checkout | REMOVED |

Configuration details: [07_CONFIGURATION_AND_ENVIRONMENT.md](07_CONFIGURATION_AND_ENVIRONMENT.md). Deployment:
[08_PRODUCTION_DEPLOYMENT.md](08_PRODUCTION_DEPLOYMENT.md).

## 10. `tests/`

| Path | Content | Status |
|---|---|---|
| [`tests/backend/`](../tests/backend) | 20 pytest modules + `conftest.py`; skip unless `DINOMALY_TEST_DATABASE_URL` points to a throwaway Postgres ([tests/README.md](../tests/README.md)) | DEVELOPMENT ONLY — 329 passed (evidence TST-01) |

## 11. Data and files outside the repository

| Location (host) | Content | Seen by containers as |
|---|---|---|
| `/data/dinomaly/<client>/<project>/{datasets,checkpoints,experiments,yolo_models}` | All project files | `/dinomaly_data/...` |
| `/data/dinomaly/.platform/views` | Preview cache | `/dinomaly_data/.platform/views` |
| `/home/ubuntu/Dinomaly2_Lab/dinomaly_core/backbones/weights` | Backbone weights (git-ignored: DINOv2 S/B/L, DINOv3 S/B) | `/weights` (read-only) |
| `/etc/dinomaly/` | Env file, platform YAML, secrets, TLS | `/config/platform.yaml`, `/run/secrets/*`, nginx TLS |
| Docker volume `dinomaly_pgdata` | PostgreSQL data | `postgres` container |
| `/home/ubuntu/backups/` | Manual DB dumps | – |

Full storage description: [06_DATABASE_AND_STORAGE.md](06_DATABASE_AND_STORAGE.md).
