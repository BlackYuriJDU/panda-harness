"""Tool registry: path containment, policy, approval, and biomedical reads."""

from __future__ import annotations

import asyncio
import json
import sys

from panda_core.policy import PolicyEngine, load_policy_or_default
from panda_core.session import SessionLog
from panda_core.tools import (
    ApprovalRequest,
    ToolContext,
    ToolRegistry,
    _cap,
    _scrubbed_env,
    _sha256_file,
    _sha256_text,
)


def make_registry(workspace, *, approver=None) -> tuple[ToolRegistry, SessionLog]:
    session = SessionLog.create(workspace.sessions_dir, label="tools-test")
    policy, _ = load_policy_or_default(workspace.policy_path)
    ctx = ToolContext(
        workspace=workspace,
        policy=PolicyEngine(policy, root=workspace.root),
        session=session,
        approve=approver,
    )
    return ToolRegistry(ctx), session


def test_cap_points_to_narrower_requests() -> None:
    capped = _cap("x" * 50, 10)
    assert capped.startswith("x" * 10)
    assert "truncated 40 chars" in capped
    assert "start_line/max_lines" in capped
    assert _cap("short", 10) == "short"


def test_repo_map_returns_ranked_symbols(workspace) -> None:
    (workspace.root / "corpus" / "helper.py").write_text(
        "def unique_helper():\n    pass\n", encoding="utf-8"
    )
    registry, _ = make_registry(workspace)
    result = call(registry, "repo_map", query="unique_helper")
    assert result.ok, result.content
    assert result.data["entries"][0]["path"] == "corpus/helper.py"


def call(registry: ToolRegistry, name: str, **arguments):
    return asyncio.run(registry.call(name, arguments))


def test_specs_are_openai_ready(workspace) -> None:
    registry, _ = make_registry(workspace)
    specs = registry.to_openai()
    assert {spec["function"]["name"] for spec in specs} >= {
        "read_file",
        "write_file",
        "run_shell",
        "validate",
        "evidence_list",
    }
    assert all(spec["type"] == "function" for spec in specs)
    assert all("parameters" in spec["function"] for spec in specs)


def test_read_file_returns_numbered_lines(workspace) -> None:
    registry, _ = make_registry(workspace)
    result = call(registry, "read_file", path="README.md")
    assert result.ok
    assert "README.md:1-1 of 1 lines" in result.content
    assert result.data["path"] == "README.md"


def test_read_file_refuses_secrets(workspace) -> None:
    (workspace.root / ".env").write_text("TOKEN=do-not-read", encoding="utf-8")
    registry, _ = make_registry(workspace)
    result = call(registry, "read_file", path=".env")
    assert not result.ok
    assert result.blocked
    assert "read-secrets" in result.content


def test_path_escape_is_rejected(workspace) -> None:
    registry, _ = make_registry(workspace)
    result = call(registry, "read_file", path="../outside.txt")
    assert not result.ok
    assert "escapes the workspace" in result.content


def test_unknown_tool_and_missing_arguments(workspace) -> None:
    registry, _ = make_registry(workspace)
    unknown = call(registry, "nope")
    assert not unknown.ok
    assert "unknown tool" in unknown.content
    missing = call(registry, "read_file")
    assert not missing.ok
    assert "missing required argument" in missing.content


def test_write_defaults_to_deny(workspace) -> None:
    registry, _ = make_registry(workspace)
    result = call(registry, "write_file", path="README.md", content="overwritten")
    assert not result.ok
    assert result.blocked
    assert (workspace.root / "README.md").read_text(encoding="utf-8") == "# fixture corpus\n"


def test_write_inside_corpus_scope_is_allowed(workspace) -> None:
    registry, _ = make_registry(workspace)
    payload = "---\nclaim_id: claim-a\nstudy_id: gse160208\nstatus: draft\n---\n\nClaim body.\n"
    result = call(registry, "write_file", path="corpus/claims/claim-a.md", content=payload)
    assert result.ok, result.content
    assert result.data["created"]
    assert (workspace.root / "corpus/claims/claim-a.md").read_text(encoding="utf-8") == payload


