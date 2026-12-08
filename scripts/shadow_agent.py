"""Write the agent-loop shadow corpus with Python oracle output (R3, agent).

Usage: python scripts/shadow_agent.py --out <dir>

Writes cases.json with trim and budget cases plus expected results.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from panda_core.shadow import build_shadow_agent  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build_shadow_agent(args.out), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
