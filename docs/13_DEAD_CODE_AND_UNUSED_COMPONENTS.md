# 13 — Dead Code and Unused Components

Everything in the repository or on the production host that is configured, installed or written but not used by the
running platform, with the evidence and a recommendation for each. Nothing was deleted.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status words follow the [status labels](README.md#status-labels). Evidence IDs refer to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md); the detailed Phase 1 report is
[DEAD_CODE_AND_UNUSED_COMPONENTS.md](../reverse_engineering/phase1/DEAD_CODE_AND_UNUSED_COMPONENTS.md).

**Recommendation values:**
- **Retain**: keep it; it is useful or intentional.
- **Investigate**: decide with the owner before acting.
- **Consider cleanup**: safe to remove in a future change (after a test run).

**Confidence:** HIGH (complete trace or runtime evidence), MEDIUM (strong source evidence), LOW (partial).

## How "unused" was established

- **Import reachability.** An AST import graph was built from the production entry points: `backend.app.__main__`,
  `training.runner`, `training.workers.*` and `dataset_ops.yolo_zones` (run as a subprocess). 149 modules are reachable.
- **Dynamic loading was checked first:** `python -m` subprocesses, lazy imports, the `dinov3.` `sys.path` alias, Compose
  entrypoints, systemd units and shell scripts.
- **Callers:** grep for callers across the backend, frontend, tests and CLIs.
- **Production:** read-only inspection (containers, mounts, live YAML, database rows, files on disk).
- **Image contents:** only `backend/`, `training/`, `dataset_ops/` and `dinomaly_core/` are copied into the image
  ([Dockerfile.backend:26-29](../deploy/Dockerfile.backend#L26-L29)).

## Summary

| Category | Items | Section |
|---|---|---|
| Deployment and infrastructure configuration | 9 | [1](#1-deployment-and-infrastructure-configuration) |
| Docker services and containers | 4 | [2](#2-docker-services-and-containers) |
| Nginx configuration | 0 unused | [3](#3-nginx-configuration) |
| Environment variables | 8 | [4](#4-environment-variables) |
| Backend API routes and code | 9 | [5](#5-backend-api-routes-and-code) |
| Frontend | 5 | [6](#6-frontend) |
| ML models, pipelines and core code | 13 | [7](#7-ml-models-pipelines-and-core-code) |
| Scripts and tools (not in the image) | 6 | [8](#8-scripts-and-tools-not-in-the-production-image) |
| Python dependencies | 19 unused + 43 scripts-only + 3 extras | [9](#9-dependencies) |
| Data and documentation leftovers | 7 | [10](#10-data-and-documentation-leftovers) |

## 1. Deployment and infrastructure configuration

| Component | Location | Intended purpose | Why it is unused | Evidence | Confidence | Recommendation |
|---|---|---|---|---|---|---|
| Repo systemd service (template) | [deploy/dinomaly-cert-renew.service](../deploy/dinomaly-cert-renew.service) | Run the certificate renewal | Broken as written: `EnvironmentFile=/etc/dinomaly-dashboard.env` does not exist, and `${DINOMALY_APP_DIR}` is not expanded by systemd ([lines 11-13](../deploy/dinomaly-cert-renew.service#L11-L13)). The **installed** unit is a hand-edited copy with fixed paths and no `EnvironmentFile`. The repo `.timer` is identical to the installed one and **is** used. | `diff` against `/etc/systemd/system/` | HIGH | Investigate: replace the template with the working unit and document the placeholder |
| Inline worker mode | `workers.mode: inline`, [backend/app/services/worker_launcher.py](../backend/app/services/worker_launcher.py), [main.py:158](../backend/app/main.py#L158) | The backend starts training/evaluation workers itself (rollback path; it is the default when the YAML has no `workers` block) | Production YAML sets `workers.mode: runner` | live `/etc/dinomaly/platform.yaml` | HIGH | Retain (documented rollback) |
| GPU reservation on `backend` | [compose.yaml](../deploy/compose.yaml) backend `deploy.resources` | GPU for jobs in inline mode | In runner mode the backend uses the GPU only for `nvidia-smi` reports and launch checks | live YAML; inspect | HIGH | Retain while inline mode is the rollback path |
| Rollback config copies | `/etc/dinomaly/*.pre-auth`, `*.pre-projects`, `*.pre-datamove`, `*.pre-runner`, `*.pre-v1`, `platform.yaml.next` | Roll back an earlier deploy | Not mounted; history only | listing | HIGH | Retain the latest (`.pre-v1`); consider cleanup of older ones |
| Local `config/platform.yaml` (gitignored) | working tree | CLI use on the host | Its DB address `127.0.0.1:5432` cannot be reached (the production DB is not published) | file; `ss -ltn` | HIGH | **REMOVED 2026-11-08** (the file was git-ignored; nothing referenced it; a copy was kept outside the repository) |
| Local weights folder (gitignored) | `dinomaly_core/backbones/weights/` (2 DINOv2 files, 424 MB) | Dev runs from the checkout | Excluded from the image by `.dockerignore`; production mounts a different folder | listing | HIGH | Retain (DEVELOPMENT ONLY) |
| `frontend/node_modules`, `.pytest_cache/` | working tree | Dev/test | Not part of production | listing | HIGH | Retain (DEVELOPMENT ONLY) |
| Vite `preview` proxy | [vite.config.ts:27](../frontend/vite.config.ts#L27) | Local preview of the build | Development only | source | HIGH | Retain |
| Hard-link data copy | `/home/ubuntu/backups/dinomaly-data-pre-projects-20261023-0257/` | Backup before the projects migration | It shares inodes with the live files, so it protects nothing against corruption | listing | HIGH | Investigate (it is not a real backup, see [10 TD-02](10_SECURITY_AND_TECHNICAL_DEBT.md)) |

## 2. Docker services and containers

| Component | Location | Intended purpose | Why it is unused | Evidence | Confidence | Recommendation |
|---|---|---|---|---|---|---|
| Compose services declared but not running | [deploy/compose.yaml](../deploy/compose.yaml) | — | **None.** All four services (proxy, backend, runner, postgres) are running and healthy. | `docker ps` (2026-11-08) | HIGH | — |
| `dinomaly-projects-test-pg` | container on 127.0.0.1:5436 (`trust` auth) | Throwaway database for `tests/backend` | Not part of the Compose project | `docker ps`; `tests/README.md` | HIGH | Retain (DEVELOPMENT ONLY) |
| `dinomaly-ui-rehearsal-pg` | container on 127.0.0.1:5438 | Rehearsal database for browser checks during feature work | Orphaned after that work | `docker ps` | MEDIUM | Consider cleanup (stop it when not needed) |
| Rollback images `dinomaly-backend:pre-*`, `dinomaly-proxy:pre-*`, tags `:local` | Docker image store | Roll back a deploy | **No longer present.** The owner deleted them on purpose at 03:20 UTC on 2026-11-08 (unused; disk clean-up). Only `:v1` remains. | `docker images`; owner statement | HIGH | Done (removed). Keep the previous version tag on future deploys ([10 TD-09](10_SECURITY_AND_TECHNICAL_DEBT.md)) |

## 3. Nginx configuration

There is **no unused nginx configuration**. The only nginx is inside the proxy container, and its config is identical to
[deploy/proxy/nginx.conf](../deploy/proxy/nginx.conf). Every location maps to a route the frontend uses:

| Location | Line | Used by |
|---|---|---|
| `^/api/datasets/upload/[0-9a-f]{16}/file$` (large bodies) | [37](../deploy/proxy/nginx.conf#L37) | Dataset upload |
| `= /api/events` (no buffering) | [52](../deploy/proxy/nginx.conf#L52) | SSE live updates (`frontend/src/app/live.tsx:44`) |
| `= /api/checkpoints/download` | [67](../deploy/proxy/nginx.conf#L67) | Checkpoint download |
| `^/api/(split\|datasets/(clone\|convert\|merge))$` (long timeouts) | [80](../deploy/proxy/nginx.conf#L80) | Dataset operations |
| `/api/`, `/assets/`, `/` | [89](../deploy/proxy/nginx.conf#L89), [101](../deploy/proxy/nginx.conf#L101), [110](../deploy/proxy/nginx.conf#L110) | API, static files, SPA fallback |

There is no nginx (or any other reverse proxy) installed on the host itself.

## 4. Environment variables

The full table is in [inventory/environment_variables.md](inventory/environment_variables.md). These are the unused or
undefined ones.

| Variable | Location | Intended purpose | Why it is unused | Confidence | Recommendation |
|---|---|---|---|---|---|
| `DINOMALY_LEGACY_ADMIN_EMAIL` | [0005_accounts_v2.py:34](../backend/migrations/versions/0005_accounts_v2.py#L34), [0008_record_creators.py:27](../backend/migrations/versions/0008_record_creators.py#L27) | One-shot import of the old admin account during migrations | Defined nowhere. The two migrations use different defaults (`admin@example.com` vs empty). Production is already at 0012. | HIGH | Retain (historical migrations); document it |
| `DINOMALY_RUNNER_HEALTH_FILE` | [training/runner.py:43](../training/runner.py#L43) | Override the runner heartbeat file | Never set; the default `/tmp/runner-alive` is used | HIGH | Retain |
| `DINOMALY_ENV_FILE` | [renew-dinomaly-cert.sh:7](../deploy/renew-dinomaly-cert.sh#L7) | Override the env-file path for renewal | Never set; the default `/etc/dinomaly/dashboard.docker.env` is used | HIGH | Retain |
| `DINOMALY_APP_DIR` | repo systemd unit only | Checkout path in the unit | Defined nowhere; the installed unit has a fixed path | HIGH | Consider cleanup with the template fix |
| `DINOMALY_IMAGE_TAG` | compose lines 57, 95, 139 | Image tag for backend, runner and proxy | **Used** (set in production since 2026-11-08: `v1`, then `v2`, then `v3`) but missing from [dashboard.docker.env.example](../deploy/dashboard.docker.env.example) | HIGH | Add it to the example |
| `DINOMALY_YOLO_MODEL` | `tools/inference/*.py`, `tools/pcb/segment_card_masks.py:21` | Default YOLO model for the tools | Tools only (not in the image) | HIGH | Retain |
| `XFORMERS_DISABLED`, `CONDA_*` | vendored DINOv2 layers ([attention.py:21](../dinomaly_core/dinov2/layers/attention.py#L21)) | Vendored code switches | xformers is not installed; `get_conda_env` is never called | HIGH | Retain (vendored) |
| `CUDA_LAUNCH_BLOCKING=1` (written, not read) | `scripts/dinomaly_*.py` (for example [dinomaly_2D.py:258](../scripts/dinomaly_2D.py#L258)) | Debugging | Scripts only | HIGH | Retain with `scripts/` |

The 25 `DINOMALY_*` host variables in the env file are consumed by Compose only and do not reach the containers. Inside
the containers the application reads only `DINOMALY_CONFIG`, plus internal worker variables set by the backend/runner
(see [07](07_CONFIGURATION_AND_ENVIRONMENT.md)).

## 5. Backend API routes and code

| Component | Location | Intended purpose | Why it is unused | Evidence | Confidence | Recommendation |
|---|---|---|---|---|---|---|
| `GET /api/people` + `AccountService.people` | was `users.py:14` at 3c53ae3 | List account names | No caller in the frontend, tests or CLI | grep | HIGH | DEAD CODE: **removed 2026-11-08, live since image v2 (code not yet committed)** |
| `GET /api/session/tags` | [sessions.py:25](../backend/app/api/routes/sessions.py#L25) | Read a session's tags | Tests only; the UI gets tags through `/api/session` | `tests/backend/test_project_assets.py`, `test_access.py` | HIGH | Investigate (keep it as an API, or remove it) |
| `POST /api/clients/{id}/projects` | [clients.py:104](../backend/app/api/routes/clients.py#L104) | Create a project under a client | Tests only; duplicates `POST /api/projects` ([clients.py:96](../backend/app/api/routes/clients.py#L96)) | grep | HIGH | Consider cleanup |
| `GET /api/health/live` | `backend/app/api/routes/health.py:14` | Liveness probe | Docker health checks use `/ready` | compose; grep | HIGH | Retain (standard probe) |
| `PATCH /api/admin/users/{id}` fields `email`, `name`, `isAdmin` | `backend/app/api/routes/users.py` | Edit accounts | The UI sends only `isActive` | `UsersPage.tsx` | HIGH | Retain (API capability), or add UI |
| Unused query parameters | `/api/clients` `q`, `status`; `/api/projects` `q`, `accepting`, `client_id`; `/api/runs` `client_id`; `/api/training/estimate` `image_size` (accepted, ignored); `/api/split` `good_folder`, `bad_folder`; aliases `ids` (reorder) and `username` (login) | Filtering and compatibility | Not sent by the frontend | Phase 1 BACKEND_ANALYSIS §3 | MEDIUM | Investigate |
| `backend/app/schemas/datasets.py` | `schemas/datasets.py` | Pydantic schemas for datasets | No importer | grep | HIGH | DEAD CODE: **file removed 2026-11-08, live since image v2 (code not yet committed)** |
| `POST …/archive`, `…/reactivate` vs `PATCH {status}` | `clients.py:64,70,122,128` | Archive and reactivate clients/projects | Two mechanisms for the same thing; **both are used** by the UI | `RecordModals.tsx`, `ClientsPage.tsx` | HIGH | Investigate (unify) |
| Legacy path remapping in `LogService` (`/app/experiments` → project folder) | `backend/app/services/` (log service) | Read logs of rows created before the projects migration | Still reachable for old rows | Phase 1 BACKEND_ANALYSIS | MEDIUM | LEGACY: retain while old rows exist |

## 6. Frontend

| Component | Location | Intended purpose | Why it is unused | Evidence | Confidence | Recommendation |
|---|---|---|---|---|---|---|
| `logo-dinomaly-lab.png` | `frontend/public/` | Logo | Not referenced in `src/` or `index.html`, but shipped in the image | grep | HIGH | DEAD CODE: consider cleanup |
| Exports used only inside their own file (`safeNext`, `matchesQuery`, `matchesDate`, `deviceName`, `suggestPassword`, `imageUrl`, `nextCloneName`, `trainShare`, `passwordHint`, `ChooseProject`, `projectLabel`, `ProjectCounts`, some types) | various `frontend/src/` files | Exported "for tests" | There are no frontend tests | Phase 1 FRONTEND_ANALYSIS §4 | MEDIUM | Consider cleanup (or add tests) |
| Two confirm-dialog systems: `ConfirmDialog` vs `ConfirmModal` | [ConfirmDialog.tsx](../frontend/src/components/ConfirmDialog.tsx), [ConfirmModal.tsx](../frontend/src/components/ConfirmModal.tsx) | Confirmation prompts | Duplicate implementations; **both are used** (`ConfirmDialog` in App, Queue, Train, Checkpoints, VisualizePanel; `ConfirmModal` in RecordModals, DeleteDialog, UsersPage) | grep | HIGH | Investigate (merge) |
| Two overlay systems: `Modal` vs `cm-overlay` | `components/Modal.tsx`; `ConfirmModal.tsx:71`, `PasswordForms.tsx:76` | Modal overlays | Duplicate; both used | grep | HIGH | Investigate (merge) |
| Polling + SSE + upload `version` counter | `frontend/src/app/` | Change detection | Redundant mechanisms, all active | Phase 1 FRONTEND_ANALYSIS | MEDIUM | Investigate |

No frontend feature calls a missing backend route: every frontend API call has a backend handler (see
[12](12_API_REFERENCE.md)).

## 7. ML models, pipelines and core code

| Component | Location | Intended purpose | Why it is unused | Evidence | Confidence | Recommendation |
|---|---|---|---|---|---|---|
| **DINOv3 small** backbone | [vit_encoder.py:37-41](../dinomaly_core/models/vit_encoder.py#L37-L41); YAML `sizes`; Train form | Smaller DINOv3 encoder | Loads the ViT-B weight file and **fails** at load (`size mismatch`). Never trained. | ML-11 | HIGH | Investigate: remove from the offered sizes, or add the right weights ([10 TD-10](10_SECURITY_AND_TECHNICAL_DEBT.md)) |
| **DINOv3 large** backbone | [vit_encoder.py:42-46](../dinomaly_core/models/vit_encoder.py#L42-L46) | Large DINOv3 encoder | Weight file absent. Refused by validation ([train.py:134-135](../training/execution/train.py#L134-L135)); a direct load fails. | ML-11 | HIGH | Same as above |
| DINOv3 base backbone | `vit_encoder.py:32-36` | DINOv3 encoder | **Works** (load and forward pass verified) but has never been trained in production | ML-11, PRD-13 | HIGH | CONFIGURED BUT UNUSED: retain |
| DINOv2 small / large | weights mounted | Alternative encoder sizes | Small trained once; large never trained | PRD-13 | HIGH | Retain |
| 8 optimisers (AdaBelief, RAdam, AdaShift, AdamW, AdaMod, AdamS, EAdam, AdaM3) | `dinomaly_core/optimizers/` | Upstream experiments | Imported at package import; only `StableAdamW` is used (checked in the platform, `scripts/` and `tools/`) | grep | HIGH | DEAD CODE, deliberately **kept**: `dinomaly_core` is vendored from the official Dinomaly repository and is not modified |
| ADEval | `dinomaly_core/adeval/`, imported at [utils.py:16](../dinomaly_core/utils.py#L16) | Fast evaluation accumulator | Only reached when `adeval=True`, which the platform never passes; used by `scripts/dinomaly_multiview.py` | AST graph | HIGH | **KEEP**: imported at module load by `utils.py`; removing it breaks the platform |
| Upstream helpers in `utils.py` (`modify_grad_v2`, `global_cosine`, `map_normalization`, `show_cam_on_image`, `min_max_norm`, `cvt2heatmap`, `specificity_score`, `evaluation_batch_noseg/_multiview/_rgbinfra`, `FeatureJitter`, `replace_layers`, `WarmCosineScheduler`, `gaussian`, `create_window`) | `dinomaly_core/utils.py` | Upstream research | Scripts only, or no caller at all | grep | MEDIUM | Consider cleanup |
| Upstream dataset classes (`get_strong_transforms`, `RandomRotate90`, `MVTec3DDataset`, `RealIADDataset`(v2), `DroneAnomalyDataset`, `MANTATinyDataset`, `MiniDataset`) | `dinomaly_core/dataset.py` | Other benchmarks | Scripts only, or no caller | grep | MEDIUM | Consider cleanup (this also removes the natsort/tifffile import requirement) |
| `DinomalyRGBD`; `bMlp`, `Attention`, `LinearAttention`, `MoE`, `Glu`, `ConvBlock`, `MABlock`… | `dinomaly_core/models/uad.py`, `models/vision_transformer.py` | Upstream variants | Scripts only, or dead | grep | MEDIUM | Consider cleanup |
| Vendored DINOv3 `checkpointer/`, `fsdp/`, `models/convnext.py`, `layers/fp8_linear.py`; DINOv2 `layers/dino_head.py` | `dinomaly_core/dinov3/`, `dinomaly_core/dinov2/` | Upstream training infrastructure | Import-time only, or never imported | AST graph | HIGH | Retain (vendored; licence) or trim carefully |
| Old visualiser `runner.visualize_model` + CLI | [runner.py:976](../dinomaly_core/runner.py#L976), [training/cli/visualize.py](../training/cli/visualize.py) | Draw heatmaps (before the gallery) | LEGACY: replaced in the platform by `dinomaly_core/visualization.py`; reachable only from the CLI | grep | HIGH | Investigate (keep the CLI, or switch it to the new renderer) |
| CLI helpers `default_checkpoint_path`, `latest_dataset_experiment`, `ensure_dataset_experiment`, `experiment_from_checkpoint` | [runner.py:57](../dinomaly_core/runner.py#L57), [:178](../dinomaly_core/runner.py#L178), [:191](../dinomaly_core/runner.py#L191), [:201](../dinomaly_core/runner.py#L201) | CLI workflows | No production caller | grep | HIGH | Retain with the CLIs |
| `training/cli/*` (`train`, `train_lc3`, `evaluate`, `visualize`, `prepare_dataset`) | [training/cli/](../training/cli/) | Terminal workflows | In the image but never started by the platform | entrypoints | HIGH | Retain (DEVELOPMENT ONLY) |
| Partially working settings: `input_mode: auto` (always RGB, [runner.py:343-352](../dinomaly_core/runner.py#L343-L352)); cosine LR decay off (`final_ratio=1.0`, [runner.py:540](../dinomaly_core/runner.py#L540)); DINOv2 weight auto-download (cannot work on the read-only `/weights` mount) | `dinomaly_core/` | — | See [10 TD-15, TD-18](10_SECURITY_AND_TECHNICAL_DEBT.md#3-confirmed-issues-correctness-and-ml-defects) | source | HIGH | Investigate |

There is no old inference service and no online inference pipeline: the platform runs evaluation in batch only (see
[05](05_MACHINE_LEARNING_PIPELINE.md)). No model checkpoint file is shipped in the repository.

## 8. Scripts and tools (not in the production image)

| Component | Location | Intended purpose | Why it is unused | Evidence | Confidence | Recommendation |
|---|---|---|---|---|---|---|
| Upstream Dinomaly research scripts | `scripts/dinomaly_2D.py`, `dinomaly_fewshot.py`, `dinomaly_mvtec3d.py`, `dinomaly_multiview.py`, `dinomaly_mulsen.py`, `dataset_mulsen.py` | Benchmark experiments from the Dinomaly paper | LEGACY: not copied into the image; nothing imports them. The README says "not used by the platform" ([README.md:23](../README.md#L23)). | Dockerfile; grep | HIGH | Retain for reference, or move them to a separate repo | **REMOVED 2026-11-09** (kept in git history).
| `scripts/dataset.py` | [scripts/dataset.py](../scripts/dataset.py) | Dataset classes | DEAD CODE: an older copy of `dinomaly_core/dataset.py` (it pairs masks by sort order, not by file stem) | diff | HIGH | Consider cleanup | **REMOVED 2026-11-09** (kept in git history).
| YOLO-gated inference references | `tools/inference/infer_yolo_gated.py`, `infer_yolo_gated_with_closing.py` | Original post-processing | LEGACY: ported into `dataset_ops/postprocess.py` and `yolo_zones.py` | docstrings | HIGH | Retain as reference | **REMOVED 2026-11-09** (kept in git history).
| Stand-alone inference and preview tools | `tools/inference/infer_dataset_poc.py`, `preview_yolo_dinomaly_views.py`, `visualize_bboxes.py` | Experiments (`visualize_bboxes` is where the red-box rule came from) | Run by hand only | Phase 1 ML_PIPELINE_ANALYSIS §10.4 | HIGH | Retain (experimental) | **REMOVED 2026-11-09** (kept in git history).
| PCB dataset utilities | `tools/pcb/build_yolo_green_dataset.py`, `crop_four_points.py`, `segment_card_masks.py` | Build datasets and masks | Run by hand only | listing | HIGH | Retain (experimental) | **REMOVED 2026-11-09** (kept in git history).
| GPU memory measurement | [backend/cli/measure_training_memory.py](../backend/cli/measure_training_memory.py) | Regenerates the `TRAINING_PEAK_MIB` table | Maintenance tool; must run on an idle GPU outside the image | `training_memory.py` header | HIGH | **Retain** (needed when moving to a different GPU, see [09](09_REPRODUCTION_ON_NEW_SERVER.md)) |

## 9. Dependencies

Summary only; the full per-package table is in [inventory/dependency_usage.md](inventory/dependency_usage.md).

| Group | Packages | Why unused | Confidence | Recommendation |
|---|---|---|---|---|
| Installed, nothing uses them (19) | antlr4-python3-runtime, et_xmlfile, ftfy, fvcore, hf-xet, httpcore2, httpx2, huggingface_hub, iopath, omegaconf, openpyxl, portalocker, regex, safetensors, tabulate, termcolor, timm, truststore, yacs | No import in any tracked file, and no used package requires them | HIGH (AST + metadata; edges taken from the Lab env, not from the container) | Consider cleanup (test the image afterwards) |
| Scripts only: open3d subtree (43) | open3d, dash, Flask, Werkzeug, plotly, ipython, ipywidgets, jupyter*, nbformat, jsonschema, tqdm, … | Only `scripts/dataset_mulsen.py` imports open3d; `scripts/` is not in the image | HIGH | Consider cleanup: move them to a `requirements-scripts.txt` |
| `uvicorn[standard]` extras not used | websockets, watchfiles, python-dotenv | No WebSocket routes, no `--reload`, no `env_file` | HIGH | Retain (harmless) or install plain uvicorn plus uvloop/httptools |

Effect: they are part of the 22.2 GB backend image ([10 TD-22](10_SECURITY_AND_TECHNICAL_DEBT.md)). Frontend: no unused
npm dependency.

## 10. Data and documentation leftovers

| Component | Location | Why it matters | Confidence | Recommendation |
|---|---|---|---|---|
| A test client and an empty test project | production DB rows + empty folders | Test data in production | HIGH | Investigate (archive or delete through the UI) |
| Wrong ultralytics statement | [README.md:55](../README.md#L55), [requirements.txt:151](../requirements.txt#L151) | Says the platform does not use ultralytics; evaluation post-processing does | HIGH | Correct it |
| "pins every package, including … test tooling" | [README.md:41](../README.md#L41) | Test tools are in `requirements-test.txt` | HIGH | Correct it |
| Backend "starts workers as child processes" | `deploy/README.md:8` | True only in inline mode | HIGH | Correct it |
| DB password mounted "into PostgreSQL and the backend" | `deploy/README.md:26-29` | It is also mounted into the runner | HIGH | Correct it |
| `auto` input mode comment | [platform.example.yaml:63](../config/platform.example.yaml#L63) | Says `auto` picks the dataset's mode; it always returns RGB | HIGH | Correct it |
| Docstring references to `pcb_scripts/` | various | The folder was renamed `tools/` | HIGH | Correct it |

## Clean-up performed on 2026-11-08 (live in image v2; code not yet committed)

Every item was re-checked before removal (references searched in the platform, tests, `scripts/`, `tools/` and the
frontend), the backend suite was re-run (329 passed, same as before), and the changed modules were import-tested.
Production runs these changes since the `v2` deploy of 2026-11-08 (`v1` is kept for rollback). The scope is the platform code only (see the note below on `dinomaly_core`).

| Removed | Why it was safe |
|---|---|
| `config/platform.yaml` (git-ignored local file) | Not in the image, not mounted, not referenced; the only host process that loaded settings used its own `DINOMALY_CONFIG` file. A copy was kept outside the repository |
| `GET /api/people` and `AccountService.people`, `AuthRepository.all_users` | No caller in the frontend, tests or CLI |
| `backend/app/schemas/datasets.py` (`SplitRequest`) | No importer |
| `AuthRepository.get_user`, `ProjectService.scopes` | No references anywhere |
| Unused imports in `backend`, tests and one tool | `ruff F401`; no other module imports those names from there |

> **`dinomaly_core/` was not changed.** A first version of this clean-up also deleted the 8 unused optimizers and removed
> unused import lines inside `dinomaly_core/`. The owner objected (the Dinomaly logic must stay as in the official
> repository), so the working tree was restored to the committed files on 2026-11-08. **Image `v2` still contained that
> earlier trimmed copy** (functionally identical: nothing removed was used); image `v3` (2026-11-08) restored the official code.

**Checked and deliberately kept:**

| Kept | Reason |
|---|---|
| `dinomaly_core/adeval/` | Imported at module load by `utils.py:16`; deleting it breaks `import dinomaly_core.utils` (Phase 1 had called it "not used") |
| Everything in `dinomaly_core` (8 optimizers, dataset classes, helpers, unused imports) | Vendored from the official Dinomaly repository; the owner wants it unmodified |
| `training.cli.visualize` and `runner.visualize_model` | Documented terminal command in the README that still works |
| Vendored DINOv3 code | DINOv3 small/large are planned |
| `frontend/public/logo-dinomaly-lab.png` | Served by nginx at a public URL and the only source copy of the logo |
| Both confirm-dialog components, all frontend exports | All used; merging the dialogs would be a refactor, not dead-code removal |
| `__init__.py` re-exports, `F841` unused local variables | Not safe to remove mechanically (side effects, tuple unpacking) |
| Unused Python packages in `requirements.txt` | Changing the image's dependencies is untested; separate task |
