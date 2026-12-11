"""Fixes for the first review of the ported R2 wave (part 7 of the #1 split)."""

from __future__ import annotations

import asyncio
import base64
import os
import time
from types import SimpleNamespace

import pytest

from panda_core.display import _sink_text
from panda_core.policy import Policy, PolicyEngine, _rule, default_policy, engine_for
from panda_core.provider import _tool_input, convert_messages_for_anthropic
from panda_core.redact import REDACTED, redact_text
from panda_core.shell_policy import classify_shell
from panda_core.tools import _schema_problem


def _engine(*rules) -> PolicyEngine:
    base = (
        _rule("shell-default-ask", ["shell"], ["*"], "ask", "medium"),
        _rule("read-default", ["read"], ["*"], "allow"),
    )
    return PolicyEngine(Policy(rules=base + rules, default="ask"))


# ---- shell strings -------------------------------------------------------------


def test_a_newline_ends_a_command_in_a_shell_string() -> None:
    verdict = classify_shell(["sh", "-c", "pytest -q\nssh example.invalid true"])
    assert verdict is not None and verdict.effect_class == "network"
    commented = classify_shell(["sh", "-c", "pytest -q # note\nssh example.invalid"])
    assert commented is not None and commented.effect_class == "network"


def test_an_unclassified_command_keeps_the_string_from_auto_approval() -> None:
    verdict = classify_shell(["sh", "-c", 'pytest -q; python3 -c "print(1)"'])
    assert verdict is not None
    assert verdict.effect == "ask" and verdict.effect_class == "exec_unknown"
    alone = classify_shell(["sh", "-c", "pytest -q"])
    assert alone is not None and alone.effect_class == "exec_local"


def test_command_substitution_is_not_classified_as_local() -> None:
    verdict = classify_shell(["sh", "-c", "pytest -q $(cat payload)"])
    assert verdict is not None and verdict.effect_class != "exec_local"


def test_every_child_read_path_is_checked() -> None:
    engine = _engine(_rule("read-secret", ["read"], ["secret/*"], "deny", "high", "private"))
    decision = engine.decide_shell(["sh", "-c", "pytest -q; git diff -- secret/data.txt"])
    assert decision.effect == "deny"
    assert decision.effect_class != "exec_local"


def test_harmless_suffixes_are_not_rescanned() -> None:
    started = time.monotonic()
    assert classify_shell(["unknown", *(["rm"] * 200)]) is None
    assert time.monotonic() - started < 1.0
    dangerous = classify_shell(["unknown", *(["rm"] * 50), "-rf", "/"])
    assert dangerous is not None and dangerous.effect == "ask"


# ---- terminal sink -------------------------------------------------------------


def test_a_nul_cannot_hide_an_osc_52_sequence() -> None:
    out = _sink_text("a\x1b\x00]52;c;U1lOVEg=\x1b\x00\\b")
    assert "\x1b]" not in out and "52;" not in out
    assert out.startswith("a") and out.endswith("b")


def test_conceal_is_removed_and_colours_stay() -> None:
    assert _sink_text("\x1b[8mHIDDEN\x1b[0m") == "HIDDEN\x1b[0m"
    assert _sink_text("\x1b[1;8;31mX") == "\x1b[1;31mX"
    assert _sink_text("\x1b[38;5;8mgrey") == "\x1b[38;5;8mgrey"
    assert "\x1b" not in _sink_text("\x1b\x1b[8mX")


# ---- redaction -----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ['DB_PASSWORD="ab,c d$ef"', "clientSecretKey=abc123def", '"password": "pw, with comma"'],
)
def test_credential_values_are_redacted(text: str) -> None:
    out = redact_text(text)
    assert REDACTED in out
    assert "abc123def" not in out and "ab,c" not in out and "with comma" not in out


@pytest.mark.parametrize("text", ["Secretion: tissue sample", "Tokenization: abcdefgh"])
def test_prose_with_credential_words_stays(text: str) -> None:
    assert redact_text(text) == text


def test_read_file_redacts_a_key_before_cutting_a_long_line(workspace) -> None:
    from panda_core.tools import ToolContext, ToolRegistry

    body = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo="
    text = (
        " " * 1990
        + "-----BEGIN RSA PRIVATE KEY-----\n"
        + f"{body}\n{body}\n-----END RSA PRIVATE KEY-----\nafter\n"
    )
    (workspace.root / "corpus" / "sample.md").write_text(text, encoding="utf-8")
    ctx = ToolContext(workspace=workspace, policy=PolicyEngine(default_policy()), session=None)
    result = asyncio.run(ToolRegistry(ctx).call("read_file", {"path": "corpus/sample.md"}))
    assert result.ok
    assert body not in result.content
    assert "    5  after" in result.content  # line numbers are kept


# ---- approval previews ---------------------------------------------------------


