# RFC 0001 — Dinomaly Lab: functionalities of the platform, by section

## 1. Abstract

Dinomaly Lab is a self-hosted web platform to train, evaluate and visualise unsupervised anomaly-detection models on
images of industrial parts. A user prepares a dataset, trains a Dinomaly model on the server's single GPU, scores it on a
test split and inspects where it looks and what it decides. Work is organised by client and project, GPU jobs are
queued, and access is controlled per account.

This RFC lists every functionality of the application, section by section: what the user can do, which interfaces carry
it, what it is built on, and what limits it. It is meant as the reference to review, present or decide on the platform.
It does not describe the code line by line.

## 2. Motivation and scope

**Problem.** Dinomaly experiments used to be run by hand from scripts: results were scattered and two trainings could
collide on the one GPU. The model needs no defect labels: it learns what a good item looks like and flags what differs.

**Users.** Internal engineers and data people working on client projects. Two account types exist: administrators and
members.

**In scope.** Batch training and evaluation on datasets stored on the server; one server, one V100 GPU (16 GB).

**Out of scope today.** Online inference, camera or production-line integration, comparison and benchmark views,
training charts, notifications, several GPU jobs at once or several GPUs.

## 3. Terms

| Term | Meaning |
|---|---|
| Client / project | Two-level organisation of all work; each project owns a folder on disk |
| Dataset | A folder of images in the MVTec layout: `train/good`, `test/good`, `test/bad`, optional `ground_truth/bad` masks |
| Ready dataset | A dataset whose `train/good` holds images (others need a split first) |
| Category | One sub-dataset of a multi-category dataset (own train/test folders, own metrics) |
| Checkpoint | A trained model: a `.pth` file with a `.json` sidecar of its settings |
| Session | An experiment folder written by one training (configuration, progress, log) |
| Evaluation | Scoring of a checkpoint on a dataset's test split (image and pixel metrics) |
| Visualisation | A saved gallery of heatmaps or boxes with each image's decision |
| Runner | The container that claims queued jobs and starts the training, evaluation and visualisation workers |
| Deleted box | The holding place of images taken out of a dataset until they are restored or wiped |

## 4. Sign-in, sessions and own account

**Purpose.** Identify who is using the platform; there is no sign-up.

**Functionalities**
- Sign in with e-mail and password; optional "keep me signed in".
- A temporary password must be changed before anything else.
- On the Account page, see and end your own sessions (device, IP address, last use).
- Accounts are created only by an administrator (see Users, roles and access control).

**Interfaces.** UI: Login, Account. API: `/api/auth/login`, `logout`, `me`, `password`, `sessions`. Data: tables `users`,
`login_sessions`, `login_failures`. Passwords are hashed with scrypt; the session token lives in an HttpOnly cookie that the
page never reads.

**Limits.** One role flag (administrator or not); no single sign-on. Sessions end after 7 days, or 3 days unused.

## 5. Users, roles and access control

**Functionalities**
- Administrators create accounts with a temporary password, ban and unban, reset passwords and delete accounts.
- A setting turns account creation on or off.
- Access restrictions hide whole clients or single projects from a member account. A restricted member does not see the
  hidden work anywhere: lists, queue, GPU panel or live updates.

**Interfaces.** UI: Users, Access dialog. API: `/api/users`, `/api/users/{id}/access`, `/api/settings`. Data: `users`,
`access_denials`, `app_settings`.

**Limits.** Deny-list model: everyone sees everything unless it is hidden from them. The first administrator and a lost
administrator password are handled from a terminal, not from the UI.

## 6. Clients and projects

**Functionalities**
- Create, edit, archive and reactivate clients; open a client to see its projects.
- A project has five tabs: Overview, Train, Datasets, Checkpoints, Sessions.
- Overview shows counts, the project's folder and the recent training runs.
- Archived projects stay readable but refuse new uploads, trainings, evaluations and image edits.
- Only administrators delete; a project that holds data requires its exact name to be typed to confirm.

