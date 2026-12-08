"""Write the policy shadow corpus with Python decisions (R3, policy layer).

Usage: python scripts/shadow_policy.py --out <dir>

Writes policy.json + cases.json and prints:
{"policy": ..., "cases": ..., "expected": [...]}

Shell/git structure-aware cases are excluded here; they are the next rung.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from panda_core.shadow import build_shadow_policy  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build_shadow_policy(args.out), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