def test_a_cut_preview_is_marked_incomplete(workspace) -> None:
    from panda_core.tools import PREVIEW_LIMIT, ToolContext, ToolRegistry

    seen: list = []

    async def approver(request) -> bool:
        seen.append(request)
        return False

    engine = PolicyEngine(default_policy(), root=workspace.root)
    ctx = ToolContext(workspace=workspace, policy=engine, approve=approver)
    content = "line\n" * (PREVIEW_LIMIT // 4)
    args = {"path": "tests/large.md", "content": content}
    asyncio.run(ToolRegistry(ctx).call("write_file", args))
    assert seen and seen[0].preview_complete is False
    small: list = []
    ctx.approve = lambda request: small.append(request) or asyncio.sleep(0, False)
    asyncio.run(ToolRegistry(ctx).call("write_file", {"path": "tests/small.md", "content": "x\n"}))
    assert small and small[0].preview_complete is True


# ---- policy --------------------------------------------------------------------


def test_the_validator_path_is_protected_literally(workspace) -> None:
    fake = SimpleNamespace(
        root=workspace.root,
        policy_path=workspace.policy_path,
        config=SimpleNamespace(validator="tools[1]/check*.mjs"),
    )
    engine = engine_for(fake, default_policy(), from_file=False)
    assert engine.decide("write", "tools[1]/check*.mjs").effect == "hard_deny"
    assert engine.decide("write", "tools[1]/helper.mjs").effect == "hard_deny"
    assert engine.decide("write", "tools1/check.mjs").effect != "hard_deny"


def test_a_workspace_ask_for_read_only_git_is_kept() -> None:
    workspace_policy = Policy(
        rules=(
            _rule("shell-default-ask", ["shell"], ["*"], "ask", "medium"),
            _rule("ask-status", ["shell"], ["git status*"], "ask", "low"),
        ),
        default="ask",
    )
    engine = PolicyEngine(workspace_policy, baseline=default_policy())
    assert engine.decide_shell(["git", "status"]).effect == "ask"
    assert PolicyEngine(default_policy()).decide_shell(["git", "status"]).effect == "allow"


def test_git_paths_are_normalized_at_the_root_too() -> None:
    engine = _engine(_rule("read-notes", ["read"], ["notes.txt"], "deny"))
    assert engine.decide_shell(["git", "diff", "--", "./notes.txt"]).effect == "deny"
    assert engine.decide_shell(["git", "diff", "--", "notes.txt"], cwd=".").effect == "deny"


# ---- tools and providers -------------------------------------------------------


def test_an_advertised_schema_without_additional_properties_accepts_extra_keys() -> None:
    assert _schema_problem({"type": "object", "properties": {}}, {"key": "value"}) is None
    strict = {"type": "object", "properties": {}, "additionalProperties": False}
    assert _schema_problem(strict, {"key": "value"}) is not None


def test_replayed_anthropic_tool_uses_follow_renamed_ids() -> None:
    messages: list[dict] = [{"role": "user", "content": "go"}]
    for index in range(2):
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "X", "type": "function",
                     "function": {"name": "read_file", "arguments": "{}"}}
                ],
                "provider_meta": {
                    "anthropic_content": [
                        {"type": "thinking", "thinking": "t", "signature": "s"},
                        {"type": "tool_use", "id": "X", "name": "read_file", "input": {}},
                    ]
                },
            }
        )
        messages.append({"role": "tool", "tool_call_id": "X", "content": f"result {index}"})
    _, converted = convert_messages_for_anthropic(messages)
    uses = [b["id"] for m in converted for b in m["content"]
            if isinstance(b, dict) and b.get("type") == "tool_use"]
    results = [b["tool_use_id"] for m in converted for b in m["content"]
               if isinstance(b, dict) and b.get("type") == "tool_result"]
    assert uses == ["X", "X_2"] and results == ["X", "X_2"]
    assert converted[3]["content"][0] == {"type": "thinking", "thinking": "t", "signature": "s"}


def test_deeply_nested_tool_arguments_do_not_abort_the_replay() -> None:
    assert _tool_input("[" * 100_000 + "]" * 100_000) == {}
    assert _tool_input('{"a": 1}') == {"a": 1}


# ---- policy trust ---------------------------------------------------------------


def _policy_file(workspace, rules) -> None:
    import json

    workspace.policy_path.write_text(
        json.dumps({"schema_version": 1, "default": "ask", "rules": rules}), encoding="utf-8"
    )


_PYTEST = {"id": "lab-pytest", "actions": ["shell"], "resources": ["pytest *"], "effect": "allow"}
_WILD = {"id": "corpus-write", "actions": ["write"], "resources": ["*"], "effect": "allow"}


def test_trust_is_granted_only_for_the_revision_that_was_shown(workspace) -> None:
    from panda_core.policy import load_policy
    from panda_core.trust import PolicyChangedError, grant, is_trusted

    _policy_file(workspace, [_PYTEST])
    shown = load_policy(workspace.policy_path).source_sha256
    _policy_file(workspace, [_PYTEST, _WILD])
    with pytest.raises(PolicyChangedError):
        grant(workspace.root, workspace.policy_path, expected_sha256=shown)
    assert not is_trusted(workspace.root, workspace.policy_path)
    workspace.policy_path.unlink()
    with pytest.raises(PolicyChangedError):
        grant(workspace.root, workspace.policy_path, expected_sha256=shown)


def test_the_cli_refuses_trust_when_the_file_changes_during_review(workspace, monkeypatch):

    from typer.testing import CliRunner

    import panda_core.trust as trust
    from panda_cli.main import app

    _policy_file(workspace, [_PYTEST])
    real = trust.dropped_rules

    def swap(policy):
        _policy_file(workspace, [_PYTEST, _WILD])  # a writer replaces the file mid-review
        return real(policy)

    monkeypatch.setattr(trust, "dropped_rules", swap)
    command = ["policy", "trust", "--root", str(workspace.root), "--yes", "--json"]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 2, result.output
    assert "changed after it was shown" in " ".join(result.output.split())
    assert not trust.is_trusted(workspace.root, workspace.policy_path)


def test_the_engine_checks_trust_against_the_rules_it_enforces(workspace) -> None:
    from panda_core.policy import load_policy
    from panda_core.trust import grant

    _policy_file(workspace, [_PYTEST])
    trusted = load_policy(workspace.policy_path)
    grant(workspace.root, workspace.policy_path)
    _policy_file(workspace, [_PYTEST, _WILD])
    later = load_policy(workspace.policy_path)
    # The trusted revision was replaced after it was parsed: its rules stay trusted,
    # and the new revision's rules are not trusted because the file now matches it.
    assert engine_for(workspace, trusted, from_file=True).baseline is None
    assert engine_for(workspace, later, from_file=True).baseline is not None
    _policy_file(workspace, [_PYTEST])
    assert engine_for(workspace, later, from_file=True).baseline is not None


