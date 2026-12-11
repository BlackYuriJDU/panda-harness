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


def test_scaffold_validator_reports_every_required_check(tmp_path: Path) -> None:
    # The validator contract refuses a report that omits or skips a required
    # check (VAL-001), so the scaffold must run all of them.
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    from panda_core.validator import UNCONDITIONAL_CHECKS

    root = tmp_path / "corpus-copy"
    shutil.copytree(EXAMPLE, root)
    report = Validator(root, script=root / "corpus" / "validation" / "validate.mjs").run()
    names = {check.name for check in report.checks if not check.skipped}
    assert set(UNCONDITIONAL_CHECKS) <= names
    assert report.ok is True


def test_scaffold_validator_flags_a_planted_credential(tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    root = tmp_path / "corpus-copy"
    shutil.copytree(EXAMPLE, root)
    (root / "corpus" / "studies" / "leak.md").write_text(
        "token: sk-" + "x" * 32 + "\n", encoding="utf-8"
    )
    report = Validator(root, script=root / "corpus" / "validation" / "validate.mjs").run()
    assert report.ok is False
    secrets = next(check for check in report.checks if check.name == "secrets")
    assert secrets.ok is False
    assert "corpus/studies/leak.md" in secrets.reason
