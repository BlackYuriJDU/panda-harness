# Panda Harness — v0.2 Contract

**Version:** `0.2.0a4` (unreleased)
**Status:** frozen for the v0.2 line once tagged
**Runtime:** Panda cockpit + REPL + headless run, over the OpenCode Go provider
**License:** MIT

This document is the contract for v0.2. Anything not listed here is out of scope.
Exit codes, tool names, JSON schema IDs, and on-disk file names are public
interface: changing them requires a contract revision and a CHANGELOG entry.

v0.1 shipped an OpenCode v2 launcher. v0.2 removes OpenCode from the runtime
path: Panda talks to the provider directly and owns the agent loop, the tools,
the approvals, and the ledger. The legacy OpenCode export still exists as an
opt-in for other clients (`panda init --opencode`), never as a dependency.

---

## 1. Purpose

Panda turns evidence discipline into a tool surface. A collaborator (human or
agent) working on an evidence-heavy corpus cannot, through Panda:

- write outside the approved scopes;
- publish a release from a corpus whose validator fails;
- run a command classified as destructive;
- leave a provenance record that cannot be verified.

The guarantee does not depend on a prompt. It depends on the tool that performs
the action.

## 2. Supported environment

| Component | Requirement |
|---|---|
| Python | 3.12 or newer |
| Node.js | 20 or newer, only for the corpus validator |
| OpenCode Go | `https://opencode.ai/inference/go` by default |
| API key | `OPENCODE_API_KEY` (a workspace file cannot change the variable name) |
| Git | optional, used for provenance metadata |
| OpenCode CLI | **not required and not used** |

Windows is supported. The MCP server is an optional extra
(`panda-harness[mcp]`) because the MCP SDK's `cryptography` dependency may lack a
wheel for every platform. The cockpit needs `textual`, which is a core
dependency; without a TTY, use `--plain`.

## 3. Workspace contract

A **workspace root** is the nearest ancestor directory that contains either:

1. `.panda/config.json`, or
2. `corpus/validation/validate.mjs`.

If neither exists, commands that require a workspace fail with exit code `2`.
`panda init` may create a workspace in a directory that already has the
canonical validator. `panda doctor` and `panda status` are read-only.

Expected layout:

```text
<root>/
├── .panda/
│   ├── config.json          # typed config, schema_version = 2
│   ├── policy.json          # fail-closed rule set
│   ├── instructions.md      # corpus rules injected into the system prompt
│   ├── backups/             # pre-rewrite copies (gitignored)
│   └── sessions/            # JSONL ledgers + anchors (gitignored)
├── corpus/
│   ├── validation/validate.mjs   # canonical validator
│   ├── studies/INDEX.md          # study registry
│   ├── evidence/evidence.jsonl   # optional evidence records
│   ├── claims/*.md               # optional claim frontmatter
│   └── numbers.json              # optional number records
└── opencode.json            # legacy, only if `init --opencode` was used
```

### 3.0 Validator contract

The validator prints one JSON report: `ok`, and a `checks` array of `{name, ok,
skipped, reason, errors, warnings}`. Panda does not re-implement the checks, but it
refuses a report that proves nothing: the nine unconditional checks (`schema`, `study`,
`track`, `evidence`, `numbers`, `claims`, `findings`, `license`, `secrets`) must be
present and must not be skipped, otherwise it is a protocol error (exit `4`) and
`{"ok": true, "checks": []}` is not a pass. `public-face` is conditional: it may be
skipped or absent, with a warning. The validator runs with the harness environment
minus credentials: names such as `*_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`, the
`OPENCODE_`/`OPENROUTER_` prefixes and known provider variables are removed, while
`PANDA_*` settings are kept.

### 3.1 Initialization

`panda init`:

- writes `.panda/config.json`, `.panda/policy.json`, `.panda/instructions.md`;
- creates `.panda/sessions/` (`.panda/backups/` appears when a file is backed up);
- adds a `.panda/.gitignore`;
- does **not** write `opencode.json` by default;
- with `--opencode`, also writes or merges `opencode.json` and wires the Panda
  MCP server (legacy export for OpenCode clients);
- backs up any file it replaces;
- never rewrites an existing `opencode.jsonc`; with `--opencode` that fails
  closed with exit code `2`;
- is idempotent: generated files that are already correct are left untouched;
- with `--dry-run`, writes nothing and reports planned changes.

Warnings are reported, not enforced: a missing `OPENCODE_API_KEY` and an
enabled legacy export both produce a warning line.

### 3.2 Configuration

`.panda/config.json` is validated with Pydantic (`extra="forbid"`). Defaults:

**Read-only commands run nothing.** `panda status` and the session metadata
never execute the configured `node`; the Node.js version is reported from the
user-scoped cache or as unknown. Node runs only for `panda doctor`,
`panda validate`, and the validator tools.

**Symbolic links.** The files the workspace names -- `.panda/config.json`,
`.panda/policy.json`, the instructions file, and the validator script -- must be
regular files reached through regular directories. A symbolic link anywhere
below the workspace root is refused with exit `2` (`config_error`); nothing is
read or executed through it. Instructions are redacted before they enter the
system prompt. On Windows the `lstat` walk applies but `O_NOFOLLOW` does not
exist; junction handling there is not verified.

**Workspace trust boundary.** `.panda/config.json` is meant to be committed, so a
corpus received from a third party controls it. When the file is loaded, only the
official provider is accepted: `provider.base_url` must be `https` on
`opencode.ai` (default port, no credentials in the URL) and `provider.api_key_env`
must be `OPENCODE_API_KEY`. `provider.endpoint_profile` must stay `opencode-go`,
and `provider.anthropic_base_url` / `provider.google_base_url`, when set, follow the
same rule as `base_url`. The `generic` profile (other gateways, plain http allowed)
is enabled from code only, for example `panda_core.profiles.ple_provider_settings()`.
Anything else is a configuration error (exit `2`) and
no request is made, so a corpus cannot choose where the provider key is sent. The
`ProviderSettings` model itself is unchanged; the restriction applies to workspace
files only.

