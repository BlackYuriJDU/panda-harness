# Estudo dirigido — harnesses e crates Rust (R1, plano v5)

> **Escopo:** R1 da Trilha R do `PLAN-V5.md` — estudo somente leitura, sem código copiado.
> **Objetivo do goal:** binário Rust único, boot curto, RSS baixo, sem venv, paridade
> fail-closed com o oráculo Python; custo por token continua sendo o dominante e **não**
> é reduzido por Rust.
> **Data da coleta:** 2026-12-07.
> **Regra deste documento:** nenhuma afirmação vem de memória. O que não pôde ser
> confirmado em página pública está marcado `UNVERIFIED`. Números de performance
> publicados pelos próprios projetos estão marcados como **claim do fornecedor** e não
> foram reproduzidos.

---

## Como a verificação foi feita

| Camada | Fonte usada | Critério |
|---|---|---|
| Repositórios | GitHub REST via `gh api` (`repos/{owner}/{repo}`, `/readme`, `/license`, `/releases/latest`) | URL resolve, licença detectada e README presente |
| Crates | `crates.io/api/v1/crates/{crate}` | versão estável (`max_stable_version`), licença do release, MSRV, downloads |
| Docs | `https://docs.rs/{crate}/latest/` | HTTP 200 para todos os 11 crates |
| Código | não lido em profundidade | nenhuma linha copiada; decisões são arquiteturais |

**Definições**

- **VERIFICADO** — a página/repositório existe e o fato citado aparece nela.
- **CLAIM DO FORNECEDOR** — número publicado pelo próprio projeto, sem reprodução independente.
- **UNVERIFIED** — não foi possível confirmar na fonte primária.
- **Adotar / Evitar / Adiar** — decisão sobre a *ideia ou arquitetura*, nunca sobre copiar código.

**Filtro aplicado a toda decisão:** eficiente em PC fraco, rápido, barato, forte.
Se a justificativa não liga a uma dessas quatro, a dependência não entra.

---

## 1. Harnesses

### 1.1 goose

| Campo | Valor |
|---|---|
| Repositório | https://github.com/aaif-goose/goose |
| Licença | **Apache-2.0** (GitHub API + badge do README) |
| Release | `v1.62.0` (2026-12-04) |
| Linguagem / tração | Rust; ~57,4 mil estrelas |
| Observação de URL | `github.com/block/goose` **redireciona** para `aaif-goose/goose`; o README situa o goose na Agentic AI Foundation (Linux Foundation) |

**O que resolve bem (verificado no README).** O projeto separa o *runtime* do produto:
`oi-kit` é a biblioteca Rust reutilizável — máquina de estados, operações, tools,
providers e gestão de contexto — enquanto o goose é o agente completo. O app fornece
interface, políticas e storage; o runtime retoma de estado persistido e roda em
aplicações nativas, servidores e WebAssembly. O agente também pode ser embutido por
ACP (`goose acp`), e tools entram por MCP.

**O que NÃO copiar (avaliação).**
- A API do `oi-kit` está **alpha** por declaração do próprio README; acoplar o Panda a
  ela cedo demais transfere o risco de churn para o rewrite.
- A amplitude de 85+ providers e o app desktop são superfície que o Panda não precisa:
  o goal é 4 protocolos já definidos.
- MCP como centro do runtime. No Panda, MCP é opcional e o runtime não depende dele
  (README do Panda); a arquitetura do goose inverte essa relação.

**Lição acionável.** Separar três camadas — `runtime` (lib), `produto` (CLI/TUI) e
`transporte` (ACP/MCP) — com a máquina de estados e a conversa persistida na base. É
exatamente o que torna o shadow mode do R3 viável: a mesma entrada pode ser dirigida
pelo runtime Rust ou pelo oráculo Python, e o estado restaureável permite diff por
camada.

**Decisão:** **adotar** a separação runtime × produto × transporte; **evitar** o código
e a API alpha do `oi-kit`.

---

### 1.2 openhuman

| Campo | Valor |
|---|---|
| Repositório | https://github.com/tinyhumansai/openhuman |
| Licença | **GPL-3.0** (confirmada no arquivo `LICENSE` e na API) |
| Release | `v0.64.15` (2026-10-09) |
| Linguagem / tração | Rust; ~43 mil estrelas; README declara **early beta** |

