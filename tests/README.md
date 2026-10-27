# Tests

Backend tests run against a throwaway PostgreSQL (never the production one):

```sh
docker run -d --name dinomaly-test-pg -e POSTGRES_HOST_AUTH_METHOD=trust \
  -p 127.0.0.1:5436:5432 --tmpfs /var/lib/postgresql/data postgres:16-alpine
pip install -r requirements-test.txt          # pytest, httpx
DINOMALY_TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5436/postgres \
  python -m pytest tests/backend -q
docker rm -f dinomaly-test-pg
```

Each test gets its own database (copied from a template migrated with
Alembic) and its own temporary data root. Nothing uses the GPU: nvidia-smi
and worker processes are replaced by fakes.
