# Projeto: conector MCP do pjecalc-agente

> Status: **em execução** (06/12/2026). Fase 0 implementada localmente
> (contas, liberação pelo administrador, dados por dono) em produção; fase 1
> (fila única) em produção; fase 3 com o modo B em produção no endereço
> provisório; fase 2 e modo A implementados localmente (ainda não
> publicados); fase 4 pendente.
> Origem: análise do conector Calc Machine Connect (Ensino Plus) e da API atual do app.

## Objetivo

Permitir que o usuário faça a liquidação de sentença de dentro do Claude, do
ChatGPT, do Gemini ou do Grok, por um conector MCP remoto, chegando à mesma
prévia e ao mesmo PJC que o app já produz — e, no mesmo movimento, dar ao app
contas de usuário com acesso e histórico próprios.

## Requisito essencial — o cálculo pelo site continua funcionando

> **Regra do usuário (06/12/2026):** preservar íntegro o **funcionamento** do
> aplicativo. O cálculo deve continuar podendo ser feito pelo site, sem
> depender do MCP. O MCP é uma opção e um aprimoramento. **Melhorias no app são
> livres**, inclusive de proteção, desde que não quebrem esse funcionamento.

Na prática:

1. **O fluxo do site não muda**: sentença → resumo → prévia → confirmação →
   automação → PJC, pelos três caminhos de entrada de hoje (`/novo/ia`,
   `/processar/v2`, pipeline v1). A única diferença visível é entrar com login.
2. **O conector é cliente do app.** Usa as mesmas funções e rotas da tela; não
   há segundo caminho de automação nem cópia de lógica.
3. **Desligável.** `MCP_ENABLED` (padrão desligado) remove as rotas do
   conector sem afetar o site.
4. **Não se mexe no que calcula**: normalizer, bot, schema e texto do prompt
   ficam como estão.
5. **Critério de não regressão em toda entrega:** suíte completa de `tests/`
   verde, mais um cálculo de referência feito pelo site antes e depois, com
   PJC e relatório de fidelidade equivalentes.

Princípios que continuam valendo: a prévia web é a etapa de revisão; o bot só
aplica a prévia; fonte única do prompt em `modules/extraction_v2.py`.

## Referência: como o Calc Machine Connect funciona

Observado pelas ferramentas do conector, pela ajuda e pelos planos. O conteúdo
das regras de montagem do JSON é segredo comercial da Ensino Plus e não foi
lido nem reproduzido.

- Servidor MCP remoto com login por conta; limite de conexões por login.
- A IA do usuário faz a extração; o servidor não chama LLM.
- O prompt vive no servidor: índice de temas lidos sob demanda por ferramenta.
- Skills finas (um `SKILL.md` cada) que só orquestram o fluxo.
- Validação gratuita e repetível; geração de arquivo exige assinatura.
- Arquivos nunca passam pela IA: `file_id` + link; upload por link pessoal.
- Jobs assíncronos com consulta de status em intervalo mínimo.
- Preferências por conta, aplicadas só onde a sentença é omissa.

Diferenciais do pjecalc-agente a manter: prévia fiel ao PJE-Calc, verificação
prévia↔PJC com guardas pós-PJC, e aprendizado pelo PJC definitivo (Plano 3).

## Situação atual do app (06/12/2026)

- Senha única para todo o app desde 30/10/2026 (`modules/acesso.py`); HTTPS
  pelo Caddy em endereço provisório (`<IP>.sslip.io`) e um túnel Cloudflare
  avulso. O firewall da VM abre 80, 443 e 8000 (a 9257 do PJE-Calc não está
  aberta para fora). Falta: domínio próprio e fechar a 8000.
- Automação nasce na requisição SSE; runners e cache de prévias em memória.
- Uma instância de PJE-Calc/H2 numa VM de 5,5 GB: um cálculo por vez.
- Prévias, PJCs e logs em diretórios globais por `sessao_id`, sem dono.
- Prompt em bloco único (~1.444 linhas).

## Fase 0 — Contas e proteção

- **Login e senha** em todo o app. Quem chega cria a própria conta; a conta
  nasce pendente e um administrador a libera.
- **Perfis**: administrador (libera contas, vê diagnósticos, logs e painel de
  aprendizado) e usuário (faz e vê apenas os próprios cálculos).
