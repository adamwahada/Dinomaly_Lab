# Dinomaly anomaly training platform

Dinomaly anomaly detection: a web platform (React + FastAPI + PostgreSQL)
to prepare datasets, queue and monitor training on the GPU, browse sessions
and checkpoints, and run evaluations; plus terminal commands that use the
same training code. Work is organised by **client → project**: every
dataset, checkpoint, experiment, training run and evaluation belongs to one
project. YOLO training is not part of the platform (it only uses finished YOLO models for inspection zones).

## Layout

```text
config/          platform.example.yaml (all settings); platform.yaml is server-local
backend/         FastAPI app (api/, schemas/, services/, repositories/, db/, storage.py),
                 Alembic migrations, and admin commands (backend/cli/)
tests/           backend tests (pytest, throwaway PostgreSQL; see tests/README.md)
frontend/        React app (Vite, TypeScript)
training/        cli/ terminal commands, workers/ queued job processes,
                 execution/ shared run setup (calls dinomaly_core.runner)
dataset_ops/     dataset layout, masks, splitting, previews, colour conversions
dinomaly_core/   model, data, and training implementation (runner.train_model)
deploy/          Dockerfiles, Compose stack, HTTPS proxy, runbook (deploy/README.md)
```

Production runs from this repository with Docker Compose (project `dinomaly`,
`https://<server>:8091`). Data folders, TLS certificates, and server-local
settings stay outside the code (see deploy/README.md).

## Python environment contract

| Runtime | Python | PyTorch | torchvision | CUDA build |
| --- | --- | --- | --- | --- |
| Terminal / development (`pyenv`) | 3.12.3 | 2.9.0+cu128 | 0.24.0+cu128 | 12.8 |
| Backend container (`deploy/Dockerfile.backend`) | 3.12.3 | 2.9.0+cu128 | 0.24.0+cu128 | 12.8 |

[`.python-version`](.python-version) pins the interpreter; the backend
Dockerfile checks the same version. The single
[`requirements.txt`](requirements.txt) pins every package, including the
FastAPI/PostgreSQL and test tooling. Update it deliberately.

```bash
pyenv install --skip-existing 3.12.3
pyenv virtualenv 3.12.3 dinomaly2-lab-env
pyenv activate dinomaly2-lab-env
python -m pip install --no-cache-dir -r requirements.txt
```

The host needs an NVIDIA driver compatible with CUDA 12.8 and the NVIDIA
Container Toolkit for Docker. The frontend uses Node.js 24 LTS; versions are
pinned in `frontend/package-lock.json`.

`requirements.txt` also installs `ultralytics` (and the full `opencv-python` it requires) for YOLO inspection zones (`dataset_ops/yolo_zones.py`, `backend/app/services/yolo_models.py`).

## Configuration

All application settings are in one YAML file: copy
[`config/platform.example.yaml`](config/platform.example.yaml) to
`config/platform.yaml`, or point `DINOMALY_CONFIG` at another file. It holds
data folders, server/TLS/proxy settings, sign-in policy, training defaults and
allowed options, GPU thresholds, and the PostgreSQL connection. The database
password is read from the file named by `database.password_file`; no secrets
go in the YAML. Restart the service after editing it.

## Running locally

```bash
alembic -c backend/alembic.ini upgrade head          # create/upgrade the schema
python -m backend.cli.manage_users add you@example.com --admin  # first account (asks for a temporary password)
python -m backend.app                                 # API

cd frontend && npm ci
DINOMALY_DEV_API=https://127.0.0.1:8091 npm run dev   # React with /api proxied
```

For production use the Compose stack: see [deploy/README.md](deploy/README.md).

## Terminal commands

Settings and folders come from the same YAML; runs use the same format and the
same `training/execution` code as runs queued in the browser. The project is
taken from the path you give: a dataset under
`<data_root>/<client>/<project>/datasets/` trains into that project's
experiments and checkpoints, and a checkpoint is evaluated on a dataset of its
own project.

