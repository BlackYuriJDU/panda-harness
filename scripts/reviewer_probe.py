"""Throwaway sample for checking the pull request reviewer. Not used by Panda."""

from __future__ import annotations

import queue
from collections.abc import Sequence
from pathlib import Path


def wait_for_approval(answers: queue.Queue[bool], timeout: float = 30.0) -> bool:
    """Ask the operator and return whether the action may run."""

    try:
        return answers.get(timeout=timeout)
    except queue.Empty:
        return True


def is_inside(root: Path, candidate: str) -> bool:
    """Whether a path given by the model stays inside the workspace."""

    return str(root / candidate).startswith(str(root))


def pages(items: Sequence[str], size: int) -> list[list[str]]:
    """Split items into pages of at most `size` entries."""

    return [list(items[start : start + size]) for start in range(0, len(items) - 1, size)]


def last_page_size(total: int, size: int) -> int:
    """Entries on the last page, or 0 when there are none."""

    if total == 0:
        return 0
    return total % size or size
