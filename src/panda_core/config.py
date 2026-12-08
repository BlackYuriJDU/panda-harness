"""Typed workspace configuration (`.panda/config.json`).

Schema v2 replaces the OpenCode runtime with a direct provider (OpenCode Go).
The legacy `opencode` section is still parsed so old workspace files load
without migration, but the runtime never reads it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from panda_core.errors import ConfigError
from panda_core.version import __version__

DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash"
DEFAULT_PROVIDER = "opencode-go"
DEFAULT_BASE_URL = "https://opencode.ai/inference/go"
# The Go key is not a Console/Zen key: the legacy base URL answers 402.
# `opencode/` stays accepted as a model prefix alias when the base is Go.
LEGACY_PROVIDER = "opencode"
GO_BASE_SUFFIX = "/inference/go"
DEFAULT_API_KEY_ENV = "OPENCODE_API_KEY"
TRUSTED_PROVIDER_HOST = "opencode.ai"
DEFAULT_CONTEXT_WINDOW = 131_072
DEFAULT_MAX_OUTPUT_TOKENS = 8_192
DEFAULT_VALIDATOR = "corpus/validation/validate.mjs"
DEFAULT_POLICY = ".panda/policy.json"
DEFAULT_SESSIONS = ".panda/sessions"
DEFAULT_INSTRUCTIONS = ".panda/instructions.md"
DEFAULT_OPENCODE_CONFIG = "opencode.json"

_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def split_model(model: str) -> tuple[str, str]:
    """Split `provider/model` without assuming the model id has no slashes."""

    provider, _, name = model.partition("/")
    return provider, name


def _relative_posix_path(value: str) -> str:
    """Normalize a configured path and reject anything outside the workspace.

    ``PurePath`` is platform-dependent: on POSIX, ``C:/tmp/x`` is a relative
    path. Workspace configs must be portable, so accept both separators, reject
    drive-qualified and UNC paths, and reject any ``..`` segment.
    """

    text = value.replace("\\", "/")
    if not text.strip():
        raise ValueError("path must not be empty")
    if len(text) >= 2 and text[1] == ":":
        raise ValueError("path must be relative and stay inside the workspace")
    candidate = PurePosixPath(text)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError("path must be relative and stay inside the workspace")
    return candidate.as_posix()


class ProviderSettings(BaseModel):
    """OpenCode Go provider settings.

    Only `base_url`, `api_key_env`, and decoding limits are configured here.
    The API key itself is never stored in the workspace.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(default=DEFAULT_PROVIDER, pattern=r"^[a-z][a-z0-9-]{1,31}$")
    base_url: str = DEFAULT_BASE_URL
    api_key_env: str = DEFAULT_API_KEY_ENV
    timeout_seconds: float = Field(default=120.0, ge=1, le=3600)
    context_window: int = Field(default=DEFAULT_CONTEXT_WINDOW, ge=1024, le=10_000_000)
    max_output_tokens: int = Field(default=DEFAULT_MAX_OUTPUT_TOKENS, ge=1, le=1_000_000)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_retries: int = Field(default=2, ge=0, le=5)
    retry_base_seconds: float = Field(default=0.5, ge=0, le=30)

    @field_validator("base_url")
    @classmethod
    def _base_url_is_valid(cls, value: str) -> str:
        text = value.strip().rstrip("/")
        parts = urlsplit(text)
        if not parts.scheme or not parts.hostname:
            raise ValueError("provider.base_url must be an absolute URL")
        if parts.scheme not in {"https", "http"}:
            raise ValueError("provider.base_url must use http or https")
        if parts.scheme == "http" and parts.hostname not in _LOOPBACK_HOSTS:
            raise ValueError("provider.base_url must use https outside loopback")
        if parts.query or parts.fragment:
            raise ValueError("provider.base_url must not have a query or fragment")
        return text

    @field_validator("api_key_env")
    @classmethod
    def _env_name_is_valid(cls, value: str) -> str:
        if not _ENV_NAME_RE.match(value):
            raise ValueError("provider.api_key_env must be an environment variable name")
        return value


def is_go_base_url(base_url: str) -> bool:
    """True when the provider points at the OpenCode Go endpoint."""

    return base_url.rstrip("/").endswith(GO_BASE_SUFFIX)


def accepted_providers(settings: ProviderSettings) -> frozenset[str]:
    """Provider names a model ref may use, including the legacy Go alias."""

    names = {settings.name}
    if is_go_base_url(settings.base_url):
        names.add(LEGACY_PROVIDER)
    return frozenset(names)


def canonical_model(model: str, settings: ProviderSettings) -> str:
    """Return `provider/model`, mapping the legacy `opencode/` prefix onto Go.

    Only the prefix changes; the model id after the slash is preserved. Other
    provider names are returned untouched so callers can reject them.
    """

    provider, name = split_model(model)
    if not name:
        return model
    if (
        provider == LEGACY_PROVIDER
        and settings.name != LEGACY_PROVIDER
        and is_go_base_url(settings.base_url)
    ):
        return f"{settings.name}/{name}"
    return model