**Interfaces.** UI: Clients, ClientDetail, Project. API: `/api/clients`, `/api/projects`, `/api/runs`. Data: `clients`,
`projects`, and the folder `<data>/<client>/<project>/`.

## 7. Datasets

### 7.1 Browse and readiness
- Browse a project's dataset folders with status, image counts and the train/test split; search, sort and filter by status
  or date.
- "Ready" means `train/good` has images; a folder with good and bad images needs a split first.
- Preview images; review anomalies next to their ground-truth masks.

### 7.2 Upload
- Upload a zip, loose images or a whole folder; sent in the background, three files at a time, with progress.
- An upload needs 6 GiB of free disk after the file; below that it is refused.

### 7.3 Dataset operations (no terminal needed)

| Operation | Result |
|---|---|
| Split | A good/bad folder becomes a train/test layout at a chosen percentage and seed |
| Clone | A copy under a new name, the starting point for experiments |
| Convert | A colour-converted copy (HSV, HS, Lab-a, hue) |
| Merge | Several ready datasets combined into one |
| Rename | The dataset is renamed and the records of its checkpoints and runs follow |
| Multi-category | One model per dataset with metrics per category (created from a terminal command) |
| Delete | Datasets, checkpoints, runs and results: administrators only, always confirmed |

### 7.4 Editing a dataset's images
- Select one or several images (click, shift-click for a range, "select this page", "select all matching").
- **Move** them to another group of the same dataset: `train/good`, `test/good` or `test/bad`; inside a multi-category
  dataset the move stays inside the category. Name clashes are skipped with the reason shown.
- **Delete** them: they go, with their ground-truth mask if they have one, to the dataset's deleted box.
- The deleted box lists what waits there; **restore** puts images back where they were, **wipe** removes them from the
  server for good (administrators only).
- Every move, deletion, restore and wipe is recorded (who, when, from where to where, what happened to the mask) and is
  shown in the dataset's **History**.
- Safeguards: `train/good` can never be emptied; edits are refused while a run or an evaluation uses the dataset and in
  archived projects; masks are matched strictly (never look-alike names); symbolic links are refused.

**Interfaces.** UI: Datasets, DatasetUpload, image dialogs, Deleted box, History. API: `/api/datasets…`,
`/api/datasets/upload/*`, `/api/projects/{id}/datasets/{name}/images/move|delete|history`, `…/trash`. Data: files under
`<project>/datasets/<name>/`, hidden `.trash/`, tables `dataset_trash`, `dataset_image_events`.

**Limits.** Checkpoints already trained on an edited dataset keep their results but no longer match its content.
Post-processing refuses converted datasets. Disk space is the practical limit on uploads.

## 8. Training

**Functionalities**
- Choose a ready dataset, a backbone (DINOv2 or DINOv3) and size, input mode, iterations, batch size, image size and
  crop size; defaults are provided.
- **Memory guard:** before submission the form states whether the run fits in GPU memory, from a measured table per
  backbone, crop size and batch size, and proposes the largest batch that fits; a run that cannot fit is refused.
- "Train" puts a job in the queue; progress and log refresh every 3 seconds.
- Stop a run, or delete its experiment afterwards.

**Interfaces.** UI: Train, GPU summary, ready datasets. API: `POST /api/train`, `GET /api/job`, `/api/memory`. Data:
`training_jobs`, `experiments/`, `checkpoints/`.

**Limits.** One GPU job at a time. DINOv3 small and large are offered but fail (their weights are missing); DINOv3 base
loads but has never been trained. Input mode "auto" means RGB.

## 9. Queue and shared GPU

**Functionalities**
- See the running job and the waiting jobs across the projects you can access.
- Reorder waiting jobs by drag and drop; inspect a job's full configuration.
- Freeze a single job or the whole queue; a running job is never interrupted by this.
- **GPU readiness:** a job starts only when the GPU has enough free memory.
- **GPU panel:** memory, utilisation and every process using the GPU. A platform job shows as "Training / Evaluating
  `<dataset>`"; a process outside the platform shows the service or container it belongs to, its command and how long it
  has run. Small outside processes do not block a launch.

