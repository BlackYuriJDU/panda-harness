# Regras do panda-harness para o revisor

O contrato publico e `docs/CONTRACT.md`: codigos de saida, nomes de ferramentas MCP, IDs de
schema e nomes de arquivo. Aponte quando o PR quebrar um destes pontos:

- Falhar fechado: aprovacao sem resposta e negacao; dependencia ausente e erro, nunca um
  caminho alternativo que pula a verificacao em silencio.
- Regra restritiva de permissao fica por ultimo e nunca e enfraquecida.
- Processos sobem com lista de argumentos, sem shell. No Windows, nada passa por `cmd.exe`.
- Segredo e apagado antes de gravar em log ou sessao.
- Caminho e normalizado antes de ser comparado com a politica (`..`, link simbolico, maiusculas).
- O registro da sessao e encadeado por hash: reparo nao pode esconder nem reescrever evento.
- Validacao do corpus e feita pelo validador do corpus, nao refeita em Python.
- Configuracao do usuario e preservada: `opencode.jsonc` nunca e reescrito, e JSON e mesclado
  com copia de seguranca.
- Teste usa `tmp_path` e o corpus de exemplo, nunca um corpus real.
- Mudou schema, muda a fixture. Mudou a CLI, muda `docs/CONTRACT.md` e `README.md`.
- O lado Rust (`spike-rust`) e o Python devem decidir igual; mudanca so em um lado e suspeita.

Nao aponte o que `ruff`, `mypy` e `pytest` ja pegam.
