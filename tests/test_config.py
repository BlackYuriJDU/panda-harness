"""Configuration: typed defaults, path safety, and deterministic JSON."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from panda_core.config import (
    DEFAULT_MODEL,
    DEFAULT_PROVIDER,
    OpencodeSettings,
    PandaConfig,
    ProviderSettings,
    accepted_providers,
    canonical_model,
    is_go_base_url,
    load_config,
)
from panda_core.errors import ConfigError


def test_default_config_is_valid() -> None:
    config = PandaConfig()
    assert config.schema_version == 2
    assert config.model == DEFAULT_MODEL == "opencode-go/deepseek-v4.1-flash"
    assert config.provider.name == DEFAULT_PROVIDER == "opencode-go"
    assert config.provider.base_url == "https://opencode.ai/inference/go"
    assert config.provider.api_key_env == "OPENCODE_API_KEY"
    assert config.validator == "corpus/validation/validate.mjs"
    assert config.opencode.standalone is True
    assert config.timeouts.validate_seconds == 180
    assert config.logging.redact is True


def test_model_requires_provider_prefix() -> None:
    with pytest.raises(ValidationError):
        PandaConfig(model="claude-sonnet-5.5")
    with pytest.raises(ValidationError):
        PandaConfig(model="/claude")


def test_validator_must_stay_inside_workspace() -> None:
    with pytest.raises(ValidationError):
        PandaConfig(validator="../outside/validate.mjs")
    with pytest.raises(ValidationError):
        PandaConfig(validator="C:/absolute/validate.mjs")
    with pytest.raises(ValidationError):
        PandaConfig(validator=r"C:\absolute\validate.mjs")
    with pytest.raises(ValidationError):
        PandaConfig(validator="//server/share/validate.mjs")
    with pytest.raises(ValidationError):
        PandaConfig(validator="")


def test_validator_and_instructions_normalize_separators() -> None:
    config = PandaConfig(
        validator=r"corpus\validation\validate.mjs",
        instructions=r".panda\instructions.md",
    )
    assert config.validator == "corpus/validation/validate.mjs"
    assert config.instructions == ".panda/instructions.md"


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        PandaConfig.model_validate({"model": DEFAULT_MODEL, "unexpected": True})


def test_opencode_config_path_must_stay_inside_workspace() -> None:
    with pytest.raises(ValidationError):
        OpencodeSettings(config_path="../opencode.json")
    with pytest.raises(ValidationError):
        OpencodeSettings(config_path=r"C:\opencode.json")
    assert OpencodeSettings(config_path=".opencode/opencode.json").config_path == (
        ".opencode/opencode.json"
    )
    assert OpencodeSettings(config_path=r".opencode\opencode.json").config_path == (
        ".opencode/opencode.json"
    )


def test_load_config_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(PandaConfig().model_dump_json(indent=2), encoding="utf-8")
    loaded = load_config(path)
    assert loaded == PandaConfig()


def test_load_config_missing(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.json")


def test_load_config_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_load_config_invalid_values(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"model": "nope"}), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_timeouts_are_bounded() -> None:
    with pytest.raises(ValidationError):
        PandaConfig.model_validate({"timeouts": {"validate_seconds": 0}})
    with pytest.raises(ValidationError):
        PandaConfig.model_validate({"timeouts": {"validate_seconds": 99999}})


def test_provider_settings_reject_remote_http() -> None:
    with pytest.raises(ValidationError):
        ProviderSettings(base_url="http://example.com/inference")
    assert ProviderSettings(base_url="http://127.0.0.1:9999/v1").base_url.endswith("/v1")
    with pytest.raises(ValidationError):
        ProviderSettings(api_key_env="not a name")


def test_schema_v1_config_loads_and_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "model": "openrouter/anthropic/claude-sonnet-5.5",
                "opencode": {"standalone": False},
            }
        ),
        encoding="utf-8",
    )
    loaded = load_config(path)
    assert loaded.schema_version == 2
    assert loaded.provider.name == "opencode-go"
    assert loaded.model == "openrouter/anthropic/claude-sonnet-5.5"
    assert loaded.opencode.standalone is False


def test_go_base_url_and_legacy_prefix_alias() -> None:
    settings = ProviderSettings()
    assert is_go_base_url(settings.base_url) is True
    assert is_go_base_url("https://opencode.ai/inference") is False
    assert accepted_providers(settings) == {"opencode-go", "opencode"}
    assert canonical_model("opencode/deepseek-v4.1-flash", settings) == (
        "opencode-go/deepseek-v4.1-flash"
    )
    assert canonical_model("opencode-go/claude-haiku-5-5", settings) == (
        "opencode-go/claude-haiku-5-5"
    )
    assert canonical_model("openrouter/x", settings) == "openrouter/x"
    bare = ProviderSettings(name="console-local", base_url="https://opencode.ai/inference")
    assert accepted_providers(bare) == {"console-local"}
    assert canonical_model("opencode/x", bare) == "opencode/x"


def test_pre_ple_provider_section_still_loads(tmp_path: Path) -> None:
    # A 0.2.0a4 provider section, without any of the generic-profile fields.
    legacy = {
        "name": "opencode-go",
        "base_url": "https://opencode.ai/inference/go",
        "api_key_env": "OPENCODE_API_KEY",
        "timeout_seconds": 120.0,
        "context_window": 131072,
        "max_output_tokens": 8192,
        "temperature": 0.2,
        "max_retries": 2,
        "retry_base_seconds": 0.5,
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"schema_version": 2, "provider": legacy}), encoding="utf-8")
    provider = load_config(path).provider
    assert provider == ProviderSettings()


def test_generic_profile_fields_roundtrip(tmp_path: Path) -> None:
    config = PandaConfig(
        model="google-cloud/claude-opus-5-5",
        provider=ProviderSettings(
            name="google-cloud",
            base_url="https://gateway.example/v1",
            endpoint_profile="generic",
            anthropic_base_url="https://gateway.example/",
            protocol="anthropic",
            effort="xhigh",
            prompt_cache=True,
            retry_partial=True,
            max_retry_delay_seconds=120,
        ),
    )
    path = tmp_path / "config.json"
    path.write_text(config.model_dump_json(indent=2), encoding="utf-8")
    loaded = PandaConfig.model_validate_json(path.read_text(encoding="utf-8"))
    assert loaded == config
    assert loaded.provider.anthropic_base_url == "https://gateway.example"
    # A workspace file cannot select the generic profile (TRUST-001).
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.mark.parametrize(
    "field",
    [
        {"endpoint_profile": "vertex"},
        {"protocol": "grpc"},
        {"effort": "extreme"},
        {"max_retry_delay_seconds": 301},
        {"google_base_url": "ftp://gateway.example"},
    ],
)
def test_generic_profile_fields_are_validated(field: dict) -> None:
    with pytest.raises(ValidationError):
        ProviderSettings(**field)


def test_remote_http_is_allowed_only_for_the_generic_profile() -> None:
    url = "http://host.docker.internal:4000/v1"
    generic = ProviderSettings(endpoint_profile="generic", base_url=url, anthropic_base_url=url)
    assert generic.base_url == url
    for field in ("base_url", "anthropic_base_url", "google_base_url"):
        with pytest.raises(ValidationError):
            ProviderSettings(**{field: url})
    assert ProviderSettings(base_url="http://localhost:4000/v1").base_url.startswith("http://")
