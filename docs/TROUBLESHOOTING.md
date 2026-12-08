# Troubleshooting

Every entry names the symptom, the cause, and the command that fixes it. Exit
codes are frozen in [`CONTRACT.md`](CONTRACT.md#5-exit-codes) and
[`FORMATS.md`](FORMATS.md#8-exit-codes).

## "validator not found" (exit 2)

**Cause:** the workspace has no `corpus/validation/validate.mjs` and you did not
ask Panda to scaffold one.

**Fix:** create the minimal corpus, or point at your own validator:

```bash
panda init --scaffold
# or
panda init --validator path/to/validate.mjs
```

Scaffold never overwrites an existing corpus file: it only creates what is
missing.

## "no Panda workspace found" (exit 2)

**Cause:** you ran the command outside an initialized corpus and did not pass a
root.

**Fix:**

```bash
panda setup --root <corpus-root>
# or, for a single command:
panda doctor --root <corpus-root>
```

`panda setup` works on an empty directory; `panda init` requires the root to
exist.

## Missing API key (warning, or exit 4 on `panda run`)

**Cause:** neither `OPENCODE_API_KEY` nor the credential store has a key.

**Fix:**

```bash
panda auth set          # stores the key without echoing it
panda auth status       # shows the source, never the key
```

PowerShell one-shot: `$env:OPENCODE_API_KEY = "sk-..."`. macOS/Linux:
`export OPENCODE_API_KEY=...`. `panda doctor` reports the key as a **warning**,
not a failure: the workspace is valid without one, but model calls are not.

## Node.js missing or too old (exit 3)

**Cause:** `panda validate` and `panda doctor` invoke the corpus validator with
Node.js and require 20+.

**Fix:** install Node.js 20+ and ensure it is on `PATH`, then rerun
`panda doctor`. The agent loop itself does not need Node.

## MCP server unavailable (exit 3)

**Cause:** `panda mcp serve` needs the optional SDK.

**Fix:** `pip install -e ".[mcp]"`. Every other command works without it.

## Cockpit does not render / terminal without fullscreen

**Cause:** the cockpit uses Textual; some terminals, CI consoles, and Windows
legacy hosts do not support full-screen mode.

**Fix:** use the line REPL or headless mode:

```bash
panda --plain
panda run "..." --json
```

## Provider errors (exit 4)

**Cause:** authentication, rate limit, transport, protocol, execution timeout, or
a session-integrity failure.

**Fix:** `panda doctor` first; then `panda models` to confirm the model id and
protocol; check the key source with `panda auth status`. A `400
MissingSessionID` means the Go headers were not sent — use this CLI, not a
generic client. A `402 Insufficient funds` usually means a Go key pointed at the
Console/Zen URL; the default base URL is `https://opencode.ai/inference/go`.

## Policy denied (exit 5)

**Cause:** a rule denied the action, or an `ask` rule had no interactive approver
(headless `panda run` treats `ask` as deny).

**Fix:** inspect the matching rules and either change the action or update the
policy deliberately:

```bash
panda policy explain write README.md
panda policy check write corpus/studies/x.md
```

`hard_deny` rules cannot be approved away.

## Bench regression (exit 1)

**Cause:** a gated metric moved past the tolerance, or the workspace changed the
tool catalogue.

**Fix:** read the regressions in `panda bench --json`. If the change is intended
(new tools, new ledger events), rebaseline with a real run and say why in the
commit:

```bash
panda bench --update-baseline
```

Never hand-edit `bench/baseline.json`.

## Session integrity failure (exit 4)

**Cause:** the JSONL chain or the tail anchor does not match — the log was
edited, reordered, truncated, or copied without its anchor.

**Fix:**

```bash
panda session verify latest
```

Keep the `.jsonl` and `.anchor.json` together. If the ledger is lost, start a new
session; do not rebuild a chain by hand.