| Key | Default |
|---|---|
| `schema_version` | `2` (v1 files still load and are rewritten as v2) |
| `model` | `opencode-go/deepseek-v4.1-flash` |
| `provider.name` | `opencode-go` |
| `provider.base_url` | `https://opencode.ai/inference/go` |
| `provider.api_key_env` | `OPENCODE_API_KEY` |
| `provider.timeout_seconds` | `120` |
| `provider.context_window` | `131072` |
| `provider.max_output_tokens` | `8192` |
| `provider.temperature` | `0.2` (never sent to `claude*` models) |
| `provider.max_retries` | `2` (0–5) |
| `provider.retry_base_seconds` | `0.5` |
| `provider.max_retry_delay_seconds` | `15` (0–300) |
| `provider.endpoint_profile` | `opencode-go` (`generic` for any multi-protocol gateway) |
| `provider.anthropic_base_url` | `null` (generic only; falls back to `base_url`) |
| `provider.google_base_url` | `null` (generic only; falls back to `base_url`) |
| `provider.protocol` | `auto` (or `openai-chat`, `anthropic`, `responses`, `google`) |
| `provider.effort` | `null` (or `low`, `medium`, `high`, `xhigh`, `max`) |
| `provider.prompt_cache` | `false` |
| `provider.retry_partial` | `false` |
| `validator` | `corpus/validation/validate.mjs` |
| `node` | `node` (a plain command name resolved through `PATH`; paths, drive letters, spaces and options are refused) |
| `node_min_major` | `20` |
| `timeouts.validate_seconds` | `180` |
| `timeouts.run_seconds` | `null` (no limit) |
| `logging.redact` | `true` |
| `logging.log_tasks` | `true` |
| `context.offload` | `false` (large tool results go to `.panda/tool-results/`) |
| `context.offload_threshold_chars` | `8000` |
| `context.offload_preview_chars` | `1200` |
| `context.offload_max_files` | `200` (oldest files are pruned) |
| `context.masking` | `false` (old tool results are replaced by a placeholder) |
| `context.masking_block_steps` | `4` (masking only moves at block boundaries) |
| `context.masking_keep_results` | `3` (most recent tool results stay intact) |
| `auto_validate` | `true` (validate the corpus after every successful write) |
| `mcp.servers` | `{}` (external stdio MCP servers; see below) |

`validator` and `instructions` must be relative paths that stay inside the
workspace. `model` must use the `provider/model` form and its provider must
match `provider.name`. The API key itself is never stored in the workspace; only
the environment variable name is.

Every provider field added after `0.2.0a4` defaults to the earlier behavior, so
an existing config loads and runs unchanged. With `endpoint_profile: generic`
the routes are `{base_url}/chat/completions`, `{base_url}/responses`,
`{base_url}/models`, `{anthropic_base_url}/v1/messages`, and
`{google_base_url}/v1beta/models/<id>:streamGenerateContent?alt=sse`; no
`x-opencode-session` header is sent, and `gpt-*` ids use OpenAI chat because a
generic gateway has no Responses route for them. `effort` is sent as
`reasoning_effort` (chat), `reasoning.effort` (Responses), or
`output_config.effort` (Anthropic), never to Google. `prompt_cache` marks the
system prompt and the newest block with `cache_control` for `claude*` models
only. `retry_partial` buffers each attempt and retries a retryable failure even
after output started, discarding the partial turn; a stream that ends without a
finish reason counts as such a failure. A `400` is never retried. With both
`retry_partial` and `stream(deadline=...)`, transient failures are retried until
the deadline rather than `max_retries` times.

Only the `generic` profile accepts a plain-`http` base URL outside loopback
(a local egress proxy); every other profile requires https outside loopback.

Library options (no CLI flag): `Agent(hooks=AgentHooks(...))` adds loop hooks
whose text is appended as a new user message; `Agent(freeze_tools=True)` keeps
the first tool list for the session; `Agent.effort` or `stream(effort=...)`
overrides `provider.effort` per request; `ToolContext(vision=True)` registers the
`view_image` tool. All are off by default. `Agent(None, ..., system_prompt=...,
model=..., context_window=...)` runs without a workspace, and
`panda_core.ledger.MemoryLedger` replaces the persisted session ledger when
nothing may be written to disk.

`panda_core.profiles.ple_provider_settings()` builds generic settings from the
PLE evaluator's environment (`MODEL_BASE_URL`, `MODEL_NAME`, `MODEL_API_KEY`,
optional `ANTHROPIC_BASE_URL` and `GOOGLE_GEMINI_BASE_URL`). It is a library
entry point; no CLI flag selects it.

`mcp.servers.<name>` takes `command` (argv list), optional `env`, `timeout_seconds`
(default 30) and `read_only` (advisory only). Each server's tools are registered as
`mcp__<name>__<tool>` and every call is authorized as action `tool`, which defaults
to `ask`: a `read_only` flag never grants access. Server processes inherit a
credential-scrubbed environment, never the harness or provider secrets.

### 3.3 Context assembly

Trim, offload and masking run in one place (`panda_core.context.ContextAssembler`),
in a fixed order, so they cannot invalidate each other's cache prefix silently.
Every step records `context.before` and `context.after` in the ledger (messages,
chars, tokens), plus `context.trim`, `context.offload` and
`context.offload_skipped` when they apply.

Offload is fail-closed: a tool result is written to `.panda/tool-results/` only
after a successful redaction and only when the active policy allows the agent to
read that path back; otherwise the result stays inline and the ledger says why.
The written file is `0600` where the OS supports it, the directory is gitignored,
and retention prunes the oldest files beyond `context.offload_max_files`.

Masking replaces all but the last `masking_keep_results` tool results with a
placeholder, and only at `masking_block_steps` boundaries: inside a block the
prompt prefix stays byte-identical for the provider cache. It defaults to off and
should only be enabled after the bench shows a lower cost per task without
lowering completion.

## 4. Commands

