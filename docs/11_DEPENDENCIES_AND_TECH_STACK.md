# 11 — Dependencies and Technology Stack

Every important technology in the platform, its exact version and its actual role, grouped by layer. Technologies that
are installed or configured but not used are listed separately.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status words follow the [status labels](README.md#status-labels). The full per-package Python table is in
[inventory/dependency_usage.md](inventory/dependency_usage.md). Evidence IDs refer to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md).

## 1. Stack at a glance

```text
Browser ── React 19 SPA (built by Vite 8, TypeScript 7)
   │ HTTPS :8091
nginx 1.28 (proxy container: TLS, static files, /api reverse proxy)
   │ HTTP :8000 (Compose network)
FastAPI 0.156 / Starlette 1.9 on uvicorn 0.54 (backend container, 1 process)
   │ SQLAlchemy 2.1 + psycopg 3
PostgreSQL 16.14 (postgres container)          runner container (same image as backend)
                                                 └─ PyTorch 2.9 + CUDA 12.8 on 1× V100: Dinomaly with DINOv2,
                                                    scikit-learn / scikit-image / OpenCV, ultralytics YOLO
Host: Ubuntu 26.04 · Docker 29.1.3 · Compose v5.3.0 · NVIDIA driver 580 + Container Toolkit 1.19.1 · systemd timer + certbot
```

The architecture is described in [04](04_SYSTEM_ARCHITECTURE.md) and the deployment in [08](08_PRODUCTION_DEPLOYMENT.md).

## 2. Frontend

| Technology | Version | Actual role | Evidence | Status |
|---|---|---|---|---|
| React / react-dom | 19.3.0 | Single-page application; `createPortal` for modals | [frontend/package.json](../frontend/package.json); `src/main.tsx` | VERIFIED (served bundle) |
| react-router | 8.4.0 | Client-side routing and navigation | package.json; 16 imports in `src/` | VERIFIED |
| TypeScript | 7.0.2 | Type checking (`tsc --noEmit` before the build) | package.json scripts; [Dockerfile.frontend](../deploy/Dockerfile.frontend) | VERIFIED (build) |
| Vite (+ @vitejs/plugin-react 6.1.2) | 8.3.3 | Production build (`dist/`); dev server with `/api` proxy | [vite.config.ts](../frontend/vite.config.ts) | VERIFIED (build); dev server DEVELOPMENT ONLY |
| Node.js | 24.21.0 | Build stage only (`node:24.21.0-bookworm-slim`) | Dockerfile.frontend | VERIFIED (build) |
| Browser APIs: EventSource (SSE), Web Locks, BroadcastChannel | — | Live updates over a single SSE stream shared between tabs | `frontend/src/app/live.tsx` | CODE VERIFIED |

No frontend runtime dependency beyond React, react-dom and react-router. No UI library, no state library, no frontend
test framework. The frontend calls relative `/api/...` paths only (`src/api/client.ts`).

## 3. Backend (API process)

