# 07 — Configuration and Environment

Every configuration source of the platform, what reads it, which value wins, and the settings that differ per server.
Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status labels follow the [status labels](README.md#status-labels). Evidence IDs (CFG-, PRD-, INF-) refer to the
[evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md). Detailed lists:
[inventory/environment_variables.md](inventory/environment_variables.md) (every variable) and
[inventory/hardcoded_values.md](inventory/hardcoded_values.md) (values fixed in code). Secrets are never shown here:
only their file paths and how to create them.

## Summary

The platform has **three configuration layers with separate consumers**, plus a few internal and build-time sources:

| # | Layer | Production file | Read by | Reaches the containers? |
|---|---|---|---|---|
| 1 | **Compose host settings** | `/etc/dinomaly/dashboard.docker.env` (template [deploy/dashboard.docker.env.example](../deploy/dashboard.docker.env.example)) | `docker compose --env-file …` interpolation of [deploy/compose.yaml](../deploy/compose.yaml) | **No.** Values become image tags, mounts, ports, limits, subnet. No `DINOMALY_*` variable is passed into a container |
| 2 | **Application settings** | `/etc/dinomaly/platform.yaml` → `/config/platform.yaml` (template [config/platform.example.yaml](../config/platform.example.yaml)) | [backend/app/config_loader.py](../backend/app/config_loader.py) in backend, runner, workers, Alembic, CLIs | Yes (read-only mount) |
| 3 | **Secrets** | `/etc/dinomaly/db_password`, `/etc/dinomaly/session_secret` | Compose secrets → `/run/secrets/*`; the YAML points at them | Yes (read-only) |
| 4 | Image defaults | [deploy/Dockerfile.backend](../deploy/Dockerfile.backend) `ENV` | Python runtime | baked in |
| 5 | Worker environment | set by the backend/runner for each job ([worker_launcher.py:25-39](../backend/app/services/worker_launcher.py#L25-L39)) | `dinomaly_core` | internal |
| 6 | Frontend build config | [frontend/vite.config.ts](../frontend/vite.config.ts) | Vite at build / dev time | build only |
| 7 | Code constants | upload limits, GPU memory tables, timeouts… | — | see [hardcoded_values.md](inventory/hardcoded_values.md) |

There is **no `.env` file used by the application**, no runtime environment override of YAML keys, and no frontend
runtime configuration (the SPA calls the relative URL `/api/...` on its own origin, e.g. [auth.tsx:44](../frontend/src/app/auth.tsx#L44)).

## 1. Precedence and overrides

```text
Host shell variables  >  --env-file /etc/dinomaly/dashboard.docker.env  >  ${VAR:-default} in compose.yaml
        └─ ${VAR:?msg} has no default: Compose refuses to start when the variable is empty
              ↓ (produces mounts/ports/limits, not container env)
DINOMALY_CONFIG (Dockerfile ENV = /config/platform.yaml)  >  <checkout>/config/platform.yaml
              ↓
platform.yaml values (all keys required, unknown keys rejected)  >  code defaults (only the `workers` section has defaults)
              ↓
Per-job values chosen in the UI (validated against training.defaults/families/sizes/input_modes)
              ↓
Hardcoded worker overrides (evaluation: device cuda, 2 loader workers, batch 16 — training/execution/evaluate.py:12)
```

Details:

* **Compose interpolation** uses standard Docker Compose rules: a variable set in the invoking shell overrides the env
  file; the env file overrides the `:-default` in `compose.yaml`. Production always runs Compose with
  `--env-file /etc/dinomaly/dashboard.docker.env` ([compose.yaml:3](../deploy/compose.yaml#L3)).
* **Config file choice**: `config_path()` returns `$DINOMALY_CONFIG` if set and non-empty, otherwise
  `<repo>/config/platform.yaml` ([config_loader.py:180-182](../backend/app/config_loader.py#L180-L182)). In the image
  `DINOMALY_CONFIG=/config/platform.yaml` ([Dockerfile.backend:31](../deploy/Dockerfile.backend#L31)). A missing file
  raises `ConfigError` and `python -m backend.app` exits with code 2 ([__main__.py:25-28](../backend/app/__main__.py#L25-L28)).
* **Validation**: every section model uses `extra="forbid", frozen=True`
  ([config_loader.py:36-37](../backend/app/config_loader.py#L36-L37)); paths must be absolute
  ([:27-33](../backend/app/config_loader.py#L27-L33)); the session secret must be ≥ 32 characters
  ([:63-86](../backend/app/config_loader.py#L63-L86)); `tls_cert`/`tls_key` both or neither
  ([:56-60](../backend/app/config_loader.py#L56-L60)); training defaults must belong to the allowed lists
  ([:116-125](../backend/app/config_loader.py#L116-L125)).
* **Startup guard**: a non-loopback bind without TLS files and without `trusted_proxies` refuses to start
  ([__main__.py:30-32](../backend/app/__main__.py#L30-L32)).
* **Changing settings**: edit the YAML, then restart the backend (and the runner, which reads the same YAML, only when no
  job runs). Compose-level changes need `$DC up -d` so containers are recreated. Procedures:
  [14_OPERATIONS_AND_TROUBLESHOOTING.md](14_OPERATIONS_AND_TROUBLESHOOTING.md).

## 2. Layer 1 — Compose host settings (`dashboard.docker.env`)

25 variables are interpolated in `compose.yaml`; all of them are set in production (2026-11-08). Full table with line
numbers: [environment_variables.md § Compose](inventory/environment_variables.md#1-compose-level-variables-host-side).

Production differences from the repository template (VERIFIED against `docker inspect`):

| Variable | Template | Production |
|---|---|---|
| `DINOMALY_IMAGE_TAG` | **absent** (compose default `local`) | `v3` (added as `v1` on 2026-11-08, then `v2` and `v3` the same day; PRD-14) |
| `DINOMALY_BACKEND_CPUS` / `_MEMORY` | 2 / 4g | 4 / 8g |
| `DINOMALY_TLS_HOST_PATH` | empty | `/etc/dinomaly/tls` |
| `DINOMALY_DATA_HOST_PATH` | empty | `/data/dinomaly` |
| `DINOMALY_WEIGHTS_HOST_PATH` | empty | `/home/ubuntu/Dinomaly2_Lab/dinomaly_core/backbones/weights` |

File permissions: `/etc/dinomaly` 700, env file and secrets 600, YAML 640, owner `ubuntu`. Older copies
(`*.pre-auth`, `*.pre-projects`, `*.pre-datamove`, `*.pre-runner`, `*.pre-v1`, `platform.yaml.next`) sit beside them
and are **not read by anything** (rollback artefacts; listed in [13_DEAD_CODE_AND_UNUSED_COMPONENTS.md](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md)).

## 3. Layer 2 — Application settings (`platform.yaml`)

Shape defined by `Settings` ([config_loader.py:169-177](../backend/app/config_loader.py#L169-L177)). Production values
below are non-secret and were read from `/etc/dinomaly/platform.yaml` on 2026-11-08.

| Section | Keys (production value) | Consumed at |
|---|---|---|
| `paths` | `data_root: /dinomaly_data`, `state: /dinomaly_data/.platform`, `weights: /weights`, `host_proc: /host/proc`, `data_display_root: /data/dinomaly` | [main.py](../backend/app/main.py) (storage, GPU service, change feed), [project_scope.py:29](../backend/app/api/project_scope.py#L29) (preview cache), [worker_launcher.py:27](../backend/app/services/worker_launcher.py#L27) (weights) |
| `server` | `host: 0.0.0.0`, `port: 8000`, `tls_cert: ""`, `tls_key: ""`, `trusted_proxies: [172.30.91.0/24]` | [__main__.py:29-43](../backend/app/__main__.py#L29-L43) (uvicorn, `forwarded_allow_ips`) |
| `auth` | `session_max_age_days: 7`, `session_idle_days: 3`, `login_max_failures: 5`, `login_window_seconds: 300`, `secret_key_file: /run/secrets/dinomaly_session_secret` | [auth_service.py](../backend/app/services/auth_service.py) |
| `training.defaults` | `family dinov2reg`, `size small`, `total_iters 40000`, `batch_size 16`, `image_size 448`, `crop_size 392`, `dropout 0.4`, `loose_ratio 0.9`, `seed 1`, `workers 4`, `lc 2`, `input_mode rgb` | Train form defaults via API ([routes/training.py](../backend/app/api/routes/training.py)); validation in [training/execution/train.py](../training/execution/train.py) |
| `training.families` | `dinov2reg` (label DINOv2, patch 14, `dinov2reg_vit_{size}_14`); `dinov3` (label DINOv3, patch 16, `dinov3_vit_{size}_16`) | backbone name construction and patch-size checks |
| `training.sizes` / `input_modes` | `[small, base, large]` / `[auto, rgb, lab_a, hs, hsv]` | Train form options and validation |
| `gpu` | `minimum_free_mib: 3500`, `blocker_vram_mib: 512`, `queue_poll_seconds: 8` | [gpu_service.py](../backend/app/services/gpu_service.py), queue poller |
| `database` | `host: postgres`, `port: 5432`, `name: dinomaly`, `user: dinomaly`, `password_file: /run/secrets/dinomaly_db_password` | [engine.py](../backend/app/db/engine.py), [migrations/env.py](../backend/migrations/env.py) |
| `workers` | `mode: runner`, `heartbeat_timeout_seconds: 30`, `claim_timeout_seconds: 90`, `stop_wait_seconds: 20`, `runner_poll_seconds: 1` | [main.py](../backend/app/main.py), [worker_launcher.py](../backend/app/services/worker_launcher.py), [training/runner.py](../training/runner.py) |

Notes:

* Every key has at least one consumer — **no YAML key is declared but unused** (CODE VERIFIED, CFG-01).
* **The template differs from production on one important key:** [config/platform.example.yaml:76](../config/platform.example.yaml#L76)
  has `workers.mode: inline`, production uses `runner`. A new server copied from the template would run jobs inside the
  backend container (`inline`, CONFIGURED BUT UNUSED in production). Also `data_display_root` is `""` in the template.
* Configured but not working: the YAML offers DINOv3 sizes `small` and `large`, but both fail (small: weight size
  mismatch; large: weight file missing — ML-11). Only DINOv3 `base` loads. See [05_MACHINE_LEARNING_PIPELINE.md](05_MACHINE_LEARNING_PIPELINE.md).
* `input_mode: auto` is offered but behaves as RGB (see [05](05_MACHINE_LEARNING_PIPELINE.md)).
* A git-ignored `config/platform.yaml` used to exist in the working tree. It was a host-side config for terminal commands
  only (DB at `127.0.0.1:5432`, **unreachable** because production Postgres is not published; no `workers` section →
  `inline`) and was never mounted into any container. **Deleted 2026-11-08.** To run a CLI from a checkout, copy
  `config/platform.example.yaml` to `config/platform.yaml` or set `DINOMALY_CONFIG`.

## 4. Layer 3 — Secrets

| Secret | Host file | Container path | Used by | How to create |
|---|---|---|---|---|
| DB password | `/etc/dinomaly/db_password` (600) | `/run/secrets/dinomaly_db_password` | Postgres (`POSTGRES_PASSWORD_FILE`, first initialisation only), backend, runner, workers, Alembic | `openssl rand -base64 32 > /etc/dinomaly/db_password; chmod 600 …` |
| Session HMAC key | `/etc/dinomaly/session_secret` (600) | `/run/secrets/dinomaly_session_secret` | backend only (`auth.secret_key_file`, ≥ 32 chars) | `openssl rand -base64 48 > /etc/dinomaly/session_secret; chmod 600 …` |
| TLS private key | `/etc/dinomaly/tls/privkey.pem` | `/tls/privkey.pem` (proxy) | nginx | issued by certbot ([08](08_PRODUCTION_DEPLOYMENT.md)) |

* The Postgres image applies `POSTGRES_PASSWORD_FILE` only when the volume is empty. Changing the file later does not
  change the role's password; it must also be changed inside PostgreSQL (`ALTER ROLE`). (Standard behaviour of the
  official image; not exercised here.)
* Rotating the session secret invalidates every login session (stored hashes no longer match). CODE VERIFIED (HMAC keyed by it).
* The runner receives only the DB password secret ([compose.yaml:104](../deploy/compose.yaml#L104)).

## 5. Image, worker and build-time sources

| Source | Values | Where | Status |
|---|---|---|---|
| Dockerfile `ENV` | `DINOMALY_CONFIG=/config/platform.yaml`; `PATH=/opt/venv/bin:…`; `DEBIAN_FRONTEND`, `PYTHONDONTWRITEBYTECODE`, `PYTHONUNBUFFERED`, `PIP_NO_CACHE_DIR` | [Dockerfile.backend:4-7, 18, 31](../deploy/Dockerfile.backend#L4-L31) | VERIFIED |
| Compose `environment` | `MPLCONFIGDIR=/tmp/matplotlib`, `HOME=/tmp/home` (backend, runner) — needed because the root filesystem is read-only | [compose.yaml:62-64, 101-103](../deploy/compose.yaml#L62-L64) | VERIFIED |
| Postgres `environment` | `POSTGRES_USER`, `POSTGRES_DB` = `dinomaly`, `POSTGRES_PASSWORD_FILE` | [compose.yaml:33-36](../deploy/compose.yaml#L33-L36) | VERIFIED |
| Worker environment | `DINOMALY_WEIGHTS_DIR` (= `paths.weights`), `DINOMALY_CONFIG` (= YAML source), `DINOMALY_CHECKPOINT_ROOT`, `DINOMALY_EXPERIMENTS_ROOT` (= the job's project folders); merged as `{**os.environ, **launcher values}`, so launcher values win | [worker_launcher.py:25-39, 100](../backend/app/services/worker_launcher.py#L25-L39) | CODE VERIFIED |
| Evaluation overrides | `device: cuda`, `workers: 2`, `batch_size: 16`, `input_mode: auto` forced for evaluation workers | [training/execution/evaluate.py:12](../training/execution/evaluate.py#L12) | CODE VERIFIED |
| Vite | dev/preview proxy `/api` → `$DINOMALY_DEV_API` (default `https://127.0.0.1:8091` = **production**), `secure: false`; build `sourcemap: true` (source map shipped in production) | [vite.config.ts:6-28](../frontend/vite.config.ts#L6-L28) | build VERIFIED; dev proxy DEVELOPMENT ONLY |
| nginx | upstream `backend:8000`, body-size and timeout limits per location | [deploy/proxy/nginx.conf](../deploy/proxy/nginx.conf) | VERIFIED (identical inside the container); described in [08](08_PRODUCTION_DEPLOYMENT.md) |
| Test DB URL | `DINOMALY_TEST_DATABASE_URL` | [tests/backend/conftest.py:22](../tests/backend/conftest.py#L22) | DEVELOPMENT ONLY |

## 6. Settings table

`Required` = the platform does not start or a core feature fails without it. `Server-specific` = must be reviewed when
moving to another server.

| Setting | Current Source | Actual Usage | Default | Required | Server-Specific | Status |
|---|---|---|---|---|---|---|
| Compose project name | env `DINOMALY_PROJECT` | prefixes containers, network, volume (`dinomaly_pgdata`) | `dinomaly` | no | no | VERIFIED |
| Image tag | env `DINOMALY_IMAGE_TAG` | tag of backend, runner, proxy images | `local` (compose) | no | no | VERIFIED (`v3`; not in template) |
| Public bind / port | env `DINOMALY_BIND_ADDRESS`, `DINOMALY_PORT` | proxy port mapping `→ 8443` | `0.0.0.0` / `8091` | no | yes | VERIFIED |
| TLS folder | env `DINOMALY_TLS_HOST_PATH` | `/tls` in proxy | none (`:?`) | **yes** | yes | VERIFIED |
| YAML location (host) | env `DINOMALY_CONFIG_HOST_FILE` | mounted at `/config/platform.yaml` | none (`:?`) | **yes** | yes | VERIFIED |
| Secret file paths | env `DINOMALY_DB_PASSWORD_HOST_FILE`, `DINOMALY_SESSION_SECRET_HOST_FILE` | Compose secrets | none (`:?`) | **yes** | yes | VERIFIED |
| Data root (host) | env `DINOMALY_DATA_HOST_PATH` | mounted at `/dinomaly_data` | none (`:?`) | **yes** | yes | VERIFIED |
| Weights (host) | env `DINOMALY_WEIGHTS_HOST_PATH` | mounted read-only at `/weights` | none (`:?`) | **yes** | yes | VERIFIED |
| Container uid/gid | env `DINOMALY_UID`, `DINOMALY_GID` | `user:` of backend, runner, proxy; renewal script | `1000` | no | yes | VERIFIED |
| Network subnet | env `DINOMALY_NETWORK_SUBNET` | Compose network; must equal `server.trusted_proxies` | `172.30.91.0/24` | no | yes (if it collides) | VERIFIED |
| Resource limits | env `DINOMALY_{BACKEND,RUNNER}_{CPUS,MEMORY,PIDS}`, `DINOMALY_{POSTGRES,PROXY}_{CPUS,MEMORY}` | container limits | see [env vars](inventory/environment_variables.md) | no | yes | VERIFIED |
| Log rotation | env `DINOMALY_LOG_MAX_SIZE`, `_FILES` | json-file options | `20m` / `5` | no | no | VERIFIED |
| Config file path (container) | `DINOMALY_CONFIG` (Dockerfile ENV) | which YAML the app loads | `<repo>/config/platform.yaml` | no | no | VERIFIED |
| Data root (container) | YAML `paths.data_root` | all project folders | none | **yes** | no (keep `/dinomaly_data`) | VERIFIED |
| State folder | YAML `paths.state` | preview cache `views/` | none | yes | no | VERIFIED |
| Weights folder (container) | YAML `paths.weights` | → `DINOMALY_WEIGHTS_DIR` for workers | none | yes | no | VERIFIED |
| Host /proc | YAML `paths.host_proc` | identify foreign GPU processes | none | yes | no | VERIFIED |
| Displayed data path | YAML `paths.data_display_root` | text in the UI | none (may be `""`) | yes (key) | yes | VERIFIED |
| Backend bind | YAML `server.host`, `server.port` | uvicorn; port must stay 8000 (nginx upstream and healthcheck hardcode it) | none | yes | no | VERIFIED |
| Backend TLS | YAML `server.tls_cert`, `tls_key` | must stay empty behind the proxy (healthcheck is plain HTTP) | none | yes (key) | no | VERIFIED (empty) |
| Trusted proxies | YAML `server.trusted_proxies` | `forwarded_allow_ips` | none | yes | yes (= subnet) | VERIFIED |
| Session lifetime | YAML `auth.session_max_age_days`, `session_idle_days` | session expiry | none | yes | no | VERIFIED (7 / 3) |
| Login rate limit | YAML `auth.login_max_failures`, `login_window_seconds` | HTTP 429 after failures | none | yes | no | VERIFIED (5 / 300) |
| Session secret | YAML `auth.secret_key_file` → file | HMAC key for session hashes | none | **yes** | yes (generate new) | VERIFIED (value not read) |
| Training defaults and options | YAML `training.*` | Train form defaults, allowed backbones/sizes/modes | none | yes | no | VERIFIED; DINOv3 small/large offered but broken |
| GPU gating | YAML `gpu.minimum_free_mib`, `blocker_vram_mib`, `queue_poll_seconds` | launch checks, queue poll interval | none | yes | yes (GPU size) | VERIFIED |
| GPU memory tables | code ([training_memory.py](../backend/app/services/training_memory.py), [gpu_service.py:58-70](../backend/app/services/gpu_service.py#L58-L70)) | refuse settings that do not fit | V100-16GB measurements | yes | **yes** (re-measure on other GPUs) | CODE VERIFIED |
| Database connection | YAML `database.host/port/name/user` | SQLAlchemy URL | none | **yes** | no (Compose service name) | VERIFIED |
| DB password | YAML `database.password_file` → file | SQLAlchemy URL, Postgres init | none | **yes** | yes (generate new) | VERIFIED (value not read) |
| Worker mode | YAML `workers.mode` | `runner` = separate container claims jobs; `inline` = backend children | `inline` | no | no | VERIFIED (`runner`); `inline` CONFIGURED BUT UNUSED |
| Runner timings | YAML `workers.heartbeat_timeout_seconds`, `claim_timeout_seconds`, `stop_wait_seconds`, `runner_poll_seconds` | dead-runner detection, stop wait, poll | 30 / 90 / 20 / 1 | no | no | VERIFIED |
| Runner health file | env `DINOMALY_RUNNER_HEALTH_FILE` | liveness file; compose healthcheck hardcodes the same path | `/tmp/runner-alive` | no | no | CODE VERIFIED (never set) |
| Upload / timeout limits | code + nginx + frontend (three copies) | upload acceptance, proxy timeouts | see [hardcoded_values.md](inventory/hardcoded_values.md) | — | sizing | CODE VERIFIED |
| Dev API target | env `DINOMALY_DEV_API` | Vite dev/preview proxy | `https://127.0.0.1:8091` (production) | no | no | DEVELOPMENT ONLY |
| Test database | env `DINOMALY_TEST_DATABASE_URL` | pytest | `""` (DB tests skipped) | no | no | DEVELOPMENT ONLY |
| Legacy admin e-mail | env `DINOMALY_LEGACY_ADMIN_EMAIL` | migrations 0005/0008 on old installs | `admin@example.com` / `""` (inconsistent) | no | no | CODE VERIFIED (never set) |
| Cert renewal env file | env `DINOMALY_ENV_FILE`; unit var `DINOMALY_APP_DIR` | renewal script / repo systemd unit | `/etc/dinomaly/dashboard.docker.env` / none | no | yes | script VERIFIED; repo unit broken template |

## 7. What must change on another server

In short (full procedure: [09_REPRODUCTION_ON_NEW_SERVER.md](09_REPRODUCTION_ON_NEW_SERVER.md)):

1. Env file: host paths (TLS, data, weights, YAML, secrets), port, uid/gid, limits, `DINOMALY_IMAGE_TAG`.
2. YAML: copy from the template, **set `workers.mode: runner`**, set `data_display_root`, keep container paths
   (`/dinomaly_data`, `/weights`, `/host/proc`), keep `trusted_proxies` equal to the subnet.
3. New secrets (never copy them through the repository).
4. GPU memory tables if the GPU is not a V100-16GB.
5. Renewal unit paths/user (the repo unit is not installable as-is — see [08](08_PRODUCTION_DEPLOYMENT.md)).
