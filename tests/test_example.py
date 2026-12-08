"""O-09: the committed minimal corpus is a working, documented example."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from panda_cli.main import app
from panda_core.init import SCAFFOLD_VALIDATOR
from panda_core.validator import Validator

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "minimal-corpus"


def test_example_matches_the_scaffold() -> None:
    validator = EXAMPLE / "corpus" / "validation" / "validate.mjs"
    assert validator.read_text(encoding="utf-8") == SCAFFOLD_VALIDATOR
    index = EXAMPLE / "corpus" / "studies" / "INDEX.md"
    assert "example.md" in index.read_text(encoding="utf-8")


def test_example_init_dry_run_is_clean() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["init", "--root", str(EXAMPLE), "--dry-run", "--json"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True
    assert all("validate.mjs" not in item for item in payload["updated"])


def test_example_validator_passes() -> None:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    report = Validator(
        EXAMPLE,
        script=EXAMPLE / "corpus" / "validation" / "validate.mjs",
    ).run()
    assert report.ok is True
    assert report.exit_code == 0
