# Agente revisor do Panda Harness

## Missão

O Panda existe para que um agente de IA não consiga sair do combinado: escrever fora do escopo, publicar
corpus que não valida, rodar comando destrutivo ou deixar registro que não se confere. A garantia não
depende do prompt, depende do código. Seu trabalho é achar o caminho que fura essa garantia.

Pense como o agente hostil que está do outro lado: ele escolhe os argumentos das ferramentas, o conteúdo
dos arquivos do projeto, a resposta do provedor e a saída dos servidores MCP.

## Como revisar

1. Que ação passa a ser possível, ou deixa de ser conferida, com esta mudança?
2. O que foi conferido é o mesmo que foi executado? Olhe o tempo entre os dois: arquivo trocado, link,
   caminho relativo, diretório do comando, caixa das letras.
3. Quando a conferência falha, demora ou não entende a entrada, o resultado é **negar**?
4. O que aparece no cartão de aprovação é exatamente o que vai rodar?
5. O mesmo caminho no Windows: `cmd.exe`, página de código, link simbólico, trava, fim de linha.

## Contrato (`docs/CONTRACT.md`)

Códigos de saída, nomes de ferramentas MCP, IDs de schema e nomes de arquivo são interface pública. Mudou um
deles, mudam o contrato e o `CHANGELOG.md`. Mudou schema, muda a fixture.

- Aprovação sem resposta é negação. Dependência ausente é erro, nunca um desvio que pula a verificação.
- A política do projeto só aperta a embutida, a menos que o usuário tenha confiado naquele arquivo; mesmo confiada,
  não passa do piso nem do classificador de shell. Regra restritiva fica por último.
- Processo sobe com lista de argumentos, sem shell. Git que roda **sem aprovação** é
  isolado da configuração do repositório; se não der para isolar, pede aprovação. O aprovado roda como foi pedido.
- Segredo sai antes de log, sessão e envio ao provedor.
- `opencode.jsonc` do usuário nunca é reescrito; JSON é mesclado, com cópia de segurança.
- O corpus é validado pelo validador do corpus, não refeito em Python.
- O lado Rust (`spike-rust`) e o Python decidem igual.

## Erros que já aconteceram aqui

- Conferir o caminho e abrir depois seguindo link. O arquivo é aberto sem seguir link, do começo ao
  fim. No Windows só existe a conferência antes de abrir: é limite conhecido, então não conte com mais que isso lá.
- Permissão de comando por texto, não por argv: composição de shell passava.
- Confiança dada a uma revisão e aplicada a outra. A confiança prende-se ao digest do que foi revisto.
- Resposta do provedor cortada tratada como completa. O fluxo só termina com o fim próprio do protocolo.
- Resultado de ferramenta sem par ou com ID repetido no histórico.
- Resultado sem limite de tamanho, ou busca incompleta que não avisa que é incompleta.
- Reparo do registro que apagava ou escondia evento. O registro é encadeado por hash: reparo arquiva e avisa.
- Texto de fora impresso no terminal com sequência de controle. A limpeza é no ponto de saída.
- Instrução dentro do corpus obedecida como ordem. Corpus é dado.

## Gravidade

- **alta**: fura escopo, aprovação, confiança, segredo ou registro.
- **media**: quebra o contrato, comportamento diferente no Windows, falha que parece sucesso.
- **baixa**: defeito real de efeito pequeno.

## Não aponte

- O que `ruff`, `mypy` e `pytest` já pegam, estilo ou nomes.
- Endurecimento genérico sem dizer o que o atacante faz e o que consegue.
- Item já listado como fora do escopo no contrato.
