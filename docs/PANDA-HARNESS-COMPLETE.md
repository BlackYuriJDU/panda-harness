# Panda Harness — documento completo de passagem

> **Versão deste documento:** 2026-10-30; revisado em 2026-11-19
> **Versão do projeto:** `0.2.0a4` (tag `v0.2.0a4`, commit `231e48f`)
> **Repositório:** <https://github.com/BlackYuriJDU/panda-harness> (público)
> **Licença:** MIT
> **Público-alvo:** um agente externo (Claude, outro harness ou uma pessoa) que
> precise entender, operar, manter ou evoluir o Panda sem contexto prévio.

Este arquivo é a visão de 360°. Ele explica o problema, a história, a
arquitetura, o código, as decisões, o que foi feito, o que falta, os riscos e o
ambiente em que o projeto vive. Os documentos normativos continuam sendo
[`CONTRACT.md`](CONTRACT.md), [`ARCHITECTURE.md`](ARCHITECTURE.md) e
[`DESIGN.md`](DESIGN.md); este texto consolida e contextualiza.

---

## 1. Sumário executivo

**Panda Harness** é um harness de terminal, fail-closed, para corpora de pesquisa
com muita evidência (o caso real é o corpus DCJ/Lito). Ele é um agente autônomo
com cockpit em tela cheia, REPL e modo headless, mas o diferencial não é o chat:
é a **disciplina de evidência imposta pela ferramenta**, não pelo prompt.

Em uma frase:

> O Panda transforma disciplina de evidência em superfície de ferramentas. Um
> colaborador — humano ou agente — não consegue, através do Panda, escrever fora
> dos escopos aprovados, publicar release com validador falhando, executar
> comando destrutivo sem aprovação ou deixar um registro de proveniência que não
> possa ser verificado.

O runtime fala **direto** com o provedor **OpenCode Go**
(`https://opencode.ai/inference/go`), sem OpenCode CLI no caminho. Os quatro
protocolos de fio do Go estão implementados: OpenAI Chat Completions, Anthropic
Messages, OpenAI Responses e Google generateContent. O loop do agente, as
ferramentas, as aprovações e o ledger são do Panda.

Estado atual:

| Item | Valor |
|---|---|
| Versão | `0.2.0a4` |
| Último commit | `231e48f` — `chore(release): 0.2.0a4` |
| Tags | `v0.2.0a1`, `v0.2.0a2`, `v0.2.0a3`, `v0.2.0a4` |
| Commits | 22 |
| Código-fonte | ~10,9 mil linhas Python em `src/` |
| Testes | 344 no `.venv-x64` (inclui MCP); 340 + 4 skips no `.venv` ARM64 |
| CI | Ubuntu 3.12/3.13 + Windows 3.12/3.13 + build do pacote — verde em `231e48f` |
| Release | draft `v0.2.0a4` com wheel e sdist (não publicado) |
| Catálogo | snapshot de 38 modelos; catálogo vivo do Go tinha 28 em 2026-10-30 |
| Provedor | OpenCode Go, chave em `OPENCODE_API_KEY` ou cofre local |

---

## 2. O problema que o projeto resolve

Pesquisa com evidência (biologia, medicina, dados públicos) tem um problema
estrutural: o modelo pode escrever bonito e errar a procedência. Um chat comum
não impede:

- citar um número que não existe no corpus;
- editar um arquivo fora do escopo permitido;
- rodar um comando destrutivo;
- publicar um release com o validador quebrado;
- apagar o rastro do que foi feito.

O Panda parte de outra premissa: **a garantia tem que morar na ferramenta que
executa a ação**, não no texto do system prompt. Por isso ele tem:

1. **Policy engine** com regras ordenadas, `allow`/`ask`/`deny`/`hard_deny`,
   última regra vence, `ask` vira negação quando ninguém pode aprovar.
2. **Resolução de path antes da policy**, para `corpus/../README.md` não pegar
   emprestada uma regra de `corpus/*`.
3. **Ferramentas de escrita explícitas** (`write_file`, `edit_file`,
   `run_shell`) que passam pela policy.
4. **Validador canônico delegado** ao corpus — o Panda não reimplementa as
   checagens.
5. **Ledger de sessão encadeado por hash**, com âncora de cauda e redação antes
   de persistir.
6. **Aprovação humana** para ações `ask`, com registro de pedido e decisão.

O objetivo de produto é ser o cockpit de confiança para o pesquisador que usa
IA em um corpus sério — começando pelo DCJ/Lito, mas sem acoplar o núcleo a ele.

---

## 3. O que o Panda é e o que ele não é

### É

- Um agente autônomo de terminal (cockpit, REPL, `panda run`).
- Um cliente direto do OpenCode Go com quatro adaptadores de protocolo.
- Um motor de policy e aprovação.
- Um ledger de sessão verificável.
- Um servidor MCP opcional para outros clientes.
- Um harness específico para corpora com validador canônico e registro de
  estudos.

### Não é

- Um “AI scientist” autônomo que decide o que pesquisar.
- Um SaaS de revisão de literatura.
- Um agente de código genérico.
- Um caderno eletrônico de laboratório.
- Um substituto do validador do corpus.
- Um wrapper do OpenCode CLI. O OpenCode **não** está no runtime.
- Um sistema multi-usuário, multi-tenant ou remoto.

---

## 4. História: como o projeto começou

### 4.1 Linha do tempo

| Data | Marco |
|---|---|
| 2026-10-23 | `4fcfa57` — licença MIT e posicionamento inicial. |
| 2026-10-25 | `c5a04e8` — v0.1 alpha: launcher do OpenCode v2, policy, validador, ledger, MCP. |
| 2026-10-25 | `4bab33f` — pivô: o runtime deixa de ser launcher e passa a ter provider + loop próprios. |
| 2026-10-25 | `891fc26` — OpenCode Go + adaptador Anthropic Messages. |
| 2026-10-25 | `06262f0`, `b34b612`, `e72043f` — MCP loopback, parsing de comandos Windows, rejeição de paths absolutos. |
| 2026-10-26 | Cockpit: resize, Ctrl-C, mouse, console mode. |
| 2026-10-27 | Fallback de home quando o cwd não é gravável; entrada isolada do cwd. |
| 2026-10-28 | `71218f7` — credenciais persistentes e boot mais rápido; `43dffec` — release `0.2.0a2`. |
| 2026-10-28 | `4a76c9d` — retries, hardening de tools, CI com mypy. |
| 2026-10-29 | `dbf2b8a` — adaptadores Responses e Google; release `0.2.0a3`. |
| 2026-10-30 | `0df4e4f` — correção de type-check POSIX; `231e48f` — release `0.2.0a4`. |