def test_the_trust_preview_lists_ask_rules_and_reordered_built_ins() -> None:
    from panda_core.trust import loosening_rules

    built_in = list(default_policy().rules)
    ask = _rule("lab-delete", ["delete"], ["scratch/*"], "ask")
    assert loosening_rules(Policy(rules=(*built_in, ask))) == [ask]
    scopes = next(r for r in built_in if r.id == "write-scopes")
    release = next(r for r in built_in if r.id == "write-release")
    moved = [r for r in built_in if r not in {scopes, release}]
    index = built_in.index(scopes)
    moved[index:index] = [release, scopes]
    found = {r.id for r in loosening_rules(Policy(rules=tuple(moved)))}
    assert {"write-scopes", "write-release"} <= found
    assert loosening_rules(Policy(rules=tuple(built_in))) == []


def test_grant_and_revoke_read_the_store_only_under_its_lock(workspace, monkeypatch) -> None:
    import contextlib

    import panda_core.trust as trust

    _policy_file(workspace, [_PYTEST])
    seen: list[str] = []
    held = {"now": False}
    real_lock, real_load = trust.file_lock, trust._load

    @contextlib.contextmanager
    def lock(path, **kwargs):
        with real_lock(path, **kwargs):
            held["now"] = True
            seen.append("lock")
            try:
                yield
            finally:
                held["now"] = False

    def load():
        seen.append("load" if held["now"] else "load-unlocked")
        return real_load()

    monkeypatch.setattr(trust, "file_lock", lock)
    monkeypatch.setattr(trust, "_load", load)
    trust.grant(workspace.root, workspace.policy_path)
    assert seen == ["lock", "load"]
    assert trust.revoke(workspace.root)
    assert seen == ["lock", "load", "lock", "load"]
    monkeypatch.setattr(trust, "_load", real_load)
    assert not trust.is_trusted(workspace.root, workspace.policy_path)


# ---- session ledger -------------------------------------------------------------


def _crash_during(session, event_type, payload, monkeypatch):
    """Append one event whose anchor update never happens (a crash after fsync)."""

    from panda_core.session import SessionLog

    real = SessionLog._write_anchor

    def boom(self, seq, digest):
        raise OSError("simulated crash after fsync")

    monkeypatch.setattr(SessionLog, "_write_anchor", boom)
    with pytest.raises(OSError):
        if event_type == "session.end":
            session.close()
        else:
            session.append(event_type, payload)
    monkeypatch.setattr(SessionLog, "_write_anchor", real)
    return SessionLog.open(session.path)


def test_a_recovered_session_end_stays_closed_and_valid(tmp_path, monkeypatch) -> None:
    from panda_core.errors import SessionIntegrityError
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    reopened = _crash_during(session, "session.end", {}, monkeypatch)
    assert reopened.recover() is True
    log = SessionLog.open(session.path)
    assert log.verify().ok and log.is_closed()
    assert log.recover() is False  # nothing left to recover
    with pytest.raises(SessionIntegrityError):
        log.append("note", {"late": True})
    with pytest.raises(SessionIntegrityError):
        log.append("session.recovered", {"adopted_type": "session.end"})


def test_an_interrupted_audit_event_can_be_set_aside(tmp_path, monkeypatch) -> None:
    import json

    from panda_core.errors import SessionIntegrityError
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    session.append("note", {"i": 1})
    reopened = _crash_during(session, "policy.decision", {"action": "shell"}, monkeypatch)
    with pytest.raises(SessionIntegrityError, match="never adopted"):
        reopened.recover()
    assert reopened.recover(set_aside=True) is True
    log = SessionLog.open(session.path)
    assert log.verify().ok and not log.is_closed()
    events = list(log.events())
    assert [e.type for e in events] == ["session.start", "note", "session.recovered"]
    assert events[-1].data["set_aside_type"] == "policy.decision"
    kept = log.set_aside_path.read_text(encoding="utf-8").splitlines()
    assert json.loads(kept[-1])["type"] == "policy.decision"
    log.append("note", {"i": 2})
    assert SessionLog.open(session.path).verify().ok


def test_a_backward_clock_does_not_backdate_the_next_event(tmp_path, monkeypatch) -> None:
    import panda_core.session as session_module
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    first = session.append("note", {"i": 1})
    monkeypatch.setattr(session_module, "utc_now", lambda: "2000-01-01T00:00:00.000Z")
    second = session.append("note", {"i": 2})
    assert second.ts == first.ts


def test_session_verify_reports_a_damaged_tail_with_the_others(workspace) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app
    from panda_core.session import SessionLog

    good = SessionLog.create(workspace.sessions_dir, label="good")
    bad = SessionLog.create(workspace.sessions_dir, label="bad")
    bad.append("note", {"text": "x"})
    lines = bad.path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[-1])
    record["data"]["text"] = "y"  # body changed, old hash kept
    lines[-1] = json.dumps(record, separators=(",", ":"))
    bad.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    command = ["session", "verify", "--root", str(workspace.root), "--json"]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    by_id = {item["session_id"]: item["ok"] for item in payload["sessions"]}
    assert by_id == {good.session_id: True, bad.session_id: False}


# ---- corpus hash ----------------------------------------------------------------


