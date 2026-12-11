"""Fail-closed policy engine.

Rules are evaluated in order and the last match wins. `hard_deny` rules are
non-overridable: they win even if a later rule would allow the action. This is
what makes secret access and destructive git operations impossible to approve
away. An `ask` decision outside an interactive prompt is a denial.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import posixpath
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from panda_core.atomic import atomic_write_json
from panda_core.errors import ConfigError, PolicyDenied
from panda_core.safe_read import read_workspace_file
from panda_core.shell_policy import SEVERITY, ShellVerdict, classify_shell

Effect = Literal["allow", "deny", "ask", "hard_deny"]
Risk = Literal["low", "medium", "high", "critical"]

_SCHEMA_VERSION = 1
RISKS: tuple[str, ...] = ("low", "medium", "high", "critical")
_CATCH_ALL = frozenset({"shell-default-ask", None})


@dataclass(frozen=True)
class PolicyRule:
    id: str
    actions: tuple[str, ...]
    resources: tuple[str, ...]
    effect: Effect
    risk: Risk = "low"
    reason: str = ""

    def matches(self, action: str, resource: str) -> bool:
        action_l = action.lower()
        resource_l = resource.lower()
        action_ok = any(
            fnmatch.fnmatchcase(action_l, pattern.lower()) for pattern in self.actions
        )
        resource_ok = any(
            fnmatch.fnmatchcase(resource_l, pattern.lower()) for pattern in self.resources
        )
        return action_ok and resource_ok

    def matches_argv(self, action: str, argv: Sequence[str]) -> bool:
        """Token-prefix match: `git status*` matches argv `git status --short`.

        The program token must be a plain name, so a directory called `git status`
        cannot make `git status/../../usr/bin/touch` look like `git status`.
        """

        if not any(fnmatch.fnmatchcase(action.lower(), a.lower()) for a in self.actions):
            return False
        if not argv or not _plain_program(argv[0]):
            return False
        for pattern in self.resources:
            tokens = _split(pattern)
            if not tokens:
                continue
            open_end = tokens[-1].endswith("*")
            if tokens[-1] == "*":
                tokens = tokens[:-1]
            if len(argv) < len(tokens) or (not open_end and len(argv) != len(tokens)):
                continue
            if all(fnmatch.fnmatchcase(arg, tok) for arg, tok in zip(argv, tokens, strict=False)):
                return True
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "actions": list(self.actions),
            "resources": list(self.resources),
            "effect": self.effect,
            "risk": self.risk,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Policy:
    rules: tuple[PolicyRule, ...]
    default: Literal["allow", "deny", "ask"] = "ask"
    schema_version: int = _SCHEMA_VERSION
    # SHA-256 of the exact text these rules were parsed from (a workspace file),
    # so trust is checked against the snapshot that is enforced, not a later read.
    source_sha256: str | None = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "default": self.default,
            "rules": [rule.to_dict() for rule in self.rules],
        }


@dataclass(frozen=True)
class Decision:
    action: str
    resource: str
    effect: Effect
    risk: Risk
    rule_id: str | None
    reason: str
    matched_rules: tuple[str, ...] = field(default_factory=tuple)
    # For shell, the classifier's effect class; for other actions, the action.
    effect_class: str = ""

    @property
    def allowed(self) -> bool:
        return self.effect == "allow"

    @property
    def requires_approval(self) -> bool:
        return self.effect == "ask"

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "resource": self.resource,
            "effect": self.effect,
            "risk": self.risk,
            "rule_id": self.rule_id,
            "reason": self.reason,
            "matched_rules": list(self.matched_rules),
            "effect_class": self.effect_class or self.action,
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
        }


def _rule(
    rule_id: str,
    actions: list[str],
    resources: list[str],
    effect: Effect,
    risk: Risk = "low",
    reason: str = "",
) -> PolicyRule:
    return PolicyRule(
        id=rule_id,
        actions=tuple(actions),
        resources=tuple(resources),
        effect=effect,
        risk=risk,
        reason=reason,
    )


# Applied beneath every workspace policy, so a policy written before the `validate`
# action existed keeps working; a workspace rule for the action overrides it.
_BASELINE_RULES = (
    _rule(
        "validate-default",
        ["validate"],
        ["*"],
        "allow",
        "low",
        "runs the workspace validator, which the agent cannot write",
    ),
)


def default_policy() -> Policy:
    """The v0.1 policy envelope for a DCJ-like evidence corpus."""

    rules = (
        # Reads are open inside the workspace except for credential material.
        _rule("read-default", ["read"], ["*"], "allow"),
        _rule(
            "read-secrets",
            ["read"],
            ["*.env", "*.env.*", "*/.env", "*/.env.*", "*.pem", "*.key"],
            "hard_deny",
            "critical",
            "credential material",
        ),
        _rule(
            "read-private-keys",
            ["read"],
            ["*id_rsa*", "*id_ed25519*", "*id_ecdsa*", "*id_dsa*", "*/.ssh/*",
             "*/.aws/credentials"],
            "hard_deny",
            "critical",
            "private key or cloud credential",
        ),
        _rule(
            "read-credential-files",
            ["read"],
            [
                ".git/config", "*/.git/config", ".netrc", "*/.netrc", "_netrc", "*/_netrc",
                ".npmrc", "*/.npmrc", ".pypirc", "*/.pypirc", ".pgpass", "*/.pgpass",
                ".git-credentials", "*/.git-credentials", "credentials.json",
                "*/credentials.json", ".aws/credentials", ".ssh/*", ".docker/config.json",
                "*/.docker/config.json", "*.p12", "*.pfx", "*.kdbx", "*.keystore", "*.jks",
                "secrets.*", "*/secrets.*",
                # R2-108: common credential files the list missed.
                ".envrc", "*/.envrc", ".kube/config", "*/.kube/config",
                "application_default_credentials.json", "*/application_default_credentials.json",
                ".vault-token", "*/.vault-token", "*.tfstate", "*.tfstate.*", ".s3cfg",
                "*/.s3cfg", ".boto", "*/.boto", ".htpasswd", "*/.htpasswd",
            ],
            "hard_deny",
            "critical",
            "credential file",
        ),
        _rule(
            "read-agent-credentials",
            ["read"],
            ["*/.config/opencode/service.json", "*/.claude/.credentials.json"],
            "hard_deny",
            "critical",
            "agent credential store",
        ),
        # Writes are limited to the corpus and memory scopes. The broad deny is
        # first so specific allows later in the list win (last match wins).
        _rule("write-default-deny", ["write", "edit"], ["*"], "deny", "high"),
        _rule("write-scopes", ["write", "edit"], ["corpus/*", "memory/*"], "allow"),
        _rule(
            "write-release",
            ["write", "edit"],
            ["corpus/releases/*"],
            "ask",
            "high",
            "release manifests require review",
        ),
        _rule(
            "write-review-scopes",
            ["write", "edit"],
            ["preprint/*", "pipeline/*", "tests/*", "rules/*", "research/*", "colaboracao/*"],
            "ask",
            "high",
            "review-owned scope",
        ),
        _rule("delete-default-deny", ["delete"], ["*"], "deny", "high"),
        _rule(
            "delete-corpus",
            ["delete"],
            ["corpus/*", "memory/*"],
            "ask",
            "high",
            "deletion is irreversible",
        ),
        # Every shell command asks. Only the argv classifier grants `allow`, for the
        # closed set of read-only git forms it understands (R2-100, R2-104): a text
        # glob such as `git status*` also matched `git status/../../usr/bin/touch`.
        _rule("shell-default-ask", ["shell"], ["*"], "ask", "medium"),
        _rule("shell-push", ["shell"], ["git push*"], "ask", "high"),
        # Non-overridable destructive operations.
        _rule(
            "shell-force-push",
            ["shell"],
            [
                "git push *--force*",
                "git push *--mirror*",
                "git push *--delete*",
            ],
            "hard_deny",
            "critical",
            "history rewrite or remote deletion",
        ),
        _rule(
            "shell-destructive",
            ["shell"],
            [
                "git reset *--hard*",
                "git clean *-f*",
                "rm -rf*",
                "rm -fr*",
                "Remove-Item *-Recurse*",
                "Remove-Item *-Force*",
                "format *",
                "diskpart*",
                "shutdown*",
            ],
            "hard_deny",
            "critical",
            "destructive or remote-code operation",
        ),
        # Network access is an explicit decision, never implicit.
        _rule("network-default-ask", ["network", "webfetch", "websearch"], ["*"], "ask", "medium"),
        # DEAD-001: the `git` and `spend` families and `release-build` were removed in
        # 0.2.0a6: no tool consulted them, and git is decided on the shell command
        # (`shell-git-push` etc.). `release-publish` stays as a planned hard deny: the
        # CONTRACT lists release publishing among the hard denies.
        _rule(
            "release-publish",
            ["release"],
            ["publish*"],
            "hard_deny",
            "critical",
            "v0.1 never publishes; use the release workflow with human approval",
        ),
        # MCP tool calls. `validate` and `study_show` also pass through the registry
        # policy (validate / read); the other exposed tools only describe state.
        # FastMCP registers the plain names, so both spellings are listed.
        _rule("tool-default-ask", ["tool"], ["*"], "ask", "medium"),
        _rule(
            "tool-panda-readonly",
            ["tool"],
            [
                "workspace_info",
                "validate",
                "policy_check",
                "study_list",
                "study_show",
                "session_note",
                "panda_workspace_info",
                "panda_validate",
                "panda_policy_check",
                "panda_study_list",
                "panda_study_show",
                "panda_session_note",
            ],
            "allow",
        ),
        _rule("question-allow", ["question"], ["*"], "allow"),
        _BASELINE_RULES[0],
        # Anything not named above is an explicit decision.
        _rule("external-default-ask", ["external_read", "external_write"], ["*"], "ask", "high"),
    )
    return Policy(rules=rules, default="ask")


# Actions a tool or the agent really consults, and actions the default policy declares but
# nothing consults yet. `policy_check` reports which one an answer is about (R2-410).
# A rule for a planned action protects nothing today (DEAD-001): the
# `release-publish` hard deny, for instance, guards a tool that does not exist.
# `tool` is consulted by the MCP client broker before it calls a server tool.
ENFORCED_ACTIONS = frozenset({"read", "write", "edit", "shell", "validate", "tool"})
PLANNED_ACTIONS = frozenset(
    {
        "delete",
        "network",
        "webfetch",
        "websearch",
        "release",
        "question",
        "external_read",
        "external_write",
    }
)

_EFFECTS = frozenset({"allow", "ask", "deny", "hard_deny"})

_CONTROL_PLANE_RULE = _rule(
    "floor-control-plane",
    ["write", "edit"],
    [
        ".panda/*", "corpus/validation/*",
        # A nested workspace is loaded by `--root` (R2-104).
        "*/.panda/*", "*/corpus/validation/*",
        # Node resolves the validator's imports from these (R2-210).
        "node_modules/*", "corpus/node_modules/*", "package.json", "corpus/package.json",
        ".npmrc", "corpus/.npmrc",
    ],
    "hard_deny",
    "critical",
    "control plane: policy, config, ledger and validator are not agent-writable",
)


_GIT_DIR_RULE = _rule(
    "floor-git-dir",
    ["write", "edit"],
    [".git", ".git/*", ".git[. :]*", "*/.git", "*/.git/*", "*/.git[. :]*", "git~*", "*/git~*"],
    "hard_deny",
    "critical",
    "a .git directory names programs (hooks, filters, fsmonitor) that git runs",
)


def policy_floor() -> tuple[PolicyRule, ...]:
    """Hard denies that no workspace policy can remove (TRUST-003).

    `.panda/policy.json` travels with the corpus, so a hostile one could allow
    everything. The floor is every `hard_deny` of the built-in policy plus the
    control plane, and is evaluated beside the workspace rules: `hard_deny`
    always wins, so the workspace can only tighten.
    """

    built_in = tuple(rule for rule in default_policy().rules if rule.effect == "hard_deny")
    return (*built_in, _CONTROL_PLANE_RULE, _GIT_DIR_RULE)


# Larger than any real policy; refused explicitly rather than parsed as a prefix.
MAX_POLICY_BYTES = 1_000_000


def load_policy(path: Path) -> Policy:
    if not path.is_file():
        raise ConfigError(
            f"policy not found: {path}",
            hint="run `panda init` to generate the default policy",
        )
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ConfigError(f"cannot read policy: {path}") from exc
    if size > MAX_POLICY_BYTES:
        raise ConfigError(
            f"policy file is larger than {MAX_POLICY_BYTES} bytes: {path}",
            hint="a policy is a short list of rules; trim the file",
        )
    text = read_workspace_file(path.parent.parent, path, max_bytes=MAX_POLICY_BYTES + 1)
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid policy JSON in {path}: {exc.msg}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"policy file must hold a JSON object: {path}")
    try:
        version = int(raw.get("schema_version", 0))
        if version != _SCHEMA_VERSION:
            raise ConfigError(f"unsupported policy schema_version: {version}")
        default = raw.get("default", "ask")
        if default not in {"allow", "deny", "ask"}:
            raise ConfigError(f"invalid policy default: {default}")
        if default == "allow":
            raise ConfigError(
                f"policy default 'allow' is not accepted from a workspace file: {path}",
                hint="use 'ask' or 'deny'; a workspace may only tighten the policy",
            )
        rules = [_parse_rule(index, item) for index, item in enumerate(raw.get("rules", []))]
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(f"invalid policy in {path}: {exc}") from exc
    return Policy(
        rules=tuple(rules),
        default=default,
        schema_version=version,
        source_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


_RULE_KEYS = frozenset({"id", "actions", "resources", "effect", "risk", "reason"})


def _string_list(index: int, item: dict, key: str) -> tuple[str, ...]:
    value = item.get(key)
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        # A bare string used to become a tuple of letters (R2-116).
        raise ConfigError(f"policy rule {index}: {key!r} must be a non-empty list of strings")
    return tuple(value)


def _parse_rule(index: int, item: Any) -> PolicyRule:
    if not isinstance(item, dict):
        raise ConfigError(f"policy rule {index} must be an object")
    unknown = set(item) - _RULE_KEYS
    if unknown:
        raise ConfigError(f"policy rule {index} has unknown fields: {', '.join(sorted(unknown))}")
    if item.get("effect") not in _EFFECTS:
        raise ConfigError(
            f"policy rule {index} has an invalid effect: {item.get('effect')!r}",
            hint=f"use one of {', '.join(sorted(_EFFECTS))}",
        )
    risk = item.get("risk", "low")
    if risk not in RISKS:
        raise ConfigError(
            f"policy rule {index} has an invalid risk: {risk!r}",
            hint=f"use one of {', '.join(RISKS)}",
        )
    rule_id, reason = item.get("id"), item.get("reason", "")
    if not isinstance(rule_id, str) or not rule_id or not isinstance(reason, str):
        raise ConfigError(f"policy rule {index}: 'id' and 'reason' must be strings")
    return PolicyRule(
        id=rule_id,
        actions=_string_list(index, item, "actions"),
        resources=_string_list(index, item, "resources"),
        effect=item["effect"],
        risk=risk,
        reason=reason,
    )


def load_policy_or_default(path: Path) -> tuple[Policy, bool]:
    if path.is_file():
        return load_policy(path), True
    return default_policy(), False


def write_default_policy(path: Path) -> None:
    atomic_write_json(path, default_policy().to_dict())


# ---- structured command inspection -----------------------------------------
#
# The glob rules above are a first line of defence, but `git` accepts global
# options before the subcommand (`git -C repo push -f`) and a `+refspec` forces
# a push without any `--force` flag. The helpers below normalize the command and
# add structure-aware hard denies that globs cannot express.

_GIT_GLOBAL_WITH_VALUE = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path"}
)
_GIT_GLOBAL_FLAGS = frozenset(
    {"--no-pager", "--bare", "--literal-pathspecs", "--no-replace-objects", "-P", "--paginate"}
)
_SHELL_INTERPRETERS = frozenset(
    {"sh", "bash", "dash", "zsh", "ksh", "pwsh", "powershell", "cmd", "cmd.exe"}
)
_SHELL_SCRIPT_FLAGS = frozenset({"-c", "/c", "-command", "--command"})


def _command_tokens(resource: str) -> list[str] | None:
    try:
        return shlex.split(resource, posix=True)
    except ValueError:
        return None


def _normalize_git(tokens: list[str]) -> list[str]:
    """Drop `git` global options so `git -C repo push -f` reads as `git push -f`."""

    if not tokens or tokens[0] != "git":
        return tokens
    out = ["git"]
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token in _GIT_GLOBAL_WITH_VALUE:
            index += 2
            continue
        if token in _GIT_GLOBAL_FLAGS:
            index += 1
            continue
        if any(
            token.startswith(prefix + "=")
            for prefix in ("--git-dir", "--work-tree", "--namespace", "--config-env")
        ):
            index += 1
            continue
        out.extend(tokens[index:])
        break
    return out


def _short_flags(args: list[str]) -> set[str]:
    flags: set[str] = set()
    for arg in args:
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1:
            flags.update(arg[1:])
    return flags


def _git_destructive(tokens: list[str]) -> tuple[str, str] | None:
    """Structure-aware hard deny for history rewrites and remote deletion."""

    if len(tokens) < 2 or tokens[0] != "git":
        return None
    rest = tokens[1:]
    sub = next((token for token in rest if not token.startswith("-")), None)
    if sub is None:
        return None
    args = rest[rest.index(sub) + 1 :]
    if sub == "push":
        forced = any(
            arg in {"-f", "--force", "--mirror", "--delete", "--prune"}
            or arg.startswith("--force-with-lease")
            or arg.startswith("--force-if-includes")
            or (arg.startswith("+") and len(arg) > 1)
            for arg in args
        )
        if forced:
            return ("git-force-push", "history rewrite or remote deletion")
    if sub == "reset" and "--hard" in args:
        return ("git-reset-hard", "discards working-tree changes")
    if sub == "clean" and ("f" in _short_flags(args) or "--force" in args):
        return ("git-clean-force", "deletes untracked files")
    if sub == "branch" and ("D" in _short_flags(args) or "--delete" in args):
        return ("git-branch-delete", "deletes a branch")
    if sub == "checkout" and ("f" in _short_flags(args) or "--force" in args):
        return ("git-checkout-force", "discards local changes")
    if sub == "filter-branch":
        return ("git-filter-branch", "history rewrite")
    return None


def _shell_pipe_injection(tokens: list[str]) -> bool:
    """True when a shell interpreter is asked to run a piped/downloaded script."""

    if not tokens:
        return False
    name = Path(tokens[0]).name.lower()
    if name not in _SHELL_INTERPRETERS:
        return False
    for index, token in enumerate(tokens[1:], start=1):
        if token.lower() in _SHELL_SCRIPT_FLAGS:
            script = " ".join(tokens[index + 1 :])
            return "|" in script or "curl" in script or "wget" in script
    return False


class PolicyEngine:
    """Decides actions from rules, the built-in floor and the shell classifier.

    `policy` is the authority. With `baseline`, every decision is the stricter of
    `policy` and `baseline`: that is how a workspace file that is not trusted can
    only tighten the built-in policy (R2-113). `protected` adds write hard denies
    for paths that belong to this workspace's control plane (its validator).
    """

    def __init__(
        self,
        policy: Policy,
        *,
        root: Path | None = None,
        baseline: Policy | None = None,
        protected: Sequence[str] = (),
    ):
        self.policy = policy
        self.root = root
        self.baseline = baseline
        floor = list(policy_floor())
        if protected:
            floor.append(
                _rule(
                    "floor-validator",
                    ["write", "edit"],
                    list(protected),
                    "hard_deny",
                    "critical",
                    "the configured validator and its directory are not agent-writable",
                )
            )
        self._floor = tuple(floor)

    def matching_rules(
        self,
        action: str,
        resource: str,
        *,
        argv: Sequence[str] | None = None,
        rules: Sequence[PolicyRule] | None = None,
    ) -> list[PolicyRule]:
        matched: list[PolicyRule] = []
        source = self.policy.rules if rules is None else rules

        def hit(rule: PolicyRule) -> bool:
            if action.lower() == "shell" and rule.effect == "allow":
                # A shell allow never matches joined text, only argv tokens (R2-100).
                tokens = argv if argv is not None else _split(resource)
                return rule.matches_argv(action, tokens)
            return rule.matches(action, resource)

        # The policy's own rules keep their order and repeats, because the last
        # match wins. Only the injected baseline and floor copies are skipped when
        # an identical rule is already listed (the built-in policy contains them).
        for rule in _BASELINE_RULES:
            if rule not in matched and hit(rule):
                matched.append(rule)
        for rule in source:
            if hit(rule):
                matched.append(rule)
        for rule in self._floor:
            if rule not in matched and hit(rule):
                matched.append(rule)
        return matched

    def decide(self, action: str, resource: str) -> Decision:
        if action == "shell":
            # One tokenizer on every platform: `posix=False` kept the quotes in
            # `git "push" --force` and the classifier missed it (R2-203, R2-503).
            return self.decide_shell(_split(resource), text=resource)
        return self._decide_rules(action, resource)

    def decide_shell(
        self, argv: Sequence[str], *, text: str | None = None, cwd: str = ""
    ) -> Decision:
        """Decide a command from its argv: rules first, then the token classifier.

        Rules may only ask or deny a shell command, except a trusted workspace allow,
        which matches tokens. The classifier grants `allow` for the read-only forms
        it understands when only the catch-all asked, and otherwise only escalates.
        The result keeps the stricter effect and the higher risk and, on a tie, the
        classifier's rule and reason, which describe what the command does (R2-500:
        `env git push` used to report `shell-default-ask`).
        """

        base = self._decide_rules(
            "shell", text if text is not None else " ".join(argv), argv=argv
        )
        verdict = classify_shell(argv)
        if verdict is None:
            return replace(base, effect_class="exec_unknown")
        worst = verdict
        for path in _read_targets(verdict.read_paths, cwd):
            read = self._decide_rules("read", path)
            if read.effect != "allow":
                worst = _stricter_verdict(
                    worst,
                    ShellVerdict(
                        read.effect,
                        read.risk,
                        f"reads {path}: {read.reason}",
                        read.rule_id or "shell-git-read",
                    ),
                )
        grantable = bool(argv) and argv[0] in {"git", "git.exe"}
        if (
            grantable
            and worst.effect == "allow"
            and base.effect == "ask"
            and base.rule_id in _CATCH_ALL
            and not self._explicit_shell_ask(argv)
        ):
            # Only the catch-all asked and the program is a plain `git`, which the
            # tool runs isolated (gitsafe): the classifier knows it is read-only.
            # A wrapper (`env git status`) or a path (`/usr/bin/git`) still asks.
            return Decision(
                action="shell",
                resource=base.resource,
                effect="allow",
                risk=worst.risk,  # type: ignore[arg-type]
                rule_id=worst.rule_id,
                reason=worst.reason,
                matched_rules=base.matched_rules,
                effect_class=verdict.effect_class,
            )
        if SEVERITY[worst.effect] < SEVERITY[base.effect]:
            return replace(base, effect_class=verdict.effect_class)
        return Decision(
            action="shell",
            resource=base.resource,
            effect=worst.effect,  # type: ignore[arg-type]
            risk=max(base.risk, worst.risk, key=RISKS.index),  # type: ignore[arg-type]
            rule_id=worst.rule_id,
            reason=worst.reason,
            matched_rules=base.matched_rules,
            effect_class=_class_of(verdict, worst),
        )

    def rule_source(self, rule_id: str | None) -> str:
        """Where a rule comes from, for the consent card: built-in, workspace or classifier.

        A workspace rule that is not identical to the built-in rule of the same id is
        labelled `workspace`, so its reason is read as corpus text (R2-207).
        """

        if not rule_id:
            return "default"
        built_in = {rule.id: rule for rule in (*default_policy().rules, *self._floor)}
        for rule in self.policy.rules:
            if rule.id == rule_id and built_in.get(rule_id) != rule:
                return "workspace"
        if rule_id in built_in or rule_id in _BUILT_IN_IDS:
            return "built-in"
        return "classifier"

    def _explicit_shell_ask(self, argv: Sequence[str]) -> bool:
        """A rule other than the catch-all asks for this command, in any policy.

        The baseline's catch-all can win an `ask` tie on risk, which would hide a
        workspace rule that asks for exactly this command; that rule must keep the
        command from being lifted to `allow`.
        """

        resource = shlex.join(_normalize_git(list(argv)))
        sources = [self.policy.rules]
        if self.baseline is not None:
            sources.append(self.baseline.rules)
        return any(
            rule.effect == "ask" and rule.id not in _CATCH_ALL
            for rules in sources
            for rule in self.matching_rules("shell", resource, argv=argv, rules=rules)
        )

    def denied_read_patterns(self) -> tuple[str, ...]:
        """Globs of every read rule that does not allow: excluded from git output."""

        patterns: list[str] = []
        for rule in (*_BASELINE_RULES, *self.policy.rules, *self._floor):
            if rule.effect != "allow" and any(a in {"read", "*"} for a in rule.actions):
                patterns.extend(rule.resources)
        return tuple(dict.fromkeys(patterns))

    def _decide_rules(
        self, action: str, resource: str, *, argv: Sequence[str] | None = None
    ) -> Decision:
        decision = self._evaluate(self.policy, action, resource, argv)
        if self.baseline is not None:
            decision = _stricter(decision, self._evaluate(self.baseline, action, resource, argv))
        return decision

    def explain(self, action: str, resource: str) -> tuple[list[PolicyRule], list[PolicyRule]]:
        """The rules the decision matched: the policy's, then the baseline's it adds.

        Matched the way `decide` matches them (git options normalized, shell argv
        tokens), so the list names the rules that actually took part.
        """

        argv = _split(resource) if action == "shell" else None
        _, match_resource, _ = self._match_inputs(action, resource, argv)
        own = self.matching_rules(action, match_resource, argv=argv, rules=self.policy.rules)
        if self.baseline is None:
            return own, []
        built_in = self.matching_rules(
            action, match_resource, argv=argv, rules=self.baseline.rules
        )
        return own, [rule for rule in built_in if rule not in own]

    @staticmethod
    def _match_inputs(
        action: str, resource: str, argv: Sequence[str] | None
    ) -> tuple[str, str, list[str] | None]:
        """The resource as decided, the text rules match, and the command's tokens."""

        normalized = resource.replace("\\", "/")
        if action.lower() not in {"shell", "git"}:
            return normalized, normalized, None
        tokens = list(argv) if argv else _command_tokens(normalized)
        if not tokens:
            return normalized, normalized, None
        tokens = _normalize_git(tokens)
        return normalized, shlex.join(tokens), tokens

    def _evaluate(
        self, policy: Policy, action: str, resource: str, argv: Sequence[str] | None
    ) -> Decision:
        normalized, match_resource, tokens = self._match_inputs(action, resource, argv)
        structured: tuple[str, str] | None = None
        if tokens:
            if _shell_pipe_injection(tokens):
                structured = ("shell-pipe-injection", "remote code through a shell pipe")
            else:
                structured = _git_destructive(tokens)
        matched = self.matching_rules(action, match_resource, argv=argv, rules=policy.rules)
        if structured is not None:
            rule_id, reason = structured
            return Decision(
                action=action,
                resource=normalized,
                effect="hard_deny",
                risk="critical",
                rule_id=rule_id,
                reason=reason,
                matched_rules=tuple(item.id for item in matched),
            )
        hard = [rule for rule in matched if rule.effect == "hard_deny"]
        if hard:
            rule = hard[-1]
            return Decision(
                action=action,
                resource=normalized,
                effect="hard_deny",
                risk="critical",
                rule_id=rule.id,
                reason=rule.reason,
                matched_rules=tuple(item.id for item in matched),
            )
        if matched:
            rule = matched[-1]
            return Decision(
                action=action,
                resource=normalized,
                effect=rule.effect,
                risk=rule.risk,
                rule_id=rule.id,
                reason=rule.reason,
                matched_rules=tuple(item.id for item in matched),
            )
        return Decision(
            action=action,
            resource=normalized,
            effect=policy.default,  # type: ignore[arg-type]
            risk="medium",
            rule_id=None,
            reason="no rule matched; policy default applies",
            matched_rules=(),
        )

    def authorize(
        self,
        action: str,
        resource: str,
        *,
        approved: bool = False,
        interactive: bool = False,
    ) -> Decision:
        decision = self.decide(action, resource)
        if decision.effect == "allow":
            return decision
        if decision.effect in {"deny", "hard_deny"}:
            raise PolicyDenied(
                f"{action} denied for {decision.resource}",
                hint=decision.reason or "policy rule denied this action",
                details=decision.to_dict(),
            )
        # ask
        if approved:
            # Only the effect and reason change: the command keeps its effect class.
            return replace(
                decision,
                effect="allow",
                reason=f"{decision.reason} (approved once)".strip(),
            )
        if interactive:
            return decision
        raise PolicyDenied(
            f"approval required for {action} on {decision.resource}",
            hint="non-interactive execution treats ask as deny; rerun with approval",
            details=decision.to_dict(),
        )


