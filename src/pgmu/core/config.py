"""Typed configuration loading and validation.

Design notes:
- Unknown keys are rejected (typos must not silently change behavior).
- ``mode`` has no default, so the project mode is never selected silently.
- Error messages are built from field locations and messages only; they never
  include the offending input value.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

MAX_CONFIG_BYTES = 1_000_000
DEFAULT_CONFIG_PATH = Path("configs/default.yaml")
_MODEL_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$"


class ConfigError(Exception):
    """Configuration could not be loaded or failed validation."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _validate_relative_path(value: Path) -> Path:
    """Reject absolute paths, drive letters, and parent-directory traversal.

    Checked with both Windows and POSIX rules so a config behaves the same on
    every operating system.
    """
    text = str(value)
    windows = PureWindowsPath(text)
    posix = PurePosixPath(text.replace("\\", "/"))
    if windows.is_absolute() or windows.drive or windows.root or posix.is_absolute():
        raise ValueError("path must be relative to the repository root")
    if ".." in windows.parts or ".." in posix.parts:
        raise ValueError("path must not contain '..'")
    if not windows.parts:
        raise ValueError("path must not be empty")
    return value


class PathsConfig(_StrictModel):
    db_path: Path = Path("data/pgmu.sqlite3")
    generated_dir: Path = Path("data/generated")
    adapters_dir: Path = Path("artifacts/adapters")
    reports_dir: Path = Path("artifacts/reports")
    results_dir: Path = Path("results/raw")

    @field_validator("*")
    @classmethod
    def _relative_only(cls, value: Path) -> Path:
        return _validate_relative_path(value)


class LoggingConfig(_StrictModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    format: Literal["json", "text"] = "json"


class ApiConfig(_StrictModel):
    # Loopback only: the MVP API has no authentication.
    host: Literal["127.0.0.1", "localhost", "::1"] = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)


class ModelsConfig(_StrictModel):
    """Optional model identifiers. ``None`` means the component is not loaded."""

    generator_model_id: str | None = Field(default=None, max_length=200, pattern=_MODEL_ID_PATTERN)
    embedding_model_id: str | None = Field(default=None, max_length=200, pattern=_MODEL_ID_PATTERN)


class AdapterConfig(_StrictModel):
    training_enabled: bool = False


class GeneratorConfig(_StrictModel):
    """Size of the synthetic dataset. The seed is the top-level ``seed`` setting."""

    users: int = Field(default=3, ge=1, le=1000)
    facts_per_user: int = Field(default=6, ge=1, le=500)
    # Exposure counts are assigned round-robin to facts (one row per fact, never duplicated).
    exposure_counts: tuple[Annotated[int, Field(ge=1, le=100)], ...] = Field(
        default=(1, 3, 5), min_length=1, max_length=20
    )

    @model_validator(mode="after")
    def _check_total_size(self) -> GeneratorConfig:
        if self.users * self.facts_per_user > 100_000:
            raise ValueError("users * facts_per_user must not exceed 100000")
        return self


class RetrievalConfig(_StrictModel):
    # "test_hashing" is a deterministic lexical TEST backend, not a semantic model.
    backend: Literal["test_hashing", "sentence_transformers"] = "test_hashing"
    facts_per_chunk: int = Field(default=2, ge=1, le=20)
    top_k: int = Field(default=3, ge=1, le=50)


class Settings(_StrictModel):
    mode: Literal["A", "B", "C"]
    seed: int = Field(default=20261225, ge=0, le=2**32 - 1)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    adapter: AdapterConfig = Field(default_factory=AdapterConfig)
    generator: GeneratorConfig = Field(default_factory=GeneratorConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)

    @model_validator(mode="after")
    def _check_embedding_backend(self) -> Settings:
        if self.retrieval.backend == "sentence_transformers" and self.models.embedding_model_id is None:
            raise ValueError("retrieval.backend 'sentence_transformers' requires models.embedding_model_id")
        return self

    @model_validator(mode="after")
    def _check_adapter_consistency(self) -> Settings:
        if self.adapter.training_enabled:
            if self.mode == "C":
                raise ValueError("adapter.training_enabled must be false in mode C")
            if self.models.generator_model_id is None:
                raise ValueError("adapter.training_enabled requires models.generator_model_id")
        return self


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors(include_url=False, include_context=False, include_input=False):
        location = ".".join(str(item) for item in err["loc"]) or "settings"
        parts.append(f"{location}: {err['msg']}")
    return "; ".join(parts)


def load_settings(path: Path | str | None = None) -> Settings:
    """Load and validate settings from a YAML file.

    Raises:
        ConfigError: if the file is missing, unreadable, too large, not valid
            YAML, not a mapping, or fails validation.
    """
    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH

    try:
        stat = config_path.stat()
    except FileNotFoundError:
        raise ConfigError(
            f"configuration file not found: {config_path} "
            "(run from the repository root or pass --config)"
        ) from None
    except OSError as exc:
        raise ConfigError(f"cannot access configuration file {config_path}: {type(exc).__name__}") from None
    if not config_path.is_file():
        raise ConfigError(f"configuration path is not a file: {config_path}")
    if stat.st_size > MAX_CONFIG_BYTES:
        raise ConfigError(f"configuration file is larger than {MAX_CONFIG_BYTES} bytes: {config_path}")

    try:
        text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read configuration file {config_path}: {type(exc).__name__}") from None

    try:
        raw: Any = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
        raise ConfigError(f"invalid YAML in {config_path}{where}") from None

    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError(f"top level of {config_path} must be a mapping")

    try:
        return Settings.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(exc)) from None