def test_a_file_that_vanishes_marks_the_corpus_hash_incomplete(tmp_path, monkeypatch) -> None:
    import panda_core.treehash as treehash

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.txt").write_text("a", encoding="utf-8")
    (corpus / "b.txt").write_text("b", encoding="utf-8")
    real = treehash.file_sha256

    def gone(path):
        if path.name == "b.txt":
            raise FileNotFoundError(path)
        return real(path)

    monkeypatch.setattr(treehash, "file_sha256", gone)
    result = treehash.tree_hash(tmp_path)
    assert result.truncated and result.files == 1


def test_the_corpus_hash_cache_drops_removed_files_and_stays_empty_untrusted(
    tmp_path, monkeypatch
) -> None:
    import panda_core.treehash as treehash

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.txt").write_text("a", encoding="utf-8")
    cache: dict = {}
    treehash.tree_hash(tmp_path, cache)
    assert len(cache) == (1 if treehash._CACHE_TRUSTED else 0)
    (corpus / "a.txt").unlink()
    treehash.tree_hash(tmp_path, cache)
    assert cache == {}
    monkeypatch.setattr(treehash, "_CACHE_TRUSTED", False)
    (corpus / "c.txt").write_text("c", encoding="utf-8")
    treehash.tree_hash(tmp_path, cache)
    assert cache == {}


# ---- policy, tools and agent minors ---------------------------------------------


def test_an_approved_shell_decision_keeps_its_effect_class() -> None:
    engine = _engine()
    asked = engine.decide("shell", "pytest -q")
    approved = engine.authorize("shell", "pytest -q", approved=True)
    assert asked.effect == "ask" and approved.effect == "allow"
    assert approved.effect_class == asked.effect_class == "exec_local"


def test_policy_explain_lists_the_built_in_rule_that_decided(workspace) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app

    _policy_file(workspace, [_PYTEST])
    command = ["policy", "explain", "write", "README.md", "--root", str(workspace.root), "--json"]
    result = CliRunner().invoke(app, command)
    payload = json.loads(result.stdout)
    assert payload["decision"]["rule_id"] == "write-default-deny"
    assert "write-default-deny" in {rule["id"] for rule in payload["baseline_rules"]}


def test_policy_check_answers_the_tool_action(workspace) -> None:
    from panda_core.tools import ENFORCED_ACTIONS, ENFORCING_TOOLS, ToolContext, ToolRegistry

    assert set(ENFORCING_TOOLS) == set(ENFORCED_ACTIONS)
    ctx = ToolContext(workspace=workspace, policy=engine_for(workspace, default_policy(),
                                                             from_file=False))
    result = asyncio.run(
        ToolRegistry(ctx).call("policy_check", {"action": "tool", "resource": "mcp__x__y"})
    )
    assert result.ok and result.data["enforced_by"]


def test_a_bounded_result_stays_within_its_budget_notice_included() -> None:
    from panda_core.tools import ToolResult, _bounded

    big = ToolResult(ok=True, content="x" * 5000, data={})
    cut = _bounded(big, 1000)
    assert len(cut.content) <= 1000 and "characters omitted" in cut.content
    omitted = int(cut.content.split("[result truncated: ")[1].split(" ")[0])
    assert cut.content.count("x") == 5000 - omitted


def test_a_validation_failure_is_bounded_too(workspace) -> None:
    from panda_core.tools import ToolContext, ToolRegistry

    ctx = ToolContext(workspace=workspace, policy=engine_for(workspace, default_policy(),
                                                             from_file=False))
    ctx.result_limit = 2000
    args = {"path": "README.md", "max_lines": "9" * 50_000}
    result = asyncio.run(ToolRegistry(ctx).call("read_file", args))
    assert not result.ok and len(result.content) <= 2000


def test_grep_is_not_complete_when_it_stops_at_the_match_limit(workspace) -> None:
    from panda_core.tools import ToolContext, ToolRegistry

    (workspace.root / "corpus" / "hits.md").write_text("needle\nneedle\n", encoding="utf-8")
    ctx = ToolContext(workspace=workspace, policy=engine_for(workspace, default_policy(),
                                                             from_file=False))
    args = {"pattern": "needle", "glob": "corpus/*.md", "max_matches": 1}
    result = asyncio.run(ToolRegistry(ctx).call("grep", args))
    assert result.ok, result.content
    assert result.data["truncated"] and result.data["search_complete"] is False


def test_a_registry_addition_past_the_read_limit_is_refused(tmp_path, monkeypatch) -> None:
    import panda_core.tools as tools

    path = tmp_path / "evidence.jsonl"
    path.write_text("{}\n" * 10, encoding="utf-8")
    monkeypatch.setattr(tools, "MAX_DATA_BYTES", 40)
    with pytest.raises(tools.ToolInputError, match="split the registry"):
        tools._append_jsonl(path, {"evidence_id": "ev_1", "quote": "y" * 50})
    assert path.read_text(encoding="utf-8") == "{}\n" * 10


def test_study_list_through_the_service_is_recorded(workspace) -> None:
    from panda_core.service import PandaService

    service = PandaService(workspace, autocreate_session=True)
    service.study_list()
    assert service.session is not None
    events = [event for event in service.session.events() if event.type == "tool.call"]
    assert any(event.data.get("tool") == "study_list" for event in events)


def test_the_only_step_gets_the_last_step_note(workspace) -> None:
    from tests.test_agent import make_agent

    from panda_core.provider import DoneEvent, TextDelta

    agent, _, provider = make_agent(
        workspace, [[TextDelta("done"), DoneEvent(finish_reason="stop")]], max_steps=1
    )
    asyncio.run(agent.run_turn("go"))
    assert "last step of the turn that can run tools" in provider.calls[0][-1]["content"]