| Technology | Version | Actual role | Evidence | Status |
|---|---|---|---|---|
| Python | 3.12.3 (exact; checked at build) | All backend, runner and worker code | [.python-version](../.python-version); [Dockerfile.backend:22](../deploy/Dockerfile.backend#L22) | VERIFIED |
| FastAPI | 0.156.4 | HTTP API, dependency injection for auth/guards; docs UI disabled | [backend/app/main.py:184](../backend/app/main.py#L184) | VERIFIED |
| Starlette | 1.9.0 | Streaming/file responses, SSE, upload handling | `backend/app/api/routes/events.py`, `upload_service.py` | VERIFIED |
| Pydantic | 2.13.5 | Settings model (`config_loader.py`) and request schemas | `backend/app/config_loader.py` | VERIFIED |
| uvicorn | 0.54.0 | ASGI server, **1 worker** (queue advancement assumes one process); picks uvloop/httptools automatically | `backend/app/__main__.py` | VERIFIED (logs) |
| SQLAlchemy (ORM) | 2.1.5 | All database access (repositories) | `backend/app/db/` | VERIFIED |
| psycopg (+ psycopg-binary) | 3.3.6 | PostgreSQL driver (`postgresql+psycopg` URL) | `config_loader.py` (`DatabaseConfig.url()`) | VERIFIED |
| Alembic | 1.20.0 | Schema migrations 0001–0013, run **by hand** (never at startup) | `backend/migrations/`, `backend/alembic.ini` | VERIFIED (`alembic_version = 0012`) |
| PyYAML | 6.0.3 | Reads the platform YAML (`/config/platform.yaml`) | `config_loader.py` | VERIFIED |
| Own authentication | — | scrypt hashes, HMAC-SHA256 session tokens, cookies, DB rate limit | `backend/app/services/passwords.py`, `auth_service.py` | VERIFIED |

## 4. Database

| Technology | Version | Actual role | Evidence | Status |
|---|---|---|---|---|
| PostgreSQL | 16.14 (`postgres:16.14-alpine`, pinned 2026-11-08) | Only database: accounts, sessions, clients/projects, access, queue and jobs, tags, settings | [compose.yaml:31](../deploy/compose.yaml#L31); `postgres --version` | VERIFIED |
| Job queue | — | PostgreSQL tables + row locks (`FOR UPDATE … SKIP LOCKED`); no message broker | `training/runner.py`, `queue_service.py` | CODE VERIFIED |

Details in [06](06_DATABASE_AND_STORAGE.md).

## 5. Machine learning and image processing (runner and workers)

| Technology | Version | Actual role | Evidence | Status |
|---|---|---|---|---|
| PyTorch / torchvision | 2.9.0+cu128 / 0.24.0+cu128 | Model training and inference; `ImageFolder` datasets | requirements.txt (cu128 index) | VERIFIED (10 trainings, 18 evaluations) |
| CUDA + cuDNN runtime image | `nvidia/cuda:12.8.1-cudnn-runtime-ubuntu24.04` | GPU runtime base image | [Dockerfile.backend:2](../deploy/Dockerfile.backend#L2) | VERIFIED |
| Dinomaly (upstream algorithm, adapted) | vendored in `dinomaly_core/` | Anomaly model: frozen encoder, noisy bottleneck, linear-attention decoder | `dinomaly_core/runner.py`, `dinomaly_core/models/` | VERIFIED |
| DINOv2 (vendored, Apache-2.0), ViT-S/B/L with 4 registers | vendored | Encoder backbone; every production training used it (base 9, small 1) | `dinomaly_core/dinov2/`; PRD-13 | VERIFIED |
| DINOv3 (vendored) | vendored | Selectable backbone; base loads, small/large broken; never trained | `dinomaly_core/dinov3/`; ML-11 | CONFIGURED BUT UNUSED |
| StableAdamW | vendored | Training optimiser | `dinomaly_core/optimizers/StableAdamW.py` | CODE VERIFIED |
| scikit-learn | 1.8.0 | AUROC, AP, F1, best-F1 threshold | `dinomaly_core/utils.py` | CODE VERIFIED |
| scikit-image | 0.25.2 | AUPRO (`measure`), `rgb2lab` for the `lab_a` input mode, morphology | `runner.py`, `utils.py`, `dataset_ops/postprocess.py` | CODE VERIFIED |
| OpenCV (`opencv-python`) | 4.12.0.88 | Image I/O, colour conversion, HSV green mask, morphology, drawing boxes | `dataset_ops/`, `dinomaly_core/visualization.py` | CODE VERIFIED |
| Pillow | 12.2.0 | Image loading, WebP preview cache, upload checks | `dataset_ops/previews.py`, `upload_service.py` | VERIFIED (preview cache on disk) |
| NumPy / pandas / natsort / tifffile | 2.2.6 / 3.0.2 / 8.4.0 / 2025.5.10 | Arrays; pandas only in `compute_pro`; natsort and tifffile are import-time requirements of `dinomaly_core/dataset.py` | `utils.py:10`, `dataset.py:12,16` | CODE VERIFIED (import-time) |
| ultralytics (YOLO) | 8.4.183 | Zone detection in evaluation post-processing (lazy import), and listing a model's classes in a subprocess. **The repo README says it is unused; that is wrong.** | [runner.py:664](../dinomaly_core/runner.py#L664) → `dataset_ops/yolo_zones.py:66,88`; `backend/app/services/yolo_models.py:20` | CODE VERIFIED (class caches present on disk) |
| nvidia-smi + host `/proc` | host driver 580.178.04 | GPU memory and process reporting, memory guard | `backend/app/services/gpu_service.py` | VERIFIED |

The pipeline is described in [05](05_MACHINE_LEARNING_PIPELINE.md).

## 6. Infrastructure and operations

| Technology | Version | Actual role | Evidence | Status |
|---|---|---|---|---|
| Docker Engine / buildx | 29.1.3 / 0.30.1 | Container runtime and image builds | host | VERIFIED |
| Docker Compose plugin | v5.3.0 | Runs project `dinomaly` (proxy, backend, runner, postgres) from [deploy/compose.yaml](../deploy/compose.yaml) | `docker compose ls` | VERIFIED |
| NVIDIA Container Toolkit | 1.19.1 | GPU access for backend (reporting) and runner (jobs) | `DeviceRequests` in inspect | VERIFIED |
| nginx | 1.28.0-alpine (in the proxy image) | TLS termination, SPA files, `/api` reverse proxy, SSE location | [deploy/proxy/nginx.conf](../deploy/proxy/nginx.conf) (identical in the container) | VERIFIED |
| certbot (container) + Let's Encrypt | certbot/certbot v5.8.0; `shortlived` IP certificate | TLS certificate (6-day lifetime) | [deploy/renew-dinomaly-cert.sh](../deploy/renew-dinomaly-cert.sh) | VERIFIED |
| systemd timer | host | Runs the renewal twice a day (installed unit is a hand-edited copy of the repo template) | `systemctl list-timers` | VERIFIED |
| Logging | Docker json-file (20 MB × 5) + job log files | Container stdout; training/evaluation logs kept with results | compose `x-logging` | VERIFIED |
| Git / GitHub | origin `adamwahada/Dinomaly_Lab` | Source hosting | `git remote` | VERIFIED |
| pytest (+ httpx, FastAPI TestClient) | 9.1.1 | Backend tests against a throwaway Postgres (329 passed) | `tests/backend`, `requirements-test.txt` | DEVELOPMENT ONLY (TST-01) |

## 7. Technologies NOT used (checked)

Checked and absent: Gunicorn, Redis, Celery, RQ, Kafka, RabbitMQ, any other message queue, SQLite, MySQL, MongoDB,
Kubernetes, Docker Swarm, a host nginx/Apache/Caddy/Traefik/HAProxy, Cloudflare Tunnel, cron, supervisord, PM2,
cloud services and object storage, monitoring (Prometheus, Sentry, OpenTelemetry exporter), OAuth/OIDC/LDAP/JWT,
WebSockets, CI/CD, frontend test frameworks, Playwright (not in the repo). Evidence: TECHNOLOGY_INVENTORY
in Phase 1 (grep over the repo, host process and package checks).

## 8. Installed but unused, or only transitive

| Item | Where | Actual situation | Status |
|---|---|---|---|
| 19 Python packages (timm, huggingface_hub, safetensors, hf-xet, httpx2, httpcore2, truststore, fvcore, iopath, yacs, portalocker, tabulate, termcolor, omegaconf, antlr4-python3-runtime, openpyxl, et_xmlfile, ftfy, regex) | requirements.txt → backend image | Nothing imports them, and nothing that is used requires them | CONFIGURED BUT UNUSED |
| 43 Python packages of the open3d subtree (open3d, dash, Flask, plotly, ipython/ipywidgets/jupyter*, nbformat, jsonschema, tqdm, …) | requirements.txt → backend image | Only `scripts/dataset_mulsen.py` imports open3d, and `scripts/` is not in the image | CONFIGURED BUT UNUSED (in production) |
| websockets, watchfiles, python-dotenv | `uvicorn[standard]` extras | No WebSocket routes, no `--reload`, no `env_file` | CONFIGURED BUT UNUSED |
| uvloop, httptools | `uvicorn[standard]` extras | Selected automatically by uvicorn (`loop="auto"`, `http="auto"`) | Used implicitly (inference from uvicorn behaviour) |
| matplotlib, scipy, psutil, polars, nvidia-ml-py, requests, opentelemetry-api, … | transitive | Required by ultralytics, scikit-learn/-image or FastAPI; not imported by repo code. `MPLCONFIGDIR` exists only for matplotlib inside ultralytics. | Transitive (not used directly) |
| xformers | optional `try` import in vendored DINOv2 | Not installed; code falls back with a warning | Not installed |
| 8 optimisers, ADEval, DINOv3 checkpointer/FSDP/ConvNeXt | vendored code | Imported at package import or never; not used | DEAD CODE (see [13](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md)) |
| Backend GPU reservation | compose | Backend uses the GPU only for `nvidia-smi` reports; jobs run in the runner (`workers.mode: runner`) | Partially used (reporting only) |

Counts and per-package evidence: [inventory/dependency_usage.md](inventory/dependency_usage.md). Effect on the image size:
[10 §4, TD-22](10_SECURITY_AND_TECHNICAL_DEBT.md#4-confirmed-issues-engineering-and-documentation-debt).

## 9. Version pinning

| Artefact | Pinned? | Note |
|---|---|---|
| Python packages | Yes, `==` in [requirements.txt](../requirements.txt), PyTorch from the cu128 index | Not a full lock (pip still resolves a few unlisted dependencies) |
| Frontend packages | Exact versions (`save-exact=true` in `frontend/.npmrc`) | lock file in `frontend/` |
| Base images | `nvidia/cuda:12.8.1-cudnn-runtime-ubuntu24.04`, `node:24.21.0-bookworm-slim`, `nginx:1.28.0-alpine`, `postgres:16.14-alpine` | Postgres pinned 2026-11-08 (PRD-15) |
| App images | `dinomaly-backend:v3`, `dinomaly-proxy:v3` via `DINOMALY_IMAGE_TAG` (default `local` in compose if unset) | Since 2026-11-08 (PRD-14) |
