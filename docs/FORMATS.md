# Frozen formats (R0)

> **Status:** frozen for the Rust track. Every change here is a format change: bump
> the schema constant, update this document, regenerate `goldens/` and say so in the
> changelog. The Python implementation is the oracle until the R6 cut.
>
> **Verification:** `python scripts/generate_goldens.py --check` compares the
> committed goldens with a fresh build. `pytest tests/test_goldens.py` fails on drift.

The formats below were read from the code, not from memory. Where an older plan
mentioned a different file (for example `claims.jsonl`), the code wins and the
divergence is listed at the end.

## 1. `config.json` (`schema_version: 2`)

Path: `.panda/config.json`. Parsed by `panda_core.config.PandaConfig`
(Pydantic, `extra="forbid"`). v1 files load and are rewritten as v2.

| Key | Type | Default |
|---|---|---|
| `schema_version` | `1 \| 2` | `2` |
| `model` | `provider/model` string | `opencode-go/deepseek-v4.1-flash` |
| `provider.name` | string, `^[a-z][a-z0-9-]{1,31}$` | `opencode-go` |
| `provider.base_url` | absolute http(s) URL (http only on loopback) | `https://opencode.ai/inference/go` |
| `provider.api_key_env` | env-var name | `OPENCODE_API_KEY` |
| `provider.timeout_seconds` | float, 1–3600 | `120` |
| `provider.context_window` | int, 1024–10 000 000 | `131072` |
| `provider.max_output_tokens` | int | `8192` |
| `provider.temperature` | float, 0–2 | `0.2` |
| `provider.max_retries` | int, 0–5 | `2` |
| `provider.retry_base_seconds` | float | `0.5` |
| `validator` | relative path inside the workspace | `corpus/validation/validate.mjs` |
| `auto_validate` | bool | `true` |
| `node`, `node_min_major` | string, int | `node`, `20` |
| `timeouts.validate_seconds`, `timeouts.run_seconds` | int, int or null | `180`, `null` |
| `logging.redact`, `logging.log_tasks` | bool, bool | `true`, `true` |
| `context.offload` | bool | `false` |
| `context.offload_threshold_chars` | int, ≥1000 | `8000` |
| `context.offload_preview_chars` | int, ≥200 | `1200` |
| `context.offload_max_files` | int, ≥1 | `200` |
| `context.masking` | bool | `false` |
| `context.masking_block_steps` | int, ≥1 | `4` |
| `context.masking_keep_results` | int, ≥0 | `3` |
| `mcp.servers` | map name → server | `{}` |
| `mcp.servers.<name>.command` | non-empty argv list | — |
| `mcp.servers.<name>.env` | map string → string | `{}` |
| `mcp.servers.<name>.timeout_seconds` | float, 1–600 | `30` |
| `mcp.servers.<name>.read_only` | bool (advisory, never a grant) | `false` |
| `instructions` | relative path | `.panda/instructions.md` |
| `created_with` | version string | package version |

The API key itself is never stored: only the environment variable name.

## 2. `policy.json` (`schema_version: 1`)

Path: `.panda/policy.json`. A missing file means the built-in default policy.

```json
{
  "schema_version": 1,
  "default": "ask",
  "rules": [
    {
      "id": "read-default",
      "actions": ["read"],
      "resources": ["*"],
      "effect": "allow",
      "risk": "low",
      "reason": ""
    }
  ]
}
```

- `action`: free string, matched with `fnmatch` (case-insensitive).
- `resource`: workspace-relative path or command string, matched with `fnmatch`.
- `effect`: `allow | deny | ask | hard_deny`.
- `risk`: `low | medium | high | critical` (advisory).
- Evaluation: rules in order, **last match wins**; `hard_deny` wins over every
  later rule. `ask` outside an interactive approval is a denial.

## 3. Session ledger (`panda.session.event.v1`)

Path: `.panda/sessions/<session_id>.jsonl`, one JSON object per line, append-only.
`session_id` matches `^s_[A-Za-z0-9_]{6,80}$`.

```json
{
  "schema": "panda.session.event.v1",
  "seq": 1,
  "ts": "2026-01-01T00:00:00.000Z",
  "session_id": "s_20260101T000000Z_abcdef",
  "type": "session.start",
  "data": {},
  "prev": null,
  "hash": "64 hex chars"
}
```

