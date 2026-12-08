"""CLI shadow (R3): the version string and the usage-error exit code.

The TUI and the full command surface are R4 work: they need the Rust CLI to
implement the commands first. This rung freezes the two contracts that already
have a source of truth in the repo.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from panda_cli.main import app

USAGE_ERROR = 2


def build_shadow_cli(root: Path) -> dict[str, Any]:
    """Run the real CLI in-process and freeze version + usage exit codes."""

    root.mkdir(parents=True, exist_ok=True)
    runner = CliRunner()
    version = runner.invoke(app, ["version"])
    usage = runner.invoke(app, ["definitely-not-a-command"])
    payload = {
        "schema": "panda.shadow.cli.v1",
        "version_file": "src/panda_core/version.py",
        "expected": {
            "version": {"exit": version.exit_code, "stdout": version.output.strip()},
            "usage_error": {"exit": usage.exit_code},
        },
    }
    cases_path = root / "cases.json"
    cases_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {"cases": str(cases_path), "expected": payload["expected"]}
