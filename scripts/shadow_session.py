"""Write a deterministic session for the R3 shadow diff.

Usage: python scripts/shadow_session.py --out <dir>

Prints one JSON object: {"session": "<path>", "normalized": {...}}.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from panda_core.shadow import build_shadow_session  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    path, projection = build_shadow_session(args.out)
    print(json.dumps({"session": str(path), "normalized": projection}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