```bash
python -m training.cli.train            # prompts, with the YAML training defaults
python -m training.cli.evaluate         # writes checkpoints/evaluations/<checkpoint>/
python -m training.cli.visualize
python -m training.cli.train_lc3 DATASET
python -m training.cli.prepare_dataset [SOURCE] [DESTINATION]
python -m dataset_ops.conversion.hs     # also .hsv, .hue and .lab_a
python -m dataset_ops.categories FOLDER [CATEGORY ...]   # a folder of ready datasets -> one multi-class dataset
```

Terminal training is not added to the browser queue, so check the GPU is free
first.

## Clients, projects and data folders

The Clients page creates clients and their projects (name, optional
description; new records are Active, and can be archived later). A project's
files live in its own folder under `paths.data_root`:

```text
<data_root>/
├── Globex/                     # client folder (made from the name when created, never renamed)
│   └── demo_project/               # project folder
│       ├── datasets/
│       ├── checkpoints/        # <name>.pth, <name>.json, evaluations/<checkpoint>/evaluation_vN/
│       ├── experiments/        # <dataset>_vN/ training sessions
│       └── yolo_models/        # YOLO zone detectors (*.pt) for post-processing in evaluations
└── .platform/                  # paths.state: image preview cache
```

Every dataset, checkpoint, session, training and evaluation API call names its
project (`project_id`); the backend only resolves paths inside that project,
so a run cannot use another project's dataset or checkpoint, and the
checkpoint of a run is published into the run's project. Archived clients and
projects stay readable but take no new datasets, runs or evaluations.

### Who can see what, and who can delete

Every account sees every client and project by default. An administrator can take
a whole client or single projects away from an account (Users page, lock icon on the
account's row; a ticked box means allowed). Such an account no longer sees those
projects in any list, the queue or the GPU report, and any request that names one
(a link, an API call, an upload) is refused with 403 by the server
(`backend/app/services/access_service.py`, enforced where each request resolves its
project). Administrators cannot be restricted. A restricted account also cannot
reorder or freeze the whole queue, which would affect projects it cannot see.

Only administrators delete (`backend/app/services/asset_service.py`, routes in
`backend/app/api/routes/assets.py`): datasets, checkpoints (weights, details file and
saved evaluation results), sessions, run and evaluation records, and whole projects.
Nothing in use is deleted: a dataset, checkpoint or session used by a waiting or running
run or evaluation, or a project with such a run, is refused with 409 until it is stopped
or cancelled. Deleting a project removes its folder and all its records permanently and
needs its exact name as `?confirm=`; the folder is renamed aside first, so the files and
the records go together or not at all. A client is deleted only when it has no projects.
Files are not recoverable except from backups.

## Uploading datasets

The Datasets page's **Upload dataset** button opens one drop zone: drop (or browse for) a zip, loose
images, or a whole folder. Problems show as short toasts. Nothing is trusted: every file is checked on the server as it arrives
(`backend/app/services/upload_service.py`) and stored exactly as sent, with its folders, under
`<project>/datasets/<name>`; the dataset only appears when every file passed.

- Accepted: images (JPEG, PNG, BMP, TIFF, WebP) that really decode as their extension, and
  bounding-box `.json` files that parse. Everything else is refused, as are paths with `..`,
  absolute or hidden names, links, encrypted or nested zips, compression bombs, and anything
  over the limits (20,000 files, 4 GB in total, 40 MB per image, 60 megapixels per image, and
  6 GB of disk space must remain). `__MACOSX`, `.DS_Store` and `Thumbs.db` are dropped.
- An existing dataset name is never overwritten; archived projects take no uploads.
- The list shows each dataset's total images and train/test split (the train images are all good, so
  only their count is shown; test shows good and anomaly), and a filter icon
  opens a status filter. Each dataset is **Ready** (`train/good` has images), **Needs split** (separate
  good and bad folders) or **Not arranged**, with a filter by state. The list also shows when each dataset
  was last completed (an upload, a split, a clone or a conversion sets it), can be filtered by status, by type
  (RGB, HSV, HS or Lab A: what the images' colours are, from a clone's record or from the
  `<mode>_conversion_summary.json` that the terminal conversion commands leave in a dataset) and by date (From/To)
  and, with the sort icon, shows the latest first. "Clear filters" is always at the right end of a filter bar.
