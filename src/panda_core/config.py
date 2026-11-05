"""Typed workspace configuration (`.panda/config.json`).

Schema v2 replaces the OpenCode runtime with a direct provider (OpenCode Go).
The legacy `opencode` section is still parsed so old workspace files load
without migration, but the runtime never reads it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Final, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from panda_core.errors import ConfigError
from panda_core.safe_read import read_workspace_file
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
_NODE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
DEFAULT_CONTEXT_WINDOW = 131_072
DEFAULT_MAX_OUTPUT_TOKENS = 8_192
DEFAULT_VALIDATOR = "corpus/validation/validate.mjs"
DEFAULT_POLICY = ".panda/policy.json"
DEFAULT_SESSIONS = ".panda/sessions"
DEFAULT_INSTRUCTIONS = ".panda/instructions.md"
DEFAULT_OPENCODE_CONFIG = "opencode.json"

ENDPOINT_OPENCODE_GO: Final = "opencode-go"
ENDPOINT_GENERIC: Final = "generic"

_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

EndpointProfile = Literal["opencode-go", "generic"]
ProtocolChoice = Literal["auto", "openai-chat", "anthropic", "responses", "google"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]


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


def _validate_base_url(value: str, field: str) -> str:
    """Normalize a base URL; plain-http hosts are checked per profile later."""

    text = value.strip().rstrip("/")
    parts = urlsplit(text)
    if not parts.scheme or not parts.hostname:
        raise ValueError(f"{field} must be an absolute URL")
    if parts.scheme not in {"https", "http"}:
        raise ValueError(f"{field} must use http or https")
    if parts.query or parts.fragment:
        raise ValueError(f"{field} must not have a query or fragment")
    return text


def _is_remote_http(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "http" and parts.hostname not in _LOOPBACK_HOSTS


class ProviderSettings(BaseModel):
    """Model provider settings.

    The default endpoint profile is OpenCode Go. The `generic` profile targets
    any gateway that serves the OpenAI chat, Anthropic Messages, Responses, or
    Gemini wire protocols under caller-supplied base URLs (for example the PLE
    model gateway). Every field added after 0.2.0a4 defaults to the previous
    behavior. The API key itself is never stored in the workspace.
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
    max_retry_delay_seconds: float = Field(default=15.0, ge=0, le=300)
    endpoint_profile: EndpointProfile = ENDPOINT_OPENCODE_GO
    # Only read by the generic profile; Go serves every protocol under base_url.
    anthropic_base_url: str | None = None
    google_base_url: str | None = None
    protocol: ProtocolChoice = "auto"
    effort: Effort | None = None
    prompt_cache: bool = False
    # Headless mode: buffer each attempt and retry from scratch on a
    # retryable failure, even after the stream started producing output.
    retry_partial: bool = False

    @field_validator("base_url")
    @classmethod
    def _base_url_is_valid(cls, value: str) -> str:
        return _validate_base_url(value, "provider.base_url")

    @field_validator("anthropic_base_url", "google_base_url")
    @classmethod
    def _optional_base_url_is_valid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_base_url(value, "provider base URL")

    @field_validator("api_key_env")
    @classmethod
    def _env_name_is_valid(cls, value: str) -> str:
        if not _ENV_NAME_RE.match(value):
            raise ValueError("provider.api_key_env must be an environment variable name")
        return value

    @model_validator(mode="after")
    def _remote_http_only_for_generic(self) -> ProviderSettings:
        # A generic gateway may sit behind a local egress proxy that speaks
        # plain http (the PLE kit uses http://host.docker.internal:4000/v1).
        # Every other profile keeps https outside loopback.
        if self.endpoint_profile == ENDPOINT_GENERIC:
            return self
        for url in (self.base_url, self.anthropic_base_url, self.google_base_url):
            if url is not None and _is_remote_http(url):
                raise ValueError("provider base URLs must use https outside loopback")
        return self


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

    @field_validator("node")
    @classmethod
    def _node_is_a_plain_command_name(cls, value: str) -> str:
        # A path would let the corpus pick the binary Panda executes (TRUST-002).
        if not _NODE_NAME_RE.match(value):
            raise ValueError(
                "node must be a plain command name resolved through PATH "
                "(no path separators, drive letters, spaces or options)"
            )
        return value

    def to_jsonable(self) -> dict:
        return self.model_dump(mode="json")


def _is_official_endpoint(url: str) -> bool:
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = -1
    return (
        parts.scheme == "https"
        and parts.hostname == TRUSTED_PROVIDER_HOST
        and port in {None, 443}
        and parts.username is None
        and parts.password is None
    )


def _enforce_provider_boundary(settings: ProviderSettings, path: Path) -> None:
    """Refuse a workspace file that redirects the provider key or endpoint.

    `.panda/config.json` is meant to be committed, so a corpus received from a
    third party controls it. Letting it choose `base_url` or `api_key_env` would
    let that corpus collect any environment variable. The model itself stays
    permissive (tests and library callers build it directly); the restriction is
    applied where workspace data enters the process.
    """

    if settings.endpoint_profile != ENDPOINT_OPENCODE_GO:
        # The generic profile also relaxes https to plain http, so it would
        # reopen the same hole. It is enabled from code (for example
        # `profiles.ple_provider_settings()`), never from workspace data.
        raise ConfigError(
            f"provider.endpoint_profile in {path} must be {ENDPOINT_OPENCODE_GO}, "
            f"got {settings.endpoint_profile}",
            hint=(
                "a workspace file cannot switch the endpoint profile; "
                "build ProviderSettings in code to use another gateway"
            ),
        )
    for field, url in (
        ("base_url", settings.base_url),
        ("anthropic_base_url", settings.anthropic_base_url),
        ("google_base_url", settings.google_base_url),
    ):
        if url is not None and not _is_official_endpoint(url):
            raise ConfigError(
                f"provider.{field} in {path} is not the official endpoint: {url}",
                hint=(
                    f"a workspace file may only use https://{TRUSTED_PROVIDER_HOST}/...; "
                    f"remove provider.{field} or set it back to the default"
                ),
            )
    if settings.api_key_env != DEFAULT_API_KEY_ENV:
        raise ConfigError(
            f"provider.api_key_env in {path} must be {DEFAULT_API_KEY_ENV}, "
            f"got {settings.api_key_env}",
            hint=f"a workspace file cannot choose the key variable; use {DEFAULT_API_KEY_ENV}",
        )
    if settings.name != DEFAULT_PROVIDER:
        # R2-110: the provider name picks which key of the user's store is sent.
        raise ConfigError(
            f"provider.name in {path} must be {DEFAULT_PROVIDER}, got {settings.name}",
            hint="a workspace file cannot choose which stored key is used",
        )
    for field, ceiling in _WORKSPACE_CEILINGS.items():
        value = getattr(settings, field)
        if value > ceiling:
            # R2-304: a corpus could set context_window=10M (no trim ever), 1M output
            # tokens or an hour of timeout; a workspace may only lower the budgets.
            raise ConfigError(
                f"provider.{field} in {path} is {value}; a workspace file may set at most "
                f"{ceiling}",
                hint=f"lower provider.{field} or remove it to use the default",
            )


_WORKSPACE_CEILINGS: dict[str, float] = {
    "context_window": 1_048_576,
    "max_output_tokens": 65_536,
    "max_retries": 3,
    "timeout_seconds": 600.0,
}


def load_config(path: Path) -> PandaConfig:
    try:
        raw = json.loads(read_workspace_file(path.parent.parent, path))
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