**Interfaces.** UI: Queue, GPU summary. API: `/api/queue/*`, `/api/gpu`. Mechanism: the runner claims a job with
`SELECT … FOR UPDATE SKIP LOCKED`; a poller checks readiness every 8 seconds.

**Limits.** Only trainings are queued: an evaluation or a visualisation answers "busy" (HTTP 409) instead of waiting. The
GPU is shared with processes outside the platform.

## 10. Sessions, tags and logs

**Functionalities**
- Sessions tab: every experiment folder with status (Finished, Incomplete, Unfinished), dataset and checkpoint; search and
  paging.
- Open a session for its configuration, progress and log; add tags.
- Logs: the last 256 KiB, refreshed every 3 seconds while running; copy or download the whole file.

**Interfaces.** UI: Sessions, Log dialog. API: `/api/sessions`, `/api/session/tags`, `/api/logs/*`. Data: `session_tags`,
`experiments/<name>_vN/train.log`.

**Limits.** Sessions are read from folders on disk; there is no comparison view across sessions.

## 11. Models and results

### 11.1 Checkpoints
- List every `.pth` of the project with its dataset, saved results and date; search and filter.
- Open one for its training dataset, backbone, all settings, final loss, timing and experiment.
- Download the file; rename (records follow); delete with its results.
- **Archive** hides old checkpoints without deleting them.

Interfaces: UI Checkpoints, CheckpointView; API `/api/checkpoints`, `/api/checkpoint`, `/download`; data
`checkpoint_archives`, `checkpoints/<name>.pth` + `.json`. Limit: no model registry or versioning beyond the `_vN` suffix.

### 11.2 Evaluation
- Pick a checkpoint and a ready dataset; the GPU readiness check runs first.
- A run scores every test image, then computes image and pixel metrics:

| Metric | Meaning |
|---|---|
| Image AUROC | ranks defective images above good ones, independent of threshold |
| Image AP | precision–recall on the defective class |
| Image F1 | F1 at the best threshold on the test set |
| Pixel AUROC, AP, F1 | the same ideas per pixel, against the masks |
| Pixel AUPRO | whether every defect region is found (false-positive rate up to 0.3) |
| Best-F1 threshold | reported, not applied |

- Results stay listed under the checkpoint with the settings used.
- Optional post-processing: **YOLO zones** (keep anomalies only inside detected inspection zones) and **green mask**
  (ignore anomalies on plain green areas).

Limits: not queued (409 when busy); YOLO model files are copied in by hand.

### 11.3 Visualisation
- Run a visualisation from a checkpoint: heatmap or red bounding boxes.
- Threshold: best-F1 automatically, or your own, global or per category.
- **Gallery:** the original next to the result for every image, with real class, decision and outcome (correct, false
  alarm, missed); filter by real class, model result, outcome and category.
- **Confusion matrix:** TN, FP, FN and TP, each with its count, its percentage of the real class and a description, per
  category as well as overall. For older runs it is rebuilt from the saved records when every test image was drawn.
- **Scores:** a table of every image ranked from the highest score to the lowest, with its name, score, real class
  (ground truth) and the model's decision; the order can be inverted, and filters by real class, category and name keep the
  overall rank visible, so one can check, for instance, whether an image that is really defective is ranked high among the
  good ones.

Interfaces: UI VisualizePanel, VisualizationPage, VisualizationScores; API `POST /api/visualize`,
`/api/visualization(-image)`; worker `dinomaly_core/visualization.py`; files `evaluations/<checkpoint>/visualization_vN/`.
Limits: shares the single GPU slot; no post-processing.

### 11.4 Live updates and other functions
- **Live updates:** pages refresh by themselves (Server-Sent Events, one stream per browser shared across tabs, polling as
  fallback).
