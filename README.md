# Panda Harness

<img src="assets/icon.svg" alt="Panda" width="72" align="right">

> A fail-closed terminal harness for evidence-heavy research corpora.

Panda keeps an AI model inside an evidence discipline: approved write scopes,
canonical validation, a verifiable provenance ledger, and explicit approvals.
The guarantee lives in the tool, not in the prompt.

```text
If it does not resolve to a line, a script, a run, and a license, it does not ship.
```

**Status:** alpha; `0.2.0a3` is the last tag and `main` carries unreleased `0.2.0a4` ([`docs/CONTRACT.md`](docs/CONTRACT.md)).

## Start here

**Tenho um corpus** (a directory with `corpus/validation/validate.mjs`):

```bash
panda setup            # scaffold when needed, ask for the key, run doctor
panda run "List the registered studies and validate the corpus."
```

**Não tenho corpus** (start from an empty directory):

```bash
mkdir my-corpus && cd my-corpus
panda setup            # writes a minimal validator + studies registry
panda                  # cockpit; `panda --plain` for the line REPL
```

No key yet? `panda setup` still finishes with a green workspace and warns that
the key is missing; export `OPENCODE_API_KEY` or run `panda auth set` later.
Windows-first walkthrough: [`docs/QUICKSTART.md`](docs/QUICKSTART.md). Provider
and protocol details: [`docs/PROVIDERS.md`](docs/PROVIDERS.md). Broken install?
[`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md).
Try the committed example without writing anything:

```bash
panda doctor --root examples/minimal-corpus
panda validate --root examples/minimal-corpus
```

## What it is

- An autonomous terminal agent (cockpit, line REPL, or headless `panda run`) for a corpus with a canonical validator and a study registry.
- A provider client for OpenCode Go across four wire protocols, normalized into
  one event stream so the agent loop is protocol-agnostic.
- A policy engine (ordered rules, last-match-wins, hard denies, `ask` as deny)
  and a hash-chained session ledger with a tail anchor and redaction.
- An optional MCP server for other clients; the runtime does not need it.

## What it is not

Not an "AI scientist", a literature-review SaaS, a generic coding agent, a lab
notebook, or a validator replacement. Not an OpenCode wrapper: the CLI is not required.

## Requirements

| Component | Version |
|---|---|
| Python | 3.12+ |
| Node.js | 20+, only for `panda validate` |
| OpenCode Go key | `OPENCODE_API_KEY` in the environment or the credential store |

## Install

Panda is not on PyPI yet. Install from source:

```bash
git clone https://github.com/BlackYuriJDU/panda-harness.git
cd panda-harness
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[mcp]"
```

Omit `[mcp]` if you do not need `panda mcp serve`. The CLI, cockpit, and agent
work without it.

## Commands

| Command | Purpose |
|---|---|
| `panda` / `panda chat` | Cockpit (`--plain` for the line REPL). |
| `panda setup` | First run: scaffold, key, model, then `doctor` (`--no-input` for CI). |
| `panda init` | Initialize or update the workspace (`--scaffold` creates a minimal corpus). |
| `panda status` | Workspace, provider, model, and last-session summary. |
| `panda models` | Catalogue with protocol, callable state, and key state. |
| `panda doctor` | Read-only diagnostics (`--validate` to also validate). |
| `panda validate` | Run the canonical validator (`--release`, `--record`). |
| `panda run "<task>"` | One headless agent turn (`--json`, `--dry-run`, `--max-steps`). |
| `panda bench` | Offline benchmark of the harness itself (no key, no network). |
| `panda session start/list/show/verify/close` | Manage the provenance ledger. |
| `panda policy check/explain/show` | Inspect and evaluate policy. |
| `panda study list/show` | Read the study registry. |
| `panda mcp serve/tools` | Run the optional MCP server or print its contract. |

Add `--json` for machine-readable output. Exit codes are stable:
[`docs/CONTRACT.md`](docs/CONTRACT.md#5-exit-codes). A provider failure exits `4`;
a policy denial exits `5`.

### Example: policy and sessions

```bash
panda policy check write corpus/studies/gse160208.md   # allow, exit 0
panda policy check write README.md                     # deny, exit 5
panda session start --label "review gse160208"
panda session verify latest
```

A session is a JSONL file plus an anchor. Every event commits to the previous
hash; the anchor pins the tail. Edits, reordering, truncation, and coordinated
tail rewrites are detected. Formats are frozen in
[`docs/FORMATS.md`](docs/FORMATS.md).

## Bench

The harness is measured offline, with no API key and no corpus:

```bash
panda bench                     # compare against bench/baseline.json
panda bench --json              # machine-readable report
panda bench --case tool-loop    # one case
```

The scripted provider drives the real agent loop and a modeled prompt cache
turns the messages actually sent into usage numbers. `duration_ms` is reported
but never compared; a regression exits `1`.

On a weak machine, `panda bench` and `panda setup --no-input` never call a model;
keep the cockpit off (`panda --plain`) and enable `context.offload`.

## Tools and MCP

The agent calls `workspace_info`, `read_file`, `list_files`, `grep`, `validate`,
`policy_check`, `study_list`, `study_show`, evidence/claim/number readers,
`write_file`, `edit_file`, `run_shell`, `session_note`, and the evidence write
tools. Reads stay inside the workspace; writes and shell go through policy and
explicit approval. In headless `run`, an unanswered `ask` is a denial.

MCP is optional: `panda mcp serve` exposes six read-only tools and two resources.
The HTTP transport is loopback-only and has no authentication.

## Workspace layout

```text
<root>/
├── .panda/
│   ├── config.json
│   ├── policy.json
│   ├── instructions.md
│   ├── backups/
│   ├── sessions/
│   └── tool-results/      # only when context.offload is enabled
├── corpus/
│   ├── validation/validate.mjs
│   └── studies/INDEX.md
└── opencode.json          # only with `init --opencode`
```

## Design choices

- **Delegate validation.** The corpus owns its checks; Panda maps the report to
  exit codes.
- **Fail closed.** Missing dependency, unanswerable approval, unsupported model
  protocol, and missing key are errors, not silent workarounds.
- **No shell strings.** `run_shell` takes argv arrays; Windows npm shims resolve
  to native executables instead of `cmd.exe`.
- **Provenance before convenience.** Redaction happens before hashing; task text
  can be omitted with `--private`.
- **Boring core.** Python 3.12, Typer, Rich, Pydantic, Textual; Node only for the corpus validator.
- **One core, other gateways.** `provider.endpoint_profile: generic` points the
  same adapters at any gateway serving OpenAI chat, Anthropic Messages, or
  Gemini (for example the PLE model gateway, via
  `panda_core.profiles.ple_provider_settings()`). It is accepted only from user
  config or code, never from a workspace file (TRUST-001). The default stays
  OpenCode Go.

More detail: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
[`docs/DESIGN.md`](docs/DESIGN.md), [`docs/FORMATS.md`](docs/FORMATS.md), and
[`SECURITY.md`](SECURITY.md).

## Development

```bash
pip install -e ".[dev,mcp]"
ruff check .
python -m compileall -q src tests
mypy
pytest -q
```

Single gate: `./scripts/gate.ps1` (ruff + mypy + pytest + bench).

The suite uses a fixture corpus and a real Node validator; it never touches the
network. See [`CONTRIBUTING.md`](CONTRIBUTING.md) and the [full handoff](docs/PANDA-HARNESS-COMPLETE.md).

## License

MIT © 2026 Arthur Araújo da Silva. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
