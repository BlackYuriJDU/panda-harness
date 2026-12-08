"""Write the provider shadow corpus with Python parser output (R3, provider).

Usage: python scripts/shadow_provider.py --out <dir>

Writes stream.sse + cases.json and prints:
{"stream": ..., "cases": ..., "expected": [...]}
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from panda_core.shadow import build_shadow_provider  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build_shadow_provider(args.out), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
