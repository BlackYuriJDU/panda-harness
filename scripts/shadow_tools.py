"""Write the tools shadow corpus with Python outputs (R3, tools layer).

Usage: python scripts/shadow_tools.py --out <dir>

Creates <dir>/workspace with deterministic files and <dir>/cases.json with the
expected read_file/list_files results. Prints the same JSON contract.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from panda_core.shadow import build_shadow_tools  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build_shadow_tools(args.out), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