| Command | Behavior |
|---|---|
| `panda` / `panda chat` | Open the cockpit; `--plain` opens the line REPL. |
| `panda status` | Read-only workspace, provider, model, and last-session summary. |
| `panda init` | Initialize or update a workspace (legacy OpenCode export is opt-in). |
| `panda setup` | First-run wizard: scaffold and init, resolve the API key without echoing it, then run `doctor`; `--no-input` never prompts. |
| `panda doctor` | Read-only diagnostics. `--validate` also runs the validator. |
| `panda validate` | Run the canonical validator. |
| `panda models` | List the provider catalogue with protocol, callable state, and key state. |
| `panda run "<task>"` | Run one task headless through the agent loop. |
| `panda bench` | Run the offline benchmark cases and compare them with `bench/baseline.json` (see §4.3). |
| `panda session start` | Create a hash-chained session ledger. |
| `panda session list` | List sessions, newest first. |
| `panda session show <id>` | Show events and verification state. |
| `panda session verify [id]` | Verify one session or all sessions. |
| `panda session close <id>` | Append a terminal `session.end` event. |
| `panda session recover <id> [--set-aside]` | Adopt one unanchored event after a crash and record `session.recovered`; `--set-aside` moves an event that may not be adopted out of the log instead. |
| `panda policy check <action> <resource>` | Evaluate one action. |
| `panda policy explain <action> <resource>` | Show the matching rules, and the built-in rules an untrusted workspace policy is checked against (`baseline_rules`). |
| `panda policy show` | Print the effective policy. |
| `panda policy trust [--show] [--yes] [--sha256 <digest>] [--revoke]` | List what trusting a workspace policy would loosen (its `allow` and `ask` rules beyond the built-in ones, built-in rules moved out of order, and built-in `deny`/`ask` rules it leaves out); trust exactly the revision shown (typed confirmation, or `--yes --sha256 <policy_sha256 from --show>` for scripts, which refuses any other revision) or withdraw trust. |
| `panda auth set` | Store a provider key outside the workspace (prompted by default; an exported variable still wins). |
| `panda auth status` | Show where the key would come from. Never prints it. |
| `panda auth clear` | Remove the stored key. |
| `panda study list` | List the study registry. |
| `panda study show <id>` | Show one study card. |
| `panda mcp serve` | Run the optional MCP server (stdio or loopback HTTP). |
| `panda mcp tools` | Print the MCP tool/resource contract. |
| `panda version`, `panda brand` | Version and brand output. |

All commands accept `--root/-r` where meaningful. `--json` emits machine-readable
output on stdout for successful results. Diagnostics and errors are written to
stderr; a consumer must use the exit code, not string matching.

### 4.1 `panda run` and `panda chat`

```text
panda run "<task>" [--model M] [--max-steps N] [--max-tokens N] [--max-cost USD]
                   [--timeout S] [--session ID]
                   [--auto] [--private] [--dry-run] [--json] [--quiet]
panda chat [--model M] [--max-steps N] [--session ID] [--auto] [--private]
           [--plain]
```

- Both require an initialized workspace (exit `2` otherwise) and an API key for
  the model call (exit `4` with a hint naming the environment variable).
- A **turn** is one user message plus up to `--max-steps` model steps
  (default `24`) with tool calls in between.
- `--max-tokens` and `--max-cost` stop the run with status `budget_exceeded` once
  the accumulated usage passes the limit. The check runs after each step, so the
  last call can overshoot by one step; cost only applies when the provider prices
  the call (unknown pricing is never guessed).
- `--auto` is an **allowlist of effects**, read from the resolved decision and never
  from a rule id. It approves `write`/`edit` asks, `validate`, and shell commands whose
  effect class is `exec_local` (`pytest`, `ruff`, `mypy`, `python -m pytest|ruff|mypy|
  compileall|unittest`). Every other class needs a person: `publish` (`git push` in any
  spelling or wrapper, `git send-email`, `git remote set-url --push`, `twine upload`,
  `npm|pnpm|yarn|cargo|uv|poetry|flit|hatch publish`, `gem push`, `docker|podman push`,
  any `gh` command except view/list/status/diff/checks), `network` (`curl`, `wget`,
  `ssh`, `scp`, `rsync`, ...), `destructive` (already `hard_deny`) and `exec_unknown`
  (anything Panda does not classify, `python -c`, `make`, `sh -c` strings that contain a
  push). Without a human at a prompt, `ask` is denied.
- Each `approval.request` carries `effect_class`; each `approval.decision` carries
  `decided_by` (`human`, `auto` or `policy`) and `effect_class`; `session.start` and
  `run.start` record `approval_mode`. A command typed by the operator (`!cmd`) is
  recorded as `tool.call`/`tool.result` with `origin: operator`, and stops if the ledger
  cannot record it. `session.end` records the last turn's status (`cancelled`, `error`,
  `incomplete`), and a failed `session.end` is reported, not swallowed.
- MCP `policy_check(approved=...)` is deprecated and ignored: an MCP client is not an
  approver. The answer carries `approved: false` and a `deprecated` note.
- **What is shown is what runs.** Text from the model, tools and the workspace is
  printed literally in the REPL and in `panda run`: Rich markup is not interpreted,
  terminal control sequences (OSC 52 clipboard, window title, `ESC[2J`, carriage
  returns, C1 controls) are removed, and invisible bidirectional or zero-width
  characters are shown as `<U+XXXX>`.
- `--dry-run` records `run.plan`, prints model/provider/tools/session, closes the
  session as `planned`, and never calls the provider.
- `--private` keeps the task text and the assistant's prose out of the ledger: only their
  SHA-256 and length are stored. Tool arguments (`tool.call`) and tool results are still
  recorded because they are the provenance, and they can quote the task; `session.start`
  still records the working directory and the git state.
- `--json` suppresses streaming and prints one result object
  (`status`, `text`, `steps`, `tool_calls`, `usage`, `context_tokens`,
  `context_window`, `context_ratio`, `session_id`). `status` is `completed`,
  `max_steps`, `cancelled`, or `deadline` (library callers that set
  `Agent(deadline_seconds=...)`; the step cut by the clock is discarded).
- A timeout maps to exit code `4`.
- **The ledger is on the critical path.** If an event cannot be recorded (disk full,
  anchor mismatch, closed session), the turn stops before the next model step or
  tool runs, with a session-integrity error (exit `4`). The turn ends with status
  `ledger_failed` when the ledger still accepts that final event. There is no
  degraded mode.