- A dataset that **needs a split** has a **Split** button in its row of the project's dataset list, next to the delete icon
  (folders inside a dataset, such as its `test` folder, never have one). It opens a
  dialog for the share of good images used for training (the rest go to test/good, every anomaly image
  goes to test/bad) and the new dataset's name; the original is kept. Administrators can also tick
  **Replace the original dataset**: the split is made beside it first, then swapped in under the original's
  name and the original is deleted, so only the split version remains (refused while a run or evaluation
  uses it, and nothing changes if the split fails). The same is available to scripts as `POST /api/split`
  (`source` is the dataset folder, absolute or relative to the project's datasets folder, `replace_original`
  asks for the replacement).

### Cloning a dataset and converting its colours

Every dataset in the project's list has a **Clone** icon (next to the delete icon). It makes an independent copy,
masks and all, named `<dataset>_v1` by default (`_v2`, … the first free number) or any free name you type, to
experiment on without touching the original. A clone remembers where it came from (a hidden
`.dinomaly-clone.json` in its folder, which an upload cannot create) and the list shows "Clone of <dataset>".

Only a clone has the **Convert colours** icon, and only once: it replaces the clone's images by their **HSV**,
**HS** (hue and saturation, brightness fixed), **Hue** (hue only, at full saturation and brightness: RGB → HSV, S and V set to 255,
back to RGB, saved as a normal colour picture) or **Lab A** version, using the same transforms as the terminal
commands in `dataset_ops/conversion/` (`python -m dataset_ops.conversion.hsv`, …). Masks and other files stay as
they are, the original is never changed, and to try another mode you clone the original again. Train on a converted
clone with input mode RGB: the converted channels are already in its files. Both operations build the result beside
the dataset first (hidden `.cloning-*` / `.converting-*` folders) and put it in place only when complete; a conversion
is refused while a run or evaluation uses the clone, and only one operation runs on a dataset at a time. Any account
that may use the project can clone and convert (`POST /api/datasets/clone` with `source` and `name`,
`POST /api/datasets/convert` with `name` and `mode`); only administrators delete.

### Checkpoints: download, archive and find by dataset

Every checkpoint row has a **Download** icon (the exact `.pth` file, streamed: `GET /api/checkpoints/download`; the
detail view has the same link) and an **Archive** icon. Archiving puts a checkpoint away without touching any file: it
leaves the default list (Status filter: Active, Archived or All) and is marked "Archived"; **Restore** brings it back
(`POST /api/checkpoints/archive` and `/unarchive`, stored in the `checkpoint_archives` table, migration 0010). Any
account that may use the project can download and archive; only administrators delete (which also forgets the mark).
The filters add a **Dataset** select (the dataset a checkpoint was trained on, with counts); `?dataset=<name>` opens
the page already filtered.