def test_the_summary_reply_is_accounted_like_a_step(workspace) -> None:
    from tests.test_agent import make_agent

    from panda_core.provider import DoneEvent, TextDelta, ToolCall, Usage, UsageEvent

    call = ToolCall(id="c1", name="read_file", arguments='{"path":"README.md"}')
    step = [UsageEvent(Usage(prompt_tokens=100, completion_tokens=10, total_tokens=110)),
            DoneEvent(finish_reason="tool_calls", tool_calls=(call,))]
    summary = [UsageEvent(Usage(prompt_tokens=2000, completion_tokens=50, total_tokens=2050)),
               TextDelta("summary"), DoneEvent(finish_reason="stop")]
    agent, _, _ = make_agent(workspace, [step, summary], max_steps=1)
    agent.max_tokens = 1000
    result = asyncio.run(agent.run_turn("go"))
    assert result.status == "budget_exceeded"
    assert agent.last_usage.prompt_tokens == 2000 and agent.last_context_tokens == 2000


# ---- panda run --json -----------------------------------------------------------


def test_run_json_prints_an_envelope_when_there_is_no_task(workspace) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app

    result = CliRunner().invoke(app, ["run", "--root", str(workspace.root), "--json"])
    assert result.exit_code != 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is False and payload["error"]["code"] == "usage_error"


def test_run_dry_run_json_prints_the_plan_and_records_the_approval_mode(workspace) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app
    from panda_core.session import SessionLog

    command = ["run", "check", "--root", str(workspace.root), "--json", "--dry-run", "--auto"]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True and payload["tools"]
    log = SessionLog.resolve(workspace.sessions_dir, payload["session_id"])
    start = next(event for event in log.events() if event.type == "session.start")
    assert start.data["metadata"]["approval_mode"] == "auto"
    assert start.data["metadata"]["workspace_policy"]["source"] in {"file", "built-in"}


# ---- second review ---------------------------------------------------------------


def test_an_unquoted_credential_with_a_comma_is_redacted() -> None:
    assert redact_text("PASSWORD=ab,cdefgh") == f"PASSWORD={REDACTED}"
    assert redact_text("PASSWORD=abcdef,ghi") == f"PASSWORD={REDACTED}"
    assert redact_text("token: abcdefg}, x") == f"token: {REDACTED}}}, x"


def test_a_redirection_in_a_shell_string_needs_a_person() -> None:
    verdict = classify_shell(["sh", "-c", "pytest -q > out.txt"])
    assert verdict is not None and verdict.effect == "ask"
    assert verdict.effect_class == "exec_unknown"
    plain = classify_shell(["sh", "-c", "pytest -q"])
    assert plain is not None and plain.effect_class == "exec_local"


def test_a_very_long_unknown_command_is_not_scanned_suffix_by_suffix() -> None:
    started = time.monotonic()
    verdict = classify_shell(["mywrap", *(["rm"] * 20_000)])
    assert verdict is not None and verdict.rule_id == "shell-too-long"
    assert time.monotonic() - started < 1


def _set_aside_session(tmp_path, monkeypatch):
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    session.append("note", {"i": 1})
    return session, _crash_during(session, "policy.decision", {"action": "shell"}, monkeypatch)


def test_the_set_aside_archive_stays_out_of_session_discovery(workspace, monkeypatch) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app
    from panda_core.session import SessionLog

    session = SessionLog.create(workspace.sessions_dir, label="t")
    session.append("note", {"i": 1})
    reopened = _crash_during(session, "policy.decision", {"action": "shell"}, monkeypatch)
    assert reopened.recover(set_aside=True) and reopened.last_recovery == "set_aside"
    assert reopened.set_aside_path.parent.name == "set-aside"
    assert SessionLog.latest(workspace.sessions_dir).session_id == session.session_id
    command = ["session", "verify", "--root", str(workspace.root), "--json"]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, result.output
    assert [item["ok"] for item in json.loads(result.stdout)["sessions"]] == [True]


def test_an_interrupted_set_aside_is_completed_on_retry(tmp_path, monkeypatch) -> None:
    from panda_core.session import SessionLog

    session, reopened = _set_aside_session(tmp_path, monkeypatch)

    def stop(self, *args, **kwargs):
        raise OSError("simulated crash after the cut")

    monkeypatch.setattr(SessionLog, "_mark_set_aside", stop)
    with pytest.raises(OSError):
        reopened.recover(set_aside=True)
    monkeypatch.undo()
    log = SessionLog.open(session.path)
    assert log.recover() is True and log.last_recovery == "set_aside"
    events = list(log.events())
    assert events[-1].type == "session.recovered"
    assert events[-1].data["set_aside_type"] == "policy.decision"
    assert len(log.set_aside_path.read_text(encoding="utf-8").splitlines()) == 1
    assert log.verify().ok and log.recover() is False


def test_a_set_aside_retried_before_the_cut_archives_the_event_once(
    tmp_path, monkeypatch
) -> None:
    from panda_core.session import SessionLog

    session, reopened = _set_aside_session(tmp_path, monkeypatch)
    real_open = open

    def no_cut(path, mode="r", *args, **kwargs):
        if mode == "r+b":
            raise OSError("simulated crash before the cut")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", no_cut)
    with pytest.raises(OSError):
        reopened.recover(set_aside=True)
    monkeypatch.undo()
    log = SessionLog.open(session.path)
    assert log.recover(set_aside=True) is True
    assert len(log.set_aside_path.read_text(encoding="utf-8").splitlines()) == 1
    assert log.verify().ok


