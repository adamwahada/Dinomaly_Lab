# Deploying the Dinomaly platform

Three Compose services, one HTTPS origin:

| Service | Image | Role |
| --- | --- | --- |
| `proxy` | `deploy/Dockerfile.frontend` (nginx + React build) | Terminates TLS on the published port, serves the app, forwards `/api` to the backend. The only published port. |
| `backend` | `deploy/Dockerfile.backend` (CUDA, Python 3.12.3) | FastAPI on port 8000 inside the network. Starts training/evaluation workers as child processes on the GPU. |
| `postgres` | `postgres:16.14-alpine` | Accounts, login sessions, clients and projects, queue, jobs, session tags. Data in the `pgdata` volume. |
| `runner` | same image as `backend`, `python -m training.runner` | Runs the trainings and evaluations the backend schedules (`workers.mode: runner` in the YAML), so restarting the backend does not stop them. |

Server-local files live **outside the repository**, in `/etc/dinomaly/`
(directory mode 700). Never put them, or any password, in the repository:

- `/etc/dinomaly/dashboard.docker.env` (from `deploy/dashboard.docker.env.example`): host
  folders, published port, TLS folder, UID/GID, network range. Compose reads
  it; the application does not.
- `/etc/dinomaly/platform.yaml` (from `config/platform.example.yaml`), named by
  `DINOMALY_CONFIG_HOST_FILE`: every application setting. Its paths are
  container paths (`/dinomaly_data` for `paths.data_root`, `/weights`,
  `/host/proc`); `server.trusted_proxies` must contain
  `DINOMALY_NETWORK_SUBNET`; `database.password_file` is
  `/run/secrets/dinomaly_db_password`; `auth.secret_key_file` is
  `/run/secrets/dinomaly_session_secret`.

The database password is `/etc/dinomaly/db_password` (mode 600,
`DINOMALY_DB_PASSWORD_HOST_FILE`), mounted
as a Compose secret into PostgreSQL and the backend. The session key is
`/etc/dinomaly/session_secret` (mode 600, `DINOMALY_SESSION_SECRET_HOST_FILE`),
mounted into the backend only; replacing it signs everybody out. TLS files
(`fullchain.pem`, `privkey.pem`) are mounted read-only into the proxy.

All commands below run from the repository root and use:

```sh
DC="docker compose --env-file /etc/dinomaly/dashboard.docker.env -f deploy/compose.yaml"
```

## First installation

```sh
sudo install -d -o "$USER" -g "$USER" -m 700 /etc/dinomaly
cp deploy/dashboard.docker.env.example /etc/dinomaly/dashboard.docker.env   # then edit
cp config/platform.example.yaml /etc/dinomaly/platform.yaml                  # then edit
(umask 077; openssl rand -base64 32 > /etc/dinomaly/db_password)
(umask 077; openssl rand -base64 48 > /etc/dinomaly/session_secret)
$DC build
$DC up -d postgres
$DC run --rm --entrypoint alembic backend -c backend/alembic.ini upgrade head
$DC run --rm --entrypoint python backend -m backend.cli.manage_users add you@example.com --admin
$DC up -d
```

## Shared data folder

Keep the data root outside any home folder, so every user who works with the data can write to it:

- A group (for example `dinomaly`) with the folder owned by the app's user and the group, mode `2775`
  (setgid), and a default ACL `g:dinomaly:rwx` on every folder, so files created by the app container
  or by any member come out group-writable and in that group.
- Add a user: `sudo usermod -aG dinomaly <user>` (the `-a` matters). They log in again to get the group.
- Compose: `DINOMALY_DATA_HOST_PATH=<data root>` and `paths.data_display_root: <data root>` (the container
  path `/dinomaly_data` and every path in the database stay the same).
- Terminal commands work out the project from the path you give (a dataset or checkpoint under
  `<data root>/<client>/<project>/`); `DINOMALY_EXPERIMENTS_ROOT` and `DINOMALY_CHECKPOINT_ROOT` override
  where `dinomaly_core/runner.py` writes.

## Dataset uploads and the proxy