- `seq` starts at 1 and is contiguous.
- `ts` is UTC ISO-8601 with milliseconds and a `Z` suffix.
- `prev` is the previous event's `hash` (`null` for the first event).
- `hash = sha256(canonical_json(record without "hash"))`.
- `data` is a JSON object; keys are written as `snake_case` dot namespaces
  (`turn.start`, `context.before`, `tool.call`, …).

### 3.1 Anchor (`panda.session.anchor.v1`)

Path: `<session>.anchor.json`, written atomically after every append.

```json
{
  "schema": "panda.session.anchor.v1",
  "session_id": "s_…",
  "seq": 42,
  "hash": "64 hex chars",
  "updated_at": "2026-01-01T00:00:00.000Z"
}
```

`panda session verify` recomputes the chain and compares the tail with the anchor:
a shortened log or a rewritten event is a failure. A missing anchor is a warning
for legacy logs; a mismatched anchor is an error.

## 4. Evidence (`corpus/evidence/evidence.jsonl`)

One JSON object per line. IDs match `_check_id` (`[A-Za-z][A-Za-z0-9_.-]*`).

| Field | Type | Notes |
|---|---|---|
| `evidence_id` | string | caller-supplied or `ev_<sha256[:12]>` |
| `study_id`, `track` | string | copied from the study card |
| `source_url` | string | required |
| `source_path` | string or null | workspace-relative when a file was cited |
| `sha256` | string | hash of the file or of the quote |
| `hash_of` | `source_file \| quote` | which artifact was hashed |
| `lines` | `"start-end"` or null | required with `source_path` |
| `quote` | string | empty when withheld by license |
| `quote_withheld` | bool | true when the license is restrictive/unknown |
| `license` | string | from the study card; `unknown` when absent |
| `status` | string | normalized status (`supported`, …) |
| `retrieved_at`, `added_at` | ISO-8601 string | `added_at` is generated |

## 5. Numbers (`corpus/numbers.json`)

A JSON list of records (an object with a `numbers`, `items` or `data` list is also
accepted when reading).

| Field | Type | Notes |
|---|---|---|
| `number_id` | string | unique |
| `value` | int, float or string | booleans are rejected |
| `unit` | string | may be empty |
| `evidence_id` | string | must resolve in the evidence ledger |
| `study_id` | string | optional; copied from the evidence record |

## 6. Claims (`corpus/claims/<claim_id>.md`)

Markdown with YAML frontmatter. Key order is fixed:

```markdown
---
claim_id: cl_example
study_id: gse160208
status: supported
evidence_ids: ev_one, ev_two
number_ids: num_one
---

The claim text.
```

`evidence_ids` and `number_ids` are omitted when empty; every id must resolve.
A claim is never appended to a JSONL file: this is the divergence from the older
plan wording (`claims.jsonl`), and the code is the contract.

## 7. Offloaded tool results (`.panda/tool-results/<id>.txt`)

Not a public input format: an implementation detail of `context.offload`.

- Plain UTF-8 text, LF newlines, one file per tool call.
- File name is the sanitized `tool_call_id` plus `.txt`.
- Written only after redaction succeeds and policy allows `read` on the path.
- `0600` where the OS supports it; the directory is gitignored.
- The model sees a preview plus the relative path and can `read_file` it back.

## 8. Exit codes

| Code | Meaning |
|---|---|
| `0` | Success. |
| `1` | Validation failed, or `doctor` has a failed required check, or `bench` found a regression. |
| `2` | Usage or configuration error. |
| `3` | Required dependency missing (Node.js, MCP SDK). |
| `4` | Provider error, timeout, or session-integrity failure. |
| `5` | Policy denied, including `ask` outside an interactive approval. |
| `6` | Unexpected internal error. |
| `130` | Interrupted with Ctrl-C. |

## 9. Goldens

`goldens/` holds the machine-checked projection of these formats:

| File | Layer |
|---|---|
| `goldens/config.json` | config shape (keys and value kinds) |
| `goldens/policy.json` | default policy document |
| `goldens/session.json` | event schema, event types, data keys, anchor, chain invariants |
| `goldens/corpus.json` | evidence/number/claim shapes from real tool calls |

Regenerate with `python scripts/generate_goldens.py`; check with `--check`.
The projection deliberately ignores timestamps, ids and hashes: those vary per
run, the shape does not.