- **A cut-off answer is not `completed`.** Only `stop`, `tool_calls`,
  `function_call` and `end_turn` (after each protocol's own mapping) end a step
  normally. Any other stop reason (`length`, `content_filter`, a context-window
  overflow, one Panda does not know) makes the turn `incomplete`, and `turn.end`
  carries `finish_reason`. Tool calls from such a step are dropped, not executed,
  because their arguments may be truncated. `data: [DONE]` ends only an OpenAI chat
  stream; on the Anthropic, Responses and Google protocols a stream without its own
  terminal event is an error.
- **A turn that runs out of steps still answers.** Before its last step the model
  is told it is the last one that can run tools; when the steps are used up, the
  harness asks once more for a summary (a `harness.note`) and runs none of the tool
  calls in that reply. The status stays `max_steps`. A run stopped by `--max-tokens`
  or `--max-cost` (see above) has status `budget_exceeded` and exits with `7`.
- **Nothing rewrites the conversation during a turn.** `/clear`, `Ctrl+L`, `/model`,
  `/study ...` and `!command` are refused with a notice while a turn is running in the
  cockpit, and the agent raises a usage error (exit `2`) if its model, active study or
  history is changed mid-turn.
- **Context trimming never drops the task.** When the conversation exceeds the
  context budget, the system prompt, the first user message (the goal), the current
  turn's user message and the summary marker are always kept. The last six messages
  are dropped only when the budget cannot hold them. Removed messages are replaced by
  one marker message right after the goal (`[contexto resumido: N mensagens]`, with
  the tools used), and a `context.trim` event records how many messages were removed
  and the SHA-256 of each. Tool results always leave with their assistant message.
- An unexpected exception in a tool becomes a failed tool result; any other
  unexpected exception, and any typed error such as a provider failure, still writes a
  `turn.end` with status `error`. Tool calls
  left without a result by a cancellation or an error are answered with a failed
  result, so the conversation stays valid.

### 4.2 `panda models`

The catalogue has two sources: the live provider (`GET {base_url}/v1/models`,
38 models on Go at capture time) and a captured snapshot shipped with Panda.
`--refresh` refuses the snapshot and exits non-zero when the live call fails.

Each row reports:

- `protocol` — `openai-chat`, `anthropic`, `responses`, or `google`;
- `callable` — the protocol Panda implements (all four in this release);
- `ready` — callable **and** the API key env is present in this process.

The human table shows `callable` in green only when the key is present; otherwise
it shows `callable, needs key` in amber. A supported protocol is a statement
about the adapter, not a promise that a call will succeed.

### 4.3 `panda bench`

`panda bench [--json] [--baseline PATH] [--update-baseline] [--tolerance PCT] [--case NAME]`
measures the harness itself, offline: a scripted provider drives the real agent
loop and a modeled prompt cache (longest common prefix, four characters per
token) turns the messages actually sent into usage numbers. It needs no API
key, no network and no corpus: every case runs in a throwaway canonical
workspace.

The built-in cases are `single-turn`, `tool-loop` and `context-trim`. Gated
metrics: steps, tool calls and failures, prompt and completion tokens, cache
read/write tokens, trim events and ledger events. `duration_ms` is reported but
never compared, and `cache_read_tokens` is the only metric where a bigger
number is better.

Without `--update-baseline`, the run compares against `bench/baseline.json`
(`--baseline` overrides the path) with `--tolerance` percent per metric and
exits `1` on a regression. `--update-baseline` rewrites the file from this run;
the baseline is generated by a real run, never by hand.

## 5. Exit codes

| Code | Meaning |
|---|---|
| `0` | Success. |
| `1` | Validation failed, or `doctor` has a failed required check. |
| `2` | Usage or configuration error (bad flags, missing workspace, unsupported JSONC, unsupported model protocol, invalid config). |
| `3` | Required dependency missing (Node.js, MCP SDK). |
| `4` | Provider error (auth, rate limit, transport, protocol), execution timeout, or session-integrity failure. |
| `5` | Policy denied, including `ask` outside an interactive approval. For `panda run`: the turn completed but at least one action was blocked or denied. |
| `6` | Unexpected internal error. |
| `7` | `panda run` stopped at a limit before completing: `max_steps`, a budget, or an incomplete provider stream. |
| `130` | Interrupted with Ctrl-C. |

`panda run --json` always prints exactly one JSON object on stdout, also on failure:
`{"ok": false, "exit_code": N, "session_id": ..., "error": {"code", "message", "hint"}}`.
On success it carries `ok`, `exit_code`, `status`, `steps`, `tool_calls`, `blocked_calls`
and `usage`; `ok` is true only for exit code `0`. `--dry-run --json` prints the same
fields with `status: "planned"` and zero counts, plus `dry_run: true`, `model`,
`provider`, `base_url`, `tools` and the limits; the model is not called.

`panda status --json` returns `0` even when the directory is not a workspace; the
payload carries `ok: false` and a stable `code`.

## 6. Provider and model routing

**A stream must end properly.** Each protocol has a terminal event: `[DONE]` or a
`finish_reason` (OpenAI chat), `message_stop` or a `stop_reason` (Anthropic),
`response.completed` or `response.incomplete` (Responses), a candidate `finishReason`
(Google). A stream that ends without one is a protocol error (exit `4`), never a
complete answer. Server-sent events are read per event: the `data:` lines of one
event are joined with a newline, and comments and other fields are ignored. Tool-call
ids that the provider does not supply are generated as `call_<stream>_<index>` and do
not repeat across steps.

**History is repaired before it is sent.** Anthropic gets a `tool_result` marked
`is_error` for every `tool_use` that has none, Responses gets a `function_call_output`
for every `function_call` (and loses outputs without a call), and a Gemini history never
starts with a `model` turn (function responses whose call went with it are dropped).
The synthetic text is `[no result was recorded for this tool call]`. Gemini
`thoughtSignature` data stays on the Google path only.

The provider is OpenCode Go, with four implemented adapters under one key:

- OpenAI-compatible chat: `POST {base_url}/openai/v1/chat/completions`;
- Anthropic Messages: `POST {base_url}/anthropic/v1/messages`, with
  `anthropic-version: 2023-06-01`, `system` from the system messages, and
  OpenAI tool calls converted to `tool_use`/`tool_result` blocks;
- OpenAI Responses: `POST {base_url}/openai/v1/responses`, with system text as
  `instructions`, tool calls as `function_call`, and results as
  `function_call_output` items;
- Google generateContent:
  `POST {base_url}/google/v1beta/models/<id>:streamGenerateContent?alt=sse`,
  with `systemInstruction`, `functionDeclarations`, and `functionResponse`
  parts. Gemini's `thoughtSignature` is preserved on the assistant tool call as
  `provider_meta.google.thought_signature` and echoed on the next turn; it is
  stripped before any other protocol sees the history.

Every request carries `User-Agent: panda-harness/<version>` and a stable
`x-opencode-session` id (the Panda session id when one exists). Go answers
`400 MissingSessionID` without that pair. All adapters stream SSE and normalize
into the same events and usage fields (`input_tokens`/`output_tokens`/cache
counters, cost from `usage.opencode.list_cost` when reported).

The model id decides the wire protocol:

| Prefix | Protocol | Supported |
|---|---|---|
| `claude-*` | `anthropic` | yes |
| `gpt-*`, `o1*`, `o3*`, `grok-*`, `muse-*` | `responses` | yes |
| `gemini-*` | `google` | yes |
| everything not listed above | `openai-chat` | yes |

`opencode-go/<id>` is the canonical form; the legacy `opencode/<id>` prefix is
accepted as an alias when the base URL is Go and is rewritten to `opencode-go/`.
Selecting a model whose protocol this build does not implement is a
configuration error (exit `2`) and the message names the protocol. Panda never
calls a model with the wrong adapter and never silently falls back to another
model.

The error surface is stable: auth failures say the key env name, rate limits say
the retry hint, and no message contains the key or request headers.

## 7. Tools

The agent loop can call these tools; the same registry backs the cockpit, the
REPL, headless `run`, and the MCP export.

| Group | Tools |
|---|---|
| Workspace | `workspace_info`, `read_file`, `list_files`, `grep` |
| Validation | `validate`, `policy_check` |
| Studies | `study_list`, `study_show` |
| Evidence | `evidence_list`, `evidence_show`, `evidence_add` |
| Claims | `claim_list`, `claim_show`, `claim_add` |
| Numbers | `number_list`, `number_show`, `number_add` |
| Writes | `write_file`, `edit_file` (create/replace, exact-string edit) |
| Process | `run_shell` (argv array, no shell, bounded timeout, `cwd` inside root) |
| Provenance | `session_note` |

No single tool result sent to the model exceeds the result budget: 20% of the
context window at about 4 characters per token, between 8 000 and 200 000
characters. `read_file` stops early at that budget and names the `start_line` to
continue from; any other result above it is cut with `result_truncated: true`.

Every path is resolved inside the workspace before use. Reads outside the
workspace, secret paths, and traversal are refused by policy or by path
resolution, not by prompt text. `write_file`, `edit_file`, `run_shell`,
`evidence_add`, `claim_add`, and `number_add` are the non-read-only tools and
require a policy `allow` (or an approved `ask`).

The write tools keep provenance honest by construction: `evidence_add` computes
the `sha256` itself (from `source_path` when given, otherwise from the quote),
copies the license from the study registry, withholds the quote when that
license is restrictive or unknown, and refuses `status: verified`; `claim_add`
only accepts evidence/number ids that already exist; `number_add` only accepts
an evidence id that already exists.

**`grep` runs in a child process.** The regular expression is chosen by the model and
can take exponential time while holding the interpreter lock, so the search runs in a
separate process that is killed after 10 seconds; the tool then returns an error that
suggests `fixed_strings`. Files are filtered by the `read` policy in the parent first.

**Edits are byte-exact.** `edit_file` reads and writes bytes: the file's line ending
(LF, CRLF or CR) is kept, a BOM and non-ASCII text are kept, and a file that is not
valid UTF-8 or has mixed line endings is refused and left untouched, never rewritten
with replacement characters. `write_file` writes exactly the content it is given.

**Content hashes.** `write_file` and `edit_file` return `sha256_before` (null for a new
file) and `sha256_after`, and the agent copies `path`, `sha256_before` and
`sha256_after` into the `tool.result` event. `turn.end` carries `tree_sha256`,
`tree_files` (and `tree_truncated`): the SHA-256 over the sorted
`(path, file SHA-256)` of the regular files under `corpus/`. It is stable across
copies of the same corpus and ignores the ledger and anything outside `corpus/`.
The walk covers at most 20,000 files of up to 64 MiB each, in sorted directory
order, and skips a file that vanishes after the walk listed it; when any of these
leaves a file out, `tree_truncated` is true (a file removed before the walk reads its
directory is simply not part of the corpus) and the digest cannot show that the whole corpus
is unchanged. If the hash cannot be computed at all, `turn.end` carries
`tree_error` instead and the turn's outcome is still recorded.

**Process limits.** A command runs in its own process group with stdin closed. The
timeout, a cancellation of the tool call (Ctrl+C, `--timeout`) and output beyond the
per-stream cap (4 MB) each stop the whole group, so a child started by the command
cannot outlive the call; children left behind by a command that exited are stopped
too. A command stopped for exceeding the cap returns `output_truncated: true`. On
Windows the process tree is stopped with `taskkill /T`; Job Objects are not used and
that path is not verified on a Windows host.

## 8. Policy and approvals

Policy is a JSON rule set (`schema_version: 1`) with ordered rules. The **last
matching rule wins**. If no rule matches, `default` applies (`ask` by default).

Effects:

- `allow` — permitted.
- `ask` — requires approval; non-interactive callers treat it as denied.
- `deny` — blocked.
- `hard_deny` — blocked even with `--approve`.

A rule whose `effect` is not one of these four is a configuration error (exit `2`);
it is never downgraded to `ask`.

Hard denies include secret paths (`.env`, `*.pem`, `*.key`, `.ssh/`, and credential
files such as `.git/config`, `.netrc`, `.npmrc`, `.pypirc`, `.git-credentials`,
`credentials.json`, `.aws/credentials`, `.docker/config.json`, `*.p12`, `*.pfx`,
`*.kdbx`, `*.keystore` and `secrets.*`, at the root and nested),
force-push, history rewrites, recursive deletion, and release publishing.

**The approval prompt shows what will run, or the action is not approved.** In the
cockpit the preview is scrollable, shows how many lines are still hidden below, and
`y`/Allow does nothing until the whole preview has been seen. A preview the tool
shortened (`[truncated N chars]`) is flagged as such. Approving is armed 0.4 s after
the prompt opens, so a `y` typed ahead is ignored, and a `high` or `critical` risk
needs `y` twice (any other key cancels the first). `n`, `Esc` and Deny are immediate.
Text in the prompt is sanitized and never interpreted as markup.

An `ask` becomes an approval request with a single decision:
**allow once** in the cockpit modal or the REPL prompt. There is no "remember"
and no global allow. In `panda run` without `--auto`, an `ask` is denied and the
tool returns a blocked result, not an exception loop. Every request and decision
is written to the ledger as `approval.request` / `approval.decision`.

**Shell commands are classified by argv tokens, not by text.** After the rules,
the engine reads the command's tokens and can only escalate the result
(`allow` < `ask` < `deny` < `hard_deny`). Options are normalised first (`git -C`,
`-c`, `--git-dir`, `--no-pager`, `env`/`sudo` wrappers, `./git`, `GIT.EXE`,
abbreviated long options). `hard_deny`: `git push` with `--force`/`-f`/`--mirror`/
`--delete`/`+refspec`/`:refspec`, `git reset --hard`, `git clean -f`,
`git branch -D/-d/--delete`, `rm` with a recursive flag in any form, `find -delete`.
`deny`: `--output`, `--no-index`, `--ext-diff`. `allow`: `git status/diff/log/show`
and `git branch --list` with a closed set of flags and no `rev:path`, absolute or
`..` token. A path given to a read-only git command must pass the `read` rules, so
`git diff -- .env` is refused. Anything else on `git` needs an approval, and a plain
`git push origin fix-foo` is `ask`, no longer `hard_deny`. `node
corpus/validation/validate.mjs` is no longer pre-approved: use the `validate` tool.

**What reaches the terminal, and what an approval shows.** CLI output goes through a sink
that keeps only colour sequences, with markup off; the cockpit renders untrusted text only
through `SafeText`, and model links are shown, never clickable; `--json` escapes invisible
and C1 characters. An `approval.request` carries `argv`, `cwd`, `effect_class`,
`rule_source` (`built-in`, `workspace`, `classifier`), `payload_sha256` and
`preview_complete`. The card shows all of them, labels a workspace rule's reason as
workspace text, and refuses to approve a preview that is not complete.

**What reaches the provider.** Every tool result is redacted (`panda_core.redact`) before
it joins the conversation, as it is before the ledger. The system prompt names only the
workspace folder. Workspace instructions are corpus data: `config.instructions` must name a
`.md` file in `.panda/` or `corpus/` that the `read` rules allow, and the text sits in a
`<workspace_instructions untrusted="true">` block that never overrides the harness rules.
Child processes (`run_shell`, the validator, grep) inherit an allowlist of environment
variables; the user adds names with `PANDA_CHILD_ENV`, and credential-looking names are
never passed. A file the `read` rules deny never appears in an approval preview, and
`write_file`/`edit_file` refuse to write the `[redacted]` marker over a file that holds a
secret.

**Allowed git runs isolated (`panda_core.gitsafe`).** A git command that runs
without an approval is rebuilt before it runs, because the repository's own config
and attributes name programs that even `git status` executes (fsmonitor, clean
filters, textconv, external diff, hooks, pager, gpg). Panda passes explicit
`--git-dir`/`--work-tree` for the repository found between `cwd` and the workspace
root (never above it), `--attr-source=<empty tree>`, `--no-optional-locks`,
`--no-pager`, `-c` overrides for every program-naming key (and for each filter
named in `.git/info/attributes`), `--no-ext-diff --no-textconv` for
`diff`/`show`/`log`, system and global config off, and no inherited `GIT_*`
variable. `git diff`, `git show` and `git log -p` get exclude pathspecs for every
path the `read` rules deny, so a committed `.env` is not printed. The tool result
keeps the requested `argv` and adds `effective_argv`. When Panda cannot isolate the
command (a wrapper such as `env git`, `git -C`, a `.git` file or symlink, an
unreadable `.git/info/attributes`, git older than 2.42) the command needs an
approval. Writing to any `.git` directory (`.git/*`, `*/.git/*`, Windows spellings)
is a floor `hard_deny`. Opening a workspace runs no git at all: branch and commit
are read from `.git/HEAD`, and the worktree state is reported as unknown.

**Enforced and planned actions.** Only `read`, `write`, `edit`, `shell`, `validate` and
`tool` are consulted by tools (`tool` by the MCP client broker, before it calls a
server tool named `mcp__<server>__<tool>`). The default policy still declares rules for
`delete`, `network`, `webfetch`, `websearch`, `release`, `question`, `external_read` and
`external_write`; they are **planned**: `panda policy check` answers them with
`enforced: false`, but nothing enforces them yet, so for example the `release-publish` hard
deny protects no tool today (publishing commands are decided as shell commands). The
`policy_check` tool offers only the enforced actions and names the tools that apply each
one. The `git` and `spend` families were removed in 0.2.0a6; their old allow rules in a
workspace file are recognised as legacy and never ask for trust.
The sets are `ENFORCED_ACTIONS` and `PLANNED_ACTIONS` in `panda_core.policy`, and a test
fails if a declared action is in neither or if a planned action starts being consulted.

**Built-in floor.** `.panda/policy.json` is workspace data and may be hostile, so
the engine always adds a floor of `hard_deny` rules after loading it: every
`hard_deny` of the built-in policy (secret and credential reads, force-push and
history rewrites, destructive shell, release publishing) plus writes and edits
under `.panda/` and `corpus/validation/` (also nested, `*/.panda/*` and
`*/corpus/validation/*`), the validator's module closure (`node_modules/`,
`corpus/node_modules/`, `package.json`, `.npmrc`), the configured validator file and
its directory, and any `.git` directory. `default: "allow"` is refused with exit `2`.