### 4.2 v0.1: o launcher

A primeira versão era um launcher do OpenCode v2. Ela provava a tese de
governança — policy, validador, ledger, MCP — mas dependia do OpenCode para o
loop do agente. Isso criava três problemas:

1. O Panda não era dono do loop; era dono das permissões em volta dele.
2. O comportamento variava com a versão do OpenCode.
3. O runtime não era realmente “um harness”; era um adaptador.

### 4.3 v0.2: o pivô

A v0.2 removeu o OpenCode do caminho de execução:

- provider próprio (OpenCode Go);
- loop de agente próprio (`agent.py`);
- ferramentas próprias (`tools.py`);
- aprovações próprias;
- ledger próprio;
- cockpit próprio (Textual).

A compatibilidade com OpenCode ficou como **export opcional**
(`panda init --opencode`, `opencode.py`) e como servidor MCP opcional. Nada disso
é importado pelo runtime.

O custo do pivô foi ter que implementar os protocolos de fio. A v0.2.0a3 fechou
esse buraco: os quatro protocolos do Go estão implementados.

---

## 5. Arquitetura

### 5.1 Visão de camadas

```text
┌─────────────────────────────────────────────────────────────┐
│ UI: cockpit (Textual) │ REPL (--plain) │ headless (run)    │
├─────────────────────────────────────────────────────────────┤
│ ChatRuntime (panda_cli/runtime.py)                          │
│  workspace + provider + policy + tools + session + agent    │
├─────────────────────────────────────────────────────────────┤
│ Agent (panda_core/agent.py)                                 │
│  system prompt, turn loop, trimming, approvals, usage       │
├──────────────────────────────┬──────────────────────────────┤
│ Provider (panda_core/        │ Tools (panda_core/tools.py)  │
│ provider.py)                 │ 18 ferramentas + policy      │
│ 4 adaptadores de protocolo   │                              │
├──────────────────────────────┼──────────────────────────────┤
│ Policy (policy.py)           │ SessionLog (session.py)      │
│ Validator (validator.py)     │ Registry (registry.py)       │
│ Workspace/config (config.py, workspace.py)                  │
└──────────────────────────────┴──────────────────────────────┘
```

### 5.2 Mapa de módulos

| Módulo | Responsabilidade |
|---|---|
| `panda_core/config.py` | Configuração tipada `.panda/config.json` (schema 2), settings do provider, restrições de path. |
| `panda_core/workspace.py` | Descoberta da raiz, normalização de paths, probes de git/ferramentas. |
| `panda_core/protocols.py` | Classificação de modelo → protocolo; `SUPPORTED_PROTOCOLS`. Sem dependências, para o CLI validar antes de importar `httpx`. |
| `panda_core/provider.py` | Cliente Go: catálogo, quatro adaptadores SSE, conversão de histórico/tools, usage, retries, redação de erros. |
| `panda_core/agent.py` | System prompt, loop de turno, dispatch de tools, trimming, aprovações, contabilidade de usage. |
| `panda_core/tools.py` | 18 `ToolSpec`, resolução de path, leitura/escrita/shell/validate/study/evidence/claim/number/session. |
| `panda_core/policy.py` | Regras ordenadas, last-match-wins, hard denies, `ask`. |
| `panda_core/validator.py` | Adaptador para o validador Node canônico do corpus. |
| `panda_core/registry.py` | Parse de `corpus/studies/INDEX.md` e frontmatter dos estudos. |
| `panda_core/session.py` | Ledger JSONL append-only, hash chain, âncora, verificação. |
| `panda_core/redact.py` | Remoção de segredos antes de persistir. |
| `panda_core/atomic.py` | Escrita atômica e lock de arquivo cross-platform. |
| `panda_core/process.py` | Subprocesso, parsing de versão, resolução de shims do Windows. |
| `panda_core/credentials.py` | Cofre de chaves por usuário; nunca no workspace. |
| `panda_core/opencode.py` | **Legado**: geração/merge de config OpenCode e argv do launcher. Opt-in. |
| `panda_core/init.py` | Scaffolding idempotente, backups, dry-run, export legado. |
| `panda_core/doctor.py` | Diagnóstico read-only. |
| `panda_core/service.py` | Operações compartilhadas entre CLI e MCP. |
| `panda_core/mcp_server.py` | Servidor FastMCP opcional: 6 tools, 2 resources, stdio ou HTTP loopback. |
| `panda_cli/main.py` | Comandos, exit codes, orquestração. |
| `panda_cli/runtime.py` | `ChatRuntime`: monta provider/policy/tools/session/agent para todas as UIs. |
| `panda_cli/repl.py` | REPL de linha (`panda chat --plain`). |
| `panda_cli/cockpit.py` | Cockpit Textual: layout, transcript, cards de tool, modal de aprovação, mascote. |
| `panda_cli/mascot.py` | Grid determinístico 28×24, poses, frames, telemetria. |
| `panda_cli/render.py` | Renderização Rich; não decide nada. |
| `panda_cli/brand.py` | Marca Panda Spark, paleta, banner. |
| `panda_cli/entry.py` | Entry point; isola o cwd do import path e faz fallback de home. |
| `panda_cli/terminal.py` | Hardening de terminal (UTF-8, mouse, modo console). |

### 5.3 Fluxo de um turno

1. `user.message` vai para o ledger (respeitando `--private`).
2. O system prompt é montado com regras do corpus, estado do validador,
   provider, modelo e estudo ativo.
3. O provider streama a resposta; o agente emite `text_delta` para a UI.
4. Se vierem tool calls, cada uma passa pelo `ToolRegistry`, que consulta a
   policy.
5. `allow` executa; `ask` abre aprovação (ou nega, se não interativo);
   `deny`/`hard_deny` bloqueiam.
