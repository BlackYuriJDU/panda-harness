"""Panda CLI. UI strings are English in v1."""

from __future__ import annotations

import contextlib
import functools
import getpass
import hashlib
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from rich.text import Text

from panda_cli import render
from panda_cli.terminal import reset_terminal as _reset_terminal
from panda_cli.terminal import snapshot_console_mode
from panda_core.agent import _shrink
from panda_core.credentials import (
    clear_all,
    clear_api_key,
    credentials_path,
    get_api_key,
    mask_key,
    set_api_key,
)
from panda_core.display import sanitize_display
from panda_core.errors import ConfigError, ExecutionTimeout, PandaError, UsageError
from panda_core.limits import DEFAULT_MAX_STEPS
from panda_core.policy import ENFORCED_ACTIONS, PLANNED_ACTIONS
from panda_core.provider import Usage
from panda_core.session import SessionLog, list_sessions
from panda_core.version import __version__
from panda_core.workspace import Workspace, resolve_chat_workspace

if TYPE_CHECKING:
    from panda_cli.runtime import ChatRuntime
    from panda_core.policy import PolicyEngine

app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    rich_markup_mode="rich",
    help=(
        "Fail-closed autonomous harness for evidence-heavy research corpora. "
        "Runtime: Panda cockpit + OpenCode Go models."
    ),
)
session_app = typer.Typer(help="Hash-chained session ledger", no_args_is_help=True)
policy_app = typer.Typer(help="Policy evaluation and explanation", no_args_is_help=True)
study_app = typer.Typer(help="Read-only study registry", no_args_is_help=True)
mcp_app = typer.Typer(help="Optional MCP export for other clients", no_args_is_help=True)
auth_app = typer.Typer(help="Provider credentials", no_args_is_help=True)

app.add_typer(session_app, name="session")
app.add_typer(policy_app, name="policy")
app.add_typer(study_app, name="study")
app.add_typer(mcp_app, name="mcp")
app.add_typer(auth_app, name="auth")

def handle[F: Callable[..., Any]](fn: F) -> F:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except typer.Exit:
            raise
        except PandaError as exc:
            render.print_error(exc)
            raise typer.Exit(exc.exit_code) from None
        except OSError as exc:
            error = PandaError(
                f"filesystem error: {exc}",
                hint="use a writable workspace with --root, or set PANDA_HOME",
            )
            render.print_error(error)
            raise typer.Exit(error.exit_code) from None
        except KeyboardInterrupt:
            raise typer.Exit(130) from None

    return wrapper  # type: ignore[return-value]


def _root_value(root: Path | None) -> Path:
    return (root or Path.cwd()).resolve()


def _load_workspace(root: Path | None, *, require_init: bool = False) -> Workspace:
    return Workspace.load(_root_value(root), require_init=require_init)


def _mouse_enabled() -> bool:
    # Mouse reporting is opt-in: a stray SGR report types into the shell.
    return os.environ.get("PANDA_MOUSE", "").strip() == "1"


def _chat_workspace(root: Path | None) -> tuple[Workspace, ConfigError | None]:
    """Resolve the chat workspace, falling back when the root is not initialized.

    Delegates to `resolve_chat_workspace`: an unwritable cwd uses the Panda home
    workspace instead of failing on startup. Only the session directory of the
    resolved workspace is written.
    """
    return resolve_chat_workspace(root)


def _session_metadata(workspace: Workspace) -> dict[str, Any]:
    env_names = sorted(
        name
        for name in os.environ
        if name.startswith(("PANDA_", "OPENROUTER_", "OPENCODE_"))
    )
    return {
        "cwd": str(Path.cwd()),
        "panda_version": __version__,
        "git": workspace.git_state(),
        "tools": workspace.tool_versions(probe=False),
        "env_names": env_names,
    }


def _agent_metadata(workspace: Workspace, approval_mode: str) -> dict[str, Any]:
    """What an agent ledger records at its start, as ChatRuntime does for its own."""

    from panda_cli.runtime import _policy_state
    from panda_core.policy import engine_for, load_policy_or_default

    policy, from_file = load_policy_or_default(workspace.policy_path)
    engine = engine_for(workspace, policy, from_file=from_file)
    return {
        "workspace_policy": _policy_state(policy, from_file, engine),
        "approval_mode": approval_mode,
    }


def _create_session(
    workspace: Workspace,
    label: str,
    *,
    private: bool = False,
    approval_mode: str | None = None,
) -> SessionLog:
    """A new ledger; an agent session (`approval_mode` given) records its policy state."""

    workspace.ensure_runtime_dirs()
    metadata = _session_metadata(workspace)
    if approval_mode is not None:
        metadata.update(_agent_metadata(workspace, approval_mode))
    return SessionLog.create(
        workspace.sessions_dir,
        label=label,
        metadata=metadata,
        private=private,
        redact_enabled=workspace.config.logging.redact,
    )


def _active_session(
    workspace: Workspace, identifier: str | None = None
) -> SessionLog | None:
    if identifier:
        return SessionLog.resolve(
            workspace.sessions_dir,
            identifier,
            redact_enabled=workspace.config.logging.redact,
        )
    env_path = os.environ.get("PANDA_SESSION_FILE")
    if env_path:
        path = Path(env_path)
        if path.is_file():
            return SessionLog.open(path, redact_enabled=workspace.config.logging.redact)
    return None


def _close_quietly(session: SessionLog, status: str, data: dict[str, Any] | None = None) -> None:
    try:
        if not session.is_closed():
            session.close(status, data)
    except (PandaError, OSError):
        pass


