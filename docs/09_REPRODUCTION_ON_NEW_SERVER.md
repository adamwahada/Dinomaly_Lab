# 09 · Reproduction on a New Server

Step-by-step guide to install the platform on another server, empty or with the data moved from the current server.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

The steps follow the current production setup ([08](08_PRODUCTION_DEPLOYMENT.md)) and the runbook
[deploy/README.md](../deploy/README.md). Every setting is explained in [07 · Configuration](07_CONFIGURATION_AND_ENVIRONMENT.md);
this guide only says which values to set. Placeholders look like `<THIS>`.

> **Verification status.** No fresh-server installation and no full rebuild from scratch were done during this
> documentation work. The commands come from the repository, the runbook and the running production system; steps not
> exercised end to end are marked **NEEDS VERIFICATION**. See [§17](#17-what-is-not-verified).

## 1. Hardware requirements

| Resource | Minimum / reference | Why |
|---|---|---|
| GPU | one NVIDIA GPU with a CUDA 12.8-capable driver. Reference: Tesla V100 16 GB | training and evaluation run only on `cuda`. The GPU memory tables are measured on the V100 ([§16](#16-troubleshooting-and-gpu-memory-tables)) |
| GPU memory | 16 GB is enough for ViT-base at 560 px up to batch 8; batch 16 needs more | the launch guard refuses settings that do not fit |
| CPU / RAM | reference 8 vCPU / 43 GiB. Default container limits add up to 11.5 CPU / 33.3 GiB (runner 6 CPU / 24 GiB) | limits can be lowered in the env file; the runner needs memory for data loaders |
| Disk | at least ≈ 60 GB plus growth: backend image ≈ 22 GB, data ≈ 28 GB today (≈ 1 GB per checkpoint), weights 1.9 GB, build cache. Uploads are refused when less than 6 GiB would remain free ([upload_service.py:60](../backend/app/services/upload_service.py#L60)) | production is at 99 % — plan much more |
| Network | inbound TCP `<PORT>` (8091 in production) for users and TCP 80 for certificate renewal; outbound Internet for the build (Docker Hub, PyPI, PyTorch index, npm) and for Let's Encrypt | |

## 2. Operating system

Production runs **Ubuntu 26.04 LTS**. Any Linux with Docker Engine and the NVIDIA Container Toolkit should work, but
only Ubuntu 26.04 was observed (other distributions: UNVERIFIED). The application runs entirely in containers, so the
host needs no Python, Node or PostgreSQL.

## 3. Software prerequisites

| Software | Production version | Check |
|---|---|---|
| Docker Engine | 29.1.3 | `docker version` |
| Docker Compose plugin (v2 syntax) | v5.3.0 | `docker compose version` |
| docker buildx | 0.30.1 | `docker buildx version` |
| NVIDIA driver (CUDA 12.8 capable) | 580.178.04 | `nvidia-smi` |
| NVIDIA Container Toolkit | 1.19.1 | `nvidia-ctk --version` |
| systemd | — | only for the certificate timer |
| git, openssl, rsync | — | checkout, secrets, data copy |

Install Docker and the NVIDIA Container Toolkit with their vendors' instructions for your distribution, then check that a
container sees the GPU, for example `docker run --rm --gpus all nvidia/cuda:12.8.1-cudnn-runtime-ubuntu24.04 nvidia-smi`.

## 4. System packages and users

- An account that owns the data and runs `docker compose` (production: `ubuntu`, uid/gid 1000). The containers run with
  this uid/gid (`DINOMALY_UID`, `DINOMALY_GID`), so it must own the data root.
- That account in the `docker` group.
- Optional, when several terminal users share the data: a group (production: `dinomaly`), data root mode `2775` and a
  default ACL `g:dinomaly:rwx` ([deploy/README.md:54-66](../deploy/README.md#L54-L66)). Needs the `acl` package.

## 5. GPU and driver

- Driver must support CUDA 12.8 (the backend image is `nvidia/cuda:12.8.1-cudnn-runtime-ubuntu24.04`, PyTorch
  2.9.0+cu128).
- Compose asks for one GPU for `backend` and `runner` (`driver: nvidia, count: 1`). With several GPUs, Docker gives the
  first one; the code always uses device `cuda` (one GPU). Multi-GPU use is not supported.
- If other programs use the same GPU, the platform's guard treats processes above `gpu.blocker_vram_mib` as blockers.

## 6. Directory structure

| Host path (production) | Your value | Content | Mounted at |
|---|---|---|---|
| `/home/ubuntu/Dinomaly2_Lab` | `<APP_DIR>` | git checkout (Compose project directory) | — |
| `/etc/dinomaly/` (mode 700) | same recommended | env file, YAML, secrets, `tls/` | various |
| `/data/dinomaly` | `<DATA_ROOT>` | all client/project data | **`/dinomaly_data`** (fixed) |
| `/home/ubuntu/Dinomaly2_Lab/dinomaly_core/backbones/weights` | `<WEIGHTS_DIR>` (choose a dedicated folder, e.g. `/data/dinomaly-weights`) | backbone weight files | `/weights` (ro) |
| `/home/ubuntu/backups` | `<BACKUP_DIR>` (ideally another disk or machine) | database dumps | — |

The weights folder in production is this repository's git-ignored `dinomaly_core/backbones/weights` (since 2026-11-09); on a new server give it its own folder.

## 7. Storage preparation

```sh
git clone <REPOSITORY_URL> <APP_DIR>            # production remote: GitHub adamwahada/Dinomaly_Lab
cd <APP_DIR> && git checkout 3c53ae3            # base commit of the images (v3 = this commit + uncommitted changes; commit them first and use that commit)

sudo install -d -o <APP_USER> -g <APP_GROUP> -m 2775 <DATA_ROOT>
sudo install -d -o <APP_USER> -g <APP_GROUP> -m 755 <WEIGHTS_DIR>
# optional shared group (see §4):
sudo setfacl -d -m g:<APP_GROUP>:rwx <DATA_ROOT>
```

Copy the backbone weights into `<WEIGHTS_DIR>` with **exactly these names** (expected by
[dinomaly_core/models/vit_encoder.py](../dinomaly_core/models/vit_encoder.py)):

| File | Needed for | Status |
|---|---|---|
| `dinov2_vits14_reg4_pretrain.pth` | DINOv2-reg small | used (1 production checkpoint) |
| `dinov2_vitb14_reg4_pretrain.pth` | DINOv2-reg base | used (all other production checkpoints) |
| `dinov2_vitl14_reg4_pretrain.pth` | DINOv2-reg large | present, never trained |
| `dinov3_vitb16_pretrain_lvd1689m-73cec8be.pth` (production: symlink to `dinov3_vitb16_pretrain.pth`) | DINOv3 base | works, never trained |

DINOv3 small and large do not work (small fails to load, the large file does not exist; evidence ML-11) — see
[05 · ML pipeline](05_MACHINE_LEARNING_PIPELINE.md). The weights mount is read-only; a missing DINOv2 file makes the code
try to download it into the read-only folder, which fails.

## 8. Environment configuration

```sh
sudo install -d -o "$USER" -g "$USER" -m 700 /etc/dinomaly
cp deploy/dashboard.docker.env.example /etc/dinomaly/dashboard.docker.env
cp config/platform.example.yaml        /etc/dinomaly/platform.yaml
chmod 600 /etc/dinomaly/dashboard.docker.env; chmod 640 /etc/dinomaly/platform.yaml
(umask 077; openssl rand -base64 32 > /etc/dinomaly/db_password)
(umask 077; openssl rand -base64 48 > /etc/dinomaly/session_secret)
```

Edit `/etc/dinomaly/dashboard.docker.env` (Compose only; full list in [07](07_CONFIGURATION_AND_ENVIRONMENT.md)):

| Variable | Set to |
|---|---|
| `DINOMALY_TLS_HOST_PATH` | `/etc/dinomaly/tls` |
| `DINOMALY_DATA_HOST_PATH` | `<DATA_ROOT>` |
| `DINOMALY_WEIGHTS_HOST_PATH` | `<WEIGHTS_DIR>` |
| `DINOMALY_PORT`, `DINOMALY_BIND_ADDRESS` | `<PORT>` (8091), `0.0.0.0` or a specific address |
| `DINOMALY_UID`, `DINOMALY_GID` | uid/gid of `<APP_USER>` |
| `DINOMALY_NETWORK_SUBNET` | a free /24 (production `172.30.91.0/24`) — must equal `server.trusted_proxies` |
| `DINOMALY_*_CPUS`, `*_MEMORY`, `*_PIDS` | production: backend 4 / 8g, runner 6 / 24g, postgres 1 / 1g, proxy 0.5 / 256m |
| `DINOMALY_IMAGE_TAG` | **add this line** (not in the example): `DINOMALY_IMAGE_TAG=v3` |

Edit `/etc/dinomaly/platform.yaml` (application; keys are validated, unknown keys are refused):

| Key | Set to |
|---|---|
| `paths.data_root`, `paths.state`, `paths.weights`, `paths.host_proc` | keep the container paths `/dinomaly_data`, `/dinomaly_data/.platform`, `/weights`, `/host/proc` |
| `paths.data_display_root` | `<DATA_ROOT>` (only shown in the UI) |
| `server.host` / `server.port` | keep `0.0.0.0` / `8000` |
| `server.tls_cert` / `server.tls_key` | keep **empty** (TLS is in the proxy; the backend health check uses plain HTTP) |
| `server.trusted_proxies` | `[<SUBNET>]`, same as `DINOMALY_NETWORK_SUBNET` |
| `database.host` / `port` / `name` / `user` | `postgres` / `5432` / `dinomaly` / `dinomaly` |
| `database.password_file` | `/run/secrets/dinomaly_db_password` |
| `auth.secret_key_file` | `/run/secrets/dinomaly_session_secret` |
| `workers.mode` | **`runner`** (the example says `inline`; production uses `runner`) |
| `gpu.blocker_vram_mib` | production 512 |

## 9. Database setup

Fresh installation (no data to move):

```sh
cd <APP_DIR>
DC="docker compose --env-file /etc/dinomaly/dashboard.docker.env -f deploy/compose.yaml"
$DC build                                   # §11
$DC up -d postgres
$DC run --rm --entrypoint alembic backend -c backend/alembic.ini upgrade head     # schema 0013
$DC run --rm --entrypoint python backend -m backend.cli.manage_users add <ADMIN_EMAIL> --admin
```

`manage_users add` creates the account with a temporary password that must be changed at first login. Migrations never
run automatically. Schema details: [06](06_DATABASE_AND_STORAGE.md), [inventory/database_schema.md](inventory/database_schema.md).

## 10. Data migration (moving from the current server)

Instead of §9's migration and first admin, restore the production database and copy the data root. See the
[migration checklist](#migration-checklist) for the order.

```sh
# On the CURRENT server: dump (custom format, as the existing pre-deploy dumps)
cd /home/ubuntu/Dinomaly2_Lab
DC="docker compose --env-file /etc/dinomaly/dashboard.docker.env -f deploy/compose.yaml"
$DC exec -T postgres pg_dump -U dinomaly -d dinomaly -Fc > <BACKUP_DIR>/dinomaly-db-move-$(date -u +%Y%m%d-%H%M%S).dump

# Copy data root (keeps hard links, ACLs, extended attributes, symlinks) and weights
rsync -aHAX --info=progress2 /data/dinomaly/ <NEW_HOST>:<DATA_ROOT>/
rsync -aHAX /home/ubuntu/Dinomaly2_Lab/dinomaly_core/backbones/weights/ <NEW_HOST>:<WEIGHTS_DIR>/
scp <BACKUP_DIR>/dinomaly-db-move-*.dump <NEW_HOST>:<BACKUP_DIR>/

# On the NEW server, after §8 and §11, into the empty database created by the postgres container:
$DC up -d postgres
$DC exec -T postgres pg_restore -U dinomaly -d dinomaly --no-owner < <BACKUP_DIR>/dinomaly-db-move-<STAMP>.dump
$DC run --rm --entrypoint alembic backend -c backend/alembic.ini current    # expect 0013 (head)
```

Rules:

- The database stores **container paths** (`/dinomaly_data/...`). Keep the container mount point `/dinomaly_data`;
  the host path can be anything (evidence DB-06).
- The dump already contains `alembic_version`; do not run `upgrade head` on top unless the checked-out code is newer.
- Accounts, sessions and settings come with the dump. Login sessions are hashed with the session secret: a new
  `session_secret` signs every user out (expected); copying the old one keeps them signed in.
- Restore with `pg_restore` into the empty `dinomaly` database is **NEEDS VERIFICATION** (never rehearsed on another
  host; production dumps were only taken, not restored).
- Do not copy `/home/ubuntu/backups/dinomaly-data-pre-projects-20261023-0257/` (old hard-link copy) unless wanted.

## 11. Application build

```sh
cd <APP_DIR>
grep -q '^DINOMALY_IMAGE_TAG=' /etc/dinomaly/dashboard.docker.env || echo 'DINOMALY_IMAGE_TAG=v3' >> /etc/dinomaly/dashboard.docker.env
$DC build            # builds dinomaly-backend:v3 (used by backend and runner) and dinomaly-proxy:v3
```

Build facts ([Dockerfile.backend](../deploy/Dockerfile.backend), [Dockerfile.frontend](../deploy/Dockerfile.frontend)):

- The backend build **fails on purpose** unless Ubuntu 24.04's `python3` is exactly 3.12.3 ([Dockerfile.backend:15-16](../deploy/Dockerfile.backend#L15-L16)).
  If Ubuntu publishes a newer 3.12.x, the build stops. Alternative: copy the production images instead of rebuilding:

  ```sh
  # current server
  docker save dinomaly-backend:v3 dinomaly-proxy:v3 | gzip > <BACKUP_DIR>/dinomaly-images-v3.tar.gz
  # new server
  gunzip -c <BACKUP_DIR>/dinomaly-images-v3.tar.gz | docker load
  ```

  (≈ 22 GB uncompressed; check free disk first.)
- `requirements.txt` installs PyTorch 2.9.0+cu128 from the PyTorch index and about 62 packages production does not use
  ([11](11_DEPENDENCIES_AND_TECH_STACK.md)). Removing them is untested.
- The proxy build runs `npm ci`, `tsc --noEmit`, `vite build` (Node 24.21.0).

## 12. Deployment

```sh
$DC up -d
$DC ps          # postgres, backend, runner, proxy: all "healthy" (runner after up to ~60 s)
```

Start order is automatic: postgres healthy → backend + runner → backend healthy → proxy.

## 13. Networking

- Only `<PORT>` (proxy) is published. Postgres (5432) and backend (8000) stay inside the Compose network.
- TCP 80 must be reachable from the Internet while the renewal runs (Let's Encrypt HTTP-01), and must not be used by
  another program.
- Production has **no firewall at any layer** ([10](10_SECURITY_AND_TECHNICAL_DEBT.md)). On a new server, consider
  allowing only `<PORT>` and 80 (and SSH) from the Internet. Note that Docker-published ports bypass ufw's default rules;
  firewall design is outside what the investigation verified.

## 14. HTTPS

The proxy needs `/etc/dinomaly/tls/fullchain.pem` and `/etc/dinomaly/tls/privkey.pem`. In production they are relative
symlinks into `/etc/dinomaly/tls/letsencrypt/live/<SERVER_IP>/`. The existing certificate is tied to the current IP and
cannot be moved. Options:

**a) Let's Encrypt IP certificate, as production** (needs TCP 80 reachable; first issuance is **NEEDS VERIFICATION** —
the repository only contains the renewal; flags below come from `certbot --help` of the same image and production's
renewal configuration):

```sh
mkdir -p /etc/dinomaly/tls/{letsencrypt,work,logs}
docker run --rm --user "$(id -u):$(id -g)" -p 0.0.0.0:80:8080 \
  -v /etc/dinomaly/tls/letsencrypt:/etc/letsencrypt \
  -v /etc/dinomaly/tls/work:/var/lib/letsencrypt \
  -v /etc/dinomaly/tls/logs:/var/log/letsencrypt \
  certbot/certbot:v5.8.0 certonly --standalone --http-01-port 8080 \
    --ip-address <SERVER_IP> --preferred-profile shortlived \
    --agree-tos --email <ADMIN_EMAIL> --non-interactive
cd /etc/dinomaly/tls
ln -s letsencrypt/live/<SERVER_IP>/fullchain.pem fullchain.pem
ln -s letsencrypt/live/<SERVER_IP>/privkey.pem  privkey.pem
```

With a domain name, use `-d <DOMAIN>` instead of `--ip-address`; the platform itself does not care which.

**b) Any other certificate** (company CA, self-signed for tests): put the PEM files at the two paths above, mode 600.

**Renewal timer** (only for a): install the units with real paths — the repository's
[dinomaly-cert-renew.service](../deploy/dinomaly-cert-renew.service) cannot be used as is (it points at a missing
`/etc/dinomaly-dashboard.env` and uses `${DINOMALY_APP_DIR}`, which systemd does not expand in `WorkingDirectory`).
Production's working copy:

```ini
# /etc/systemd/system/dinomaly-cert-renew.service
[Unit]
Description=Renew the Dinomaly dashboard IP TLS certificate
After=docker.service network-online.target
Requires=docker.service

[Service]
Type=oneshot
User=<APP_USER>
Group=<APP_GROUP>
SupplementaryGroups=docker
WorkingDirectory=<APP_DIR>
ExecStart=<APP_DIR>/deploy/renew-dinomaly-cert.sh
```

```sh
sudo cp deploy/dinomaly-cert-renew.timer /etc/systemd/system/     # identical to production's timer
sudoedit /etc/systemd/system/dinomaly-cert-renew.service           # content above
sudo systemctl daemon-reload
sudo systemctl enable --now dinomaly-cert-renew.timer
sudo systemctl start dinomaly-cert-renew.service && journalctl -u dinomaly-cert-renew.service -n 20
```

The script reads `/etc/dinomaly/dashboard.docker.env` by default and restarts the proxy only when a certificate changed.

## 15. Health checks

```sh
$DC ps
curl -k https://<SERVER_IP>:<PORT>/api/health/ready      # {"status":"ready","checks":{"database":"ok","data_root":"ok"}}
curl -k -o /dev/null -w '%{http_code}\n' https://<SERVER_IP>:<PORT>/login     # 200
$DC exec runner nvidia-smi                                # the GPU is visible where jobs run
$DC logs --tail 20 runner                                 # "[runner] … started"
```

Then the functional check from the runbook ([deploy/README.md:111-113](../deploy/README.md#L111-L113)): log in, queue a
short training (e.g. 100 iterations) on a small dataset, confirm it finishes and its checkpoint appears; run one
evaluation on it.

## 16. Troubleshooting and GPU memory tables

Common failures and their fixes are in [14 · Operations](14_OPERATIONS_AND_TROUBLESHOOTING.md#7-common-deployment-failures).

**Different GPU model:** the training launch guard and evaluation check use memory tables measured on the V100:
`TRAINING_PEAK_MIB` in [backend/app/services/training_memory.py](../backend/app/services/training_memory.py) and
`EVALUATION_PEAK_MIB` in [backend/app/services/gpu_service.py:58](../backend/app/services/gpu_service.py#L58). On another
GPU they may refuse settings that fit or accept settings that do not. Regenerate the training table with the tool that
produced it (it waits until the platform is idle and stops if a job appears;
[backend/cli/measure_training_memory.py](../backend/cli/measure_training_memory.py)):

```sh
python -m backend.cli.measure_training_memory measure grid.jsonl     # about 1 hour
python -m backend.cli.measure_training_memory table grid.jsonl       # prints the TRAINING_PEAK_MIB literal
```

It lives in `backend/cli/`; run it from the checkout in a Python 3.12.3 environment with `requirements.txt` installed
and a platform YAML reachable through `DINOMALY_CONFIG` (production uses a host pyenv environment). How to point it at
the containerised database (or use `--no-database-check`) is **NEEDS VERIFICATION**. There is no tool for the evaluation
table; it was measured by hand (NEEDS VERIFICATION on a new GPU). Changing either table is a code change and needs a new
image.

## Migration checklist

Moving production from the current server to `<NEW_HOST>`:

1. [ ] New server meets §1–§5; `docker run --gpus all … nvidia-smi` works.
2. [ ] Checkout at the commit production runs (`3c53ae3`, or the commit of the current image tag).
3. [ ] `/etc/dinomaly/` created: env file (with `DINOMALY_IMAGE_TAG`), YAML (`workers.mode: runner`, subnet in
       `trusted_proxies`), new or copied `db_password` (the dump does not depend on it) and `session_secret`.
4. [ ] Images: build (§11) or `docker save`/`docker load` the current `v3` images.
5. [ ] Weights copied with exact file names (§7), including the DINOv3 symlink.
6. [ ] Announce downtime. On the current server check no job is active:
       `$DC exec -T postgres psql -U dinomaly -d dinomaly -Atc "select count(*) from training_jobs where status in ('waiting','frozen','starting','running','stopping')"`
       (same for `evaluation_jobs`) — must be 0. **Never stop a running training.**
7. [ ] Stop users writing: `$DC stop proxy` on the current server.
8. [ ] Final DB dump (§10) and final `rsync -aHAX` of the data root (a first rsync can run earlier while live; the last
       one after the proxy is stopped copies only the changes).
9. [ ] New server: `up -d postgres`, `pg_restore`, check `alembic current` = 0013.
10. [ ] `$DC up -d`; all four healthy; `/api/health/ready` 200.
11. [ ] Certificate for the new address (§14) and renewal timer installed; TCP 80 reachable.
12. [ ] Log in, check clients/projects/datasets/checkpoints are listed (paths resolve under `/dinomaly_data`), open a
        log of an old training, run a short training and an evaluation.
13. [ ] If the GPU model differs: re-measure the memory tables (§16).
14. [ ] Set up backups on the new server (scheduled dump + data copy, off the machine) — production has none.
15. [ ] Keep the old server untouched until the new one is accepted; then decommission it.

## 17. What is not verified

| Item | Status |
|---|---|
| Installation on a fresh server, and a full image rebuild from scratch | NEEDS VERIFICATION — not performed |
| `pg_restore` of a production dump into a new instance | NEEDS VERIFICATION |
| First issuance of the Let's Encrypt IP certificate (command derived, not executed) | NEEDS VERIFICATION |
| Operating systems other than Ubuntu 26.04; GPUs other than the V100 | UNVERIFIED |
| Running `backend/cli/measure_training_memory` against the containerised platform | NEEDS VERIFICATION |
| Firewall rules for a new server | not part of the current setup |

Because of these gaps, the platform should be considered **reproducible with care, not proven reproducible**: do a
rehearsal on the new server before moving users.
