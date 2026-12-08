"""Write the golden corpus from the Python oracle (R0).

Usage: python scripts/generate_goldens.py [--check]

`--check` compares the committed files with a fresh build and exits 1 on drift.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from panda_core.goldens import build_goldens  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    directory = REPO / "goldens"
    layers = build_goldens()
    if args.check:
        drifted = []
        for name, payload in layers.items():
            path = directory / f"{name}.json"
            stored = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
            if stored != payload:
                drifted.append(name)
        if drifted:
            print(f"goldens out of date: {', '.join(sorted(drifted))}")
            return 1
        print(f"goldens current: {', '.join(sorted(layers))}")
        return 0
    directory.mkdir(parents=True, exist_ok=True)
    for name, payload in layers.items():
        path = directory / f"{name}.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(f"wrote {path.relative_to(REPO).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