- **Health checks:** `/api/health/live` and `/ready`; Docker uses `ready`.
- **Terminal-only tasks:** first administrator and password reset, multi-category dataset creation, database migrations,
  re-measuring the GPU memory table.

## 12. Machine-learning pipeline (summary)

1. **Data.** MVTec layout; training uses only good images.
2. **Preprocessing.** Resize 448, crop 392, ImageNet normalisation.
3. **Model.** A frozen DINOv2-with-registers encoder (8 layers tapped); a noisy MLP bottleneck (dropout 0.4); a decoder of
   8 linear-attention blocks. Only the bottleneck and the decoder are trained.
4. **Idea.** The decoder learns to rebuild the features of good parts only; where it fails to rebuild them, something is
   unusual.
5. **Scoring.** Anomaly map = 1 − cosine similarity, 256 px, Gaussian blur σ 4; image score = mean of the top 1 % of pixels;
   optional post-processing; thresholds and metrics (see Evaluation).
6. **Backbones.** DINOv2 base and small in use; DINOv2 large selectable; DINOv3 base loads; DINOv3 small/large do not work.
7. **Execution.** Training and evaluation run as separate worker processes in the runner container, so restarting the web
   backend does not stop them. The official Dinomaly code (`dinomaly_core/`) is kept as published and is not modified.

## 13. Architecture and operations (summary)

| Topic | Status |
|---|---|
| Containers | four: proxy (nginx, TLS, static UI), backend (FastAPI), runner (jobs, GPU), postgres 16 |
| Frontend | React 19 + TypeScript, built with Vite; same-origin cookies |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic; 16 routers, 96 endpoints; one process |
| Database | 14 application tables, 13 migrations; images, checkpoints and results are files, not rows |
| Storage | `/data/dinomaly/<client>/<project>/` (datasets, checkpoints, experiments); weights and configuration read-only |
| Security | HttpOnly sessions, scrypt passwords, Origin check, hardened containers, secrets in files; one published port |
| Tests | 353 backend tests |
| Deployment | `v5` is the current working version |

## 14. Database schema, by section

PostgreSQL holds 14 application tables (plus `alembic_version`, which records the migration the schema is at). It holds
what must be queried or remembered: accounts, the organisation of work, the job queue and history, and the history of
dataset edits. Images, checkpoints, logs and result galleries are files; the rows only keep their names or paths.

Tables are linked in two ways:
- **Foreign keys**, enforced by the database: a column holds the id of a row of another table.
- **Names**, a plain value that points to a file or folder (a checkpoint name, a dataset name). The database does not
  enforce these, so a rename updates the records that follow.

```
users ─┬─< login_sessions
       ├─< access_denials >─ clients, projects
       └─ (who created / did it, on many tables)

clients ─< projects ─┬─< training_jobs ◄── queue_state (the running job)
                     ├─< evaluation_jobs
                     ├─< session_tags
                     ├─< checkpoint_archives
                     ├─< dataset_trash
                     └─< dataset_image_events
Alone: login_failures, app_settings
```

Everything of the work side hangs from `projects`, which is the ownership boundary: a row belongs to one project, and a
project belongs to one client.

### 14.1 User management and access

| Table | Role | Primary attributes |
|---|---|---|
| `users` | the accounts | `id`, `email`, `name`, `password_hash`, `is_admin`, `is_active`, `must_change_password`, `last_login_at` |
| `login_sessions` | one row per signed-in browser | `user_id`, `token_hash`, `expires_at`, `last_seen_at`, `ip`, `user_agent` |
| `login_failures` | failed sign-ins, to limit guessing | `key` (address and e-mail), `at` |
| `access_denials` | what an account must not see | `user_id`, `client_id`, `project_id` (empty = the whole client) |
| `app_settings` | administrator switches | `key`, `value` |