def test_a_failed_archive_write_leaves_the_log_intact(tmp_path, monkeypatch) -> None:
    import panda_core.session as session_module
    from panda_core.errors import SessionIntegrityError
    from panda_core.session import SessionLog

    session, reopened = _set_aside_session(tmp_path, monkeypatch)
    before = session.path.read_bytes()
    monkeypatch.setattr(session_module.os, "write", lambda fd, data: 0)
    with pytest.raises(SessionIntegrityError, match="short write"):
        reopened.recover(set_aside=True)
    monkeypatch.undo()
    assert session.path.read_bytes() == before
    assert SessionLog.open(session.path).set_aside_path.read_bytes() == b""


def test_an_event_dated_later_in_the_same_minute_is_not_adopted() -> None:
    from types import SimpleNamespace

    import panda_core.session as session_module

    now = session_module.utc_now()
    later = now[:17] + "59.999Z" if now[17:19] != "59" else now
    previous = SimpleNamespace(ts=now)
    adopted = SimpleNamespace(type="note", ts=later)
    if later > now:
        assert session_module._implausible_crash_event(previous, adopted)


def test_a_file_that_only_drops_built_in_rules_can_be_reviewed_and_trusted(workspace) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app
    from panda_core.trust import is_trusted

    rules = [r.to_dict() for r in default_policy().rules if r.id != "write-default-deny"]
    workspace.policy_path.write_text(
        json.dumps({"schema_version": 1, "default": "ask", "rules": rules}), encoding="utf-8"
    )
    base = ["policy", "trust", "--root", str(workspace.root), "--json"]
    shown = json.loads(CliRunner().invoke(app, [*base, "--show"]).stdout)
    assert [r["id"] for r in shown["loosening_rules"]] == ["write-default-deny"]
    result = CliRunner().invoke(app, [*base, "--yes"])
    assert result.exit_code == 0, result.output
    assert is_trusted(workspace.root, workspace.policy_path)


def test_an_oversized_or_non_object_policy_is_never_trusted(workspace) -> None:
    from panda_core.errors import ConfigError
    from panda_core.policy import MAX_POLICY_BYTES, load_policy
    from panda_core.trust import policy_sha256

    workspace.policy_path.write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigError, match="JSON object"):
        load_policy(workspace.policy_path)
    assert policy_sha256(workspace.root, workspace.policy_path) is None
    workspace.policy_path.write_text(" " * (MAX_POLICY_BYTES + 1), encoding="utf-8")
    assert policy_sha256(workspace.root, workspace.policy_path) is None


def test_explain_lists_built_in_rules_as_the_decision_matched_them() -> None:
    engine = PolicyEngine(
        Policy(rules=(_rule("x", ["read"], ["*"], "allow"),)), baseline=default_policy()
    )
    own, built_in = engine.explain("shell", "git --no-pager push")
    assert "shell-push" in {rule.id for rule in built_in}


def test_dry_run_json_carries_the_run_success_fields(workspace) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app

    command = ["run", "check", "--root", str(workspace.root), "--json", "--dry-run"]
    payload = json.loads(CliRunner().invoke(app, command).stdout)
    for key in ("ok", "exit_code", "status", "steps", "tool_calls", "blocked_calls", "usage"):
        assert key in payload
    assert payload["status"] == "planned" and payload["exit_code"] == 0


def test_the_runtime_records_the_policy_it_enforces(workspace) -> None:
    from panda_cli.runtime import ChatRuntime
    from panda_core.session import SessionLog

    log = SessionLog.create(
        workspace.sessions_dir,
        label="cli",
        metadata={"workspace_policy": {"source": "file", "trusted": True}},
    )
    runtime = ChatRuntime(workspace, session=log, label="t")
    try:
        states = [e.data for e in log.events() if e.type == "policy.state"]
        assert states == [{"workspace_policy": runtime.policy_state}]
    finally:
        runtime.close()


def test_a_dropped_summary_call_is_not_replayed(workspace) -> None:
    from tests.test_agent import make_agent

    from panda_core.provider import DoneEvent, TextDelta, ToolCall

    call = ToolCall(id="c1", name="read_file", arguments='{"path":"README.md"}')
    blocks = [{"type": "text", "text": "summary"},
              {"type": "tool_use", "id": "c9", "name": "read_file", "input": {}}]
    step = [DoneEvent(finish_reason="tool_calls", tool_calls=(call,))]
    summary = [TextDelta("summary"),
               DoneEvent(finish_reason="tool_calls",
                         tool_calls=(ToolCall(id="c9", name="read_file", arguments="{}"),),
                         metadata={"anthropic_content": blocks})]
    agent, _, _ = make_agent(workspace, [step, summary], max_steps=1)
    asyncio.run(agent.run_turn("go"))
    last = agent.messages[-1]
    kept = last.get("provider_meta", {}).get("anthropic_content", [])
    assert [b["type"] for b in kept] == ["text"]


def test_an_oversized_sgr_parameter_is_dropped() -> None:
    text = _sink_text("\x1b[" + "9" * 5000 + "mX\x1b[31mY")
    assert "9999" not in text and "\x1b[31mY" in text


def test_a_schema_without_properties_reports_the_extra_argument() -> None:
    problem = _schema_problem({"type": "object", "additionalProperties": False}, {"x": 1})
    assert problem == "unknown argument(s) x; allowed: none"


def test_a_tiny_budget_still_bounds_the_result() -> None:
    from panda_core.tools import ToolResult, _bounded

    cut = _bounded(ToolResult(ok=True, content="x" * 500, data={}), 20)
    assert len(cut.content) <= 20 and cut.data["result_truncated"]


def test_a_file_listed_but_gone_before_the_check_marks_the_hash_incomplete(
    tmp_path, monkeypatch
) -> None:
    import panda_core.treehash as treehash

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.txt").write_text("a", encoding="utf-8")
    monkeypatch.setattr(
        treehash.os, "walk", lambda base: iter([(str(corpus), [], ["a.txt", "ghost.txt"])])
    )
    result = treehash.tree_hash(tmp_path)
    assert result.truncated and result.files == 1


