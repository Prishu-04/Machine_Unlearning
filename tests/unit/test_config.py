from __future__ import annotations

from pathlib import Path

import pytest

from pgmu.core.config import ConfigError, Settings, load_settings


def test_default_config_loads_and_matches_selected_mode(default_config: Path) -> None:
    settings = load_settings(default_config)
    assert settings.mode == "B"
    assert settings.adapter.training_enabled is False
    assert settings.api.host == "127.0.0.1"
    assert settings.models.generator_model_id is None
    assert settings.seed == 20261225


def test_minimal_config_uses_defaults(write_config) -> None:
    settings = load_settings(write_config("mode: C\n"))
    assert settings.mode == "C"
    assert settings.logging.level == "INFO"
    assert settings.api.port == 8000


def test_settings_are_immutable(default_config: Path) -> None:
    settings = load_settings(default_config)
    with pytest.raises(Exception):
        settings.mode = "C"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("yaml_text", "expected_fragment"),
    [
        ("seed: 1\n", "mode: Field required"),  # mode has no default
        ("mode: Z\n", "mode:"),
        ("mode: C\nunknown_key: 1\n", "unknown_key: Extra inputs are not permitted"),
        ("mode: C\napi:\n  port: 99999\n", "api.port:"),
        ("mode: C\napi:\n  port: 0\n", "api.port:"),
        ("mode: C\napi:\n  host: 0.0.0.0\n", "api.host:"),
        ("mode: C\nlogging:\n  level: LOUD\n", "logging.level:"),
        ("mode: C\nlogging:\n  format: xml\n", "logging.format:"),
        ("mode: C\nseed: -1\n", "seed:"),
        ("mode: C\nseed: 4294967296\n", "seed:"),
        ("mode: C\npaths:\n  db_path: /etc/pgmu.sqlite3\n", "paths.db_path:"),
        ("mode: C\npaths:\n  db_path: C:\\\\data\\\\pgmu.sqlite3\n", "paths.db_path:"),
        ("mode: C\npaths:\n  db_path: ../outside.sqlite3\n", "paths.db_path:"),
        ("mode: C\npaths:\n  results_dir: a/../../b\n", "paths.results_dir:"),
        ("mode: C\nmodels:\n  generator_model_id: not-a-model-id\n", "models.generator_model_id:"),
        ("mode: C\nadapter:\n  training_enabled: true\nmodels:\n  generator_model_id: Qwen/Qwen2.5-0.5B-Instruct\n",
         "adapter.training_enabled must be false in mode C"),
        ("mode: B\nadapter:\n  training_enabled: true\n", "requires models.generator_model_id"),
    ],
)
def test_invalid_configuration_is_rejected(write_config, yaml_text: str, expected_fragment: str) -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_settings(write_config(yaml_text))
    assert expected_fragment in str(excinfo.value)


def test_mode_b_with_model_id_allows_training_flag(write_config) -> None:
    text = (
        "mode: B\nadapter:\n  training_enabled: true\n"
        "models:\n  generator_model_id: Qwen/Qwen2.5-0.5B-Instruct\n"
    )
    assert load_settings(write_config(text)).adapter.training_enabled is True


def test_validation_message_does_not_echo_input_value(write_config) -> None:
    secret_like = "SUPER-SECRET-VALUE-123"
    with pytest.raises(ConfigError) as excinfo:
        load_settings(write_config(f"mode: C\nlogging:\n  level: {secret_like}\n"))
    assert secret_like not in str(excinfo.value)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_settings(tmp_path / "nope.yaml")


def test_directory_instead_of_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not a file"):
        load_settings(tmp_path)


def test_invalid_yaml(write_config) -> None:
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_settings(write_config("mode: [unclosed\n"))


def test_top_level_must_be_mapping(write_config) -> None:
    with pytest.raises(ConfigError, match="must be a mapping"):
        load_settings(write_config("- a\n- b\n"))


def test_empty_file_fails_because_mode_is_required(write_config) -> None:
    with pytest.raises(ConfigError, match="mode: Field required"):
        load_settings(write_config(""))


def test_oversized_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "big.yaml"
    path.write_text("mode: C\n# " + "x" * 1_000_001, encoding="utf-8")
    with pytest.raises(ConfigError, match="larger than"):
        load_settings(path)


def test_non_utf8_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_bytes(b"mode: C\n\xff\xfe")
    with pytest.raises(ConfigError, match="cannot read"):
        load_settings(path)


def test_generator_section_defaults_and_validation(write_config, default_config: Path) -> None:
    assert load_settings(write_config("mode: C\n")).generator.exposure_counts == (1, 3, 5)
    shipped = load_settings(default_config).generator
    assert (shipped.users, shipped.facts_per_user, shipped.exposure_counts) == (4, 6, (1, 3, 5))
    with pytest.raises(ConfigError, match="generator.users"):
        load_settings(write_config("mode: C\ngenerator:\n  users: 0\n"))
    with pytest.raises(ConfigError, match="generator.exposure_counts"):
        load_settings(write_config("mode: C\ngenerator:\n  exposure_counts: []\n"))


def test_settings_type_exposes_paths_as_relative_path_objects(default_config: Path) -> None:
    settings: Settings = load_settings(default_config)
    assert isinstance(settings.paths.db_path, Path)
    assert not settings.paths.db_path.is_absolute()