**A workspace policy only tightens, unless the user trusts it.** Every surface builds
its engine through `panda_core.policy.engine_for`. When `.panda/policy.json` is not
trusted, each decision is the stricter of the workspace policy and the built-in
policy (higher risk on a tie), so an `allow` in the file is a no-op and a workspace
`risk`/`reason` cannot lower what the built-in policy says. Trust is user state
(`PANDA_TRUST_FILE`, default next to the user workspace) bound to the file's SHA-256;
editing the file withdraws it. `panda policy trust --show` lists what trust would loosen (`allow` and `ask` rules beyond the built-in ones, built-in rules out of their order, and dropped built-in `deny`/`ask` rules) with the file's `policy_sha256`; a grant is refused (`policy_changed`) if the file is no longer the revision shown, grants and revocations are serialized on the user's trust store, and every engine checks trust against the digest of the text it parsed (an engine checks when it is built, so a chat that is already open keeps the trust it started with until it is restarted; new chats, `panda run` and MCP tool calls see a revocation at once); trusting needs a typed confirmation (`trust`, or `trust <folder>` when a rule allows a whole action) or `--yes`, and `--auto` never grants it. The cockpit, the REPL and `panda run` say how many allow rules are ignored, and `session.start` records `workspace_policy` (`source`, `trusted`, `ignored_allow_rules`). Allow rules that `panda init` wrote up to 0.2.0a5 need no trust. A trusted file's rules apply, but never above the
floor or the shell classifier. Rule files are validated strictly: `actions` and
`resources` must be non-empty lists of strings, `risk` one of `low`, `medium`,
`high`, `critical`, and unknown fields are refused (exit `2`).