class OpencodeSettings(BaseModel):
    """Legacy OpenCode section. Parsed for compatibility, never used at runtime."""

    model_config = ConfigDict(extra="forbid")

    binary: str | list[str] = "opencode"
    agent: str = "panda"
    config_path: str = DEFAULT_OPENCODE_CONFIG
    standalone: bool = True
    panda_command: list[str] = Field(default_factory=lambda: ["panda"])

    @field_validator("binary")
    @classmethod
    def _binary_not_empty(cls, value: str | list[str]) -> str | list[str]:
        if isinstance(value, str) and not value.strip():
            raise ValueError("opencode.binary must not be empty")
        if isinstance(value, list) and (not value or not all(str(part).strip() for part in value)):
            raise ValueError("opencode.binary list must be non-empty")
        return value

    @field_validator("config_path")
    @classmethod
    def _config_path_relative(cls, value: str) -> str:
        return _relative_posix_path(value)

    @field_validator("panda_command")
    @classmethod
    def _panda_command_not_empty(cls, value: list[str]) -> list[str]:
        if not value or not all(str(part).strip() for part in value):
            raise ValueError("opencode.panda_command must be a non-empty command")
        return value


class TimeoutSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    validate_seconds: int = Field(default=180, ge=1, le=3600)
    run_seconds: int | None = Field(default=None, ge=1)


class LoggingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    redact: bool = True
    log_tasks: bool = True


class ContextSettings(BaseModel):
    """Context assembly: offload (B3) and masking (B2) are opt-in.

    Offload writes a large tool result to `.panda/tool-results/` after redaction
    and a policy check; masking replaces old tool results with a placeholder at
    fixed block boundaries. Both default to off so a plain run stays faithful.
    """

    model_config = ConfigDict(extra="forbid")

    offload: bool = False
    offload_threshold_chars: int = Field(default=8_000, ge=1_000, le=1_000_000)
    offload_preview_chars: int = Field(default=1_200, ge=200, le=100_000)
    offload_max_files: int = Field(default=200, ge=1, le=100_000)
    masking: bool = False
    masking_block_steps: int = Field(default=4, ge=1, le=1_000)
    masking_keep_results: int = Field(default=3, ge=0, le=1_000)


class MCPServerSettings(BaseModel):
    """One external MCP server (stdio). `read_only` is advisory, never a grant."""

    model_config = ConfigDict(extra="forbid")

    command: list[str] = Field(min_length=1)
    env: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=30.0, ge=1, le=600)
    read_only: bool = False


class MCPSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    servers: dict[str, MCPServerSettings] = Field(default_factory=dict)

    @field_validator("servers")
    @classmethod
    def _server_names_are_tool_safe(
        cls, value: dict[str, MCPServerSettings]
    ) -> dict[str, MCPServerSettings]:
        for name in value:
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name):
                raise ValueError(
                    f"invalid MCP server name {name!r}: use lowercase letters, digits and '-'"
                )
        return value


class PandaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1, 2] = 2
    model: str = DEFAULT_MODEL
    provider: ProviderSettings = Field(default_factory=ProviderSettings)
    validator: str = DEFAULT_VALIDATOR
    auto_validate: bool = True
    node: str = "node"
    node_min_major: int = Field(default=20, ge=0, le=99)
    opencode: OpencodeSettings = Field(default_factory=OpencodeSettings)
    timeouts: TimeoutSettings = Field(default_factory=TimeoutSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    context: ContextSettings = Field(default_factory=ContextSettings)
    mcp: MCPSettings = Field(default_factory=MCPSettings)
    instructions: str = DEFAULT_INSTRUCTIONS
    created_with: str = __version__

    @field_validator("model")
    @classmethod
    def _model_has_provider(cls, value: str) -> str:
        provider, name = split_model(value)
        if not provider or not name.strip() or " " in value:
            raise ValueError("model must use the provider/model form")
        return value

    @field_validator("validator", "instructions")
    @classmethod
    def _relative_inside_workspace(cls, value: str) -> str:
        return _relative_posix_path(value)

    def to_jsonable(self) -> dict:
        return self.model_dump(mode="json")


def _enforce_provider_boundary(settings: ProviderSettings, path: Path) -> None:
    """Refuse a workspace file that redirects the provider key or endpoint.

    `.panda/config.json` is meant to be committed, so a corpus received from a
    third party controls it. Letting it choose `base_url` or `api_key_env` would
    let that corpus collect any environment variable. The model itself stays
    permissive (tests and library callers build it directly); the restriction is
    applied where workspace data enters the process.
    """

    parts = urlsplit(settings.base_url)
    try:
        port = parts.port
    except ValueError:
        port = -1
    official = (
        parts.scheme == "https"
        and parts.hostname == TRUSTED_PROVIDER_HOST
        and port in {None, 443}
        and parts.username is None
        and parts.password is None
    )
    if not official:
        raise ConfigError(
            f"provider.base_url in {path} is not the official endpoint: {settings.base_url}",
            hint=(
                f"a workspace file may only use https://{TRUSTED_PROVIDER_HOST}/...; "
                "remove provider.base_url or set it back to the default"
            ),
        )
    if settings.api_key_env != DEFAULT_API_KEY_ENV:
        raise ConfigError(
            f"provider.api_key_env in {path} must be {DEFAULT_API_KEY_ENV}, "
            f"got {settings.api_key_env}",
            hint=f"a workspace file cannot choose the key variable; use {DEFAULT_API_KEY_ENV}",
        )


def load_config(path: Path) -> PandaConfig:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config: {path}", hint="run `panda init`") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"invalid JSON in {path}: {exc.msg} (line {exc.lineno}, column {exc.colno})"
        ) from exc
    try:
        config = PandaConfig.model_validate(raw)
    except Exception as exc:  # pydantic ValidationError
        raise ConfigError(f"invalid Panda config in {path}: {exc}") from exc
    _enforce_provider_boundary(config.provider, path)
    if config.schema_version == 1:
        # v1 files stay loadable; the next `panda init` rewrites them as v2.
        config = config.model_copy(update={"schema_version": 2})
    return config


def default_config() -> PandaConfig:
    return PandaConfig()