def test_write_reports_auto_validation_failure(workspace, monkeypatch) -> None:
    monkeypatch.setenv("PANDA_FAKE_FAIL", "evidence")
    registry, _ = make_registry(workspace)
    result = call(registry, "write_file", path="corpus/claims/checked.md", content="body")
    assert result.ok, result.content
    validation = result.data["validation"]
    assert validation["ok"] is False
    assert validation["exit_code"] == 1


def test_auto_validate_can_be_disabled(workspace) -> None:
    workspace.config.auto_validate = False
    registry, _ = make_registry(workspace)
    result = call(registry, "write_file", path="corpus/claims/quiet.md", content="body")
    assert result.ok, result.content
    assert "validation" not in result.data


def test_edit_file_requires_unique_match(workspace) -> None:
    (workspace.root / "corpus/notes.md").write_text("alpha beta alpha\n", encoding="utf-8")
    registry, _ = make_registry(workspace)
    ambiguous = call(
        registry, "edit_file", path="corpus/notes.md", old_string="alpha", new_string="gamma"
    )
    assert not ambiguous.ok
    assert "appears 2 times" in ambiguous.content
    replaced = call(
        registry,
        "edit_file",
        path="corpus/notes.md",
        old_string="alpha",
        new_string="gamma",
        replace_all=True,
    )
    assert replaced.ok, replaced.content
    assert (workspace.root / "corpus/notes.md").read_text(encoding="utf-8") == "gamma beta gamma\n"


def test_shell_requires_approval(workspace) -> None:
    registry, _ = make_registry(workspace)
    blocked = call(registry, "run_shell", argv=[sys.executable, "-c", "print(1)"])
    assert blocked.blocked
    assert "approval is required" in blocked.content


def test_shell_runs_only_when_approved(workspace) -> None:
    seen: list[ApprovalRequest] = []

    async def approve(request: ApprovalRequest) -> bool:
        seen.append(request)
        return True

    registry, _ = make_registry(workspace, approver=approve)
    result = call(registry, "run_shell", argv=[sys.executable, "-c", "print('allowed')"])
    assert result.ok, result.content
    assert "allowed" in result.data["stdout"]
    assert seen and seen[0].tool == "run_shell"
    assert seen[0].preview_kind == "command"


def test_shell_denied_by_operator_does_not_execute(workspace) -> None:
    async def refuse(request: ApprovalRequest) -> bool:
        return False

    registry, _ = make_registry(workspace, approver=refuse)
    result = call(registry, "run_shell", argv=[sys.executable, "-c", "print('nope')"])
    assert result.blocked
    assert "denied by the operator" in result.content


