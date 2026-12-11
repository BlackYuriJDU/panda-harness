"""A content hash of the corpus, for the ledger (LED-001).

The ledger proves the sequence of events; this adds the state they left behind. The
hash covers every regular file under `corpus/`, as (relative path, SHA-256 of the
bytes), in sorted order, so two copies of the same corpus hash alike wherever they
live. The ledger, `.panda/` and anything outside `corpus/` are not part of it.

The walk stops after MAX_FILES files and skips files larger than MAX_FILE_BYTES or
that vanish while it runs. Then `truncated` is set: the digest covers only the
files it lists, so it cannot show that the whole corpus is unchanged.

`git write-tree` is not used: it hashes the index, which misses unstaged work, and
it writes objects into `.git`.
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path

SCOPE = "corpus"
MAX_FILES = 20_000
MAX_FILE_BYTES = 64 * 1024 * 1024
# Only `.git` is skipped (the floor denies writes to it). node_modules, .venv and
# __pycache__ under corpus/ are code the agent can write and the validator can load,
# so they are part of the state (R2-226).
_SKIP_DIRS = frozenset({".git"})


@dataclass(frozen=True)
class TreeHash:
    digest: str
    files: int
    truncated: bool


# Only where st_ctime is the inode change time (POSIX).
_CACHE_TRUSTED = sys.platform != "win32"


def file_sha256(path: Path) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def tree_hash(root: Path, cache: dict[str, tuple[object, ...]] | None = None) -> TreeHash:
    """Hash `root/corpus`.

    `cache` maps a path to (ctime_ns, mtime_ns, size, inode, sha) to skip rehashing.
    ctime and the inode change on any write or replace and cannot be set back by
    the writer, unlike mtime (R2-226). Windows `os.stat` reports the creation
    time as `st_ctime` and exposes no change time, so no stat field proves a
    same-size rewrite with mtime put back; there the cache is not trusted and
    every file is hashed.
    """

    base = root / SCOPE
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    truncated = False
    if base.is_dir():
        for current, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
            for name in sorted(names):
                path = Path(current) / name
                if path.is_symlink():
                    continue
                if not path.is_file():
                    if not path.exists():
                        truncated = True  # listed by the walk, gone before the check
                    continue
                if len(entries) >= MAX_FILES:
                    truncated = True
                    break
                try:
                    stat = path.stat()
                    if stat.st_size > MAX_FILE_BYTES:
                        truncated = True
                        continue
                    key = str(path)
                    identity = (stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size, stat.st_ino)
                    hit = cache.get(key) if cache is not None and _CACHE_TRUSTED else None
                    if hit and tuple(hit[:4]) == identity:
                        digest = str(hit[4])
                    else:
                        digest = file_sha256(path)
                        # The cache is never read where it cannot be trusted, so
                        # filling it there would only hold memory.
                        if cache is not None and _CACHE_TRUSTED:
                            cache[key] = (*identity, digest)
                except OSError:
                    # A file removed or replaced during the walk (a package update
                    # under node_modules) leaves the hash incomplete, not the turn.
                    truncated = True
                    continue
                seen.add(key)
                entries.append((path.relative_to(root).as_posix(), digest))
            if truncated and len(entries) >= MAX_FILES:
                break
    if cache is not None:
        for stale in [key for key in cache if key not in seen]:
            del cache[stale]
    outer = hashlib.sha256()
    for relative, digest in sorted(entries):
        outer.update(f"{relative}\0{digest}\n".encode())
    return TreeHash(outer.hexdigest(), len(entries), truncated)