**Shell rules match tokens, and only the classifier grants `allow`.** The built-in
policy no longer has `allow` globs for shell. A shell `allow` rule (from a trusted
workspace) matches argv tokens with a plain program name, never joined text, so a
directory called `git status` cannot turn `git status/../../usr/bin/touch` into
`git status`. The classifier grants `allow` to plain `git` read-only forms when only
the catch-all asked; `panda validate` through the shell asks (use the `validate`
tool). When the rules and the classifier agree on the effect, the classifier's rule,
risk and reason are kept (`env git push` reports `shell-git-push`, risk `high`).
Wrappers are unwrapped with their option arity (`env -u/-C/-S`, `sudo -u/-g`,
`timeout DUR`, `nice -n`, `stdbuf -oL`, `ionice`, `chrt`, `taskset`, `flock`,
`xargs`, `setsid`, `busybox`), `sh -c`/`env -S` strings are split into commands,
an unknown program followed by `git`/`rm`/`find` asks with risk `high`, long options
match from three characters (`rm --r`), `git push --prune` and `-c remote.*.mirror`
are `hard_deny`, an unknown git global option no longer hides the subcommand, and
Windows spellings (`git.exe.`, `git.exe::$DATA`, `git.com`, `GIT~1.EXE`) name the
same program. A string resource is always tokenized with POSIX rules.

