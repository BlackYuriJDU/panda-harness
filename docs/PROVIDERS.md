# Providers

Panda talks to **OpenCode Go** by default. There is no OpenCode CLI dependency,
no OpenRouter account requirement, and no silent protocol fallback.

## Configuration

`.panda/config.json` holds the provider settings:

| Key | Default |
|---|---|
| `provider.name` | `opencode-go` |
| `provider.base_url` | `https://opencode.ai/inference/go` |
| `provider.api_key_env` | `OPENCODE_API_KEY` |
| `provider.context_window` | `131072` |
| `provider.max_output_tokens` | `8192` |
| `provider.temperature` | `0.2` |
| `provider.timeout_seconds` | `120` |
| `provider.max_retries` | `2` |
| `model` | `opencode-go/deepseek-v4.1-flash` |

The API key is never stored in the workspace. Panda resolves it in this order:

1. the provider's environment variable (`OPENCODE_API_KEY` by default);
2. the credential store — `%LOCALAPPDATA%\panda\credentials.json` on Windows,
   `$XDG_DATA_HOME/panda/credentials.json` elsewhere — written by
   `panda auth set` with file mode `0600` where supported.

`panda auth set` reads the key without echoing it, stores it, and prints only a
mask. `panda auth status` shows the source (`environment`, `credential store`,
`not set`), never the key. `panda setup` runs the same detection and stores a
pasted key when you provide one.

If `OPENCODE_API_KEY` is already exported for another tool, Panda detects it
directly. You can reuse the key you already have without reading, copying, or
importing any credential database from another application.

## Protocols

Every catalogue model is callable; the protocol is chosen explicitly from the
model id:

| Protocol | Models | Endpoint |
|---|---|---|
| OpenAI-compatible chat | most of the catalogue | `/openai/v1/chat/completions` |
| Anthropic Messages | Claude | `/anthropic/v1/messages` |
| OpenAI Responses | GPT, Grok, Muse | `/openai/v1/responses` |
| Google generateContent | Gemini | `/google/v1beta/models/<id>:streamGenerateContent` |

`panda models` lists the catalogue with the protocol and whether the model is
callable in this shell (`callable, needs key` means the protocol is implemented
but no key is visible).

## Go-specific headers

Go requires two headers that generic OpenAI clients do not send:

- a stable `x-opencode-session` id per conversation — Panda sends the session
  ledger id;
- a non-generic `User-Agent` — Panda sends `panda-harness/<version>`.

Without them Go answers `400 MissingSessionID`.

The Console/Zen base URL (`/inference`) is not used by default: a Go key is
rejected there with `402 Insufficient funds`. The legacy `opencode/` model prefix
is accepted as an alias for `opencode-go/` only when the base URL is Go;
`provider.name` must match the model prefix otherwise.

## Switching models

```bash
panda models                                   # inspect ids and protocols
panda init --model opencode-go/deepseek-v4-pro # persist a new default
panda run "..." --model opencode-go/glm-5.3    # one-off override
```

`panda init --force-model` is required to overwrite an existing model choice
with `--force`; without it, Panda preserves what you chose.