def test_scrubbed_env_removes_secrets_but_keeps_path(monkeypatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-test")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "tok")
    monkeypatch.setenv("PANDA_SESSION_FILE", "ledger")

    env = _scrubbed_env()

    assert "OPENCODE_API_KEY" not in env
    assert "MY_SERVICE_TOKEN" not in env
    assert "PANDA_SESSION_FILE" not in env
    assert any(name.upper() == "PATH" for name in env)


def test_shell_does_not_inherit_secrets(workspace, monkeypatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-test")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "tok")

    async def approve(request: ApprovalRequest) -> bool:
        return True

    registry, _ = make_registry(workspace, approver=approve)
    code = (
        "import os;"
        "print(os.environ.get('OPENCODE_API_KEY'), os.environ.get('MY_SERVICE_TOKEN'))"
    )
    result = call(registry, "run_shell", argv=[sys.executable, "-c", code])

    assert result.ok, result.content
    assert result.data["stdout"].strip() == "None None"


def test_write_file_verifies_the_written_content(workspace, monkeypatch) -> None:
    monkeypatch.setattr("panda_core.tools._read_exact", lambda path: "tampered")
    registry, _ = make_registry(workspace)

    result = call(
        registry, "write_file", path="corpus/claims/verify.md", content="body"
    )

    assert not result.ok
    assert "post-write verification failed" in result.content


def test_edit_file_verifies_the_written_content(workspace, monkeypatch) -> None:
    (workspace.root / "corpus" / "notes.md").write_text("alpha\n", encoding="utf-8")
    monkeypatch.setattr("panda_core.tools._read_exact", lambda path: "tampered")
    registry, _ = make_registry(workspace)

    result = call(
        registry,
        "edit_file",
        path="corpus/notes.md",
        old_string="alpha",
        new_string="beta",
    )

    assert not result.ok
    assert "post-write verification failed" in result.content


def test_biomedical_reads_from_corpus(workspace) -> None:
    corpus = workspace.root / "corpus"
    (corpus / "evidence").mkdir(parents=True, exist_ok=True)
    evidence = [
        {"evidence_id": "ev-1", "study_id": "gse160208", "license": "GEO"},
        {"evidence_id": "ev-2", "study_id": "caso-referencia", "license": "project"},
    ]
    (corpus / "evidence" / "evidence.jsonl").write_text(
        "\n".join(json.dumps(item) for item in evidence) + "\n", encoding="utf-8"
    )
    (corpus / "numbers.json").write_text(
        json.dumps({"numbers": [{"number_id": "n-1", "value": "0.42", "unit": "fraction"}]}),
        encoding="utf-8",
    )
    claims = corpus / "claims"
    claims.mkdir(parents=True, exist_ok=True)
    (claims / "claim-a.md").write_text(
        "---\nclaim_id: claim-a\nstudy_id: gse160208\nstatus: draft\n---\n\nBody.\n",
        encoding="utf-8",
    )
    registry, _ = make_registry(workspace)

    listed = call(registry, "evidence_list", study_id="gse160208")
    assert listed.ok, listed.content
    assert [item["evidence_id"] for item in listed.data["evidence"]] == ["ev-1"]

    shown = call(registry, "evidence_show", evidence_id="ev-2")
    assert shown.ok
    assert shown.data["evidence"]["study_id"] == "caso-referencia"
    assert not call(registry, "evidence_show", evidence_id="ev-9").ok

    numbers = call(registry, "number_list")
    assert numbers.ok
    assert numbers.data["numbers"][0]["numeric"] == 0.42

    claim = call(registry, "claim_show", claim_id="claim-a")
    assert claim.ok
    assert "Body." in claim.data["claim"]["body"]


def test_workspace_info_reports_provider_without_secret(workspace, monkeypatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-should-never-appear")
    registry, _ = make_registry(workspace)
    result = call(registry, "workspace_info")
    assert result.ok
    assert result.data["provider"]["api_key_present"] is True
    assert "sk-should-never-appear" not in result.content
    assert result.data["provider"]["base_url"] == "https://opencode.ai/inference/go"


def test_grep_skips_vcs_and_reports_lines(workspace) -> None:
    registry, _ = make_registry(workspace)
    result = call(registry, "grep", pattern="fixture corpus")
    assert result.ok
    assert any(match.startswith("README.md:1:") for match in result.data["matches"])


def test_grep_skips_read_denied_files(workspace) -> None:
    (workspace.root / ".env").write_text("TOKEN=supersecret-marker", encoding="utf-8")
    (workspace.root / "notes.txt").write_text("public marker", encoding="utf-8")
    registry, _ = make_registry(workspace)
    result = call(registry, "grep", pattern="marker")
    assert result.ok
    assert result.data["files_skipped"] >= 1
    joined = "\n".join(result.data["matches"])
    assert "notes.txt" in joined
    assert ".env" not in joined
    assert "supersecret-marker" not in result.content


def test_grep_never_scans_the_session_ledger(workspace) -> None:
    registry, session = make_registry(workspace)
    session.append("note", {"message": "ledger-marker-777"})
    result = call(registry, "grep", pattern="ledger-marker-777")
    assert result.ok
    assert result.data["matches"] == []


def test_write_and_edit_never_read_a_denied_file(workspace) -> None:
    secret = workspace.root / "keys" / "server.pem"
    secret.parent.mkdir()
    secret.write_text("-----BEGIN PRIVATE KEY-----\nhunter2\n", encoding="utf-8")
    seen: list[ApprovalRequest] = []

    async def approve(request: ApprovalRequest) -> bool:  # pragma: no cover
        seen.append(request)
        return True

    registry, _ = make_registry(workspace, approver=approve)
    write = call(registry, "write_file", path="keys/server.pem", content="x")
    edit = call(
        registry, "edit_file", path="keys/server.pem", old_string="hunter2", new_string="y"
    )
    assert write.blocked and edit.blocked
    assert seen == []
    assert secret.read_text(encoding="utf-8").endswith("hunter2\n")

# ---- evidence/claim/number write tools (P-14) ----

def test_evidence_add_round_trips_and_hashes_the_quote(workspace) -> None:
    registry, _ = make_registry(workspace)
    quote = "TP53 was mutated in 12 of 40 samples."
    added = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/paper",
        quote=quote,
        status="supported",
    )
    assert added.ok, added.content
    record = added.data["evidence"]
    assert record["sha256"] == _sha256_text(quote)
    assert record["hash_of"] == "quote"
    assert record["quote"] == quote
    assert added.data["quote_withheld"] is False
    listed = call(registry, "evidence_list")
    assert any(
        item["evidence_id"] == record["evidence_id"] for item in listed.data["evidence"]
    )


def test_evidence_add_hashes_the_source_file_and_checks_the_lines(workspace) -> None:
    source = workspace.root / "corpus" / "source.txt"
    source.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    registry, _ = make_registry(workspace)
    added = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/source",
        source_path="corpus/source.txt",
        lines="2-3",
    )
    assert added.ok, added.content
    record = added.data["evidence"]
    assert record["hash_of"] == "source_file"
    assert record["sha256"] == _sha256_file(source)
    assert record["quote"] == "beta\ngamma"
    mismatch = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/source",
        source_path="corpus/source.txt",
        lines="1-1",
        quote="gamma",
    )
    assert not mismatch.ok
    assert "not found in the cited lines" in mismatch.data["error"]