@app.callback(invoke_without_command=True)
@handle
def _main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False, "--version", "-V", help="Print the Panda version and exit.", is_eager=True
    ),
    plain: bool = typer.Option(
        False, "--plain", help="Use the line REPL instead of the full-screen cockpit.",
        is_eager=True,
    ),
    model: str | None = typer.Option(
        None, "--model", help="Model id for the cockpit (opencode-go/<model>)."
    ),
    auto: bool = typer.Option(
        False,
        "--auto",
        help="Approve edits inside the write rules and local checks (pytest, ruff, mypy)."
        " Never pushes, publishes, deletes, uses the network or runs unknown programs.",
    ),
    max_steps: int = typer.Option(
        DEFAULT_MAX_STEPS, "--max-steps", min=1, max=200, help="Maximum model steps per turn."
    ),
    session: str | None = typer.Option(
        None,
        "--session",
        help="Append to an existing session's ledger. The model starts without that"
        " session's conversation.",
    ),
    private: bool = typer.Option(False, "--private", help="Never persist task text."),
) -> None:
    if plain:
        os.environ["NO_COLOR"] = "1"
    if version:
        typer.echo(f"panda {__version__}")
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        _start_chat(
            root=None,
            plain=plain,
            model=model,
            auto=auto,
            max_steps=max_steps,
            session=session,
            private=private,
        )


