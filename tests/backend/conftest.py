"""Fixtures: a fresh PostgreSQL database and data root per test, the app with fake GPU and workers."""

from __future__ import annotations

import os
import secrets
import uuid
from pathlib import Path

import pytest
import yaml
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.app.config_loader import PROJECT_ROOT, parse_settings
from backend.app.main import create_app
from backend.app.services.account_service import AccountService

DATABASE_URL = os.environ.get("DINOMALY_TEST_DATABASE_URL", "")
# Made up for each test run: no password is written in the repository, and the test accounts exist only in
# throwaway databases.
PASSWORD = "T-" + secrets.token_urlsafe(18)
ORIGIN = "https://testserver"
TEMPLATE = "dinomaly_test_template"



def pytest_collection_modifyitems(config, items):
    if not DATABASE_URL:
        skip = pytest.mark.skip(reason="set DINOMALY_TEST_DATABASE_URL to a throwaway PostgreSQL")
        for item in items:
            item.add_marker(skip)


def alembic_config(url) -> Config:
    config = Config(str(PROJECT_ROOT / "backend" / "alembic.ini"))
    config.attributes["database_url"] = url
    config.attributes["configure_logger"] = False
    return config


def _admin_engine():
    return create_engine(make_url(DATABASE_URL), isolation_level="AUTOCOMMIT")


def new_database(revision: str = "head"):
    """A new database at `revision` (head is copied from a template migrated once)."""
    name = f"t_{uuid.uuid4().hex[:12]}"
    engine = _admin_engine()
    with engine.connect() as connection:
        if revision == "head":
            connection.execute(text(f"CREATE DATABASE {name} TEMPLATE {TEMPLATE}"))
        else:
            connection.execute(text(f"CREATE DATABASE {name}"))
    engine.dispose()
    url = make_url(DATABASE_URL).set(database=name)
    if revision != "head":
        command.upgrade(alembic_config(url), revision)
    return name, url


def drop_database(name: str) -> None:
    engine = _admin_engine()
    with engine.connect() as connection:
        connection.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
    engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def template_database():
    if not DATABASE_URL:
        yield
        return
    drop_database(TEMPLATE)
    engine = _admin_engine()
    with engine.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {TEMPLATE}"))
    engine.dispose()
    command.upgrade(alembic_config(make_url(DATABASE_URL).set(database=TEMPLATE)), "head")
    yield
    drop_database(TEMPLATE)


def write_settings(tmp_path: Path, url, data_root: Path) -> dict:
    password_file = tmp_path / "db_password"
    password_file.write_text(url.password or "unused")
    secret = tmp_path / "session_secret"
    secret.write_text("s" * 48)
    weights = tmp_path / "weights"
    weights.mkdir(exist_ok=True)
    data = yaml.safe_load((PROJECT_ROOT / "config" / "platform.example.yaml").read_text())
    data["paths"].update(data_root=str(data_root), state=str(data_root / ".platform"), weights=str(weights),
                         host_proc=str(tmp_path / "proc"), data_display_root="")
    data["auth"]["secret_key_file"] = str(secret)
    data["database"].update(host=url.host, port=url.port, name=url.database, user=url.username,
                            password_file=str(password_file))
    path = tmp_path / "platform.yaml"
    path.write_text(yaml.safe_dump(data))
    return {"path": path, "data": data}


@pytest.fixture()
def database(request):
    revision = getattr(request, "param", "head")
    name, url = new_database(revision)
    yield url
    drop_database(name)


@pytest.fixture()
def data_root(tmp_path) -> Path:
    root = tmp_path / "Dinomaly_Data"
    root.mkdir()
    return root


@pytest.fixture()
def settings(tmp_path, database, data_root):
    written = write_settings(tmp_path, database, data_root)
    return parse_settings(written["data"], written["path"])


class FakeProcess:
    # A live pid, so a "running" job stays running; kill_process_tree never kills its own process.
    pid = os.getpid()

    def wait(self):
        return 0


class Launches(list):
    def __call__(self, args, **kwargs):
        self.append({"args": args, **kwargs})
        return FakeProcess()


def free_gpu(args):
    if any("query-gpu" in arg for arg in args):
        return [["Test GPU", "100", "24000", "0"]]
    return []


@pytest.fixture()
def launches():
    return Launches()


@pytest.fixture()
def app(settings, launches):
    return create_app(settings, gpu_query=free_gpu, popen=launches, queue_poller=False, live_updates=False)


def sign_in(client: TestClient, email: str) -> None:
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD, "remember": True})
    assert response.status_code == 200, response.text


@pytest.fixture()
def client(app):
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as test_client:
        accounts = AccountService(app.state.sessions)
        accounts.create_user("member@test", PASSWORD, name="Member", must_change_password=False)
        accounts.create_user("admin@test", PASSWORD, name="Admin", is_admin=True, must_change_password=False)
        sign_in(test_client, "member@test")
        yield test_client


@pytest.fixture()
def admin(app, client):
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as admin_client:
        sign_in(admin_client, "admin@test")
        yield admin_client


# -- data helpers -----------------------------------------------------------------------------


def make_image(path: Path, color=(120, 80, 40)) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), color).save(path)
    return path


def make_ready_dataset(root: Path, name: str) -> Path:
    dataset = root / name
    for index in range(3):
        make_image(dataset / "train" / "good" / f"g{index}.png")
    make_image(dataset / "test" / "good" / "t0.png")
    make_image(dataset / "test" / "bad" / "b0.png", (250, 0, 0))
    make_image(dataset / "ground_truth" / "bad" / "b0_mask.png", (255, 255, 255))
    return dataset


def make_raw_folder(root: Path, name: str) -> Path:
    folder = root / name
    for index in range(5):
        make_image(folder / "good" / f"g{index}.png")
    for index in range(2):
        make_image(folder / "bad" / f"b{index}.png", (250, 0, 0))
    return folder


def make_checkpoint(path: Path, metadata: dict | None = None) -> Path:
    import torch

    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"model": {"w": torch.zeros(2)}, "metadata": metadata or {"backbone": "dinov2reg_vit_small_14"}}, path)
    return path


def create_project(client: TestClient, client_name: str, project_name: str) -> dict:
    found = client.get("/api/clients", params={"q": client_name}).json()["clients"]
    match = next((item for item in found if item["name"] == client_name), None)
    if match is None:
        response = client.post("/api/clients", json={"name": client_name})
        assert response.status_code == 201, response.text
        match = response.json()["client"]
    response = client.post("/api/projects", json={"client_id": match["id"], "name": project_name})
    assert response.status_code == 201, response.text
    return response.json()["project"]
