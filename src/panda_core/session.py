"""Append-only, hash-chained session ledger with a tail anchor.

Each session is a JSONL file. Every record commits to the previous record's
hash, so edits and reordering are detectable. A separate anchor file pins the
tail, which makes truncation detectable too. The anchor is updated after every
append; a missing anchor is a warning (legacy logs), a mismatched anchor is an
error.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from panda_core.atomic import atomic_write_json, canonical_json, ensure_dir, file_lock
from panda_core.errors import ConfigError, SessionIntegrityError
from panda_core.redact import redact

SESSION_SCHEMA = "panda.session.event.v1"
ANCHOR_SCHEMA = "panda.session.anchor.v1"
SESSION_ID_RE = re.compile(r"^s_[A-Za-z0-9_]{6,80}$")
EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.]{2,63}$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
TAIL_WINDOW = 128 * 1024
MAX_TAIL_BYTES = 256 * 1024 * 1024
SET_ASIDE_DIR = "set-aside"


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_session_id(now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    return f"s_{stamp}_{secrets.token_hex(3)}"


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def event_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SessionEvent:
    schema: str
    seq: int
    ts: str
    session_id: str
    type: str
    data: dict[str, Any]
    prev: str | None
    hash: str

    def to_record(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "seq": self.seq,
            "ts": self.ts,
            "session_id": self.session_id,
            "type": self.type,
            "data": self.data,
            "prev": self.prev,
            "hash": self.hash,
        }

    def hash_payload(self) -> dict[str, Any]:
        record = self.to_record()
        record.pop("hash")
        return record

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> SessionEvent:
        return cls(
            schema=str(record["schema"]),
            seq=int(record["seq"]),
            ts=str(record["ts"]),
            session_id=str(record["session_id"]),
            type=str(record["type"]),
            data=record["data"],
            prev=record.get("prev"),
            hash=str(record["hash"]),
        )


@dataclass(frozen=True)
class VerifyIssue:
    code: str
    message: str
    seq: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.seq is not None:
            payload["seq"] = self.seq
        return payload


@dataclass(frozen=True)
class SessionVerification:
    session_id: str
    path: str
    ok: bool
    count: int
    last_hash: str | None
    anchor_ok: bool | None
    errors: list[VerifyIssue] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "session_id": self.session_id,
            "path": self.path,
            "events": self.count,
            "last_hash": self.last_hash,
            "anchor_ok": self.anchor_ok,
            "errors": [issue.to_dict() for issue in self.errors],
        }


@dataclass(frozen=True)
class SessionSummary:
    session_id: str
    path: str
    label: str
    started_at: str | None
    ended_at: str | None
    events: int
    closed: bool
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "path": self.path,
            "label": self.label,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "events": self.events,
            "closed": self.closed,
            "size_bytes": self.size_bytes,
        }


class SessionLog:
    """Single-writer-friendly append-only log; safe across processes via a lock."""

    def __init__(
        self,
        path: Path,
        *,
        session_id: str | None = None,
        redact_enabled: bool = True,
        strict: bool = True,
    ):
        self.path = path.resolve()
        self.session_id = session_id or self.path.stem
        self.redact_enabled = redact_enabled
        if not SESSION_ID_RE.match(self.session_id):
            raise ConfigError(f"invalid session id: {self.session_id}")
        self.anchor_path = self.path.with_suffix(".anchor.json")
        self.lock_path = self.path.with_suffix(".lock")
        self._tail_type: str | None = None
        self._tail_ts: str | None = None
        # What the last `recover()` did: "adopted", "set_aside" or None.
        self.last_recovery: str | None = None
        # The archive a set-aside wrote to, relative to the sessions folder.
        self.last_recovery_file: str | None = None
        self._tail_closed = False
        try:
            self._tail: tuple[int, str] | None = self._read_tail()
        except SessionIntegrityError:
            # `session verify` opens a damaged log to report it; every write still
            # re-reads the tail strictly under the lock.
            if strict:
                raise
            self._tail = None
        self._size = self.path.stat().st_size if self.path.exists() else 0

    # ---- construction ----
    @classmethod
    def create(
        cls,
        sessions_dir: Path,
        *,
        label: str = "",
        metadata: dict[str, Any] | None = None,
        private: bool = False,
        redact_enabled: bool = True,
        session_id: str | None = None,
    ) -> SessionLog:
        ensure_dir(sessions_dir)
        sid = session_id or new_session_id()
        path = sessions_dir / f"{sid}.jsonl"
        if path.exists():
            raise ConfigError(f"session already exists: {sid}")
        log = cls(path, session_id=sid, redact_enabled=redact_enabled)
        log.append(
            "session.start",
            {
                "label": label,
                "private": private,
                "metadata": _jsonable(metadata or {}),
            },
        )
        return log

    @classmethod
    def open(cls, path: Path, *, redact_enabled: bool = True, strict: bool = True) -> SessionLog:
        if not path.is_file():
            raise ConfigError(f"session not found: {path}")
        return cls(path, redact_enabled=redact_enabled, strict=strict)

    @classmethod
    def latest(
        cls, sessions_dir: Path, *, redact_enabled: bool = True, strict: bool = True
    ) -> SessionLog | None:
        if not sessions_dir.is_dir():
            return None
        paths = sorted(
            (p for p in sessions_dir.glob("s_*.jsonl") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return cls.open(paths[0], redact_enabled=redact_enabled, strict=strict) if paths else None

    @classmethod
    def resolve(
        cls,
        sessions_dir: Path,
        identifier: str,
        *,
        redact_enabled: bool = True,
        strict: bool = True,
    ) -> SessionLog:
        if identifier == "latest":
            latest = cls.latest(sessions_dir, redact_enabled=redact_enabled, strict=strict)
            if latest is None:
                raise ConfigError("no sessions found", hint="run `panda session start`")
            return latest
        candidate = Path(identifier)
        if candidate.suffix == ".jsonl" and candidate.is_file():
            return cls.open(candidate, redact_enabled=redact_enabled, strict=strict)
        path = sessions_dir / f"{identifier}.jsonl"
        if path.is_file():
            return cls.open(path, redact_enabled=redact_enabled, strict=strict)
        raise ConfigError(f"session not found: {identifier}")

    # ---- reading ----
    def _read_tail(self) -> tuple[int, str] | None:
        self._tail_type = None
        self._tail_ts = None
        self._tail_closed = False
        if not self.path.is_file() or self.path.stat().st_size == 0:
            return None
        with open(self.path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            window = TAIL_WINDOW
            while True:
                window = min(size, window)
                handle.seek(size - window)
                chunk = handle.read()
                # The last event is complete once a newline precedes it (SES-001).
                if window == size or b"\n" in chunk.rstrip():
                    break
                if window >= MAX_TAIL_BYTES:
                    raise SessionIntegrityError(
                        f"last session event is larger than {MAX_TAIL_BYTES} bytes: {self.path}"
                    )
                window *= 4
        lines = [line for line in chunk.splitlines() if line.strip()]
        if not lines:
            return None
        try:
            record = json.loads(lines[-1].decode("utf-8"))
            seq = int(record["seq"])
            digest = str(record["hash"])
            tail_type = str(record["type"])
            tail_ts = str(record["ts"])
            data = record.get("data")
        except (UnicodeDecodeError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise SessionIntegrityError(
                f"cannot read session tail: {self.path}",
                hint="run `panda session verify` and restore a backup",
            ) from exc
        if not HASH_RE.match(digest):
            raise SessionIntegrityError(f"invalid tail hash in {self.path}")
        body = {key: value for key, value in record.items() if key != "hash"}
        if event_hash(body) != digest:
            # R2-224: a rewritten last line keeps its old `hash` field; recompute it.
            raise SessionIntegrityError(
                f"the last session event does not match its hash: {self.path}",
                hint="the session log was modified; run `panda session verify`",
            )
        self._tail_type, self._tail_ts = tail_type, tail_ts
        # A close stays a close when recovery adopted it: the marker that names the
        # adopted `session.end` is then the tail.
        self._tail_closed = tail_type == "session.end" or (
            tail_type == "session.recovered"
            and isinstance(data, dict)
            and data.get("adopted_type") == "session.end"
        )
        return seq, digest

    def _refresh_tail(self, *, force: bool = False) -> None:
        size = self.path.stat().st_size if self.path.exists() else 0
        if force or size != self._size:
            self._tail = self._read_tail()
            self._size = size

    def _load_anchor(self) -> dict[str, Any] | None:
        if not self.anchor_path.is_file():
            return None
        try:
            anchor = json.loads(self.anchor_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SessionIntegrityError(f"invalid session anchor: {self.anchor_path}") from exc
        if anchor.get("schema") != ANCHOR_SCHEMA:
            raise SessionIntegrityError(f"unsupported anchor schema: {self.anchor_path}")
        return anchor

    def _write_anchor(self, seq: int, digest: str) -> None:
        atomic_write_json(
            self.anchor_path,
            {
                "schema": ANCHOR_SCHEMA,
                "session_id": self.session_id,
                "seq": seq,
                "hash": digest,
                "updated_at": utc_now(),
            },
        )

    # ---- writing ----
    def append(self, event_type: str, data: dict[str, Any] | None = None) -> SessionEvent:
        if not EVENT_TYPE_RE.match(event_type):
            raise ConfigError(f"invalid event type: {event_type}")
        payload = _jsonable(data or {})
        if self.redact_enabled:
            payload = redact(payload)

        with file_lock(self.lock_path):
            return self._append_locked(event_type, payload)

    def _check_anchor(self) -> None:
        """Refuse to extend a log whose tail is not exactly what the anchor names.

        Accepting an anchor that is behind the tail would let the next legitimate
        append legitimize an event forged into the file (SES-003); a crash between
        fsync and the anchor needs the explicit `recover()` instead (SES-002).
        """

        anchor = self._load_anchor()
        if not anchor:
            return
        if self._tail is None:
            raise SessionIntegrityError(
                f"session anchor exists but the log is empty: {self.path}",
                hint="the session log was truncated; run `panda session verify`",
            )
        anchor_seq = int(anchor.get("seq", -1))
        if anchor_seq > self._tail[0]:
            raise SessionIntegrityError(
                f"session log is shorter than its anchor: {self.path}",
                hint="the session log was truncated; restore it from a backup",
            )
        if anchor_seq < self._tail[0]:
            raise SessionIntegrityError(
                f"session log has events beyond its anchor: {self.path}",
                hint="after a crash run `panda session recover`; otherwise the log was modified",
            )
        if anchor.get("hash") != self._tail[1]:
            raise SessionIntegrityError(
                f"session anchor does not match tail: {self.path}",
                hint="the session log was modified; run `panda session verify`",
            )

    def _append_locked(
        self, event_type: str, payload: dict[str, Any], *, check_anchor: bool = True
    ) -> SessionEvent:
        # Re-read the tail under the lock every time: a same-size rewrite of the last
        # line was invisible to the size-keyed cache of a long-lived writer (R2-224).
        self._refresh_tail(force=True)
        if check_anchor:
            self._check_anchor()
        if self._tail_closed and not (
            event_type == "session.recovered" and self._tail_type == "session.end"
        ):
            # R2-225: a closed session stays closed; appending after it broke verify.
            # Only recovery may follow an unanchored `session.end`, and only once.
            raise SessionIntegrityError(
                f"session {self.session_id} is closed; start a new session",
                hint="run `panda session start`",
            )
        seq = (self._tail[0] + 1) if self._tail else 1
        prev = self._tail[1] if self._tail else None
        ts = utc_now()
        if self._tail_ts and ts < self._tail_ts:
            # A clock set back must not date an event before the one it follows:
            # recovery reads a backdated event as an edit.
            ts = self._tail_ts
        record: dict[str, Any] = {
            "schema": SESSION_SCHEMA,
            "seq": seq,
            "ts": ts,
            "session_id": self.session_id,
            "type": event_type,
            "data": payload,
            "prev": prev,
        }
        digest = event_hash(record)
        record["hash"] = digest
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"

        ensure_dir(self.path.parent)
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        fd = os.open(self.path, flags, 0o600)
        encoded = line.encode("utf-8")
        offset = os.fstat(fd).st_size
        try:
            written = 0
            while written < len(encoded):  # os.write may be short (SES-002)
                chunk = os.write(fd, encoded[written:])
                if chunk <= 0:
                    raise SessionIntegrityError(
                        f"short write to session log: {self.path}",
                        hint="check free disk space; the partial line was rolled back",
                    )
                written += chunk
            os.fsync(fd)
        except BaseException:
            # Roll back a partial line so the hash chain never sees a truncated
            # record, then re-raise.
            try:
                os.ftruncate(fd, offset)
                os.fsync(fd)
            except OSError:
                pass
            raise
        finally:
            os.close(fd)
        self._tail = (seq, digest)
        self._tail_type, self._tail_ts = event_type, ts
        self._tail_closed = event_type == "session.end" or (
            event_type == "session.recovered" and payload.get("adopted_type") == "session.end"
        )
        self._size = self.path.stat().st_size
        self._write_anchor(seq, digest)
        return SessionEvent(
            schema=SESSION_SCHEMA,
            seq=seq,
            ts=ts,
            session_id=self.session_id,
            type=event_type,
            data=payload,
            prev=prev,
            hash=digest,
        )

    def recover(self, *, set_aside: bool = False) -> bool:
        """Adopt exactly one event that was written but never anchored.

        Only the crash window is recoverable: the chain must be intact, the anchor
        must name the event just before the tail, and nothing else may be wrong.
        The adopted event stays in the log and is named in a `session.recovered`
        event, so recovery is visible, never silent. Returns False if there was
        nothing to recover.

        An unanchored event that recovery may not adopt (an approval or policy
        decision, or one dated out of order) is refused. With `set_aside`, it is
        moved to `set-aside/<session>.jsonl` instead, the log is cut back to its
        anchored prefix, and `session.recovered` records what was set aside: the
        verified history is kept and the unverified event is not adopted.

        A last line a crash left without its newline is dealt with first: a whole
        event only gets its newline back; any other fragment is moved to
        `set-aside/<session>.torn` with `set_aside` (see `_repair_torn_tail`).
        """

        self.last_recovery = None
        self.last_recovery_file = None
        with file_lock(self.lock_path):
            torn = self._repair_torn_tail(set_aside)
            self._refresh_tail(force=True)
            anchor = self._load_anchor()
            if anchor is None or self._tail is None:
                return torn < 0
            anchor_seq, anchor_hash = int(anchor.get("seq", -1)), str(anchor.get("hash"))
            if (anchor_seq, anchor_hash) == self._tail:
                if self.verify().ok:
                    pending = self._last_set_aside()
                    if (
                        pending is not None
                        and pending.get("seq") == self._tail[0] + 1
                        and pending.get("prev") == self._tail[1]
                    ):
                        # A set-aside cut the log but stopped before recording it.
                        self._mark_set_aside(
                            int(pending["seq"]),
                            str(pending.get("hash")),
                            str(pending.get("type")),
                            anchor_seq,
                            "an interrupted set-aside was completed",
                        )
                        return True
                    if torn > 0:
                        self._mark_torn(torn, anchor_seq)
                        return True
                    cut = self._last_torn()
                    if (
                        torn == 0
                        and cut is not None
                        and cut.get("after_seq") == self._tail[0]
                        and cut.get("after_hash") == self._tail[1]
                        and _torn_record_ok(cut)
                    ):
                        # A torn line was cut, but the cut was never recorded.
                        self._mark_torn(int(cut.get("bytes", 0)), anchor_seq)
                        return True
                    if torn < 0:
                        self.last_recovery = "repaired"
                        return True
                    return False
                raise SessionIntegrityError(
                    f"cannot recover {self.path}: the hash chain is not intact",
                    hint="run `panda session verify`; restore a backup",
                )
            if anchor_seq != self._tail[0] - 1:
                raise SessionIntegrityError(
                    f"cannot recover {self.path}: the log is {self._tail[0] - anchor_seq} "
                    "events away from its anchor",
                    hint="only a single unanchored event is recoverable; restore a backup",
                )
            report = self.verify()
            if {issue.code for issue in report.errors} - {"anchor_mismatch"}:
                raise SessionIntegrityError(
                    f"cannot recover {self.path}: the hash chain is not intact",
                    hint="run `panda session verify`; restore a backup",
                )
            events = list(self.events())
            if events[-2].hash != anchor_hash:
                raise SessionIntegrityError(
                    f"cannot recover {self.path}: the anchor does not name the previous event"
                )
            adopted = events[-1]
            problem = _implausible_crash_event(events[-2], adopted)
            if problem and set_aside:
                self._set_aside(adopted, anchor_seq, problem)
                return True
            if problem:
                # R2-227: recovery adopts the one event a crash can leave unanchored;
                # it must not legitimise a backdated or approval event added by hand.
                raise SessionIntegrityError(
                    f"cannot recover {self.path}: {problem}",
                    hint=(
                        "restore a backup, or run `panda session recover --set-aside` to keep "
                        "the anchored history and move that event out of the log"
                    ),
                )
            self.last_recovery = "adopted"
            self._append_locked(
                "session.recovered",
                {
                    "adopted_seq": adopted.seq,
                    "adopted_hash": adopted.hash,
                    "adopted_type": adopted.type,
                    "adopted_ts": adopted.ts,
                    "anchor_seq": anchor_seq,
                },
                check_anchor=False,
            )
            return True

    @property
    def set_aside_path(self) -> Path:
        # A directory of its own keeps the archive out of session discovery
        # (`s_*.jsonl` in the sessions directory) and out of `latest`.
        return self.path.parent / SET_ASIDE_DIR / f"{self.session_id}.jsonl"

    def _last_set_aside(self) -> dict[str, Any] | None:
        """The last complete event in this session's set-aside archive, if any."""

        return _last_record(self.set_aside_path)

    def _set_aside(self, event: Any, anchor_seq: int, problem: str) -> None:
        """Move the unanchored last line out of the log (lock held by the caller).

        Three durable steps: the event is appended to the archive in full, the log
        is cut back to its anchor, and `session.recovered` records it. A retry after
        an interruption finds the archived event and does not archive it twice; one
        after the cut completes the record (`recover`).
        """

        size = self.path.stat().st_size
        window = min(size, MAX_TAIL_BYTES + 1)
        with open(self.path, "rb") as handle:
            handle.seek(size - window)
            chunk = handle.read()
        body = chunk.rstrip(b"\r\n")
        cut = body.rfind(b"\n")
        if cut < 0:
            raise SessionIntegrityError(f"cannot find the last event of {self.path}")
        offset = size - window + cut + 1
        line = chunk[cut + 1 :].rstrip(b"\r\n") + b"\n"
        archived = self._last_set_aside()
        if not (archived and archived.get("hash") == event.hash):
            self._archive(line)
        # Only once the whole event is safe elsewhere is it cut from the log.
        with open(self.path, "r+b") as handle:
            handle.truncate(offset)
            handle.flush()
            os.fsync(handle.fileno())
        self._refresh_tail(force=True)
        self._mark_set_aside(event.seq, event.hash, event.type, anchor_seq, problem)

    @property
    def torn_path(self) -> Path:
        return self.path.parent / SET_ASIDE_DIR / f"{self.session_id}.torn"

    def _last_torn(self) -> dict[str, Any] | None:
        """The last complete record in this session's torn-line archive, if any."""

        return _last_record(self.torn_path)

    def _repair_torn_tail(self, set_aside: bool) -> int:
        """Deal with a last line that a crash left without its newline.

        A complete event that only lost its newline gets it back (-1). Anything else
        was never an event: with `set_aside`, and only when the anchored history ends
        just before it, it is kept in `set-aside/<id>.torn` with what it followed and
        then cut from the log (its length is returned). Every check runs before the
        log is changed, so a refused recovery leaves the fragment in place.
        """

        if not self.path.is_file():
            return 0
        with open(self.path, "rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            if size == 0:
                return 0
            handle.seek(size - 1)
            if handle.read(1) == b"\n":
                return 0
            fd = handle.fileno()
            keep = _complete_length(fd)
            handle.seek(keep)
            fragment = handle.read()
            previous = _last_line(fd, keep)
        before = _parse_event(previous) if previous else None
        if previous and before is None:
            raise SessionIntegrityError(
                f"cannot recover {self.path}: the event before the cut-short line is unreadable",
                hint="run `panda session verify`; restore a backup",
            )
        whole = _parse_event(fragment)
        if whole is not None and whole.get("prev") == (before or {}).get("hash") and (
            int(whole.get("seq", 0)) == int((before or {}).get("seq", 0)) + 1
        ):
            # Only the newline is missing: the event itself is whole and chained.
            with open(self.path, "ab") as handle:
                handle.write(b"\n")
                handle.flush()
                os.fsync(handle.fileno())
            return -1
        if not set_aside:
            raise SessionIntegrityError(
                f"the last line of {self.path} was cut short by a crash",
                hint="run `panda session recover --set-aside` to move it out of the log",
            )
        anchor = self._load_anchor()
        if anchor is None or before is None or (
            int(anchor.get("seq", -1)),
            str(anchor.get("hash")),
        ) != (int(before["seq"]), str(before["hash"])):
            raise SessionIntegrityError(
                f"cannot recover {self.path}: the anchor does not name the event before "
                "the cut-short line",
                hint="only a line cut short right after the anchored history is recoverable",
            )
        data = before.get("data")
        if before.get("type") == "session.end" or (
            before.get("type") == "session.recovered"
            and isinstance(data, dict)
            and data.get("adopted_type") == "session.end"
        ):
            # A closed log takes no writes, so this line was not left by one.
            raise SessionIntegrityError(
                f"cannot recover {self.path}: a line follows the end of a closed session",
                hint="restore a backup",
            )
        record = {
            "after_seq": int(before["seq"]),
            "after_hash": str(before["hash"]),
            "bytes": len(fragment),
            "fragment_b64": base64.b64encode(fragment).decode("ascii"),
        }
        archived = self._last_torn()
        if archived != record:
            # Written in full before the cut; a retry does not archive it twice.
            self._archive_line(self.torn_path, canonical_json(record).encode("utf-8") + b"\n")
        with open(self.path, "r+b") as handle:
            handle.truncate(keep)
            handle.flush()
            os.fsync(handle.fileno())
        return len(fragment)

    def _mark_torn(self, torn: int, anchor_seq: int) -> None:
        self.last_recovery = "set_aside"
        self.last_recovery_file = f"{SET_ASIDE_DIR}/{self.torn_path.name}"
        self._append_locked(
            "session.recovered",
            {"torn_bytes": torn, "torn_file": self.last_recovery_file, "anchor_seq": anchor_seq},
        )

    def _archive_folder(self) -> Path:
        """The set-aside folder, created if needed and never a link."""

        folder = self.set_aside_path.parent
        created = not os.path.lexists(folder)
        if created:
            folder.mkdir(mode=0o700)
            _fsync_dir(folder.parent)
        if stat.S_ISLNK(os.lstat(folder).st_mode) or not folder.is_dir():
            # A linked folder would let recovery truncate a file somewhere else.
            raise SessionIntegrityError(
                f"refusing a linked set-aside folder: {folder}",
                hint="replace the link with a real folder inside the sessions folder",
            )
        return folder

    def _archive(self, line: bytes) -> None:
        self._archive_line(self.set_aside_path, line)

    def _archive_line(self, path: Path, line: bytes) -> None:
        """Append one whole line to an archive and make it durable, or nothing."""

        folder = self._archive_folder()
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600)
        start = _complete_length(fd)
        if start != os.fstat(fd).st_size:
            # An earlier archive write was cut short: drop the fragment, keep the
            # complete records, while the event is still in the log.
            os.ftruncate(fd, start)
        os.lseek(fd, start, os.SEEK_SET)
        try:
            written = 0
            while written < len(line):  # os.write may be short
                count = os.write(fd, line[written:])
                if count <= 0:
                    raise SessionIntegrityError(
                        f"short write to {path}",
                        hint="check free disk space; the session log was not changed",
                    )
                written += count
            os.fsync(fd)
        except BaseException:
            # Leave no partial line behind, so a retry starts from a clean archive.
            with contextlib.suppress(OSError):
                os.ftruncate(fd, start)
                os.fsync(fd)
            raise
        finally:
            os.close(fd)
        # The archive's name must survive a power cut too, before the log is cut.
        _fsync_dir(folder)

    def _mark_set_aside(
        self, seq: int, digest: str, event_type: str, anchor_seq: int, reason: str
    ) -> None:
        self.last_recovery = "set_aside"
        self.last_recovery_file = f"{SET_ASIDE_DIR}/{self.set_aside_path.name}"
        self._append_locked(
            "session.recovered",
            {
                "set_aside_seq": seq,
                "set_aside_hash": digest,
                "set_aside_type": event_type,
                "set_aside_file": f"{SET_ASIDE_DIR}/{self.set_aside_path.name}",
                "reason": reason,
                "anchor_seq": anchor_seq,
            },
        )

    def close(self, status: str = "completed", data: dict[str, Any] | None = None) -> SessionEvent:
        if self.is_closed():
            raise ConfigError(f"session already closed: {self.session_id}")
        payload = {"status": status, "summary": _jsonable(data or {})}
        return self.append("session.end", payload)

    # ---- verification ----
    def events(self) -> Iterator[SessionEvent]:
        with open(self.path, encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    raise SessionIntegrityError(f"blank line at {self.path}:{line_number}")
                yield SessionEvent.from_record(json.loads(line))

    def verify(self) -> SessionVerification:
        errors: list[VerifyIssue] = []
        expected_seq = 1
        expected_prev: str | None = None
        last_hash: str | None = None
        count = 0
        seen_end = False
        end_mark: tuple[int, str] | None = None
        recovered_end = False

        try:
            handle = open(self.path, encoding="utf-8")  # noqa: SIM115 - closed by `with` below
        except OSError as exc:
            return SessionVerification(
                session_id=self.session_id,
                path=str(self.path),
                ok=False,
                count=0,
                last_hash=None,
                anchor_ok=None,
                errors=[VerifyIssue("unreadable", str(exc))],
            )

        with handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    errors.append(VerifyIssue("blank_line", "blank line", line_number))
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    errors.append(
                        VerifyIssue("invalid_json", f"invalid JSON: {exc.msg}", line_number)
                    )
                    continue
                if not isinstance(record, dict):
                    errors.append(
                        VerifyIssue("invalid_record", "record is not an object", line_number)
                    )
                    continue
                missing = [
                    key
                    for key in ("schema", "seq", "ts", "session_id", "type", "data", "prev", "hash")
                    if key not in record
                ]
                if missing:
                    errors.append(
                        VerifyIssue(
                            "missing_fields",
                            f"missing fields: {', '.join(missing)}",
                            line_number,
                        )
                    )
                    continue
                if record.get("schema") != SESSION_SCHEMA:
                    errors.append(
                        VerifyIssue(
                            "schema",
                            f"unexpected schema: {record.get('schema')}",
                            line_number,
                        )
                    )
                if record.get("session_id") != self.session_id:
                    errors.append(
                        VerifyIssue(
                            "session_id",
                            f"expected {self.session_id}, got {record.get('session_id')}",
                            line_number,
                        )
                    )
                try:
                    seq = int(record["seq"])
                except (TypeError, ValueError):
                    errors.append(VerifyIssue("seq", "seq is not an integer", line_number))
                    continue
                if seq != expected_seq:
                    errors.append(
                        VerifyIssue("seq", f"expected seq {expected_seq}, got {seq}", line_number)
                    )
                if record.get("prev") != expected_prev:
                    errors.append(
                        VerifyIssue("prev", "prev does not match previous hash", line_number)
                    )
                if not isinstance(record.get("data"), dict):
                    errors.append(VerifyIssue("data", "data is not an object", line_number))
                if not EVENT_TYPE_RE.match(str(record.get("type", ""))):
                    errors.append(
                        VerifyIssue("type", f"invalid type: {record.get('type')}", line_number)
                    )
                if not HASH_RE.match(str(record.get("hash", ""))):
                    errors.append(VerifyIssue("hash_format", "invalid hash", line_number))
                else:
                    recomputed = event_hash({key: record[key] for key in record if key != "hash"})
                    if recomputed != record["hash"]:
                        errors.append(VerifyIssue("hash", "hash mismatch", line_number))
                fields = record["data"] if isinstance(record.get("data"), dict) else {}
                closing_marker = (
                    seen_end
                    and not recovered_end
                    and end_mark is not None
                    and seq == end_mark[0] + 1
                    and record.get("type") == "session.recovered"
                    and fields.get("adopted_type") == "session.end"
                    and fields.get("adopted_seq") == end_mark[0]
                    and fields.get("adopted_hash") == end_mark[1]
                )
                if closing_marker:
                    # Recovery adopted an unanchored `session.end` and named it.
                    recovered_end = True
                elif seen_end:
                    errors.append(
                        VerifyIssue("event_after_end", "event after session.end", line_number)
                    )
                if record.get("type") == "session.end":
                    seen_end = True
                    end_mark = (seq, str(record.get("hash")))
                expected_prev = str(record.get("hash")) if record.get("hash") else None
                last_hash = expected_prev
                expected_seq = seq + 1
                count += 1

        anchor_ok: bool | None = None
        anchor = None
        with contextlib.suppress(SessionIntegrityError):
            anchor = self._load_anchor()
        if anchor is None:
            if self.anchor_path.exists():
                anchor_ok = False
                errors.append(VerifyIssue("anchor_invalid", "session anchor is unreadable"))
            else:
                anchor_ok = None
        else:
            anchor_ok = anchor.get("seq") == count and anchor.get("hash") == last_hash
            if not anchor_ok:
                errors.append(
                    VerifyIssue(
                        "anchor_mismatch",
                        "anchor does not match the last event (truncated or rewritten log)",
                    )
                )
            if anchor.get("session_id") != self.session_id:
                errors.append(VerifyIssue("anchor_session", "anchor belongs to another session"))

        if count == 0:
            errors.append(VerifyIssue("empty", "session has no events"))

        return SessionVerification(
            session_id=self.session_id,
            path=str(self.path),
            ok=not errors,
            count=count,
            last_hash=last_hash,
            anchor_ok=anchor_ok,
            errors=errors,
        )

    def is_closed(self) -> bool:
        # O(1): the tail is tracked in memory and refreshed on size change (PERF-001).
        try:
            self._refresh_tail()
        except (OSError, SessionIntegrityError):
            return False
        return self._tail_closed

    def summary(self) -> SessionSummary:
        label = ""
        started_at = None
        ended_at = None
        count = 0
        closed = False
        with open(self.path, encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                count += 1
                if record.get("type") == "session.start":
                    started_at = record.get("ts")
                    data = record.get("data") or {}
                    label = str(data.get("label") or "")
                if record.get("type") == "session.end":
                    ended_at = record.get("ts")
                    closed = True
        return SessionSummary(
            session_id=self.session_id,
            path=str(self.path),
            label=label,
            started_at=started_at,
            ended_at=ended_at,
            events=count,
            closed=closed,
            size_bytes=self.path.stat().st_size if self.path.exists() else 0,
        )


def list_sessions(sessions_dir: Path, *, redact_enabled: bool = True) -> list[SessionSummary]:
    if not sessions_dir.is_dir():
        return []
    paths = sorted(
        (p for p in sessions_dir.glob("s_*.jsonl") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    summaries: list[SessionSummary] = []
    for path in paths:
        with contextlib.suppress(ConfigError, OSError, SessionIntegrityError):
            summaries.append(SessionLog.open(path, redact_enabled=redact_enabled).summary())
    return summaries


_NEVER_ADOPTED = frozenset({"approval.request", "approval.decision", "policy.decision"})


def _complete_length(fd: int) -> int:
    """Length of a file up to and including its last newline."""

    size = os.fstat(fd).st_size
    window = TAIL_WINDOW
    while True:
        start = max(0, size - window)
        os.lseek(fd, start, os.SEEK_SET)
        chunk = os.read(fd, size - start)
        cut = chunk.rfind(b"\n")
        if cut >= 0:
            return start + cut + 1
        if start == 0:
            return 0
        window *= 4


def _last_record(path: Path) -> dict[str, Any] | None:
    """The last complete JSON record of an archive (a cut-short last line is not one)."""

    if not path.is_file():
        return None
    size = path.stat().st_size
    with open(path, "rb") as handle:
        handle.seek(max(0, size - MAX_TAIL_BYTES))
        chunk = handle.read()
    complete = chunk[: chunk.rfind(b"\n") + 1]
    lines = [line for line in complete.splitlines() if line.strip()]
    try:
        record = json.loads(lines[-1].decode("utf-8")) if lines else None
    except (UnicodeDecodeError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _torn_record_ok(record: dict[str, Any]) -> bool:
    """A torn-line archive record whose byte count matches the fragment it keeps."""

    try:
        fragment = base64.b64decode(str(record.get("fragment_b64", "")), validate=True)
    except ValueError:
        return False
    return bool(fragment) and record.get("bytes") == len(fragment)


def _last_line(fd: int, end: int) -> bytes:
    """The last newline-terminated line in the first `end` bytes of a file."""

    if end <= 0:
        return b""
    window = TAIL_WINDOW
    while True:
        start = max(0, end - window)
        os.lseek(fd, start, os.SEEK_SET)
        chunk = os.read(fd, end - start)
        cut = chunk.rstrip(b"\r\n").rfind(b"\n")
        if cut >= 0 or start == 0:
            return chunk[cut + 1 :].rstrip(b"\r\n")
        if window > MAX_TAIL_BYTES:
            return b""
        window *= 4


def _parse_event(line: bytes) -> dict[str, Any] | None:
    """A ledger record whose hash matches its body, or None."""

    try:
        record = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(record, dict) or not HASH_RE.match(str(record.get("hash", ""))):
        return None
    try:
        int(record.get("seq", ""))
    except (TypeError, ValueError):
        return None
    body = {key: value for key, value in record.items() if key != "hash"}
    return record if event_hash(body) == record["hash"] else None


def _fsync_dir(path: Path) -> None:
    """Make new entries in a directory durable (a no-op where it is unsupported)."""

    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _implausible_crash_event(previous: Any, adopted: Any) -> str | None:
    """Why an unanchored event cannot be the result of a crash, or None."""

    if adopted.type in _NEVER_ADOPTED:
        return f"an unanchored {adopted.type} is never adopted"
    if adopted.ts < previous.ts:
        return "the unanchored event is dated before the event it follows"
    if adopted.ts > utc_now():
        return "the unanchored event is dated in the future"
    return None

