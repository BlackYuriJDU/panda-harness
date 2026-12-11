"""User-scoped trust in a workspace policy file (R2-113).

`.panda/policy.json` travels with the corpus, so its `allow` rules are corpus data
configuring the control that should contain the corpus. Unless the user trusts the
file, a workspace policy can only tighten the built-in policy. Trust is stored
outside every workspace and is bound to the file's SHA-256: editing the file
withdraws it.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from panda_core.atomic import atomic_write_json, file_lock
from panda_core.errors import ConfigError

TRUST_ENV = "PANDA_TRUST_FILE"


class PolicyChangedError(ConfigError):
    """The policy file is not the revision the user reviewed."""

    code = "policy_changed"


def trust_path() -> Path:
    override = os.environ.get(TRUST_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    from panda_core.workspace import home_workspace_path

    return home_workspace_path().parent / "trust.json"


def policy_sha256(root: Path, policy_path: Path) -> str | None:
    """SHA-256 of the policy file as Panda loads it, or None if it cannot be loaded.

    The loader's own snapshot is hashed, so a file over the size limit or one that
    does not parse is never trusted, and a trusted digest is always one an engine
    can enforce.
    """

    from panda_core.policy import load_policy

    try:
        return load_policy(policy_path).source_sha256
    except Exception:  # noqa: BLE001 - an unreadable file is never trusted
        return None


def _key(root: Path) -> str:
    return os.path.realpath(root)


def _load() -> dict[str, Any]:
    try:
        data = json.loads(trust_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_trusted_digest(root: Path, digest: str) -> bool:
    """Whether the user trusted the policy revision whose SHA-256 is `digest`."""

    entry = _load().get(_key(root))
    return bool(isinstance(entry, dict) and digest and entry.get("policy_sha256") == digest)


def is_trusted(root: Path, policy_path: Path) -> bool:
    digest = policy_sha256(root, policy_path)
    return bool(digest) and is_trusted_digest(root, str(digest))


def _lock_path() -> Path:
    path = trust_path()
    return path.with_name(path.name + ".lock")


def grant(root: Path, policy_path: Path, *, expected_sha256: str | None = None) -> str:
    """Trust the policy file as it is now; with `expected_sha256`, only that revision.

    The CLI passes the digest of the revision it showed the user, so a file
    replaced while the prompt waits is refused instead of trusted unseen.
    """

    retry = "review it again with `panda policy trust --show`"
    path = trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # One lock for the whole store: grant and revoke each read, change and replace
    # the file, and an unserialized pair could bring back a revoked entry.
    with file_lock(_lock_path()):
        digest = policy_sha256(root, policy_path)
        if digest is None:
            raise PolicyChangedError(f"cannot read {policy_path} any more", hint=retry)
        if expected_sha256 is not None and digest != expected_sha256:
            raise PolicyChangedError(
                f"{policy_path} changed after it was shown; nothing was trusted", hint=retry
            )
        data = _load()
        data[_key(root)] = {
            "policy_sha256": digest,
            "granted_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        atomic_write_json(path, data)
    return digest


def revoke(root: Path) -> bool:
    path = trust_path()
    if not path.exists():
        return False
    with file_lock(_lock_path()):
        data = _load()
        if data.pop(_key(root), None) is None:
            return False
        atomic_write_json(path, data)
    return True


# Allow rules that earlier built-in policies wrote into `.panda/policy.json`
# (`panda init` up to 0.2.0a5). They loosen nothing a user decided, so they never
# ask for trust; under the stricter-of rule they are simply no-ops.
_LEGACY_ALLOW = frozenset(
    {
        ("shell-readonly", ("shell",), (
            "git status*", "git diff*", "git log*", "git show*", "git branch*",
            "panda validate*",
        )),
        # DEAD-001: families removed from the built-in policy in 0.2.0a6.
        ("git-readonly", ("git",), ("status*", "diff*", "log*", "show*", "branch*")),
        ("release-build", ("release",), ("build*",)),
    }
)


def _built_in_order_kept(policy: Any, built_in: tuple[Any, ...]) -> bool:
    """Whether the built-in rules the file repeats keep their built-in order.

    The last matching rule decides, so an unchanged built-in `allow` moved past
    a rule that used to follow it can win requests it lost in place.
    """

    position = {rule: index for index, rule in enumerate(built_in)}
    indices = [position[rule] for rule in policy.rules if rule in position]
    return indices == sorted(indices)


def loosening_rules(policy: Any) -> list[Any]:
    """Rules of a workspace policy that grant more once the file is trusted.

    That is every `allow` rule, and every `ask` rule (it can turn a built-in
    `deny` into a request for approval), that the built-in policy does not have
    in the same place. Built-in rules moved out of their order count too. These
    are what the user is asked to read before trusting the file.
    """

    from panda_core.policy import default_policy

    built_in = default_policy().rules
    in_place = set(built_in) if _built_in_order_kept(policy, built_in) else set()
    found = []
    for rule in policy.rules:
        if rule.effect not in {"allow", "ask"} or rule in in_place:
            continue
        if (rule.id, tuple(rule.actions), tuple(rule.resources)) in _LEGACY_ALLOW:
            continue
        found.append(rule)
    return found


def dropped_rules(policy: Any) -> list[Any]:
    """Built-in `deny` and `ask` rules missing from the file.

    Untrusted, they still apply through the built-in policy; trusted, they stop
    applying, so trusting the file loosens these too. Hard denies are left out:
    the floor keeps them whatever the file says.
    """

    from panda_core.policy import default_policy

    present = set(policy.rules)
    return [
        rule
        for rule in default_policy().rules
        if rule.effect in {"deny", "ask"} and rule not in present
    ]


def is_wildcard(rule: Any) -> bool:
    """A rule that allows a whole action (`shell *`, `write *`)."""

    return any(resource.strip() in {"*", "**", "*/*"} for resource in rule.resources) or any(
        action.strip() == "*" for action in rule.actions
    )
