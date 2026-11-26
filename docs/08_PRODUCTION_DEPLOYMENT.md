# 08 · Production Deployment

What actually runs in production, how it is wired, and which deployment pieces exist but are not active.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Every runtime statement here comes from read-only inspection of the production host on 2026-11-08 (`docker ps/inspect`,
`systemctl`, `ss`, `nvidia-smi`, `openssl x509` on the public certificate, `psql SELECT`). Evidence IDs (PRD-, INF-, …)
refer to the [Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md). Status labels are defined
in the [README](README.md#status-labels). How to rebuild this on another machine is in
[09 · Reproduction on a new server](09_REPRODUCTION_ON_NEW_SERVER.md); day-to-day commands are in
[14 · Operations](14_OPERATIONS_AND_TROUBLESHOOTING.md).

## 1. Summary

The production server is also the development server: the repository checkout `/home/ubuntu/Dinomaly2_Lab` is the
Compose project directory. One Docker Compose project (`dinomaly`) runs four containers. Only one port is published
(**TCP 8091**, HTTPS). There is no host reverse proxy, no orchestrator, no CI/CD, no cloud service, no domain name and
no firewall at any layer (evidence PRD-01, INF-04, SEC-01, USR-01).

```mermaid
%% Production deployment as verified on 2026-11-08 (images v3 = git 3c53ae3 + uncommitted changes). Dashed = transient or inactive.
flowchart TB
  user["Browser (Internet)<br/>https://SERVER_IP:8091"]
  le["Let's Encrypt ACME<br/>(HTTP-01 validation)"]

  subgraph host["Host: Ubuntu 26.04 · 8 vCPU · 43 GiB RAM · 1x Tesla V100 16 GB · one 387 GB disk (99% used) · no host firewall"]
    direction TB
    timer["systemd dinomaly-cert-renew.timer<br/>03:00 / 15:00 ±30 min"]
    certbot["certbot/certbot:v5.8.0 container<br/>only while renewing · host :80 → 8080"]

    subgraph compose["Compose project 'dinomaly' · network dinomaly_platform 172.30.91.0/24"]
      direction TB
      proxy["proxy · dinomaly-proxy:v3<br/>nginx 1.28 + React build<br/>TLS :8443 · 0.5 CPU / 256 MiB"]
      backend["backend · dinomaly-backend:v3<br/>uvicorn FastAPI :8000 (1 process)<br/>API · queue poller · SSE<br/>4 CPU / 8 GiB · GPU visible (reporting)"]
      runner["runner · dinomaly-backend:v3<br/>python -m training.runner<br/>training / evaluation workers on GPU<br/>6 CPU / 24 GiB"]
      pg[("postgres · postgres:16.14-alpine<br/>PostgreSQL 16.14 :5432 (internal)<br/>1 CPU / 1 GiB")]
    end

    gpu["NVIDIA V100 16 GB<br/>driver 580 · Container Toolkit 1.19.1<br/>also used by non-platform processes"]
    etc["/etc/dinomaly<br/>dashboard.docker.env · platform.yaml<br/>db_password · session_secret · tls/"]
    data["/data/dinomaly → /dinomaly_data (rw)<br/>datasets · checkpoints · experiments<br/>evaluations · yolo_models · .platform"]
    weights["/home/ubuntu/Dinomaly2/.../backbones/weights<br/>→ /weights (ro)"]
    vol[("Docker volume dinomaly_pgdata")]
    backups["/home/ubuntu/backups/*.dump<br/>manual, same disk"]
  end

  user -- "HTTPS :8091 → :8443" --> proxy
  proxy -- "HTTP /api/* (incl. SSE /api/events)" --> backend
  backend -- "SQL" --> pg
  runner -- "SQL: claim jobs FOR UPDATE SKIP LOCKED,<br/>heartbeats, results" --> pg
  runner -- "CUDA" --> gpu
  backend -. "nvidia-smi report only" .-> gpu
  pg --- vol
  backend --- data
  runner --- data
  backend --- weights
  runner --- weights
  etc -. "YAML + secrets (ro)" .-> backend
  etc -. "YAML + DB secret (ro)" .-> runner
  etc -. "TLS (ro)" .-> proxy
  timer -. "runs deploy/renew-dinomaly-cert.sh" .-> certbot
  le -. "HTTP :80" .-> certbot
  certbot -. "on renewal: compose restart proxy" .-> proxy
  pg -. "pg_dump before deploys" .-> backups
```

Source: [diagrams/production_deployment.mmd](diagrams/production_deployment.mmd). The logical (code-level) view is in
[04 · System architecture](04_SYSTEM_ARCHITECTURE.md).

## 2. Host

| Item | Production value | Status |
|---|---|---|
| Operating system | Ubuntu 26.04 LTS | VERIFIED |
| CPU / RAM | 8 vCPU / 43 GiB | VERIFIED |
| Disk | one filesystem `/dev/sda1`, 387 GB, **99 % used (about 6 GB free)**. OS, Docker images, the Postgres volume, the data root and the backups all share it | VERIFIED — critical risk, see [10](10_SECURITY_AND_TECHNICAL_DEBT.md) |
| GPU | 1 × Tesla V100-PCIE-16GB, driver 580.178.04 | VERIFIED |
| GPU sharing | the GPU is also used by processes outside the platform (e.g. a YOLO Python process, ~0.5 GB, on 2026-11-08). The platform's GPU guard treats outside processes above `gpu.blocker_vram_mib` (512 MiB in the live YAML) as blockers | VERIFIED (INF-03) |
| Docker Engine / Compose / buildx | 29.1.3 / v5.3.0 (plugin) / 0.30.1 | VERIFIED |
| NVIDIA Container Toolkit | 1.19.1 (GPU passed with Compose `deploy.resources.reservations.devices`) | VERIFIED |
| Other workloads | other, unrelated Compose projects share CPU, RAM, disk and GPU | VERIFIED (out of scope) |
| Host user | `ubuntu` (uid/gid 1000) owns the data root and is the uid the containers run as | VERIFIED |

## 3. Containers

All four services declared in [deploy/compose.yaml](../deploy/compose.yaml) run and are healthy. No declared service is
stopped, and no undeclared Dinomaly service runs in the project (evidence PRD-01). Full per-service details
(mounts, environment, commands) are in [inventory/docker_services.md](inventory/docker_services.md).

| Service | Image (2026-11-08) | Role | Limits | Status |
|---|---|---|---|---|
| `proxy` | `dinomaly-proxy:v3` (`d7743d97`, built 2026-11-08 from [Dockerfile.frontend](../deploy/Dockerfile.frontend)) | nginx: TLS, React build, `/api` forwarding | 0.5 CPU / 256 MiB | VERIFIED |
| `backend` | `dinomaly-backend:v3` (`0c25c631`, 2026-11-08: a thin layer on `v1` (`22ba747b`), see [14](14_OPERATIONS_AND_TROUBLESHOOTING.md)) | FastAPI API, queue poller, live-update hub; only **schedules** jobs | 4 CPU / 8 GiB / 4096 pids | VERIFIED |
| `runner` | `dinomaly-backend:v3` (same image), entrypoint `python -m training.runner` | claims jobs from PostgreSQL and runs training/evaluation/visualisation worker processes on the GPU | 6 CPU / 24 GiB / 4096 pids | VERIFIED |
| `postgres` | `postgres:16.14-alpine` in compose ([compose.yaml:31](../deploy/compose.yaml#L31)); the running container still shows the old name `postgres:16-alpine`, same image id `57c72fd2`, PostgreSQL 16.14 | the only database | 1 CPU / 1 GiB | VERIFIED (PRD-15) |

**Image tags.** Since 2026-11-08 the three application containers use an explicit tag, set by
`DINOMALY_IMAGE_TAG=v3` in `/etc/dinomaly/dashboard.docker.env` ([compose.yaml:57](../deploy/compose.yaml#L57),
[:95](../deploy/compose.yaml#L95), [:139](../deploy/compose.yaml#L139); default `local` when unset). The tag was `v1` (build of commit `3c53ae3`) from 2026-11-08 03:3x UTC and was `v2` from
2026-11-08 17:1x UTC and is `v3` since 2026-11-08 19:5x UTC. Evidence PRD-14.

**History — runner drift (2026-10-27 → 2026-11-08).** Backend and runner share an image tag, but a container keeps the
image it was created from. Deploys done during trainings recreated only backend and proxy, so the runner kept running
the 2026-10-27 image `pre-results-badges` while backend and UI were newer. Effect: visualisations had no confusion
matrix and no per-category thresholds. It was fixed on 2026-11-08 by recreating the runner on `v1` (and again on `v2` and `v3`). **Lesson:** every
deploy that changes worker code must also recreate the runner once it is idle (evidence PRD-04, PRD-14).

### 3.1 Hardening and runtime settings

| Property | backend | runner | proxy | postgres |
|---|---|---|---|---|
| User | 1000:1000 | 1000:1000 | 1000:1000 | image default |
| Read-only root FS, `cap_drop: ALL`, `no-new-privileges`, `init` | yes ([x-hardening, compose.yaml:20-26](../deploy/compose.yaml#L20-L26)) | yes | yes | no |
| `/tmp` tmpfs | 512 MiB, noexec | 512 MiB, noexec | 64 MiB, noexec | — |
| `shm_size` | 1 GiB | 1 GiB | default | default |
| GPU reservation | 1 × nvidia ([compose.yaml:85-89](../deploy/compose.yaml#L85-L89)) | 1 × nvidia ([compose.yaml:128-132](../deploy/compose.yaml#L128-L132)) | — | — |
| Restart policy | `unless-stopped` | `unless-stopped` | `unless-stopped` | `unless-stopped` |
| Extra env | `HOME=/tmp/home`, `MPLCONFIGDIR=/tmp/matplotlib`, image `DINOMALY_CONFIG=/config/platform.yaml` | same | — | `POSTGRES_USER/DB=dinomaly`, password from a secret file |

The backend has a GPU only to report GPU state (nvidia-smi panel) and run launch checks; with `workers.mode: runner`
(live `/etc/dinomaly/platform.yaml`) no model runs in the backend ([compose.yaml:76-78](../deploy/compose.yaml#L76-L78)).

## 4. Reverse proxy (nginx in the `proxy` container)

nginx runs **only inside the proxy container**. It is not installed on the host. The configuration in the container is
byte-identical to [deploy/proxy/nginx.conf](../deploy/proxy/nginx.conf) (evidence PRD-06, INF-04).

| Location | Behaviour | Source |
|---|---|---|
| `listen 8443 ssl; http2 on` | TLS 1.2/1.3 with `/tls/fullchain.pem`, `/tls/privkey.pem` | [nginx.conf:22-26](../deploy/proxy/nginx.conf#L22-L26) |
| security headers | HSTS, nosniff, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, CSP `default-src 'self'` | [nginx.conf:28-32](../deploy/proxy/nginx.conf#L28-L32) |
| `upstream backend` | `backend:8000`, name resolved once when nginx starts | [nginx.conf:19](../deploy/proxy/nginx.conf#L19) |
| upload file route `^/api/datasets/upload/<16 hex>/file$` | bodies up to 4 GB, streamed (no request buffering), 900 s timeouts | [nginx.conf:37-48](../deploy/proxy/nginx.conf#L37-L48) |
| `= /api/events` (server-sent events) | no buffering, 1 h read/send timeout (backend heartbeat every 20 s) | [nginx.conf:52-63](../deploy/proxy/nginx.conf#L52-L63) |
| `= /api/checkpoints/download` | no buffering, 900 s | [nginx.conf:67-76](../deploy/proxy/nginx.conf#L67-L76) |
| `^/api/(split|datasets/(clone|convert|merge))$` | 900 s read timeout, 1 MB body | [nginx.conf:80-87](../deploy/proxy/nginx.conf#L80-L87) |
| `/api/` | 300 s read timeout, **1 MB** body limit; sets `Host`, `X-Forwarded-Proto https`, `X-Forwarded-For` | [nginx.conf:89-98](../deploy/proxy/nginx.conf#L89-L98) |
| `/assets/` | static, `Cache-Control: immutable` (hashed file names) | [nginx.conf:101-107](../deploy/proxy/nginx.conf#L101-L107) |
| `/` | single-page app fallback `try_files $uri /index.html`, `no-store` | [nginx.conf:110-119](../deploy/proxy/nginx.conf#L110-L119) |

The backend trusts `X-Forwarded-*` only from `server.trusted_proxies` (live value: the Compose subnet), passed to uvicorn
as `forwarded_allow_ips` ([backend/app/\_\_main\_\_.py:34-43](../backend/app/__main__.py#L34-L43)).

Known limit: large `/api/visualization-image` responses are buffered to the proxy's 64 MiB `/tmp` (warnings in the proxy
log on 2026-11-04). VERIFIED, minor.

## 5. Ports and network

| Port | Where | Exposure | Status |
|---|---|---|---|
| 8091/tcp → proxy 8443 | `${DINOMALY_BIND_ADDRESS:-0.0.0.0}:${DINOMALY_PORT:-8091}:8443` ([compose.yaml:144](../deploy/compose.yaml#L144)) | **Internet** (no ufw, iptables INPUT ACCEPT, no provider firewall) | VERIFIED (SEC-01, USR-01) |
| 80/tcp | only while the certbot container renews (host 80 → container 8080) | Internet, a few seconds twice a day | VERIFIED (transient) |
| 8000/tcp | backend, inside the Compose network only | not published | VERIFIED |
| 5432/tcp | postgres, inside the Compose network only | not published | VERIFIED |

Network: Compose bridge `dinomaly_platform`, subnet **172.30.91.0/24** ([compose.yaml:157-163](../deploy/compose.yaml#L157-L163)),
which must equal `server.trusted_proxies` in the platform YAML. Containers reach each other by service name.

## 6. Storage mounts and volume

| Host | Container | Mode | Used by |
|---|---|---|---|
| `/etc/dinomaly/platform.yaml` | `/config/platform.yaml` | ro | backend, runner |
| `/etc/dinomaly/db_password` | `/run/secrets/dinomaly_db_password` (Compose secret) | ro | postgres, backend, runner |
| `/etc/dinomaly/session_secret` | `/run/secrets/dinomaly_session_secret` (Compose secret) | ro | backend only |
| `/data/dinomaly` | `/dinomaly_data` | **rw** | backend, runner |
| `/home/ubuntu/Dinomaly2_Lab/dinomaly_core/backbones/weights` (this repository, git-ignored) | `/weights` | ro | backend, runner |
| `/proc` | `/host/proc` | ro | backend, runner (describe host GPU processes) |
| `/etc/dinomaly/tls` | `/tls` | ro | proxy |
| Docker volume `dinomaly_pgdata` | `/var/lib/postgresql/data` | rw | postgres |

What lives where inside the data root, path rules and backups: [06 · Database and storage](06_DATABASE_AND_STORAGE.md).
Important for moving the platform: the database stores **container paths** (`/dinomaly_data/...`), so the data root must
be mounted at `/dinomaly_data` on any server.

## 7. Configuration sources in production

| File | Read by | Notes |
|---|---|---|
| `/etc/dinomaly/dashboard.docker.env` (mode 600) | Docker Compose only (`--env-file`) | host paths, port, uid/gid, subnet, limits, secret file paths, `DINOMALY_IMAGE_TAG=v3`. No variable from it reaches the application |
| `/etc/dinomaly/platform.yaml` (mode 640) | backend and runner (`DINOMALY_CONFIG=/config/platform.yaml`) | all application settings; `workers.mode: runner` |
| `/etc/dinomaly/db_password`, `/etc/dinomaly/session_secret` (mode 600) | Compose secrets | never printed, never in git |

Every setting and its default: [07 · Configuration](07_CONFIGURATION_AND_ENVIRONMENT.md).

## 8. TLS

| Item | Value | Status |
|---|---|---|
| Certificate | Let's Encrypt, **IP-address certificate** for `<SERVER_IP>` (no domain exists), profile `shortlived` (about 6 days). On 2026-11-08 valid until 2026-11-11 | VERIFIED (INF-05) |
| ACME state | `/etc/dinomaly/tls/letsencrypt/` (standalone authenticator, HTTP-01 on port 8080 inside the certbot container); `fullchain.pem`/`privkey.pem` in `/etc/dinomaly/tls` link into it | VERIFIED |
| Renewal script | [deploy/renew-dinomaly-cert.sh](../deploy/renew-dinomaly-cert.sh): runs `certbot/certbot:v5.8.0 renew --preferred-profile shortlived` with host port 80 → 8080; when a certificate changed, runs `docker compose … restart proxy` ([:22-40](../deploy/renew-dinomaly-cert.sh#L22-L40)) | VERIFIED |
| Timer | `/etc/systemd/system/dinomaly-cert-renew.timer`, `OnCalendar=*-*-* 03,15:00:00`, `RandomizedDelaySec=30m`, enabled; last run 2026-11-08 03:00 | VERIFIED |
| Installed service unit | `/etc/systemd/system/dinomaly-cert-renew.service`: `User=ubuntu`, `WorkingDirectory=/home/ubuntu/Dinomaly2_Lab`, `ExecStart=/home/ubuntu/Dinomaly2_Lab/deploy/renew-dinomaly-cert.sh`, no `EnvironmentFile` | VERIFIED |
| Repository unit | [deploy/dinomaly-cert-renew.service](../deploy/dinomaly-cert-renew.service) uses `EnvironmentFile=/etc/dinomaly-dashboard.env` (does not exist) and `${DINOMALY_APP_DIR}` in `WorkingDirectory`/`ExecStart`; it cannot be installed as is | CONFIGURED BUT UNUSED (template; INF-06) |

Dependency: renewal needs inbound TCP 80 from the Internet every few days. A failed renewal shows as a browser
certificate error within days.

## 9. External services

At runtime the platform calls **no external service**. The only outside contact is Let's Encrypt during certificate
renewal. Builds need Docker Hub, PyPI, the PyTorch package index and npm. Not used: cloud services, object storage, an
external database, monitoring/log shipping, email/SMTP (evidence TECHNOLOGY_INVENTORY). Whether ultralytics (YOLO) tries
any network call when it loads a model is **UNVERIFIED**.

## 10. Startup, health checks, restart behaviour, logs

**Startup order** (Compose `depends_on`): `postgres` healthy → `backend` and `runner` start → `backend` healthy → `proxy`
starts. Containers come back after a host reboot through Docker's `unless-stopped` policy; systemd does not manage
them. **Migrations are never run at startup**; they are a manual step (see [06](06_DATABASE_AND_STORAGE.md)).

| Service | Health check | Source |
|---|---|---|
| postgres | `pg_isready -U dinomaly -d dinomaly`, every 10 s, 10 retries | [compose.yaml:41-45](../deploy/compose.yaml#L41-L45) |
| backend | `GET http://127.0.0.1:8000/api/health/ready` every 30 s (plain HTTP — the backend must not use TLS itself) | [Dockerfile.backend:33-34](../deploy/Dockerfile.backend#L33-L34) |
| runner | the file `/tmp/runner-alive` must have been touched in the last 30 s | [compose.yaml:115-120](../deploy/compose.yaml#L115-L120) |
| proxy | `wget https://127.0.0.1:8443/login` every 30 s | [Dockerfile.frontend:13-14](../deploy/Dockerfile.frontend#L13-L14) |

`/api/health/ready` returns 200 `{"status":"ready","checks":{"database":"ok","data_root":"ok"}}` or 503
([backend/app/api/routes/health.py:18-33](../backend/app/api/routes/health.py#L18-L33)); `/api/health/live` always
returns `{"status":"ok"}`. Both are public routes.

**Job resilience** ([deploy/README.md:146-169](../deploy/README.md#L146-L169)): the runner reports a heartbeat every
second; a job whose runner is silent for 30 s is taken as dead, a job nobody claims fails after 90 s, and jobs of a
restarted runner are recorded failed. Restarting the backend does not stop jobs; restarting the runner does.

**Logs:** container stdout/stderr use the json-file driver with rotation 20 MB × 5 per container
([compose.yaml:13-18](../deploy/compose.yaml#L13-L18)). Training and evaluation logs are files in the data root
(`train.log` in the experiment folder, `test.log` in the evaluation folder). There is no log shipping or monitoring
beyond Docker health checks.

## 11. Status of every infrastructure technology

| Technology | Status | Note |
|---|---|---|
| Docker Engine + Compose project `dinomaly` | VERIFIED | 4/4 services running |
| nginx in the proxy container | VERIFIED | only reverse proxy |
| uvicorn (1 process) | VERIFIED | no Gunicorn |
| PostgreSQL 16.14 container | VERIFIED | |
| Runner service (`workers.mode: runner`) | VERIFIED | |
| NVIDIA GPU via Container Toolkit | VERIFIED | backend: reporting only |
| Let's Encrypt + certbot container + systemd timer | VERIFIED | installed unit is a hand-adapted copy |
| Docker restart policy | VERIFIED | brings containers back after reboot |
| json-file log rotation | VERIFIED | |
| Manual `pg_dump` backups | VERIFIED (manual only, same disk) | no schedule, no off-site copy |

A complete per-file table is in [inventory/infrastructure_usage.md](inventory/infrastructure_usage.md).

## 12. Present on the host or in the repository but NOT active production infrastructure

| Item | Status | Evidence |
|---|---|---|
| nginx / Apache / Caddy / Traefik / HAProxy / Cloudflare tunnel on the host | not installed | INF-04 |
| Firewall (ufw, cloud security group) | none | SEC-01, USR-01 |
| Repository systemd unit `deploy/dinomaly-cert-renew.service` | CONFIGURED BUT UNUSED (broken template) | INF-06 |
| `workers.mode: inline` (jobs inside the backend) | CONFIGURED BUT UNUSED — supported fallback; it is the default in [config/platform.example.yaml:75-76](../config/platform.example.yaml#L75-L76) | live YAML |
| GPU reservation for the backend | configured, used only for reporting | compose L76-89 |
| `dinomaly-projects-test-pg` (127.0.0.1:5436) | DEVELOPMENT ONLY — throwaway DB for `tests/backend` | INF-07 |
| `dinomaly-ui-rehearsal-pg` (127.0.0.1:5438) | DEVELOPMENT ONLY — orphaned rehearsal DB | INF-07 |
| Rollback images `dinomaly-backend:pre-*`, `dinomaly-proxy:pre-*` (28 tags) and the `:local` tags | **Removed** 2026-11-08 03:20 UTC by the owner (unused); `:v1`, `:v2` and `:v3` remain | INF-07, PRD-14 |
| `/etc/dinomaly/*.pre-*`, `platform.yaml.next` | LEGACY (configuration backups from earlier deploys) | listing |
| `config/platform.yaml` in the checkout | REMOVED 2026-11-08 (was a terminal/CLI config whose DB address was not reachable from the host; production never used it) | CFG-03 |
| Cron, supervisord, PM2, Kubernetes/Swarm, CI/CD, monitoring | not used | INF-04, INF-08, INF-10 |

More on unused components: [13 · Dead code and unused components](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md).

## 13. Deploying a new version (procedure adopted 2026-11-08)

Rules: **never stop a running training**; take a database dump before every deploy; use an explicit image tag, never the
floating `local`; keep the previous tag for rollback. The step-by-step commands are in
[14 · Operations § Deploying a new version](14_OPERATIONS_AND_TROUBLESHOOTING.md#4-deploying-a-new-version).
