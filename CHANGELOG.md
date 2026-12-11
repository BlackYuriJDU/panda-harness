# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Groundwork for running Panda as a headless harness behind a generic model
gateway (the PLE competition). Every change is opt-in; defaults are unchanged.

### Added

- `provider.endpoint_profile: generic` with `anthropic_base_url` and
  `google_base_url`: routes without the Go prefixes, no `x-opencode-session`,
  key also sent as `x-api-key`/`x-goog-api-key`. `gpt-*` ids use OpenAI chat
  there; `provider.protocol` forces an adapter.
- `provider.effort`, sent as `reasoning_effort`, `reasoning.effort`, or
  `output_config.effort` depending on the protocol.
- Claude thinking: signed `thinking` and `redacted_thinking` blocks are captured
  in stream order (including between tool calls) and replayed verbatim on the
  next Anthropic request; other protocols never see them.
- `provider.prompt_cache`: `cache_control` on the system prompt and newest block
  for `claude*` models (Anthropic and chat).
- `provider.retry_partial`: buffered attempts that discard a cut or failed
  stream and repeat it; `provider.max_retry_delay_seconds`; retries never wait
  past `stream(deadline=...)`.
- `Agent(deadline_seconds=...)`: wall-clock bound per turn, status `deadline`.
- `panda_core.profiles.ple_provider_settings()` builds settings from the PLE
  evaluator's environment.
- `AgentHooks` (`before_model`, `after_tool`, `before_finish`): opt-in loop
  hooks whose text is always appended as a new user message at the end of the
  history; `before_finish` can reopen a turn a bounded number of times.
- `Agent(freeze_tools=True)` captures the tool list on the first model call, so
  a registry change cannot invalidate signed Claude thinking mid-session.
- Per-request effort: `stream(effort=...)` and `Agent.effort` override
  `provider.effort` for one call (per-phase effort); unknown levels fail before
  any request.
- Opt-in vision: `ToolContext(vision=True)` registers `view_image` (PNG, JPEG,
  GIF, WebP, up to 3.75 MB). Image parts are sent as Anthropic `image` blocks,
  Gemini `inlineData`, and OpenAI chat `image_url` parts (tool images follow the
  tool results as a user turn); the Responses adapter reports them as not sent.
  The ledger never stores image bytes, and the context budget counts each image
  as a fixed estimate.
- `Agent(workspace=None, system_prompt=..., model=..., context_window=...)` runs
  without a Panda workspace, with any toolset that has `to_openai()` and
  `call()`; `panda_core.ledger.MemoryLedger` is a drop-in ledger that never
  touches disk.
- `entries/panda-ple/`: the PLE competition entry built on `panda_core` (remote
  tools over the serve protocol, frozen MCP catalog, environment probe,
  metadata-only logs, usage reporting, cancel-safe final message). It moves to
  its own repository before submission.

- `panda doctor` records the Node.js version it measured in the user-scoped cache,
  so `panda status` can report it without running the binary.

### Changed