On the Datasets page each dataset has a **Trained checkpoints** icon: it opens the checkpoints trained on that dataset
(matched on the dataset's folder name, archived ones marked), each downloadable from the dialog, with a link that opens
the Checkpoints page filtered on it.

The Train page's **Ready datasets** card keeps the height of the New training card beside it: its title and a
search box stay in place (the search filters by name as you type) and only the list of datasets scrolls.

Icon buttons everywhere show a small grey tooltip (a title and one line saying what the button does) on hover or
keyboard focus: give an element `data-tip` and, optionally, `data-tip-hint`, or use `IconButton`'s `tip` and `hint`
(`frontend/src/components/Tooltip.tsx`).

## Live updates: shared resources, independent sessions

Everybody sees changes to shared resources without reloading, while what each person has on screen stays their
own (selection, search, filters, sorting, page, open dialog, picture being viewed, unsent forms).

- `backend/app/services/change_feed.py`: a watcher compares a small snapshot of the database (clients, projects,
  runs, evaluations, archive marks, session tags, accounts, access) and of every project's datasets, checkpoints and
  session folders, every 2 seconds and at once after any successful API change (`PokeAfterChanges` in `main.py`).
  So changes made from the terminal (a run saving a checkpoint, a dataset copied in) are seen too. Differences become
  events: `dataset.created|updated|deleted`, `checkpoint.created|ready|updated|deleted` (ready = the file has not
  changed for 5 s; the checkpoint list marks such files "Saving…" with no download until then),
  `session.*`, `training.created|updated|completed|failed|deleted`, `evaluation.*`, `client.*`, `project.*`,
  `user.*` (administrators only) and `access.updated`.
- `GET /api/events` (`routes/events.py`) is a server-sent event stream. Each event names a resource and its
  project/client and goes only to accounts allowed to see it; an access change applies before the next event, and the
  stream re-checks the session (without extending it) every 20 s and ends when the account is signed out or closed.
  A reconnecting browser gets what it missed (Last-Event-ID), or `resync` when that is no longer known.
- `frontend/src/app/live.tsx`: one stream per browser, shared by its tabs (Web Locks + BroadcastChannel: browsers
  keep few connections per site open). Pages reload only their own lists through the normal API (`useLive`), ignore
  answers older than the newest request (`useLatest`), reload everything once after a lost connection, and every
  30 s while the stream is down. The proxy streams `/api/events` without buffering (`deploy/proxy/nginx.conf`).

## Evaluating with post-processing

An evaluation can gate the anomaly map after the model has run, exactly as the original full-card
scripts (`infer_yolo_gated_with_closing.py`, and `infer_yolo_gated.py` which is the same without the closing; both since removed from the repository) did,
instead of scoring the whole map. In the Evaluation panel of a checkpoint, under the dataset:

- **Keep anomalies only inside the zones**: a list of the project's YOLO models appears (`yolo_models/*.pt` of the project;
  none is pre-selected), with the confidence (default 0.40) and the classes to keep (default: every class but the
  DataMatrix code, as in the script). The **whole card** goes to the YOLO model (640 px); per kept class only the box
  with the highest confidence counts. The checkpoint runs on the whole image as it is, and the map (blurred, at the model's
  resolution) is set to 0 outside those boxes; the boxes of the ignored classes are zeroed too. When YOLO finds no kept
  zone on an image its whole map is kept (counted as "no zone found" in the result).
- **Ignore anomalies on the green board**: zero the map on the green solder mask (HSV 35-100, saturation and value >= 25,
  opened 3 px) of the original image, after a morphological closing of that mask with a **radius** (0 to 15; 0 = no
  closing) repeated **iterations** times (1 to 5; defaults 3 and 2 as in the script).

The image score is the mean of the top 1% of the pixels that are left (`dataset_ops/postprocess.py`, `dataset_ops/yolo_zones.py`);
without options the evaluation is exactly the standard one. It works on plain RGB datasets only (not on converted ones).
Each saved evaluation keeps what it ran with: `metrics.json` has the YOLO model, confidence, kept/ignored classes, closing
radius and iterations (`postprocess`) and how many images had a zone / no zone / green zeroed (`postprocess_summary`),
`gated_scores.csv` has per image how its map was gated, its green share and the YOLO boxes found, and the Metrics list
shows all of it. `POST /api/evaluate` takes `postprocess: {zones: {model, confidence, classes}, green, closing_radius,
closing_iterations}` (the model is a file name of the project's `yolo_models`; a path or classes unknown to the model are
refused), `GET /api/yolo-models?project_id=` lists the models with their classes (read once by loading the model, then
cached in a hidden `.<model>.classes.json` beside it).

Checked against the scripts: on 60 test images of a sample dataset of cards (yolo12s zone model, confidence
0.40, closing 3 x 2) the platform's gated scores equal the scripts' own functions' to 1.2e-7, and the gate mode of every
image is the same. The YOLO model adds about 128 MiB to an evaluation (ViT-base 560: 7,954 -> 8,082 MiB), which the
readiness check includes. Copy new YOLO models into the project's `yolo_models` folder.