6. O resultado volta como mensagem `tool`, e o loop continua até:
   - resposta sem tool call;
   - `max_steps`;
   - cancelamento;
   - erro de provider.
7. O turno fecha com usage, custo (quando reportado) e eventos no ledger.

---

## 6. Provider: os quatro protocolos do OpenCode Go

### 6.1 Base e identidade

```text
Base:  https://opencode.ai/inference/go
Modelos: GET  {base}/v1/models
Chat:    POST {base}/openai/v1/chat/completions
Claude:  POST {base}/anthropic/v1/messages
GPT/Grok/Muse: POST {base}/openai/v1/responses
Gemini:  POST {base}/google/v1beta/models/<id>:streamGenerateContent?alt=sse
```

Toda requisição envia:

- `Authorization: Bearer <chave>`;
- `User-Agent: panda-harness/<versão>` (não genérico);
- `x-opencode-session: <id estável>` (o id da sessão Panda quando existe).

Sem o par `User-Agent` + `x-opencode-session`, o Go responde
`400 MissingSessionID`. A chave nunca aparece em mensagem de erro, log ou
ledger.

### 6.2 Classificação de protocolo

`classify_protocol(model_id)`:

| Prefixo | Protocolo |
|---|---|
| `claude*` | `anthropic` |
| `gpt*`, `o1*`, `o3*`, `grok*`, `muse*` | `responses` |
| `gemini*` | `google` |
| todo o resto | `openai-chat` |

`SUPPORTED_PROTOCOLS` contém os quatro. Um protocolo desconhecido falha fechado
(exit `2`) **antes** de qualquer requisição; nunca há chamada com o adaptador
errado e nunca há fallback silencioso de modelo.

### 6.3 Adaptador OpenAI Chat

- Envia `messages`, `tools`, `stream: true`.
- Consome `choices[].delta.content` e `tool_calls[].function.arguments`.
- Normaliza usage (`prompt_tokens`, `completion_tokens`, cache) e custo de
  `usage.opencode.list_cost`.
- Antes de enviar, `sanitize_messages_for_openai()` remove chaves internas
  (`provider_meta`) e reconstrói tool calls no formato público.

### 6.4 Adaptador Anthropic Messages

- `system` a partir das mensagens de sistema.
- Tool calls viram blocos `tool_use`; resultados viram `tool_result` agrupados
  em uma mensagem de usuário.
- Mensagens adjacentes do mesmo papel são fundidas para alternar papéis.
- Histórico começa com usuário; `tool_result` órfão é descartado.
- Texto, `input_json_delta`, stop reasons e usage normalizam para os mesmos
  eventos do chat.
- Modelos Claude novos rejeitam `temperature`; o adaptador omite o campo.

### 6.5 Adaptador Responses

- System vira `instructions`.
- Usuário vira item `{role: "user", content: [{type: "input_text", ...}]}`.
- Tool call do assistente vira `function_call` com `call_id`, `name`,
  `arguments`.
- Resultado vira `function_call_output`.
- Consome `response.output_text.delta`,
  `response.function_call_arguments.delta`, `response.completed` e
  `response.incomplete`.
- Se `incomplete_details.reason == "max_output_tokens"`, finish reason vira
  `length`; senão `incomplete`.
- Usage: `input_tokens`, `output_tokens`, `total_tokens`,
  `input_tokens_details.cached_tokens/cache_write_tokens`.

### 6.6 Adaptador Google (Gemini)

- `systemInstruction` a partir do system prompt.
- Histórico em `contents`; tool call vira `functionCall`, resultado vira
  `functionResponse` com o **nome** da função (o Gemini não usa call id).
- Ferramentas viram `functionDeclarations` com schema limpo.
- Consome SSE em `data:`; texto vira `TextDelta`; `functionCall` vira
  `ToolCallDelta` + `DoneEvent.tool_calls`.
- Finish reasons: `STOP`, `MAX_TOKENS`, `SAFETY`, `RECITATION`, `BLOCKLIST`,
  `PROHIBITED_CONTENT`, `SPII`, `MALFORMED_FUNCTION_CALL`.
- Usage: `promptTokenCount`, `candidatesTokenCount`, `totalTokenCount`,
  `cachedContentTokenCount`, `opencode.list_cost`.

### 6.7 A assinatura de pensamento do Gemini

Este é o detalhe mais fácil de quebrar. O Gemini 4 exige que o
`thoughtSignature` devolvido junto de um `functionCall` seja **ecoado no
histórico** do turno seguinte. Sem isso:

```text
400 Function call is missing a thought_signature in functionCall parts
```

O caminho no Panda:

```text
SSE part.thoughtSignature
  → ToolCall.metadata = {"google": {"thought_signature": "..."}}
  → agent.py grava provider_meta no tool_call do assistant
  → convert_messages_for_google() reidrata part.thoughtSignature
  → sanitize_messages_for_openai() remove provider_meta antes de outros protocolos
```

O `provider_meta` é interno; nunca é enviado ao OpenAI Chat, Anthropic ou
Responses.

### 6.8 Limpeza de schema para o Google

O Gemini aceita só um subconjunto OpenAPI de JSON Schema. O cleaner remove
keywords que ele rejeita: `additionalProperties`, `$schema`, `$defs`,
`definitions`, `default`, `const`, `examples`, `exclusiveMinimum`,
`exclusiveMaximum`, `pattern`.

**Cuidado crítico:** `properties` é um mapa de nomes escolhidos pelo chamador,
não keywords. Uma ferramenta com argumento chamado `pattern` (o `grep`) deve
manter a propriedade. O cleaner trata `properties` à parte; só remove o
*keyword* `pattern`, nunca o nome da propriedade. Esse bug causou um
`400 required fields ['pattern'] are not defined` real e está coberto por teste.

### 6.9 Retries

- 429, 5xx e erro de transporte são retentáveis.
- Respeita `Retry-After` quando presente; senão backoff exponencial com jitter.
- `max_retries` padrão: 2.
- **Nunca** repete depois de emitir output para o chamador (evita duplicar
  texto/tool call).
- `ProviderError` carrega `details.retryable`; a mensagem nunca contém a chave.

### 6.10 Uso e custo

`Usage` normaliza:

```text
prompt_tokens, completion_tokens, total_tokens,
cached_tokens, cache_write_tokens, cost_usd
```

`cost_usd` vem de `usage.opencode.list_cost` quando o Go reporta. O `panda run
--json` devolve usage, `context_tokens`, `context_window` e `context_ratio`.

---

## 7. Ferramentas

O registry é o mesmo para cockpit, REPL, `run` e MCP.

| Grupo | Ferramentas | Escrita? |
|---|---|---|
| Workspace | `workspace_info`, `read_file`, `list_files`, `grep` | não |
| Validação | `validate`, `policy_check` | não |
| Estudos | `study_list`, `study_show` | não |
| Evidência | `evidence_list`, `evidence_show` | não |
| Claims | `claim_list`, `claim_show` | não |
| Números | `number_list`, `number_show` | não |
| Escrita | `write_file`, `edit_file` | **sim** |
| Processo | `run_shell` | **sim** |
| Proveniência | `session_note` | ledger |

### 7.1 Regras de path

- Todo path é resolvido dentro do workspace **antes** da policy.
- Leitura fora do workspace, paths de segredo e traversal são recusados.
- `run_shell` recebe **argv**, nunca uma string de shell; `cwd` fica dentro da
  raiz; timeout é limitado.
- `write_file` e `edit_file` verificam o conteúdo persistido depois da escrita.

### 7.2 O que ainda não existe

As ferramentas de evidência/claim/número são **read-only**. Ainda não há
`evidence_write`, `claim_write` ou `number_write`; é o próximo bloco de escopo
do P2 (ver §15).

---

## 8. Policy e aprovações

Policy é um JSON (`schema_version: 1`) com regras ordenadas. **A última regra
que casa vence.** Se nenhuma casar, vale `default` (`ask` por padrão).

Efeitos:

| Efeito | Comportamento |
|---|---|
| `allow` | permitido |
| `ask` | pede aprovação; não interativo = negado |
| `deny` | bloqueado |
| `hard_deny` | bloqueado até com `--approve` |

Hard denies incluem paths de segredo (`.env`, `*.pem`, `*.key`, `.ssh/`),
force-push, reescrita de histórico, remoção recursiva e publicação de release.

Aprovação:

- uma decisão só: **allow once**;
- não existe “lembrar” nem allow global;
- no cockpit é um modal; no REPL é um prompt;
- em `panda run` sem `--auto`, `ask` é negado e a tool retorna resultado
  bloqueado, não um loop de exceção;
- cada pedido/decisão vira `approval.request` / `approval.decision` no ledger.

`panda policy check` sai `0` só para `allow`; qualquer outro efeito sai `5`.

---

## 9. Ledger de sessão

Cada sessão é um JSONL append-only + âncora:

```text
.panda/sessions/s_20261030T120000Z_ab12cd.jsonl
.panda/sessions/s_20261030T120000Z_ab12cd.anchor.json
```

Cada registro tem:

```json
{
  "schema": "panda.session.event.v1",
  "seq": 4,
  "ts": "...",
  "session_id": "s_...",
  "type": "tool.call",
  "data": {},
  "prev": "<hash anterior>",
  "hash": "<sha256 do registro canônico sem hash>"
}
```

A âncora fixa `(seq, hash)` da cauda. Truncamento, reordenação, edição ou
reescrita de cauda são detectáveis. Âncora ausente é warning para log legado;
âncora divergente é erro.

Eventos típicos: `session.start`, `user.message`, `assistant.message`,
`tool.call`, `tool.result`, `approval.request`, `approval.decision`,
`session.end`.

`--private` mantém o texto da tarefa fora de todos os registros. Redação roda
**antes** do hash e da persistência. `panda session verify` sai `1` se qualquer
sessão falhar.

---

## 10. Workspace, configuração e credenciais

### 10.1 Descoberta da raiz

A raiz é o ancestral mais próximo que contém:

1. `.panda/config.json`, ou
2. `corpus/validation/validate.mjs`.

Sem isso, comandos que exigem workspace saem `2`. `doctor` e `status` são
read-only.

### 10.2 Layout

```text
<root>/
├── .panda/
│   ├── config.json
│   ├── policy.json
│   ├── instructions.md
│   ├── backups/
│   └── sessions/
├── corpus/
│   ├── validation/validate.mjs
│   ├── studies/INDEX.md
│   ├── evidence/evidence.jsonl
│   ├── claims/*.md
│   └── numbers.json
└── opencode.json          # só com init --opencode
```

### 10.3 Defaults

| Chave | Default |
|---|---|
| `schema_version` | `2` |
| `model` | `opencode-go/deepseek-v4.1-flash` |
| `provider.name` | `opencode-go` |
| `provider.base_url` | `https://opencode.ai/inference/go` |
| `provider.api_key_env` | `OPENCODE_API_KEY` |
| `provider.timeout_seconds` | `120` |
| `provider.context_window` | `131072` |
| `provider.max_output_tokens` | `8192` |
| `provider.temperature` | `0.2` |
| `provider.max_retries` | `2` |
| `validator` | `corpus/validation/validate.mjs` |
| `node_min_major` | `20` |
| `timeouts.validate_seconds` | `180` |
| `timeouts.run_seconds` | `null` |
| `logging.redact` | `true` |
| `logging.log_tasks` | `true` |

### 10.4 Credenciais

Precedência:

1. chave explícita passada ao provider (testes/embeddings);
2. variável de ambiente (`OPENCODE_API_KEY`);
3. cofre do usuário:
   - Windows: `%LOCALAPPDATA%\panda\credentials.json`;
   - outros: `$XDG_DATA_HOME/panda/credentials.json` ou
     `~/.local/share/panda/credentials.json`.

`PANDA_CREDENTIALS_FILE` sobrescreve o caminho (testes/portátil). O arquivo é
gravado atomicamente com modo `0600`. A chave **nunca** entra no workspace, no
ledger, no log ou na mensagem de erro.

Comandos:

```bash
panda auth set            # pede a chave sem eco
panda auth status         # mostra só provider + prefixo/sufixo mascarados
panda auth clear
```

### 10.5 Fallback de home

Se o cwd não for gravável, o cockpit usa `%LOCALAPPDATA%\panda\home` (ou
`PANDA_HOME`). Isso evita abrir o app em um diretório somente-leitura e quebrar
na primeira escrita.