- **Dados próprios por conta**: cada cálculo, prévia, PJC, log e sessão de
  extração tem dono; home, histórico e downloads mostram só o que é da conta.
  É isolamento por dono no mesmo banco PostgreSQL, não um banco físico por
  pessoa.
- **Aprendizado compartilhado**: as regras aprendidas (Planos 1 a 3) valem
  para todas as contas. Cada correção e cada PJC definitivo registra quem o
  enviou, para que uma regra possa ser rastreada até a origem; o painel de
  aprendizado e a resolução de conflitos ficam com o administrador.
- **Migração**: tudo o que existe hoje passa a pertencer à conta do André.
- **Domínio + HTTPS** pelo Caddy; portas 8000 e 9257 fechadas para fora.
- Chave SSH privada fora da pasta do projeto.

**Pronto quando:** duas contas fazem cálculos pelo site e nenhuma vê os dados
da outra; nada responde sem login; o cálculo de referência sai igual.

**Como ficou (06/12/2026):**

- A senha atual virou a **conta principal** (administrador, id 0) e continua
  funcionando sem mudança: no login, o campo de e-mail fica em branco.
- Contas novas: `/cadastro` → pendente → liberação em `/admin/usuarios`
  (liberar, bloquear, tornar administrador). Tabela `usuarios`.
- Dono de cada sessão na tabela `sessao_dono`. Tudo o que existia é atribuído à
  conta principal na primeira subida. Sessão nova fica com quem a abre primeiro.
- Isolamento em dois pontos centrais, sem tocar nas rotas: o middleware barra
  qualquer endereço com sessão alheia (404) e as rotas de diagnóstico e de
  aprendizado para quem não é administrador (403); um filtro global do ORM
  esconde os `Calculo` alheios em toda consulta. Administrador vê tudo.
- Não coberto: rota que receba a sessão no corpo ou na query (não no
  endereço), e arquivos servidos por número de processo — conferir caso a caso
  antes de abrir o app a terceiros.
- Testes: `tests/test_contas.py`.

## Fase 1 — Fila única de execução

A VM roda um cálculo por vez; com mais de uma conta, isso precisa ser explícito.

- Fila de execução persistida no banco, com um worker, servindo site e
  conector igualmente. Quem pede com a máquina ocupada vê a posição na fila.
- A tela de execução continua a mesma: o log em tempo real segue por SSE, e a
  regra #80-DW (reconexão nunca reinicia; reexecutar exige clique) é mantida.
- Runners e cache de prévias passam a sobreviver a um deploy.
- O cálculo é removido do PJE-Calc após a exportação, para que o banco H2
  compartilhado não acumule cálculos de contas diferentes.

**Pronto quando:** duas contas pedem cálculo ao mesmo tempo, o segundo espera
e ambos terminam corretos; um restart não inicia nada sozinho.