**Links.** A session belongs to one user and disappears with the account. An access denial links one user to a client or
to one of its projects; the default is that everyone sees everything, so a row only ever hides something.
`login_failures` and `app_settings` are not linked to any table.

### 14.2 Clients and projects

| Table | Role | Primary attributes |
|---|---|---|
| `clients` | the customers; the first level of organisation | `id`, `name`, `slug` (its folder), `status` (active or archived), `created_by` |
| `projects` | the second level and the ownership boundary of all work | `id`, `client_id`, `name`, `slug` (its folder), `status` (active or archived), `created_by` |

**Links.** A project belongs to one client. A client cannot be deleted while it has projects. Every table of the sections
below carries a `project_id`, so a project's jobs, tags and history always belong to it. Archiving sets `status` and
makes the project read-only.

### 14.3 Datasets

The images of a dataset are files. Only the editing of their content is in the database.

| Table | Role | Primary attributes |
|---|---|---|
| `dataset_trash` | the deleted box: one row per image waiting there | `id`, `project_id`, `dataset`, `image_name`, `from_group`, `state` (in the box, restored or wiped), `trashed_by`, `trashed_at` |
| `dataset_image_events` | the history of image edits | `project_id`, `dataset`, `image_name`, `action` (moved, deleted, restored, purged), `from_group`, `to_group`, `user_id`, `created_at` |

**Links.** Both tables belong to a project and name the dataset by its folder name (a rename rewrites it). A deleted-box
entry and its events share the entry's id (`trash_id`), so the history can say which entry a restore or a wipe concerned.
Deleting a project removes its box records and history.

### 14.4 Training and queue

| Table | Role | Primary attributes |
|---|---|---|
| `training_jobs` | every training, from queued to finished or failed | `id`, `project_id`, `status`, `position` (order in the queue), `config` (all settings, as JSON), `created_by`, `started_at`, `finished_at`, `checkpoint_name`, `error` |
| `queue_state` | one row that locks the queue | `frozen`, `current_job_id` |

**Links.** A job belongs to one project. `queue_state` points to the job that is running, and holds the lock taken by
every queue change, so two changes never run at once. The runner reads the same table: it claims the next waiting job and
records its own id and a heartbeat on the row (`runner_id`, `heartbeat_at`, `exit_code`). The job names its files (experiment
folder, log, checkpoint) as paths.

### 14.5 Sessions and tags

| Table | Role | Primary attributes |
|---|---|---|
| `session_tags` | the tags added to a training session | `project_id`, `experiment_name`, `tags` |

**Links.** A session itself is a folder on disk; this table only adds the tags, keyed by the project and the folder name.

### 14.6 Checkpoints

| Table | Role | Primary attributes |
|---|---|---|
| `checkpoint_archives` | marks a checkpoint as archived | `project_id`, `name` (the `.pth` file), `archived_at`, `archived_by` |

**Links.** The checkpoint is a file; no row means it is active. A trained checkpoint is tied to its training only by name
(`training_jobs.checkpoint_name`).

### 14.7 Evaluation and visualisation

| Table | Role | Primary attributes |
|---|---|---|
| `evaluation_jobs` | every evaluation and every visualisation run | `id`, `project_id`, `kind` (evaluation or visualization), `status`, `checkpoint_name`, `dataset_path`, `output_dir`, `metrics` (results, as JSON), `started_at`, `finished_at` |

**Links.** A job belongs to one project and names the checkpoint and the dataset it ran on. It keeps a copy of the metrics
as JSON, next to the metrics files in its output folder. The gallery pictures of a visualisation stay files.

### 14.8 What happens when something is deleted

| Rule | Effect | Where it applies |
|---|---|---|
| Cannot delete while in use | the delete is refused | a client with projects; a project with jobs or tags (the project delete removes those first, in one step) |
| Deleted together | the child rows go with the parent | a user's sessions and denials; a project's archive flags, deleted box and image history |
| Kept without the name | the row stays, the "who" is emptied | `created_by`, `user_id` and similar when an account is deleted |