def test_evidence_add_withholds_the_quote_for_restrictive_license(workspace) -> None:
    registry, _ = make_registry(workspace)
    added = call(
        registry,
        "evidence_add",
        study_id="caso-referencia",
        source_url="https://example.org/restricted",
        quote="Licensed material",
    )
    assert added.ok, added.content
    assert added.data["quote_withheld"] is True
    assert added.data["evidence"]["quote"] == ""
    assert added.data["evidence"]["quote_withheld"] is True
    assert "withheld" in added.data["notice"]


def test_evidence_add_refuses_verified_status_and_duplicates(workspace) -> None:
    registry, _ = make_registry(workspace)
    refused = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/x",
        quote="q",
        status="verified",
    )
    assert not refused.ok
    assert "verified" in refused.data["error"]
    first = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/x",
        quote="q",
        evidence_id="ev_manual",
    )
    assert first.ok, first.content
    duplicate = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/y",
        quote="other",
        evidence_id="ev_manual",
    )
    assert not duplicate.ok
    assert "already exists" in duplicate.data["error"]


def test_evidence_add_refuses_source_outside_the_workspace(workspace) -> None:
    registry, _ = make_registry(workspace)
    result = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/x",
        source_path="../outside.txt",
    )
    assert not result.ok


def test_claim_add_links_existing_evidence(workspace) -> None:
    registry, _ = make_registry(workspace)
    evidence = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/x",
        quote="q",
    )
    evidence_id = evidence.data["evidence"]["evidence_id"]
    claim = call(
        registry,
        "claim_add",
        claim_id="claim-tp53",
        study_id="gse160208",
        text="TP53 is recurrently mutated.",
        evidence_ids=[evidence_id],
    )
    assert claim.ok, claim.content
    listed = call(registry, "claim_list")
    assert any(item["claim_id"] == "claim-tp53" for item in listed.data["claims"])
    shown = call(registry, "claim_show", claim_id="claim-tp53")
    assert shown.data["claim"]["status"] == "unverified"
    unknown = call(
        registry,
        "claim_add",
        claim_id="claim-unknown",
        study_id="gse160208",
        text="x",
        evidence_ids=["ev_missing"],
    )
    assert not unknown.ok
    assert "unknown evidence ids" in unknown.data["error"]


def test_number_add_requires_a_real_evidence_link(workspace) -> None:
    registry, _ = make_registry(workspace)
    orphan = call(
        registry,
        "number_add",
        number_id="n_orphan",
        value=12,
        evidence_id="ev_missing",
    )
    assert not orphan.ok
    evidence = call(
        registry,
        "evidence_add",
        study_id="gse160208",
        source_url="https://example.org/x",
        quote="q",
    )
    evidence_id = evidence.data["evidence"]["evidence_id"]
    added = call(
        registry,
        "number_add",
        number_id="n_12",
        value=12,
        unit="samples",
        evidence_id=evidence_id,
    )
    assert added.ok, added.content
    listed = call(registry, "number_list")
    assert any(item["number_id"] == "n_12" for item in listed.data["numbers"])