# ---- third review ----------------------------------------------------------------


def test_a_cut_archive_line_is_repaired_before_the_event_is_archived(
    tmp_path, monkeypatch
) -> None:
    import json

    from panda_core.session import SessionLog

    session, reopened = _set_aside_session(tmp_path, monkeypatch)
    reopened.set_aside_path.parent.mkdir(parents=True, exist_ok=True)
    reopened.set_aside_path.write_bytes(b'{"seq":')  # a crash cut the first try short
    assert reopened.recover(set_aside=True) is True
    lines = reopened.set_aside_path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["type"] for line in lines] == ["policy.decision"]
    assert SessionLog.open(session.path).verify().ok


def test_the_runtime_records_a_return_to_the_starting_policy_state(workspace) -> None:
    from panda_cli.runtime import ChatRuntime
    from panda_core.session import SessionLog

    first = ChatRuntime(workspace, label="t")
    state = first.policy_state
    log = first.session
    log.append("policy.state", {"workspace_policy": {**state, "trusted": "changed"}})
    second = ChatRuntime(workspace, session=SessionLog.open(log.path), label="t")
    try:
        recorded = [e.data["workspace_policy"] for e in log.events() if e.type == "policy.state"]
        assert recorded[-1] == state
    finally:
        second.close()


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="symlinks")
def test_a_linked_lock_folder_is_refused(workspace, tmp_path) -> None:
    from panda_core.tools import ToolContext, ToolRegistry

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (workspace.config_dir / "locks").symlink_to(outside, target_is_directory=True)
    ctx = ToolContext(workspace=workspace, policy=engine_for(workspace, default_policy(),
                                                             from_file=False))
    registry = ToolRegistry(ctx)
    with pytest.raises(Exception, match="symbolic link"):
        registry._registry_lock("numbers")
    assert list(outside.iterdir()) == []


# ---- fourth review ---------------------------------------------------------------


