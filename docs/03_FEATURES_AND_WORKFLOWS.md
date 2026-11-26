# 03 — Features and Workflows

Every feature of the platform: what it is for, how a user runs it, and which code, API, tables, files and ML steps it touches.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status labels follow [status labels](README.md#status-labels). Evidence IDs refer to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md). Endpoint details (guards, request
and response shapes) are in [12_API_REFERENCE.md](12_API_REFERENCE.md); a one-table map is in
[inventory/feature_code_mapping.md](inventory/feature_code_mapping.md).

**How to read the status column.**

- **VERIFIED** means production evidence exists: database rows, files on disk or access-log entries.
- **CODE VERIFIED** means the full path was traced in source, but there is no production trace of its use.

**Paths.**

- File locations are relative to the **project folder** `<data_root>/<client slug>/<project slug>/`.
- `<data_root>` is `/dinomaly_data` inside the containers and `/data/dinomaly` on the host
  ([storage.py](../backend/app/storage.py)).

**Guards** (enforced by the backend, independent of the UI):

- *signed-in*: a valid session cookie.
- *admin*: `is_admin`.
- *same-origin*: an `Origin` header matching the host, required on every state-changing request.
- *project scope*: the project exists and is not denied to the account. With *new assets*, the project and its client
  must also not be archived (409 `PROJECT_ARCHIVED`).

---

## Contents

