# 14 · Operations and Troubleshooting

Day-to-day commands for the production stack: start/stop, health, deploys, logs, troubleshooting, backups.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v4

All commands are for the deployment described in [08 · Production deployment](08_PRODUCTION_DEPLOYMENT.md). Run them from
the checkout (`/home/ubuntu/Dinomaly2_Lab` in production) as the account in the `docker` group, with:

```sh
DC="docker compose --env-file /etc/dinomaly/dashboard.docker.env -f deploy/compose.yaml"
```

## 0. Rules that always apply

1. **Never stop or recreate the `runner` while a job runs** — its jobs end with it and are recorded failed. Check first
   ([§1.1](#11-is-a-job-active)).
2. Recreate `backend` and `proxy` **together** (nginx resolves the backend address only when it starts).
3. Take a database dump before every deploy or migration ([§8](#8-backup-and-restore)).
4. Deploy with an explicit image tag (`v1`, `v2`, …), never the floating `local`; keep the previous tag for rollback.
5. Never put passwords or secrets in the repository, the env file comments, logs or tickets.

## 1. Start, stop, restart

| Action | Command | Notes |
|---|---|---|
| Start everything | `$DC up -d` | recreates any container whose config or image changed — **including the runner**; use only when no job is active |
| Status | `$DC ps` | all four should be `healthy` |
| Restart the API only | `$DC restart backend proxy` | safe during trainings (jobs run in the runner); open browser streams reconnect; uploads in flight are cut |
| Restart the proxy only | `$DC restart proxy` | what the certificate renewal does |
| Restart the runner | `$DC restart runner` | **only when no job is active** |
| Stop the web access (maintenance) | `$DC stop proxy` | users get no answer; jobs continue |
| Stop everything | `$DC stop` | only when no job is active; `$DC start` brings it back |
| Remove containers | `$DC down` | keeps the `pgdata` volume and all bind-mounted data. **Never** add `-v` (it deletes the database volume) |

After a host reboot, Docker starts the containers again by itself (`restart: unless-stopped`).

### 1.1 Is a job active?

```sh
$DC exec -T postgres psql -U dinomaly -d dinomaly -Atc \
  "select 'training', status, count(*) from training_jobs where status in ('waiting','frozen','starting','running','stopping') group by status
   union all
   select 'evaluation', status, count(*) from evaluation_jobs where status in ('waiting','frozen','starting','running','stopping') group by status"
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
```

No rows from the query and no platform worker in `nvidia-smi` means idle. Active statuses are `starting`, `running`,
`stopping`; queued ones are `waiting`, `frozen` ([job_repository.py:13-14](../backend/app/repositories/job_repository.py#L13-L14)).
Note that the GPU may also show processes that are not the platform's.

## 2. Health checks

```sh
$DC ps
curl -sk https://127.0.0.1:8091/api/health/ready ; echo     # {"status":"ready","checks":{"database":"ok","data_root":"ok"}}
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8091/login    # 200
$DC exec runner nvidia-smi
docker stats --no-stream $(docker ps -q --filter label=com.docker.compose.project=dinomaly)
openssl x509 -in /etc/dinomaly/tls/fullchain.pem -noout -enddate       # certificate expiry (public part only)
systemctl list-timers dinomaly-cert-renew.timer
```

What each container's health check tests: [08 §10](08_PRODUCTION_DEPLOYMENT.md#10-startup-health-checks-restart-behaviour-logs).
`/api/health/ready` answers 503 with `"database":"unavailable"` or `"data_root":"missing"` when one of them fails.

## 3. Logs

| What | Command / location |
|---|---|
| API requests and errors | `$DC logs -f --tail 200 backend` |
| Proxy access/error log | `$DC logs -f --tail 200 proxy` |
| Runner (job claims, starts, ends) | `$DC logs -f --tail 200 runner` |
| Database | `$DC logs --tail 200 postgres` |
| Training log | `<project>/experiments/<dataset>_vN/train.log` under `/data/dinomaly/<client>/<project>/`; also in the UI (Copy log) |
| Evaluation / visualisation log | `<project>/checkpoints/evaluations/<checkpoint>/{evaluation,visualization}_vN/test.log` |
| Certificate renewal | `journalctl -u dinomaly-cert-renew.service -n 50`; certbot logs in `/etc/dinomaly/tls/logs/` |

Container logs rotate at 20 MB × 5 per container, so old container logs disappear; job log files stay in the data root.

## 4. Deploying a new version

Procedure adopted on 2026-11-08 (image tags). Example: moving from `v2` to `v3`.

```sh
cd /home/ubuntu/Dinomaly2_Lab
git status && git log -1 --oneline               # the commit you deploy
DC="docker compose --env-file /etc/dinomaly/dashboard.docker.env -f deploy/compose.yaml"

# 1. Backups
$DC exec -T postgres pg_dump -U dinomaly -d dinomaly -Fc > /home/ubuntu/backups/dinomaly-db-pre-v2-$(date -u +%Y%m%d-%H%M%S).dump
cp -p /etc/dinomaly/dashboard.docker.env /etc/dinomaly/dashboard.docker.env.pre-v2

# 2. Build the new images under the new tag (running containers are not touched;
#    a shell variable overrides the value in --env-file)
DINOMALY_IMAGE_TAG=v3 $DC build backend proxy
df -h /                                          # each backend image is ~22 GB in layers; check space

# 3. Switch the tag in the env file
sed -i 's/^DINOMALY_IMAGE_TAG=.*/DINOMALY_IMAGE_TAG=v3/' /etc/dinomaly/dashboard.docker.env
$DC config --images                              # expect dinomaly-backend:v3 (x2), dinomaly-proxy:v3

# 4a. API and UI — allowed while a job runs
$DC up -d --no-deps backend proxy

# 4b. Runner — ONLY when no job is active (§1.1); repeat the check right before
$DC up -d --no-deps runner

# 5. Check
$DC ps ; curl -sk https://127.0.0.1:8091/api/health/ready ; echo
$DC logs --tail 5 runner
```

- If a job is running, do 4a now and 4b later, as soon as the platform is idle. Until 4b is done, the runner runs the old
  code: this is exactly how the 2026-10-27 → 2026-11-08 drift happened ([08 §3](08_PRODUCTION_DEPLOYMENT.md#3-containers)).
- After step 3, a plain `$DC up -d` would recreate the runner too; while a job runs, always name the services with
  `--no-deps`.
- **Migrations** (new file in `backend/migrations/versions/`): only when idle. After step 3:
  `$DC run --rm --entrypoint alembic backend -c backend/alembic.ini upgrade head`, then steps 4a and 4b.
- **Rollback:** restore the env file (`cp -p /etc/dinomaly/dashboard.docker.env.pre-v3 /etc/dinomaly/dashboard.docker.env`)
  and repeat 4a/4b; the `v2` and `v1` images are still on the host. A migration may need `alembic … downgrade <revision>` or
  a restore of the dump taken in step 1 ([06](06_DATABASE_AND_STORAGE.md)).
- Old rollback tags can be removed with `docker image rm <image>:<tag>` once they are no longer needed; layers are shared,
  so space is freed only when the last tag using them is gone.

**Record: the `v2` deployment (2026-11-08).** Done with this procedure: no job running, database dump
`/home/ubuntu/backups/dinomaly-db-pre-v2-20261108-1710.dump`, env file backup `dashboard.docker.env.pre-v2`,
`DINOMALY_IMAGE_TAG=v3`, then `$DC up -d --no-deps backend proxy runner` (Postgres was not recreated). One deviation:
the Docker build cache for the 20 GB dependency layer no longer existed, and a full `$DC build` would have needed about
25 GB while the disk had 5 GB free. So `dinomaly-backend:v3` was built as a **thin layer on `v1`** (same base, same
virtualenv, the four code folders deleted and copied again from the working tree) and `dinomaly-proxy:v3` was built
normally. The content was checked against the working tree (`diff -r`, no differences) and import-tested before the
switch. A clean full rebuild (for example on a new server, [09](09_REPRODUCTION_ON_NEW_SERVER.md)) needs free disk space
first (TD-01 in [10](10_SECURITY_AND_TECHNICAL_DEBT.md)).

**Record: the `v3` deployment (2026-11-08, evening).** It carried the platform changes of the day (editing the images of a
dataset, matrix and Scores view, migration `0013`) and restored the official `dinomaly_core/` that `v2` had trimmed. Steps:
no job running; database dump `/home/ubuntu/backups/dinomaly-db-pre-v3-20261108-1947.dump`; the migration rehearsed on a
restored copy of the production data (upgrade, downgrade and upgrade again, all rows intact); `dinomaly-backend:v3` built as
a thin layer on `v1` (so `dinomaly_core/` is byte-identical to the committed code, checked with `diff -r`) and
`dinomaly-proxy:v3` built normally; the image-editing flow run in a real browser against the real backend on demo data;
env file backup `dashboard.docker.env.pre-v3`, `DINOMALY_IMAGE_TAG=v3`; `alembic upgrade head` with the `v3` image
(0012 → 0013); `$DC up -d --no-deps backend proxy runner` (Postgres was not recreated). Afterwards: health 200, schema
0013, accounts, clients, projects and jobs unchanged, no errors in the logs, the runner started.

**Record: the `v4` deployment (2026-11-08, night).** A presentation-only change plus one small backend change: the image
tools and the Merge button of the Datasets page are drawn as visible buttons, the history shows "Deleted box" instead of "—",
and the GPU panel describes a process outside the platform (its service or container, the program with its arguments and how
long it has run) instead of only a pid. No migration, no job running, no database dump needed. `dinomaly-backend:v4` is a thin
layer on `v1` again (`dinomaly_core/` checksum identical to `v3`), `dinomaly-proxy:v4` built normally, env backup
`dashboard.docker.env.pre-v4`, `$DC up -d --no-deps backend proxy runner`. Rollback: restore that env file and recreate on `v3`.

**Settings change** (platform YAML): edit `/etc/dinomaly/platform.yaml`, then `$DC restart backend`. The runner reads the
same file at start; restart it too (when idle) if you changed something it uses (`workers.*`, `database.*`, `paths.*`).

**Accounts from the terminal:**
`$DC run --rm --entrypoint python backend -m backend.cli.manage_users list|add <email> [--admin] [--name N]|disable <email>|enable <email>|password <email>`
(`password` sets a temporary password and ends that account's sessions; [manage_users.py:30-45](../backend/cli/manage_users.py#L30-L45)).

## 5. Database troubleshooting

| Symptom | Check | Fix |
|---|---|---|
| `/api/health/ready` → `"database":"unavailable"` | `$DC ps postgres`, `$DC logs --tail 50 postgres` | start it (`$DC up -d postgres`); check disk space (Postgres stops writing when the disk is full) |
| Backend exits at start with a DB error | password file mismatch between `/etc/dinomaly/db_password` and the initialised cluster | the cluster keeps the password it was created with; changing the file later needs `ALTER USER` inside Postgres |
| Schema version | `$DC run --rm --entrypoint alembic backend -c backend/alembic.ini current` | expected `0013 (head)` |
| Ad-hoc queries | `$DC exec postgres psql -U dinomaly -d dinomaly` | read-only `SELECT`s unless you know what you change |

Port 5432 is not published: host tools cannot connect to `127.0.0.1:5432`; use `docker exec`/`$DC exec`.

## 6. Storage, GPU and job troubleshooting

### Storage

| Symptom | Check | Fix |
|---|---|---|
| Upload refused for lack of space | `df -h /data/dinomaly` — an upload needs 6 GiB free **after** the file ([upload_service.py:60](../backend/app/services/upload_service.py#L60), [:232](../backend/app/services/upload_service.py#L232)) | free space. **Production is at 99 % (≈ 6 GB free), so uploads are already refused** |
| Disk full in general | `df -h /`, `docker system df`, `du -sh /data/dinomaly/*/*/checkpoints` | candidates: image tags older than the previous version, archived/unneeded checkpoints (≈ 1 GB each; delete from the UI as admin), old dumps after copying them elsewhere. Decide with the owner; deletes are final |
| "Permission denied" writing datasets | `ls -ld` of the folder; containers write as uid 1000 | owner/group of the data root (`ubuntu:dinomaly`, 2775, default ACL) — [deploy/README.md:54-66](../deploy/README.md#L54-L66) |
| Hidden `.upload-*`, `.splitting-*`, `.cloning-*`, `.converting-*`, `.replaced-*` folders | left by an interrupted operation | safe to delete when no such operation runs ([deploy/README.md:98-101](../deploy/README.md#L98-L101)); `.upload-*` are removed automatically after a day |
| `/api/health/ready` → `"data_root":"missing"` | `$DC exec backend ls /dinomaly_data` | mount (`DINOMALY_DATA_HOST_PATH`) wrong or folder gone |

### GPU

| Symptom | Check | Fix |
|---|---|---|
| Training refused "does not fit" | the launch guard compares the measured memory table with free GPU memory | lower batch size or crop size; check other processes on the GPU (`nvidia-smi`) |
| GPU busy with a foreign process | `nvidia-smi`; the GPU panel names host processes (via `/host/proc`) | processes above `gpu.blocker_vram_mib` (512 MiB) block launches; wait or stop that process (not the platform's) |
| No GPU in the container | `$DC exec runner nvidia-smi` | NVIDIA driver/toolkit on the host; `docker info | grep -i nvidia` |
| Job killed, runner restarted | `$DC ps` (restart count), `dmesg`/`docker inspect` OOM | memory limit `DINOMALY_RUNNER_MEMORY` (24g) — lower batch size / data-loader workers or raise the limit ([deploy/README.md:121-125](../deploy/README.md#L121-L125)) |

### Training, evaluation and visualisation jobs

| Message / symptom | Meaning | Action |
|---|---|---|
| "the runner service is not running" | no runner claimed the job within 90 s | `$DC ps runner`, `$DC logs runner`; start it |
| "The runner service restarted while this training ran" | the runner was recreated or crashed during the job | re-queue the job; follow rule 1 next time |
| Job stuck in `stopping` | stop is confirmed by the runner within ~20 s | check runner logs; the job is marked dead after 30 s without heartbeat |
| DINOv3 small or large training fails | known: small cannot load the base weights, large weights missing (evidence ML-11) | use DINOv2 or DINOv3 base ([05](05_MACHINE_LEARNING_PIPELINE.md)) |
| Fewer test images evaluated than expected | test images with unexpected extensions are silently skipped | check file extensions ([05](05_MACHINE_LEARNING_PIPELINE.md)) |
| Evaluation with YOLO zones fails | YOLO model missing or unreadable in `<project>/yolo_models/` | check the `.pt` file; see the evaluation `test.log` |
| Details of any failure | `train.log` / `test.log` of the job, runner log | Copy log in the UI |

## 7. Common deployment failures

| Failure | Cause | Fix |
|---|---|---|
| **502 Bad Gateway** after a deploy | backend recreated alone; nginx still points at the old backend address | `$DC up -d --no-deps backend proxy` (or `$DC restart proxy`) |
| Backend never becomes healthy | `server.tls_cert`/`tls_key` set in the YAML: the health check calls plain `http://127.0.0.1:8000` ([Dockerfile.backend:33-34](../deploy/Dockerfile.backend#L33-L34)) | keep both empty behind the proxy |
| Backend exits with code 2: "A non-loopback bind needs TLS files or a trusted HTTPS proxy." | `server.trusted_proxies` empty ([backend/app/\_\_main\_\_.py:30-32](../backend/app/__main__.py#L30-L32)) | set it to the Compose subnet |
| Backend exits with a configuration error | YAML key misspelled or unknown (the schema refuses unknown keys) | fix the YAML; `$DC logs backend` names the key |
| Proxy headers ignored (wrong client IPs in logs and login rate limiting; other effects NEEDS VERIFICATION) | subnet changed in the env file but not in `server.trusted_proxies` (or the reverse): uvicorn trusts `X-Forwarded-*` only from `trusted_proxies` ([backend/app/\_\_main\_\_.py:40-41](../backend/app/__main__.py#L40-L41)) | keep `DINOMALY_NETWORK_SUBNET` and `trusted_proxies` equal |
| `docker compose` says `set DINOMALY_…` | a required variable is missing from the env file (`:?` in compose) | add it (see [07](07_CONFIGURATION_AND_ENVIRONMENT.md)) |
| Backend build stops at the Python version test | Ubuntu 24.04's `python3` is no longer 3.12.3 ([Dockerfile.backend:15-16](../deploy/Dockerfile.backend#L15-L16)) | reuse the existing images (`docker save/load`) or update the pinned version deliberately (code change) |
| Proxy does not start | TLS files missing or unreadable in `/etc/dinomaly/tls` | check the two symlinks and their targets |
| Certificate expired / browser warning | renewal failed: port 80 blocked or in use, Let's Encrypt unreachable | `journalctl -u dinomaly-cert-renew.service`; free port 80; run `sudo systemctl start dinomaly-cert-renew.service`. The certificate lives ~6 days, so act within days |
| Visualisation lacks confusion matrix / per-category thresholds | runner runs an older image than the backend | compare `docker inspect -f '{{.Image}}' dinomaly-backend-1 dinomaly-runner-1`; recreate the runner when idle |
| Uploads > 1 MB fail outside the upload route | nginx `client_max_body_size 1m` on `/api/` | expected; only `/api/datasets/upload/<token>/file` accepts large bodies |

## 8. Backup and restore

Full details, what is and is not covered, and risks: [06 · Database and storage](06_DATABASE_AND_STORAGE.md). Current
state: **manual dumps only, on the same disk, no off-site copy** (evidence INF-08, USR-01).

```sh
# Database dump (custom format, as the existing ones in /home/ubuntu/backups)
$DC exec -T postgres pg_dump -U dinomaly -d dinomaly -Fc > /home/ubuntu/backups/dinomaly-db-<label>-$(date -u +%Y%m%d-%H%M%S).dump

# Data root copy (to another disk or machine)
rsync -aHAX /data/dinomaly/ <BACKUP_TARGET>/dinomaly-data/

# Restore a dump into an EMPTY database (NEEDS VERIFICATION — never rehearsed)
$DC exec -T postgres pg_restore -U dinomaly -d dinomaly --no-owner < <DUMP_FILE>
```

Restoring over an existing database needs the API and runner stopped (when idle) and the database emptied first; follow
[06](06_DATABASE_AND_STORAGE.md) and take a fresh dump before.