**O que resolve bem (verificado no README).** É o projeto que trata eficiência de frota
como problema de arquitetura, não de hardware: compressão de resultados de tool antes
de o modelo ler (baseada em Recursive Language Models), busca de tool por um modelo
pequeno em vez de despejar o catálogo inteiro, módulos carregados sob demanda em um
barramento Rust único, e memória com orçamento de tokens e citações. Também é
embutível como biblioteca Rust.

**O que NÃO copiar.**
- **Licença GPL-3.0.** O Panda é MIT (`LICENSE`, `pyproject.toml`). Copiar código
  contaminaria a distribuição; ideias e contratos podem ser reestudados, código não.
- Estado **early beta** e produto desktop orientado a frota de 500 agentes — escala que
  o Panda não tem e não precisa.
- Compressão que altera a entrada do modelo sem trilha observável. Isso quebraria a
  paridade de tokens do R4 de forma silenciosa.

**Lição acionável.** A única alavanca real de custo é reduzir o que entra no contexto
antes da chamada, com orçamento explícito e citação do que foi mantido. Se o Panda
adotar qualquer compressão, ela precisa ser determinística, versionada e comparável
no golden corpus — nunca um comportamento implícito do runtime.

**Decisão:** **adiar**; adotar somente o conceito de orçamento de contexto, depois do
R4 e com flag desligada por padrão.

---

### 1.3 jcode

| Campo | Valor |
|---|---|
| Repositório | https://github.com/1jehuang/jcode |
| Licença | **MIT** (GitHub API) |
| Release | `v1.4.0` (2026-12-02) |
| Linguagem / tração | Rust; ~22,4 mil estrelas |

**O que resolve bem (verificado no README).** Mede o que importa para PC fraco por
sessão, não só no boot: ~71 MB na primeira sessão e ~3,3 MB por sessão headless
adicional; 19,1 ms até o primeiro input (10 execuções). Tem instalador Windows
x64/ARM64 auto-detectado, retomada de sessão e um servidor que coordena agentes no
mesmo repositório, avisando quando um arquivo muda sob outro agente.

**O que NÃO copiar (avaliação).**
- Swarm autônomo e colaboração multi-agente automática: o Panda é um agente com escopo
  e aprovação; coordenação implícita entre agentes contradiz o fail-closed.
- `self dev`: o agente edita, compila, recarrega o próprio binário e continua. É poder
  sem fronteira de escrita — o oposto do modelo de policy do Panda.
- Números de RAM/tempo são **claim do fornecedor**; servem como baseline a reproduzir,
  não como fato.

**Lição acionável.** RSS é dominado pela arquitetura de processo (o que é carregado por
sessão), não pela linguagem. O R2 deve medir **custo marginal de sessão adicional**,
além de boot e RSS inicial; é essa métrica que decide se o runtime Rust cabe no PC
fraco quando o usuário abre mais de uma tarefa.

**Decisão:** **adotar** o formato de medição como baseline; **evitar** swarm e self-dev.

---

### 1.4 ante

| Campo | Valor |
|---|---|
| Repositório | https://github.com/AntigmaLabs/ante |
| Licença | **Apache-2.0** (GitHub API) |
| Release | `v0.4.3` (2026-12-07) |
| Linguagem / tração | Rust; ~2,1 mil estrelas |

**O que resolve bem (verificado no README).** É o formato de produto mais próximo do
Panda: um binário Rust de ~15 MB comprimido (34,1 MiB descomprimido), sem dependência
de runtime, com `grep` e `git` embutidos no mesmo processo em vez de shells externos.
Oferece saída JSONL headless com retomada de sessão, escopo estrito de tools, ACP e SDK
para embutir o runtime, além de inferência local opcional.

**O que NÃO copiar.**
- O engine de inferência local (GGUF/candle) e o download automático de modelos: é uma
  segunda responsabilidade pesada, sem relação com paridade fail-closed.
- Integrações Gateway (Slack/Discord), ACP e `/term` com dependência de `tmux`: cada
  uma adiciona superfície e uma forma de o agente escapar do escopo.
- A busca por benchmark Terminal-Bench como north star. O norte do Panda é paridade
  comportamental com o oráculo, não colocação em leaderboard.

**Lição acionável.** Embutir primitivas (grep, git, leitura de arquivo) elimina
processos filhos e latência — mas cobra em tamanho de binário e em superfície de
manutenção. O R2 deve medir o custo de cada primitiva embutida antes de decidir quais
migram; o default é manter o comportamento do oráculo, não reimplementar tudo.

**Decisão:** **adotar** binário único + JSONL headless + tools escopadas; **evitar**
inferência local e integrações.

---

### 1.5 thClaws