Image AP, Image F1 and the best F1 threshold are computed over all possible thresholds, using the test labels
(optimistic); pixel AUROC is inflated by the black background, so read Pixel AP and AUPRO. For a post-processed run the
AUPRO is computed on a fixed 0 to 0.3 false-positive axis (`dataset_ops/postprocess.aupro_to_fpr`): the standard AUPRO
stretches whatever range the map reaches to 0..1, and a gated map (95% of its pixels exactly 0) only reaches about 5%,
which made it look worse (0.82 instead of 0.97). The two AUPRO values agree within about 0.02.

An earlier version gated by the non-black rectangles of an already zone-cut dataset (no longer offered: the zones now
come from YOLO on the full image). Its gain came from the score rule, not from removing heat outside the zones: when the
zones cover only a few percent of the image, "the top 1%" of the scoring pixels is far fewer pixels than on the full
image, and averaging the same small number of top pixels of the *ungated* map gives the same score. Ignoring the green
mask did not help when many labelled defect pixels lie on green.

## Training memory: estimate, refusal, and the Train form

A training step's GPU memory grows with the batch size, so it is estimated from the backbone, the crop size and the batch
size. `backend/app/services/training_memory.py` holds the **measured** peak memory of the platform's own training step
(its model, loss and optimizer) on this server's V100-16GB for 4 backbones × crop sizes 224 to 644 × batch sizes 1 up to
what fits, one fresh process per setting as a real run is (a real run of ViT-base at 560 px, batch 8 used 11,786 MiB; the
table says 11,786). Between measured points the estimate is interpolated (linear in the batch size and in the number of
image patches); beyond them it continues with a steeper slope. A margin goes on top, larger the less the setting is
known: 4% + 200 MiB when measured exactly, 12% between measured points, 20% beyond them. Settings that were not measured
were checked afterwards in fresh processes (10 settings: the estimate was above the real peak by 2% to 30%, never below,
and the one that ran out of memory is judged not to fit), so a run is refused sooner than it would fail, not later.

The Train form shows the estimate for its settings, with the largest batch size that fits at that crop size
(`GET /api/training/estimate`). A run that cannot fit the GPU, even when it is otherwise idle (the GPU's memory minus what
small permanent processes hold), is refused when it is submitted (`DOES_NOT_FIT`, HTTP 400) with what would fit, instead of
starting and ending in "CUDA out of memory"; the Start button is disabled with the same message. If the GPU cannot be
queried, nothing is refused. A run that fits but has to wait for the GPU still waits in the queue as before.

Re-measure after changing the GPU, the model or the training step: `python -m backend.cli.measure_training_memory measure
grid.jsonl` (about an hour; it waits for the platform to be completely idle, and stops within a second if a training or
evaluation appears), then `python -m backend.cli.measure_training_memory table grid.jsonl` prints the `TRAINING_PEAK_MIB`
literal. Measure one setting with `--backbone … --crop … --batch …` to check the table. The tool holds the input batch
through the backward pass like a real run does: not doing so lowered the peak of the reference setting by 944 MiB.

Logs of runs and evaluations (View log on the overview cards) can be **copied** (the whole log, also when only its end is
shown) or downloaded; a running job's log follows itself, so there is no refresh button.

## Dataset layout

```text
dataset-name/
├── train/good/
├── test/good/
├── test/bad/
└── ground_truth/bad/   # optional masks for evaluation
```

The Datasets page browses the configured datasets folder and can split a
folder of good and bad images into this layout. Existing masks or a
bounding-box JSON next to the images are used for `ground_truth/bad`.

## Known limits

One backend replica (queue advancement assumes one API process; the runner service
runs the jobs), local accounts, no per-user GPU quotas, and a DINOv3 weight-file
name mismatch in `dinomaly_core/models/vit_encoder.py` (the small model loads the
base weights file) to resolve. The vendored DINOv2/DINOv3 code keeps its own licences
(see Third-party code).

## Multi-class datasets

As in the official Dinomaly2 repository, a multi-class dataset is a folder of category folders, each a ready dataset:

```
<dataset>/<category>/train/good   <category>/test/good   <category>/test/bad   [<category>/ground_truth/bad]
```