1. [Sign-in, sessions and own account](#1-sign-in-sessions-and-own-account)
2. [Account administration](#2-account-administration)
3. [Per-account access restrictions](#3-per-account-access-restrictions)
4. [Clients and projects](#4-clients-and-projects)
5. [Dataset browsing and previews](#5-dataset-browsing-and-previews)
6. [Dataset upload](#6-dataset-upload)
7. [Dataset split](#7-dataset-split)
8. [Dataset clone and colour conversion](#8-dataset-clone-and-colour-conversion)
9. [Dataset merge](#9-dataset-merge)
10. [Rename dataset or checkpoint](#10-rename-dataset-or-checkpoint)
11. [Deleting assets](#11-deleting-assets)
12. [Multi-category datasets](#12-multi-category-datasets)
13. [Training](#13-training)
14. [Training-memory guard](#14-training-memory-guard)
15. [Queue management](#15-queue-management)
16. [Checkpoints: list, details, download](#16-checkpoints-list-details-download)
17. [Checkpoint archive](#17-checkpoint-archive)
18. [Evaluation and post-processing](#18-evaluation-and-post-processing)
19. [Visualisation gallery](#19-visualisation-gallery)
20. [Training sessions and tags](#20-training-sessions-and-tags)
21. [Run and evaluation logs](#21-run-and-evaluation-logs)
22. [GPU panel](#22-gpu-panel)
23. [Live updates](#23-live-updates)
24. [Health endpoints (infrastructure)](#24-health-endpoints-infrastructure)
25. [Terminal-only operations](#25-terminal-only-operations)
26. [Backend-only and dead functionality](#26-backend-only-and-dead-functionality)
27. [Edit the images of a dataset](#27-edit-the-images-of-a-dataset)

---

## 1. Sign-in, sessions and own account

| Field | Detail |
|---|---|
| Purpose | Authenticate users and manage their own login sessions and password |
| User workflow | Open the app → `/login` → e-mail + password, "Keep me logged in" (default on) → redirected to the last project or `/clients`. Account page lists own sessions (device, IP, last seen) and can end them. A user with a temporary password sees a forced change dialog before anything else. Sign out from the sidebar |
| Frontend | [LoginPage.tsx](../frontend/src/pages/LoginPage.tsx) (`safeNext` open-redirect guard, [LoginPage.tsx:10-14](../frontend/src/pages/LoginPage.tsx#L10-L14)); [auth.tsx](../frontend/src/app/auth.tsx) (`AuthProvider`, `RequireAuth`, `RequireAdmin`, `signOut`); [PasswordForms.tsx](../frontend/src/components/PasswordForms.tsx) (`ForcedPasswordModal`, `ChangePasswordForm`); [AccountPage.tsx](../frontend/src/pages/AccountPage.tsx) |
| API | `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`, `POST /api/auth/password`, `GET /api/auth/sessions`, `DELETE /api/auth/sessions/{id}` ([auth.py](../backend/app/api/routes/auth.py)) |
| Backend | `AuthService.login/authenticate/logout/list_sessions/end_session` ([auth_service.py](../backend/app/services/auth_service.py)); `AccountService.change_own_password` ([account_service.py](../backend/app/services/account_service.py)); scrypt in [passwords.py](../backend/app/services/passwords.py) |
| Database | `users` (hash, `must_change_password`, `last_login_at`), `login_sessions` (only an HMAC-SHA256 hash of the token is stored), `login_failures` (rate limit: 5 failures / 300 s per IP + e-mail) |
| ML / storage | none |
| Dependencies | Session secret file (`auth.secret_key_file`); HTTPS (login returns 426 over plain HTTP) |
| Limitations | Single role flag; no SSO; sessions expire after 7 days or 3 days idle (production YAML values, evidence AUTH-01) |
| Status | VERIFIED (3 accounts, active sessions, `/api/auth/me` in proxy log) |

Security design details: [10_SECURITY_AND_TECHNICAL_DEBT.md](10_SECURITY_AND_TECHNICAL_DEBT.md).

## 2. Account administration

| Field | Detail |
|---|---|
| Purpose | Admins create and manage accounts; control whether new accounts may be created |
| User workflow | Users page (admin only) → create account (e-mail, name, admin flag, temporary password; the page suggests one) → ban/unban, reset password, delete; toggle "user creation enabled" |
| Frontend | [UsersPage.tsx](../frontend/src/pages/UsersPage.tsx) (route guarded by `RequireAdmin`), [ConfirmModal.tsx](../frontend/src/components/ConfirmModal.tsx) |
| API | `GET/POST /api/admin/users`, `PATCH /api/admin/users/{id}`, `POST /api/admin/users/{id}/password`, `DELETE /api/admin/users/{id}`, `GET/PATCH /api/admin/settings` ([users.py](../backend/app/api/routes/users.py)) |
| Backend | `AccountService.list_users/create_user/update_user/reset_password/delete_user` ([account_service.py](../backend/app/services/account_service.py)) |
| Database | `users` (soft delete: e-mail rewritten to `deleted-<id>@deleted.invalid`), `login_sessions` (ended on ban, reset, delete), `app_settings` (`user_creation_enabled`, default true; table empty in production, evidence DB-05) |
| ML / storage | none |
| Limitations | The API can change e-mail, name and admin role, but the UI only sends ban/unban (`isActive`). The suggested temporary password uses `Math.random` over a 10-word list + 4 digits (≈20 bits, [UsersPage.tsx:14-21](../frontend/src/pages/UsersPage.tsx#L14-L21), evidence FE-04). The last active admin cannot be banned, demoted or deleted |
| Status | VERIFIED (3 accounts); edit-profile part of the API has no UI |

## 3. Per-account access restrictions

| Field | Detail |
|---|---|
| Purpose | Hide whole clients or single projects from specific non-admin accounts |
| User workflow | Users page → "Access" on an account → tick denied clients / projects → save. The restricted user no longer sees them anywhere, including live updates; queue and GPU views mask other projects' jobs |
| Frontend | [AccessDialog.tsx](../frontend/src/components/AccessDialog.tsx) |
| API | `GET /api/admin/access`, `GET/PUT /api/admin/users/{id}/access` |
| Backend | [access_service.py](../backend/app/services/access_service.py) (`Access.allows`, `hides_path`; admins never restricted, `ADMIN_UNRESTRICTED`); enforcement in [api/access.py](../backend/app/api/access.py) (masking, `require_unrestricted`, `require_job_access`), `ProjectService.scope/check_client/check_project`, list filters, SSE visibility in [change_feed.py](../backend/app/services/change_feed.py) |
| Database | `access_denials` (`project_id` NULL = whole client) |
| Limitations | Deny-list model: everyone sees everything by default. Restricted accounts cannot reorder or freeze the whole queue |
| Status | VERIFIED (1 denial row in production) |

## 4. Clients and projects

| Field | Detail |
|---|---|
| Purpose | Organise all work as client → project; each project owns its own folders |
| User workflow | Clients page → create / edit / archive / reactivate a client → open it → create projects → open a project: Overview tab with run and evaluation history, tabs Train / Datasets / Checkpoints / Sessions. Admins can delete empty clients and delete projects (typing the project name when it holds data) |
| Frontend | [ClientsPage.tsx](../frontend/src/pages/ClientsPage.tsx) (incl. `ClientDetailPage`), [RecordModals.tsx](../frontend/src/components/RecordModals.tsx), [ProjectPage.tsx](../frontend/src/pages/ProjectPage.tsx), [project.tsx](../frontend/src/app/project.tsx) (current project, remembered in `localStorage`, archived notice) |
| API | `GET/POST /api/clients`, `GET/PATCH/DELETE /api/clients/{id}`, `POST /api/clients/{id}/archive|reactivate`, `GET/POST /api/projects`, `GET/PATCH/DELETE /api/projects/{id}`, `POST /api/projects/{id}/archive|reactivate`, `GET /api/runs` ([clients.py](../backend/app/api/routes/clients.py)) |
| Backend | [project_service.py](../backend/app/services/project_service.py); project delete in `AssetService.delete_project` ([asset_service.py](../backend/app/services/asset_service.py)); history in `QueueService.history` |
| Database | `clients`, `projects` (+ cascade deletes of `training_jobs`, `evaluation_jobs`, `session_tags`, `access_denials`, `checkpoint_archives` on project delete) |
| Storage | Client create: `mkdir <data_root>/<client slug>`; project create: `datasets/`, `checkpoints/`, `experiments/`, `yolo_models/`; client delete removes the empty folder; project delete renames the folder to `.deleting-*`, then removes it |
| Limitations | An archived project or client refuses new assets (uploads, trainings, evaluations, …) but still allows tags and reading. `POST /api/clients/{id}/projects` duplicates `POST /api/projects` and is used only by tests |
| Status | VERIFIED (in use in production) |

## 5. Dataset browsing and previews

| Field | Detail |
|---|---|
| Purpose | Look through a project's dataset folders and images, including ground-truth masks and anomaly overlays |
| User workflow | Datasets tab → folder tree with state badges ("ready", "needs split", other) → click images to preview; "review anomalies" mode shows defect images with their mask overlay |
| Frontend | [DatasetsPage.tsx](../frontend/src/pages/DatasetsPage.tsx), [ReadyDatasets.tsx](../frontend/src/components/ReadyDatasets.tsx), [DatasetCheckpoints.tsx](../frontend/src/components/DatasetCheckpoints.tsx) |
| API | `GET /api/browse` (`review=anomalies` option), `GET /api/ready`, `GET /api/dataset-image` (WebP) ([datasets.py](../backend/app/api/routes/datasets.py)) |
| Backend | `DatasetService.browse/browse_anomaly_review/list_ready/preview` ([dataset_service.py](../backend/app/services/dataset_service.py)); [dataset_ops/layout.py](../dataset_ops/layout.py), [dataset_ops/previews.py](../dataset_ops/previews.py) |
| Database | none |
| Storage | Reads `datasets/`; writes the preview cache under `paths.state/views` (`/data/dinomaly/.platform/views`, 19 MB in production) |
| Status | VERIFIED |

## 6. Dataset upload

| Field | Detail |
|---|---|
| Purpose | Bring new images (and optional box annotations) into a project |
| User workflow | Datasets tab → Upload → name + choose a zip, loose images or a folder → files are sent in the background (3 at a time; the upload survives navigating away; a warning appears when closing the tab) → finish → new dataset folder appears |
| Frontend | [DatasetUpload.tsx](../frontend/src/components/DatasetUpload.tsx), [uploads.tsx](../frontend/src/app/uploads.tsx) (`UploadProvider`, XHR with progress) |
| API | `POST /api/datasets/upload`, `POST /api/datasets/upload/{token}/file`, `POST …/finish`, `DELETE /api/datasets/upload/{token}` ([uploads.py](../backend/app/api/routes/uploads.py)) |
| Backend | `UploadService` ([upload_service.py](../backend/app/services/upload_service.py)): name rule, image decoding check, zip extraction with ratio and path checks, box JSON manifests, staging sweep |
| Database | none (upload sessions are held **in memory** in the single backend process) |
| Storage | Staging `datasets/.upload-<16 hex>/`, then an atomic rename to `datasets/<name>` |
| Limits | 20 000 files, 4 GiB total, 40 MiB per image, 2 MiB per JSON, 60 MP per image; image types `.jpg .jpeg .png .bmp .tif .tiff .webp`; **refused when less than 6 GiB would remain free** ([upload_service.py:47-60](../backend/app/services/upload_service.py#L47-L60)). nginx allows 4 GB only on the `/file` route |
| Limitations | Production disk had ≈6 GB free on 2026-11-08, so uploads are effectively blocked until space is freed ([10](10_SECURITY_AND_TECHNICAL_DEBT.md)). A backend restart loses unfinished uploads |
| Status | VERIFIED (by artefacts) |

## 7. Dataset split

| Field | Detail |
|---|---|
| Purpose | Turn a folder with good and bad images into the Dinomaly layout `train/good`, `test/good`, `test/bad` (+ `ground_truth/bad` masks when available) |
| User workflow | Datasets tab → a "needs split" folder → Split → destination name, train percentage, seed → new ready dataset. Admins can tick "replace original" |
| Frontend | [SplitDialog.tsx](../frontend/src/components/SplitDialog.tsx) |
| API | `POST /api/split` (*new assets*; `replace_original` also needs admin) |
| Backend | `DatasetService.split` → [dataset_ops/split.py](../dataset_ops/split.py), [dataset_ops/masks.py](../dataset_ops/masks.py); `AssetService.split_replacing` for replace-original |
| Database | none |
| Storage | New dataset folder; with replace-original, swap and removal of the original |
| Limitations | Good/bad folder names must be one of `good, ok, normal` / `bad, anomaly, anomalie, anomalies, defect, defects, ng` ([layout.py:21-22](../dataset_ops/layout.py#L21-L22)). The API accepts `good_folder`/`bad_folder` but the UI never sends them |
| Status | VERIFIED (by artefacts: `_split` datasets) |

## 8. Dataset clone and colour conversion

| Field | Detail |
|---|---|
| Purpose | Copy a dataset, and optionally convert a copy's images to another colour representation for experiments |
| User workflow | Datasets tab → Clone (new name) → optionally Convert the clone to `hsv`, `hs`, `lab_a` or `hue` |
| Frontend | [CloneDialog.tsx](../frontend/src/components/CloneDialog.tsx), [ConvertDialog.tsx](../frontend/src/components/ConvertDialog.tsx) |
| API | `POST /api/datasets/clone`, `POST /api/datasets/convert` |
| Backend | `CloneService.clone/convert` ([clone_service.py](../backend/app/services/clone_service.py)); [dataset_ops/clone.py](../dataset_ops/clone.py), [dataset_ops/conversion/](../dataset_ops/conversion) |
| Storage | Copy into staging then rename; marker `.dinomaly-clone.json` records the source and conversion; conversions are done in place through staging and swap; `<mode>_conversion_summary.json` |
| ML | A converted dataset's pixels are already transformed on disk. Training input modes (`rgb, lab_a, hs, hsv`) are a separate, on-the-fly option ([05](05_MACHINE_LEARNING_PIPELINE.md)) |
| Limitations | Disk-space check before copying. Evaluation post-processing refuses converted datasets |
| Status | VERIFIED (by the clone and conversion markers found in production data) |

## 9. Dataset merge

| Field | Detail |
|---|---|
| Purpose | Combine several ready datasets of a project into a new one |
| User workflow | Datasets tab → Merge → choose sources and a name → dry run shows the result → confirm |
| Frontend | [MergeDialog.tsx](../frontend/src/components/MergeDialog.tsx) |
| API | `POST /api/datasets/merge` (`dry_run` true, then false) |
| Backend | `MergeService.merge` ([merge_service.py](../backend/app/services/merge_service.py)) → [dataset_ops/merge.py](../dataset_ops/merge.py) |
| Storage | Staging, then rename to the new dataset |
| Limitations | Sources must have the same structure (plain or multi-category with the same categories, same colour conversion, masks for all or none) ([README.md](../README.md)) |
| Status | CODE VERIFIED (released 2026-10-27; individual production merges not traced) |

## 10. Rename dataset or checkpoint

| Field | Detail |
|---|---|
| Purpose | Rename a dataset or checkpoint while keeping every record that names it correct |
| User workflow | Datasets or Checkpoints tab → menu → Rename (admin only) |
| Frontend | [RenameDialog.tsx](../frontend/src/components/RenameDialog.tsx) |
| API | `POST /api/projects/{id}/datasets/{name}/rename`, `POST /api/projects/{id}/checkpoints/{name}/rename` ([assets.py](../backend/app/api/routes/assets.py)) |
| Backend | [rename_service.py](../backend/app/services/rename_service.py), [references.py](../backend/app/services/references.py) |
| Database | Rewrites `training_jobs`, `evaluation_jobs`, `session_tags`, `checkpoint_archives` rows |
| Storage | Renames the dataset folder and session folders, or the `.pth`, its sidecar JSON and evaluations folder; rewrites JSON references atomically |
| Status | CODE VERIFIED (covered by `tests/backend/test_rename_merge.py`) |

## 11. Deleting assets

| Field | Detail |
|---|---|
| Purpose | Remove datasets, checkpoints, training sessions, run records, evaluation records and saved evaluation/visualisation folders |
| User workflow | Menu → Delete → confirmation dialog (admin only) |
| Frontend | [useAssetDelete.tsx](../frontend/src/lib/useAssetDelete.tsx), [DeleteDialog.tsx](../frontend/src/components/DeleteDialog.tsx); evaluation and visualisation deletes from [CheckpointsPage.tsx](../frontend/src/pages/CheckpointsPage.tsx) and [VisualizePanel.tsx](../frontend/src/components/VisualizePanel.tsx) |
| API | `DELETE /api/projects/{id}/datasets/{name}`, `…/checkpoints/{name}`, `…/sessions/{name}`, `…/runs/{job_id}`, `…/evaluations/{evaluation_id}`, `…/checkpoints/{c}/evaluations/{name}`, `…/checkpoints/{c}/visualizations/{name}` |
| Backend | [asset_service.py](../backend/app/services/asset_service.py), `EvaluationService.delete_run`, `VisualizationService.delete` |
| Database / storage | Dataset delete is refused while the dataset is in use; checkpoint delete removes `.pth`, sidecar and evaluations; run/evaluation-record deletes touch the DB only; folder deletes remove the evaluation or visualisation folder |
| Status | CODE VERIFIED (covered by `tests/backend/test_deletes.py`) |

## 12. Multi-category datasets

| Field | Detail |
|---|---|
| Purpose | Train one model on several product categories and get metrics per category |
| User workflow | Created **in a terminal**: `python -m dataset_ops.categories <folder> [category ...]` writes `.dinomaly-categories.json`. In the UI the folder then appears as one ready dataset; training, evaluation and visualisation handle it automatically |
| Frontend | Category badges and per-category results in [ReadyDatasets.tsx](../frontend/src/components/ReadyDatasets.tsx), [CheckpointsPage.tsx](../frontend/src/pages/CheckpointsPage.tsx), [VisualizationPage.tsx](../frontend/src/pages/VisualizationPage.tsx) |
| Backend / ML | Marker read by [dataset_ops/layout.py:20](../dataset_ops/layout.py#L20); training concatenates every category's `train/` folder; evaluation writes `metrics_by_category.csv` and `categories/<name>/` ([05](05_MACHINE_LEARNING_PIPELINE.md)) |
| Limitations | No UI to create one. Clone and conversion keep the marker |
| Status | VERIFIED (a multi-category marker exists in production data) |

## 13. Training

| Field | Detail |
|---|---|
| Purpose | Train a Dinomaly model on a ready dataset and produce a checkpoint |
| User workflow | Train tab → choose dataset, backbone family (DINOv2 / DINOv3) and size, input mode, iterations, batch size, image and crop size, layer grouping, checkpoint name → the memory estimate shows whether it fits → **Train** → the job is queued; the page polls progress every 3 s (iterations done / total, percent, log tail); **Stop training** ends the current run; **Delete this experiment** removes its experiment folder and record |
| Frontend | [TrainPage.tsx](../frontend/src/pages/TrainPage.tsx), [GpuSummary.tsx](../frontend/src/components/GpuSummary.tsx) |
| API | `GET /api/defaults`, `GET /api/ready`, `GET /api/training/estimate`, `GET /api/gpu`, `GET /api/job`, `POST /api/train`, `POST /api/stop`, `POST /api/delete` ([training.py](../backend/app/api/routes/training.py)) |
| Backend | `QueueService.enqueue` ([queue_service.py:292](../backend/app/services/queue_service.py#L292)) → `validate_run` ([training/execution/train.py](../training/execution/train.py)) → fit check → insert job → `_try_advance` → `RunnerHandoff` marks the job for the runner ([worker_launcher.py](../backend/app/services/worker_launcher.py)) |
| Runner / ML | `runner` container claims the job (`FOR UPDATE SKIP LOCKED`) → `python -m training.workers.train_worker --job-id` → `dinomaly_core.runner.train_model` on the GPU ([05](05_MACHINE_LEARNING_PIPELINE.md)) |
| Database | `training_jobs` (config, status, progress, pid, `runner_id`, heartbeat), `queue_state` |
| Storage | `experiments/<dataset>_vN/{config.json, progress.json, train.log}`; `checkpoints/<name>.pth` + `<name>.json` sidecar |
| Limitations | One job on the GPU at a time (training and evaluation share it). `GET /api/job` has side effects: it takes the queue lock and may fail a dead job or start the next one (evidence API-04). DINOv3 small and large do not work, and `input_mode: auto` means RGB ([01 §7](01_PROJECT_OVERVIEW.md#7-implemented-vs-incomplete-or-broken)) |
| Status | VERIFIED (10 trainings, all DINOv2-reg) |

## 14. Training-memory guard

| Field | Detail |
|---|---|
| Purpose | Refuse a training that would not fit in GPU memory, before it starts |
| User workflow | On the Train form, every change of backbone, crop size or batch size updates the estimate ("fits" / "does not fit, try batch N") |
| Frontend | [TrainPage.tsx](../frontend/src/pages/TrainPage.tsx) (estimate call) |
| API | `GET /api/training/estimate`; enforced again in `POST /api/train` (400 `DOES_NOT_FIT`, [queue_service.py:297](../backend/app/services/queue_service.py#L297)) |
| Backend | `GpuService.fit_check` ([gpu_service.py](../backend/app/services/gpu_service.py)) with tables in [training_memory.py](../backend/app/services/training_memory.py) |
| Limitations | Memory tables were **measured on the V100-16GB**; another GPU needs a re-measure with [backend/cli/measure_training_memory.py](../backend/cli/measure_training_memory.py). `image_size` is accepted but ignored by the estimate |
| Status | CODE VERIFIED (`tests/backend/test_training_memory.py`) |

## 15. Queue management

| Field | Detail |
|---|---|
| Purpose | See and control waiting trainings |
| User workflow | Queue page → list of running and waiting jobs (other projects' jobs hidden for restricted users) → reorder, freeze/unfreeze a job, freeze/unfreeze the whole queue, cancel |
| Frontend | [QueuePage.tsx](../frontend/src/pages/QueuePage.tsx) (polls every 4 s) |
| API | `GET /api/queue`, `POST /api/queue/reorder|cancel|freeze-job|unfreeze-job|freeze|unfreeze` ([queue.py](../backend/app/api/routes/queue.py)) |
| Backend | `QueueService.snapshot/reorder/cancel/set_job_frozen/set_frozen`; queue poller thread advances the queue every `gpu.queue_poll_seconds` |
| Database | `training_jobs` (position, frozen), `queue_state` (global freeze, row lock) |
| Limitations | Reorder and whole-queue freeze need an unrestricted account. Only trainings are queued; evaluations wait for a free GPU slot instead |
| Status | VERIFIED (queue used for 10 trainings) |

## 16. Checkpoints: list, details, download

| Field | Detail |
|---|---|
| Purpose | Browse trained models, their training settings and saved evaluations; download the `.pth` |
| User workflow | Checkpoints tab → searchable, filterable list → open one: backbone, sizes, dataset, metrics of past evaluations → Download |
| Frontend | [CheckpointsPage.tsx](../frontend/src/pages/CheckpointsPage.tsx), [checkpointLinks.ts](../frontend/src/lib/checkpointLinks.ts), [DatasetCheckpoints.tsx](../frontend/src/components/DatasetCheckpoints.tsx) |
| API | `GET /api/checkpoints`, `GET /api/checkpoint`, `GET /api/checkpoints/download` (streamed; nginx buffering off) |
| Backend | `CheckpointService.list/detail` ([checkpoint_service.py](../backend/app/services/checkpoint_service.py)), metadata read with a restricted unpickler |
| Database | `checkpoint_archives` (archive flags); `evaluation_jobs` for the active evaluation |
| Storage | `checkpoints/*.pth` + sidecar `.json`; `checkpoints/evaluations/<ckpt>/` |
| Status | VERIFIED (checkpoints present; downloads in logs) |

## 17. Checkpoint archive

| Field | Detail |
|---|---|
| Purpose | Hide old checkpoints from the default list without moving or deleting them |
| User workflow | Checkpoints tab → menu → Archive / Restore; filter "archived" to see them |
| Frontend | [CheckpointsPage.tsx:99](../frontend/src/pages/CheckpointsPage.tsx#L99) (`setArchived`) |
| API | `POST /api/checkpoints/archive`, `POST /api/checkpoints/unarchive` |
| Backend | [checkpoint_archive_service.py](../backend/app/services/checkpoint_archive_service.py) |
| Database | `checkpoint_archives` (project, checkpoint name, archived_at) |
| Storage | none (the file stays where it is) |
| Limitations | Refused in archived projects (*new assets* guard) |
| Status | CODE VERIFIED — **never used in production** (0 rows) |

## 18. Evaluation and post-processing

| Field | Detail |
|---|---|
| Purpose | Measure a checkpoint on a dataset's test split; optionally restrict the anomaly map to YOLO-detected inspection zones and ignore green board areas |
| User workflow | Checkpoints tab → open a checkpoint → choose a ready dataset → optional post-processing: YOLO model (from `<project>/yolo_models/*.pt`), confidence, kept classes, green mask, closing radius and iterations → readiness check (GPU memory) → **Evaluate** → progress → metrics table; results stay listed under the checkpoint; **Stop** and (admin) delete |
| Frontend | [CheckpointsPage.tsx](../frontend/src/pages/CheckpointsPage.tsx) (polls `/api/evaluation` every 3 s) |
| API | `GET /api/evaluation/readiness`, `GET /api/yolo-models`, `POST /api/evaluate`, `GET /api/evaluation`, `POST /api/evaluation/stop`, `DELETE …/checkpoints/{c}/evaluations/{name}` ([evaluations.py](../backend/app/api/routes/evaluations.py)) |
| Backend | `EvaluationService.start` ([evaluation_service.py:88](../backend/app/services/evaluation_service.py#L88)) validates `PostProcess` ([dataset_ops/postprocess.py](../dataset_ops/postprocess.py)), resolves the YOLO model ([yolo_models.py](../backend/app/services/yolo_models.py); classes listed by a `python -m dataset_ops.yolo_zones classes` subprocess and cached), creates the evaluation folder and job |
| Runner / ML | `evaluation_worker` → `dinomaly_core.runner.evaluate_model` (ungated) or `_evaluate_gated` (YOLO via ultralytics + green HSV mask). Metrics: image AUROC/AP/F1, pixel AUROC/AP/F1/AUPRO, best-F1 threshold ([05](05_MACHINE_LEARNING_PIPELINE.md)) |
| Database | `evaluation_jobs` (`kind = evaluation`, status, `metrics` JSONB copy) |
| Storage | `checkpoints/evaluations/<ckpt>/evaluation_vN/{config.json, test.log, metrics.json, metrics.csv, individual_scores.csv}`; gated runs add `gated_scores.csv`; multi-category runs add `metrics_by_category.csv`, `categories/<name>/` |
| Limitations | Evaluations are not queued: `POST /api/evaluate` answers 409 when the GPU is busy or another evaluation runs. Post-processing needs RGB checkpoints and non-converted datasets; YOLO models must be copied into the project folder manually (no upload UI). Ungated evaluation runs inference twice (once for metrics, once for the score CSV). `GET /api/evaluation` can mark a dead job failed (side effect) |
| Status | VERIFIED (evaluations in production); post-processing CODE VERIFIED (YOLO class caches exist) |

## 19. Visualisation gallery

| Field | Detail |
|---|---|
| Purpose | Show, image by image, where the model sees anomalies and whether its decision is right |
| User workflow | Checkpoints tab → open a checkpoint → Visualise panel: dataset, mode (heatmap or red boxes), optional post-processing (YOLO zones, green board; the evaluation's options), optional global or per-category threshold, optional image limit → run → open the gallery page: original vs result panels, decision per image, thresholds used, confusion matrix (overall and per category) |
| Frontend | [VisualizePanel.tsx](../frontend/src/components/VisualizePanel.tsx), [VisualizationPage.tsx](../frontend/src/pages/VisualizationPage.tsx) |
| API | `POST /api/visualize`, `GET /api/visualizations`, `GET /api/visualization`, `GET /api/visualization-image`, `DELETE …/checkpoints/{c}/visualizations/{name}` ([visualizations.py](../backend/app/api/routes/visualizations.py)) |
| Backend | `EvaluationService.start_visualization` ([evaluation_service.py:138](../backend/app/services/evaluation_service.py#L138)); [visualization_service.py](../backend/app/services/visualization_service.py) |
| Runner / ML | `evaluation_worker` → [dinomaly_core/visualization.py](../dinomaly_core/visualization.py) `render_visualization`: scores all test images (through `gate_map` when post-processing is chosen), picks a threshold per category (given > global > best-F1 over those scores, or mean+3σ), renders panels |
| Database | `evaluation_jobs` (`kind = visualization`) |
| Storage | `checkpoints/evaluations/<ckpt>/visualization_vN/{panels/*.jpg, records.json, visualization.json}` |
| Limitations | Shares the single evaluation GPU slot (409 when busy). Post-processing is the evaluation's (zones + green), plain RGB datasets only. The confusion matrix and per-category thresholds are stored only by runs made after the 2026-11-08 runner update; for an older run whose every test image was drawn, since v3 the backend rebuilds the matrix from `records.json` (`matrix_from_records`), but not the per-category thresholds. The three earlier production runs (up to 2026-10-30) lack them, because the runner then ran older code (evidence PRD-10, PRD-14) |
| Status | VERIFIED (3 runs, gallery images served); matrix/thresholds CODE VERIFIED |
| Matrix and Scores view (live since v3) | Each case of the confusion matrix shows TN / FP / FN / TP, its count, its percentage of its real class (good or defective images) and a one-line meaning. A **Scores** button opens a table of every image ranked by score (rank 1 = highest score) with its name, score, real class, model classification and result; the order can be inverted, and filtering by real class, category or name never renumbers the ranks. [VisualizationScores.tsx](../frontend/src/components/VisualizationScores.tsx); matrix rebuild in [visualization_service.py](../backend/app/services/visualization_service.py) |

## 20. Training sessions and tags

| Field | Detail |
|---|---|
| Purpose | Review past training runs (experiment folders) and label them |
| User workflow | Sessions tab → list of experiments with status and settings → open one: config, progress, log → add or edit tags |
| Frontend | [SessionsPage.tsx](../frontend/src/pages/SessionsPage.tsx) |
| API | `GET /api/sessions`, `GET /api/session`, `POST /api/session/tags` (allowed in archived projects); `GET /api/session/tags` is unused by the UI |
| Backend | [session_service.py](../backend/app/services/session_service.py), [tag_repository.py](../backend/app/repositories/tag_repository.py) |
| Database | `session_tags`; `GET /api/sessions` also calls `current_job` (queue-lock side effect) |
| Storage | Reads `experiments/<name>/` |
| Status | VERIFIED (9 experiment folders, 1 tag row) |

## 21. Run and evaluation logs

| Field | Detail |
|---|---|
| Purpose | Read, download or copy the log of a training or evaluation |
| User workflow | Project Overview → a run or evaluation → Log: last 256 KiB, refreshed every 3 s while running; Download (whole file); Copy |
| Frontend | [LogDialog.tsx](../frontend/src/components/LogDialog.tsx) (opened from [ProjectPage.tsx](../frontend/src/pages/ProjectPage.tsx)), [clipboard.ts](../frontend/src/lib/clipboard.ts) |
| API | `GET /api/projects/{id}/runs/{job_id}/log[?download=1]`, `GET /api/projects/{id}/evaluations/{evaluation_id}/log[?download=1]` ([logs.py](../backend/app/api/routes/logs.py)) |
| Backend | [log_service.py](../backend/app/services/log_service.py) (also finds logs of records written by the older `/app/experiments/...` layout) |
| Database | `training_jobs.log_path`, `evaluation_jobs.log_path` |
| Storage | `experiments/<run>/train.log`; `checkpoints/evaluations/<ckpt>/<run>/test.log` |
| Status | CODE VERIFIED (log files exist) |

## 22. GPU panel

| Field | Detail |
|---|---|
| Purpose | Show GPU memory and the processes using it, and whether a job can start now |
| User workflow | Visible on the Train and Checkpoints tabs |
| Frontend | [GpuSummary.tsx](../frontend/src/components/GpuSummary.tsx) |
| API | `GET /api/gpu` (`fresh=1` forces a re-read) |
| Backend | [gpu_service.py](../backend/app/services/gpu_service.py): runs `nvidia-smi` in the backend container and reads host processes through `/host/proc`; masked for restricted accounts |
| Limitations | The GPU is shared with processes outside the platform (e.g. a separate YOLO process was using ≈0.5 GB on 2026-11-08); readiness accounts for them |
| Status | CODE VERIFIED |

## 23. Live updates

| Field | Detail |
|---|---|
| Purpose | Refresh open pages when something changes (new dataset, job finished, access changed, …) without reloading |
| User workflow | Automatic. One stream per browser; other tabs receive events through a BroadcastChannel. Pages also keep polling, as a fallback |
| Frontend | [live.tsx](../frontend/src/app/live.tsx) (`LiveProvider`, `useLive`; Web Locks + BroadcastChannel) |
| API | `GET /api/events` (Server-Sent Events; nginx buffering off, 1 h read timeout) ([events.py](../backend/app/api/routes/events.py)) |
| Backend | `ChangeWatcher` thread scans DB and data folder every 2 s, or at once after any successful write (`PokeAfterChanges` middleware); `EventHub` pushes `change`, `resync` and `bye` events; visibility filtered per account ([change_feed.py](../backend/app/services/change_feed.py)) |
| Limitations | In-memory, single backend process only |
| Status | CODE VERIFIED (nginx `/api/events` location active) |

## 24. Health endpoints (infrastructure)

| Field | Detail |
|---|---|
| Purpose | Liveness and readiness for container health checks |
| API | `GET /api/health/live` (no caller); `GET /api/health/ready` (database `SELECT 1` + data-root check), used by the backend image `HEALTHCHECK` |
| Limitations | Readiness does not check the GPU, the weights or the runner |
| Status | VERIFIED (200 on 2026-11-08) |

## 25. Terminal-only operations

These are not web features. They run with `python -m …` on the host, or inside the backend container for `manage_users`.

| Command | Purpose | Status |
|---|---|---|
| `python -m backend.cli.manage_users add/list/disable/enable/password` | First admin and emergency account management | Operator tool |
| `python -m dataset_ops.categories <folder> [category ...]` | Create a multi-category dataset | Operator tool (only way to create one) |
| `python -m dataset_ops.conversion.<mode>` | Colour-convert a dataset outside the UI | Operator tool |
| `python -m training.cli.train / train_lc3 / evaluate / visualize / prepare_dataset` | Interactive training, evaluation and visualisation without the queue | DEVELOPMENT ONLY (in the image, never called there) |
| `python -m backend.cli.measure_training_memory` | Re-measure GPU memory tables | Maintenance tool (not in image) |

The terminal commands write into the same data folders, but **bypass the queue and the database records**
([README.md](../README.md)).

## 26. Backend-only and dead functionality

| Item | Situation | Status |
|---|---|---|
| `GET /api/people` | Returned account names for "created by" labels; no caller anywhere (evidence API-02) | DEAD CODE: removed 2026-11-08, live since image v2 (code not yet committed) |
| `GET /api/session/tags`, `POST /api/clients/{id}/projects` | Used only by tests (evidence API-03) | Backend-only |
| `PATCH /api/admin/users/{id}` fields `email`, `name`, `isAdmin` | No UI | Backend-only |
| Query options `q`, `status`, `accepting`, `client_id`; split `good_folder`/`bad_folder` | Accepted, never sent by the UI | Backend-only |
| Inline worker mode (`workers.mode: inline`) | Backend runs jobs as its own child processes; production uses the runner | CONFIGURED BUT UNUSED |
| DINOv3 small / large | Offered in the UI, fail at load (evidence ML-11) | Broken (see [01 §7](01_PROJECT_OVERVIEW.md#7-implemented-vs-incomplete-or-broken)) |

Full list of unused code and configuration: [13_DEAD_CODE_AND_UNUSED_COMPONENTS.md](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md).

## 27. Edit the images of a dataset

Status: live in image v3 since 2026-11-08 (migration 0013).

| Field | Detail |
|---|---|
| Purpose | Correct a dataset after it was built: delete wrong images, or move an image to another group of the same dataset (for example `test/good` → `test/bad`, or → `train/good`) |
| User workflow | Datasets → open a dataset → open a group folder (`train/good`, `test/good`, `test/bad`) → **Select** (tick several images, shift-click for a range) or open one image in the viewer → **Move to…** (choose the destination group) or **Delete**. **Deleted box** lists what was deleted: restore it, or (administrators) wipe it from the server for good. **History** shows every move, deletion, restore and wipe with who, when and from → to |
| Frontend | [DatasetsPage.tsx](../frontend/src/pages/DatasetsPage.tsx), [ImageMoveDialog.tsx](../frontend/src/components/ImageMoveDialog.tsx), [ImageDeleteDialog.tsx](../frontend/src/components/ImageDeleteDialog.tsx), [DatasetTrash.tsx](../frontend/src/components/DatasetTrash.tsx), [ImageHistory.tsx](../frontend/src/components/ImageHistory.tsx), [imageEdit.ts](../frontend/src/lib/imageEdit.ts) |
| API | `GET /api/browse` (adds `image_edit`), `POST …/datasets/{name}/images/move`, `…/images/delete`, `GET …/images/history`, `GET …/trash`, `GET …/trash/{id}/image`, `POST …/trash/restore`, `…/trash/purge` ([12 §3.17](12_API_REFERENCE.md)) |
| Backend | [dataset_image_service.py](../backend/app/services/dataset_image_service.py), [routes/dataset_images.py](../backend/app/api/routes/dataset_images.py), folder helpers in [dataset_ops/image_groups.py](../dataset_ops/image_groups.py) |
| Database | `dataset_trash` (one row per box entry and its state: in the box, restored, wiped) and `dataset_image_events` (the history), migration [0013](../backend/migrations/versions/0013_dataset_images.py) |
| Storage | Deleted files move to the hidden folder `<dataset>/.trash/<id>/{image,mask}/` plus `meta.json`; hidden, so training, evaluation, listings, merges and clones ignore it. Wiping removes that folder |
| Rules | A defect image (`test/bad`) with a mask that is deleted takes its mask along. A defect image moved to a good group leaves its mask in the box (a mask means nothing for a good image); restoring that mask needs the image to be back in `test/bad`. Only the image's own mask is taken (same name, or name + `_mask`). Moves stay inside the same category of a multi-category dataset. A name that already exists in the destination is skipped with a reason. `train/good` cannot be emptied. Links are never touched. Refused (409 `IN_USE`) while a training or evaluation uses the dataset, and (409 `PROJECT_ARCHIVED`) in an archived project. Wiping is for administrators; everything else for any account that may use the project |
| Limitations | A dataset that checkpoints were trained on no longer matches them after an edit (they keep their results). A moved defect image has no mask until one is added, so pixel metrics need masks for all defect images. At most 5 000 images per request. The deleted box uses disk space until it is wiped |
| Status | VERIFIED on demo data (21 tests in `tests/backend/test_dataset_images.py`; the whole flow run in a real browser against the real backend); not yet used on production data |
