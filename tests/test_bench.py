"""Offline bench: modeled prompt cache, deterministic metrics, versioned baseline."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from panda_cli.main import app
from panda_core.bench import (
    BASELINE_SCHEMA,
    BUILTIN_CASES,
    CaseMetrics,
    PromptCacheModel,
    baseline_payload,
    compare_baseline,
    load_baseline,
    run_bench,
    run_case,
)
from panda_core.init import initialize_workspace
from panda_core.workspace import Workspace

runner = CliRunner()


@pytest.fixture()
def bench_workspace(tmp_path: Path) -> Workspace:
    root = tmp_path / "bench-root"
    root.mkdir()
    initialize_workspace(root, allow_missing_validator=True)
    return Workspace.from_root(root)


def case(name: str):
    return next(item for item in BUILTIN_CASES if item.name == name)


def metrics(**overrides: int) -> CaseMetrics:
    values: dict[str, object] = {
        "case": "fake",
        "status": "completed",
        "steps": 1,
        "tool_calls": 0,
        "tool_failures": 0,
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "cache_read_tokens": 80,
        "cache_write_tokens": 20,
        "trim_events": 0,
        "ledger_events": 5,
        "duration_ms": 1,
    }
    values.update(overrides)
    return CaseMetrics(**values)


# ---- cache model ----


def test_cache_model_first_request_is_all_write() -> None:
    usage = PromptCacheModel().observe("abcd" * 10)
    assert usage.prompt_tokens == 10
    assert usage.cache_read_tokens == 0
    assert usage.cache_write_tokens == 10


def test_cache_model_reuses_the_common_prefix() -> None:
    model = PromptCacheModel()
    model.observe("a" * 40)
    usage = model.observe("a" * 40 + "b" * 8)
    assert usage.prompt_tokens == 12
    assert usage.cache_read_tokens == 10
    assert usage.cache_write_tokens == 2


def test_cache_model_shorter_request_is_all_read() -> None:
    model = PromptCacheModel()
    model.observe("a" * 40)
    usage = model.observe("a" * 20)
    assert usage.prompt_tokens == 5
    assert usage.cache_read_tokens == 5
    assert usage.cache_write_tokens == 0


# ---- case runs ----


def test_run_case_is_deterministic(bench_workspace: Workspace) -> None:
    first = run_case(bench_workspace, case("tool-loop")).gated()
    second = run_case(bench_workspace, case("tool-loop")).gated()
    assert first == second


def test_run_bench_is_deterministic_across_workspaces() -> None:
    first = [item.gated() for item in run_bench((case("single-turn"),))]
    second = [item.gated() for item in run_bench((case("single-turn"),))]
    assert first == second


def test_tool_loop_case_exercises_tools_and_cache(bench_workspace: Workspace) -> None:
    result = run_case(bench_workspace, case("tool-loop"))
    assert result.status == "completed"
    assert result.tool_calls == 2
    assert result.tool_failures == 0
    assert result.cache_read_tokens > 0
    assert result.cache_write_tokens > 0


def test_context_trim_case_completes_with_trims(bench_workspace: Workspace) -> None:
    trim_case = case("context-trim")
    result = run_case(bench_workspace, trim_case)
    assert result.status == "completed"
    assert result.steps == len(trim_case.steps)
    assert result.trim_events > 0


# ---- baseline ----


def test_baseline_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(baseline_payload([metrics()])), encoding="utf-8")
    loaded = load_baseline(path)
    assert loaded is not None
    assert loaded["schema"] == BASELINE_SCHEMA
    assert compare_baseline([metrics()], loaded) == []


def test_load_baseline_missing_file_is_none(tmp_path: Path) -> None:
    assert load_baseline(tmp_path / "absent.json") is None


def test_compare_flags_higher_is_worse_regression() -> None:
    baseline = baseline_payload([metrics()])
    regressions = compare_baseline([metrics(prompt_tokens=120)], baseline)
    assert [(item.metric, item.baseline, item.current) for item in regressions] == [
        ("prompt_tokens", 100, 120)
    ]


def test_compare_flags_cache_read_drop() -> None:
    baseline = baseline_payload([metrics()])
    regressions = compare_baseline([metrics(cache_read_tokens=60)], baseline)
    assert [item.metric for item in regressions] == ["cache_read_tokens"]


def test_compare_respects_tolerance() -> None:
    baseline = baseline_payload([metrics()])
    assert compare_baseline([metrics(prompt_tokens=105)], baseline, tolerance_pct=10) == []


def test_compare_accepts_improvements() -> None:
    baseline = baseline_payload([metrics()])
    assert compare_baseline([metrics(prompt_tokens=90, cache_read_tokens=90)], baseline) == []


# ---- CLI ----


def test_bench_cli_json_without_baseline(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["bench", "--json", "--case", "single-turn", "--baseline", str(tmp_path / "b.json")]
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["baseline_exists"] is False
    assert len(payload["cases"]) == 1


def test_bench_cli_update_then_gate(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    args = ["bench", "--json", "--case", "single-turn", "--baseline", str(baseline)]
    first = runner.invoke(app, [*args, "--update-baseline"])
    assert first.exit_code == 0
    assert baseline.is_file()
    second = runner.invoke(app, args)
    assert second.exit_code == 0
    assert json.loads(second.stdout)["regressions"] == []


def test_bench_cli_fails_on_regression(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    args = ["bench", "--json", "--case", "single-turn", "--baseline", str(baseline)]
    assert runner.invoke(app, [*args, "--update-baseline"]).exit_code == 0
    payload = json.loads(baseline.read_text(encoding="utf-8"))
    name = next(iter(payload["cases"]))
    payload["cases"][name]["prompt_tokens"] -= 10
    baseline.write_text(json.dumps(payload), encoding="utf-8")
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["ok"] is False


def test_repo_baseline_is_current() -> None:
    repo = Path(__file__).resolve().parents[1]
    baseline = load_baseline(repo / "bench" / "baseline.json")
    if baseline is None:
        pytest.skip("bench baseline not bootstrapped yet")
    assert compare_baseline(run_bench(), baseline) == []


def test_probe_print_baseline() -> None:
    raise AssertionError(json.dumps(baseline_payload(run_bench()), sort_keys=True))
