# 10 — Security and Technical Debt

Security findings, reliability risks, correctness defects and engineering debt of the current platform, with evidence,
severity, impact and a recommendation for each.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Evidence IDs (PRD-, SEC-, ML-, …) refer to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md). Status words follow the
[status labels](README.md#status-labels). Severity: **Critical**, **High**, **Medium**, **Low**, **Info**. No penetration
test or destructive test was run. Every finding comes from reading the code or from read-only inspection of production,
apart from the isolated DINOv3 load test (ML-11).

## Contents

1. [Summary](#1-summary)
2. [Confirmed issues: security and operations](#2-confirmed-issues-security-and-operations)
3. [Confirmed issues: correctness and ML defects](#3-confirmed-issues-correctness-and-ml-defects)
4. [Confirmed issues: engineering and documentation debt](#4-confirmed-issues-engineering-and-documentation-debt)
5. [Potential concerns (not confirmed as exploitable or harmful)](#5-potential-concerns-not-confirmed-as-exploitable-or-harmful)
6. [Strengths](#6-strengths)
7. [Resolved items](#7-resolved-items)
8. [Recommended order of work](#8-recommended-order-of-work)

## 1. Summary

| Severity | Confirmed issues |
|---|---|
| Critical | TD-01: disk full |
| High | TD-02: no backups and nothing off-site |
| Medium | TD-03: Internet exposure with no firewall at any layer · TD-04: 6-day certificate depends on TCP 80 · TD-05: weak suggested temporary passwords · TD-06: GPU shared with outside processes · TD-07: Vite dev default targets production · TD-08 (resolved 2026-11-09): weights moved into this repository · TD-10: DINOv3 small/large offered but broken |
| Low | TD-09 (no older image to roll back to; removed on purpose), TD-11 to TD-17 and TD-19 to TD-22 (source map, unhardened Postgres, raw error text, GET side effects, `auto` mode, skipped extensions, double inference, broken systemd template, wrong README statements, no CI or frontend tests, 22 GB image) |
| Info | TD-18 (learning-rate decay effectively off) |

The authentication and session design is solid (see [§6](#6-strengths)). The largest risks are operational: a full
disk, no backups, and a single Internet-exposed host.

## 2. Confirmed issues: security and operations

| ID | Issue | Evidence | Severity | Impact | Recommendation | Status |
|---|---|---|---|---|---|---|
| TD-01 | **Disk 99 % full.** One filesystem holds the OS, Docker images, the Postgres volume, the data root (`/data/dinomaly`, 28 GB) and the backups. Free space measured at 6.1 GB during Phase 1 and **5.4 GB on 2026-11-08 ≈ 03:25 UTC**. | `df -h /`; `docker system df` (82.7 GB of images, 64.6 GB reclaimable, mostly images of other projects on the same host) | **Critical** | Uploads are refused: [upload_service.py:60](../backend/app/services/upload_service.py#L60) requires 6 GiB to stay free (`MIN_FREE_BYTES = 6 << 30`, checked at [:231-233](../backend/app/services/upload_service.py#L231-L233), HTTP 507). A training writes about 1 GB of checkpoint. Postgres and Docker can fail when the disk is full. | Free space now (unused images of other projects, old backups), add a separate data disk, and alert on free space. | VERIFIED |
| TD-02 | **No scheduled backups and no off-site copy.** Database dumps are made by hand before deploys and sit in `/home/ubuntu/backups` on the same disk. The data root (datasets and checkpoints) has no backup apart from a 2026-10-23 hard-link copy, which shares inodes with the live files and so protects nothing against corruption. The owner confirms there is no off-site backup. | `/home/ubuntu/backups` listing; no cron or timer for backups (DS-2); owner statement (USR-01) | **High** | Losing the disk or host loses accounts, projects, history, datasets and every trained model. | Add a scheduled `pg_dump` plus a data-root sync to another machine or object store, and test a restore. See [06](06_DATABASE_AND_STORAGE.md) and [14](14_OPERATIONS_AND_TROUBLESHOOTING.md). | VERIFIED |
| TD-03 | **Internet-exposed with no firewall at any layer.** The proxy publishes `0.0.0.0:8091` ([compose.yaml:143-144](../deploy/compose.yaml#L143-L144)). ufw is inactive and iptables INPUT accepts everything. The owner confirms there is no firewall at the provider either. Scanner requests appear in the proxy log. TCP 80 is opened during certificate renewal. | `ufw status` = inactive; proxy access log (SEC-01); USR-01 | **Medium** | Anyone on the Internet can reach the login page. Brute force is limited by the rate limit, but any future vulnerability in nginx, FastAPI or the app is directly reachable. | Limit 8091 to known client IP ranges (ufw or provider firewall), or put the platform behind a VPN. Keep TCP 80 open only if HTTP-01 renewal stays. | VERIFIED |
| TD-04 | **6-day IP certificate that depends on TCP 80.** Let's Encrypt `shortlived` profile, renewed by `dinomaly-cert-renew.timer` (twice a day). The renewal starts certbot on host port 80 ([renew-dinomaly-cert.sh:24-31](../deploy/renew-dinomaly-cert.sh#L24-L31)) and then restarts the proxy ([:39](../deploy/renew-dinomaly-cert.sh#L39)). | certificate dates; `systemctl list-timers` (next run 2026-11-08 15:24 UTC) | **Medium** | If renewal fails (port 80 blocked, Let's Encrypt outage, timer disabled), browsers show certificate errors within days. Each renewal also restarts the proxy, which briefly cuts open connections and SSE streams. | Monitor certificate expiry. With a domain name a 90-day certificate would remove the pressure (USR-01: there is no domain today). | VERIFIED |
| TD-05 | **Weak suggested temporary passwords.** `suggestPassword()` builds `word-word-NNNN` from 10 words and `Math.random` (about 20 bits of entropy, not a cryptographic generator). | [UsersPage.tsx:15-21](../frontend/src/pages/UsersPage.tsx#L15-L21) | **Medium** | A temporary password could be guessed. This is mitigated by the forced password change at first login and the login rate limit. | Use `crypto.getRandomValues` and a longer password. | CODE VERIFIED |
| TD-06 | **GPU shared with processes outside the platform.** The V100 is also used by processes that are not part of Dinomaly (for example a YOLO process in a conda environment, PID 1336, about 500 MiB). The platform's memory guard refuses or queues jobs that do not fit, but it cannot stop an outside process from growing later. | `nvidia-smi`; [gpu_service.py](../backend/app/services/gpu_service.py) | **Medium** | A running training can hit out-of-memory and fail. | Reserve the GPU for the platform, or agree rules for using it outside the platform. | VERIFIED |
| TD-07 | **The Vite dev server targets production by default.** `DINOMALY_DEV_API` falls back to `https://127.0.0.1:8091`, which is the production proxy on this host. | [vite.config.ts:6](../frontend/vite.config.ts#L6) | **Medium** (operational) | Running `npm run dev` on the server without setting the variable works against production data and accounts. | Change the default to a local or dev backend, or require the variable. | CODE VERIFIED |
| TD-08 | ~~Backbone weights lived inside another git checkout (`/home/ubuntu/Dinomaly2/...`).~~ **Resolved 2026-11-09:** the weights now live in this repository's own `dinomaly_core/backbones/weights` (git-ignored) and `DINOMALY_WEIGHTS_HOST_PATH` points there; the old copies were removed. | `docker inspect` mounts | Low | The folder is not in git and not in the image; back it up with the data. | Optionally move it to a dedicated folder such as `/data/dinomaly-weights`. | RESOLVED |
| TD-09 | **No previous image left to roll back to.** At 03:20 UTC on 2026-11-08 the old rollback tags `dinomaly-backend:pre-*` / `dinomaly-proxy:pre-*` and the `local` tags were deleted on purpose by the owner (disk clean-up from another work session; they were not in use). Only the `v1` images remained until the `v2` deploy of the same day; now `v1`, `v2` and `v3` exist, so a one-step rollback is possible again. | `docker images`; `docker events`; owner statement | **Low** (intentional; `v1` is kept as the rollback) | The rollback described in the Phase 1 addendum ("the `local` tags still point to the same images") no longer exists. Rolling back now means rebuilding an older commit. | Keep at least the previous version tag (`v2` while `v3` runs). Record image deletions in the deploy notes. | VERIFIED |
| TD-10 | **DINOv3 small and large are offered but broken.** The Train form offers family `dinov3` with sizes small, base and large. Small loads the ViT-B weight file ([vit_encoder.py:37-41](../dinomaly_core/models/vit_encoder.py#L37-L41)) and **fails** with a `size mismatch` `RuntimeError`. Large has no weight file: job validation refuses it ([train.py:134-135](../training/execution/train.py#L134-L135)), and a direct load fails with `URLError`. The UI note "The official small DINOv3 name loads the base weights" ([TrainPage.tsx:305-306](../frontend/src/pages/TrainPage.tsx#L305-L306)) is wrong, and so is the memory alias ([gpu_service.py:65](../backend/app/services/gpu_service.py#L65)). DINOv3 base works. | ML-11 (isolated load test) | **Medium** (correctness, UX) | A small DINOv3 training is accepted, queued and then fails in the worker. | Remove small and large from the offered sizes (YAML `sizes`), or add the real `dinov3_vits16` and `dinov3_vitl16` weight files and fix the mapping. | VERIFIED |

## 3. Confirmed issues: correctness and ML defects

| ID | Issue | Evidence | Severity | Impact | Recommendation | Status |
|---|---|---|---|---|---|---|
| TD-15 | **`input_mode: auto` always means RGB.** `input_mode_for()` returns `"rgb"` for `auto`. The YAML comment says it "picks the mode recorded for the dataset". | [runner.py:343-352](../dinomaly_core/runner.py#L343-L352); [platform.example.yaml:63](../config/platform.example.yaml#L63) | Low | A converted dataset (`lab_a`, `hs`, `hsv`) trained with `auto` is read as RGB, which is not what the comment promises. | Implement the promised behaviour, or remove `auto` and fix the comment. | CODE VERIFIED |
| TD-16 | **Test images with other extensions are silently skipped.** The MVTec-style dataset only globs `*.png`, `*.jpg`, `*.jpeg`, `*.JPG` and `*.bmp`. Upload and readiness accept `.tif`, `.tiff` and `.webp`. | [dataset.py:85-99](../dinomaly_core/dataset.py#L85-L99); `dataset_ops/layout.py:19` | Low | Evaluation metrics can be computed on fewer images than the dataset holds, without any warning. | Use the same extension list as upload and readiness, and log the number of skipped files. | CODE VERIFIED |
| TD-17 | **Ungated evaluation runs inference twice.** `evaluation_batch()` runs a full pass ([runner.py:845](../dinomaly_core/runner.py#L845)), then a second loop computes the per-image scores ([runner.py:864-872](../dinomaly_core/runner.py#L864-L872)). | source | Low | Evaluations take about twice the GPU time they need. | Compute the per-image scores in the first pass. | CODE VERIFIED |
| TD-18 | Cosine learning-rate decay is effectively off (`final_ratio=1.0`). | [runner.py:540](../dinomaly_core/runner.py#L540) | Info | The schedule is warm-up followed by a constant rate. This may be intentional but is not documented. | Document it, or expose it as a setting. | CODE VERIFIED |

## 4. Confirmed issues: engineering and documentation debt

| ID | Issue | Evidence | Severity | Recommendation | Status |
|---|---|---|---|---|---|
| TD-11 | **Public source map.** `build.sourcemap: true`, so `/assets/index-*.js.map` is served and exposes the full frontend source. There are no secrets in the frontend source. | [vite.config.ts:28](../frontend/vite.config.ts#L28); HTTP 200 observed in Phase 1 | Low | Set `sourcemap: false`, or keep the maps out of the image. | VERIFIED |
| TD-12 | **Postgres container not hardened.** The `postgres` service uses only `*logging` ([compose.yaml:30](../deploy/compose.yaml#L30)), not the `*hardening` anchor ([:20-26](../deploy/compose.yaml#L20-L26)): root entrypoint, writable root FS, default capabilities. It is not published outside the Compose network. | compose; `docker inspect` | Low | Add `cap_drop`, `no-new-privileges` and limits where the Postgres image supports them. | VERIFIED |
| TD-13 | **Raw exception text returned with HTTP 400.** `ValueError`, `LookupError`, `OSError`, `TypeError`, `RuntimeError` and `ArithmeticError` are mapped to 400 with `str(error)`. | [errors.py:41-45](../backend/app/api/errors.py#L41-L45) | Low | Signed-in users can see internal paths or messages. Map expected errors explicitly and log the rest. | CODE VERIFIED |
| TD-14 | **GET endpoints with side effects.** `current_job()` takes the queue lock and can mark jobs failed and advance the queue during a read. | [queue_service.py:273-283](../backend/app/services/queue_service.py#L273-L283) | Low | It is correct today thanks to the row lock, but it is surprising. Move the advancing into the poller. | CODE VERIFIED |
| TD-19 | **Repo systemd unit is a broken template.** `EnvironmentFile=/etc/dinomaly-dashboard.env` (the file does not exist), and `${DINOMALY_APP_DIR}` in `WorkingDirectory`/`ExecStart` is not expanded by systemd. The installed unit is a hand-edited copy. | [dinomaly-cert-renew.service:11-13](../deploy/dinomaly-cert-renew.service#L11-L13); `systemctl cat` | Low | Put the working, installed unit in the repo, with placeholders documented. See [09](09_REPRODUCTION_ON_NEW_SERVER.md). | VERIFIED |
| TD-20 | **Wrong statements in the repo documentation.** [README.md:55](../README.md#L55) and [requirements.txt:151](../requirements.txt#L151) say ultralytics is used only by tools and scripts. In fact evaluation post-processing uses it ([runner.py:664](../dinomaly_core/runner.py#L664) → `dataset_ops/yolo_zones.py`), and so does the class-listing subprocess (`backend/app/services/yolo_models.py:20`). Other mistakes: [README.md:41](../README.md#L41) says requirements.txt includes the test tooling (it is in `requirements-test.txt`), and `deploy/README.md` says the backend starts workers as child processes (true only in inline mode). | source vs docs | Low | Correct the repo docs. These docs (`docs/`) are the corrected reference. | CODE VERIFIED |
| TD-21 | **No CI and no frontend tests.** There is no CI configuration (no `.github/`, no other pipeline) and no frontend test framework. The backend suite (329 tests, TST-01) runs only by hand. | repo listing; `frontend/package.json` | Low | Add a CI job for backend tests, `tsc --noEmit` and the frontend build. | VERIFIED |
| TD-22 | **22 GB backend image.** `pip install -r requirements.txt` ([Dockerfile.backend:23](../deploy/Dockerfile.backend#L23)) installs 19 packages nothing uses and 43 packages used only by `scripts/` (the open3d subtree). | `docker images` (22.2 GB); [inventory/dependency_usage.md](inventory/dependency_usage.md) | Low | Split the requirements into runtime and scripts. Removing these packages was **not tested**. | VERIFIED (size); CODE VERIFIED (usage) |

## 5. Potential concerns (not confirmed as exploitable or harmful)

| ID | Concern | Evidence | Severity | Why it is only potential | Recommendation | Status |
|---|---|---|---|---|---|---|
| PC-01 | `torch.load(..., weights_only=False)` on checkpoints, and pickle-based YOLO `.pt` loading | [runner.py:470](../dinomaly_core/runner.py#L470) | Low/Medium | Exploiting it requires write access to the data root (group `dinomaly` members on the host). There is no web upload path for `.pth` or `.pt` files. | Use `weights_only=True` with an allow-list. Keep data-root write access tight. | CODE VERIFIED |
| PC-02 | Backend and runner mount the host `/proc` read-only, so host process command lines are visible to the app (shown in the GPU panel, masked for restricted accounts) | `docker inspect`; [gpu_service.py](../backend/app/services/gpu_service.py) | Low | Intentional (it is used to name GPU processes); only signed-in users see the data. | Keep it, and document it. | VERIFIED |
| PC-03 | Default allow-all access model: a new non-admin account sees every client and project until an admin adds denials | [access_service.py:1-7](../backend/app/services/access_service.py#L1-L7) | Info/Low | By design; it only matters when external client users get accounts. | Consider deny-by-default before onboarding client users. | CODE VERIFIED |
| PC-04 | Readiness checks only the database and the data root, not the GPU, the weights or the runner. A runner outage shows only as jobs failing after the 90 s claim timeout. | [health.py:19-33](../backend/app/api/routes/health.py#L19-L33) | Low | Docker reports the runner's own health check separately. | Add runner heartbeat age to the readiness checks, or to monitoring. | CODE VERIFIED |
| PC-05 | One backend process holds in-memory state (upload sessions, SSE hub, queue poller). A backend restart drops uploads in progress and live streams. | `backend/app/__main__.py` (1 worker) | Low | Documented behaviour; the frontend reconnects SSE. | Avoid backend restarts while uploads run. | CODE VERIFIED |
| PC-06 | Leftover dev Postgres containers with `trust` authentication on loopback ports 5436 and 5438 | `docker ps` | Low | Loopback only; they hold test data. | Stop `dinomaly-ui-rehearsal-pg` when it is not needed. | VERIFIED |
| PC-07 | Git history contains an old throwaway test-only password (commit `6dcdd60`, replaced in `d0953f9`) | git log (value not reproduced) | Info | It is not a production credential. | No action, or rewrite the history if the repo becomes public. | VERIFIED |
| PC-08 | Whether ultralytics makes outbound network calls when it loads a model (telemetry, update checks) | — | Low | Not executed; the logs show nothing either way. | **NEEDS VERIFICATION.** Set `YOLO_OFFLINE=1` or the ultralytics settings if confirmed. | UNVERIFIED |
| PC-09 | The DINOv3 loader copies its 327 MB weight file into `$HOME/.cache/torch/hub` (`/tmp/home`, a 512 MB tmpfs in the runner) | ML-11 | Low | DINOv3 has never been trained in production. The copy fits, but it uses most of the runner's `/tmp` and counts against container memory. | Point `TORCH_HOME` at a disk-backed path if DINOv3 base is adopted. | VERIFIED (load test; no real training run) |

## 6. Strengths

| Area | What is in place | Evidence | Status |
|---|---|---|---|
| Password storage | scrypt N=2^15, r=8, p=1, per-user salt, constant-time compare, dummy hash for unknown e-mails | [passwords.py:15](../backend/app/services/passwords.py#L15); `auth_service.py` | CODE VERIFIED |
| Sessions | Random token in cookie `dinomaly_session` (HttpOnly, Secure, SameSite=Strict); only HMAC-SHA256(secret, token) is stored | [auth.py:17-23](../backend/app/api/routes/auth.py#L17-L23); [auth_service.py:64](../backend/app/services/auth_service.py#L64) | CODE VERIFIED |
| Login protection | Rate limit of 5 failures per 300 s per (IP, e-mail); forced password change; login refused over plain HTTP (426) | `auth_service.py`; `dependencies.py` | CODE VERIFIED |
| CSRF and route-guard check | SameSite=Strict plus `Origin` must match `Host` on every state-changing route. **At startup the app refuses to run if any write route lacks the guard** (`check_route_guards`, [main.py:52](../backend/app/main.py#L52), called at [:205](../backend/app/main.py#L205); public routes listed at [:49](../backend/app/main.py#L49)) | backend started, so the check passed | VERIFIED |
| API surface | OpenAPI, Swagger and ReDoc disabled ([main.py:184](../backend/app/main.py#L184)); unknown `/api` paths return 401 or 404 | source | CODE VERIFIED |
| Transport | TLS 1.2/1.3, HSTS, CSP, X-Frame-Options DENY, nosniff, no-referrer at nginx | [nginx.conf:26-32](../deploy/proxy/nginx.conf#L26-L32); headers observed | VERIFIED |
| Container hardening | backend, runner and proxy: non-root uid 1000, read-only root FS, `cap_drop: ALL`, `no-new-privileges`, `init`, tmpfs `/tmp`, CPU/memory/PID limits (`x-hardening`, [compose.yaml:20-26](../deploy/compose.yaml#L20-L26)) | `docker inspect` | VERIFIED |
| Secrets | DB password and session key are files in `/etc/dinomaly` (700/600), mounted as Compose secrets; nothing secret in the YAML, env file or repo | inspect; tracked-file scan (SEC-02) | VERIFIED |
| Network | Only one published port (8091 → proxy 8443). Postgres and the backend are reachable only on the Compose network. | `ss -ltn` | VERIFIED |
| Upload validation | Path rules, type, size and count limits, zip inspection, free-space check, atomic rename | [upload_service.py](../backend/app/services/upload_service.py) | CODE VERIFIED |
| Checkpoint listing | A restricted unpickler is used when reading `.pth` metadata for lists | [checkpoint_service.py:51-57](../backend/app/services/checkpoint_service.py#L51-L57) | CODE VERIFIED |

## 7. Resolved items

| Item | What was wrong | Resolution | Residual risk | Evidence |
|---|---|---|---|---|
| Runner image drift | From 2026-10-27 to 2026-11-08 the runner ran image `pre-results-badges` while the backend ran HEAD. The visualisation confusion matrix and per-category thresholds were missing from production results. | 2026-11-08 03:13 UTC (owner-approved): HEAD images tagged `v1`, `DINOMALY_IMAGE_TAG=v3` set in `/etc/dinomaly/dashboard.docker.env`, backend, proxy and runner recreated. All three now run `v1`. | **Process risk:** the deploy rule "only backend and proxy during trainings" leaves the runner behind unless someone recreates it once the GPU is idle. Every deploy must end with the runner on the same tag. | PRD-04 → PRD-14 |
| Floating Postgres tag | `postgres:16-alpine` could move to a newer 16.x on the next pull | [compose.yaml:31](../deploy/compose.yaml#L31) pinned to `postgres:16.14-alpine` (same image id `57c72fd2`, nothing pulled). Change not yet committed. | The running container still shows the old tag name until it is next recreated (same image). | PRD-15 |

## 8. Recommended order of work

1. Free disk space and add capacity (TD-01).
2. Set up scheduled, off-site backups for the database and the data root, and test a restore (TD-02).
3. Restrict access to port 8091 (TD-03) and monitor certificate expiry (TD-04).
4. Keep a rollback image tag for every deploy (TD-09), and always bring the runner to the same tag.
5. Hide or fix the DINOv3 small/large options (TD-10) and correct the `auto` input mode (TD-15).
6. Smaller fixes: temporary passwords (TD-05), the Vite default (TD-07), moving the weights (TD-08), the source map (TD-11), the systemd template (TD-19) and the repo docs (TD-20).
7. Engineering: CI (TD-21) and a slimmer image (TD-22, see [13](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md)).