def _split(text: str) -> list[str]:
    try:
        return shlex.split(text, posix=True)
    except ValueError:
        return text.split()


def _stricter(first: Decision, second: Decision) -> Decision:
    """The more restrictive decision; on the same effect, the higher risk."""

    key_first = (SEVERITY[first.effect], RISKS.index(first.risk))
    key_second = (SEVERITY[second.effect], RISKS.index(second.risk))
    return second if key_second > key_first else first


def _glob_literal(path: str) -> str:
    """`path` as an fnmatch pattern that matches only itself."""

    return "".join(f"[{ch}]" if ch in "*?[]" else ch for ch in path)


def _read_targets(paths: Sequence[str], cwd: str) -> list[str]:
    """Each git path operand as written and as git resolves it from `cwd`.

    `git diff -- data.txt` run in `secret/` reads `secret/data.txt`, and
    `./notes.txt` at the root reads `notes.txt`, so the read rules must see the
    resolved path; the operand as written is kept too, so a pattern such as
    `*.env` still applies.
    """

    base = cwd.replace("\\", "/").strip("/")
    targets: list[str] = []
    seen: set[str] = set()
    for path in paths:
        joined = posixpath.normpath(posixpath.join(base or ".", path.replace("\\", "/")))
        for target in (path, joined):
            if target not in seen:
                seen.add(target)
                targets.append(target)
    return targets