- The `generic` endpoint profile accepts plain `http` base URLs outside
  loopback (the PLE kit's egress proxy is `http://host.docker.internal:4000/v1`);
  every other profile still requires https outside loopback.
- With `retry_partial` and a `deadline`, rate limits, 5xx, and transport
  failures are retried until the deadline instead of stopping at
  `max_retries`. A `400` is still never retried.
- The PLE profile uses a 1800 s read timeout (silent thinking at max effort).

- `claude*` models never receive `temperature`, on any protocol.
- Context trimming keeps the first user message (the task instruction), elides
  old tool results before dropping messages, and drops stored Claude thinking
  whenever history is edited instead of appended (also on `set_model` and
  `set_active_study`). Before, trimming removed the instruction first.

## [Unreleased]

### Security

- TRUST-001: a workspace `.panda/config.json` can no longer redirect the
  provider. `provider.base_url` must be the official `https://opencode.ai/...`
  endpoint and `provider.api_key_env` must be `OPENCODE_API_KEY`; anything else
  is rejected with exit `2` before any request, so a third-party corpus cannot
  collect an environment variable.
  The same file cannot select `provider.endpoint_profile: generic` or point
  `anthropic_base_url` / `google_base_url` elsewhere; the generic profile is
  built in code.
- Files the workspace names (config, policy, registry, validator) are refused
  when they are symlinks, and `panda status` no longer runs the Node binary the
  corpus names; the doctor records the measured version instead.
- Workspace policy gains a `hard_deny` floor: it can no longer default to
  `allow`, rule effects are validated, and credential files (`.netrc`,
  `.npmrc`, `.ssh/*`, cloud credentials, key stores) are denied at any depth.
- `grep` and `list_files` apply the read policy to every hit, judged also by
  its symlink target; refused files are omitted and counted.
- Study links and claim files must stay inside the workspace.
- Shell commands are classified by argv tokens rather than by text.
- MCP `validate` and `study_show` go through the tool registry's policy checks.
- The session ledger fails closed: a short or failed append raises, the next
  start refuses a damaged ledger, and `SessionLog.recover()` is the explicit way
  to keep the valid prefix. An agent whose ledger cannot record stops the turn
  with `SessionIntegrityError` before any further tool runs.
- A turn cut off by `length`, `max_tokens`, `content_filter`, `refusal` or
  `incomplete` ends as `incomplete`, and its tool calls are not executed.
- Typed provider and policy errors now close the turn in the ledger with
  `turn.end` status `error`; tool calls left without a result are answered.
- Context trimming keeps the goal, the current request and a single
  `[contexto resumido: N mensagens]` marker; `context.trim` records the
  SHA-256 of every removed message, and the last six messages leave only when
  the budget cannot hold them.
- `/clear`, Ctrl+L, `/model`, `/study use` and `!cmd` are refused while a turn
  is running, and the agent raises a usage error for the same changes.
- Child processes run in their own process group; a timeout or a cancel kills
  the whole group, and captured output is bounded.
- `edit_file` works on bytes: it keeps CRLF endings, a BOM and non-ASCII text,
  and refuses non-UTF-8 or mixed-ending files untouched. `write_file` and
  `edit_file` report `sha256_before`/`sha256_after` (only for files the read
  policy allows), and `turn.end` carries a tree hash of `corpus/`.
- `grep` runs the model's regex in an isolated child process that is killed
  after 10 seconds, so a pathological pattern cannot freeze the cockpit.
- A provider stream that ends before its protocol's terminal event is a
  `ProtocolError`, not a complete answer; SSE is parsed per event, and
  generated tool-call ids stay unique across steps.
- Replayed tool history is repaired for every protocol: a call with no result
  gets an error result, orphan results are dropped, and a Gemini history never
  starts with a model turn.
- A validator report must include the nine unconditional checks and run them;
  an empty, partial or all-skipped report is a contract failure. The validator
  no longer inherits credentials from the environment. The scaffolded
  validator reports all nine checks.
- Model, tool and workspace text is printed literally: Rich markup is not
  interpreted, terminal control sequences are removed and invisible bidi or
  zero-width characters are shown as `<U+XXXX>`. `--auto` never approves a push.
- The approval modal scrolls the whole preview with a hidden-lines counter,
  stays locked until the end has been seen, arms after 0.4 s, and needs `y`
  twice for high or critical risk.
- Redaction matches credential names inside longer names (`DB_PASSWORD=`,
  `AWS_SECRET_ACCESS_KEY=`), adds AKIA, AIza, xox and gh tokens, and removes the
  exact provider key wherever it appears.
- The git status probe cannot run `core.fsmonitor` from the corpus, file locks
  time out, writes keep the file mode and refuse a file changed while approval
  waited, the cockpit crash log is redacted and private, and `init` stops
  rewriting `config.json` on every run.
- The legacy OpenCode export no longer repeats prefix allows or lets an ask
  override a generated deny, and passes a scrubbed environment.
- The CONTRACT is checked against the code by `tests/test_contract.py`, and
  `--private` also stores the assistant's prose as a hash.
- The release workflow writes only in a publish job that runs after tests, for
  `v*` tags and as a draft; CI adds a `pip-audit` job and Dependabot watches
  actions and pip.
- Opening a corpus no longer runs git: the workspace reads `.git` state from
  files, and the git commands that run unattended are rebuilt by
  `panda_core.gitsafe` so repository hooks, filters, external diff and
  textconv drivers cannot run.
- `--auto` approves by effect class, read from the classified command and never
  from a rule id: edits, `validate` and local checks (`pytest`, `ruff`, `mypy`,
  `python -m ...`). Publishing in any spelling or wrapper, network programs and
  unclassified commands need a person; `approval.decision` records `decided_by`
  and `effect_class`.
- Child output that is not UTF-8 is decoded in the Windows code page.
- CI runs the full test matrix on every branch push.
- A workspace policy only tightens the built-in policy unless the user trusts
  it with `panda policy trust`; a shell `allow` matches argv tokens, never the
  joined text. Git path operands are checked from the command's directory.
- Tool results are redacted before they reach the provider. The redactor covers
  more token formats, URL passwords, cookies, JWTs and any PEM, PGP or encrypted
  private key in linear time; a read-denied file never appears in an approval
  diff, and child processes inherit an allowlist of variables.
- Workspace instructions are untrusted data in their own block, and only the
  workspace folder name reaches the provider.
- Workspace files are opened without following links end to end; discovery is
  bounded and `panda init` is link-safe; the session tail is re-read and
  re-hashed, and a closed session stays closed.
- Tool arguments are validated against the advertised JSON Schema; every tool
  and parameter is described and pinned in `tests/golden/tools.json`.
- Every tool result has a budget; `read_file` says where to resume, and `grep`,
  `list_files` and the claim tools say when a result is incomplete. Blocked
  results tell the model what to do next.
- A turn that runs out of steps is warned before its last step and ends with a
  summary reply whose tool calls are not run.
- A stream is complete only on its protocol's own ending, and only listed stop
  reasons are complete; tool-call ids are unique and every call is paired with
  a result on every protocol.
- `panda run --json` prints one JSON object, also when the run fails before
  it starts, and `--dry-run --json` prints the plan as JSON; `panda run` exits
  `7` for a limit and `5` when an action was blocked. `policy_check` offers only enforced actions; the unused
  `git`, `spend` and `release-build` rule families are gone.
- MCP tools, `grep` and `list_files` do their file work off the event loop.
- The Rust spike mirrors the argv classifier and the tool result budgets; its
  policy shadow matches the Python oracle on generated commands.
- `panda policy trust` trusts only the revision it showed (`policy_changed`
  otherwise), lists `ask`, reordered and dropped built-in rules too, and
  serializes the trust store; engines check trust against the text they parsed.
- In a shell string a newline ends a command, a substitution makes it unknown,
  and an unknown child keeps the whole command from auto-approval.
- `panda session recover --set-aside` keeps the anchored history when the
  unanchored event may not be adopted; a recovered `session.end` stays closed;
  `session verify` reports a damaged tail instead of stopping. A line a crash
  cut short is kept in `set-aside/<id>.torn` and recorded, and a whole event
  that only lost its newline gets it back.
- The corpus hash survives files that vanish mid-walk and documents its limits.

### Added

- `panda bench`: offline benchmark of the harness (scripted provider, modeled
  prompt cache, deterministic case metrics) with a versioned baseline in
  `bench/baseline.json`. A regression exits `1`; `--update-baseline` rewrites
  the file. No network, no API key, no corpus.
- Canonical context assembly (`panda_core.context`): trim, offload and masking
  live in one place and every step records `context.before`/`context.after` in
  the ledger. Offload (B3) writes large tool results to `.panda/tool-results/`
  after redaction and a policy check; masking (B2) is opt-in, keeps the last
  results and only moves at block boundaries so the provider cache prefix stays
  stable. Both default to off.

## [0.2.0a4] — 2026-10-30

### Fixed

- POSIX CI: `mypy` on Linux type-checked the Windows-only `msvcrt` lock branch
  because it was guarded by `os.name`. Both Ubuntu jobs failed on
  `msvcrt.locking`/`LK_NBLCK`/`LK_UNLCK`. The guard is now
  `sys.platform == "win32"`, which mypy narrows per platform; runtime behaviour
  is unchanged.

### Verified

- `mypy --platform linux` and `mypy --platform win32` are clean, `ruff` is
  clean, and the full suite passes on Windows (340 passed, 4 skipped).

## [0.2.0a3] — 2026-10-29

Every model in the captured Go catalogue is callable. The agent loop stays
protocol-agnostic: all four adapters normalize into the same events.

### Added

- OpenAI Responses adapter (`POST /openai/v1/responses`) for GPT/Grok/Muse:
  `instructions` from system messages, `function_call`/`function_call_output`
  input items, streamed text and argument deltas, `response.completed` and
  `response.incomplete` handling, and usage from `input_tokens`/`output_tokens`
  plus cache details.
- Google generateContent adapter
  (`POST /google/v1beta/models/<id>:streamGenerateContent?alt=sse`) for Gemini:
  `systemInstruction`, cleaned `functionDeclarations`, `functionCall` and
  `functionResponse` history conversion, streamed text, finish-reason mapping,
  and `usageMetadata` normalization.
- Gemini thought signatures: the `thoughtSignature` of a function call is kept
  in `ToolCall.metadata`, persisted as `provider_meta` on the assistant message,
  and echoed on the next turn. It is stripped before any other protocol sees the
  history.
- Tests for both adapters: URL/payload shaping, text and tool streams, usage
  parsers, history conversion, signature round-trip, fail-closed errors, and
  schema-property preservation.

### Changed

- `SUPPORTED_PROTOCOLS` now covers `openai-chat`, `anthropic`, `responses`, and
  `google`; `panda models`, `panda doctor`, the cockpit, and model switching stop
  warning that the latter two are unsupported.
- `panda run --dry-run` accepts every catalogued model instead of rejecting
  Responses/Google ids.

### Fixed

- The Google schema cleaner no longer drops a tool argument whose *name* is
  `pattern` (or `default`); property names are data, only schema keywords are
  removed. This caused a real `400 required fields ['pattern']` failure for
  `grep`.
- Gemini reporting `finishReason: STOP` alongside function calls is mapped to
  `tool_calls`, so the agent executes them.

### Verified

- Real two-turn tool calls: GPT-5.6, GPT-6, Grok-4.7, and Gemini-4 returned a
  tool call and then an answer; Muse-1.3 returned a tool call on both turns.
- Real agent loops: Gemini (2 steps, 1 tool call, cost `0.009864`) and GPT-6
  (2 steps, 1 tool call, cost `0.00027337`), exit 0.
- `ruff`, `compileall`, and `mypy` clean; full suite green on native and x64
  virtualenvs.

## [0.2.0a2] — 2026-10-28

The autonomous runtime pivot. OpenCode is no longer in the runtime path; the
provider is OpenCode Go, with OpenAI-chat and Anthropic Messages adapters.

### Added

- Direct OpenCode Go provider (`provider.py`): OpenAI-compatible streaming chat
  completions, model catalogue, protocol classification, usage accounting, and
  no-secret-in-error guarantees.
- Anthropic Messages adapter for Claude (`POST /anthropic/v1/messages`): system
  prompt, `tool_use`/`tool_result` conversion, SSE text/JSON deltas, stop
  reasons, and usage normalized to the OpenAI-chat event shape. `claude-haiku-5-5`
  is callable on Go.
- Go request identity: every call sends `User-Agent: panda-harness/<version>` and
  a stable `x-opencode-session` id (the Panda session id when available), which
  Go requires to avoid `400 MissingSessionID`.
- Agent loop (`agent.py`): system prompt built from corpus rules, tool dispatch,
  step limit, context trimming, approval events, and per-turn usage.
- Tool registry (`tools.py`): `workspace_info`, `read_file`, `list_files`,
  `grep`, `validate`, `policy_check`, `study_list`, `study_show`,
  `evidence_list`, `evidence_show`, `claim_list`, `claim_show`, `number_list`,
  `number_show`, `write_file`, `edit_file`, `run_shell`, `session_note`.
- `ChatRuntime` (`panda_cli/runtime.py`) shared by the cockpit, the REPL, and
  headless `run`.
- Textual cockpit (`panda_cli/cockpit.py`): responsive layout, streaming
  transcript, tool cards, approval modal, mascot, telemetry sidebar.
- Line REPL (`panda_cli/repl.py`) via `panda chat --plain`.
- `panda chat`, `panda models`, and a rewritten `panda run` with `--json`,
  `--dry-run`, `--max-steps`, and `--timeout`.
- Offline model snapshot (`model_catalog.py`, 38 Go models) with `--refresh` to
  require the live catalogue.
- `docs/DESIGN.md`: visual system, cockpit layout, mascot state machine,
  animation gates, telemetry semantics, and approval UX.

### Changed

- `panda init` no longer writes `opencode.json`; the legacy export is opt-in via
  `--opencode`.
- Default provider is `opencode-go` at `https://opencode.ai/inference/go`; the
  default model is `opencode-go/deepseek-v4.1-flash` and the runtime
  authenticates with `OPENCODE_API_KEY`. The Console/Zen base
  (`https://opencode.ai/inference`) is no longer the default: it answers `402
  Insufficient funds` for Go keys.
- The legacy `opencode/<id>` model prefix is accepted as an alias for
  `opencode-go/<id>` when the base URL is Go.
- Config schema is v2 (v1 files still load). Provider settings replace the
  OpenRouter/OpenCode runtime assumptions.
- `panda doctor` reports the provider key and model protocol; a present
  `opencode.json` is informational only.
- `panda models` marks a model `callable` for a supported protocol and only
  `ready` when the key is present; the JSON adds `callable`, `ready`,
  `api_key_env`, and `api_key_present`.
- Exit code `4` now explicitly covers provider errors (auth, rate limit,
  transport, protocol).

### Removed

- OpenCode CLI and OpenRouter as runtime dependencies. `opencode.py` remains as
  an opt-in export and is not imported by the runtime.

### Fixed

- Supported-protocol models are no longer advertised as `ready` without an API
  key.
- Unsupported protocols (`gpt-*`/`grok-*`/`muse-*` = Responses, `gemini-*` =
  Google) fail with a clear configuration error instead of a wrong-adapter
  request.

### Verified

- `ruff check src tests` passes.
- `pytest` passes with and without the MCP extra; the suite does not touch the
  network or a real corpus.

## [0.1.0a1] — 2026-10-25

Initial alpha. The contract is frozen in [`docs/CONTRACT.md`](docs/CONTRACT.md).

### Added

- `panda-core` library with typed errors and stable exit codes.
- Workspace discovery from `.panda/config.json` or
  `corpus/validation/validate.mjs`.
- Idempotent `panda init` with backups, dry-run, JSONC refusal, and OpenCode v2
  config merge that preserves the user's model, instructions, and restrictions.
- Fail-closed policy engine with ordered rules, last-match-wins, hard denies for
  secrets and destructive git/shell operations, and non-interactive `ask` denial.
- Adapter for the corpus's canonical Node validator, with Node version checks,
  bounded timeouts, and structured reports.
- Append-only session ledger: SHA-256 hash chain, tail anchor, redaction before
  hashing, truncation and tail-rewrite detection.
- Study registry parser for `corpus/studies/INDEX.md` and study frontmatter.
- CLI: `init`, `doctor`, `validate`, `run`, `status`, `session`, `policy`,
  `study`, `mcp`, `version`, `brand`.
- OpenCode v2 launcher: private server by default, OpenRouter model selection,
  six explicit Panda tool permissions, provenance around each run.
- MCP stdio server with six tools and two resources.
- Loopback-only `streamable-http` MCP transport (`--transport
  streamable-http`), so a console can connect to `http://127.0.0.1:8765/mcp`
  without launching a stdio process.
- Four Draft 2020-12 JSON Schemas with valid/invalid fixtures.
- Read-only `panda doctor` with Python, Node, OpenCode, validator, policy,
  session, and writability checks.
- Test suite covering policy, sessions, registry, config, init, OpenCode config,
  workspace discovery, schemas, CLI contracts, service layer, and MCP.
- Brand palette, Panda Spark mark, and a deterministic 8-pose mascot with an
  effort/model/cache/context/tokens telemetry strip.
- Reproducible SVG assets (icon, spark, head, splash, eight mascot poses) generated
  from the terminal grids.

### Fixed

- Windows console scripts emit UTF-8 and no longer crash on legacy code pages.
- npm `.cmd` shims are resolved to native executables before spawning.
- Policy traversal bypass (`corpus/../README.md`) normalized before matching.
- `doctor` no longer creates `.panda/sessions` in a read-only corpus.
- Permission deduplication keeps the last occurrence, so restrictive user rules
  remain effective after a merge.
- Workspace path validation rejects Windows drive and UNC paths on every
  platform and normalizes both path separators before matching.
- Quoted Windows commands with spaces (for example an absolute `panda.exe` path)
  are parsed without leaving quote characters in the executable name.

### Verified

- `panda validate --root "DCJ - Lito"` reports 10/10 checks, exit 0, with no
  writes to the corpus.
- `panda init --root "DCJ - Lito" --dry-run` reports no writes.
- `ruff check .` passes.
- `pytest` passes (207 passed, 4 skipped without the MCP extra; 211 passed with
  the extra installed).