Uploads send one file per request. The proxy has a rule for exactly `/api/datasets/upload/<token>/file`
(`deploy/proxy/nginx.conf`): bodies up to 4 GB, streamed to the backend without buffering (the proxy's
`/tmp` is a 64 MB tmpfs, so buffering would fail). Every other `/api/` call keeps the 1 MB limit. If
you change the limits in `upload_service.py`, change the proxy's `client_max_body_size` too. Abandoned
uploads (hidden `.upload-*` folders in a project's datasets folder) are removed after a day.

## Live updates

No migration. The backend runs one process, so the event hub lives in memory; the proxy has a location for
`/api/events` with buffering off and a 1 h read timeout (the backend sends a heartbeat every 20 s). Restarting the
backend drops the streams; browsers reconnect within seconds and reload what they show.

## Archived checkpoints (migration 0010)

`0010` adds `checkpoint_archives` (project, checkpoint file name, when, by whom): a checkpoint with no row is active,
so every existing checkpoint stays listed and no file is touched. Undo with `... downgrade 0009` (it only forgets which
checkpoints were archived). Checkpoint downloads can be hundreds of MB, so the proxy has its own location for
`/api/checkpoints/download` with buffering off (`deploy/proxy/nginx.conf`): the proxy's temp space is a small tmpfs.

## Per-account access (migration 0009)

`0009` adds the `access_denials` table (what an administrator took away from an account: a client or a
single project; no rows means access to everything, so existing accounts keep full access). It is
additive: apply it with `$DC run --rm --entrypoint alembic backend -c backend/alembic.ini upgrade head`
and undo it with `... downgrade 0008` (which drops only the restrictions). Take a `pg_dump` first, as
for any migration. The change also adds administrators' delete endpoints, which remove files for good;
restores come from your backups, so the backup routine matters more now.
Restarting the backend cuts uploads in flight and does not touch trainings started from the terminal.
A split, clone or conversion that is cut off midway can leave a hidden `.splitting-*`, `.cloning-*`,
`.converting-*` (or, rarely, `.replaced-*`) folder in a project's datasets folder; such a folder is safe to delete
once nothing of the kind is running. The proxy waits up to 15 minutes for `/api/split` and
`/api/datasets/clone|convert` (`deploy/proxy/nginx.conf`); other `/api/` calls keep 5 minutes.

## Checks

```sh
$DC ps                                   # all services healthy
curl -k https://<host>:<port>/api/health/ready
$DC exec backend nvidia-smi              # GPU visible where workers run
```

A real training run is a separate manual check: queue a short run (for
example 100 iterations) on a small dataset and confirm it finishes and its
checkpoint appears on the Checkpoints page.

## Operations

- **Logs:** `$DC logs -f backend proxy`. Container logs rotate at
  `DINOMALY_LOG_MAX_SIZE` × `DINOMALY_LOG_MAX_FILES` per container (default
  20 MB × 5). Training and evaluation logs are files in each
  experiment/evaluation folder.
- **Resource limits:** set in the env file (`DINOMALY_*_CPUS`, `*_MEMORY`,
  `DINOMALY_BACKEND_PIDS`). The runner limit covers the training workers; if
  a run is killed for memory (`$DC ps` shows a restart, the job fails), lower
  its batch size or data-loader workers, or raise `DINOMALY_RUNNER_MEMORY`.
  Apply changes with `$DC up -d`. `docker stats` shows current use.
- **Accounts:** `$DC run --rm --entrypoint python backend -m backend.cli.manage_users list|add|disable|enable|password`.
- **Settings:** edit the platform YAML, then `$DC restart backend`.
- **Schema upgrades:** after pulling a new version, `$DC build`, run the
  `alembic upgrade head` command, then `$DC up -d`.
- **Backup:** `$DC exec postgres pg_dump -U dinomaly dinomaly > dinomaly-$(date +%F).sql`
  (plus the data folders). Restore into an empty database with `psql`.
- **Certificates:** `deploy/renew-dinomaly-cert.sh` (systemd timer
  `dinomaly-cert-renew.timer`) renews with certbot on port 80, which the
  stack leaves free, and restarts `proxy` when a certificate changed.

## Notes and limits

- One backend replica: queue advancement assumes one API process (PostgreSQL row locks
  make it safe within that process). The runner service runs the trainings and evaluations.
- Pretrained weights are an explicit input: the weights folder is mounted
  read-only at `/weights`.
- Each project's files live in `<data root>/<client>/<project>/` with `datasets/`, `checkpoints/`,
  `experiments/` and `yolo_models/`. The TLS certificate is in `/etc/dinomaly/tls` and the pretrained
  weights are read from the folder in `DINOMALY_WEIGHTS_HOST_PATH`.

## Deploying while a training runs (workers in the runner service)

With `workers.mode: runner` in `/etc/dinomaly/platform.yaml`, the backend only schedules: it marks a job
`starting`, and the `runner` service claims it, runs the worker, reports every second that it is alive
(`heartbeat_at`), carries out stops and records how the process ended (`exit_code`).

- A change to `backend/`, `frontend/` or the proxy can be deployed while a job runs. Recreate backend and
  proxy **together** (nginx looks up the backend's address when it starts, so a backend recreated alone answers
  502 through an old proxy):

  ```sh
  $DC build backend proxy && $DC up -d --no-deps backend proxy
  ```

  Do not recreate `runner` here. Because `backend` and `runner` share the image tag, `--no-deps` together
  with naming only `backend proxy` is what keeps the runner, and with it the running job, untouched.
- A change to what the workers run (`training/`, `dinomaly_core/`, `dataset_ops/`) or a migration needs the
  runner recreated: **only when nothing trains or evaluates**, as before (`$DC up -d`). Jobs of a restarted
  runner are recorded failed ("The runner service restarted while this training ran").
- A job is taken as dead when the runner has not reported for 30 s, and a job no runner claims fails after
  90 s ("the runner service is not running"). A stop waits up to 20 s for the runner to confirm it.

**Rollback** to the old behaviour (workers inside the backend): set `workers.mode: inline` in the YAML and
recreate the backend. Migration 0011 only adds nullable columns, so it can stay.