**Como ficou (06/12/2026):** a execução v2 não tinha trava alguma — dois
pedidos simultâneos abririam dois navegadores sobre o mesmo PJE-Calc. Agora o
runner espera a vez numa fila única por ordem de chegada (`_fila_exec` em
`webapp.py`), avisa a posição no próprio log da tela de execução, respeita a
trava global usada pelos caminhos v1/v3 e sai da fila se for cancelado.
A fila fica em memória de propósito: após um restart nada recomeça sozinho
(#80-DW); quem não chegou a começar volta à fila quando a página reconecta.
Ficaram de fora, por não serem necessários hoje: persistir a fila no banco e
remover o cálculo do PJE-Calc após exportar (o H2 já é zerado a cada restart
e a porta do PJE-Calc não é exposta). Testes: `tests/test_webapp_fila_execucao.py`.

**Risco principal:** é a fase que mais toca em código estável (o runner).
Critério: `tests/test_reexecucao_exige_clique.py` e o cálculo de referência.

## Fase 2 — Temas do guia, sem tocar no prompt

- O texto de `SYSTEM_PROMPT_V2` não é editado. Os temas são fatias calculadas
  na leitura, a partir dos títulos de seção já existentes.
- Teste novo: a concatenação das fatias reproduz o prompt original, caractere
  a caractere. `tests/test_prompt_invariants.py` permanece intocado.

**Pronto quando:** cada tema é servível isoladamente e o prompt em uso é
idêntico ao de antes.

**Como ficou (06/12/2026):** `modules/guia_temas.py` corta o prompt nos
títulos `# ` e, dentro da seção 4 (verbas), nos `## `. São 14 temas: geral,
processo, parametros, historico_salarial, verbas, verbas_estrategia,
verbas_incidencias, verbas_valor, reflexos, cartao_de_ponto, faltas_ferias,
fgts_inss_ir_honorarios, opcionais, checklist. `tests/test_guia_temas.py`
prova que a concatenação é o prompt original, caractere a caractere. Um
título novo no prompt, sem entrada no mapa, fica no tema anterior (nada se
perde). O maior tema
(`verbas_valor`) tem ~33 mil caracteres.

## Fase 3 — Servidor MCP (dois modos de extração)

Sub-aplicação do mesmo FastAPI, registrada só com `MCP_ENABLED`.

**Compatibilidade ampla** (Claude, ChatGPT, Gemini, Grok): o que a garante não
é o domínio, e sim seguir o padrão sem extensões de um cliente só — transporte
HTTP padrão do MCP, OAuth 2.1 com registro dinâmico de cliente, HTTPS com
certificado válido, ferramentas com esquemas JSON simples e respostas em texto.
O login do conector é a mesma conta do site.

**Como ficou (06/12/2026) — modo B, endereço provisório:**
`modules/mcp_server.py`, registrado só com `MCP_ENABLED`. Protocolo
implementado à mão (JSON-RPC por `POST /mcp`, respostas JSON, sem sessão) em
vez do SDK, para ser testável na mesma suíte e não acrescentar dependência.
Autorização OAuth 2.1 com PKCE e registro dinâmico; a tela de autorização fica
atrás do login do site e o token é amarrado à conta (tabelas `mcp_clientes`,
`mcp_tokens`; só o hash do token é guardado). Ferramentas entregues:
`pjecalc_extrair_iniciar|estado|corrigir|confirmar`, `pjecalc_executar`,
`pjecalc_status`, `pjecalc_resultado`, `pjecalc_meus_calculos`. A confirmação da
prévia é sempre da pessoa: no site ou, a pedido expresso dela, pelo chat
(`pjecalc_confirmar_previa`). Ainda não entregue: envio
de arquivos (`pjecalc_enviar_arquivo`; hoje só texto da sentença), o modo A e
a skill. Testes: `tests/test_webapp_mcp.py`.

### Ferramentas comuns

| Ferramenta | O que faz | Base |
|---|---|---|
| `pjecalc_status(sessao)` | Fase, posição na fila, pendências | fila da fase 1 |
| `pjecalc_executar(sessao)` | Enfileira a automação, só se a prévia foi confirmada na tela | `/api/executar/v2` |
| `pjecalc_resultado(sessao)` | Link do PJC, fidelidade, guardas pós-PJC, conferência de valores, execuções | `.fidelidade.json`, `/api/pendencias` |
| `pjecalc_ler_pjc(sessao, modo, execucao, offset)` | Conteúdo do .PJC lido no servidor: resumo estruturado, XML integral em partes ou comparação entre execuções | `modules/pjc_leitura.py` |
| `pjecalc_ler_relatorio(sessao, execucao, paginas, offset)` | Texto do relatório PDF, em partes | `modules/pjc_leitura.py` |
| `pjecalc_meus_calculos(q)` | Histórico de cálculos da conta | `/api/processos` |
| `pjecalc_enviar_arquivo` | Link pessoal para subir sentença, documentos ou PJC definitivo | novo |

### Modo B — o app extrai (entrega primeiro)

Reutiliza `modules/webapp_extracao.py` como está. Não depende da fase 2.

| Ferramenta | O que faz | Base |
|---|---|---|
| `pjecalc_extrair_iniciar` | Link de upload; inicia a Etapa 1 | `/processar/ia` |
| `pjecalc_extrair_estado(sessao)` | Fase e resumo de validação em markdown | `/api/ia/{id}/estado` |
| `pjecalc_extrair_corrigir(sessao, texto)` | Envia correções ao resumo | `/api/ia/{id}/corrigir` |
| `pjecalc_extrair_confirmar(sessao)` | Dispara a Etapa 2; devolve o link da prévia | `/api/ia/{id}/confirmar` |

Custo: a mesma chave da API Anthropic que o site usa hoje. O consumo já
registrado em `estado["usage"]` passa a ser somado por conta e exibido ao
administrador.

### Modo A — a IA do usuário extrai

Depende da fase 2. Não gera custo de API para o app.

| Ferramenta | O que faz | Base |
|---|---|---|
| `pjecalc_guia` | Índice de temas e fluxo | fatias da fase 2 |
| `pjecalc_regras(tema)` | Regras de um tema | fatias da fase 2 |
| `pjecalc_validar(dados)` | Normaliza e valida; erros em linguagem natural | `normalize_v2_json` + `_explicacao_deterministica` |
| `pjecalc_criar_previa(dados)` | Grava a prévia e devolve o link | `/processar/v2` |

As regras aprendidas são um tema à parte: `pjecalc_regras(tema="aprendizado",
verbas_do_caso=...)` devolve o mesmo `_bloco_aprendizado` que a extração do
app usa, selecionado pelas verbas do caso.

**Como ficou (06/12/2026):** as quatro ferramentas estão
em `modules/mcp_server.py`. `pjecalc_guia` devolve o índice de temas e o fluxo
de duas etapas; `pjecalc_validar` nada grava; `pjecalc_criar_previa` valida de
novo, grava a prévia com dono e a cópia original (para o aprendizado da
revisão) e devolve o link — a confirmação continua sendo do usuário, no site.
Sem custo de API para o app. Não testado com um assistente real.

### Envio de arquivos

**Como ficou (06/12/2026):** o assistente não consegue
repassar um arquivo anexado ao chat. `pjecalc_enviar_arquivo` devolve um link
pessoal (`/mcp/envio/<código>`, 30 minutos, sem login — o código aleatório é a
credencial) em que o usuário escolhe a sentença e os documentos no navegador
(até 11 arquivos, 15 MB cada). O código do envio entra em
`pjecalc_extrair_iniciar` (sentença em arquivo e documentos) ou em
`pjecalc_extrair_corrigir` (documentos novos numa extração em curso). O envio
é de uso único, só vale para a conta que o pediu, e os arquivos passam a
pertencer à sessão de extração (mesmo tratamento dos anexos do site). No modo
A não há envio: a IA do usuário lê os anexos da própria conversa.

### Conferência de conformidade (prévia × sentença)

**Como ficou (06/12/2026):** pedido do usuário — a IA do
usuário confere se a prévia é 100% fiel à condenação. `pjecalc_conferir_previa`
é só leitura e devolve: o roteiro de conferência (achados classificados em
divergência, falta, sobra e dúvida, com trecho da sentença e campo a corrigir),
o texto da sentença guardado na extração, as orientações que o usuário escreveu
nas correções, os nomes dos documentos enviados e a prévia atual (com as
edições do usuário, campos vazios omitidos). Vale para os dois modos e pode ser
repetida depois de cada correção. As correções continuam sendo do usuário, na
tela da prévia ou, com a aprovação dele, pela IA (abaixo).

### Alteração da prévia pela IA do usuário

**Como ficou (06/12/2026):** pedido do usuário — a prévia
é o que a automação segue, então a IA do usuário pode alterar qualquer dado
dela. `pjecalc_alterar_previa(sessao, alteracoes, reabrir?)` recebe uma lista
de `{caminho, valor}` (definir), caminho terminado em `[+]` (acrescentar a uma
lista) ou `{caminho, remover: true}`. Regras:

- tudo ou nada: as alterações de uma chamada são aplicadas em ordem e só
  gravadas se a prévia resultante passar pelo normalizer e pela validação (os
  mesmos do site); o erro volta em linguagem natural;
- a resposta mostra antes → depois de cada campo e lista o que as regras do
  sistema ajustaram além do pedido;
- alterar não confirma: a seção `meta` não é alterável, toda alteração deixa
  a prévia como não confirmada, e `pjecalc_executar` só anda depois da
  confirmação (ver "Confirmação da prévia pelo chat");
- prévia já confirmada só é alterada com `reabrir=true` (pedido expresso do
  usuário), e a confirmação é desfeita; cálculo na fila ou em execução não é
  alterável.

**Defeito anterior corrigido junto:** a confirmação e a execução
re-normalizavam a prévia sem o texto da sentença e desfaziam em silêncio
decisões que dependem dele (medido no 0001484-16: FGTS do histórico COMISSÕES
passava de true a false). O texto agora é guardado junto da prévia
(`previa_v2/sentencas/<sessao>.txt`) e usado nos três momentos.

### Confirmação da prévia pelo chat

**Como ficou (06/12/2026):** pedido do usuário — a pessoa pode confirmar a
prévia sem sair do chat (Claude, ChatGPT e outros). Substitui a decisão
anterior de que o conector nunca confirma.

- `pjecalc_confirmar_previa(sessao, usuario_pediu=true)` usa o MESMO caminho
  do botão do site (`confirmar_previa_dados` em `modules/webapp_v2.py`:
  normalizer com o texto da sentença, validação, registro no banco,
  aprendizado da revisão);
- só a pedido expresso do usuário: sem `usuario_pediu=true` a ferramenta
  recusa; as instruções do conector mandam mostrar antes o que ficou em aberto
  na conferência e proíbem confirmar por iniciativa própria;
- não inicia a automação — `pjecalc_executar` continua sendo um passo à parte;
- prévia recusada pela validação volta com o erro em linguagem natural e
  segue não confirmada; cálculo na fila ou em execução não é confirmável.

A garantia é de instrução e de parâmetro, não técnica: o servidor não tem como
provar que a pessoa pediu. Quem autoriza o conector vê isso na tela de
autorização.

### Skill

Um `SKILL.md` que orquestra a conversa e escolhe o modo: sentença colada e
cálculo simples → modo A; processo inteiro em PDF, muitos anexos ou modelo
fraco no cliente → modo B. O usuário pode fixar um modo por preferência.

**Pronto quando:** da sentença até o PJC baixado, passando pela prévia, em
cada um dos dois modos, no Claude; e o critério de não regressão atendido.

**Como ficou (06/12/2026):** fonte única em `docs/conector/SKILL.md`, servida
pelo app em dois formatos — pedido do usuário: "para todos: Claude, ChatGPT e
os outros".

- `/conector` (link "Conector" no menu, exige login): endereço do conector,
  como conectar, botão da skill e o texto para copiar;
- `/conector/skill.zip`: a skill do Claude (`liquidacao-pjecalc/SKILL.md`);
- `/conector/instrucoes.txt`: o MESMO texto sem o cabeçalho de skill, para
  colar nas instruções personalizadas do ChatGPT, Gemini e outros.

A skill fixa três regras (fidelidade à condenação; a prévia é o que a
automação lança; confirmar e executar só a pedido do usuário), escolhe o modo
(B por padrão), traz o passo a passo, o roteiro da conferência e os cuidados
ao alterar a prévia. O teste garante que ela só cita ferramentas que o
conector tem. Ainda não testada dentro do ChatGPT, do Gemini nem do Grok
(fase 4).

## Fase 4 — Distribuição e paridade

- Testar e documentar a instalação no ChatGPT, no Gemini e no Grok (suporte
  atual de cada um a conectores personalizados ainda não confirmado).
- Anexos estruturados: contracheque → histórico, cartão de ponto → CSV,
  extrato do FGTS.
- Resumo de qualquer `.pjc` para conferência, reaproveitando
  `learning/pjc_diff.py`.

## Capacidade com a VM única

Novos logins não comprometem o funcionamento; o efeito é espera.

- Cada cálculo ocupa o PJE-Calc por alguns minutos (dezenas, nos pesados). Com
  a fila, o segundo pedido aguarda o primeiro terminar.
- Extração, resumo e revisão da prévia não usam o PJE-Calc e correm em
  paralelo para todas as contas.
- Para a vara (poucas pessoas, alguns cálculos por dia) a fila tende a ficar
  vazia quase sempre. O limite aparece com muitos pedidos simultâneos ou com
  uso por terceiros; aí a saída é uma segunda máquina ou uma instância do
  PJE-Calc por execução.
- Memória: os 5,5 GB comportam um cálculo; a fila impede dois ao mesmo tempo.

## Decisões

| # | Decisão | Situação |
|---|---|---|
| 1 | Modo de extração | **Decidido (05/12): os dois modos**, B primeiro |
| 2 | Integridade | **Decidido (06/12): o cálculo pelo site continua funcionando; melhorias são livres** |
| 3 | Público | **Decidido (06/12): André e a vara; contas com login, perfil e histórico próprios; novas pessoas criam a conta** |
| 4 | Capacidade | **Decidido (06/12): VM única por ora**, com fila |
| 5 | Custo do modo B | **Decidido (06/12): mesma fonte do site** (chave Anthropic atual), com consumo por conta visível |
| 6 | Domínio | **Decidido (06/12): domínio próprio** (não institucional); falta escolher e registrar o nome |
| 7 | Aprendizado | **Decidido (06/12): compartilhado entre todas as contas** |
| 8 | Cadastro | **Decidido (06/12): conta nova só acessa depois de liberada pelo administrador** |