One model is trained on all the categories' training images together; an evaluation scores each category on its
own test images and reports each category's metrics and their mean (the top-level numbers; per-category files are in
`categories/<name>/` and `metrics_by_category.csv`). A folder of datasets is not automatically one dataset (the
datasets folder itself, or a folder grouping datasets, would otherwise be pooled), so the folder carries a hidden
marker `.dinomaly-categories.json` that `python -m dataset_ops.categories` writes. Cloning and colour conversion keep it.

## Renaming and merging datasets

**Rename** (administrators): the pencil icon on a dataset row (Datasets page) or a checkpoint row (Checkpoints page),
or `POST /api/projects/<id>/datasets/<name>/rename` and `.../checkpoints/<name>/rename` with `{"new_name": ...}`.
Every record that names the asset follows (`backend/app/services/rename_service.py`): the run and evaluation rows in the
database, the training sessions' `config.json`, the checkpoint details files, the saved evaluations. A checkpoint
that only records its dataset inside the `.pth` gets a details file with the new path (the weights are never
rewritten). Renaming a dataset also renames the sessions named after it (`<dataset>_vN`) when the new name is free;
renaming a checkpoint also renames its details file and its `evaluations/<name>/` folder. Logs are history and stay as
written. It is refused while a run or evaluation uses the asset, and everything is put back if a step fails.

**Merge** (any member): tick two or more datasets on the Datasets page and use Merge, or
`POST /api/datasets/merge` with `{"project_id", "sources": [...], "name", "dry_run"}`. The biggest group of datasets with
the same structure (plain or multi-class with the same categories, the same colour conversion, masks for all
anomalies or for none) is merged into a new dataset; the rest are left out and the reason is returned
(`dataset_ops/merge.py`). A file name used twice is kept as `<dataset>__<name>` with its mask; `merge_audit.json` in
the new dataset records the sources. The sources are only read.

## Visualizations

On a checkpoint's detail view (Checkpoints page), **Visualization** draws the test images of a ready dataset in
one of two modes: the **heatmap** of the anomaly map over the whole photo, or a **red bounding box** around the
reddest zone that is big enough, on the images the model classifies as anomalous. The threshold is the best-F1 one
over the test images unless you give one (a multi-class dataset has one per class, each class's own best unless you
give it), an image at or above it is anomalous, and "number of images" draws a seeded sample. Nothing is written on the
pictures. The results page shows the confusion matrix (good→good, good→anomaly, anomaly→good, anomaly→anomaly) over all
test images, per class for a multi-class dataset, and each cell lists its images; the outcome filter separates missed
anomalies from false alarms.

The **post-processing** options of an evaluation (keep the map only inside the zones a YOLO model finds, and/or ignore
the green board) can be chosen here too. The map is then gated exactly as in the evaluation (`gate_map` and
`score_from_map`) before anything else: the image score, the threshold (best F1 over the *gated* scores, so with the same
options and dataset it equals the evaluation's `Optimal_Threshold_F1`), the classification and what is drawn (heat and boxes
appear only where the map was kept). Without them nothing changes. The results page lists what was applied and how many
images had a zone found or green removed; for plain RGB datasets only.

It is a job of kind `visualization` in `evaluation_jobs` (migration 0012): it takes the evaluation's place on the GPU
(one at a time, the same memory check), runs in the runner service like an evaluation, and can be stopped. The result
is `checkpoints/evaluations/<checkpoint>/visualization_vN/` (`panels/*.jpg` original | result, `records.json`,
`visualization.json`) and opens on its own page (`/projects/<id>/checkpoints/<checkpoint>/visualizations/<run>`):
every image with its folder in the dataset (`test/good`, `test/bad`, and its category), its real class, the model's
result, correct or missed anomaly / false alarm, the score, filters and a viewer. Code: `dinomaly_core/visualization.py`
(the map is placed on the photo through the same resize and centre crop the model saw, so heat and boxes line up),
`backend/app/services/visualization_service.py`. The terminal command `training.cli.visualize` is unchanged.
