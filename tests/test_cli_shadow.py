"""R3 CLI rung: version output and the usage-error exit code are stable."""

from __future__ import annotations

from pathlib import Path

from panda_cli.shadow import USAGE_ERROR, build_shadow_cli
from panda_core.version import __version__


def test_cli_shadow_contract_is_deterministic(tmp_path: Path) -> None:
    built = build_shadow_cli(tmp_path / "cli")
    expected = built["expected"]
    assert expected["version"]["exit"] == 0
    assert expected["version"]["stdout"] == f"panda {__version__}"
    assert expected["usage_error"]["exit"] == USAGE_ERROR
    assert built["expected"] == build_shadow_cli(tmp_path / "cli2")["expected"]