| Campo | Valor |
|---|---|
| Repositório | https://github.com/thClaws/thClaws |
| Licença | **Apache-2.0** no arquivo `LICENSE` (API confirma). O badge do README diz `MIT OR Apache-2.0` — **divergência registrada** |
| Release | `v0.159.0` (2026-12-02) |
| Linguagem / tração | Rust; ~1,3 mil estrelas; README declara 100+ releases públicas |

**O que resolve bem (verificado no README).** Um único binário serve GUI, CLI, headless
e web. Cada agente vive em sua própria pasta (`.thclaws/bots/<name>/`) com sessões,
memória, settings e perfil de browser isolados; um agente não lê a pasta do outro. O
ponto mais relevante para o Panda: **confinamento de shell em nível de SO** — Seatbelt
no macOS, Landlock no Linux, bubblewrap como fallback — além de policy assinada e
trilha de auditoria sem payload.

**O que NÃO copiar (avaliação).**
- Dispersão de features: Media Studio, Movie Maker, browser automation, marketplace,
  até 8 agentes simultâneos, releases semanais. Nada disso serve ao goal e cada item
  aumenta o custo de manutenção do binário.
- A migração automática do workspace para `.thclaws/bots/`: mudar o layout do projeto
  do usuário como efeito de upgrade é um risco que o Panda não deve assumir.
- A licença precisa ser esclarecida antes de qualquer contribuição: o arquivo diz
  Apache-2.0, o badge promete dupla MIT/Apache.

**Lição acionável.** Policy de caminho não contém um shell: um comando ofuscado ainda
pode escrever fora do workspace. Confinamento de SO + auditoria sem payload é o
complemento natural do fail-closed — mas é endurecimento pós-paridade, não requisito
do spike.

**Decisão:** **adotar** a ideia de confinamento e auditoria; **evitar** o escopo e
resolver a licença antes de reutilizar qualquer coisa.

---

### 1.6 Quadro comparativo