---

## 11. CLI

| Comando | Comportamento |
|---|---|
| `panda` / `panda chat` | Abre o cockpit; `--plain` abre o REPL. |
| `panda status` | Workspace, provider, modelo e último resumo; read-only. |
| `panda init` | Inicializa/atualiza workspace; export OpenCode é opt-in. |
| `panda doctor` | Diagnóstico read-only; `--validate` roda o validador. |
| `panda validate` | Roda o validador canônico. |
| `panda models` | Catálogo com protocolo, callable e key state. |
| `panda run "<task>"` | Uma tarefa headless pelo loop. |
| `panda session start/list/show/verify/close` | Ledger. |
| `panda policy check/explain/show` | Policy. |
| `panda study list/show` | Registry. |
| `panda mcp serve/tools` | Servidor MCP opcional. |
| `panda auth set/status/clear` | Cofre de chaves. |
| `panda version`, `panda brand` | Versão e marca. |

`panda run` aceita:

```text
--root/-r, --model, --auto, --json, --session, --private,
--max-steps, --timeout, --dry-run
```

Exit codes:

| Código | Significado |
|---|---|
| `0` | sucesso |
| `1` | validação falhou ou check obrigatório do doctor falhou |
| `2` | uso/configuração (flag inválida, workspace ausente, JSONC, protocolo não implementado, config inválida) |
| `3` | dependência obrigatória ausente (Node, SDK MCP) |
| `4` | erro de provider (auth, rate limit, transporte, protocolo), timeout ou integridade de sessão |
| `5` | policy negou, incluindo `ask` não interativo |
| `6` | erro interno inesperado |
| `130` | interrompido com Ctrl-C |

`panda status --json` sai `0` mesmo fora de workspace; o payload carrega
`ok: false` e um `code` estável.

---

## 12. Cockpit, marca e experiência

### 12.1 Paleta

| Token | Hex |
|---|---|
| ink | `#141414` |
| black | `#2A2A2A` |
| black.hi | `#3D3D3D` |
| white | `#F2F2F2` |
| white.shadow | `#C9C9D9` |
| white.hi | `#FFFFFF` |
| green | `#2ECC71` |
| green.hi | `#58E894` |
| green.dim | `#1B7F4B` |
| amber | `#F5A623` |
| amber.dim | `#8A5A12` |

Não há vermelho. Erro é amber; sucesso é green.

### 12.2 Decisões de UX

- **Keyboard-first.** Mouse é opt-in (`PANDA_MOUSE=1`); por padrão o terminal
  fica com mouse desligado para não sequestrar seleção/cópia.
- Cockpit sobrevive a resize, Ctrl-C e restaura o modo do console ao sair.
- Fora de TTY, `--plain` é o fallback.
- Mascote é determinístico (grid 28×24, poses e frames), não é arte aleatória.
- Sidebar mostra modelo, esforço, cache, contexto, tokens e custo quando
  disponíveis.

### 12.3 Boot

O boot foi otimizado para não importar `httpx`/Textual antes da primeira
validação de modelo. Medições locais (máquina do autor, Windows):

- `panda --version`: ~1,2–1,6 s a quente;
- `panda --plain`: ~4–8 s;
- construção do cockpit: ~6–8 s.

São números de referência, não SLA.

---

## 13. MCP opcional

MCP **não** faz parte do loop do Panda. Existe para outros clientes reusarem a
superfície read-only.

- Nome: `panda`.
- Transporte: stdio por padrão; `streamable-http` em loopback
  (`127.0.0.1`, `localhost`, `::1`) em `/mcp`.
- Hosts não-loopback são recusados; não há autenticação.
- Tools: `workspace_info`, `validate`, `policy_check`, `study_list`,
  `study_show`, `session_note`.
- Resources: `panda://workspace`, `panda://studies`.
- Sem o extra `panda-harness[mcp]`, `panda mcp serve` sai `3`; o resto do CLI
  funciona.

---

## 14. Testes, CI e empacotamento

### 14.1 Suítes

| Ambiente | Interpretador | Resultado em 2026-10-30 |
|---|---|---|
| `.venv` | ARM64 nativo, Python 3.14.6 | 340 passed, 4 skipped (MCP indisponível) |
| `.venv-x64` | AMD64 emulado, Python 3.14.0 | 344 passed (inclui MCP) |

O `.venv` ARM64 não tem wheel de `cryptography` para o extra MCP; por isso o
`.venv-x64` existe. O CI cobre Python 3.12/3.13 em Ubuntu e Windows.

### 14.2 Comandos de verificação

```powershell
cd "C:\Users\Arthur Araújo\Documents\panda-harness"

.\.venv\Scripts\ruff.exe check src tests --no-cache
.\.venv\Scripts\python.exe -m compileall -q src tests
.\.venv\Scripts\python.exe -m mypy --platform linux
.\.venv\Scripts\python.exe -m mypy --platform win32
.\.venv\Scripts\python.exe -m pytest -q
.\.venv-x64\Scripts\python.exe -m pytest -q
```

### 14.3 CI

`.github/workflows/ci.yml`:

- matriz `ubuntu-latest`/`windows-latest` × Python `3.12`/`3.13`;
- `ruff check .`;
- `compileall` + `mypy` (no runner, ou seja, Linux no Ubuntu e Windows no
  Windows);
- `pytest -q`;
- job `package` com `python -m build` + `twine check`.

### 14.4 Release

`.github/workflows/release.yml` dispara em tag `v*`:

- build + `twine check`;
- upload de artifact;
- `softprops/action-gh-release` com `draft: true` e release notes geradas.

Ou seja: **a tag cria um draft**, não publica. Publicar é decisão humana.

### 14.5 Armadilha de type-check por plataforma

`atomic.py` usa `msvcrt` no Windows e `fcntl` no POSIX. A condição precisa ser
`sys.platform == "win32"`, não `os.name == "nt"`: o mypy no Linux não estreita
`os.name` e tentava checar `msvcrt`, quebrando os jobs Ubuntu. O runtime é o
mesmo; só o type-check muda. Há um teste de CI que pega isso em cada PR.

---

## 15. O que foi feito no P2 (detalhado)