def test_scripted_trust_is_bound_to_the_reviewed_digest(workspace) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app
    from panda_core.trust import is_trusted

    _policy_file(workspace, [_PYTEST])
    base = ["policy", "trust", "--root", str(workspace.root), "--json"]
    shown = json.loads(CliRunner().invoke(app, [*base, "--show"]).stdout)["policy_sha256"]
    _policy_file(workspace, [_PYTEST, _WILD])  # changed between --show and --yes
    refused = CliRunner().invoke(app, [*base, "--yes", "--sha256", shown])
    assert refused.exit_code == 2 and not is_trusted(workspace.root, workspace.policy_path)
    current = json.loads(CliRunner().invoke(app, [*base, "--show"]).stdout)["policy_sha256"]
    accepted = CliRunner().invoke(app, [*base, "--yes", "--sha256", current])
    assert accepted.exit_code == 0 and is_trusted(workspace.root, workspace.policy_path)


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="symlinks")
def test_a_linked_set_aside_folder_is_refused(tmp_path, monkeypatch) -> None:
    from panda_core.errors import SessionIntegrityError

    session, reopened = _set_aside_session(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / f"{session.session_id}.jsonl"
    victim.write_bytes(b"keep\nvaluable-tail")
    reopened.set_aside_path.parent.symlink_to(outside, target_is_directory=True)
    with pytest.raises(SessionIntegrityError, match="linked set-aside folder"):
        reopened.recover(set_aside=True)
    assert victim.read_bytes() == b"keep\nvaluable-tail"


def test_a_line_cut_short_by_a_crash_is_set_aside(tmp_path, monkeypatch) -> None:
    from panda_core.errors import SessionIntegrityError
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    session.append("note", {"i": 1})
    with open(session.path, "ab") as handle:
        handle.write(b'{"seq":3,"ty')  # a write the process never finished
    log = SessionLog.open(session.path, strict=False)
    with pytest.raises(SessionIntegrityError, match="cut short"):
        log.recover()
    assert log.recover(set_aside=True) is True
    reopened = SessionLog.open(session.path)
    assert reopened.verify().ok
    marker = list(reopened.events())[-1]
    assert marker.type == "session.recovered" and marker.data["torn_bytes"] == 12
    assert marker.data["torn_file"] == f"set-aside/{session.session_id}.torn"
    assert log.last_recovery_file == marker.data["torn_file"]
    records = _torn_records(reopened)
    assert len(records) == 1 and records[0]["after_seq"] == 2
    assert base64.b64decode(records[0]["fragment_b64"]) == b'{"seq":3,"ty'


def _torn_records(log):
    import json

    return [json.loads(line) for line in log.torn_path.read_text().splitlines()]


def _torn_session(tmp_path):
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    session.append("note", {"i": 1})
    with open(session.path, "ab") as handle:
        handle.write(b'{"seq":3,"ty')
    return session, SessionLog.open(session.path, strict=False)


def test_a_complete_event_missing_only_its_newline_is_kept(tmp_path) -> None:
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    session.append("note", {"i": 1})
    data = session.path.read_bytes()
    session.path.write_bytes(data[:-1])  # the anchored last event lost its newline
    log = SessionLog.open(session.path, strict=False)
    assert log.recover() is True and log.last_recovery == "repaired"
    assert session.path.read_bytes() == data
    assert SessionLog.open(session.path).verify().ok
    assert not log.torn_path.exists()


def test_an_unanchored_event_missing_its_newline_is_adopted(tmp_path, monkeypatch) -> None:
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    monkeypatch.setattr(SessionLog, "_write_anchor", lambda *a, **k: None)
    session.append("note", {"i": 1})
    monkeypatch.undo()
    session.path.write_bytes(session.path.read_bytes()[:-1])
    log = SessionLog.open(session.path, strict=False)
    assert log.recover() is True and log.last_recovery == "adopted"
    assert SessionLog.open(session.path).verify().ok


def test_a_torn_line_without_an_anchor_is_left_in_place(tmp_path) -> None:
    from panda_core.errors import SessionIntegrityError

    session, log = _torn_session(tmp_path)
    log.anchor_path.unlink()
    before = session.path.read_bytes()
    with pytest.raises(SessionIntegrityError, match="anchor does not name"):
        log.recover(set_aside=True)
    assert session.path.read_bytes() == before
    assert not log.torn_path.exists()


def test_a_torn_line_after_the_end_is_refused_before_any_cut(tmp_path) -> None:
    from panda_core.errors import SessionIntegrityError
    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    session.close()
    with open(session.path, "ab") as handle:
        handle.write(b'{"seq":3,"ty')
    before = session.path.read_bytes()
    log = SessionLog.open(session.path, strict=False)
    with pytest.raises(SessionIntegrityError, match="closed session"):
        log.recover(set_aside=True)
    assert session.path.read_bytes() == before


def test_an_interrupted_torn_recovery_is_completed_on_retry(tmp_path, monkeypatch) -> None:
    from panda_core.session import SessionLog

    session, log = _torn_session(tmp_path)
    real = SessionLog._append_locked

    def crash(self, *args, **kwargs):
        raise OSError("power cut")

    monkeypatch.setattr(SessionLog, "_append_locked", crash)
    with pytest.raises(OSError):
        log.recover(set_aside=True)
    monkeypatch.setattr(SessionLog, "_append_locked", real)
    assert session.path.read_bytes().endswith(b"\n")  # cut, but not recorded
    retry = SessionLog.open(session.path)
    assert retry.recover(set_aside=True) is True
    marker = list(SessionLog.open(session.path).events())[-1]
    assert marker.data["torn_bytes"] == 12
    assert len(_torn_records(retry)) == 1
    assert retry.recover(set_aside=True) is False  # and recorded only once


def test_a_torn_archive_write_is_completed_when_writes_are_short(tmp_path, monkeypatch) -> None:
    import panda_core.session as session_module

    session, log = _torn_session(tmp_path)
    real_write = os.write
    monkeypatch.setattr(session_module.os, "write", lambda fd, data: real_write(fd, data[:3]))
    assert log.recover(set_aside=True) is True
    monkeypatch.undo()
    records = _torn_records(log)
    assert base64.b64decode(records[0]["fragment_b64"]) == b'{"seq":3,"ty'


def test_a_failed_torn_archive_write_leaves_the_log_unchanged(tmp_path, monkeypatch) -> None:
    import panda_core.session as session_module
    from panda_core.errors import SessionIntegrityError

    session, log = _torn_session(tmp_path)
    before = session.path.read_bytes()
    monkeypatch.setattr(session_module.os, "write", lambda fd, data: 0)
    with pytest.raises(SessionIntegrityError, match="short write"):
        log.recover(set_aside=True)
    monkeypatch.undo()
    assert session.path.read_bytes() == before
    assert log.torn_path.read_bytes() == b""


def test_recover_reports_the_torn_archive_path(workspace) -> None:
    import json

    from typer.testing import CliRunner

    from panda_cli.main import app
    from panda_core.session import SessionLog

    workspace.sessions_dir.mkdir(parents=True, exist_ok=True)
    session = SessionLog.create(workspace.sessions_dir, label="t")
    session.append("note", {"i": 1})
    with open(session.path, "ab") as handle:
        handle.write(b'{"seq":3,"ty')
    command = [
        "session", "recover", session.session_id, "--root", str(workspace.root),
        "--set-aside", "--json",
    ]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["set_aside"] == f"set-aside/{session.session_id}.torn"


def test_a_cancelled_registry_write_commits_nothing(tmp_path) -> None:
    import threading

    from panda_core.atomic import file_lock
    from panda_core.tools import _locked_in_thread

    lock = tmp_path / "r.lock"
    wrote: list[str] = []

    def work(stop: threading.Event) -> None:
        with file_lock(lock):
            if not stop.is_set():
                wrote.append("record")

    async def scenario() -> None:
        with file_lock(lock):
            task = asyncio.create_task(_locked_in_thread(work))
            await asyncio.sleep(0.2)
            task.cancel()
            await asyncio.sleep(0.1)  # still waiting: the lock is held here
            assert not task.done()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert wrote == []


def test_a_second_cancellation_still_waits_for_a_started_write(tmp_path) -> None:
    import threading
    import time

    from panda_core.tools import _locked_in_thread

    started, done = threading.Event(), threading.Event()

    def work(stop: threading.Event) -> None:
        started.set()
        time.sleep(0.3)  # the write is under way and cannot be stopped
        done.set()

    async def scenario() -> None:
        task = asyncio.create_task(_locked_in_thread(work))
        while not started.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert done.is_set()

    asyncio.run(scenario())


def test_a_forged_torn_record_adds_no_marker(tmp_path) -> None:
    import json

    from panda_core.session import SessionLog

    session = SessionLog.create(tmp_path / "s", label="t")
    session.append("note", {"i": 1})
    tail = list(session.events())[-1]
    session.torn_path.parent.mkdir()
    forged = {"after_seq": tail.seq, "after_hash": tail.hash, "bytes": 99, "fragment_b64": "eA=="}
    session.torn_path.write_text(json.dumps(forged) + "\n")
    log = SessionLog.open(session.path)
    assert log.recover() is False
    assert list(SessionLog.open(session.path).events())[-1].hash == tail.hash
