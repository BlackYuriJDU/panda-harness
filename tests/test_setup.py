"""O-06: `panda setup` takes an empty directory to a green doctor."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from panda_cli.main import app
from panda_core.credentials import credentials_path
from panda_core.setup import run_setup
from panda_core.workspace import Workspace

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def empty_root(tmp_path: Path) -> Path:
    root = tmp_path / "new-corpus"
    root.mkdir()
    return root


def test_setup_scaffolds_and_reports_green(tmp_path: Path) -> None:
    root = empty_root(tmp_path)
    result = run_setup(root, no_input=True)
    assert (root / "corpus" / "validation" / "validate.mjs").is_file()
    assert (root / "corpus" / "studies" / "INDEX.md").is_file()
    assert (root / ".panda" / "config.json").is_file()
    assert result.auth_source == "skipped"
    assert result.model == "opencode-go/deepseek-v4.1-flash"
    assert result.doctor.ok is True
    assert result.to_dict()["ok"] is True


def test_setup_is_idempotent(tmp_path: Path) -> None:
    root = empty_root(tmp_path)
    run_setup(root, no_input=True)
    validator = root / "corpus" / "validation" / "validate.mjs"
    before = validator.read_bytes()
    second = run_setup(root, no_input=True)
    assert validator.read_bytes() == before
    assert second.init.created == []
    assert second.doctor.ok is True


def test_setup_detects_the_environment_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-" + "e" * 24)
    result = run_setup(empty_root(tmp_path), no_input=True)
    assert result.auth_source == "environment"


def test_setup_stores_a_prompted_key(tmp_path: Path) -> None:
    secret = "sk-" + "p" * 24
    result = run_setup(
        empty_root(tmp_path),
        no_input=False,
        ask_key=lambda env_name: secret,
    )
    assert result.auth_source == "stored now"
    stored = credentials_path().read_text(encoding="utf-8")
    assert secret in stored


def test_cli_setup_no_input_is_green_and_json(tmp_path: Path) -> None:
    root = empty_root(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ["setup", "--root", str(root), "--no-input", "--json"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["auth_source"] == "skipped"
    assert Workspace.from_root(root).initialized is True


def cli_json(output: str) -> dict:
    start = output.find("{")
    assert start >= 0, output
    return json.loads(output[start:])


def test_cli_setup_scripted_prompts(tmp_path: Path) -> None:
    root = empty_root(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["setup", "--root", str(root), "--json"],
        input="opencode-go/deepseek-v4.1-flash\n\n",
    )
    assert result.exit_code == 0, result.stdout
    payload = cli_json(result.stdout)
    assert payload["model"] == "opencode-go/deepseek-v4.1-flash"
    assert payload["auth_source"] == "skipped"