### 15.1 Objetivo

Destravar **todos** os 38 modelos do catálogo, implementando os dois protocolos
que faltavam: Responses (GPT/Grok/Muse) e Google (Gemini).

### 15.2 Adaptador Responses

- Conversão de histórico OpenAI → itens `input` (`input_text`,
  `function_call`, `function_call_output`).
- `instructions` para system.
- Conversão de tools OpenAI → `{type: "function", name, description,
  parameters}`.
- Streaming: texto, deltas de argumentos JSON, `output_item.added/done`,
  `response.completed/incomplete`.
- Usage e custo.
- Erros `response.failed`/`error` falham fechado.

### 15.3 Adaptador Google

- `contents` + `systemInstruction`.
- `functionDeclarations` com schema limpo.
- `functionCall`/`functionResponse` no histórico, com nome da função.
- Streaming SSE, finish reasons, usage.
- Preservação de `thoughtSignature` (ver §6.7).
- `MALFORMED_FUNCTION_CALL` vira erro claro, não tool call inválida.

### 15.4 Correções reais

1. **Schema cleaner × propriedade `pattern`** — o cleaner removia a propriedade
   `pattern` do `grep`, causando `400 required fields ['pattern'] are not
   defined`. Agora `properties` é tratado como mapa de nomes.
2. **Gemini STOP com tool call** — o Gemini reporta `finishReason: STOP` mesmo
   devolvendo `functionCall`; o adaptador mapeia para `tool_calls` quando há
   chamadas.
3. **Assinatura ausente** — sem ecoar `thoughtSignature`, o turno 2 retorna
   `400`. O metadado agora viaja pelo histórico e é removido antes de outros
   protocolos.
4. **Type-check POSIX** — `os.name` → `sys.platform` em `atomic.py`; CI Ubuntu
   voltou a ficar verde.

### 15.5 Evidência real (2026-10-29/30)

- Dois turnos com tool call: GPT-5.6, GPT-6, Grok-4.7 e Gemini-4 devolveram
  tool call e depois resposta; Muse-1.3 devolveu tool call nos dois turnos.
- Loop real do agente:
  - Gemini-4: 2 steps, 1 tool call, custo `0.009864`;
  - GPT-6: 2 steps, 1 tool call, custo `0.00027337`.
- `panda models --json`: catálogo vivo 28/28 callable/ready; snapshot 38/38
  callable.
- Suítes: 340 passed/4 skipped (nativa) e 344 passed (x64).
- `ruff`, `compileall`, `mypy` limpos.
- CI `231e48f`: 4 jobs de teste + build, todos verdes.
- Draft `v0.2.0a4`: wheel 121.760 bytes, sdist 174.870 bytes.

### 15.6 Documentação atualizada

- `README.md`: os quatro protocolos, sem “refused”.
- `docs/ARCHITECTURE.md`: rotas, adaptadores, assinatura, cleaner.
- `docs/CONTRACT.md`: tabela de protocolos, `callable`, fora de escopo.
- `CHANGELOG.md`: seções `0.2.0a3` e `0.2.0a4`.
- `docs/DESIGN.md`: banner da versão.
- `tests/`: cobertura nova de Responses, Google, usage, histórico, assinatura,
  propriedade `pattern`, metadado no agente e contagem de modelos.

---

## 16. O que falta

### 16.1 P2 restante (declarado, não iniciado)

1. **Ferramentas de escrita de evidência/claim/número.** Hoje só existe
   `*_list`/`*_show`. Falta escrever com schema, validação e ledger.
2. **Integração BioMCP.** O ambiente do autor tem BioMCP (PubMed, ClinVar,
   gnomAD, GWAS, trials), mas o Panda ainda não expõe isso como tools
   read-only com rastreabilidade.
3. **Métricas de contexto/custo na UI.** O `run --json` já devolve; falta a
   leitura no cockpit (sidebar/telemetria) e possivelmente budget por turno.

### 16.2 Dívidas e riscos conhecidos

| Item | Risco | Nota |
|---|---|---|
| Draft `v0.2.0a3` obsoleto | confusão | A tag existe e o draft tem artefatos sem o fix de type-check; `a4` é o release atual. Apagar o draft `a3` exige aprovação. |
| Catálogo vivo ≠ snapshot | modelo “sumido” | O Go tinha 28 modelos em 2026-10-30; o snapshot tem 38. `panda models` mostra o vivo; testes usam o snapshot. |
| TUI não revalidada após P2 | regressão visual | A última validação manual do cockpit é anterior aos adaptadores novos. Vale um smoke visual. |
| Sem eval de qualidade | regressão silenciosa | Não há tarefas de eval; a qualidade do tool calling por protocolo não é medida. |
| Publicação no PyPI | distribuição | O pacote é instalável do fonte; não está no PyPI. |
| Release só em draft | distribuição | Nenhum release foi publicado; todos são drafts. |
| Sem sandbox de SO | segurança | A garantia é policy + resolução de path; não há container/VM. |
| `run_shell` em `panda run --auto` | risco operacional | `--auto` aprova `ask`; use com consciência. |
| Modelos “free” | custo/limite | `beam-free` etc. podem ter limites voláteis. |

### 16.3 Fora de escopo da v0.2 (contrato)

- fallback de provider/modelo, dashboards de token, otimização de custo;
- modo multi-usuário/servidor remoto/autenticação/tenancy;
- GitHub App, commits/pushes/releases automáticos;
- sandbox além de policy/path;
- ferramentas de literatura/biomedicina (BioMCP);
- interpretação clínica ou conselho médico.

---

## 17. Sugestões para o próximo agente

Ordem sugerida, do maior retorno para o menor:

1. **Smoke visual do cockpit pós-P2** com um modelo de cada protocolo, em
   terminal real, incluindo resize e Ctrl-C.
2. **Ferramentas de escrita de evidência/claim/número**, com schema, policy,
   validação e ledger — é o buraco funcional mais óbvio do P2.
3. **Eval mínimo de tool calling** por protocolo (fixtures gravadas + chamadas
   reais baratas), para detectar regressão de adaptador.
