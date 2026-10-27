"""Load and validate the platform YAML configuration.

Every setting comes from the YAML file; this module only describes its shape.
The file is chosen by the DINOMALY_CONFIG environment variable, falling back
to config/platform.yaml in this checkout.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import URL

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_ENV = "DINOMALY_CONFIG"
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "platform.yaml"


class ConfigError(Exception):
    """The platform configuration is missing or invalid."""


def _absolute(path: Path) -> Path:
    if not path.is_absolute():
        raise ValueError("must be an absolute path")
    return path


AbsolutePath = Annotated[Path, AfterValidator(_absolute)]


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PathsConfig(_Section):
    # Each project keeps its files in <data_root>/<client>/<project>/{datasets,checkpoints,experiments}.
    data_root: AbsolutePath
    state: AbsolutePath
    weights: AbsolutePath
    host_proc: AbsolutePath
    data_display_root: str


class ServerConfig(_Section):
    host: str
    port: int = Field(ge=1, le=65535)
    tls_cert: str
    tls_key: str
    trusted_proxies: list[str]

    @model_validator(mode="after")
    def _tls_pair(self) -> "ServerConfig":
        if bool(self.tls_cert) != bool(self.tls_key):
            raise ValueError("set both tls_cert and tls_key, or neither")
        return self


SECRET_KEY_MIN_LENGTH = 32


class AuthConfig(_Section):
    # A login ends this long after sign-in at the latest, and after this long unused.
    session_max_age_days: int = Field(gt=0)
    session_idle_days: int = Field(gt=0)
    # Failed sign-ins per client address and e-mail within the window give HTTP 429.
    login_max_failures: int = Field(gt=0)
    login_window_seconds: int = Field(gt=0)
    # Keys the hash of session tokens stored in the database; never shown to anyone.
    secret_key_file: AbsolutePath

    def secret_key(self) -> str:
        try:
            key = self.secret_key_file.read_text().strip()
        except OSError as error:
            raise ConfigError(f"Cannot read auth.secret_key_file {self.secret_key_file}: {error}") from error
        if len(key) < SECRET_KEY_MIN_LENGTH:
            raise ConfigError(
                f"auth.secret_key_file {self.secret_key_file} must hold a random string of at least "
                f"{SECRET_KEY_MIN_LENGTH} characters."
            )
        return key


class TrainingDefaults(_Section):
    family: str
    size: str
    total_iters: int = Field(ge=1)
    batch_size: int = Field(ge=1)
    image_size: int = Field(ge=1)
    crop_size: int = Field(ge=1)
    dropout: float
    loose_ratio: float
    seed: int
    workers: int = Field(ge=0)
    lc: int
    input_mode: str


class BackboneFamily(_Section):
    label: str
    patch: int = Field(ge=1)
    pattern: str


class TrainingConfig(_Section):
    defaults: TrainingDefaults
    families: dict[str, BackboneFamily]
    sizes: list[str]
    input_modes: list[str]

    @model_validator(mode="after")
    def _defaults_are_allowed(self) -> "TrainingConfig":
        defaults = self.defaults
        if defaults.family not in self.families:
            raise ValueError(f"defaults.family {defaults.family!r} is not in families")
        if defaults.size not in self.sizes:
            raise ValueError(f"defaults.size {defaults.size!r} is not in sizes")
        if defaults.input_mode not in self.input_modes:
            raise ValueError(f"defaults.input_mode {defaults.input_mode!r} is not in input_modes")
        return self


class GpuConfig(_Section):
    minimum_free_mib: int = Field(ge=0)
    blocker_vram_mib: int = Field(ge=0)
    queue_poll_seconds: float = Field(gt=0)


class WorkersConfig(_Section):
    """Where trainings and evaluations run. "inline": child processes of the backend (a backend restart stops them).
    "runner": the separate runner service (python -m training.runner) claims them from the database, so the backend
    and the web app can be restarted while they run."""

    mode: Literal["inline", "runner"] = "inline"
    # A running job whose runner has not reported for this long is taken as dead.
    heartbeat_timeout_seconds: float = Field(default=30, gt=0)
    # A job no runner has claimed for this long fails (the runner service is not running).
    claim_timeout_seconds: float = Field(default=90, gt=0)
    # How long a stop waits for the runner to confirm that the process ended.
    stop_wait_seconds: float = Field(default=20, gt=0)
    runner_poll_seconds: float = Field(default=1, gt=0)


class DatabaseConfig(_Section):
    host: str
    port: int = Field(ge=1, le=65535)
    name: str
    user: str
    password_file: AbsolutePath

    def password(self) -> str:
        try:
            return self.password_file.read_text().strip()
        except OSError as error:
            raise ConfigError(f"Cannot read database.password_file {self.password_file}: {error}") from error

    def url(self, driver: Literal["postgresql+psycopg"] = "postgresql+psycopg") -> URL:
        return URL.create(
            driver, username=self.user, password=self.password(),
            host=self.host, port=self.port, database=self.name,
        )


class Settings(_Section):
    paths: PathsConfig
    server: ServerConfig
    auth: AuthConfig
    training: TrainingConfig
    gpu: GpuConfig
    database: DatabaseConfig
    workers: WorkersConfig = WorkersConfig()
    source: Path | None = Field(default=None, exclude=True)


def config_path() -> Path:
    configured = os.environ.get(CONFIG_ENV, "").strip()
    return Path(configured).expanduser() if configured else DEFAULT_CONFIG_PATH


def _describe(error: ValidationError) -> str:
    lines = []
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"]) or "(root)"
        lines.append(f"  {location}: {item['msg']}")
    return "\n".join(lines)


def parse_settings(data: object, source: Path | None = None) -> Settings:
    if not isinstance(data, dict):
        raise ConfigError(f"{source or 'Configuration'} must be a YAML mapping.")
    try:
        return Settings.model_validate({**data, "source": source})
    except ValidationError as error:
        raise ConfigError(f"Invalid platform configuration {source or ''}:\n{_describe(error)}") from None


def load_settings(path: Path | None = None) -> Settings:
    path = path or config_path()
    try:
        text = path.read_text()
    except FileNotFoundError:
        raise ConfigError(
            f"Platform configuration not found: {path}. Copy config/platform.example.yaml "
            f"there, or set {CONFIG_ENV} to its location."
        ) from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ConfigError(f"Platform configuration {path} is not valid YAML: {error}") from None
    return parse_settings(data, path)