`panda policy check` exits `0` only for `allow`; every other effect exits `5`.
Path resources are resolved before matching, so `corpus/../README.md` normalizes
to `README.md` and cannot borrow a `corpus/*` allow rule.

## 9. Session ledger

Each session is an append-only JSONL file plus an anchor file:

```text
.panda/sessions/s_20261025T120000Z_ab12cd.jsonl
.panda/sessions/s_20261025T120000Z_ab12cd.anchor.json
```

Every record contains `schema` (`panda.session.event.v1`), `seq`, `ts`,
`session_id`, `type`, `data`, `prev`, and `hash`. `hash` is SHA-256 over the
canonical record without `hash`; `prev` is the previous record's hash. The anchor
pins the tail `(seq, hash)`, so truncation is detectable. A missing anchor is a
warning for legacy logs; a mismatched anchor is an error.

A chat session records `session.start`, `message.user`, `message.assistant`,
`tool.call`, `tool.result`, `approval.*`, and a terminal `session.end` with the
model and turn count. Redaction runs before hashing and persistence. `--private`
keeps the task text and the assistant's prose out of the ledger (see §4.1).

**Event reference.** These are all the event types the code writes:

| Event | Written by | Meaning |
|---|---|---|
| `session.start` / `session.end` | session | Opens and closes a ledger. |
| `session.recovered` | `panda session recover` | One unanchored event was adopted, or set aside with `--set-aside`. |
| `policy.state` | chat runtime | The policy the runtime enforces (`workspace_policy`), when it differs from what `session.start` recorded. |
| `turn.start` / `turn.end` | agent | A turn; `turn.end` carries `status`, usage and `tree_sha256`. |
| `message.user` / `message.assistant` | agent | The user message and each model step. |
| `harness.note` | agent | A fixed note the harness sent the model (`kind`: `last_step`, `summary`). |
| `tool.call` / `tool.result` | agent | A tool call and its result, with file hashes for writes. |
| `approval.request` / `approval.decision` | agent | An `ask` and its answer. |
| `context.trim` | agent | Messages removed from the model context, with their hashes. |
| `error` | agent | A typed error that ended the turn. |
| `budget.exceeded` | agent | `--max-tokens` or `--max-cost` stopped the run. |
| `hook.message` | agent | Text a hook appended to the conversation (hashed under `--private`). |
| `tool.repair` | agent | A malformed tool call was sent back to the model once for repair. |
| `mcp.call` | MCP client broker | A call to a tool on a configured MCP server, with its result state. |
| `run.start` / `run.plan` / `run.end` / `run.error` | `panda run` | The headless run (`run.plan` for `--dry-run`). |
| `validate.start` / `validate.result` / `validate.error` | `panda validate`, MCP | A validator run. |
| `mcp.connect` / `policy.decision` / `note` | MCP service | An MCP connection, a denied or checked policy decision, a note. |

`panda session verify` exits `1` if any session fails verification.