4. **BioMCP read-only** como tools com fonte/IDs e sem conselho clínico.
5. **Budget de contexto/custo** por turno e por sessão, com aviso no cockpit.
6. **Publicar `v0.2.0a4`** depois do smoke visual e apagar o draft `a3`.
7. **PyPI** (quando o alpha estabilizar) e `pipx install panda-harness`.

Regras de ouro para mexer:

- Um bug real vira teste de regressão antes de virar “consertado”.
- Não “conserte” teste mudando a expectativa sem provar que ela estava errada.
- Não faça chamada real ao provider em teste de unidade; use
  `httpx.MockTransport`.
- Se for rodar chamada real, avise o custo aproximado e mantenha no mínimo.
- Mudou comportamento público? Atualize `CONTRACT.md`, `README.md`,
  `CHANGELOG.md` e os testes no mesmo commit.
- `mypy --platform linux` **e** `--platform win32`; o CI cobre os dois, mas
  localmente o Windows só vê um.

---

## 18. Ambiente atual do autor (OpenCode, framework, agentes)

Esta seção é sobre **onde o Panda é desenvolvido**, não sobre o runtime do
Panda. O Panda não depende de nada disso para rodar.

### 18.1 OpenCode V2 e framework v9.3

| Item | Valor |
|---|---|
| Harness do operador | OpenCode V2 |
| Framework | Vertexion Agent System / FCC **v9.3** |
| Agentes do framework | **16** (Friday + 5 leads + 2 especialistas + 6 verificadores + scenario-forge + wall-e) |
| Entrada padrão | `friday` |
| Primary autônomo solo | `wall-e` |
| Steps | leads/verificadores 80; especialistas (`lito`, `scenario-forge`, `van-gogh`) 120; `wall-e` 500 |
| Fonte de verdade | `~/.agents/` |
| Executável | `~/.config/opencode/agents/` (gerado, não editar à mão) |
| Governança | `~/.config/opencode/opencode.jsonc` |
| Ponteiros | `~/.config/opencode/AGENTS.md` |
| Compilador | `~/.agents/tools/compile-opencode-agents.mjs` |
| Espelho operacional | <https://github.com/BlackYuriJDU/opencode-fcc> (privado) |
| Framework público | <https://github.com/BlackYuriJDU/framework-fcc> (público) |
| Plano | `Documents/PLANO-FRAMEWORK-AGENTES-V9.md` |
| Estado | `~/.agents/STATE.md` |
| Capacidades | `~/.agents/CAPABILITIES.md` (gerado; não editar) |

Os 16 agentes do framework:

- **Orquestração:** `friday`.
- **Autônomo solo:** `wall-e`.
- **Leads:** `dev-lead`, `financas-lead`, `juridico-lead`, `marketing-lead`,
  `operacoes-lead`.
- **Especialistas:** `lito` (biologia/evidência), `van-gogh` (vídeo/motion).
- **Verificadores:** `control-approval-preparer`, `control-auditor`,
  `control-evaluator`, `control-evidence-ledger`, `loop-verifier`,
  `prompt-evaluator`.
- **Cenários:** `scenario-forge`.

O `CAPABILITIES.md` lista **27 agentes carregados** porque conta também os
built-ins do OpenCode (`build`, `plan`, `compaction`, `summary`, `title`,
`explore`, `general`) e os auxiliares de memória (`opencode-memory-*`). O
framework v9.3 propriamente dito são 16.

### 18.2 Regras do framework que importam para o Panda

- `friday` recebe o pedido, abre contrato, roteia por domínio e manda um irmão
  verificar. Builder nunca é evaluator.
- Verificadores têm `edit deny *` e o gate de shell bloqueia escrita.
- Comandos: `/orq`, `/orq-all`, `/autoloop`, `/mem`, `/checkpoint`, `/health`,
  `/manha`, `/retro`.
- Aprovação explícita para deploy, push, migration remota, gasto, dados reais e
  produção.
- Evidência antes de conclusão: arquivo:linha, output, URL.
- Cirurgia, não amputação: a menor alteração que resolve.
- Tarefa não trivial termina com lição em `mistakes.md`,
  `successful-patterns.md` ou `decisions.md`.
- Build/teste em primeiro plano com exit code; background só com justificativa
  (a telemetria marca `bg_suspect`).
- Commit cirúrgico: `git add` por caminho, nunca `-A`; conferir branch/HEAD.
- Nunca ler/exibir/registrar `.env`, tokens ou segredos.
- Não usar Roo Code, Continue ou Gemini CLI como base de harness.
- Não adotar swarm/A2A, vector DB, compactação opaca ou autonomia plena.
- Um flagship + micro-frentes; multiplicar MVPs paralelos é anti-padrão.

### 18.3 Memória

- Standing: `~/.agents/memory/general/MEMORY.md` (injetado em toda sessão;
  curado, não escrever direto).
- Escopos automáticos: `auto/` (preferências/estilo) e
  `projects/<repo>/` (stack/decisões).
- Promoção para a memória curada é manual, com evidência.
- Erros passados: `~/.agents/memory/general/mistakes.md`.
- Falsos positivos: `false-positives.md`.
- Padrões que funcionaram: `successful-patterns.md`.
- Decisões: `decisions.md`.

### 18.4 Shell e máquina

- Windows nativo; shell padrão **pwsh 7.6.8** em
  `~/Apps/PowerShell/7.6.8/pwsh.exe`.
- Nunca apontar `shell` para `WindowsApps\pwsh.exe`: é reparse point e retorna
  `EACCES` em todas as sessões.
- Fallback Windows PowerShell 5.1 **não tem** `Get-FileHash` nesta máquina.
- WSL só para consulta; projeto novo sempre no Windows nativo.
- Fuso: America/Recife (UTC-3).

### 18.5 MCPs disponíveis no OpenCode

`appmax`, `appmax-docs`, `biomcp`, `composio`, `github`, `maestro`,
`supabase`.

O Panda **não** usa esses MCPs no runtime; eles são ferramentas do operador.
O `panda mcp serve` é o caminho inverso: o Panda se expõe para outros clientes.

### 18.6 Portfólio

| Nome | Estado |
|---|---|
| **ZapMenu** | produção (`zapmenu.org`) — cardápio digital por QR |
| **AppMax** | gateway de pagamento (PIX/cartão) |
| **Projeto 2** | **indefinido** — não assumir nome, stack, escopo ou prazo |
| **DCJ - Lito** | corpus de biologia/evidência; **não modificar sem pedido explícito** |