def _stricter_verdict(first: ShellVerdict, second: ShellVerdict) -> ShellVerdict:
    return second if SEVERITY[second.effect] > SEVERITY[first.effect] else first


def _plain_program(token: str) -> bool:
    return bool(token) and not any(mark in token for mark in ("/", "\\", " ", "\t")) and (
        token not in {".", ".."}
    )


def engine_for(workspace: Any, policy: Policy, *, from_file: bool) -> PolicyEngine:
    """The engine every surface uses for a workspace (one construction point).

    A policy file in the workspace is corpus data: unless the user trusts it, it
    can only tighten the built-in policy. The configured validator is protected.
    """

    from panda_core.trust import is_trusted_digest  # local: trust reads user state

    baseline = None
    # Trust is checked against the digest of the text these rules came from: a
    # second read could see another revision than the one being enforced.
    if from_file and not (
        policy.source_sha256 and is_trusted_digest(workspace.root, policy.source_sha256)
    ):
        baseline = default_policy()
    protected: list[str] = []
    try:
        # PurePosixPath already drops `./` segments; stripping "./" characters would
        # turn `.checks/validate.mjs` into `checks/validate.mjs` and protect nothing.
        validator = PurePosixPath(str(workspace.config.validator).replace("\\", "/"))
        rel = validator.as_posix()
        if rel not in {"", "."} and not validator.is_absolute() and ".." not in validator.parts:
            # The configured names are literal paths: a `[` or `*` in them must not
            # turn the protection into a pattern that misses the real file.
            protected.append(_glob_literal(rel))
            if validator.parent.as_posix() not in {"", "."}:
                protected.append(f"{_glob_literal(validator.parent.as_posix())}/*")
    except (AttributeError, TypeError, ValueError):
        pass
    return PolicyEngine(policy, root=workspace.root, baseline=baseline, protected=protected)


def _class_of(verdict: ShellVerdict, worst: ShellVerdict) -> str:
    """A command that reads a denied path is still the command it is, unless denied."""

    return worst.effect_class if SEVERITY[worst.effect] > SEVERITY[verdict.effect] else (
        verdict.effect_class
    )


_BUILT_IN_IDS = frozenset(rule.id for rule in (*default_policy().rules, *_BASELINE_RULES))