@app.command("init")
@handle
def init_command(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    model: str | None = typer.Option(
        None, "--model", help="Provider model id (opencode-go/<model>)."
    ),
    validator: str | None = typer.Option(
        None, "--validator", help="Validator path relative to the root."
    ),
    scaffold: bool = typer.Option(
        False,
        "--scaffold",
        help="Create a minimal validator and studies/INDEX.md when they are missing.",
    ),
    allow_missing_validator: bool = typer.Option(
        False, "--allow-missing-validator", help="Initialize even if the validator is absent."
    ),
    force: bool = typer.Option(False, "--force", help="Rewrite generated files after a backup."),
    force_model: bool = typer.Option(False, "--force-model", help="Overwrite an existing model."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show planned writes without writing."),
    opencode: bool = typer.Option(
        False,
        "--opencode",
        help="Legacy: also write/merge opencode.json and wire the Panda MCP server.",
    ),
    panda_command: str | None = typer.Option(
        None,
        "--panda-command",
        help="Legacy OpenCode launcher command (only with --opencode).",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    from panda_core.init import initialize_workspace
    from panda_core.process import split_command

    command = split_command(panda_command) if panda_command else None
    result = initialize_workspace(
        _root_value(root),
        model=model,
        validator=validator,
        scaffold=scaffold,
        allow_missing_validator=allow_missing_validator,
        force=force,
        dry_run=dry_run,
        opencode=opencode,
        panda_command=command,
        force_model=force_model,
    )
    if json_output:
        render.print_json(result.to_dict())
    else:
        render.banner(__version__)
        render.init_panel(result)


@app.command("setup")
@handle
def setup_command(
    root: Path | None = typer.Option(None, "--root", "-r", help="Workspace root (default: cwd)."),
    model: str | None = typer.Option(
        None, "--model", help="Provider model id (opencode-go/<model>)."
    ),
    no_input: bool = typer.Option(False, "--no-input", help="Never prompt; use defaults."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    from panda_core.config import default_config, load_config
    from panda_core.setup import run_setup

    target = _root_value(root)
    chosen = model
    if chosen is None and not no_input:
        default_model = default_config().model
        config_path = target / ".panda" / "config.json"
        if config_path.is_file():
            with contextlib.suppress(ConfigError):
                default_model = load_config(config_path).model
        chosen = typer.prompt("Model", default=default_model)

    ask_key = None
    if not no_input:

        def ask_key(env_name: str) -> str:
            return typer.prompt(
                f"{env_name} (empty to skip; run `panda auth set` later)",
                default="",
                hide_input=True,
            )

    result = run_setup(target, model=chosen, no_input=no_input, ask_key=ask_key)
    if json_output:
        render.print_json(result.to_dict())
    else:
        render.banner(__version__)
        typer.echo(f"workspace: {result.root}")
        typer.echo(f"model: {result.model}")
        typer.echo(f"auth: {result.auth_source}")
        render.doctor_report(result.doctor)
    if not result.doctor.ok:
        raise typer.Exit(code=1)


@auth_app.command("set")
@handle
def auth_set(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    provider: str | None = typer.Option(
        None, "--provider", help="Provider name (default: the workspace provider)."
    ),
    key: str | None = typer.Option(
        None, "--key", help="API key. Omit to be prompted (recommended)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Store a provider key outside the workspace. An exported env var still wins."""

    workspace, _ = _chat_workspace(root)
    name = (provider or workspace.config.provider.name).strip()
    if key is None:
        if not sys.stdin.isatty():
            raise UsageError(
                "no API key provided",
                hint="run `panda auth set` in a terminal, or pass --key",
            )
        key = getpass.getpass(f"API key for {name}: ")
    path = set_api_key(name, key)
    if json_output:
        render.print_json({"ok": True, "provider": name, "path": str(path)})
        return
    render.console().print(
        Text("stored", style=render.GREEN),
        Text(f"{name} in {path} (mode 0600, outside the workspace)"),
    )


@auth_app.command("status")
@handle
def auth_status(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    provider: str | None = typer.Option(
        None, "--provider", help="Provider name (default: the workspace provider)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Show where the key would come from. Never prints the key."""

    workspace, _ = _chat_workspace(root)
    name = (provider or workspace.config.provider.name).strip()
    env_name = workspace.config.provider.api_key_env
    from_env = os.environ.get(env_name) if name == workspace.config.provider.name else None
    stored = get_api_key(name)
    if from_env:
        source, masked = "environment", mask_key(from_env)
    elif stored:
        source, masked = "credential store", mask_key(stored)
    else:
        source, masked = "none", "not set"
    path = credentials_path()
    payload = {
        "ok": True,
        "provider": name,
        "api_key_env": env_name if name == workspace.config.provider.name else None,
        "source": source,
        "key": masked,
        "credentials_path": str(path),
        "file_exists": path.is_file(),
    }
    if json_output:
        render.print_json(payload)
        return
    render.console().print(f"provider:  {name}")
    render.console().print(f"source:    {source}")
    render.console().print(f"key:       {masked}")
    render.console().print(f"store:     {path}")
    if source == "none":
        render.console().print("run `panda auth set` to store a key for this user.")


@auth_app.command("clear")
@handle
def auth_clear(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    provider: str | None = typer.Option(
        None, "--provider", help="Provider name (default: the workspace provider)."
    ),
    all_keys: bool = typer.Option(False, "--all", help="Remove every stored key."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Remove a stored key. An exported env var is not affected."""

    if all_keys:
        removed = clear_all()
        target = "all providers"
    else:
        workspace, _ = _chat_workspace(root)
        target = (provider or workspace.config.provider.name).strip()
        removed = clear_api_key(target)
    if json_output:
        render.print_json({"ok": True, "target": target, "removed": removed})
        return
    if removed:
        render.console().print(Text("cleared", style=render.GREEN), Text(str(target)))
    else:
        render.console().print(f"no stored key for {target}")


@app.command("doctor")
@handle
def doctor_command(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    validate: bool = typer.Option(False, "--validate", help="Also run the corpus validator."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    from panda_core.doctor import run_doctor

    try:
        workspace = _load_workspace(root)
    except ConfigError:
        workspace = Workspace.from_root(_root_value(root))
    report = run_doctor(workspace, run_validation=validate)
    if json_output:
        render.print_json(report.to_dict())
    else:
        render.banner(__version__)
        render.doctor_report(report)
    raise typer.Exit(0 if report.ok else 1)


@app.command("validate")
@handle
def validate_command(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    release: bool = typer.Option(False, "--release", help="Enforce public-face release checks."),
    timeout: int | None = typer.Option(None, "--timeout", help="Validator timeout in seconds."),
    session: str | None = typer.Option(
        None, "--session", help="Append provenance to an existing session id."
    ),
    record: bool = typer.Option(
        False, "--record", help="Create a session for this validation if none is active."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit the validator JSON report."),
) -> None:
    from panda_core.validator import Validator

    workspace = _load_workspace(root)
    log = _active_session(workspace, session)
    created = False
    if record and log is None:
        log = _create_session(workspace, "validate")
        created = True
    if log is not None:
        log.append("validate.start", {"release": release, "root": str(workspace.root)})
    try:
        report = Validator(
            workspace.root,
            script=workspace.validator_path,
            node=workspace.config.node,
            min_major=workspace.config.node_min_major,
            timeout=timeout or workspace.config.timeouts.validate_seconds,
        ).run(release=release)
    except PandaError as exc:
        if log is not None:
            log.append("validate.error", {"code": exc.code, "message": exc.message})
            if created:
                _close_quietly(log, "error")
        raise
    if log is not None:
        log.append(
            "validate.result",
            {
                "ok": report.ok,
                "release": release,
                "passed": report.passed,
                "failed": report.failed,
                "skipped": report.skipped,
                "failed_checks": [
                    check.name for check in report.checks if not check.ok and not check.skipped
                ],
            },
        )
        if created:
            _close_quietly(log, "ok" if report.ok else "failed")
    payload = report.to_dict()
    payload["session_id"] = log.session_id if log is not None else None
    if json_output:
        render.print_json(payload)
    else:
        render.banner(__version__)
        render.validation_report(report)
        if log is not None:
            typer.echo(f"session: {log.session_id}")
    raise typer.Exit(0 if report.ok else 1)


@app.command("run")
@handle
def run_command(
    task: list[str] | None = typer.Argument(None, help="Task for the autonomous Panda agent."),
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    model: str | None = typer.Option(None, "--model", help="Model id (opencode-go/<model>)."),
    auto: bool = typer.Option(
        False,
        "--auto",
        help="Approve edits inside the write rules and local checks (pytest, ruff, mypy)."
        " Never pushes, publishes, deletes, uses the network or runs unknown programs.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit a JSON result."),
    session: str | None = typer.Option(
        None,
        "--session",
        help="Append to an existing session's ledger. The model starts without that"
        " session's conversation.",
    ),
    private: bool = typer.Option(
        False, "--private", help="Persist only a hash of the task, never its text."
    ),
    max_steps: int = typer.Option(
        DEFAULT_MAX_STEPS, "--max-steps", min=1, max=200, help="Maximum model steps."
    ),
    max_tokens: int | None = typer.Option(
        None, "--max-tokens", min=1, help="Stop the run after this many total tokens."
    ),
    max_cost: float | None = typer.Option(
        None, "--max-cost", min=0.000001, help="Stop the run after this many USD (if priced)."
    ),
    timeout: int | None = typer.Option(None, "--timeout", help="Run timeout in seconds."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the plan; do not call the model."),
    quiet: bool = typer.Option(False, "--quiet", help="Do not print the session id."),
) -> None:
    # --json always prints one object, also when the run fails before it starts
    # (no task, no workspace, no session) or while it records its own failure.
    started: dict[str, str | None] = {"session_id": None}
    try:
        _run_body(
            started, task, root, model, auto, json_output, session, private,
            max_steps, max_tokens, max_cost, timeout, dry_run, quiet,
        )
    except PandaError as exc:
        if json_output:
            render.print_json(_error_payload(exc, started["session_id"]))
        raise
    except OSError as exc:
        error = PandaError(
            f"filesystem error: {exc}",
            hint="use a writable workspace with --root, or set PANDA_HOME",
        )
        if json_output:
            render.print_json(_error_payload(error, started["session_id"]))
        raise error from exc


def _run_body(
    started: dict[str, str | None],
    task: list[str] | None,
    root: Path | None,
    model: str | None,
    auto: bool,
    json_output: bool,
    session: str | None,
    private: bool,
    max_steps: int,
    max_tokens: int | None,
    max_cost: float | None,
    timeout: int | None,
    dry_run: bool,
    quiet: bool,
) -> None:
    import asyncio

    task_text = " ".join(task or []).strip()
    if not task_text:
        raise UsageError("a task is required", hint='example: panda run "validate the corpus"')
    workspace = _load_workspace(root, require_init=True)
    selected_model = _validate_model(workspace, model)
    log = _active_session(workspace, session)
    if log is not None and log.is_closed():
        raise ConfigError(f"session already closed: {log.session_id}")
    if log is None:
        label = "run: " + (task_text[:60] if not private else "[private task]")
        log = _create_session(
            workspace, label, private=private, approval_mode="auto" if auto else "none"
        )
    started["session_id"] = log.session_id

    run_data = {
        "task": None if private or not workspace.config.logging.log_tasks else task_text,
        "task_sha256": hashlib.sha256(task_text.encode("utf-8")).hexdigest(),
        "task_chars": len(task_text),
        "private": private,
        "approval_mode": "auto" if auto else "none",
        "model": selected_model,
        "provider": workspace.config.provider.name,
        "max_steps": max_steps,
        "max_tokens": max_tokens,
        "max_cost_usd": max_cost,
        "cwd": str(workspace.root),
        "git": workspace.git_state(),
    }

    if dry_run:
        runtime = _runtime(
            workspace, log, selected_model, max_steps, private, auto,
            max_tokens=max_tokens, max_cost_usd=max_cost,
        )
        log.append("run.plan", _shrink({**run_data, "tools": runtime.tools.names()}))
        _close_quietly(log, "planned")
        provider = workspace.config.provider
        if json_output:
            render.print_json(
                {
                    # The run success fields, with nothing run yet, plus the plan.
                    "ok": True,
                    "exit_code": 0,
                    "status": "planned",
                    "steps": 0,
                    "tool_calls": 0,
                    "blocked_calls": 0,
                    "usage": Usage().to_dict(),
                    "dry_run": True,
                    "session_id": log.session_id,
                    "model": selected_model,
                    "provider": provider.name,
                    "base_url": provider.base_url,
                    "tools": runtime.tools.names(),
                    "max_steps": max_steps,
                    "max_tokens": max_tokens,
                    "max_cost_usd": max_cost,
                    "approval_mode": run_data["approval_mode"],
                }
            )
        else:
            typer.echo(f"model: {selected_model}")
            typer.echo(f"provider: {provider.name} ({provider.base_url})")
            typer.echo(f"tools: {', '.join(runtime.tools.names())}")
            typer.echo(f"session: {log.session_id}")
        runtime.close("planned")
        return

    log.append("run.start", run_data)
    if not quiet:
        typer.echo(f"session: {log.session_id}", err=True)
    streamed = {"any": False}

    def on_event(event: Any) -> None:
        if json_output:
            return
        if event.kind == "text_delta":
            typer.echo(sanitize_display(str(event.data.get("text", ""))), nl=False)
            streamed["any"] = True
        elif event.kind == "tool_call":
            typer.echo(f"\n[tool] {sanitize_display(str(event.data.get('name')))}", err=True)
        elif event.kind == "tool_result":
            state = "blocked" if event.data.get("blocked") else "ok"
            name = sanitize_display(str(event.data.get("name")))
            typer.echo(f"[tool] {name}: {state}", err=True)

    async def _execute() -> Any:
        from panda_cli.runtime import policy_notice

        runtime = _runtime(
            workspace, log, selected_model, max_steps, private, auto,
            on_event=on_event, max_tokens=max_tokens, max_cost_usd=max_cost,
        )
        notice = policy_notice(runtime.policy_state)
        if notice and not quiet:
            typer.echo(notice, err=True)
        try:
            return await runtime.ask(task_text)
        finally:
            await runtime.provider.aclose()

    try:
        result = asyncio.run(
            asyncio.wait_for(
                _execute(),
                timeout=timeout or workspace.config.timeouts.run_seconds,
            )
        )
    except TimeoutError as exc:
        _record_run_error(log, "execution_timeout", "run timed out")
        raise ExecutionTimeout(
            "run exceeded the timeout",
            hint="raise --timeout or narrow the task",
        ) from exc
    except PandaError as exc:
        # The caller prints the JSON envelope (R2-404); recording the failure must
        # not replace the original error with a ledger error.
        _record_run_error(log, exc.code, exc.message)
        raise

    log.append(
        "run.end",
        {
            "status": result.status,
            "steps": result.steps,
            "tool_calls": result.tool_calls,
            "usage": result.usage.to_dict(),
        },
    )
    _close_quietly(log, "ok" if result.status == "completed" else result.status)
    if not json_output and streamed["any"]:
        typer.echo()
    exit_code = run_exit_code(result.status, result.blocked_calls)
    payload = {
        "ok": exit_code == 0,
        "exit_code": exit_code,
        "model": selected_model,
        "provider": workspace.config.provider.name,
        **result.to_dict(),
    }
    if json_output:
        render.print_json(payload)
    if exit_code:
        raise typer.Exit(exit_code)


def _record_run_error(log: SessionLog, code: str, message: str) -> None:
    with contextlib.suppress(PandaError, OSError):
        log.append("run.error", {"code": code, "message": message})
    _close_quietly(log, "error")


def run_exit_code(status: str, blocked_calls: int = 0) -> int:
    """`panda run` status -> exit code (CONTRACT §5, R2-404).

    0 completed with nothing blocked; 5 completed but an action was blocked or
    denied; 7 stopped at a limit (max_steps, budget, incomplete stream); 130
    cancelled. Errors keep their own codes (2, 3, 4, 6).
    """

    if status == "cancelled":
        return 130
    if status == "completed":
        return 5 if blocked_calls else 0
    return 7


def _error_payload(error: PandaError, session_id: str | None) -> dict[str, Any]:
    return {
        "ok": False,
        "exit_code": error.exit_code,
        "session_id": session_id,
        "error": {"code": error.code, "message": error.message, "hint": error.hint},
    }


def _runtime(
    workspace: Workspace,
    log: SessionLog,
    model: str,
    max_steps: int,
    private: bool,
    auto: bool,
    *,
    on_event: Any = None,
    approver: Any = None,
    max_tokens: int | None = None,
    max_cost_usd: float | None = None,
) -> ChatRuntime:
    from panda_cli.runtime import ChatRuntime

    return ChatRuntime(
        workspace,
        model=model,
        max_steps=max_steps,
        private=private,
        auto=auto,
        session=log,
        approver=approver,
        on_event=on_event,
        max_tokens=max_tokens,
        max_cost_usd=max_cost_usd,
    )


def _validate_model(workspace: Workspace, model: str | None) -> str:
    from panda_core.config import accepted_providers, canonical_model, split_model
    from panda_core.protocols import is_supported_model

    settings = workspace.config.provider
    selected = model or workspace.config.model
    provider, name = split_model(selected)
    if not name:
        raise ConfigError("model must use the provider/model form")
    if provider not in accepted_providers(settings):
        raise ConfigError(
            f"model provider {provider!r} is not configured",
            hint=(
                f"the workspace provider is {settings.name!r}; "
                f"run `panda models` and pass --model {settings.name}/<id>"
            ),
        )
    selected = canonical_model(selected, settings)
    if not is_supported_model(selected):
        raise ConfigError(
            f"model {selected!r} uses a protocol this build does not implement",
            hint="list the callable ids with `panda models`",
        )
    return selected


@app.command("chat")
@handle
def chat_command(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    plain: bool = typer.Option(False, "--plain", help="Line REPL instead of the cockpit."),
    model: str | None = typer.Option(None, "--model", help="Model id (opencode-go/<model>)."),
    auto: bool = typer.Option(
        False,
        "--auto",
        help="Approve edits inside the write rules and local checks (pytest, ruff, mypy)."
        " Never pushes, publishes, deletes, uses the network or runs unknown programs.",
    ),
    max_steps: int = typer.Option(
        DEFAULT_MAX_STEPS, "--max-steps", min=1, max=200, help="Maximum model steps."
    ),
    session: str | None = typer.Option(
        None,
        "--session",
        help="Append to an existing session's ledger. The model starts without that"
        " session's conversation.",
    ),
    private: bool = typer.Option(False, "--private", help="Never persist task text."),
) -> None:
    _start_chat(
        root=root,
        plain=plain,
        model=model,
        auto=auto,
        max_steps=max_steps,
        session=session,
        private=private,
    )


def _start_chat(
    *,
    root: Path | None,
    plain: bool,
    model: str | None,
    auto: bool,
    max_steps: int,
    session: str | None,
    private: bool,
) -> None:
    if plain:
        os.environ["NO_COLOR"] = "1"
    workspace, load_error = _chat_workspace(root)
    if load_error is not None and not sys.stdout.isatty():
        _status(root=root, json_output=False)
        return
    selected = _validate_model(workspace, model)
    if not plain and not sys.stdout.isatty():
        _status(root=root, json_output=False)
        return
    log = _active_session(workspace, session)
    if log is not None and log.is_closed():
        raise ConfigError(f"session already closed: {log.session_id}")
    if log is None:
        try:
            log = _create_session(
                workspace, "cockpit", private=private, approval_mode="auto" if auto else "human"
            )
        except OSError as exc:
            raise PandaError(
                f"cannot write the session ledger under {workspace.sessions_dir}",
                hint="run `panda init` in a writable directory, or pass --root",
            ) from exc
    if plain:
        from panda_cli.repl import run_plain_chat

        run_plain_chat(
            workspace,
            log,
            model=selected,
            max_steps=max_steps,
            private=private,
            auto=auto,
        )
        return
    try:
        from panda_cli.cockpit import PandaCockpit
    except ImportError as exc:
        raise PandaError(
            "the cockpit dependency (textual) is not installed",
            hint="install textual or run `panda --plain`",
        ) from exc
    cockpit = PandaCockpit(
        workspace,
        session=log,
        model=selected,
        max_steps=max_steps,
        private=private,
        auto=auto,
    )
    console_mode = snapshot_console_mode()
    try:
        cockpit.run(mouse=_mouse_enabled())
    finally:
        _reset_terminal(console_mode)
        if cockpit.crash_log is not None:
            with contextlib.suppress(OSError, ValueError):
                print(
                    f"panda: cockpit error logged to {cockpit.crash_log}",
                    file=sys.stderr,
                )


@app.command("models")
@handle
def models_command(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    refresh: bool = typer.Option(
        False, "--refresh", help="Require the live catalogue; do not fall back to the snapshot."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    import asyncio

    try:
        workspace = _load_workspace(root)
    except ConfigError:
        workspace = Workspace.from_root(_root_value(root))
    try:
        models, source, error, captured_at = asyncio.run(
            _collect_models(workspace, refresh=refresh)
        )
    except PandaError as exc:
        if not json_output:
            render.print_error(exc)
        raise typer.Exit(exc.exit_code) from None
    api_key_env = workspace.config.provider.api_key_env
    key_present = bool(
        os.environ.get(api_key_env) or get_api_key(workspace.config.provider.name)
    )
    rows = [
        {
            "id": model.qualified(workspace.config.provider.name),
            "protocol": model.protocol,
            "supported": model.supported,
            "callable": model.supported,
            "ready": model.supported and key_present,
            "free": model.free,
        }
        for model in models
    ]
    if json_output:
        render.print_json(
            {
                "ok": True,
                "provider": workspace.config.provider.name,
                "source": source,
                "captured_at": captured_at,
                "count": len(rows),
                "api_key_env": api_key_env,
                "api_key_present": key_present,
                "models": rows,
                "error": error,
            }
        )
        return
    render.models_table(
        rows,
        source=source,
        captured_at=captured_at,
        error=error,
        api_key_env=api_key_env,
        key_present=key_present,
    )


async def _collect_models(
    workspace: Workspace, *, refresh: bool
) -> tuple[list[Any], str, str | None, str]:
    from panda_core.model_catalog import CAPTURED_AT, snapshot_models
    from panda_core.provider import provider_for_config

    provider = provider_for_config(workspace.config)
    try:
        models = await provider.list_models()
        return models, "live", None, ""
    except PandaError as exc:
        if refresh:
            raise
        return snapshot_models(), "snapshot", exc.message, CAPTURED_AT
    finally:
        await provider.aclose()


@app.command("status")
@handle
def status_command(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    _status(root=root, json_output=json_output)


def _status(root: Path | None, *, json_output: bool) -> None:
    try:
        workspace = _load_workspace(root)
    except ConfigError as exc:
        if json_output:
            render.print_json(
                {
                    "ok": False,
                    "code": exc.code,
                    "message": exc.message,
                    "hint": exc.hint,
                }
            )
            raise typer.Exit(0) from None
        render.banner(__version__)
        typer.echo("not a Panda workspace")
        typer.echo(f"hint: {exc.hint}")
        raise typer.Exit(0) from None
    last = SessionLog.latest(
        workspace.sessions_dir, redact_enabled=workspace.config.logging.redact
    )
    last_summary = last.summary() if last else None
    info = workspace.describe()
    from panda_core.provider import status_snapshot

    info["provider"] = status_snapshot()
    info["provider"]["model"] = workspace.config.model
    if json_output:
        render.print_json(
            {
                "ok": True,
                "workspace": info,
                "last_session": last_summary.to_dict() if last_summary else None,
            }
        )
        return
    render.banner(__version__)
    render.status_panel(info, last_summary)


@app.command("bench")
@handle
def bench_command(
    json_output: bool = typer.Option(False, "--json", help="Emit a JSON report."),
    baseline: Path = typer.Option(
        Path("bench/baseline.json"),
        "--baseline",
        help="Baseline file to compare against.",
    ),
    update_baseline: bool = typer.Option(
        False, "--update-baseline", help="Rewrite the baseline from this run."
    ),
    tolerance: float = typer.Option(
        0.0, "--tolerance", min=0.0, max=100.0, help="Allowed regression, in percent."
    ),
    case: str | None = typer.Option(None, "--case", help="Run one case by name."),
) -> None:
    import json

    from panda_core.bench import (
        BUILTIN_CASES,
        Regression,
        baseline_payload,
        compare_baseline,
        load_baseline,
        run_bench,
    )

    selected = BUILTIN_CASES
    if case is not None:
        selected = tuple(item for item in BUILTIN_CASES if item.name == case)
        if not selected:
            names = ", ".join(item.name for item in BUILTIN_CASES)
            raise UsageError(f"unknown bench case: {case}", hint=f"available: {names}")
    results = run_bench(selected)
    stored = load_baseline(baseline)
    if update_baseline:
        baseline.parent.mkdir(parents=True, exist_ok=True)
        baseline.write_text(
            json.dumps(baseline_payload(results), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        stored = load_baseline(baseline)
    regressions: list[Regression] = []
    if not update_baseline and stored is not None:
        regressions = compare_baseline(results, stored, tolerance)
    payload = {
        "ok": not regressions,
        "baseline": str(baseline),
        "baseline_exists": stored is not None,
        "tolerance_pct": tolerance,
        "cases": [item.to_dict() for item in results],
        "regressions": [item.to_dict() for item in regressions],
    }
    if json_output:
        render.print_json(payload)
    else:
        for item in results:
            typer.echo(
                f"{item.case:<14} {item.status:<10} steps={item.steps} "
                f"tools={item.tool_calls} prompt={item.prompt_tokens} "
                f"cache_read={item.cache_read_tokens} trims={item.trim_events} "
                f"{item.duration_ms}ms"
            )
        if stored is None:
            typer.echo(f"no baseline at {baseline}; --update-baseline writes one")
        for item in regressions:
            typer.echo(f"regression: {item.case} {item.metric} {item.baseline} -> {item.current}")
        typer.echo("ok" if not regressions else "regressions found")
    if regressions:
        raise typer.Exit(code=1)


@app.command("version")
def version_command() -> None:
    typer.echo(f"panda {__version__}")


@app.command("brand")
def brand_command() -> None:
    render.banner(__version__)
    typer.echo(f"panda {__version__} · evidence harness · fail-closed by construction")


# ---- session -----------------------------------------------------------------
@session_app.command("start")
@handle
def session_start(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    label: str = typer.Option("", "--label", help="Human-readable session label."),
    private: bool = typer.Option(False, "--private", help="Mark this session as private."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    workspace = _load_workspace(root, require_init=True)
    log = _create_session(workspace, label, private=private)
    payload = {"ok": True, "session_id": log.session_id, "path": str(log.path)}
    if json_output:
        render.print_json(payload)
    else:
        typer.echo(f"session {log.session_id}")
        typer.echo(str(log.path))


@session_app.command("list")
@handle
def session_list(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    limit: int = typer.Option(20, "--limit", min=1, max=500, help="Maximum sessions."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    workspace = _load_workspace(root)
    summaries = list_sessions(
        workspace.sessions_dir, redact_enabled=workspace.config.logging.redact
    )[:limit]
    if json_output:
        render.print_json({"ok": True, "sessions": [item.to_dict() for item in summaries]})
    else:
        render.sessions_table(summaries)


@session_app.command("show")
@handle
def session_show(
    session_id: str = typer.Argument(..., help="Session id or 'latest'."),
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    limit: int = typer.Option(20, "--limit", min=1, max=500, help="Maximum events to show."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    workspace = _load_workspace(root)
    log = SessionLog.resolve(
        workspace.sessions_dir, session_id, redact_enabled=workspace.config.logging.redact
    )
    summary = log.summary()
    verification = log.verify()
    events = list(log.events())[-limit:]
    if json_output:
        render.print_json(
            {
                "ok": verification.ok,
                "summary": summary.to_dict(),
                "verification": verification.to_dict(),
                "events": [event.to_record() for event in events],
            }
        )
        return
    render.session_detail(summary, verification, events)


@session_app.command("verify")
@handle
def session_verify(
    session_id: str | None = typer.Argument(None, help="Session id or 'latest'; default: all."),
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    workspace = _load_workspace(root)
    if session_id:
        logs = [
            SessionLog.resolve(
                workspace.sessions_dir,
                session_id,
                redact_enabled=workspace.config.logging.redact,
                strict=False,
            )
        ]
    else:
        # strict=False: a log with a damaged tail is opened so verify can report it.
        logs = [
            SessionLog.open(path, redact_enabled=workspace.config.logging.redact, strict=False)
            for path in sorted(workspace.sessions_dir.glob("s_*.jsonl"))
        ]
    verifications = [log.verify() for log in logs]
    if json_output:
        render.print_json(
            {
                "ok": all(item.ok for item in verifications),
                "sessions": [item.to_dict() for item in verifications],
            }
        )
    elif verifications:
        render.verify_table(verifications)
    else:
        typer.echo("no sessions found")
    raise typer.Exit(0 if all(item.ok for item in verifications) else 1)


@session_app.command("recover")
@handle
def session_recover(
    session_id: str = typer.Argument(..., help="Session id or 'latest'."),
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
    set_aside: bool = typer.Option(
        False,
        "--set-aside",
        help="Move an unanchored event that cannot be adopted out of the log instead.",
    ),
) -> None:
    """Adopt a single event left unanchored by a crash and record `session.recovered`.

    An unanchored approval or policy decision, or an event dated out of order, is
    never adopted. `--set-aside` keeps the anchored history, moves that event to
    `set-aside/<session>.jsonl` and records it in `session.recovered`.
    """

    workspace = _load_workspace(root)
    # strict=False: a tail cut short by a crash is what recovery repairs.
    log = SessionLog.resolve(
        workspace.sessions_dir,
        session_id,
        redact_enabled=workspace.config.logging.redact,
        strict=False,
    )
    recovered = log.recover(set_aside=set_aside)
    # What recovery did is reported by recover itself, under the ledger lock.
    moved = log.last_recovery == "set_aside"
    payload = {"ok": True, "session_id": log.session_id, "recovered": recovered}
    if moved:
        payload["set_aside"] = log.last_recovery_file
    if log.last_recovery == "repaired":
        payload["repaired"] = "line_ending"
    if json_output:
        render.print_json(payload)
    elif moved:
        typer.echo(
            f"recovered {log.session_id}: the unrecoverable line was set aside in "
            f"{log.last_recovery_file} and recorded"
        )
    elif log.last_recovery == "repaired":
        typer.echo(f"recovered {log.session_id}: restored the line ending a crash removed")
    elif recovered:
        typer.echo(f"recovered {log.session_id}: one unanchored event adopted and recorded")
    else:
        typer.echo(f"nothing to recover in {log.session_id}")


@session_app.command("close")
@handle
def session_close(
    session_id: str = typer.Argument(..., help="Session id or 'latest'."),
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    status: str = typer.Option("completed", "--status", help="Completion status."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    workspace = _load_workspace(root)
    log = SessionLog.resolve(
        workspace.sessions_dir, session_id, redact_enabled=workspace.config.logging.redact
    )
    event = log.close(status)
    payload = {"ok": True, "session_id": log.session_id, "closed_at": event.ts, "status": status}
    if json_output:
        render.print_json(payload)
    else:
        typer.echo(f"closed {log.session_id} ({status})")


# ---- policy ------------------------------------------------------------------
def _policy_engine(workspace: Workspace) -> tuple[PolicyEngine, str]:
    from panda_core.policy import engine_for, load_policy_or_default

    policy, from_file = load_policy_or_default(workspace.policy_path)
    engine = engine_for(workspace, policy, from_file=from_file)
    return engine, "file" if from_file else "built-in default"


@policy_app.command("check")
@handle
def policy_check(
    action: str = typer.Argument(
        ...,
        help=f"Enforced: {', '.join(sorted(ENFORCED_ACTIONS))}. Planned (no tool applies "
        f"them yet): {', '.join(sorted(PLANNED_ACTIONS))}.",
    ),
    resource: str = typer.Argument(..., help="Path, shell command, or tool name."),
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    approve: bool = typer.Option(False, "--approve", help="Allow an ask decision once."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    workspace = _load_workspace(root)
    engine, source = _policy_engine(workspace)
    normalized = (
        workspace.relative_resource(resource)
        if action in {"read", "write", "edit", "delete"} and resource
        else resource
    )
    decision = engine.decide(action, normalized)
    if approve and decision.effect == "ask":
        decision = engine.authorize(action, normalized, approved=True)
    payload = decision.to_dict()
    payload["policy_source"] = source
    payload["workspace_policy_trusted"] = source == "file" and engine.baseline is None
    payload["approved"] = approve
    payload["enforced"] = action in ENFORCED_ACTIONS  # R2-410
    if json_output:
        render.print_json(payload)
    else:
        render.decision_panel(decision)
        if not payload["enforced"]:
            typer.echo(
                f"note: no tool applies `{action}` yet; this rule describes a planned control"
            )
        if decision.effect == "ask":
            typer.echo("hint: rerun with --approve to allow this action once")
        elif decision.effect in {"deny", "hard_deny"}:
            typer.echo("hint: this action is blocked; do not retry it through another tool")
    raise typer.Exit(0 if decision.effect == "allow" else 5)


@policy_app.command("explain")
@handle
def policy_explain(
    action: str = typer.Argument(..., help="Policy action."),
    resource: str = typer.Argument(..., help="Path, shell command, or tool name."),
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    workspace = _load_workspace(root)
    engine, source = _policy_engine(workspace)
    normalized = (
        workspace.relative_resource(resource)
        if action in {"read", "write", "edit", "delete"} and resource
        else resource
    )
    decision = engine.decide(action, normalized)
    # An untrusted workspace file is checked against the built-in policy too, and
    # its rule can be the one that decided: list those matches as well.
    matched, baseline = engine.explain(action, normalized)
    if json_output:
        render.print_json(
            {
                "ok": True,
                "policy_source": source,
                "workspace_policy_trusted": source == "file" and engine.baseline is None,
                "decision": decision.to_dict(),
                "matching_rules": [rule.to_dict() for rule in matched],
                "baseline_rules": [rule.to_dict() for rule in baseline],
            }
        )
    else:
        render.rules_table([*matched, *baseline], decision)


@policy_app.command("show")
@handle
def policy_show(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    from panda_core.policy import load_policy_or_default

    workspace = _load_workspace(root)
    policy, from_file = load_policy_or_default(workspace.policy_path)
    if json_output:
        render.print_json(
            {
                "ok": True,
                "source": "file" if from_file else "built-in default",
                "path": str(workspace.policy_path),
                "policy": policy.to_dict(),
            }
        )
        return
    typer.echo(f"policy: {'file' if from_file else 'built-in default'} ({workspace.policy_path})")
    render.rules_table(policy.rules)


@policy_app.command("trust")
@handle
def policy_trust(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    show: bool = typer.Option(
        False, "--show", help="List what trusting would allow; change nothing."
    ),
    revoke: bool = typer.Option(
        False, "--revoke", help="Withdraw trust in this workspace's policy."
    ),
    yes: bool = typer.Option(False, "--yes", help="Trust without the typed confirmation."),
    sha256: str | None = typer.Option(
        None,
        "--sha256",
        help="Trust only the revision with this policy_sha256 (from --show), so a file "
        "changed after it was reviewed is refused.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Trust this workspace's policy file, so its allow rules apply.

    Untrusted, a workspace policy can only tighten the built-in policy. Trust is
    stored outside the workspace and bound to the file's SHA-256: editing the file
    withdraws it. The floor and the shell classifier always apply.
    """

    from panda_core.policy import load_policy
    from panda_core.trust import (
        dropped_rules,
        grant,
        is_trusted_digest,
        is_wildcard,
        loosening_rules,
    )
    from panda_core.trust import revoke as drop

    workspace = _load_workspace(root)
    if revoke:
        removed = drop(workspace.root)
        if json_output:
            render.print_json({"ok": True, "revoked": removed})
        else:
            typer.echo("trust withdrawn" if removed else "this workspace was not trusted")
        return
    if not workspace.policy_path.is_file():
        raise ConfigError(
            "this workspace has no policy file; the built-in policy applies",
            hint="nothing to trust",
        )
    # Everything below, the grant included, is about this one parsed revision.
    policy = load_policy(workspace.policy_path)
    digest = str(policy.source_sha256)
    if sha256 is not None and sha256.strip().lower() != digest:
        from panda_core.trust import PolicyChangedError

        raise PolicyChangedError(
            f"{workspace.policy_path} is not the revision with sha256 {sha256.strip()}; "
            "nothing was trusted",
            hint="review it again with `panda policy trust --show`",
        )
    rules = loosening_rules(policy)
    dropped = dropped_rules(policy)
    trusted = is_trusted_digest(workspace.root, digest)
    listing = [
        {**rule.to_dict(), "wildcard": is_wildcard(rule), "change": rule.effect}
        for rule in rules
    ] + [{**rule.to_dict(), "wildcard": False, "change": "dropped"} for rule in dropped]
    if json_output and (show or not yes):
        render.print_json(
            {"ok": True, "trusted": trusted, "policy_sha256": digest, "loosening_rules": listing}
        )
        return
    if not json_output:
        render.trust_listing(workspace.policy_path, listing, trusted=trusted)
    if show:
        return
    if not listing:
        if not json_output:
            typer.echo("nothing to trust: the file only tightens the built-in policy")
        else:
            render.print_json({"ok": True, "trusted": trusted, "loosening_rules": []})
        return
    if not yes:
        if not sys.stdin.isatty():
            raise ConfigError(
                "trusting a policy needs a person at the terminal",
                hint="rerun interactively, or pass --yes --sha256 <policy_sha256> after "
                "reading `panda policy trust --show --json`",
            )
        word = "trust " + workspace.root.name if any(r["wildcard"] for r in listing) else "trust"
        answer = typer.prompt(f"type `{word}` to trust these rules", default="", show_default=False)
        if answer.strip() != word:
            typer.echo("not trusted")
            raise typer.Exit(code=5)
    digest = grant(workspace.root, workspace.policy_path, expected_sha256=digest)
    if json_output:
        render.print_json({"ok": True, "trusted": True, "policy_sha256": digest})
    else:
        typer.echo(f"trusted policy sha256 {digest[:16]}; editing the file withdraws trust")


# ---- study -------------------------------------------------------------------
@study_app.command("list")
@handle
def study_list(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    track: str | None = typer.Option(None, "--track", help="public, simulated, or real."),
    status: str | None = typer.Option(None, "--status", help="planned, active, or done."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    from panda_core.registry import load_registry

    workspace = _load_workspace(root)
    studies = load_registry(workspace.root)
    if track:
        studies = [study for study in studies if study.track == track]
    if status:
        studies = [study for study in studies if study.status == status]
    if json_output:
        render.print_json({"ok": True, "studies": [study.to_dict() for study in studies]})
    else:
        render.study_table(studies)


@study_app.command("show")
@handle
def study_show(
    study_id: str = typer.Argument(..., help="Registered study id."),
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    from panda_core.registry import find_study, load_study_card

    workspace = _load_workspace(root)
    study = find_study(workspace.root, study_id)
    card = load_study_card(study, workspace.root)
    if json_output:
        payload = study.to_dict()
        payload["frontmatter"] = card["frontmatter"]
        payload["body"] = card["body"]
        render.print_json({"ok": True, "study": payload})
    else:
        render.study_detail(study, card)


# ---- MCP ---------------------------------------------------------------------
@mcp_app.command("serve")
@handle
def mcp_serve(
    root: Path | None = typer.Option(None, "--root", "-r", help="Corpus root (default: cwd)."),
    session: Path | None = typer.Option(
        None, "--session", help="Append MCP tool calls to this session file."
    ),
    transport: str = typer.Option(
        "stdio",
        "--transport",
        help="stdio or streamable-http (loopback only).",
    ),
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Loopback host for streamable-http."
    ),
    port: int = typer.Option(
        8765, "--port", min=1, max=65535, help="Port for streamable-http."
    ),
) -> None:
    from panda_core.mcp_server import serve

    serve(
        _root_value(root),
        session_file=session,
        transport=transport,
        host=host,
        port=port,
    )


@mcp_app.command("tools")
def mcp_tools() -> None:
    render.print_json(
        {
            "server": "panda",
            "direct_tools": [
                "workspace_info",
                "validate",
                "policy_check",
                "study_list",
                "study_show",
                "session_note",
            ],
            "opencode_tools": [
                "panda_workspace_info",
                "panda_validate",
                "panda_policy_check",
                "panda_study_list",
                "panda_study_show",
                "panda_session_note",
            ],
            "transports": ["stdio", "streamable-http"],
            "http_path": "/mcp",
            "resources": ["panda://workspace", "panda://studies"],
        }
    )


def main() -> None:
    _configure_stdio()
    app()


def _configure_stdio() -> None:
    """Emit UTF-8 even on legacy Windows code pages and redirected pipes."""

    import sys

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        with contextlib.suppress(OSError, ValueError):
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    main()