O Panda nasceu para o DCJ/Lito, mas o núcleo é genérico: qualquer corpus com
`corpus/validation/validate.mjs` e `corpus/studies/INDEX.md` serve.

---

## 19. Como rodar e reproduzir

### 19.1 Do zero

```powershell
git clone https://github.com/BlackYuriJDU/panda-harness.git
cd panda-harness
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,mcp]"
```

No Windows ARM64 do autor, o `.venv` nativo não instala `cryptography` do extra
MCP. Solução usada: `.venv` ARM64 para o dia a dia e `.venv-x64` (Python AMD64
emulado) para a suíte completa.

### 19.2 Chave

```powershell
panda auth set       # grava no cofre do usuário
panda auth status    # confere sem imprimir a chave
```

Ou:

```powershell
$env:OPENCODE_API_KEY = "<chave>"
```

Nunca commitar a chave, nunca colar em issue/chat/log.

### 19.3 Workspace

```powershell
panda init --root C:\caminho\do\corpus --model opencode-go/deepseek-v4.1-flash
panda doctor --root C:\caminho\do\corpus
panda run "leia o README e resuma" --root C:\caminho\do\corpus --dry-run
panda run "leia o README e resuma" --root C:\caminho\do\corpus
```

Sem validador ainda:

```powershell
panda init --root C:\tmp\teste --allow-missing-validator
```

### 19.4 Cockpit

```powershell
panda
panda --plain        # REPL, sem TUI
```

### 19.5 Release (somente com aprovação)

```powershell
# bump version.py + pyproject.toml + docs
git add <caminhos>
git commit -m "chore(release): 0.2.0aN"
git push origin main
# espere o CI do commit ficar verde antes de taguear
gh run list --workflow ci.yml --limit 3
git tag -a v0.2.0aN -m "Panda Harness 0.2.0aN"
git push origin v0.2.0aN
gh release view v0.2.0aN --json isDraft,assets
```

O workflow cria o draft. Publicar (`gh release edit ... --draft=false`) é ação
externa e exige aprovação.

---

## 20. Decisões de arquitetura e por quê

| Decisão | Motivo |
|---|---|
| Provider direto, sem OpenCode CLI | O harness precisa ser dono do loop, das tools e do ledger; depender do CLI tornava o comportamento opaco. |
| Quatro adaptadores, um só stream de eventos | O agente não deve saber qual protocolo o modelo fala. |
| `provider_meta` no tool call | Único lugar que sobrevive ao histórico sem poluir o schema público. |
| `thoughtSignature` removido antes de outros protocolos | Evita 400 em OpenAI/Anthropic e mantém o histórico limpo. |
| Policy com última regra vencendo | Permite defaults amplos + exceções restritivas no fim, sem ordem frágil. |
| `ask` = deny fora de interativo | Silêncio nunca vira consentimento. |
| Path resolvido antes da policy | Fecha traversal e “empréstimo” de regra. |
| Validador delegado | Duas implementações divergem; o corpus é a fonte de verdade. |
| Ledger com hash chain + âncora | Detecta edição/truncamento sem servidor. |
| Redação antes do hash | Segredo não entra nem no hash. |
| Credencial no cofre do usuário | Workspace não é lugar de segredo; env não é durável. |
| Mouse off por padrão | Terminal é teclado; mouse tracking quebra seleção/cópia. |
| MCP opcional | O runtime não deve pagar o custo de uma dependência que pode faltar. |
| Sem fallback de modelo | Fallback silencioso esconde erro e mistura proveniência. |

---

## 21. Glossário

- **Corpus:** árvore de pesquisa com validador canônico e estudos.
- **Workspace:** raiz descoberta por `.panda/config.json` ou pelo validador.
- **Policy:** regras de ação/recurso com efeitos.
- **Hard deny:** bloqueio que nem `--approve` fura.
- **Ask:** aprovação humana; negada se não houver humano.
- **Ledger:** JSONL encadeado por SHA-256 com âncora de cauda.
- **Anchor:** arquivo que fixa `(seq, hash)` da cauda.
- **Provider:** OpenCode Go.
- **Protocolo:** OpenAI Chat, Anthropic Messages, Responses ou Google.
- **Adapter:** tradutor entre o protocolo e os eventos internos.
- **`provider_meta`:** metadado interno no tool call (ex.: assinatura Gemini).
- **Tool call:** pedido do modelo para executar uma ferramenta.
- **Step:** uma volta do loop (provider → tools → provider).
- **Draft release:** release criado pelo workflow, não publicado.
- **ARM64/x64:** duas venvs do autor; a x64 roda o extra MCP.

---

## 22. Links

- Repositório: <https://github.com/BlackYuriJDU/panda-harness>
- Contrato: <https://github.com/BlackYuriJDU/panda-harness/blob/main/docs/CONTRACT.md>
- Arquitetura: <https://github.com/BlackYuriJDU/panda-harness/blob/main/docs/ARCHITECTURE.md>
- Design: <https://github.com/BlackYuriJDU/panda-harness/blob/main/docs/DESIGN.md>
- Issues: <https://github.com/BlackYuriJDU/panda-harness/issues>
- Segurança: <https://github.com/BlackYuriJDU/panda-harness/security/advisories/new>
- Releases: <https://github.com/BlackYuriJDU/panda-harness/releases>
- Framework operacional (privado): <https://github.com/BlackYuriJDU/opencode-fcc>
- Framework público: <https://github.com/BlackYuriJDU/framework-fcc>
- OpenCode Go: <https://opencode.ai/inference/go>
- BioMCP (contexto do autor): MCP local `biomcp`
- Prompt para o projeto do Claude: [`CLAUDE-PROJECT-INSTRUCTIONS.md`](CLAUDE-PROJECT-INSTRUCTIONS.md)

---

## 23. Regra final

Se você é um agente lendo isto para trabalhar no Panda: **não confie neste
documento como prova**. Ele é um mapa. A prova está no código, nos testes, no
`git log` e no output dos comandos. Quando este texto e o repositório
divergirem, o repositório vence — e a divergência deve ser corrigida aqui.
