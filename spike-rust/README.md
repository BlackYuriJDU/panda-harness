# Rust spike (R2)

A separate crate that proves the Rust process can complete the same scripted
turn as the Python `tool-loop` bench case, with the same hash-chained session
ledger shape. It is **not** wired into the Python runtime and does not touch the
product code.

## What it does

- CLI (`clap`): `--root`, `--json`, `--base-url`, `--model`, `--verify`.
- Session JSONL + anchor, matching `docs/FORMATS.md` section 3:
  `schema`, `seq`, `ts`, `session_id`, `type`, `data`, `prev`, `hash`.
- Two mock tools: `workspace_info` and `session_note`.
- Providers: deterministic scripted (default, used by CI) and an
  OpenAI-compatible blocking HTTP client (`--base-url`, tested against a local
  mock server, never the real network in CI).
- Metrics: `boot_ms`, `wall_ms`, `rss_mb` (`/proc/self/status`), `steps`,
  `tool_calls`, `events`, `verify_ok`.

## Run it

```bash
cargo run --release -- --root /tmp/spike --json
cargo test --release
```

Expected scripted turn: `status=completed`, `steps=3`, `tool_calls=2`, and
`verify_ok=true` — the same conclusion as the Python `tool-loop` bench case.

## Limits (spike, not product)

- No streaming; the HTTP provider reads one non-streaming response.
- No policy engine, no approvals, no MCP, no trimming.
- The tool catalogue is two mocks, not the Python surface.
- Metrics are a first measurement: boot/RSS numbers from CI are an index, not a
  release gate (the plan explicitly rejected an absolute gate).

The next step (R3) is shadow mode per layer: same input, normalized diff against
the Python oracle, flip only on a zero diff.
