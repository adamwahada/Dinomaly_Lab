# 01 — Project Overview

What the platform is for, who uses it, what it can do today, and what is incomplete or broken.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status labels follow [status labels](README.md#status-labels). Evidence IDs (PRD-, ML-, USR-, …) refer to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md).

---

## 1. What the platform is

The Dinomaly platform is an internal web application to **train and evaluate unsupervised anomaly-detection models on
images of industrial parts and products**. It wraps the Dinomaly method, a frozen DINOv2 vision transformer with a learned decoder, in a
multi-user web workflow. Users can:

- prepare image datasets;
- queue GPU trainings;
- inspect checkpoints;
- measure how well a model separates good boards from defective ones;
- browse heatmap and red-box visualisations of where the model sees anomalies.

Work is organised **client → project**. Every dataset, checkpoint, training session, evaluation and visualisation
belongs to exactly one project, and projects belong to clients. Clients and projects are created in the web UI; each
project is a folder tree on the server ([06](06_DATABASE_AND_STORAGE.md)).

## 2. The problem it solves

Dinomaly is trained only on **good** images and flags anything that differs from them. That fits visual inspection, where
defects are rare and varied. Before the platform, this work was done with terminal scripts on one machine. The platform
adds:

- a shared, access-controlled place for datasets and models, organised per client and project;
- a single GPU queue, so trainings and evaluations from several people do not collide on the one V100 GPU;
- a check that refuses a training before it starts if it would not fit in GPU memory;
- repeatable evaluation (image and pixel metrics, optional YOLO-zone gating), with results kept next to the checkpoint;
- visual review of model decisions (heatmaps, red boxes, confusion matrix) without writing code.

## 3. Who uses it

| Role | How it is defined | What it can do | Evidence |
|---|---|---|---|
| **Admin account** | `users.is_admin = true` | Everything a regular account can do, plus: manage accounts (create, ban/unban, reset password, delete), the user-creation switch, per-account access restrictions; delete datasets, checkpoints, sessions, runs, evaluations, visualisations, clients and projects; rename datasets and checkpoints; split with "replace original". Admins are never access-restricted | [`require_admin` in dependencies.py:82](../backend/app/api/dependencies.py#L82), [access_service.py:62](../backend/app/services/access_service.py#L62) — CODE VERIFIED |
| **Regular account** | `is_admin = false` | Create clients and projects; upload, split, clone, convert and merge datasets; train; evaluate; visualise; tag sessions; archive checkpoints; download checkpoints and logs; stop or cancel its visible jobs | [BACKEND_ANALYSIS §2](../reverse_engineering/phase1/BACKEND_ANALYSIS.md) — CODE VERIFIED |
| **Restricted regular account** | rows in `access_denials` (whole client or single project) | As above, but denied clients and projects are hidden everywhere: lists, live updates, queue and GPU details are masked. Cannot reorder or freeze the whole queue | [access_service.py](../backend/app/services/access_service.py), [api/access.py](../backend/app/api/access.py) — VERIFIED (1 denial row in production, [FEATURE_INVENTORY](../reverse_engineering/phase1/FEATURE_INVENTORY.md)) |

Account facts:

- **No self-sign-up.** Accounts are created by an admin in the UI, or by the operator CLI
  ([manage_users.py](../backend/cli/manage_users.py)). Admin creation can be disabled with the `user_creation_enabled` switch.
- **First-login password change.** Every new or reset password forces a change at first login (`users.must_change_password`).
- **Single role flag.** The only role is `is_admin` (true or false). There are no groups, no single sign-on, no OAuth or LDAP.
- **Production users.** As of 2026-11-08, production has 3 accounts (evidence PRD-12).

## 4. Capabilities (current platform)

| Capability | Short description | Status |
|---|---|---|
| Sign-in, sessions, forced password change, own-session list | Cookie session, rate-limited login | VERIFIED |
| Account administration and per-account access | Admin Users page, access dialog | VERIFIED |
| Clients and projects | Create, edit, archive/reactivate, delete (admin) | VERIFIED |
| Dataset browsing and image preview | Folder browser, WebP previews, anomaly-review mode | VERIFIED |
| Dataset upload | Zip, loose images or folders; images + optional box JSON | VERIFIED (by artefacts) |
| Dataset split into the training layout | `train/good`, `test/good`, `test/bad`, optional masks | VERIFIED (by artefacts) |
| Dataset clone, colour conversion (HSV, HS, Lab-a, Hue), merge, rename, delete | Folder operations with records kept consistent | VERIFIED (by artefacts) |
| Edit the images of a dataset (move between groups, delete into a deleted box, restore, wipe, history) | Correct a dataset after it was built; every change is logged | live since v3 (2026-11-08); run in a browser against the real backend on demo data, not yet used on production data |
| Multi-category datasets | One model over several categories; per-category metrics | VERIFIED (marker file in production); creation is a terminal command only |
| GPU training queue | Queue, reorder, freeze, cancel, stop | VERIFIED (10 trainings) |
| Training-memory guard | Refuses runs that would not fit in GPU memory (V100 measurements) | CODE VERIFIED |
| Checkpoints | List, details, download, rename, delete | VERIFIED |
| Checkpoint archive / restore | Hide a checkpoint from the list without moving it | CODE VERIFIED — **never used** in production (0 archived rows) |
| Batch evaluation | Image/pixel AUROC, AP, F1, AUPRO on a dataset's test split | VERIFIED (18 finished runs incl. visualisations) |
| Evaluation post-processing | YOLO inspection-zone gating + green-board mask + closing | CODE VERIFIED (YOLO class caches exist in production) |
| Visualisation gallery | Heatmap or red-box panels, thresholds, confusion matrix | VERIFIED (gallery used); confusion matrix and per-category thresholds CODE VERIFIED since the 2026-11-08 runner update (no visualisation run since) |
| Training sessions and tags | Experiment folders, progress, free-text tags | VERIFIED |
| Run/evaluation logs | Tail, download, copy | CODE VERIFIED |
| GPU panel | Live GPU memory and processes (masked for restricted accounts) | CODE VERIFIED |
| Live updates | Server-Sent Events push changes to open browsers | CODE VERIFIED |

Each feature is documented in detail in [03_FEATURES_AND_WORKFLOWS.md](03_FEATURES_AND_WORKFLOWS.md). The code map is in
[inventory/feature_code_mapping.md](inventory/feature_code_mapping.md).

## 5. Main workflows

```text
1. Organise      admin/user creates a client and a project            (Clients page)
2. Prepare data  upload images → split into train/test layout         (Datasets page)
                 optional: clone, colour-convert, merge, rename
3. Train         choose dataset + backbone + size + iterations        (Train page)
                 → memory check → queue → runner trains on the GPU → checkpoint (.pth)
4. Evaluate      choose checkpoint + dataset, optional YOLO zones     (Checkpoints page)
                 → queue slot → runner evaluates → metrics + score CSVs
5. Review        render heatmap / red-box visualisation               (Checkpoints → Visualisation page)
                 → gallery, thresholds, confusion matrix
6. Manage        sessions + tags, logs, archive/download/rename/delete, queue control, accounts
```

Steps 3–5 run as **background jobs**:

1. The backend records the job in PostgreSQL.
2. A separate **runner** container claims the job and runs it on the GPU.
3. The browser follows progress through polling and live updates.

The architecture is in [04_SYSTEM_ARCHITECTURE.md](04_SYSTEM_ARCHITECTURE.md), and the model steps are in
[05_MACHINE_LEARNING_PIPELINE.md](05_MACHINE_LEARNING_PIPELINE.md).

## 6. What the platform is **not**

| Not provided | Detail | Evidence |
|---|---|---|
| Online / real-time inference API | No endpoint scores a single uploaded image. "Inference" means batch evaluation or visualisation jobs over a stored dataset's test split | evidence API-05; [12_API_REFERENCE.md](12_API_REFERENCE.md) — CODE VERIFIED |
| YOLO training | YOLO models are only *used* (zone gating). They are trained elsewhere and copied as `.pt` files into `<project>/yolo_models/`. `tools/pcb/*` holds stand-alone helpers | [README.md](../README.md); [13_DEAD_CODE_AND_UNUSED_COMPONENTS.md](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md) |
| Multi-GPU or multi-server scaling | One GPU, one backend process, one runner | [__main__.py:33](../backend/app/__main__.py#L33) — CODE VERIFIED |
| Public sign-up, SSO | Accounts are admin-created only | CODE VERIFIED |
| Automated backups, monitoring, CI/CD | None exist (owner confirmed no off-site backup, evidence USR-01) | [10_SECURITY_AND_TECHNICAL_DEBT.md](10_SECURITY_AND_TECHNICAL_DEBT.md) |

## 7. Implemented vs incomplete or broken

| Item | Situation | Status |
|---|---|---|
| **DINOv3 base** backbone | Selectable; loads and runs a forward pass (isolated test). Never used for a real training | CODE VERIFIED + load test (evidence ML-11); never used in production |
| **DINOv3 small** backbone | Offered in the Train form. The loader gives it the *base* weight file, and loading fails with a size mismatch. The UI note "The official small DINOv3 name loads the base weights" ([TrainPage.tsx:305](../frontend/src/pages/TrainPage.tsx#L305)) is wrong: the job would crash | **Broken — VERIFIED** (evidence ML-11) |
| **DINOv3 large** backbone | Weight file is not on the server. Job validation refuses it ([train.py:134](../training/execution/train.py#L134)) | **Broken — VERIFIED** (evidence ML-11) |
| `input_mode: auto` | Offered in the form; always resolves to RGB ([runner.py:343-352](../dinomaly_core/runner.py#L343-L352)). Other modes must be chosen explicitly | CODE VERIFIED (misleading option) |
| Checkpoint archive | Works, never used in production | CODE VERIFIED, unused |
| Admin edit of email, name or admin role | API supports it (`PATCH /api/admin/users/{id}`), but the UI sends only ban/unban | CODE VERIFIED (partial UI) |
| Visualisation confusion matrix and per-category thresholds | Missing in production until 2026-11-08, because the runner ran an older image. Since the `v1` update the runner has the code; no visualisation has run since | CODE VERIFIED (evidence PRD-14) |
| Post-processing on converted (non-RGB) datasets | Refused by design ([evaluation_service.py:109-111](../backend/app/services/evaluation_service.py#L109-L111)) | CODE VERIFIED (limitation) |
| Creating a multi-category dataset | Terminal command only (`python -m dataset_ops.categories`); the UI reads and evaluates such datasets but cannot create them | CODE VERIFIED |
| `GET /api/people` | Backend endpoint with no caller | DEAD CODE: removed 2026-11-08, live since image v2 (code not yet committed) |

All unused components are listed in [13_DEAD_CODE_AND_UNUSED_COMPONENTS.md](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md).

## 8. Production usage snapshot (2026-11-08)

| Item | Count | Evidence |
|---|---|---|
| Accounts | 3 | PRD-12; DB check 2026-11-08 |
| Training jobs | 10 (7 finished, 3 failed), all DINOv2-reg | PRD-13; DB check 2026-11-08 |
| Evaluation-table jobs (evaluations + visualisations) | 19 (18 finished, 1 stopped) | DB check 2026-11-08 |

## 9. Technology in one line

FastAPI + SQLAlchemy/PostgreSQL 16 backend, React 19 + Vite frontend served by nginx, PyTorch 2.9 / CUDA 12.8
Dinomaly on a single Tesla V100, all in four Docker Compose containers: `proxy`, `backend`, `runner`, `postgres`.
See [11_DEPENDENCIES_AND_TECH_STACK.md](11_DEPENDENCIES_AND_TECH_STACK.md) and
[08_PRODUCTION_DEPLOYMENT.md](08_PRODUCTION_DEPLOYMENT.md).