**Appending is strict.** A new event is written only when the anchor names exactly
the current tail. An anchor behind the tail (a crash between the write and the
anchor, or an event forged into the file) stops the writer with a session-integrity
error (exit `4`) instead of being absorbed by the next append. `panda session
recover <id>` is the explicit repair: it adopts **one** unanchored event after
checking the whole hash chain, and records a `session.recovered` event
(`adopted_seq`, `adopted_hash`, `adopted_type`, `adopted_ts`, `anchor_seq`) so the
adopted event stays visible. It does nothing on a healthy session (exit `0`) and
refuses with exit `4` when more than one event is unanchored, the log is shorter
than the anchor, or the chain is not intact. It never adopts an unanchored
`approval.request`, `approval.decision` or `policy.decision`, or an event dated
before the one it follows or in the future (writers never date an event before its
predecessor, even when the clock moves back). For those, `panda session recover <id>
--set-aside` keeps the anchored history: it moves the event to
`set-aside/<id>.jsonl` in the sessions folder (outside session discovery), cuts
the log back to its anchor and records
`session.recovered` with `set_aside_seq`, `set_aside_hash`, `set_aside_type`,
`set_aside_file`, `reason` and `anchor_seq`; rerunning it after an interruption
neither archives the event twice nor leaves the cut unrecorded. When the adopted event is
`session.end`, the session stays closed: `verify` accepts exactly that one marker
after it, and nothing else may be appended.

A last line that a crash left without its newline is handled before anything else.
If it is a whole event chained to the one before, only the newline is restored and
recovery goes on as above. Any other fragment was never an event: `--set-aside`
keeps it in `set-aside/<id>.torn` (one JSON record with `after_seq`, `after_hash`,
`bytes` and `fragment_b64`), cuts it from the log and records `session.recovered`
with `torn_bytes`, `torn_file` and `anchor_seq`. It does so only when the anchor names
the event just before the fragment and the session was not closed; otherwise it
refuses before changing the log. A rerun after an interruption neither archives the
fragment twice nor leaves the cut unrecorded, provided it runs before anything else is
appended to the log. `--json` reports `"repaired": "line_ending"` when only the newline
was restored.

**Limit of the guarantee.** The chain and the anchor detect edits that are not
coordinated. Someone who can write both the log and the anchor can rebuild the whole
chain and `verify` will pass. Closing that needs a signature or MAC whose key lives
outside the workspace; it is on the roadmap, not promised here.

## 10. MCP export (optional)

**Policy on MCP tools.** `validate` and `study_show` run through the same tool
registry and policy as the agent: `validate` is authorized under the `validate`
action (allowed by default, restrictable by a workspace rule) and records the
validator's SHA-256 (`validator_sha256`) in its result and in the `validate.result`
ledger event; `study_show` is authorized under `read` for the card path. The MCP
server has no approver, so an `ask` is denied, as in `panda run` without `--auto`.
The `tool` policy rules list the plain names FastMCP registers (`validate`, ...)
and the `panda_` spellings.

MCP is not part of the Panda agent loop. It exists so other clients can reuse the
read-only surface.

Server name: `panda`. Transport: stdio by default. `panda mcp serve
--transport streamable-http` exposes `/mcp` on a loopback host (`127.0.0.1`,
`localhost`, or `::1`). Non-loopback hosts are refused; the HTTP transport has no
authentication and must not be exposed to a network.

| Tool | Purpose |
|---|---|
| `workspace_info` | Root, model, validator, policy, studies, session state. |
| `validate` | Run the canonical validator (`release` optional). |
| `policy_check` | Evaluate an action/resource pair. |
| `study_list` | List registered studies. |
| `study_show` | Show one study card. |
| `session_note` | Append a durable note to the session ledger. |

Resources: `panda://workspace`, `panda://studies` (JSON text). The MCP surface
never writes corpus content, evidence, or claims; `session_note` writes only to
the ledger. Installing the extra is opt-in: without it, `panda mcp serve` fails
with exit `3` and the rest of the CLI works.

## 11. JSON Schemas

The repository ships four Draft 2020-12 schemas under `schemas/`:

| Schema ID | Purpose |
|---|---|
| `panda.session.event.v1` | Session ledger event. |
| `panda.metric.v1` | Evidence metric with status and provenance. |
| `panda.harness.proposal.v1` | Proposed harness change with required evidence. |
| `panda.fanout.plan.v1` | Bounded parallel work plan. |

Schemas are validated in CI against valid and invalid fixtures in
`fixtures/schemas/`.

## 12. Acceptance criteria for v0.2

- `panda init` is idempotent, backs up before rewriting, writes no
  `opencode.json` unless `--opencode` is passed, and fails closed on JSONC in
  legacy mode.
- `panda doctor` is read-only and reports required failures with exit `1`.
- `panda validate` runs the corpus's own validator; Panda does not duplicate
  validation logic. A real corpus run reports `10/10` checks and exit `0`.
- `panda run --dry-run` prints model, provider, tools, and session, records a
  closed `planned` session, and makes no network call.
- A real provider stream produces text deltas and a `run.end` ledger event; a
  missing key exits `4` naming `OPENCODE_API_KEY` and never prints a value.
- `panda models` reports protocol, callable, and key state honestly; `ready` is
  false without the key and the catalogue counts match the snapshot (38 models,
  all 38 callable at capture time: OpenAI-chat, Anthropic, Responses, Google).
- Policy decisions are last-match-wins; traversal cannot escape scopes; `ask` is
  denied non-interactively and approved explicitly interactively.
- Session edits, reordering, truncation, and tail rewrites are detected.
- The tool registry exposes exactly the tools in section 7; read-only tools stay
  read-only and writes go through policy.
- `ruff check src tests` passes and `pytest` passes on the supported Python
  versions, with and without the MCP extra.
- A protocol this build does not implement fails with a clear configuration
  error before any request is made; wrong-adapter calls never happen.

## 13. Out of scope for v0.2

- Provider/model fallback, token accounting dashboards, cost optimisation.
- Multi-user server mode, remote MCP transport, authentication, tenancy.
- GitHub App, automatic commits, pushes, or releases.
- Sandboxing beyond policy and workspace path resolution.
- Literature/biomedical lookup tools (BioMCP integration).
- Clinical interpretation or medical advice.

These are candidates for later revisions, not implicit promises.
