# Bench cases

The built-in cases are versioned in code (`panda_core.bench.BUILTIN_CASES`) and
gated by `bench/baseline.json`:

| Case | What it exercises |
|---|---|
| `single-turn` | One model step, no tools: the floor for prompt and cache numbers. |
| `tool-loop` | Two `session_note` calls plus a final answer: tool pairing and ledger growth. |
| `context-trim` | A large fixture read three times with a small context window: trimming and cache loss. |

`baseline.json` is generated only by a real run (`panda bench --update-baseline`)
and re-verified on four CI runners by `tests/test_bench.py`. A gated regression
exits `1`; `duration_ms` is reported but never compared.

When the tool catalogue or the ledger event set changes, the baseline moves on
purpose: check that only the expected metrics moved, rebaseline, and say why in
the commit. Never hand-edit the file.