| Repo | Licença | Lição | Decisão |
|---|---|---|---|
| [aaif-goose/goose](https://github.com/aaif-goose/goose) | Apache-2.0 | Runtime como lib, estado persistido, transporte separado (ACP/MCP) | **Adotar** arquitetura; evitar API alpha |
| [tinyhumansai/openhuman](https://github.com/tinyhumansai/openhuman) | GPL-3.0 | Orçamento de contexto é a alavanca de custo; precisa ser determinístico | **Adiar**; ideia só pós-R4 |
| [1jehuang/jcode](https://github.com/1jehuang/jcode) | MIT | Medir custo marginal por sessão, não só boot | **Adotar** baseline de medição; evitar swarm/self-dev |
| [AntigmaLabs/ante](https://github.com/AntigmaLabs/ante) | Apache-2.0 | Binário único, JSONL headless, primitivas embutidas | **Adotar** formato; evitar inferência local |
| [thClaws/thClaws](https://github.com/thClaws/thClaws) | Apache-2.0 (badge diverge) | Confinamento de SO + auditoria sem payload | **Adotar** ideia; evitar escopo |

---

## 2. Crates

Versões, licenças e MSRV vêm do release estável retornado pelo crates.io em 2026-12-07.
"Downloads" é o acumulado reportado pela API, usado só como sinal de maturidade.

| Crate | Versão estável | Licença | MSRV | Downloads | Papel no Panda | Decisão |
|---|---|---|---|---|---|---|
| `clap` | 4.6.10 | MIT OR Apache-2.0 | 1.85 | 1,44 bi | CLI/exit codes | **Adotar** |
| `rmcp` | 3.12.1 | Apache-2.0 | 1.88 | 60,8 mi | MCP server | **Adotar** com pin e feature |
| `ratatui` | 0.30.2 | MIT | 1.88.0 | 80,0 mi | TUI (paridade do cockpit) | **Adotar** no R-E |
| `crossterm` | 0.29.0 | MIT | 1.63.0 | 252,4 mi | Backend do ratatui | **Adotar** indiretamente |
| `reqwest` | 0.13.5 | MIT OR Apache-2.0 | 1.85.0 | 1,01 bi | HTTP/SSE dos 4 protocolos | **Adotar** |
| `rustls` | 0.23.48 | Apache-2.0 OR ISC OR MIT | 1.71 | 1,23 bi | TLS puro Rust | **Adotar** via reqwest |
| `serde` | 1.0.229 | MIT OR Apache-2.0 | 1.56 | 1,87 bi | Config, JSONL, ledger | **Adotar** |
| `tokio` | 1.54.1 | MIT | 1.85 | 1,31 bi | Runtime async | **Adotar** minimal |
| `sha2` | 0.11.3 | MIT OR Apache-2.0 | 1.88 | 1,38 bi | Hash chain da sessão | **Adotar** com pin |
| `thiserror` | 2.0.21 | MIT OR Apache-2.0 | 1.77 | 2,05 bi | Erros tipados por camada | **Adotar** |
| `tracing` | 0.1.44 | MIT | 1.65.0 | 1,16 bi | Logs estruturados | **Adotar** |

**Piso de toolchain observado:** o maior MSRV da lista é **1.88** (`rmcp`, `ratatui`,
`sha2`). Fixar 1.88+ no CI evita surpresa de compilação por camada.

### 2.1 CLI e erros

- **`clap` (4.6.10, MIT/Apache-2.0, 1,44 bi downloads).** É o parser de CLI padrão do
  ecossistema, com derive e validação de argumentos. O Panda precisa reproduzir
  comandos, help e **exit codes** do oráculo Python; `clap` dá isso sem inventar parser.
  Custo: features default puxam cor/sugestões — no binário final, compilar com o
  conjunto mínimo que ainda preserva o help.
- **`thiserror` (2.0.21, MIT/Apache-2.0, 2,05 bi).** Erros tipados por camada
  (session, policy, tool, provider) são o que permite ao CLI mapear falha em exit code
  sem string matching. É a peça que mantém a paridade de erro observável. Preferir a
  `anyhow` no núcleo; `anyhow` pode ficar na borda, se necessário.
- **Companheiro verificado:** `serde_json` 1.0.157 (MIT/Apache-2.0, 1,78 bi) — JSONL de
  sessão, config e ledger. Não é opcional.

### 2.2 TUI

- **`ratatui` (0.30.2, MIT, 80,0 mi).** É a biblioteca de TUI madura do ecossistema e o
  alvo declarado do plano. Está em 0.30, pré-1.0: breaking changes são esperados; pin
  exato e atualização deliberada. Só entra quando a camada CLI já tiver paridade — a TUI
  é a última superfície, não a primeira.
- **`crossterm` (0.29.0, MIT, 252,4 mi).** Backend de terminal usado pelo ratatui.
  **Observação:** o último release no crates.io é de 2025-04-05, embora o repositório
  tenha atividade em 2026-12-01 — cadência de release lenta. Decisão: usar como backend
  do ratatui, sem depender da API diretamente; assim o custo de uma eventual troca de
  backend fica contido.

### 2.3 Rede e TLS

- **`reqwest` (0.13.5, MIT/Apache-2.0, 1,01 bi).** Cliente HTTP com streaming, necessário
  para SSE dos quatro protocolos (OpenAI-compatible, Anthropic, Responses, Gemini). É a
  maior fonte de árvore de dependências do conjunto. Regra: `default-features = false`,
  habilitar só o necessário e `rustls-tls`. Sem `native-tls`.
- **`rustls` (0.23.48, Apache-2.0/ISC/MIT, 1,23 bi).** TLS puro Rust, sem OpenSSL
  nativo. No Windows/ARM64 do usuário isso elimina uma classe inteira de falha de
  instalação e de cross-compile. Não usar a API direta: entra como feature do `reqwest`.
- **`tokio` (1.54.1, MIT, 1,31 bi).** Runtime async exigido pelo `reqwest`. O ponto de
  controle é o conjunto de features: `rt-multi-thread`, `macros`, `net`, `time`,
  `io-util`, `process`, `signal` cobrem o loop e as tools; `full` infla binário e tempo
  de compilação sem ganho. Medir no R2.

### 2.4 Dados e ledger

- **`serde` (1.0.229, MIT/Apache-2.0, 1,87 bi).** Base de config, sessão JSONL,
  `evidence.jsonl` e `numbers.json`. O custo é tempo de compilação dos derives; o
  benefício é que o contrato de formato do R0 vira tipo, não convenção. Adotar com
  `derive` e sem features exóticas.
- **`sha2` (0.11.3, MIT/Apache-2.0, 1,38 bi).** Hash chain da sessão com âncora de
  cauda. A linha 0.11 é uma quebra recente (publicada 2026-11-30); pin exato e teste
  vetorial contra o oráculo Python são obrigatórios — o hash precisa bater byte a byte.
  Alternativa considerada e descartada por ora: `blake3` (mais rápido, mas muda o
  formato do ledger e portanto a paridade).

### 2.5 MCP

- **`rmcp` (3.12.1, Apache-2.0, 60,8 mi).** SDK oficial Rust do Model Context Protocol,
  necessário para o `panda mcp serve`. É a dependência de maior risco de churn: linha
  3.x, pré-1.0, release em 2026-12-02. Decisão: **feature-gated** (`mcp`), pin exato, e
  contrato de tools coberto por teste de integração. O runtime principal não importa
  `rmcp`; só o subcomando MCP. Isso preserva o requisito do README de que o runtime não
  depende de MCP e evita pagar o custo no binário base.

### 2.6 Observabilidade

- **`tracing` (0.1.44, MIT, 1,16 bi).** Logs estruturados por span, com campos, em vez
  de strings. É o que permite comparar a execução Rust com o oráculo por evento, e não
  por stdout difuso. **Companheiro verificado:** `tracing-subscriber` 0.3.23 (MIT,
  819,8 mi) para o subscriber; não confundir com `log`.

### 2.7 O que ficou de fora, e por quê

| Crate/ideia | Motivo da exclusão |
|---|---|
| `native-tls` / OpenSSL | Dependência nativa no Windows/ARM64; `rustls` resolve sem sistema |
| `anyhow` no núcleo | Apaga a distinção de erro que o CLI precisa mapear em exit code |
| `blake3` no ledger | Mais rápido, porém muda o hash e quebra paridade com o oráculo |
| Engine de inferência local (candle/GGUF) | Segunda responsabilidade; não serve ao goal |
| Orquestração multi-agente | Contradiz o modelo de um agente com escopo e aprovação |
| `log` + `env_logger` | `tracing` já cobre e adiciona spans estruturados |

---

## 3. Ordem de adoção sugerida

| Fase | Crates | Justificativa ligada ao goal |
|---|---|---|
| **R2 (spike)** | `clap`, `serde`, `serde_json`, `tokio` (mínimo), `reqwest` + `rustls`, `sha2`, `thiserror`, `tracing` + `tracing-subscriber` | Prova boot < 50 ms, RSS < 40 MB, SSE dos 4 protocolos, JSONL com hash chain. É o conjunto mínimo que já exercita o contrato inteiro |
| **R3 (camadas)** | os mesmos, sem novidade | Cada camada em shadow mode; dependência nova só se a camada exigir |
| **R-E (CLI/TUI)** | `ratatui` + `crossterm` | TUI é superfície, não fundação; entra depois da paridade de CLI |
| **R5 (distribuição)** | `rmcp` (feature `mcp`) | MCP é opcional por contrato; manter fora do binário base até o fim |

Essa ordem também limita o custo de CI: cada crate novo é compilado e testado só quando
a camada que o usa existe. Compilação Rust é o risco operacional do plano (Riscos e
rollback), e feature-gating é o controle disponível.

---

## 4. Riscos e lacunas

### 4.1 Observação (verificado nas fontes)

1. `block/goose` redireciona para `aaif-goose/goose`; o README declara que o goose faz
   parte da Agentic AI Foundation (Linux Foundation). O `oi-kit` está em **alpha**.
2. `openhuman` é **GPL-3.0** e está em **early beta**; o último release (`v0.64.15`) é
   de 2026-10-09, embora o repositório tenha push em 2026-12-01.
3. `jcode` é MIT, `v1.4.0`, e publica benchmarks de RAM por sessão e tempo de primeiro
   input — **claims do fornecedor**, não reproduzidos aqui.
4. `ante` é Apache-2.0, `v0.4.3`, e declara binário de ~15 MB, zero runtime deps e
   benchmarks próprios — **claims do fornecedor**.
5. `thClaws` tem `LICENSE` Apache-2.0, mas badge do README diz `MIT OR Apache-2.0`.
   Divergência real, não resolvida pela página.
6. `crossterm` 0.29.0 foi publicado em 2025-04-05; o repositório tem atividade recente.
   Cadência de release lenta, manutenção não ausente.
7. `rmcp` 3.12.1, `ratatui` 0.30.2 e `sha2` 0.11.3 estão em linhas pré-1.0 ou de quebra
   recente; todas exigem pin.
8. Todos os 11 docs.rs responderam HTTP 200; todas as 5 licenças de harness foram
   confirmadas por API + arquivo/README.

### 4.2 Inferência (não medida)

1. **Rust não reduz custo por token.** Os ganhos de openhuman/jcode/ante são de
   processo, memória e latência; o custo dominante continua sendo a API. O plano já
   afirma isso; as fontes corroboram o recorte, não o contrário.
2. **O binário único vai crescer** com `reqwest` + `tokio` + `rmcp`. A meta de RSS < 40 MB
   é plausível para o runtime, mas o pico depende de buffers de SSE e do histórico
   carregado; só o R2 mede.
3. **`rmcp` é o maior risco de churn.** Pin exato + feature + teste de contrato é a
   mitigação mínima; congelar a versão no `Cargo.lock` e revisar por release.
4. **Confinamento de SO (thClaws) é pós-paridade.** Antes de paridade, ele adiciona
   comportamento divergente do oráculo Python; depois, é o endurecimento natural.
5. **Compressão de contexto (openhuman) quebra a paridade de tokens** se não for
   determinística e versionada; por isso a decisão é adiar.

### 4.3 Desconhecido

1. **Proveniência Block do goose** — o README atual não menciona Block e o repositório
   mudou de organização. `UNVERIFIED`.
2. **Intenção de licença do thClaws** — MIT OR Apache-2.0 (badge) vs Apache-2.0
   (LICENSE). `UNVERIFIED`.
3. **RSS e boot reais no hardware do usuário** (Windows ARM64, PC fraco) — não medidos;
   os números de jcode/ante são de outra máquina e outro escopo.
4. **Cobertura do `rmcp` para a superfície MCP exata do Panda** — não verificada; exige
   spike de API no R2.
5. **Paridade byte a byte do hash chain** entre `sha2` 0.11 e o oráculo Python — não
   testada; é o primeiro teste do R2.
6. **Custo de CI do Rust** nesta máquina/plano — não medido; o plano prevê cache de
   cargo e matriz enxuta, mas o número real é desconhecido.

---

## 5. Fontes

Acessadas em 2026-12-07.

**Harnesses**

- https://github.com/aaif-goose/goose — README, licença, release `v1.62.0`
- https://github.com/tinyhumansai/openhuman — README, `LICENSE` GPL-3.0, release `v0.64.15`
- https://github.com/1jehuang/jcode — README, licença MIT, release `v1.4.0`
- https://github.com/AntigmaLabs/ante — README, licença Apache-2.0, release `v0.4.3`
- https://github.com/thClaws/thClaws — README, `LICENSE` Apache-2.0, release `v0.159.0`

**Crates (crates.io + docs.rs)**

- https://crates.io/crates/clap · https://docs.rs/clap/latest/clap/
- https://crates.io/crates/rmcp · https://docs.rs/rmcp/latest/rmcp/
- https://crates.io/crates/ratatui · https://docs.rs/ratatui/latest/ratatui/
- https://crates.io/crates/crossterm · https://docs.rs/crossterm/latest/crossterm/
- https://crates.io/crates/reqwest · https://docs.rs/reqwest/latest/reqwest/
- https://crates.io/crates/rustls · https://docs.rs/rustls/latest/rustls/
- https://crates.io/crates/serde · https://docs.rs/serde/latest/serde/
- https://crates.io/crates/tokio · https://docs.rs/tokio/latest/tokio/
- https://crates.io/crates/sha2 · https://docs.rs/sha2/latest/sha2/
- https://crates.io/crates/thiserror · https://docs.rs/thiserror/latest/thiserror/
- https://crates.io/crates/tracing · https://docs.rs/tracing/latest/tracing/
- Companheiros: https://crates.io/crates/serde_json · https://crates.io/crates/tracing-subscriber

**Contexto interno (não é fonte externa)**

- `PLAN-V5.md` — R1, R2, R3, R4, R5 e riscos da Trilha R
- `README.md` — garantia fail-closed, MCP opcional, 4 protocolos
- `LICENSE` e `pyproject.toml` — Panda é MIT

---

## 6. Contagem de verificação

| Tipo | Quantidade |
|---|---|
| Harnesses com repo + licença + README confirmados | **5 / 5** |
| Crates com crates.io + docs.rs (HTTP 200) confirmados | **11 / 11** |
| Crates companheiros confirmados | **2 / 2** |
| Fatos marcados `UNVERIFIED` | **2** (proveniência Block do goose; intenção de licença do thClaws) |
| Claims de performance do fornecedor, não reproduzidos | **4 conjuntos** (openhuman, jcode, ante, thClaws) |

**Resumo de uma linha:** o padrão que se repete nos cinco harnesses é separar runtime
de produto, medir custo por sessão e manter o transporte (MCP/ACP) fora do núcleo —
que é exatamente a forma que o R2 precisa provar.
