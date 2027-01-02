# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## DISTINÇÃO ARQUITETURAL FUNDAMENTAL — Prévia vs. Estratégia de Preenchimento

> **Esta distinção é crítica e NUNCA pode ser violada. Qualquer confusão entre esses dois
> conceitos causa bugs graves na interface e na automação.**

### O que é a Prévia (`templates/previa_v2.html`)

A prévia é um **espelho fiel do PJE-Calc Cidadão**. Cada campo, label, opção de select e
estrutura de formulário na prévia deve corresponder **exatamente** ao que o PJE-Calc exibe
em sua interface. Nada a mais, nada a menos.

**Regra absoluta:** NUNCA adicionar à prévia qualquer conteúdo que não seja um campo real
do PJE-Calc. Isso inclui:
- ❌ Dicas de fluxo de trabalho ("💡 Para equiparação salarial, configure assim...")
- ❌ Explicações sobre estratégia jurídica ou contábil
- ❌ Orientações sobre como a IA vai preencher
- ❌ Campos inventados que não existem no PJE-Calc
- ❌ Guias, hints, alertas ou qualquer texto instrucional

A prévia existe para que o **usuário revise e edite os dados** antes de submeter à automação,
exatamente como faria olhando para a tela do PJE-Calc.

### O que é a Estratégia de Preenchimento

A estratégia de preenchimento é a **lógica que a IA usa para configurar os parâmetros do
PJE-Calc para cada situação jurídica específica**. Ela vive no JSON gerado pela extração
(`extraction.py` + `classification.py`), não na tela.

Exemplos de estratégia de preenchimento (NUNCA visíveis na prévia):
- Para equiparação salarial → DIFERENÇA SALARIAL com `base=historico_paradigma`,
  `valor_pago.tipo=CALCULADO`, `valor_pago.base_historico=historico_autor`
- Para DIÁRIAS - INTEGRAÇÃO AO SALÁRIO → `comporPrincipal=NAO`, `proporcionalizar=NAO`
- Para estabilidade pós-demissão → reflexos manuais (Férias+1/3, 13º, FGTS) com `integralizar=SIM`

A IA lê a sentença, compreende o caso jurídico e produz os valores corretos desses parâmetros
no JSON. A prévia simplesmente **exibe esses valores** para revisão humana antes de enviar
à automação.

### Separação de responsabilidades

```
Sentença (PDF/DOCX)
    │
    ▼
extraction.py + classification.py (IA)
    │  Lê a sentença, entende o caso, decide:
    │  • Quais verbas lançar
    │  • Qual base de cálculo usar para cada verba
    │  • Se usar valor_pago CALCULADO ou INFORMADO
    │  • Período, multiplicador, divisor, incidências
    │  → Produz JSON com estratégia de preenchimento
    │
    ▼
previa_v2.html (Espelho do PJE-Calc)
    │  Exibe os campos do JSON em formulários
    │  idênticos aos do PJE-Calc para revisão humana
    │  O usuário pode editar qualquer campo
    │  NÃO mostra dicas de estratégia — só campos
    │
    ▼
playwright_pjecalc.py (Automação)
    │  Usa o JSON (possivelmente editado na prévia)
    │  para preencher o PJE-Calc campo a campo
    │  Segue a estratégia definida no JSON
```

### Teste rápido: "Isso pertence à prévia ou à estratégia?"

**Pertence à prévia** (campo real do PJE-Calc):
- `tipoDaBaseTabelada`: seletor Maior Remuneração / Histórico Salarial / Piso Salarial
- `tipoDoValorPago`: INFORMADO | CALCULADO
- `integralizarBase`: Sim | Não
- `proporcionalizaHistorico`: Sim | Não
- `gerarPrincipal`: DEVIDO | DIFERENÇA
- `comporPrincipal`: SIM | NAO

**Pertence à estratégia** (lógica no JSON, invisível na prévia):
- "Para equiparação salarial, configure tipoDoValorPago=CALCULADO"
- "Para DIÁRIAS, use comporPrincipal=NAO"
- "Para estabilidade, crie reflexo manual de FGTS com integralizar=SIM"

---

## Regra obrigatória — Divisor CLT para 13º e Férias + 1/3

> **Para 13º SALÁRIO e FÉRIAS + 1/3, o divisor é SEMPRE 12** (constante legal —
> CLT art. 130 / Constituição art. 7º XVII — 12 avos por ano/período aquisitivo).
>
> **Bug histórico (26/05/2026, descoberto via re-importação PJC proc. 0000296-85.2026):**
> O exemplo no prompt do Projeto Claude externo (`docs/prompt-projeto-claude-externo.md`
> linha 534) ensinava `divisor.valor=1` para o 13º. IA replicava. PJE-Calc
> multiplicava o cálculo por 12 → erro grave de valor.
>
> ⚠️ **FIDELIDADE PRÉVIA↔AUTOMAÇÃO**: per regra arquitetural fundamental no
> topo deste CLAUDE.md, a prévia deve mostrar EXATAMENTE o que a automação
> aplica. Correções de valor NUNCA podem estar no bot — devem ocorrer no
> normalizer (ANTES da prévia) para que o usuário veja o valor correto ao
> revisar.
>
> **Defesas implementadas (3 CAMADAS, ordem prioridade):**
>
> 1. **Prompt externo (`docs/prompt-projeto-claude-externo.md`)** — primária:
>    exemplos corrigidos para `divisor=12` + bloco "DIVISOR CLT — INVARIANTE
>    PERMANENTE — NÃO REVERTER". IA não gera mais divisor=1.
>
> 2. **Normalizer (`modules/json_normalizer.py`, `normalize_v2_json`)** —
>    salvaguarda: se IA escapar a regra do prompt e gerar divisor != 12 para
>    13º/Férias, normalizer CORRIGE para 12 ANTES da prévia. Usuário vê o
>    valor correto. Bot apenas aplica o JSON validado.
>
> 3. **Prompt interno (`modules/extraction_v2.py`)** — fallback caso extração
>    interna seja usada em vez do projeto Claude externo.
>
> ⚠️ **NÃO mover correção para o bot** — viola fidelidade prévia↔automação.
> Bot APENAS aplica o JSON que passou pela prévia.
>
> Validado em `tests/test_invariantes_indenizacao.py::test_inv9_divisor_clt_no_normalizer`.

---

## Regra obrigatória — Histórico Salarial = SM ⇒ 1 entrada CALCULADO/SALARIO_MINIMO

> **Quando o salário é o mínimo vigente (ou múltiplo fixo dele: 1 SM, 2 SM, 1.5 SM…),
> emita UMA ÚNICA entrada em `historico_salarial`** com:
> ```json
> {
>   "nome": "SALARIO MINIMO",
>   "tipo_valor": "CALCULADO",
>   "calculado": {"quantidade_pct": 1.0, "base_referencia": "SALARIO_MINIMO"},
>   "competencia_inicial": "<início do contrato>",
>   "competencia_final": "<fim do contrato>"
> }
> ```
> PJE-Calc tem a **tabela oficial do SM por competência** (desde 01/1967) e aplica
> o valor certo de cada mês automaticamente — gera ocorrências mensais com o valor
> correto sem precisar segmentar.
>
> ⚠️ `quantidade_pct` é **MULTIPLICADOR**, NÃO percentual 0–100:
> - `1.0` = 100% = 1× SM (caso típico)
> - `1.10` = 110% = 1.10× SM
> - `0.50` = 50% = ½× SM
> - **NUNCA emitir `100.0`** — PJE-Calc interpretaria como **100 salários mínimos**
>   (R$ 141.200+).
>
> **Bug histórico (proc. 0001849-07.2025 28/05/2026):** IA gerava `SALARIO MINIMO 2024 R$ 1.412` +
> `SALARIO MINIMO 2025 R$ 1.518` como duas entradas INFORMADO separadas, poluindo
> a listagem do histórico salarial no PJE-Calc. Validação end-to-end pós-fix:
> PJC v3 (`PROCESSO_00018490720255070003_..._141817.pjc`, 58 KB) tem **13 ocorrências
> mensais geradas a partir de 1 histórico só**, com valor evoluindo de R$ 1.412
> (08-12/2024) para R$ 1.518 (01-08/2025) automaticamente pela tabela oficial.
>
> ⚠️ **FIDELIDADE PRÉVIA↔AUTOMAÇÃO**: prévia mostra exatamente 1 entrada
> CALCULADO/SALARIO_MINIMO; bot apenas aplica.
>
> **Defesas implementadas (3 CAMADAS, ordem prioridade):**
>
> 1. **Prompt externo (`docs/prompt-projeto-claude-externo.md`)** — primária:
>    bloco "REGRA INVARIANTE — NÃO REVERTER — salário mínimo = 1 entrada CALCULADO"
>    + exemplo corrigido para `quantidade_pct: 1.0` com explicação "MULTIPLICADOR,
>    NÃO percentual 0–100". Anti-segmentação explícita ("NUNCA segmente em SM
>    2023, SM 2024…").
>
> 2. **Normalizer (`modules/json_normalizer.py`, `normalize_v2_json`)** —
>    salvaguarda 2 camadas:
>    - (a) Detecta N≥2 entradas INFORMADO com `valor_brl` ∈ tabela SM oficial
>      (1320 em 2023, 1412 em 2024, 1518 em 2025, 1622 em 2026, etc.) em
>      competências contíguas → consolida em 1 entrada CALCULADO/SALARIO_MINIMO
>      `quantidade_pct=1.0`.
>    - (b) Coerce `quantidade_pct ≥ 10` com `base_referencia ∈ {SALARIO_MINIMO,
>      SALARIO_DA_CATEGORIA}` para multiplicador correto (100.0 → 1.0;
>      150.0 → 1.5; 200.0 → 2.0).
>
> 3. **Prompt interno (`modules/extraction_v2.py`)** — fallback caso extração
>    interna seja usada em vez do projeto Claude externo. Mesmas regras.
>
> 4. **Bot (`modules/playwright_v2.py`, `fase_historico_salarial`)** — espera
>    AJAX após click `radio tipoValor=CALCULADO` (re-render condicional do form
>    que mostra `quantidade` + `baseDeReferencia`). Sem essa espera, bot pulava
>    os campos com "campo não existe — pulando" e o histórico saía sem
>    quantidade/base — PJE-Calc usava default ÚLTIMA REMUNERAÇÃO (corrompendo
>    o cálculo). Fix: `_aguardar_ajax(5000) + wait_for_timeout(800)` após radio,
>    + `wait_for_selector visible 8000ms` no input quantidade.
>
> ⚠️ **NÃO mover correção para o bot** (camadas 1-3) — viola fidelidade
> prévia↔automação. Bot APENAS aplica o JSON que passou pela prévia.
>
> Validado em `tests/test_invariantes_indenizacao.py::test_inv13_*` (4 testes:
> consolidação proc. 0001849-07.2025, coerção 100→1, preservação de entradas mistas,
> presença do invariante no prompt) e `tests/test_prompt_invariants.py::test_historico_salario_minimo_calculado_consolidado`.

---

## Regra obrigatória — `_preencher` respeita `maxlength` (#80-O) — NÃO REVERTER

> **`_preencher` seta inputs via JS `el.value=...` (necessário p/ o bean JSF a4j
> receber), o que BYPASSA o `maxlength` que o browser imporia ao digitar.** Por
> isso `_preencher` LÊ o `maxlength` do campo e TRUNCA o valor antes de setar.
>
> **Bug (0000712-53):** o campo `descricao` (Nome da verba) tem `maxlength=50` +
> `required`. Verbas `expresso_adaptado` com nome >50 ("INDENIZAÇÃO — INTERVALO
> INTRAJORNADA (45 MIN/PLANTÃO + 50%)"=59) eram setadas inteiras → o servidor
> REJEITAVA o SAVE por validação de tamanho, **SILENCIOSAMENTE** (o `rich:message`
> do campo não entra no re-render a4j) → form sem sucesso E sem erro → o bot
> Cancelava → base histórico + parâmetros DESCARTADOS → liquidação bloqueada
> ("Falta selecionar Histórico Salarial" / "ocorrência com valor zero"). Explica
> por que verbas Expresso (nomes canônicos ≤50) salvam e adaptadas (>50) falham.
>
> ⚠️ **Diagnóstico de save bloqueado silenciosamente:** após salvar, página SEM
> "Operação realizada com sucesso" E SEM erro, permanecendo no form → suspeitar
> de validação silenciosa em campo fora do re-render (maxlength, required oculto).
>
> Validado (0000712-53, run4): descricao truncado a 50 → "✓ Parâmetros salvos"
> → totalErros=0 → PJC. Protegido por `test_inv62`. Relacionado: #80-M (base
> histórico da verba via click nativo + verificação da tabela, `test_inv61`).

## Regra obrigatória — Nenhuma ocorrência ATIVA fora do período da verba (21/12/2026) — NÃO REVERTER

> **Bloqueio em 93%** (0001534-42, 0001784-40, 0000343-59, 0001718-95): *"Todas
> as ocorrências da verba X devem estar contidas no período estabelecido na
> página parâmetro da verba"*. O período gravado estava certo; a grade era
> ainda a do contrato inteiro, criada pelo Expresso. **Nunca alargar o período
> da verba para contornar.**
>
> **Causa (medida no PJE-Calc 2.16.0 fora do servidor e no access log):**
> 1. o Regerar pós-parâmetros não rodava e o registro dizia "✓". O bot marcava
>    as verbas clicando em `selecionarTodos`, que dispara um POST próprio: com
>    ele em voo a modal não abre (reproduzido com atraso ≥ 0,6 s); logo depois
>    de um save A4J só o cabeçalho fica marcado e o servidor responde "É
>    necessário selecionar pelo menos uma Verba" (58 respostas no servidor com
>    o tamanho dessa recusa). O helper devolvia True nos dois casos;
> 2. depois do **clique em Verbas no menu lateral**, o Regerar responde
>    "Operação realizada com sucesso" e a grade gravada não muda, mesmo que a
>    listagem seja aberta pela URL em seguida; aberta **pela URL logo após
>    reabrir** o cálculo, o mesmo Regerar refaz a grade, com Manter ou com
>    Sobrescrever (banco lido após cada um: 10 de 10, em dois casos). O do fim
>    da Fase 4 vem depois de muitos cliques e não tinha efeito; com os do meio
>    recusados (item 1), sobrava só ele. Os casos que passavam tinham outros
>    Regerar depois da reabertura (os das INFORMADAS, na Fase 5.5). O motivo
>    interno (conversa Seam aberta pelo clique) é hipótese.
>
> **Regra:** antes de liquidar, nenhuma ocorrência ativa de verba principal
> mensal fora do período gravado, e todo mês do período com ocorrência.
>
> - **Helper `_regerar_com_modal_confirmacao`**: marca as linhas direto (sem
>   clicar em `selecionarTodos`), confere a seleção, espera a RESPOSTA do POST e
>   só devolve True com "Operação realizada com sucesso". Repete até 3 vezes;
>   se o POST saiu e a resposta não veio, não navega (#80-H). `somente=[nomes]`
>   regera só essas verbas e os reflexos delas.
> - **Etapa A** `_conferir_grades_apos_parametros` (Fase 5.4: cálculo
>   recém-reaberto, antes das edições de ocorrência): (1) abre a listagem pela
>   **URL** (`_navegar_menu`, NUNCA `_navegar_menu_via_click`) e regera TODAS as
>   verbas em Manter, que preserva o que já foi digitado nas INFORMADAS; (2)
>   relê a grade das verbas mensais de período menor que o cálculo; se alguma
>   não confere, reabre e repete, no máximo 2 vezes, com Sobrescrever só nas
>   CALCULADAS que não bateram. O Sobrescrever GLOBAL revertido no #72 (inv41)
>   continua proibido.
>   **O passo 1 não é só pelo período:** com a grade antiga a liquidação passa
>   e o valor pago do 13º, das férias e do aviso sai 0, e a média dos reflexos
>   sai errada (medido: R$ 4,2 mil a maior num caso, férias sobre
>   periculosidade 5.767,49 em vez de 4.165,82 noutro). Regerar com o cálculo
>   reaberto devolveu os valores certos nos dois.
> - **Etapa B** `_barreira_periodo_ocorrencias` (14.0b, depois dos filtros e
>   antes de competências ativas e valores mensais): ocorrência inteiramente
>   fora → desativada, salva e relida pelo `:ativo` (#80-CK), com pendência para
>   conferir os demais meses (vieram da grade antiga); parcialmente fora ou mês
>   sem linha → pendência, sem desativar (perderia dias devidos). Não regera
>   (#80-EG).
> - **Etapa C**: se a liquidação ainda devolver a mensagem, a barreira roda só
>   nas verbas citadas e liquida-se mais UMA vez (no lugar da 2ª tentativa
>   cega). Reflexo, verba não mensal ou erro persistente → para sem .PJC e diz
>   verba, período, meses a mais e meses faltando. É a única exceção a "uma
>   liquidação só" (#80-CX), e não refaz o filtro de férias.
> - **Conferência** (`pjc_leitura.conferir_valores`, `ocorrencia_periodo`):
>   ocorrência ativa fora do período e mês sem ocorrência; inativa não é erro.
>
> Testes: `tests/test_ocorrencias_fora_do_periodo.py`; `test_inv138` ajustado.

## Regra obrigatória — Multas e Indenizações: formulário confirmado, save verificado, conferência no PJC (20/12/2026) — NÃO REVERTER

> **0001097-98 (18–19/12/2026):** multa por litigância de má-fé na prévia e
> `<multas><Set></Set></multas>` no PJC, em duas execuções. A fase clicava
> "Novo" e procurava os campos na hora (`_aguardar_ajax` volta de imediato após
> clique A4J, #80-DX): 7 campos "não existe — pulando", "Botão não encontrado:
> salvar" (só ⚠) e "Fase 11b concluída". A conferência prévia × PJC não lia
> multas e respondeu ok.
>
> **DOM (`multas-indenizacoes.xhtml`, 2.14.0):** `incluir`/`salvar`/`cancelar`;
> `descricao` (60); select `credorDevedor`; `terceiro` (100); radio `valor`
> (INFORMADO|CALCULADO); calculado: select `tipoBaseMulta` + `aliquota`;
> informado: `dataVencimentoInputDate`, `valor2`, radio `correcaoMonetaria`,
> select `outroIndiceCorrecao`, checkbox `aplicarJuros`,
> `dataJurosAPartirDeInputDate`. Não há campo "Identificação". Correção e juros
> só existem no form da multa informada.
>
> **Bases (`BaseParaApuracaoDeMultaEnum`):** `PRINCIPAL` (valor da condenação:
> verbas corrigidas + juros + FGTS), `PRINCIPAL_MENOS_CONTRIBUICAO_SOCIAL`,
> `…_MENOS_PREVIDENCIA_PRIVADA`, `VALOR_CAUSA` ("Valor Corrigido da Causa" =
> valor da causa × índice trabalhista do ajuizamento à liquidação, sem juros).
> **Regra do usuário:** usar a base que a sentença manda (má-fé do art. 793-C →
> CALCULADO + `VALOR_CAUSA`); critério que o PJE-Calc não oferece → apurar e
> lançar INFORMADO.
>
> **Camadas:** prompt (§8.5, tabela comando × base, descrição ≤ 60); schema
> (values reais dos enums; nomes antigos aceitos por alias; INFORMADO exige
> vencimento); normalizer `_norm_multas_indenizacoes` (limites 60/100); prévia
> (a tela gravava `vencimento`/`indice_correcao`/`juros`/`base` e
> `RECLAMANTE_E_RECLAMADO`, que a automação não lia — agora os nomes do schema);
> bot (gate #80-H, form confirmado por `descricao`, campos relidos, save
> conferido pela mensagem E pela linha na listagem, retry ×3 com F+R na 3ª,
> Cancelar em recusa, 🛑 + pendência `multas_nao_lancadas`); `pjc_leitura`
> (`multas` no resumo e na conferência: ausente, sobrando, credor, valor,
> vencimento, alíquota, base, juros).
>
> **Custas:** "2% sobre a condenação" = base padrão `BRUTO_DEVIDO_AO_RECLAMANTE`,
> que já soma as multas devidas ao reclamante (`calcularBrutoDevidoAoReclamante`).
> `…_MAIS_DEBITOS_RECLAMADO` soma também honorários do reclamado, INSS patronal,
> CS 0,5%/multa 10% do FGTS e multas a terceiros — nunca para valor da condenação.
>
> **Honorários sem a multa na base** (`modules/honorarios_sem_multa.py`): as
> bases "Bruto" dos honorários usam o mesmo total, que inclui a multa do
> reclamante, e o PJE-Calc não tem opção para excluí-la. Honorário com
> `excluir_multas_da_base: true` (não aparece na tela: não é campo do PJE-Calc):
> depois da liquidação a alíquota vira `aliquota_sentenca_pct × (bruto − multas)
> ÷ bruto`, vai para a prévia e a **reexecução** a lança (como a limitação à
> inicial). ⚠ A alíquota tem 2 casas (`RVLALIQUOTA NUMERIC(5,2)`): fica a até
> 0,005% da base do valor exato; o quadro mostra a diferença.
>
> **Validado em 20/12/2026** com a prévia do 0001097-98 contra o PJE-Calc
> 2.16.0 rodando fora do servidor (duas execuções): multa CALCULADA 2% sobre
> o Valor Corrigido da Causa = R$ 973,40 (48.669,94 × 2%), sem juros, salva na
> 1ª tentativa e lida do `<Multa>` do PJC; custas R$ 146,94 sobre 7.347,21
> (dano moral corrigido + multa); honorários 10% → 8,68% = R$ 637,74 (exato
> 637,38) e 5% → 4,34% = R$ 318,87 (exato 318,69) na reexecução. ⚠ Ainda sem
> execução no servidor. Testes: `tests/test_multas_indenizacoes.py`.

## PJE-Calc do servidor: versão 2.16.0 e tabelas atualizadas por rotina (20/12/2026)

> **Antes:** `pjecalc-dist` 2.14.0 com o banco restaurado, a cada início, de um
> modelo de 01/04/2026 no volume (IPCA e IPCA-E até 02/2026). "Atualizar Online"
> falhava: o Regional envia `RVLPARCELAFAIXAREDUCAO` (tabela do IR da Lei
> 15.191/2025), coluna que só existe a partir da 2.16.0. Liquidação em 12/2026
> saía com correção 1,0 nas parcelas vencidas depois de 02/2026.
>
> **Agora:** 2.16.0 (instalador do TRT-8, publicado em 25/06/2026, MD5
> `A3795D4074563CE36B39B209C2C6F207`) — a mesma versão dos cálculos definitivos
> do calculista.
>
> **O que muda entre 2.14.0 e 2.16.0** (comparação de páginas, classes e banco):
> - páginas: só `tabela-irpf.xhtml` e duas de Pagamento/Atualização — nenhuma
>   do fluxo da automação; `verba-calculo.xhtml` difere apenas pelo ajuste do
>   projeto. Catálogo do Expresso (170 linhas) idêntico depois de atualizado;
> - cálculo: IR pela Lei 15.191/2025 (isenção e redução) com desconto
>   simplificado automático, também nos honorários; juros de 2% a.a. e
>   precatórios (EC 136/2025); cartão de ponto (separação diurna × noturna);
>   o PJE-Calc passa a recusar a mesma tabela de correção combinada em
>   sequência; honorários/custas/multa mudam só para Cálculo Externo. A multa
>   devida ao reclamante continua somada no bruto (base de honorários e custas);
> - banco: colunas novas de IR (6 tabelas) e duas VIEWS da EC 136/2025 sobre
>   IPCA e SELIC.
>
> **Por que a tentativa de 05/2026 (2.15.1) falhou:** trocou só os JARs sobre o
> banco antigo; o `hbm2ddl=update` criou as "tabelas" da EC 136 vazias (no
> banco da versão elas são views) → NPE ao salvar Correção e Juros. **O banco
> base tem de ser o da versão.**
>
> **Peças que andam juntas** (`tests/test_versao_pjecalc.py`):
> - 3 JARs `pjecalc-{base,integracao,negocio}`, classes/relatórios da webapp e
>   `bin/pjecalc.jar` da mesma versão;
> - `persistence.xml` = o `persistence.xml.tmp` do instalador com
>   `hbm2ddl.auto=update` (lista as entidades novas);
> - ajustes do projeto preservados: `components.xml` (flush AUTO, timeouts),
>   `META-INF/context.xml` (H2 em modo servidor), `verba-calculo.xhtml`
>   (`conversationPropagation join`), `server.xml` (`deployXML`);
> - `pjecalc-dist/.dados/pjecalc.h2.db` = banco do instalador + "Atualizar
>   Online" (sem cálculo algum). A imagem o copia para `h2-base/` (fora do
>   volume `.dados`, que esconde o que a imagem traz) e `iniciarPjeCalc.sh`
>   restaura a partir dele.
>
> **Receita para a próxima versão:** extrair o instalador com `7zz x` (não
> executar), copiar `tomcat/webapps/pjecalc` por cima preservando os quatro
> ajustes, subir localmente (H2 `-tcp` + `org.apache.catalina.startup.Bootstrap`,
> Java 8, com as propriedades `-Dseguranca.pjecalc.tokenServicos` e
> `-Dseguranca.pjekz.servico.contexto` do `iniciarPjeCalc.bat`), rodar
> "Atualizar Online", comparar `TBVERBA` com a anterior e rodar a automação
> inteira contra essa cópia antes do deploy.
>
> **Rotina das tabelas** (`modules/tabelas_pjecalc.py`): "Atualizar Online"
> (`li_tabelas_sincronizar`, select `regional`, botão `atualizarOnline`; ~20 s)
> depois que o PJE-Calc sobe e uma vez por semana — os TRTs publicam duas vezes
> por mês. A resposta é lida no painel `.rich-messages`: "Operação realizada com
> sucesso" ou o alerta "Você já possui as tabelas … mais recentes" (nada a
> importar — também é resultado bom; na 1ª rodada no servidor a rotina esperava
> só "sucesso" e registrou falha depois de 10 min). Entra na fila única dos cálculos (`__tabelas_pjecalc__`); falha
> repete em 6 h e fica em `data/calculations/.tabelas_pjecalc.json`. Regional
> por `PJECALC_TABELAS_REGIONAL` (padrão TRT7); `PJECALC_TABELAS_AUTO=0` desliga.
> `pjc_leitura.taxas_do_relatorio` segue avisando quando a última taxa do
> relatório fica mais de dois meses atrás da liquidação.
>
> ⚠ As tabelas atualizadas mudam o padrão do Expresso de INTERVALO
> INTRAJORNADA para sem FGTS/INSS/IR (o banco de 04/2026 trazia com). A
> automação aplica as incidências da prévia nos dois sentidos.
>
> Validado em 20/12/2026 com a 2.16.0 rodando fora do servidor e a prévia do
> 0001097-98: duas execuções completas, multa 2% sobre o valor corrigido da
> causa sem juros, custas sobre dano moral + multa, IPCA até 11/2026.
>
> **No servidor (20/12/2026):** container reiniciado com a 2.16.0, início sem
> erro, banco restaurado de `h2-base/` (IPCA e IPCA-E até 11/2026, nenhum
> cálculo residual) e "Atualizar Online" respondendo em 7 s. ⚠ Nenhum cálculo
> real executado ainda na versão nova.

## Regra obrigatória — Comentários da verba: no máximo 255 caracteres (19/12/2026) — NÃO REVERTER

> **Regra do usuário:** o comentário de cada verba tem de caber no campo
> "Comentários" da página da verba, senão a informação não é gravada inteira.
>
> `verba-calculo.xhtml`: `<h:inputTextarea id="comentarios">` com
> `limitarTextArea(this, 255)` (JS, não é atributo `maxlength` — o #80-O não o
> alcança). Medido em produção: 207 de 2.018 comentários de verba passavam de
> 255 (máximo 592) e eram cortados no meio da frase.
>
> **Camadas:** prompt (`NO MÁXIMO 255 CARACTERES`, estilo telegráfico, sem
> transcrever a sentença); normalizer `_norm_limite_comentarios` (último passo:
> `limitar_comentario` junta quebras de linha, corta na última palavra e põe
> "…" — verbas e `parametros_override` dos reflexos); `limitacao_inicial._comentario`
> usa a mesma função; prévia com `maxlength="255"` e contador; bot aplica o
> mesmo limitador (no-op em prévia normalizada), relê o campo e avisa (⚠) se
> o texto não ficou como na prévia. Testes: `tests/test_limite_comentarios.py`.
>
> ⚠️ Vale só para a página da VERBA. O campo Comentários dos parâmetros do
> cálculo tem regra própria (abaixo).

## Regra obrigatória — Comentários dos PARÂMETROS DO CÁLCULO: frase de JG intacta + periciais a cargo da União (19/12/2026) — NÃO REVERTER

> **Regra do usuário:** havendo honorários periciais suportados pela União
> (gratuidade de justiça), registrar comentário ao lado do comentário dos
> honorários advocatícios, se houver, dentro do limite do campo. **A frase já
> configurada dos honorários advocatícios (suspensão de exigibilidade, JG) NÃO
> é encurtada.** Essas mensagens vão no campo Comentários dos **parâmetros do
> cálculo** (`calculo.xhtml`, 255, prévia `parametros_calculo.comentarios_jg`)
> — não no comentário de verba.
>
> **Regra geral do aplicativo (usuário, 19/12/2026):** quando a União suporta
> os honorários periciais, o valor NÃO entra no cálculo — nenhuma das partes o
> paga. Fica apenas o registro no comentário do cálculo. Nunca lançar esse
> honorário na página Honorários, nem como devido pelo reclamante.
>
> O PJE-Calc só oferece Reclamante/Reclamado em `tipoDeDevedor`: honorário com
> `tipo_devedor=RECLAMANTE_ARCADO_PELA_UNIAO` não tem como ser lançado.
> `_norm_comentarios_calculo` (substitui a chamada direta a
> `_norm_comentarios_jg`) retira-o de `honorarios[]` e acrescenta, DEPOIS da
> frase de JG, a versão mais completa de "Honorários periciais de R$ X (perito
> N) a cargo da União …" que couber no espaço restante (5 degraus, até
> "Honorários periciais a cargo da União."). Sem espaço, nada é acrescentado
> (log). Idempotente: sem honorário de origem a frase gravada é mantida. O
> prompt ensina o devedor União; o bot não mudou.
>
> A prévia ligava o campo Comentários a `parametros_calculo.comentarios`, que
> ninguém lê — o texto gravado pelo bot (`comentarios_jg`) não aparecia na
> revisão. Agora o campo mostra e edita `comentarios_jg`.
>
> ⚠️ Em produção, 16 de 289 frases de JG passam sozinhas de 255 (nomes longos,
> máx. 370) e são cortadas pelo PJE-Calc; por determinação do usuário não são
> encurtadas. Testes: `tests/test_limite_comentarios.py`.

## Dano moral atualizado desde o ajuizamento e periciais da União lidos da sentença (20/12/2026)

> **0001097-98:** a prévia saiu com o dano moral no DESLIGAMENTO (o comentário
> da própria extração dizia "desde o ajuizamento") e sem os honorários
> periciais a cargo da União, que só apareciam na última linha do dispositivo.
> As duas correções foram feitas à mão na prévia e levadas à extração a pedido
> do usuário.
>
> **Dano moral.** O PJE-Calc corrige a verba a partir da data da ocorrência.
> Quando a sentença manda atualizar só a partir do ajuizamento (ADC 58 +
> E-RR-202-65.2011.5.04.0030 da SDI-1, afastado o critério cindido da Súmula
> 439) e o ajuizamento é posterior à dispensa: `ocorrencia_pagamento=MENSAL`,
> `periodo_inicio = periodo_fim = data do ajuizamento` (um dia → uma ocorrência
> com o valor informado; data posterior à dispensa só é aceita com MENSAL).
> Validado nas execuções 5 e 6 do caso (índice 1,010003694; no desligamento o
> bruto saía R$ 14,41 maior). Prompt (`DANO MORAL ATUALIZADO DESDE O
> AJUIZAMENTO`) + normalizer `_norm_dano_moral_no_ajuizamento`, que só age com
> sinal: o texto da sentença cita o precedente, ou a extração pôs o início do
> período no mês do ajuizamento. Sentença silente ou que aplica a Súmula 439
> fica no DESLIGAMENTO; a preferência `dano_moral_sumula_439=sim` também.
> ⚠️ Ajuizamento mais de 100 dias depois da dispensa não foi executado no
> PJE-Calc (o término do cálculo passa a ser o ajuizamento).
>
> **Periciais da União.** `_norm_periciais_uniao_pelo_texto` (antes de
> `_norm_comentarios_calculo`): se o texto da sentença traz "honorários
> periciais … pela/a cargo da União" (até 350 caracteres adiante; vale a última
> passagem) e a prévia não tem o honorário nem a frase, o honorário é reposto
> com devedor União — ou o pericial lançado contra o reclamante é corrigido — e
> vira a frase do comentário. Pericial devido pela reclamada não é tocado.
>
> Testes: `tests/test_dano_moral_ajuizamento_periciais_texto.py`.

## Regra obrigatória — Evolução salarial = OCORRÊNCIAS de 1 histórico, não N históricos (#80-L)

> **Quando um histórico salarial INFORMADO tem evolução de valores ao longo do
> tempo (`HistoricoSalarial.evolucao`), registrar UM ÚNICO histórico cobrindo o
> período todo e aplicar a evolução nas OCORRÊNCIAS MENSAIS — NUNCA criar N
> históricos separados (um por faixa/mês).**
>
> **Bug recorrente (0000712-53, 27/06/2026):** `_expandir_evolucao_historico`
> explodia a evolução em N históricos ("REMUNERACAO MENSAL" com 31 steps → 31
> históricos; "PISO SALARIAL" → 4). Poluía a listagem. A prévia estava correta
> (1 entrada por nome com `.evolucao`).
>
> **Modelo PJE-Calc** (`historico-salarial.xhtml`): 1 histórico = Competência
> Inicial/Final + valor base + botão "Gerar Ocorrências" (`cmdGerarOcorrencias`)
> + tabela `listagemMC` com coluna `valor` editável por mês
> (`formulario:listagemMC:N:valor`; mês em `...:N:data`).
>
> **Fix:** `fase_historico_salarial` itera a prévia DIRETO (sem expandir); após
> "Gerar Ocorrências", `_aplicar_evolucao_ocorrencias_historico` seta o valor de
> cada mês conforme o step vigente (cada step vale até a competência do próximo).
> Os valores são setados via JS sem disparar change (evita tempestade A4J em
> históricos longos); o Save full-form persiste todos. NÃO reverter para a
> expansão em N históricos.
>
> Validado (0000712-53, H2): REMUNERACAO MENSAL=1, PISO=1 (não 35); ocorrências
> com valores evoluindo (PISO 1.727,26 em 2024, 1.827,96 em 01/2025). Protegido
> por `test_inv15` (reescrito) + `test_inv47`.

## Regra obrigatória — Evolução salarial NUNCA no histórico "ÚLTIMA REMUNERAÇÃO" (19/12/2026) — NÃO REVERTER

> **0001713-73 (19/12/2026):** a prévia trazia o histórico "ÚLTIMA REMUNERAÇÃO"
> com evolução (R$ 1.518,00 em 2025, R$ 1.621,00 em 2026); o .PJC saiu com
> R$ 1.621,00 em todos os meses, sem aviso. Não é falha do #80-L/#80-DJ: o
> PJE-Calc trava esse histórico. `historico-salarial.xhtml`: o `valor` de cada
> ocorrência tem `disabled` quando `registro.nome == 'ÚLTIMA REMUNERAÇÃO'`, o
> painel de competências/valor não é renderizado para ele e a coluna dele na
> Grade de Ocorrências também é desabilitada. O valor vem só da última
> remuneração de Dados do Cálculo.
>
> **Camadas:** prompt (salário que mudou → histórico "SALÁRIO BASE" com
> `evolucao`, nunca "ÚLTIMA REMUNERAÇÃO"); normalizer
> `_norm_ultima_remuneracao_com_evolucao` (antes do #80-EI): histórico com esse
> nome e evolução de valores diferentes é renomeado para "SALÁRIO BASE" (ou
> "SALÁRIO CONTRATUAL" se o nome já existir) e as referências das verbas
> (`historico_nome`, `base_historico_nome`, `bases_compostas`) acompanham — o
> bot então o cria e aplica a evolução mês a mês (#80-L); bot: prévia antiga
> que chegue com evolução no default loga 🛑 na Fase 3. Evolução de valor único
> fica como está. ⚠️ Não validado em execução real. Testes:
> `tests/test_ultima_remuneracao_evolucao.py`.

## Regra obrigatória — FÉRIAS + 1/3: multiplicador = terço exato (19/12/2026) — NÃO REVERTER

> **Regra do usuário.** 0001713-73: 10/12 de R$ 1.621,00 + 1/3 = R$ 1.801,11;
> com multiplicador 1,33 o .PJC saiu R$ 1.796,61 (0,25 % a menos). A verba
> principal FÉRIAS + 1/3 usa `multiplicador = 1.33333333` (o campo aceita 8
> casas; o bot as grava, #80-EH). Prompt instrui; normalizer
> `_norm_ferias_terco_exato` troca só o 1,33 exato (limitação à inicial, dobra
> ou outro valor da revisão ficam). Vale também para os reflexos de férias:
> o Manual (#80-AG) nasce com 1,33333333 no bot e o `outro_valor_multiplicador`
> 1,33 da prévia é trocado; onde este arquivo cita 1,33 para o reflexo de
> férias, leia o terço exato (o reflexo de checkbox já usa o padrão do
> PJE-Calc). Não validado
> em execução real. Teste: `tests/test_ultima_remuneracao_evolucao.py::test_ferias_terco_exato`.

## Regra obrigatória — Incidências do histórico salarial na prévia (#80-EI) — NÃO REVERTER

> **Regra do usuário (10/11/2026):** CS/INSS do histórico quase nunca — a JT só
> executa contribuição sobre as parcelas da CONDENAÇÃO. FGTS do histórico só
> quando a sentença manda apurar o FGTS do contrato (com ou sem dedução de
> recolhidos), apenas nos históricos do salário EFETIVAMENTE praticado e sem
> dupla incidência (piso/paradigma ficam fora; componentes homônimos
> sobrepostos contam uma vez). Tudo na GERAÇÃO da prévia — o bot só aplica.
>
> **Camadas:** prompt (`INCIDÊNCIAS DO HISTÓRICO SALARIAL`, + sinal
> `fgts.incide_sobre_historico_contrato`), normalizer `_norm_historico_incidencias`
> (cs_inss=False salvo ordem expressa em `sentenca_texto`; fgts só com sinal:
> flag da IA, saldos/recolhimentos/deduzir, ou texto), defaults do schema e do
> template em False. Protegido por `test_inv176`.

> **Complemento (10/11/2026, 0001403-67):** o histórico **"ÚLTIMA REMUNERAÇÃO"**
> (default do PJE-Calc, nasce com INSS marcado) NUNCA recebe CS nem FGTS. O
> normalizer força `false/false`; o bot (`_desmarcar_incidencias_default_historico`,
> pós-Recentes) o desmarca no PJE-Calc mesmo quando a prévia não o lista —
> senão a liquidação bloqueia ("não possui valor cadastrado para todas as
> ocorrências da Contribuição Social"). Salário "por fora" com FGTS decidido
> conta como sinal de FGTS do contrato. Protegido por `test_inv176b`.
>
> **#80-EQ (05/12/2026, 0001484-16):** o desmarcar do bot falhava em 6 de 8
> execuções — abria o form por `link.click()` JS (inerte, Invariante 3) sem
> esperar; log "incideINSS desmarcado em 0 ocorrência(s)" + "Botão não
> encontrado: salvar" (só ⚠) e PJC com `incidenciaINSS=true`. Agora: gate
> #80-H, linha pela célula exata da `formulario:listagem`, click NATIVO em
> `alterarHistorico`, espera do checkbox `inss`, save verificado, retry ×3
> pelo sidebar; falha → 🛑 + pendência `historico_default_com_cs` no gate.
> `test_inv183`.
>
> ⚠️ **Deploy silencioso**: o workflow reportava sucesso com o `docker compose
> build` FALHO e o container seguia na imagem antiga (10 dias). Playwright `>=`
> baixou 1.65.0 (exige libatomic) → pinado em 1.64.1; o deploy agora usa
> `set -e`. Depois de todo deploy, conferir `docker inspect` (StartedAt).

---

## Regra obrigatória — Período da verba = LIMITES DA CONDENAÇÃO (#80-EJ) — NÃO REVERTER

> **Regra do usuário (04/12/2026):** *"o período da verba deve ser ajustado de
> acordo com os limites da condenação e não necessariamente sempre em
> coincidência com o período contratual ou com o período contratual limitado
> pela prescrição"* — respeitando as particularidades de cada parcela.
> Manual §9.2 ("Usuário pode ajustar" o período) e §9.9 (ocorrências geradas
> "conforme Período e Ocorrência"; desmarcar as não devidas).
>
> **0001484-16 (04/12/2026):** dispositivo condenou só o 13º proporcional de
> 2026 e as férias 2025/26 + 2026/27; os anos anteriores só com DIFERENÇAS
> REFLEXAS das comissões. A IA deixou o 13º 2021→2026 e `deferido=true` nos
> PAs gozados → PJC com 13º 2021–2025 (R$ 6.773,26) e férias 2021/22–2024/25
> (R$ 7.465,07) a maior. Sem janela, o filtro e a guarda do 13º não agiram.
>
> **Particularidades:**
> - **13º**: período = 01/01 do 1º ano deferido → dispensa, ocorrência
>   DEZEMBRO (a do ano da rescisão cai na dispensa; a projeção do aviso vem de
>   Dados do Cálculo — 13 avos medidos no PJC). O `_norm_13_ocorrencia_proporcional`
>   **NÃO reexpande mais ao contrato** (#72): mantém o período estreito e grava
>   a janela = o período como SALVAGUARDA (o filtro 14.0b inativa ocorrência
>   stale do Expresso; a guarda pós-PJC acusa). A "refutação" do período
>   estreito no #72 (LUCAS, 17/06) rodou ANTES do #76c, com todo Regerar no-op.
> - **FÉRIAS**: o escopo é `ferias.periodos[].deferido`; o período é
>   estreitado pelo #80-CY pela DATA DA OCORRÊNCIA (gozo/dispensa) — nunca pelo
>   início do PA deferido (o gozo do PA anterior cai dentro dele: 04/08/2025
>   no caso ⇒ início 05/08/2025).
> - **Fim do período** = dispensa para ocorrência não-mensal (#75/#80-EG).
>
> **Camadas:** prompt (`PERÍODO DA VERBA = LIMITES DA CONDENAÇÃO PRINCIPAL` +
> "DIFERENÇAS REFLEXAS NÃO ALARGAM O PERÍODO"); normalizer
> `_norm_escopo_condenacao_pelo_dispositivo` (lê o DISPOSITIVO via
> `sentenca_texto`; só age com sinal inequívoco: 13º cuja ÚNICA condenação
> principal é "proporcional de AAAA"; férias com PAs listados — ignora
> cláusulas de improcedência e de reflexos) + `_norm_13_ocorrencia_proporcional`;
> bot inalterado. Protegido por `test_inv177` (+ inv40/42 ajustados).
>
> **#80-EK — marco prescricional fixado na sentença.** Mesmo caso: a sentença
> somou os 141 dias de suspensão da Lei 14.010/2020 e fixou o marco em
> 30/04/2021 (quinquênio = 18/09/2021). O checkbox "Prescrição Quinquenal"
> impõe ajuizamento − 5 anos (e recusa data anterior); o #78 capava tudo e
> 4,5 meses de comissões se perdiam. Manual §5.2: "Data Inicial — limita o
> período do cálculo". `_norm_prescricao_marco_fixado_na_sentenca` (ANTES do
> #78): se a `data_inicio_calculo` emitida é anterior ao piso E aparece na
> sentença perto de "prescri" ⇒ `prescricao_quinquenal=false` (a Data Inicial
> carrega o marco). Sem esse sinal o #78 segue capando. Prompt instrui.
> `test_inv178`.
>
> **#80-EP (05/12/2026):** o checkbox "Prescrição do FGTS" faz o MESMO corte
> nos depósitos — o FGTS começava em 18/09/2021 com Data Inicial 30/04/2021
> (alerta "As ocorrências do FGTS iniciam em data diferente da Data
> Inicial…"; ~R$ 890 de FGTS + 40% a menos). Com o marco da sentença,
> `prescricao_fgts=false` também (inclusive em prévia já normalizada).
> `test_inv178` estendido.

---

## Regra obrigatória — Exclusões e Proporcionalizar: prévia nasce com o padrão do PJE-Calc; bot aplica nos DOIS sentidos (#80-EO) — NÃO REVERTER

> **0001484-16 (05/12/2026):** o bot só MARCAVA `aplicarProporcionalidadeAoValorDevido`
> e não aplicava as Exclusões (`excluirFaltaJustificada` /
> `excluirFaltaNaoJustificada` / `excluirFeriasGozadas`). O Expresso nasce com
> elas marcadas conforme a verba, então o default do PJE-Calc vencia a prévia
> em silêncio: SALDO INFORMADO 496,30 sem proporcionalidade saiu **R$ 49,63**
> (alerta "divergência entre valor devido e marcações"); COMISSÃO teve os meses
> de gozo cortados com a prévia mostrando as exclusões desmarcadas.
>
> **Padrão real (H2 `TBVERBA`):** COMISSÃO/HE/intervalos/adicional noturno/
> sobreaviso/in itinere/gorjeta/vale transporte = as três; adicionais
> (insalubridade/periculosidade/transferência…)/diferença salarial/
> gratificações/saldo/salário retido/feriado e RSR em dobro = faltas não
> justificadas + férias gozadas; demais (rescisórias, 13º, férias,
> indenizações) = nenhuma. Verba **Manual** nasce com as três desmarcadas
> (construtor de `VerbaDeCalculo`). Corpus: a IA deixa as três `false` em
> 2.137/2.161 verbas — é não-decisão, não escolha.
>
> **Fix:** `_norm_exclusoes_padrao_pjecalc` preenche o padrão da verba Expresso
> (só quando a IA não marcou nenhuma) e grava `padrao_pjecalc_aplicado=true`
> (campo novo em `VerbaExclusoes`) — depois disso o valor é decisão do revisor
> e a re-normalização da execução não o sobrescreve. O bot aplica Exclusões
> (só com o marcador) e Proporcionalizar nos dois sentidos; o id real de
> "Dobrar valor devido" é `dobraValorDevido` (o antigo `dobrarValorDevido` não
> casava com nada). Protegido por `test_inv182`.

---

## Regra obrigatória — Gozo de férias VERIFICADO e save da aba nunca silencioso (#80-EL) — NÃO REVERTER

> **0001484-16 (04/12/2026):** na aba Férias o início do gozo do PA 2022/23
> (02/10/2023) não fixou — o re-render A4J da linha anterior restaurou o
> default 02/05/2024 — e o fallback `fill+Tab` logava "✓" sem conferir. O
> save foi RECUSADO ("Data Final do Período de Gozo 1 deve ser igual ou maior
> que Data Inicial…"), a fase seguiu "concluída" e a aba INTEIRA ficou com os
> gozos default: a verba gerou a ocorrência do PA 2024/25 (gozo default
> 02/05/2026) — R$ 2.209,13 a maior.
>
> **Fix:** `_escrever_gozo_verificado` (escreve e relê no DOM; tentativas 2–3
> por teclado real; ordem fim→início quando o novo início passa do fim
> atual); antes de CADA save, re-confere todos os gozos declarados; recusa
> lida por `_mensagens_recusa_ferias` → retry ×3 → `🛑 #80-EL` + pendência
> `ferias_save_recusado` no gate. `_preencher_data_richfaces` só loga ✓ no
> fallback se o valor confirmou. Protegido por `test_inv179`.
>
> **Mesmo caso, 05/12/2026:**
> - **#80-EM — gate de férias casa o PA também pelo INÍCIO.** O fim do PA
>   proporcional é estendido pela projeção do aviso (03/12/2026 → 01/02/2027,
>   60 dias > 45) e o painel mandava zerar a ocorrência DEFERIDA. `test_inv180`.
> - **#80-EN — principal com " SOBRE " no nome não duplica reflexos.**
>   "DIFERENÇA DE ADICIONAL DE PERICULOSIDADE 30% SOBRE COMISSÕES" (adaptada de
>   ADICIONAL DE PERICULOSIDADE 30%): o prefixo do reflexo era cortado no
>   ÚLTIMO " SOBRE " → checkbox não casava → Manual deferido; o #80-BK depois
>   ativava o checkbox (rótulo já renomeado) e o Manual era criado mesmo assim
>   → Férias/13º/Aviso ×2. Agora o prefixo é o alvo sem " SOBRE <nome da
>   principal>" e o Manual deferido pula o que o #80-BK confirmou ativo.
>   `test_inv181`.

---

## Regra obrigatória — Página Férias morta no meio da edição refaz a fase (#80-ES) — NÃO REVERTER

> **0001484-16 (06/12/2026, teste do conector):** o bot re-selecionava a
> situação de TODAS as linhas, inclusive as que já estavam certas; cada troca
> dispara o A4J `mudarSituacao`. Access log: 5 POSTs em `ferias.jsf` no mesmo
> segundo, o 5º com **500** — `IllegalArgumentException: row is unavailable`
> (`SetDataModel`, "Error Rendering View ferias.xhtml"). A página virou erro
> interno e a fase seguiu: "situacao … campo não localizado" ×5, "#80-EL gozo
> NÃO fixou (DOM None)", "#80-CV botão Salvar não encontrado". A aba ficou com
> a sugestão default e a verba gerou a ocorrência do PA 2024/25 (gozo default
> 02/05/2026), que o #80-CX não conseguiu zerar. A mesma prévia tinha rodado
> sem erro na véspera — é intermitente.
>
> **Fix:** a situação só é trocada quando difere da tela, e o bot espera a
> resposta do POST antes da linha seguinte; se a página perde os campos,
> `FeriasPaginaMortaError` → `_ferias_com_recuperacao` faz F+R e refaz a fase
> (×3) → pendência `ferias_save_recusado`. O "Regerar Férias" tem
> `confirma()` no onclick: o click só abria o jConfirm (`#popup_ok`), nunca
> confirmado — agora é dispensado com a tabela populada e confirmado quando
> ela vem vazia. Protegido por `test_inv184`.

---

## Planilha do Cartão de Ponto — quantidades mensais importadas por CSV (22/12/2026)

> **Regra do usuário:** quando a sentença fixa QUANTIDADES (e não jornada) que
> variam de mês para mês, elas entram pela página Cartão de Ponto > Visualizar
> Cartão > "Importar - Gerar os Valores de Cartão de Ponto a Partir de Arquivo
> Externo" (manual §10.3). "X horas extras POR DIA" sem outro critério conta os
> **dias reais** de cada mês, nunca X × 22.
>
> | a sentença traz | lançamento |
> |---|---|
> | horários, escala | jornada no cartão (como sempre) |
> | quantidade igual todo mês | `quantidade` INFORMADA |
> | quantidade por dia, por faixa ou mês a mês (laudo, contracheque) | `planilha_cartao_ponto` + `IMPORTADA_DO_CARTAO` com o nome da coluna |
> | jornada E quantidade variável no mesmo cálculo | jornada no cartão; quantidades nas Ocorrências da verba |
>
> **Medido no PJE-Calc 2.16.0:** a importação APAGA jornada e critérios; a verba
> usa a quantidade da competência sem proporcionalizar nem descontar férias e
> faltas; mês ausente vale zero sem aviso; célula vazia recusa o arquivo;
> `10.5` é lido como 105 (só vírgula); até 16 colunas; o leitor é ISO-8859-1; a
> verba com duas colunas vinculadas SOMA as duas.
>
> **Camadas** (`modules/planilha_cartao.py`):
> - prompt §5.B: a IA emite `por_dia` (horas, dias da semana, feriados, faixa) e
>   não faz a conta; ou `valores` mês a mês;
> - normalizer (`normalizar`, depois de períodos, férias e cartões): multiplica
>   pelos dias reais, com os feriados da tabela do PRÓPRIO PJE-Calc
>   (`knowledge/pje_calc_official/feriados.json`: nacionais, estaduais,
>   municipais, Carnaval, Sexta-feira Santa, Corpus Christi), gozos, faltas,
>   admissão e dispensa. `valores_da_regra` guarda o último resultado: coluna
>   editada na revisão não é recalculada; a não editada acompanha férias e
>   faltas. Com jornada no mesmo cálculo, passa as quantidades para
>   `ocorrencias_override.valores_mensais[].quantidade` da verba;
> - schema: coluna inexistente, nome repetido, mês faltante e negativo viram
>   pendência em `campos_faltantes`;
> - prévia: tabela mês × coluna na seção Cartão de Ponto (aceita o CSV do
>   modelo) e coluna Quantidade na tabela de Ocorrências;
> - bot: `_importar_planilha_do_cartao` sobe o CSV, confere `tabOcorrencias`
>   célula a célula, retry ×3 com Fechar+Reabrir, pendência se falhar;
>   `_aplicar_valores_mensais_principal` passou a gravar a quantidade por
>   competência da PRINCIPAL (antes só os reflexos, #80-EF, e era ignorada em
>   silêncio);
> - conferência pós-PJC (`conferir_pjc`): quantidades e coluna de cada verba.
>
> **Defeito corrigido no vínculo da coluna:** em
> `_vincular_cartao_ponto_quantidade`, com a coluna declarada na prévia, o retry
> reselecionava pela heurística do nome e vinculava uma segunda coluna. Nos 99
> .PJC do servidor com vínculo não houve caso; no teste a HE 50% saiu
> R$ 14.338,75 em vez de 12.845,00.
>
> **Validado em 22/12/2026** no PJE-Calc 2.16.0 fora do servidor, com caso
> fictício e o código do app: (A) planilha com 2 colunas × 22 meses, HE 50% com
> `por_dia` e HE 100% mês a mês, todas as ocorrências iguais à planilha; (B)
> jornada + planilha, HE 100% nas Ocorrências, 22 de 22 iguais (alerta esperado:
> "Quantidade foi alterado após a geração das ocorrências"). A contagem de dias
> reais do app bateu nos 22 meses com a apuração da jornada equivalente feita
> pelo próprio PJE-Calc. **No servidor (0001718-95,
> 22/12/2026):** importação e vínculo certos e HE em ZERO — a grade ficou a
> antiga porque o Regerar não teve efeito, e a conferência não acusou. Com a
> Etapa A ("Nenhuma ocorrência ATIVA fora do período da verba") a mesma prévia
> deu 107,95 / 91,24 / 98,67 no PJE-Calc local; `conferir_pjc` passou a comparar
> a quantidade de cada ocorrência com a planilha. A planilha DEPENDE da Etapa A.
> ⚠️ Sem extração real pela IA com o prompt novo. Testes: `tests/test_planilha_cartao.py`.

---

## Regra obrigatória — Página Faltas: por clique no menu, conferida na listagem (24/12/2026) — NÃO REVERTER

> As faltas da prévia não entravam no cálculo (`<faltas>` vazio no PJC, só ⚠ no
> registro): férias e verbas saíam sem o desconto. Duas causas:
> 1. `fase_faltas` abria `falta.jsf` pela URL; sem o `iniciar()` do apresentador
>    o Salvar responde **500** (mesma classe do #80-CU em Férias);
> 2. "Falta Justificada" tem envio A4J próprio; com ele em voo o clique em
>    Salvar se perdia e a justificada não entrava.
>
> **Fix:** `_navegar_menu_via_click`; `expect_response` no checkbox e no Salvar;
> sucesso = linha (início, fim, justificada, reinicia) na listagem; até 3
> tentativas com reabertura, repetindo só as que faltam; o que não entrar vira
> 🛑 + pendência `faltas_nao_lancadas` (gate pós-PJC, que também compara a
> quantidade com `<faltas>`, e página do cálculo). A Data Final é escrita depois
> da Inicial (o blur desta sugere aquela).
>
> **Medido** no PJE-Calc 2.16.0 fora do servidor, automação completa, caso
> fictício: 5 de 5 faltas no PJC (justificadas com e sem texto); período
> aquisitivo com 9 faltas injustificadas com prazo 24, sugerido pelo PJE-Calc.
> Ensaios de 24/12/2026: 30 faltas; servidor com 1,5 s de atraso por envio;
> justificativa longa; faltas no dia da admissão e da dispensa — todas gravadas
> (listagem relida depois de reabrir). Fora do contrato ou coincidente com
> outra: recusada pelo PJE-Calc, vira pendência com o motivo dela. Sem execução
> no servidor.
> Testes: `tests/test_fase_faltas.py`.

---

## Regra obrigatória — Datas: um envio A4J por vez (24/12/2026) — NÃO REVERTER

> `_preencher_data_richfaces` disparava `change` e `blur` juntos. Na Data de
> Demissão os dois têm envio próprio (`oninputchange`, `oninputblur`): o segundo
> recebia **500** ("row is unavailable" em `ApresentadorCalculo`), a página
> morria na Fase 2 e o cálculo nunca era criado (sem .PJC). Mesma classe do
> #80-ES. Medido no PJE-Calc 2.16.0 local: 5 de 12 cálculos perdidos (4 de 6
> logo depois de ligar, 1 de 6 no cálculo seguinte); com a correção, 0 de 12 e
> nenhum envio simultâneo.
>
> **Fix:** `_aguardar_envios` conta os POST sem resposta (eventos `request` /
> `requestfinished` do Playwright) e espera cada um antes do próximo evento:
> entre `change` e `blur`, depois da data, e na Fase 2 depois de Estado,
> Município, Prescrição e Aviso. `_aguardar_ajax` não serve: volta na hora.
> Teste: `tests/test_envios_simultaneos.py` (Firefox real, página local).

---

## Andamento da automação (0–100%) — barra na página e avisos pelo conector (06/12/2026)

> `modules/progresso_automacao.py` deriva o percentual **do registro** da
> execução (marcos "Fase N —", "✓ Parâmetros 'X' salvos", "PJC_GERADO:") — o
> bot não é tocado. É monotônico (retry de fase não faz a barra voltar) e as
> verbas avançam por verba salva. Fonte única para:
> - a barra de `/instrucoes/v2/<sessao>` (`GET /api/progresso/v2/<sessao>`, a cada 5 s);
> - `pjecalc_status` (linha "Andamento: N% — etapa");
> - `pjecalc_acompanhar(sessao, ja_informado)`: espera até 40 s e devolve
>   quando o andamento cruza a próxima dezena. O conector **não consegue
>   enviar mensagens por conta própria** (HTTP pedido-resposta): o assistente
>   chama em laço e escreve uma linha a cada dezena. Por causa dessa espera,
>   `/mcp` roda as ferramentas em thread (`run_in_threadpool`).
>
> **Prévia confirmada depois da última execução (20/12/2026, 0001097-98):** a
> barra e o conector respondiam "100% — Concluído" lendo o registro da execução
> anterior, e a reexecução (que exige o clique, #80-DW) não tinha começado. A
> confirmação grava `meta.confirmada_ts`; se for posterior ao fim do registro e
> não houver execução em curso, o estado é `aguardando_reexecucao` (0%, "clique
> em ▶ Re-executar"), na página, em `pjecalc_status` e em `pjecalc_acompanhar`.
>
> Se o bot mudar o texto de um marco, o percentual deixa de avançar naquele
> trecho — os marcos estão em `tests/test_progresso_automacao.py`.

---

## Relatório do Cálculo em PDF após a liquidação (07/12/2026)

> Depois de gravar o .PJC, a Fase 15 (`_gerar_relatorio_pdf`) abre
> Operações > Imprimir (`relatorio-calculo.xhtml`) por CLIQUE no menu
> (`li_operacoes_imprimir`), marca o formato **PDF** (`formatoSaida`, enum
> `FormatoRelatorioEnum` PDF/HTML) e todos os relatórios habilitados
> (`tipoDeRelatorio`), e clica `imprimirConsolidado` com o `expect_download`
> registrado ANTES (o re-render A4J dispara `jsfcljs(linkDownloadConsolidado)`
> na hora, como no Exportar). Só aceita bytes `%PDF`; retry ×3 com reabertura
> pelos Recentes. Grava ao lado do .PJC (mesmo nome, `.pdf`) e loga
> `RELATORIO_PDF_GERADO:`. Falha NUNCA derruba o PJC e é sempre logada (🛑).
> Download: `GET /download/<sessao>/relatorio`; o conector
> (`pjecalc_resultado`) e a página do cálculo mostram o link.
> ⚠️ O id do item é `li_calculo_relatorios` (auditoria do DOM); o inferido
> `li_operacoes_imprimir` não existe e fazia o relatório nunca ser gerado
> (corrigido em 11/12/2026). Ainda não validado em execução real.
> `tests/test_relatorio_pdf.py`.
>
> **Download pela conversa, sem login:** `pjecalc_resultado` entrega o .PJC e o
> PDF por link ASSINADO `/mcp/arquivo/<sessao>/<pjc|pdf>/<expira>/<hmac>`
> (HMAC-SHA256 com o `segredo` do `acesso.json`, validade 24 h; trocar a senha
> invalida os links). A rota é aberta no `AcessoMiddleware` (a assinatura é a
> credencial); o link só é gerado para sessão da própria conta
> (`_exigir_sessao`). O .PJC passa pela mesma validação de liquidação do
> `/download`. `test_link_assinado_baixa_pjc_e_pdf_sem_login_e_vence`.

---

## CPF/CNPJ das partes direto do conector do PJe (26/12/2026)

> `modules/partes_pje.py`. A sentença quase nunca traz esses números e o
> conector de leitura do PJe não os mostra ao assistente. `pjecalc_receber_partes`
> emite um bilhete (uso único, 10 min, uma sessão, só na memória) e o conector do
> PJe envia as partes a `POST /mcp/partes/<bilhete>`.
> - Só escreve `processo.{reclamante,reclamado}.doc_fiscal`, só quando vazio, com o
>   número do processo igual ao da prévia e dígito verificador certo. Não passa pelo
>   normalizer: nada mais pode mudar. Havendo mais de uma parte no polo, só o nome
>   igual decide.
> - Prévia confirmada exige `reabrir`; em execução, recusa.
> - **O número não volta à conversa nem ao registro**: a resposta traz só a situação;
>   `pjecalc_conferir_previa` e as ferramentas de `_OCULTAM_DOCUMENTO` o ocultam; o
>   aprendizado ignora `doc_fiscal`. NÃO REVERTER.
> - O endereço deste servidor está fixo no conector do PJe: se mudar aqui, mudar lá.

## Leitura do .PJC e do relatório pelo conector + conferência com VALORES (11/12/2026)

> **Problema:** `pjecalc_resultado` só devolvia links; o assistente na nuvem não
> os baixa (a rede bloqueia), e a conferência prévia × PJC só via se as verbas
> existiam — deu ok com o 13º sem os pagos e a base do FGTS R$ 1.862,05 menor.
>
> `modules/pjc_leitura.py` (READ-ONLY; o bot não é tocado):
> - `resumo(pjc)`: por verba, cada ocorrência VIGENTE (a cópia
>   `ocorrenciaOriginal` é ignorada; inativa vem `ativa:false`); FGTS por
>   competência (`baseHistorico`, `baseVerba`, `depositado`; o valor é
>   calculado na leitura — o PJC não o guarda); CS, IR, honorários
>   (`baseHonorario`), custas, totais (`gprec`/`dadosEstruturados`). Datas em
>   UTC−3 (#80-DT).
> - `comparar(a, b)`: só o que mudou entre duas execuções.
> - `conferir_valores(previa, resumo)`: devido/pago por competência ×
>   `valores_mensais` (principais e reflexos); incidências FGTS/CS/IR de cada
>   verba; base das VERBAS do FGTS, total e por mês × esperada ((devido −
>   pago) das ocorrências ativas das verbas com FGTS na prévia, na competência
>   da ocorrência — fecha ao centavo nos 5 PJCs liquidados de referência); base
>   do HISTÓRICO: só incidência e presença por mês (o PJE-Calc proporcionaliza
>   as pontas e soma o 13º em dezembro; reconstruir pelo valor mensal bruto
>   dava falso alarme) — os números vão sempre na resposta;
>   honorários (alíquota, base para apuração, valor = base × alíquota) e
>   custas. Pendência = `{item, competencia, campo, esperado, encontrado}`. A
>   base de honorários/custas só é conferida por coerência interna (bruto =
>   líquido + INSS + IR do reclamante): ela é corrigida e não se reconstrói
>   dos valores nominais.
> - Histórico de execuções: sai do registro persistido da sessão
>   (`===== RUN` … `PJC_GERADO:` / `RELATORIO_PDF_GERADO:`) — cada execução já
>   grava um .PJC com data e hora no nome. Vale para execuções antigas.
>
> A execução grava `conferencia_valores` no `.fidelidade.json` (painel na página
> do cálculo e linhas "CONFERÊNCIA DE VALORES" no registro, com ⚠ — não 🛑, que
> o aprendizado lê como falha da automação). Conector: `pjecalc_ler_pjc`
> (modo resumo | integral | comparar; `execucao` por número ou horário; partes
> de ~30 mil caracteres com `offset`), `pjecalc_ler_relatorio` (texto do PDF por
> página) e `pjecalc_resultado` (execuções + conferência). Sigilo: só sessão da
> própria conta (`_exigir_sessao`), só arquivos apontados pelo registro DESSA
> sessão, nenhum link novo.
>
> **Relatório PDF nunca era gerado:** o bot procurava `li_operacoes_imprimir`
> (id inferido). O id real, na auditoria do DOM
> (`knowledge/pjecalc_dom_audit_trt7_2026-05-01.md`), é
> **`li_calculo_relatorios`** (rótulo "Imprimir"); o fallback por texto só
> olhava `li_operacoes*`. Corrigido em `_abrir_pagina_relatorio`. ⚠ Ainda não
> validado em execução real.
>
> ⚠ **O .PJC do Cidadão 2.15.1 NÃO guarda o quadro de totais** (`gprec` /
> `dadosEstruturados` só existem em exportações 2.14.0): líquido, INSS e IR
> totais só estão no relatório PDF. Sem o quadro, `totais` traz o bruto (base
> das custas ou dos honorários) e uma nota. Somas (FGTS, CS) usam o valor
> bruto do arquivo — arredondar mês a mês deslocava o total em um centavo.
>
> Testes: `tests/test_pjc_leitura.py`.

---

## INSS do reclamante: alíquota com o salário já pago no mês (29/12/2026)

> **Pedido do usuário (0001687-75):** a cota do reclamante saía só sobre as
> parcelas da condenação (faixa de 7,5%), porque os históricos vão sem INSS
> (#80-EI). Ele mandou somar o salário pago, sem cobrar INSS sobre ele.
>
> **O que o PJE-Calc faz** (`MaquinaDeCalculoDoInss`, 2.16.0): cota = parcelas ×
> alíquota EFETIVA de (salário pago + parcelas), limitada ao teto menos a cota do
> salário pago. Não é a diferença entre faixas.
>
> **Campo novo `salarios_pagos_cs[{competencia, valor_brl}]`** (topo da prévia, para
> não tirar a Fase 9 do modo "só visitar"). Vazio = comportamento anterior. Bot
> `_aplicar_salarios_pagos_cs`: coluna "Salários Pagos (Histórico)" das Ocorrências,
> depois de salvar a página CS e do Regerar, pulando a linha do 13º
> (`flag13Salario`), relida no DOM; falha → pendência
> `contribuicao_social_nao_aplicada`. Conferência: `cs_salario_pago`.
> #80-EI continua: histórico com `cs_inss=false`; ligá-lo contaminaria o 13º.
> `vinculacao_historicos_devidos.manual_por_periodo` clica `aplicar`, que não existe
> em parametrizar-inss.xhtml: não use para isto.
>
> Testes: `tests/test_salarios_pagos_cs.py`.

---

## Simples Nacional e atividade econômica da reclamada pelo CNPJ (06/12/2026)

> **Achado:** todo cálculo saía com Alíquota do Empregador **FIXA** (Empresa 20%
> + SAT 3%, Terceiros vazio) — o padrão do PJE-Calc — sem atividade nem Simples.
> O PJE-Calc tem a própria tabela de atividades (1.509 descrições, sem código
> CNAE) com Empresa/SAT/Terceiros por período (`TBATIVIDADEECONOMICA`,
> `TBALIQUOTARATPORATIVIDADE`); as descrições são as das subclasses do CNAE.
>
> **Campo novo `empregador_cs`** (irmão de `contribuicao_social`, para não tirar a
> Fase 9 do modo "só visitar" quando a CS é omitida): `atividade_economica`
> (descrição da tabela do PJE-Calc) e `periodos_simples[{inicio, fim}]` (MM/AAAA)
> — os dois campos reais da tela Contribuição Social > Ocorrências > Regerar.
>
> **Camadas:** `modules/consulta_reclamada.py` consulta a Receita (BrasilAPI) e
> casa a descrição do CNAE com `knowledge/pje_calc_official/atividades_economicas.json`
> (cópia da tabela do PJE-Calc; descrição repetida com SAT diferente não é
> escolhida). `aplicar_na_previa` roda na Etapa 2 da extração, só quando a
> sentença não trata de Simples/SAT/RAT e a prévia não traz o campo; o período
> vai até `data_termino_calculo`. Best-effort: falha de rede não impede a prévia.
> A Receita informa só a ÚLTIMA opção pelo Simples — período anterior é
> desconhecido (o conector avisa). Conector: `pjecalc_consultar_reclamada`.
> Bot: `_aplicar_empregador_cs` (radio `aliquotaEmpregador:0`, textarea
> `atividadesEconomicas` + suggestionbox, hidden `codigoAtividade`,
> `dataInicioSimples`/`dataTerminoSimples`, `cmdIncluirPeriodoSimples`, tabela
> `listagem`, `confirmarGeracao`), cada passo relido no DOM; falha cancela e
> loga 🛑. Testes: `tests/test_consulta_reclamada.py`.
>
> ⚠️ O RAT não é gravado na prévia: quem o aplica é o PJE-Calc, pela atividade.
>
> ⚠️ **O PJE-Calc recusa período do Simples que termina depois do mês corrente**
> ("Existem erros no formulário", sem linha na tabela) — medido em 06/12/2026:
> 06/2016–02/2027 recusado, 06/2016–12/2026 aceito e gravado
> (`TBINSSOPCAOSIMPLES`). A consulta já limita o fim ao mês corrente, mesmo
> quando o término do cálculo (projeção do aviso) cai depois.

---

## OJ 394 e limitação aos valores da inicial — só quando a SENTENÇA manda (06/12/2026)

> **Regras do usuário (06/12/2026).** Nenhuma das duas é aplicada por omissão.
> Validadas no PJE-Calc em 06–07/12/2026 com caso FICTÍCIO (0000123-38, PJC
> 004956): duas verbas de HE, repouso na base de 13º/férias/aviso só da
> "- OJ 394", redução lançada na reexecução e todas as parcelas ≤ inicial.
> Lições: (a) com o repouso na base o PJE-Calc RENOMEIA o reflexo ("<reflexo>
> SOBRE <verba> E REPOUSO SEMANAL REMUNERADO E FERIADO") e o XStream aninha o
> reflexo de repouso dentro dele — limitação e fidelidade tratam os dois;
> (b) o override de reflexo só procura na linha da verba DONA (duas verbas do
> mesmo alvo: o repouso entrou na base dos reflexos anteriores a 20/03/2023);
> (c) a passada extra do Expresso repete em erro transitório — no Manual a 2ª
> verba nasce sem reflexos; (d) a prévia em memória vem de `model_dump()`
> (`valor` é enum); (e) a limitação só REDUZ: se uma execução intermediária
> apurar a maior, o fator fica aquém do pedido (8.636 × 9.000 no teste).
>
> **OJ 394 SDI-1 (redação de 2023)** — gatilho: referência à OJ, ao precedente
> (**IRR 9 do TST** — IncJulgRREmbRep 10169-57.2013.5.05.0024, que superou a
> redação antiga só para horas a partir de 20/03/2023) ou à própria dinâmica (repouso
> majorado repercutindo em 13º/férias/aviso); menção negada não conta
> (`_menciona_oj_394`). No PJE-Calc basta incluir o reflexo de repouso na
> **base** dos reflexos de 13º, férias e aviso: o form do reflexo oferece em
> `baseVerbaDeCalculo` os outros reflexos ATIVOS e salvos da mesma principal
> (rótulo real "REPOUSO SEMANAL REMUNERADO E FERIADO  SOBRE <verba>", com dois
> espaços) + `incluirItemProp`, tabela `listagem2` — confirmado e salvo no
> cálculo de teste, depois desfeito. Campo: `parametros_override.bases_adicionais`
> do reflexo. Como a base vale para o período inteiro, `_norm_oj_394` (após o
> #80-EC) divide a verba que cruza **20/03/2023**: a 2ª, "<nome> - OJ 394",
> leva o repouso na base (mesmo mecanismo da Súmula 340, #80-DK). Bot:
> `_incluir_base_adicional_no_reflexo` (na sub-fase #80-ED), verificado na
> tabela. Em 473 PJCs do acervo nenhum reflexo tinha o repouso na base.
> Testes: `tests/test_oj_394.py`.
>
> **Limitação à inicial** (`modules/limitacao_inicial.py`) — por PEDIDO: cada
> principal e cada reflexo, individualmente; global só se a sentença
> determinar. Comparação nominal (devido − pago das ocorrências ativas do PJC,
> sem juros nem correção). O PJE-Calc não tem campo de limitação e o fator só
> existe depois de liquidar: ao fim da execução o quadro inicial × apurado ×
> fator vai para a página do cálculo e, havendo excesso, a **prévia** é
> ajustada (multiplicador × fator na verba CALCULADO; valor × fator na
> INFORMADO; `multiplicador_limitado` no reflexo; comentário "LIMITACAO A
> INICIAL: …") — a redução só é lançada na **reexecução**, que o usuário
> dispara (#80-DW). É a exceção consciente à "uma liquidação só". O reflexo é
> comparado já encolhido pelo fator da principal. FGTS e multa de 40% ficam
> fora do quadro por pedido. Bloco `limitacao_inicial` na prévia (seção
> própria: são dados da inicial para revisão, não campo do PJE-Calc). Testes:
> `tests/test_limitacao_inicial.py`.

---

## Regra obrigatória — Devido e pago POR COMPETÊNCIA vão na página de Ocorrências (11/12/2026) — NÃO REVERTER

> **Regra do juiz:** dedução GLOBAL da parcela (valor único) → bloco "Valor
> Pago" dos PARÂMETROS. Dedução MENSAL/POR COMPETÊNCIA → página de OCORRÊNCIAS
> da verba, linha a linha, depois de salvar os parâmetros. Vale para toda verba
> não única (mensal, 13º, férias, trimestral, semestral), CALCULADA ou
> INFORMADA. Verba de lançamento único (DESLIGAMENTO) fica só nos parâmetros.
>
> **Bug:** `verbas_principais[N].ocorrencias_override.valores_mensais` só tinha
> caminho no bot para verba INFORMADA. Em verba CALCULADA (13º
> expresso_adaptado, 3 execuções) era ignorado em silêncio: PJC com `pago` 0 em
> todas as ocorrências, e a conferência prévia × PJC dizia ok. A prévia também
> não mostrava o campo (a seção "Tabela de Ocorrências" gravava
> `tabela_ocorrencias`, que a automação nunca leu — removida da tela).
>
> **Camadas:**
> - **Prompt** (`DEDUÇÃO GLOBAL × POR COMPETÊNCIA`): `mes` = competência da data
>   da ocorrência (13º: `12/AAAA` e o mês da rescisão; férias: uma linha por PA,
>   na ordem); em verba CALCULADA o `valor_devido` é OMITIDO.
> - **Schema**: competência fora do período da verba é ERRO
>   (`_check_competencias_das_ocorrencias`). Normalizer: em verba CALCULADA,
>   `valor_devido: 0` ao lado de pago > 0 vira `null`.
> - **Prévia** (`htmlOcorrenciasVerba`): linhas geradas por período ×
>   ocorrência de pagamento, colunas Competência / Devido (vazio = calculado) /
>   Pago, e a escolha explícita global × por competência (uma zera a outra). Só
>   as competências preenchidas são gravadas.
> - **Bot** (`_aplicar_valores_mensais_principal`, seção 14.0b): roda DEPOIS de
>   todo Regerar (global — recria a grade, #80-CM) e dos filtros de escopo, e
>   não regera depois. Linha achada pela competência (MM/AAAA da Data Inicial;
>   competência repetida casa pela ordem). O campo Devido só é tocado quando
>   `valor_devido` veio preenchido — o blur dele chama `mudarValorDevido()` e
>   muda a ocorrência para valor informado. Releitura da grade após o save,
>   até 3 gravações; competência sem linha, linha inativa ou valor que não
>   fixou → pendência.
> - **Devido 0 em verba CALCULADA (21/12/2026):** campo vazio = calculado;
>   `valor_devido: 0` = zerar a ocorrência. O vazio era lido como zero e a ordem
>   nunca era gravada. Conferido no PJE-Calc 2.16.0: depois do save o campo
>   mostra "0,00" (não volta a vazio), então a releitura confirma sem repetir.
> - **Gate pós-PJC** (`_verificar_escopo_deferido_pjc`): `ocorrencias_divergentes`
>   (devido/pago da prévia × PJC, e pago em competência não listada) e
>   `ocorrencias_nao_aplicadas` — aparecem na página do cálculo e no
>   `pjecalc_resultado`.
>
> ⚠️ Ainda **não validado em execução real no PJE-Calc** (só com grade
> simulada). Alerta esperado na liquidação: "divergência entre o valor pago das
> ocorrências e as marcações" (não bloqueia). Testes:
> `tests/test_ocorrencias_por_competencia.py`.

---

## Parcela periódica (trimestral, semestral, anual em mês certo): MENSAL com os meses sem vencimento desmarcados (19/12/2026)

> **Regra do usuário:** para periodicidade que o PJE-Calc não tem como
> ocorrência própria, seguir o manual — §9.9: "Todas iniciam como Ativa.
> Usuário deve desmarcar as não devidas". A verba fica CALCULADA e MENSAL e só
> os meses de vencimento permanecem ativos.
>
> **Campos (em `parametros`):** `meses_de_pagamento` (1–12, o que a IA emite:
> semestral `[6, 12]`) e `competencias_ativas` (MM/AAAA, o que a automação
> aplica). Lista vazia = todas ativas.
>
> **Camadas:** prompt (`PERIODICIDADE REAL DA PARCELA`: fórmula sobre uma base
> e parcelas inteiras → CALCULADO + MENSAL + `meses_de_pagamento`; valor em
> reais ou parcela proporcional → INFORMADO + `valores_mensais`, #80-EE, que
> continua valendo); normalizer `_norm_competencias_ativas` (deriva as
> competências do período × meses; o que o revisor marcou prevalece; lista que
> cobre o período todo some); schema (só com ocorrência MENSAL, competência
> dentro do período, mês sem competência no período é erro); prévia (coluna
> **Ativa** na tabela de Ocorrências — campo real da página; marcar à mão
> zera `meses_de_pagamento`); bot `_aplicar_competencias_ativas` (14.0b, depois
> de todo Regerar e antes do devido/pago por competência: desmarca pela
> competência, relê o `:ativo` após o save, até 3 gravações; competência ativa
> sem linha, devida já inativa ou linha que não desmarcou → pendência); gate
> pós-PJC `competencias_ativas_divergentes` (ocorrência valorada fora dos meses,
> ou mês devido sem valor), no registro e na página do cálculo.
>
> ⚠️ **Não validado em execução real no PJE-Calc** (só com grade simulada).
> Parcela semanal/diária não usa o campo (é mensal, com a quantidade do mês).
> O conector não lista essa divergência em separado. Testes:
> `tests/test_parcela_periodica.py`.

---

## Regra obrigatória — Menus do reflexo são selecionados pelo RÓTULO (#80-ET) — NÃO REVERTER

> **0001484-16 (06/12/2026):** no form de Parâmetros do reflexo, "Período da
> Média" e "Tratamento da Fração de Mês" são `<h:selectOneMenu>` **sem id**
> (`verba-calculo.xhtml`, ~845–860). O bot procurava radios
> (`id*='FracaoDeMes'` / `periodoMediaReflexo`), não achava e pulava em
> silêncio: a prévia dizia `tratamento_fracao_mes=INTEGRALIZAR` e o PJC saía
> `MANTER`. Com Comportamento VALOR MENSAL, o reflexo de férias lê a principal
> no mês do gozo — já cortado pela exclusão de férias gozadas — e o 13º do ano
> da rescisão lê o mês parcial: férias sobre comissões R$ 0–414,81 em vez de
> R$ 2.666,67; 13º/2026 R$ 216,67 em vez de R$ 2.166,67.
>
> **Fix:** `_selecionar_menu_por_rotulo(rotulo, valor)` — select localizado
> pelo `<label>`, opção pelo value do enum (fallback pelo texto), valor relido
> no DOM; select ausente ou valor não fixado entra em `falhas` no log do
> #80-ED. Validado na reexecução (PJC 194939): férias sobre comissões
> R$ 2.666,67 em todos os PAs (1.777,78 no proporcional) e 13º/2026
> R$ 2.166,67. Protegido por `test_inv185`.

---

## Regra obrigatória — Confirmação e execução normalizam COM o texto da sentença (#80-ER) — NÃO REVERTER

> **06/12/2026 (0001484-16, teste do conector):** a prévia nasce na Etapa 2 com
> `normalize_v2_json(..., sentenca_texto=...)`, mas a confirmação
> (`confirmar_previa`) e a execução (`executar_v2_como_generator`)
> re-normalizavam SEM o texto. Tudo que o normalizer decide pela sentença
> (FGTS do histórico #80-EI, Súmula 340 expressa #80-DR, marco prescricional
> #80-EK, escopo do dispositivo #80-EJ) podia ser desfeito em silêncio — a
> prévia mostrava FGTS no histórico COMISSÕES e o bot recebia `false`.
> Violação direta da fidelidade prévia↔automação.
>
> **Fix:** `texto_sentenca_da_sessao(sessao_id)` em `modules/webapp_v2.py`
> guarda o texto em `previa_v2/sentencas/<sessao>.txt` (a sessão de extração
> expira em 7 dias) e é passado ao normalizer na confirmação, na execução e na
> alteração pelo conector. Prévia vinda de JSON colado (`/processar/v2`) não tem
> texto: comportamento anterior. Protegido por
> `tests/test_webapp_mcp.py::test_confirmacao_e_execucao_normalizam_com_o_texto_da_sentenca`.

---

## Regra obrigatória — Saldo do FGTS na base da multa, sem dedução (06/12/2026) — NÃO REVERTER

> **0001484-16 (teste do conector):** rescisão indireta com "multa de 40% sobre
> o montante dos depósitos realizados durante o contrato". O saldo do extrato
> entra em "Saldo e/ou Saque" e a Base da Multa vai para "Devido (+) Saldo" —
> **sem** "Deduzir do FGTS" (os depósitos são do salário de folha; o FGTS devido
> no cálculo é o das diferenças). Dois defeitos impediam isso:
>
> 1. o select "Base da Multa" da prévia gravava `fgts.multa.base_multa`, campo
>    que ninguém lê — o bot usa `fgts.incidencia`. A edição na tela era
>    ignorada. O select agora grava `fgts.incidencia`.
> 2. o bot marcava "Deduzir do FGTS" sempre que havia saldo (`or saldos`),
>    mesmo com a prévia em `deduzir_do_fgts=false`. Agora aplica o campo nos
>    dois sentidos; o normalizer (`_norm_fgts`) mantém `deduzir_do_fgts=true`
>    quando a base da multa não usa o saldo (senão o saldo seria inócuo —
>    comportamento anterior preservado, `test_inv95`).
>
> Validado no PJE-Calc em 20/12/2026 (0001723-20) e ensinado no prompt desde
> então — ver "FGTS e multa de 40% do contrato: só pela página FGTS". Protegido por
> `tests/test_webapp_mcp.py::test_saldo_fgts_sem_deducao_so_quando_a_base_da_multa_usa_o_saldo`.
> Extrato fictício usado no teste: `docs/exemplos/extrato_fgts_simulado_0001484-16.csv`.

---

## FGTS já depositado, mês a mês: coluna "Recolhido" das Ocorrências do FGTS (23/12/2026)

> **Quando usar:** a sentença manda apurar o FGTS do contrato (ou diferenças)
> com dedução do que foi depositado, e há extrato analítico com o depósito de
> cada competência. Só o saldo total → continua em "Saldo e/ou Saque". FGTS só
> como reflexo das verbas → não usar (o depósito era do salário).
>
> **O que o PJE-Calc 2.16.0 faz (lido nas classes):** diferença = devido −
> recolhido **por mês**, com piso zero (`OcorrenciaDeFgts.getDiferenca`):
> depósito a maior num mês não abate outro. A multa "Sobre devido" incide sobre
> o devido inteiro, já com os meses recolhidos; "Sobre diferença", só sobre o que
> falta. O valor só sobrevive à liquidação com Tipo (Recolhido) = "Informado",
> que é posto pelo blur do campo (`depositadoAlterado`); calculado, é refeito.
> A grade só é recriada pelo "Regerar" da própria página.
>
> **Camadas:** campo `fgts.recolhidos_mensais[{competencia, valor_brl}]`
> (`recolhimentos_existentes` ficou como estava); prompt (`Depósitos do FGTS MÊS
> A MÊS`); normalizer `_norm_fgts_recolhidos_mensais` ("13/AAAA" soma em
> dezembro, mês repetido soma, mês anterior ao início do cálculo sai); schema:
> pendência se também houver saldo com "Deduzir", se nenhum histórico tiver
> incidência de FGTS ou se o mês for posterior ao fim, e aviso quando a base da
> multa também soma o saldo; prévia (tabela Ocorrência × Recolhido); bot
> `_aplicar_ocorrencias_fgts` (fim da Fase 8: abre pelo botão
> Ocorrências, grava, relê valor E tipo, até 3 gravações; falha → 🛑 + pendência
> `fgts_nao_aplicado`); conferência `fgts_recolhido` em `pjc_leitura`.
>
> **Um envio por mês:** focar o campo seguinte já dispara o blur do anterior;
> somar um `blur` sintético mandava dois POSTs sobrepostos e a página caía com
> 500 "row is unavailable" (como #80-ES). `el.blur()` + `expect_response`; se a
> página morre, a tentativa seguinte reabre o cálculo.
>
> **Medido em 23/12/2026** no PJE-Calc 2.16.0 fora do servidor, caso fictício
> (salário R$ 1.000,00, 26 meses recolhidos, R$ 2.170,50): 26 de 26 gravados,
> liquidação sem erro, "Recolhido" no relatório, 130,50 contra 80,00 devidos =
> diferença zero (sem abater outro mês), multa de 40% sobre o total devido,
> conferência sem pendência. ⚠️ Sem execução no servidor nem com extrato real.
>
> **13º:** dezembro só tem o 13º na base se o histórico o trouxer; senão o
> depósito do 13º fica fora (abateria o salário de dezembro).
> "Proporcionalizar FGTS" do histórico: ver a seção seguinte.
>
> Testes: `tests/test_fgts_recolhido_mensal.py`.

## Histórico salarial: "Proporcionalizar FGTS" desmarcado por padrão (23/12/2026)

> **Decisão do usuário:** desmarcado por padrão e visível na prévia. O PJE-Calc
> o traz marcado ao marcar FGTS (`marcarIncidenciasFGTS`) e o robô não mexia.
>
> **O que a opção faz** (`MaquinaDeCalculoDoFgts.liquidar`, 2.16.0): marcada,
> reduz a base do mês pelos dias de **férias gozadas**, de **faltas
> injustificadas** e **fora do contrato** (admissão, dispensa). Desmarcada, usa o
> salário cheio de todo mês — os três efeitos andam juntos.
>
> **Meses incompletos (regra do usuário):** *"é importante que a liquidação
> observe os meses incompletos pra evitar enriquecimento sem causa"*. Com a
> opção desmarcada, `modules/fgts_base_mensal.py` (última etapa do normalizer)
> preenche `fgts.bases_historico_mensais[{competencia, valor_brl, automatico}]`
> só nos meses de admissão, dispensa e falta INJUSTIFICADA, com a conta do
> PJE-Calc (`CalculoDoProporcionalizar`): dias ÷ 30 (÷ 28/29 em fevereiro), mês
> de 31 dias inteiro = 30. O início é o maior entre admissão e Data Inicial do
> cálculo. Não reduz: férias gozadas, falta justificada, parcela VARIÁVEL
> (já é o valor pago no mês) e salário que a evolução já trouxe proporcional.
> Linha editada na revisão (`automatico=false`) prevalece; as demais são
> refeitas a cada normalização. Base que depende de tabela que o app não tem
> (piso) sai em branco e a prévia fica incompleta. Mês todo de faltas = 0,01
> (com zero o PJE-Calc não muda o Tipo para "Informado" e usa o mês cheio).
> Prévia: tabela "Ocorrências do FGTS — Base (Histórico)". Bot
> `_aplicar_ocorrencias_fgts`: grava essa coluna e a "Recolhido" na mesma
> passada. Conferência: `fgts_base` por mês.
>
> **Medido em 23/12/2026** (caso fictício, PJE-Calc 2.16.0 fora do servidor;
> salário 1.000,00, 15/03/2020 a 10/01/2023, gozo de 30 dias, faltas
> injustificadas em 10/02 e 05–07/05/2021): bases 566,67, 964,29, 900,00 e
> 333,33, idênticas às do próprio PJE-Calc com a opção marcada; férias gozadas
> com base cheia (marcada: 428,57 e 566,67). 6 de 6 valores (base + recolhido)
> gravados e mantidos na liquidação; conferência sem pendência. Sem execução no
> servidor.
>
> **Camadas:** `historico_salarial[].incidencias.proporcionalizar_fgts` (schema,
> padrão `false`; prompt só manda `true` com ordem da sentença); prévia mostra o
> campo só com FGTS marcado, como o PJE-Calc; bot
> `_aplicar_proporcionalizar_fgts` nos dois sentidos, relido no DOM e conferido
> de novo antes do save (falha → 🛑); conferência compara com
> `aplicarProporcionalidadeFGTS` do PJC. Prévia antiga sem o campo = desmarcado.
>
> Testes: `tests/test_proporcionalizar_fgts.py`, `tests/test_fgts_base_mensal.py`.

## Regra obrigatória — FGTS e multa de 40% do contrato: só pela página FGTS, nunca como verba (20/12/2026) — NÃO REVERTER

> **Regra do usuário:** *"salvo nas verbas pós-contrato, o FGTS e a multa de 40%
> devem ser sempre apurados via página do FGTS."*
>
> **0001723-20 e 0001713-73 (16 e 19/12/2026):** a extração saiu certa; a
> verba autônoma (`MULTA DE 40% SOBRE DEPÓSITOS DO FGTS`, Manual, informada)
> nasceu numa alteração da prévia feita pelo assistente no conector
> (`pjecalc_alterar_previa`), para cobrar os 40% sobre depósitos já feitos sem
> abatê-los do FGTS devido. O caminho correto existia no bot (seção "Saldo do
> FGTS na base da multa, sem dedução", acima) mas não era ensinado, e nada
> recusava a verba. Varredura das 389 prévias: também 0000632-89 (verba `FGTS`
> do contrato inteiro, com PJC), 0001355-11 e 0000439-74.
>
> **Camadas:**
> - **Schema** (`PreviaCalculoV2._verifica_fgts_fora_das_verbas`,
>   `eh_verba_de_fgts`): verba principal cujo nome/alvo é FGTS ou
>   multa/indenização de 40% vira pendência em `campos_faltantes` (prévia
>   INCOMPLETA — não confirma nem executa; aparece em `pjecalc_validar`), com a
>   orientação do caminho. Permitida só a pós-contratual: `periodo_inicio ≥`
>   dispensa e `periodo_fim >` dispensa. Não casa "ADICIONAL DE INSALUBRIDADE
>   40%" nem a multa do art. 467.
> - **Prompt** (`FGTS e multa de 40% SEMPRE na seção FGTS`, que o guia do
>   conector também entrega): 40% sobre depósitos já feitos sem abatê-los →
>   `fgts.saldos_a_deduzir` + `incidencia=SOBRE_TOTAL_DEVIDO_MAIS_SAQUE_E_OU_SALDO`
>   + `deduzir_do_fgts=false`.
> - Bot inalterado.
>
> **Validado em 20/12/2026** no PJE-Calc 2.16.0 fora do servidor, com a prévia
> do 0001723-20 corrigida (verba retirada, saldo R$ 363,46 em 04/11/2026, base
> "Devido (+) Saldo", sem dedução): FGTS 8% R$ 428,26 (não abatido), linha
> "SAQUE E/OU SALDO DE FGTS" R$ 363,46 e "MULTA DE 40% SOBRE FGTS (DEVIDO +
> SALDO E/OU SAQUE)" = 791,72 × 40% = R$ 316,69; liquidação sem erro,
> fidelidade 100%. ⚠️ Ainda sem execução no servidor. Sem caminho definido:
> multa de 40% JÁ DEPOSITADA a abater (0001713-73, R$ 673,50).
> O bot não lê `recolhimentos_existentes` (só o saldo) — não há dedução em
> dobro, ao contrário do que o registro do 0001723-20 afirma.
> Testes: `tests/test_fgts_fora_das_verbas.py`.

---

## Regra obrigatória — Anexos, prazo do aviso e recolhimentos do FGTS: nada se perde em silêncio (22/12/2026)

> Três perdas silenciosas achadas na comparação com as skills do Calc Machine.
>
> - **Anexos** (`webapp_extracao.py`): arquivo vazio ou acima de 15 MB
>   INTERROMPE o envio (400 com o nome do arquivo), no envio inicial e na
>   correção — antes era descartado sem aviso. O texto de DOCX/TXT/planilha era
>   cortado em 50 mil caracteres (a sentença perdia o dispositivo); agora o teto
>   é `_MAX_CHARS_DOC` (300 mil; planilha, 3.000 linhas por aba) e o corte é dito
>   à IA, que o informa nos bloqueantes do resumo.
> - **Prazo do aviso "Informado"**: os dias aparecem na prévia (campo
>   Quantidade, `prazo_aviso_previo_dias`). Sem número, `_norm_prazo_aviso_informado`
>   aplica a Lei 12.506 ANTES da prévia (anos completos pelo calendário; a conta
>   antiga do bot dava 30 em vez de 33 com 1 ano exato). O bot só lança. Sem dias
>   → prévia INCOMPLETA.
> - **`fgts.recolhimentos_existentes`**: o bot só lança "Saldo e/ou Saque". A
>   lista é convertida em saldo e esvaziada; de mesmo total que o saldo, sai; de
>   total diferente → prévia INCOMPLETA para o revisor decidir. A tela não
>   oferece mais acrescentar recolhimentos. O recolhido mês a mês (coluna
>   "Recolhido" das Ocorrências do FGTS) tem campo próprio desde 23/12/2026
>   (`fgts.recolhidos_mensais`).
>
> Testes: `tests/test_anexos_aviso_recolhimentos.py`. ⚠️ Sem execução no PJE-Calc.

---

## Regra obrigatória — Correção e juros da Fazenda Pública; SELIC nunca soma com outro índice (22/12/2026) — NÃO REVERTER

> **Orientação do usuário:** *"mantenha o que for mais adequado à Constituição, à
> lei e à jurisprudência."* A ordem expressa da sentença prevalece sempre.
>
> **Fazenda Pública (devedor PRINCIPAL).** O Tema 1191 ressalva "as dívidas da
> Fazenda Pública, que possuem regramento específico"; o app só conhecia o regime
> geral, e `_norm_correcao_caso_a_vs_b` o impunha a todo cálculo que cruzasse
> 30/08/2024. Regime (modelo do usuário "Dispositivo - sentença líquida"):
> - até 08/12/2021: IPCA-E + juros da poupança desde o ajuizamento (Tema 810);
> - de 09/12/2021 à expedição do requisitório: só SELIC, desde o vencimento da
>   parcela (EC 113/2021, art. 3º, redação original);
> - IPCA + 2% a.a. (EC 136/2025) só começa na EXPEDIÇÃO — fora do cálculo da sentença.
>
> Ente público SUBSIDIÁRIO: regime do devedor principal (OJ 382 SDI-1), salvo ordem
> da sentença. ⚠️ O critério entre a EC 136/2025 e o requisitório está no Tema 1484
> do STF (RE 1.620.626 e 1.623.818), sem tese em 22/12/2026: rever aqui e no prompt
> quando houver julgamento.
>
> **Camadas:** prompt (`Modelo FAZENDA PÚBLICA`: a IA só emite
> `regime_fazenda_publica: "EC_113"`, ou `"SENTENCA"` + todas as fases quando a
> decisão fixa outras); normalizer `_norm_correcao_fazenda_publica` (monta as fases
> UMA vez → `EC_113_APLICADO`, depois vale a revisão; sem o sinal da IA, age pelo
> bloco "condenação imposta à Fazenda Pública … 113/2021" da sentença, desde que ela
> não traga também o bloco do regime geral); prévia (lista todas as combinações de
> índice e de juros, como a tela do PJE-Calc); bot (`indices_adicionais`).
>
> **SELIC como JUROS + índice "Sem Correção"**, não como índice: o total é o mesmo
> (medido), mas os juros ficam separados do principal (base do IR).
>
> **Regime geral, ação anterior a 30/08/2024 — erro corrigido.** A configuração
> IPCA-E até 29/08/2024 + SELIC desde o ajuizamento SOMAVA os dois, o que o Tema 1191
> (item I) veda como bis in idem. Agora `_norm_selic_sem_outro_indice` põe "Sem
> Correção" do ajuizamento a 29/08/2024 e o IPCA volta em 30/08/2024.
>
> **Bot:** o `_JUROS_MAP` trocava JUROS_PADRAO, JUROS_POUPANCA e os juros simples por
> values que não existem em `JurosEnum`; e "Sem Juros"/"Sem Correção" não tinham rótulo
> para a conferência da linha.
>
> **Medido em 22/12/2026** no PJE-Calc 2.16.0 fora do servidor (caso fictício, duas
> parcelas de R$ 1.000,00 vencidas em 06/2021 e 03/2022, liquidação 31/12/2026):
> Fazenda com ação de 2025 = 61,5413% e 58,55% de juros (soma das taxas SELIC da
> tabela, pro rata de 12/2021); ação de 2021 = mais 1,70 ponto de poupança; regime geral com
> ação de 03/2023 = R$ 3.365,55 (antes R$ 3.575,94). ⚠️ Sem execução no servidor.
> Testes: `tests/test_juros_fazenda_publica.py`.

---

## Regra obrigatória — Honorários do reclamante sobre pedidos improcedentes: SÓ se a sentença determinar (22/12/2026) — NÃO REVERTER

> **Regra do usuário:** *"isso só se aplica se sentença determinar"*. O padrão da
> casa é a **base única** na sucumbência recíproca (valor da condenação para as duas
> partes, variando só os percentuais — modelo "Honorários advocatícios"). Existir
> pedido improcedente, ou a sentença não dizer a base, não autoriza outra base.
>
> **Com ordem expressa** ("10% sobre o valor atualizado dos pedidos julgados
> improcedentes", ou sobre o valor da causa): honorário INFORMADO = alíquota × soma
> dos valores da petição inicial, vencimento no ajuizamento. **A atualização é a mesma
> do crédito trabalhista (usuário, 23/12/2026):** índice trabalhista + "Aplicar
> Juros" — sem os juros, a fase da SELIC ficaria sem atualização. Falta o valor de um pedido → prévia INCOMPLETA com o nome
> dele; nunca valor inventado.
>
> **Por que não a base "Verbas que não compõem o Principal"** (nativa, só para
> honorário do reclamante): exige lançar a verba improcedente no cálculo, contra a
> regra de que toda verba tem alínea no dispositivo. O mapeamento antigo
> `SOBRE_O_VALOR_DA_CAUSA` → essa base estava errado e foi retirado.
>
> **Camadas:** prompt (`SÓ SE A SENTENÇA DETERMINAR`, campo `pedidos_improcedentes`);
> normalizer `_norm_honorarios_sobre_improcedentes` (com o texto da sentença, sem
> passagem de honorários que fixe essa base → volta a CALCULADO/BRUTO; valor já
> preenchido ou troca para CALCULADO na revisão prevalecem); schema
> (`data_vencimento`, `correcao_monetaria`, `outro_indice_correcao`, `aplicar_juros`
> do honorário INFORMADO); prévia (os quatro campos); bot
> `_aplicar_correcao_juros_honorario` (relidos no DOM, falha → 🛑). Honorário
> informado sem esses campos segue como antes (vencimento no término do cálculo).
>
> A conferência do .PJC (`pjc_leitura`) compara também esses quatro campos.
>
> **Medido em 23/12/2026** no PJE-Calc 2.16.0 fora do servidor (caso fictício, bot
> completo, ação de 03/2023): 10% × R$ 50.000,00 = R$ 5.000,00 × 1,110205867 (IPCA
> desde 30/08/2024) + juros de 36,548% (SELIC e taxa legal desde o ajuizamento) =
> R$ 7.579,82; o crédito tem os mesmos índice e juros, mais a fase pré-judicial.
> ⚠️ Sem execução no servidor nem extração real de sentença com essa determinação.
> Testes: `tests/test_honorarios_pedidos_improcedentes.py`.

---

## Regra obrigatória — Integração de comissões: o repouso é REFLEXO da integração, não verba autônoma (20/12/2026) — NÃO REVERTER

> **Regra do usuário:** quando a sentença defere a integração de comissões já
> pagas com reflexos em repouso semanal remunerado, aviso, férias, 13º e FGTS +
> 40%, lança-se UMA verba de integração (`COMISSÃO`, que **não compõe o
> principal**) e o repouso é só mais um dos reflexos marcados nela.
>
> **Duas situações, que não se confundem (usuário, 20/12/2026):**
> 1. **Comissões pagas sem registro** (fora da CTPS e dos contracheques): a
>    pretensão é o próprio reconhecimento do pagamento; a sentença manda
>    integrar com reflexos → verba de integração + reflexos, repouso incluído.
> 2. **Comissões pagas e registradas, sem o repouso sobre elas:** a condenação
>    trata especificamente do repouso do comissionista (com ou sem reflexos) →
>    aí, e só aí, a verba autônoma `REPOUSO SEMANAL REMUNERADO (COMISSIONISTA)`.
>
> **0001534-42 (10/12/2026):** a extração emitiu a verba autônoma de repouso
> (R$ 7.949,47, compondo o principal) com reflexos próprios em 13º (674,63),
> férias (898,73) e aviso (194,85) — reflexo sobre reflexo, R$ 1.768,21 a maior
> — ao lado de `COMISSÃO - INTEGRAÇÃO` sem o reflexo de repouso. Mesmo padrão
> no 0000440-78. O prompt não tinha regra para integração de comissões pagas.
>
> **Camadas:** prompt (`Integração de COMISSÕES já pagas: o repouso é REFLEXO da
> integração`); normalizer `_norm_rsr_comissionista_como_reflexo` (logo após a
> multa 467): havendo verba de integração (alvo COMISSÃO/GORJETA) sobre o MESMO
> histórico, a verba de repouso do comissionista é retirada com os reflexos
> dela e a integração ganha o reflexo `REPOUSO SEMANAL REMUNERADO SOBRE <verba>`
> (checkbox). Sem verba de integração nada é tocado. Bot inalterado.
>
> **Validado em 20/12/2026** no PJE-Calc 2.16.0 fora do servidor, com a prévia
> do 0001534-42: o reflexo "REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE COMISSÃO
> - INTEGRAÇÃO" saiu R$ 7.949,47 em 59 ocorrências — idêntico ao da verba
> autônoma —, os reflexos sobre o repouso não existem mais, 13º e férias sobre
> a integração ficaram iguais (3.116,00 e 4.154,66); liquidação sem erro,
> fidelidade 100%. ⚠️ Ainda sem execução no servidor. As regras aprendidas
> 384–389 (PJC definitivo do mesmo caso) dizem o mesmo; a 384 foi reescrita com
> as duas situações. Testes: `tests/test_rsr_comissionista_reflexo.py`.

---

## Regra obrigatória — Condenação SÓ de FGTS: `verbas_principais` VAZIA é válida (#80-DV)

> **A prévia NÃO pode exigir "ao menos 1 verba principal".** A condenação pode
> ser apenas de FGTS, ou FGTS + multa de 40% — tudo lançado na seção FGTS
> (`fgts.tipo_verba`, `fgts.multa`, `saldos_a_deduzir`). O PJE-Calc liquida
> sem verba alguma.
>
> **0000050-89 (JOSE WILSON, 19/09/2026):** dispositivo condena só FGTS de
> 12/2025 e 01/2026 + multa de 40%. A IA emitiu corretamente
> `verbas_principais: []`; o `validarPrevia()` do template bloqueava o
> Confirmar com "Verbas Principais: ao menos 1 verba deferida" e o revisor
> teve de inventar um SALDO DE SALÁRIO não condenado, que foi parar no PJC.
>
> Todo o resto já aceitava a lista vazia: schema (`default_factory=list`),
> normalizer, `fase_verbas` ("Sem verbas principais — pulando") e a guarda
> anti-PJC-fantasma (só age com verbas esperadas > 0). Trava removida do
> template. Protegido por `test_inv162`.

---

## Regras obrigatórias — 5 fixes do caso proc. 0001876-87.2025 (0000725-37, 03/10/2026) — NÃO REVERTER

> Auditoria sentença → prévia → PJC gerado → PJC definitivo (pergunta do
> usuário: "o reflexo em férias + 1/3 da diferença salarial CCT 2023/2024 dá
> sempre zero"). O gerado liquidou **~R$ 280 mil**; o definitivo, R$ 31 mil.
> Cinco causas, todas estruturais. Testes `test_inv166`–`test_inv170` +
> `tests/test_prompt_invariants.py` (4 novos).

### 1. Valor pago ⇒ `gerar_reflexa`/`gerar_principal` = DIFERENCA (#80-EA)

A IA emitiu as duas DIFERENÇAS SALARIAIS (piso CCT × salário pago,
`valor_pago.tipo=CALCULADO`) com `gerar_reflexa=DEVIDO`. "Gerar Reflexa:
Devido" faz os reflexos incidirem sobre o DEVIDO BRUTO (piso inteiro,
R$ 2.808,98) em vez da diferença (R$ 195,09): 13º/férias/periculosidade/HE
saíram ~14× maiores. Normalizer `_norm_gerar_diferenca_com_valor_pago`
(exceto verbas de DEDUÇÃO — #80-AD) + prompt.

### 2. Férias INDENIZADAS num PA antigo ZERA o reflexo (#80-EB) — a resposta à pergunta

A IA marcou os PAs 2020/21, 2021/22 e 2022/23 como `INDENIZADAS` (usou a
situação como sinônimo de "deferido", #80-DC). O PJE-Calc apura férias
INDENIZADAS **na data da rescisão, com a remuneração da rescisão** (CLT art.
146): a diferença salarial já não existia em 04/2026 → base 0 → reflexo
R$ 0,00. Comprovado no definitivo: PAs 2020/21 e 2021/22 trocados para
GOZADAS deram R$ 65,03 + R$ 151,73 (média do PA); o PA 2022/23 ficou
INDENIZADAS e seguiu zerado "mesmo após várias tentativas". Regra (manual
§7): concessivo encerrado em/antes da dispensa ⇒ GOZADAS. Normalizer
`_norm_ferias_situacao_coerente_com_contrato` (ANTES do #80-DC/#80-CY;
preserva `deferido`; não coage se a sentença fala em férias não gozadas/em
dobro, se há verba de FÉRIAS cobrindo o PA ou gozo declarado) + corrige PA
completo para exatamente 1 ano (a IA gravou 26/08/2024→02/04/2026).

### 3. Reflexo sem checkbox no painel = `manual` COM fórmula (#80-EC)

O painel "Exibir" só pré-cadastra 13º / FÉRIAS / AVISO / MULTA 477 / 467 /
RSR. "ADICIONAL DE PERICULOSIDADE 30% SOBRE DIFERENÇA" e "HORAS EXTRAS SOBRE
DIFERENÇA" foram emitidos como `checkbox_painel` → 5 tentativas → fallback
Manual com a fórmula GENÉRICA (div 1 / mult 1 / qtd 1): periculosidade virou
100% da base (R$ 29.868 em vez de R$ 563). Três defeitos no bot, corrigidos:
- `_vincular_verba_principal_no_reflexo`: o `includes()` vinculou o REFLEXO
  "13º SALÁRIO SOBRE DIFERENCA…" como base ("E 13º SALÁRIO" no nome; a base
  dobrava em dezembro). Agora candidato sem " SOBRE " nunca casa opção com
  " SOBRE "; verificação por IGUALDADE da célula; antes de re-adicionar,
  checa se a principal já está na tabela (o PJE-Calc remove a opção incluída).
- `_criar_reflexo_manual_tentativa`: honra `outro_valor_divisor/multiplicador`
  do override e deriva o multiplicador do % do nome (30% → 0,3; HE 50% →
  1,5; divisor 220 para verbas de hora). HE pagas ainda exigem a quantidade
  mensal dos holerites — 🛑 no log, nunca silencioso.
- `_configurar_reflexo` (#80-AL): o scan do painel era GLOBAL — a 2ª DIFERENÇA
  "confirmou" a periculosidade casando o reflexo Manual da 1ª verba e o seu
  nunca foi criado (fidelidade acusou). Restrito à linha dona
  (`window.__pjcPrincipalPrefix`).
Normalizer `_norm_reflexos_sem_checkbox_viram_manual` (DEPOIS do #80-AJ)
coage antes da prévia; prompt instrui.

### 4. Comportamento do reflexo: MÉDIA para principal variável/parcial (#80-ED)

O Expresso cria o reflexo com Comportamento VALOR MENSAL (lê a principal no
mês da ocorrência). O calculista trocou os 4 reflexos para MÉDIA PELO VALOR
(13º: período ANO_CIVIL; férias: PERIODO_AQUISITIVO) — 13º/2022 sobre
diferença de jan–fev/2022 = R$ 32,52 com média, R$ 0 com valor mensal. O
override de reflexo checkbox era um STUB ("pular nesta versão MVP"). Agora
`_aplicar_override_reflexo_checkbox` (sub-fase após o loop, como o #80-DY)
abre os Parâmetros do reflexo e aplica `comportamento_reflexo`,
`periodo_media_reflexo` (campo novo no schema), `tratamento_fracao_mes` e
`incidencias`, com radios verificados, save verificado, Cancelar em recusa e
Regerar Manter. Prompt instrui MEDIA_PELO_VALOR para HE/variáveis/parciais.

### 5. Fase 5 (ocorrências INFORMADO) abortou em 5/5 verbas (#80-EE)

Dump `pre_click`: o modal `formulario:msgAguardeContainer` ("Processando…")
ainda VISÍVEL após o Regerar SOBRESCREVER proativo — o bot só olhava
`formulario:msgAguarde` — e o click no linkOcorrencias colidiu com o lock
(HTTP 500; "NENHUMA das 4 strategies"). Resultado: Kit Natalino 32 ×
R$ 336,58 e cada multa normativa × N meses (R$ 55 mil a maior). Fixes:
(a) Regerar proativo só para verba Expresso com DESLIGAMENTO/período curto
(as 5 eram Manual/MENSAL — regra da seção "Regerar Ocorrências", ponto 2);
(b) espera do `msgAguardeContainer` + gate #80-H antes do click; (c)
`valor_pago` mensal dos `valores_mensais` vai no input `valorPago` da linha
(deduções da PLR eram descartadas); (d) normalizer
`_norm_informado_ocorrencia_unica_periodo_mes`: INFORMADO + MENSAL + um único
mês em `valores_mensais` ⇒ período = o mês (o PJE-Calc gera 1 ocorrência sem
depender da grade). Prompt: parcela semestral/anual = INFORMADO +
`valores_mensais` só nos vencimentos, nunca CALCULADO MENSAL (PLR 40% ×
60 meses = R$ 74 mil).

> **Validação end-to-end (4 execuções em 03/10/2026, PJC final 215106):**
> fidelidade 100%, liquidação sem erro, 13º 130,06 + 32,52 + 3,01, férias
> 65,03 + 151,73 + 4,01 (o reflexo "sempre zero" apareceu), periculosidade
> 563,84 + 10,84, HE 125,43, Kit 3 ocorrências, 4 multas com 1 ocorrência,
> PLR 10 semestres com as 4 deduções. Lições das execuções 2 e 3 (todas no
> código): (a) o alvo do override vem sem acento/ordinal ("13 SALARIO") e é
> PREFIXO dos reflexos das duas diferenças — normalizar NFD e casar o
> candidato MAIS ESPECÍFICO ("<tipo> SOBRE <nome_pjecalc>") primeiro; (b) a
> descrição truncada a 50 fica IDÊNTICA entre reflexos homônimos — dedup e
> verificação pelo nome completo da listagem; (c) o Regerar SOBRESCREVER
> proativo da Fase 5 é GLOBAL: só Expresso com DESLIGAMENTO/período curto e
> NUNCA após grade INFORMADO editada (apagou o Kit na execução 3).

### 6. Quantidade/valor MENSAL dos reflexos na grade da principal (#80-EF, 04/10/2026)

As horas extras pagas por mês (holerites) iam no form do reflexo Manual como
quantidade ÚNICA (média). O calculista as lança na seção "Reflexos" da grade
de Ocorrências da PRINCIPAL (`parametrizar-ocorrencia.xhtml`: `a4j:repeat
id="reflexos"`, nome em `label.labelOcorrencia` dentro de
`formulario:reflexos:N:panelReflexo`, linhas
`reflexos:N:listagem:M:termoQuantReflexo|valorDevidoReflexo|valorPagoReflexo`).
Agora o reflexo da prévia traz `ocorrencias_override.valores_mensais[]
.quantidade` (valor_devido opcional) e `_aplicar_quantidades_mensais_reflexos`
(Fase 5.5) grava linha a linha: seção casada pelo TIPO do nome OU do alvo
(substring e tokens, sem o %), seção única obrigatória (senão 🛑), meses não
listados = 0, save verificado, `_ocorrencias_editadas=True`, Regerar Manter.
Validado na execução 7: 8,18 / 10,40 / 33,18 / 32,16 h → R$ 125,58, idêntico
ao definitivo do calculista. Alerta esperado do PJE-Calc: "Quantidade alterado
após a geração das ocorrências" (cosmético). `test_inv171`.

> Ainda em aberto neste caso (ajustes do calculista, não do app): PLR com
> deduções zeradas e 1º sem/2021 incluído; HE 2023/2024 com o 13º somado na
> base; periculosidade 2021/2023 e HE sem incidências; 13º sobre diferença
> sem FGTS. Ver relatório da sessão de 03/10/2026.

---

## Regras obrigatórias — 4 fixes do caso proc. 0000448-36.2026 (0000448-36, 08/10/2026) — #80-EG — NÃO REVERTER

> Auditoria sentença → prévia → log → H2 → access log do Tomcat. O run
> terminou SEM PJC ("Todas as ocorrências da verba FÉRIAS + 1/3 devem estar
> contidas no período"), com o 13º AUSENTE, o AVISO PRÉVIO com os defaults do
> Expresso e a HE 100% zerada. Quatro causas, todas estruturais. Testes
> `test_inv172`–`test_inv174` + `test_prompt_invariants::test_aviso_previo_periodo_fim_na_demissao`.

### 1. "13 SALARIO" (sem º) rebaixava o 13º para MANUAL

A IA emitiu `expresso_alvo="13 SALARIO"`; `resolver_verba_expresso` não casava
"13º SALÁRIO" e o #80-AR rebaixou a verba para `manual`. O form Manual morreu
3× ("#80-BV form Manual morreu durante o A4J da base" — POST 500 `Timeout
trying to lock table TBVERBACALCULO`) e o cálculo liquidou sem o 13º. Fix:
`_normalizar_estrita` ignora o indicador ordinal (º/ª/°), o "o" após dígito e
mapeia "DÉCIMO TERCEIRO" → "13". **13º e FÉRIAS são SEMPRE Expresso.**

### 2. AVISO PRÉVIO: `periodo_fim` TAMBÉM é capado na demissão

A exceção do #75 ("projeção legal — pode passar da demissão") era FALSA: o
PJE-Calc recusa o save dos parâmetros do aviso (ocorrência DESLIGAMENTO) com
`A data final não pode ser maior que a data demissão` — 3 tentativas em
0000448-36 e em 0001397-60 (07/10). Corpus: 29/33 avisos já vinham com
`periodo_fim = demissão`; os 4 que vazaram foram recusados. A projeção vive em
Dados do Cálculo (`projeta_aviso_indenizado` + `data_termino_calculo`), não no
período da verba. Normalizer sem exceção + prompt (tabela de ocorrência ×
período) corrigido. `test_inv45` atualizado.

### 3. Apurar Cartão de Ponto: click NATIVO + espera pelo RESULTADO

`montarApartirDaApuracao` é `a4j:commandButton` (cartaodeponto.xhtml:138). O
onclick-exec foi INERTE — o access log do Tomcat não registrou NENHUM POST
após o "✓ click Apurar" — e a apuração de 34 meses com overrides leva minutos:
o networkidle de `_aguardar_ajax(120000)` voltava com o POST em voo e o
Fechar+Reabrir seguinte colidia com o lock (`GET principal.jsf → 500
LockTimeout`). Resultado: "não apurado" ×3, 35 meses sem Hs Trabalhadas, HE
100% (IMPORTADA_DO_CARTAO) liquidaria R$ 0. Agora `_clicar_apurar_e_verificar`
clica nativo, faz poll pela tabela `tabOcorrencias` até 10 min (re-click se a
página ficar ociosa com o botão visível; reabre a Montar se trocar de página)
e passa pelo gate #80-H antes de seguir.

**Coluna da HE de DOMINGO/FERIADO**: com `extras_domingos_separado` o PJE-Calc
apura os repousos em "Hs Ext Diárias em Repousos"; "Hs EXT" fica só com as
extras dos dias úteis (zero numa programação de 8h). Colunas reais do cartão
(TBCARTAODEPONTO): Hs Trabalhadas / Hs EXT / Hs Ext Diárias em Repousos /
Repousos Trabalhados / Dias Trabalhados. Normalizer
`_norm_cartao_coluna_repousos` declara `quantidade.tipo_cartao_ponto` na
prévia para verbas com 100%/DOMINGO/FERIADO/REPOUSO/DSR no nome; o bot prefere
a label declarada (`_norm_ascii`, sem acento) e só depois a heurística.

### 4. FÉRIAS: ocorrência FORA do período estreitado ⇒ casar pela lista AMPLA e ZERAR (nunca Regerar)

O #80-CY estreitou o período (20/06/2025→01/04/2026) e a grade manteve o PA
2023/24 (gozo 21/05/2025) — **mesmo após Regerar SOBRESCREVER com a modal
confirmada** (reexecução de 09/10/2026). O PJE-Calc NÃO remove, ao regerar, a
ocorrência de PA cuja data ficou antes do período; com ela ATIVA a liquidação
trava ("Todas as ocorrências da verba FÉRIAS + 1/3 devem estar contidas no
período"); ZERADA/INATIVA ela passa (6d8fdc29, 09/09/2026: linha 02/01/2026 <
período 03/01/2026 zerada pelo #80-CX → totalErros=0). O #80-CX abortava por
contagem ("2 elegíveis × 3 linhas"). Fix em
`_filtrar_ferias_por_periodo_aquisitivo`: quando a contagem estrita não bate,
casar a grade com a lista AMPLA (PAs com ocorrência ≤ `periodo_fim`, inclusive
antes do início — nunca deferidos, pois o #80-CY só estreita para excluir
indevidos) e zerá-los como os demais não deferidos.
⚠ **Regerar global na Fase 14 é PROIBIDO**: reativa as ocorrências do 13º já
filtradas (#80-CM) e, na reexecução de 09/10/2026, matou a conversa (sidebar
sumiu, Liquidar por URL → 500). `_regerar_com_modal_confirmacao` passou a
logar "modal não apareceu" e a verificar o radio Sobrescrever.

### 5. Grade STALE de verba CALCULADO: quantidade/pago gravados mês a mês (#80-EH)

Na 3ª execução (09/10/2026) HE 50% (INFORMADA 24,5 + valor pago CALCULADO
sobre HORAS EXTRAS PAGAS) e HE 100% liquidaram R$ 0: a fórmula estava certa
no PJC, mas as ocorrências ficaram com quantidade 0 e pago 0 — o "✓ Regerar
pós-parâmetros [Sobrescrever]" (modal confirmada) NÃO as regenerou. Alertas:
"O parâmetro Quantidade foi alterado após a geração das ocorrências",
"divergência entre o valor pago das ocorrências e as marcações", "Todas as
ocorrências ... salvas com quantidade igual a zero". No corpus o mesmo fluxo
propaga (1323c017: 8,67 × 14 meses = 107,5) — a causa server-side não foi
isolada (H2 e logs do Tomcat são ZERADOS a cada restart do container; o PJC
é a única verdade-terreno pós-run). Fix: `_garantir_ocorrencias_principal_calculado`
(fase pós-Recentes) lê a grade (`formulario:listagem:M:termoQuant` /
`:valorPago`) e, SÓ com Σ=0, grava a semântica da prévia: quantidade × fração
de dias do mês no período e o pago da competência pelo histórico (base +
evolução). Save verificado, `_ocorrencias_editadas=True`, Regerar Manter.
IMPORTADA_DO_CARTAO zerada → 🛑. `test_inv175`.

Achados da auditoria do PJC (5ª execução) corrigidos no mesmo #80-EH: a data da
linha da grade vive no INPUT `dataInicial` (o textContent do `<tr>` não a traz —
sem ela a fração do mês era 1,0 e o pago nunca casava); o multiplicador era
gravado com 2 casas (`1,33` em vez de 1,3333 nas FÉRIAS + 1/3 — `_fmt_br_prec`,
até 8 casas); e o checkbox FGTS "Excluir aviso da multa" nunca era tocado (PJC
saía `excluirAvisoDaMulta=true` com a prévia em false — agora aplicado e
verificado na releitura #80-DO).

> ⚠️ **Cartão de ponto só com DOMINGOS (1/mês) é imprevisível**: a apuração
> reconheceu "Repousos Trabalhados" em 1 dos 34 domingos lançados por
> override (10/2023) e contou os demais ora como hora normal, ora nada. Quando
> a sentença FIXA a quantidade ("1 domingo por mês, 5 horas"), lançar HE 100%
> com quantidade INFORMADA (5 h/mês) é exato e dispensa o cartão.

> **Prévia (decisões de modelagem, 08–09/10/2026):** (a) a IA integrou o
> salário por fora (R$ 200) na base do 13º/2026, das FÉRIAS 2025/26 e do
> AVISO (MAIOR_REMUNERAÇÃO 1.906,87) E manteve os reflexos "sobre DIFERENÇA
> SALARIAL" — a mesma parcela entrava duas vezes nas rescisórias de 2026
> (~R$ 530). Rescisórias ficam na base SALÁRIO BASE; os reflexos da
> DIFERENÇA carregam o R$ 200 em todos os anos. (b) Reflexos de parcela FIXA
> (R$ 200/mês) ficam no Comportamento padrão VALOR MENSAL — MÉDIA PELO
> VALOR deu 13º/2026 = 550 e férias PA 25/26 = 927 (bases 1.650 / 758,68
> sem sentido). (c) A DIFERENÇA mantém `proporcionaliza=SIM`: o PJE-Calc
> NORMALIZA a ocorrência para valor mensal (com NAO, 1 dia de 04/2026 =
> R$ 200 virou base 6.000 e aviso-reflexo de R$ 7.200). (d) SALDO DE
> SALÁRIO de março com dispensa em 01/04: ocorrência DESLIGAMENTO cai em
> abril (1 dia = R$ 63,56); MENSAL 01/03→01/04 proporcionalizado paga março
> inteiro + 1 dia. (e) Dedução global das HE pagas em UMA verba (HE 50%):
> referenciar o mesmo histórico no valor pago das duas HE deduz duas vezes.

> ⚠️ O H2 do cálculo 106 foi EDITADO à mão depois do run (demissão/término
> 19/06/2026 às 20:07–20:20 BRT) — ao auditar, use o log + access log, não o
> estado atual do banco.

---

## Regra obrigatória — Click no sidebar espera o NOVO documento (#80-DX)

> **`_navegar_menu_via_click` só devolve o controle depois que o documento
> novo COMITA.** `_aguardar_ajax` (networkidle) volta NA HORA após um click
> A4J — o load state do documento antigo já foi atingido — e
> `verba-calculo.jsf` tem ~1,2 MB: o Firefox da VM leva segundos trocando de
> página. O click seguinte caía no documento ANTIGO e era descartado.
>
> **0000348-36 (PATRICK, 29/09/2026) — cálculo sem PJC.** Access log do
> Tomcat: `GET verba-calculo.jsf` e, 2s depois, o Liquidar postado de novo por
> `principal.jsf`/`calculo.jsf` (inerte) — em todas as 3 tentativas e no
> Recentes. O onclick-exec CHEGOU a abrir `liquidacao.jsf` (10:40:13 e
> 10:41:48), mas a URL era lida antes do commit e o bot saía da Liquidação.
> A âncora por URL em Dados do Cálculo fez o 1º POST cair em `logon.jsf`.
>
> **Fix:** marca `window.__pjcNavTok` antes do click + `_aguardar_documento_trocar`
> (até 20s; sem troca = click inerte, o chamador verifica o destino);
> Fase 14 ancora em Verbas por CLIQUE; poll da URL após o onclick-exec.
>
> **Mesmo run:** `_ajustar_periodo_reflexo` expandia o "Exibir" por
> `tr.textContent.includes(verba)` — a TR de LAYOUT (Invariante 2) — e o link
> do reflexo do ADICIONAL ficava oculto ("Element is not visible" ×3): o 13º
> sobre o adicional (09/2025→03/2026, multi-ano) apuraria só os avos de 2026.
> Agora a linha é a do PRÓPRIO link (`formulario:listagem:N:`), só expande se
> oculto, e o click cai para JS `element.click()`.
>
> Protegido por `test_inv163`.
>
> **#80-DY — o ajuste "13º multi-ano" é só para reflexo DO 13º.** A subfase
> pós-loop (`_ajustar_periodo_reflexo`, inv26) serve para `<X> SOBRE 13º
> SALÁRIO` (ex.: MULTA 467). A prévia do 0000348-36 repetia `13º SALÁRIO SOBRE
> ADICIONAL` sob o 13º; esse reflexo é do ADICIONAL e já nasce 13º/Dezembro
> com o período do adicional. Forçar nele o período do 13º (08/09/2023,
> anterior ao adicional) fez o save ser RECUSADO em silêncio e o apresentador
> ficou em modo Alteração: `verba-calculo.jsf` passou a renderizar o form
> (Regerar "não encontrado", guarda da Fase 14 leu 0 verbas → sem PJC). Fix:
> filtrar por `alvo.endswith("SOBRE " + nome_do_13º)` e, em save recusado,
> **Cancelar** o form. Protegido por `test_inv164`.
>
> **#80-DZ — gozo declarado no CONCESSIVO.** Mesmo processo: "PA 2023/24
> usufruído de 01/08/2025 a 30/08/2025" foi para `periodo_concessivo_*`
> (`gozo_1` vazio). O concessivo é derivado e o bot não o escreve → aba com
> gozo PADRÃO (09/08→07/09/2025) → PJE-Calc descontou 01–07/09 do ADICIONAL
> (setembro 23/30). Normalizer `_norm_ferias_gozo_declarado_como_concessivo`
> (antes do #80-DC/CY): "concessivo" ≤ 60 dias em PA GOZADAS = gozo →
> `gozo_1`, concessivo derivado restaurado. Prompt §6.ferias instrui.
> Protegido por `test_inv165`.

---

## Regra obrigatória — Reconexão do SSE NUNCA reinicia a automação (#80-DW)

> **Regra do usuário (23/09/2026):** *"exija o clique em Re-executar em vez de
> reiniciar sozinho."*
>
> **0001312-74 (23/09/2026):** o deploy reiniciou o container no meio de um
> run; o EventSource da aba aberta reconectou em `/api/executar/v2/<sessao>`,
> não achou runner nem PJC e **disparou um run novo por conta própria** — com a
> prévia gravada naquele instante (ainda com a verba espúria) — gerando um PJC
> inválido que ninguém pediu.
>
> **Fix (2 camadas):**
> 1. **Endpoint** (`webapp.py`, `executar_automacao_v2_sse`): sem runner em
>    memória, sem PJC e **com log persistido** de execução anterior
>    (`ja_houve_execucao_v2` → `<store>/logs/<sessao>_automation.log`) ⇒ apenas
>    informa "execução INTERROMPIDA… clique ▶ Re-executar" e encerra. Só
>    `?rerun=1` refaz. A **1ª execução** pós-confirmação (sem log) continua
>    iniciando normalmente.
> 2. **Página** (`instrucoes_v2`): o `?rerun=1` é consumido UMA vez
>    (`history.replaceState` remove-o da URL) e o `onerror` **desliga a
>    reconexão nativa** (que repetiria a URL original, inclusive `?rerun=1`) e
>    reconecta na URL plana — que só SEGUE um run em andamento.
>
> Para reexecutar após um run concluído com PJC: `POST /api/reset-lock/<sessao>`
> (remove o runner em cache) + `/instrucoes/v2/<sessao>?rerun=1`.
>
> Protegido por `tests/test_reexecucao_exige_clique.py` (4 testes).

---

## Regra obrigatória — Evolução: mês ZERADO é dado real em parcela VARIAVEL (#80-DU)

> **Comissões, produção e gorjetas têm meses SEM a parcela. `valor_brl: 0`
> na `evolucao` é informação, não erro.** O schema exigia `> 0` para qualquer
> parcela e a prévia inteira caía com `evolucao[].valor_brl deve ser > 0` —
> em produção (18/09/2026) foi a causa de 3 das 4 falhas de Etapa 2 que o
> revisor teve de colar de volta para a IA (ADICIONAL NOTURNO e COMISSÕES).
>
> **Regra (3 camadas):** schema (`HistoricoSalarial._check_tipo_valor`)
> admite 0 em **`parcela=VARIAVEL`** e em **adicional legal** pelo nome
> (`_ADICIONAL_LEGAL_RE`: ADICION/NOTURN/INSALUBR/PERICUL/TRANSFER/SOBREAVISO/
> PRONTID — parcela FIXA por natureza, #80-DR, mas com meses sem a parcela);
> negativo e salário com 0 seguem rejeitados, com mensagem que orienta;
> normalizer (passo 6.quater) descarta degraus
> sem valor, coage `parcela=VARIAVEL` quando há degrau 0 e o nome sinaliza
> parcela variável (COMISS/GORJET/PRODU/PRÊMI/PEÇA/TAREF/VARIÁV) e garante
> `valor_brl` base = 1º degrau positivo (é só a semente do histórico; o bot
> seta cada mês pela evolução — #80-L); prompt instrui a emitir o mês com 0
> em vez de omiti-lo; a prévia (`_sincEvolucao`) usa a faixa mais antiga com
> valor > 0 como base. Adicionais legais permanecem FIXA (#80-DR) e ainda
> assim aceitam meses 0 (regra do usuário, 18/09/2026).
>
> Protegido por `test_inv161`.

---

## Regras obrigatórias — 5 fixes do caso proc. 0000183-68.2025 (0000183-68, 10/06/2026) — NÃO REVERTER

> Auditoria sentença→JSON→prévia→PJC do cálculo proc. 0000183-68.2025 revelou 5 bugs sistêmicos.
> Cada fix tem teste de invariante em `tests/test_invariantes_indenizacao.py`.

### 1. Alias `valor_mensal` → `valor` em quantidade INFORMADA (inv18)

O prompt ensinava `quantidade: {tipo: INFORMADA, valor_mensal: N}`; o schema
(`QuantidadeVerba`) só lia `valor` (default 1.0) → **quantidade N≠1 era perdida
silenciosamente** (SALDO DE SALÁRIO 20 dias virou 1 → R$ 53,83 em vez de
R$ 1.614,79). Defesas: (a) validator `_alias_valor_mensal` em
`docs/schema-v2/99-pydantic-models.py` aceita ambos; (b) exemplos do prompt
migrados para `valor` canônico.

### 2. Template prévia DEVE usar campos canônicos de juros (inv19)

`templates/previa_v2.html` gravava juros em aliases que o bot NÃO lê
(`juros_mora`, `aplicar_juros_pre_judicial`, `segundo_indice`,
`combinar_a_partir_de`, values errados de `base_juros_verbas`) → **edições do
usuário na prévia eram ignoradas pela automação** (violação da regra
arquitetural de fidelidade prévia↔automação). Campos renomeados para os
canônicos do schema; combinação de juros sincronizada com
`juros_combinacoes[]` via `sincronizarJurosCombinacoes()`.

### 3. Juros modelo TST: fase 1 = TRD_SIMPLES, TAXA_LEGAL via combinação (inv20)

**Supersede o commit `587f862`.** Para ajuizamento >= 30/08/2024, a regra
anterior emitia `juros=TAXA_LEGAL` sem combinações → taxa legal aplicada desde
o VENCIMENTO (fase pré-judicial), majorando juros. Modelo correto (sentença
proc. 0000183-68.2025 transcreve TST E-ED-RR-20407): fase 1 (pré-judicial) = `TRD_SIMPLES`
(art. 39 caput Lei 8.177/91, ≈0) + combinação `TAXA_LEGAL@<data_ajuizamento>`
(+ `SELIC@ajuizamento` antes, se ajuizamento pré-corte). A combinação NÃO é
redundante com TRD na fase 1 — PJE-Calc não a converte para SEM_JUROS
(motivo do 587f862; comprovado no PJC proc. 0000183-68.2025). Defesas: prompt + normalizer
(`_norm_correcao_caso_a_vs_b`) + `_JUROS_MAP` com TRD_SIMPLES/TRD_COMPOSTOS/
SEM_JUROS + Literals do schema ampliados.

### 4. Fração DEFERIDA limita o período da verba (inv21)

"Verba única" ≠ "período do contrato inteiro". Sentença proc. 0000183-68.2025 deferiu APENAS
2/12 de 13º/2025 (R$ 403,70); IA emitiu período do contrato → PJE-Calc liquidou
7/12+12/12+2/12 = R$ 4.238,83 (**R$ 3.835 a maior que o título executivo**).
Período da verba = MENOR período que gera exatamente os avos deferidos.
Invariante no prompt (`FRAÇÃO DEFERIDA`).

### 5. Regerar Sobrescrever CONDICIONAL p/ período curto + log persistido

SALÁRIO RETIDO (Expresso, CALCULADO+MENSAL, período 1 mês em contrato de 20
meses): ocorrências do contrato inteiro ficavam fora do período após o ajuste
("descompasso"); Regerar Manter não as remove. Fix: no Regerar pós-parâmetros,
`sobrescrever=True` SOMENTE quando `_verba_periodo_curto(v)` (subconjunto
estrito do cálculo) (⚠ corrigido em 21/12/2026: Manter também recria a grade
pelo período; o que falhava era o Regerar não rodar ou não persistir na mesma
conversa) E `_ocorrencias_editadas=False` (Regerar é global —
apagaria valorDevido de INFORMADO já editado), com re-anchor da listagem
pós-Sobrescrever (salvaguarda contra regressão `312839e` "listagem vazia
mid-loop"). Log SSE agora persiste em `<store>/logs/<sessao>_automation.log`
(`modules/webapp_v2.py`) — sem ele este diagnóstico foi inferencial.

---

## Regras obrigatórias — 4 fixes do caso proc. 0000447-51.2026 (0000447-51, 11/06/2026) — NÃO REVERTER

> Primeiro cálculo com log SSE persistido (`<store>/logs/<sessao>_automation.log`)
> — diagnóstico direto, não inferencial. Testes inv22–25.

### 1. Bot NÃO sintetiza comentário de JG (inv22)

Fallback "JG auto-detectado" assumia que o DEVEDOR dos sucumbenciais era o
beneficiário da JG sem consultar `justica_gratuita` → inventou "parte
reclamado — beneficiária da JG" quando o deferimento era só do autor. Bot
agora aplica APENAS `pc.comentarios_jg` da prévia; a síntese (interseção
JG ∩ devedor) é exclusiva do normalizer (`_norm_comentarios_jg`), ANTES da
prévia. `comentarios_jg=None` na prévia = "não anotar nada".

### 2. Combinações da Fase 13 verificadas contra a listagem renderizada (inv23)

Log mostrava "✓ click addOutroJuros/addOutroIndice" mas o bean JSF recebia o
DEFAULT do select — combinação de juros persistida como `SEM_JUROS@ajuizamento`
e combinação de índice nem criada (`combinarOutroIndice=false` no PJC). Causa
provável: re-render A4J do `rich:calendar` resetava o select antes do add.
Fix: helper `_add_combinacao_verificada` — data PRIMEIRO, select por ÚLTIMO,
add, e **verificação da `rich:dataTable` re-renderizada** (`listagemJurosCombinados`
/ `listagemIndicesCombinados` — ground truth do bean) com retry ×3 + remoção
de linhas "Sem Juros"/erradas da mesma data (preserva fases legítimas).
O "✓" do log agora significa CONFIRMADO no bean.

### 3. `_BASE_JUROS_MAP` com enum real (inv24)

Map anterior gerava values inexistentes ("VERBA", "VERBA_MENOS_CS") → timeout
30s. Enum real extraído de `BaseDeJurosDasVerbasEnum` (JAR pjecalc-negocio):
`VERBAS | VERBA_INSS | VERBA_INSS_PP` (= schema v2, identidade).

### 4c. Honorário do RECLAMANTE = SEMPRE "Cobrar do reclamante" (#80-K, 27/06/2026)

Honorário sucumbencial devido **pelo reclamante** (sucumbência recíproca) deve
ser SEMPRE `TipoCobrancaReclamanteEnum.COBRAR` ("Cobrar do reclamante"), NUNCA
`DESCONTAR_CREDITO` ("Descontar dos créditos"). Bug recorrente: o bot deixava o
DEFAULT do bean (DESCONTAR_CREDITO). O radio `formulario:tipoCobrancaReclamante`
(honorarios.xhtml:118) só renderiza após o onchange A4J de `tipoDeDevedor`
(painel `pnlParametrosReclamante` rendered=#{...eq 'RECLAMANTE'}); marcar cedo/sem
verificar deixava o default. Fix: `wait_for_selector` + marcar COBRAR por value
('COBRAR'/'C') OU label ('Cobrar do reclamante') via JS + VERIFICAR + retry ×3.
`<s:selectItems>` desses enums usa o NOME da constante como value (confirmado:
tipoValor='CALCULADO', tipoDeDevedor='RECLAMANTE'). Validado run_P GEOVANA: PJC
`devedor=RECLAMANTE cobranca=COBRAR`. Protegido por `test_inv60`. NÃO reverter.

### 4b. Reflexos 467 — persistência e ordem (ciclo v4–v16, 12/06/2026)

Invariantes consolidados em 13 runs end-to-end (cada um reverte um modo de
falha observado em PJC real):

1. **Reflexos são marcados DENTRO de `_configurar_parametros_pos_expresso`**,
   após o anchor `wait_for(linkParametrizar > 0)` e ANTES do save. Fora desse
   anchor a listagem vem VAZIA pós-reabertura Seam mesmo com re-navegação ×3
   (v7/v8); sem save posterior o checkbox morre no Fechar+Reabrir — o
   checkbox vive na conversa Seam (FlushMode.MANUAL) e só o save de
   parâmetros flusha (v4/v5; Regerar NÃO flusha).
2. **Checkbox com verificação**: Playwright `.check()` + re-leitura pós-AJAX
   + retry ×3 com reabertura do painel Exibir ("✓ CONFIRMADO" = no bean).
3. **NÃO fazer ajustes de reflexo no meio do loop de verbas** — corrompe o
   estado Seam das verbas seguintes (v12). Ajustes finos (período/base do
   13º multi-ano) ficam em sub-fase própria APÓS o loop.
4. **Validação de PJC**: ocorrências do reflexo são SOMENTE as do elemento
   filho direto `ocorrencias` — `iter()` desce no XStream aninhado e captura
   as ocorrências da verba PRINCIPAL referenciada (falso-positivo de
   "ocorrência espúria" que custou 2 iterações).

**Resultado final (run v21, 12/06/2026)**: 4/4 reflexos ativos com TODOS os
valores exatos — SALDO 759,00 / AVISO 834,90 / FÉRIAS 1.602,34 / 13º
multi-ano 1.201,75 (2 ocorrências anuais: 695,75 + 506,00); total multa 467
= 4.397,99; juros/correção 100% (TRD_SIMPLES + TAXA_LEGAL, IPCAE + IPCA,
base VERBAS); liquidação 0 erros.

**Reflexo sobre 13º MULTI-ANO — RESOLVIDO (v17–v20, 12/06/2026, inv26)**:
o reflexo criado pelo Expresso vem com característica COMUM + ocorrência
DESLIGAMENTO → a base da ocorrência única soma só o avo do ano da rescisão
(proc. 0000447-51.2026: 506,00 em vez de 1.201,75). Cadeia de descobertas:

1. **Edição via grade é INVIÁVEL** (dump v17, fase `soma_zero`): em verba
   CALCULADO os inputs `valorDevido` da grade ficam VAZIOS (coluna renderiza
   o texto "Calculado") — não há números para somar.
   `_corrigir_valor_reflexo_na_grade` mantida apenas como referência para
   verbas INFORMADO; NÃO chamá-la para CALCULADO.
2. **Fix correto**: espelhar característica + ocorrência de pagamento da
   PRINCIPAL no form do reflexo (`_ajustar_periodo_reflexo`) — o PJE-Calc
   passa a gerar 1 ocorrência do reflexo por ano com a base do avo daquele
   ano. SEM edição manual de valores (fidelidade prévia↔automação).
3. **⚠ SUBMIT ÚNICO obrigatório (v18/v19)**: clicar cada radio
   sequencialmente NÃO funciona — o a4j:support valida o form INTERMEDIÁRIO
   e o servidor REJEITA ("As verbas 13º SALÁRIO, utilizadas como base de
   cálculo, são incompatíveis com a característica/ocorrência de pagamento
   selecionados"), re-renderizando com o valor antigo. DECIMO_TERCEIRO +
   DEZEMBRO é inalcançável por cliques. Fix comprovado por diag direto no
   servidor: marcar AMBOS via JS `checked` SEM disparar onchange (nenhum
   A4J intermediário); o Salvar full-form valida a combinação final e
   persiste no bean (verificado por reabertura do form).
4. Períodos primeiro (o fill dos rich:calendar dispara A4J); radios JS por
   último (inertes); salvar; Regerar Manter.

Protegido em `tests/test_invariantes_indenizacao.py::test_inv26_*`.

### 4. MULTA 467 NUNCA é verba principal autônoma (inv25)

IA emitiu MULTA 467 como verba própria (`expresso_alvo=MULTA 477` + mult 0.5)
→ Expresso não cria 2ª verba do mesmo alvo, reflexos candidatos "MULTA 467
SOBRE X" ficaram todos `ativo=false` e a multa FALTOU na liquidação. Forma
correta: **reflexos checkbox_painel** `MULTA DO ARTIGO 467 DA CLT SOBRE <verba>`
nas verbas rescisórias estritas + `fgts.multa_artigo_467=true`. Defesas:
prompt (regra crítica §4.1) + normalizer (`_norm_multa_467_como_reflexo` —
remove a verba autônoma, injeta reflexos, exclui MULTA/INDENIZAÇÃO/DEDUÇÕES).

---

## Regra obrigatória — Multi-cartão: apuração ÚNICA após o último cartão (#80-DQ)

> **O botão "Apurar Cartão de Ponto" da página Montar só renderiza com a lista
> de ocorrências VAZIA** (`cartaodeponto.xhtml:32`,
> `rendered="#{lista.rowCount eq 0}"`). Com ocorrências apuradas a página
> mostra `tabOcorrencias` + botões **Excluir/Voltar** — e nada mais.
>
> **0001156-86 (2ª reexecução, 15/09/2026, já com o #80-DN):** o cartão 1/2
> apurou na 2ª tentativa; o cartão 2/2 falhou nas 3 tentativas com
> Fechar+Reabrir, todas com a URL **já em `cartaodeponto.jsf`** e "botão
> Apurar ausente". Não era conversa morta: a apuração do cartão 1 tinha
> preenchido a lista (zeros nos meses do cartão 2) e o botão sumiu. A
> apuração do PJE-Calc é **global** — gera as colunas de todos os períodos de
> uma vez (PJC definitivo: 2 `ApuracaoCartaoDePonto`, 1 conjunto de colunas).
>
> **Fix:** (1) com N cartões, `_processar_um_cartao_de_ponto` só salva; a
> apuração é feita **UMA vez** por `fase_cartao_de_ponto` após o último
> cartão, e a verificação da tabela exige `Hs Trabalhadas > 0` nos meses de
> **todos** os cartões salvos; (2) se a Montar já mostra apuração (retry
> parcial), `_excluir_apuracao_anterior_cartao` clica **Excluir**, confirma o
> jConfirm do PJE-Calc (`confirma()` em `js/geral.js` → overlay com
> `#popup_ok`; ao confirmar, o helper re-clica o botão e o A4J submete),
> verifica que a tabela sumiu e reabre a Montar — nunca pula.
>
> Protegido por `test_inv157`.

---

## Regra obrigatória — Apuração do Cartão de Ponto é VERIFICADA na tabela (#80-DN)

> **Cartão salvo ≠ cartão apurado. Sem a apuração, as colunas Hs EXT / Hs
> Trabalhadas / Hs Interjornada ficam ZERO no período e toda verba
> `IMPORTADA_DO_CARTAO` liquida a MENOR — com `totalErros=0`.**
>
> **0001156-86 (sessão b3d85551, 15/09/2026):** no Cartão 2/2
> (11/10/2025→17/04/2026) o log disse *"Página 'Montar' não carregou — tentando
> URL goto cartaodeponto.jsf"*, *"conversationId atualizado: 1060 → 1111"*,
> *"URL goto também falhou … — pulando apuração"* e **"Fase 5 concluída"**.
> Nenhum gate acusou. HE 50% liquidou R$ 6.637,50 contra R$ 24.432,97 no PJC
> definitivo; INTERVALO INTERJORNADAS R$ 0 contra R$ 2.965,91.
>
> Duas causas encadeadas:
> 1. o bot navegou (sidebar → Visualizar Cartão) logo após o **save pesado**
>    do cartão, com o servidor ocupado — mesma raiz do #80-H (LockTimeout no
>    @Synchronized mata a conversa);
> 2. o fallback por **URL direta** não invoca o `@Begin` do bean (invariante
>    Seam já documentado p/ `prepararMinicrudsDasBasesCadastradas` e Férias
>    #80-CU): abriu conversa NOVA sem o cálculo, e o botão Apurar não existe lá.
>
> **Fix (`_apurar_cartao_de_ponto` / `_tentar_apurar_cartao`):** gate
> `_aguardar_servidor_ocioso` antes de navegar; retry ×3 com
> `_fechar_e_reabrir_calculo` + sidebar por CLIQUE (fallback por URL
> **removido**); após apurar, a tabela `tabOcorrencias` (cartaodeponto.xhtml)
> é LIDA e **Hs Trabalhadas > 0 é exigido em todos os meses do cartão**;
> falha → `_registrar_pendencia_cartao` → *"🛑 Fase 5 concluída COM PENDÊNCIA
> — cartão N não apurado — verbas IMPORTADA_DO_CARTAO subapuradas"* + resumo
> em bloco + guarda pós-PJC `cartao_meses_zerados` (meses do período do cartão
> com `OcorrenciaDoCartaoDePonto` zerada em TODAS as colunas; validada: acusa
> 11/2025–04/2026 no PJC gerado e silencia no definitivo).
>
> Protegido por `test_inv154` e `test_inv156`.

---

## Regra obrigatória — FGTS: página CONFIRMADA pelo DOM real + releitura do bean (#80-DO)

> **Contar radios/checkboxes NÃO prova que a página FGTS abriu. Salvar sem a
> página confirmada grava OUTRA página.**
>
> **0001156-86 (sessão b3d85551, 15/09/2026):** o clique no menu FGTS caiu em
> `principal.jsf` (conversa morta pós-Fase 4); o recovery reabriu o cálculo via
> Recentes e clicou `li_calculo_fgts` por JS, mas a navegação NÃO aconteceu. O
> diag só contava: *"radios+checkboxes pós-click-menu: 24"* — eram os **23
> componentes de `calculo.xhtml`** (prescricaoFgts, projetaAvisoIndenizado,
> sabadoDiaUtil…). Todos os campos do FGTS *"não encontrado — pulando"* e o
> *"✓ click salvar / Operação realizada com sucesso"* foi o **save de Dados do
> Cálculo**. PJC: `destinoDoFgts=PAGAR`, `multa=false` (prévia:
> `multa.ativa=true`, sentença condena FGTS + 40%). Log: *"Fase 8 concluída"*.
>
> **Fix:** `_abrir_pagina_fgts` = gate #80-H + clique no sidebar + confirmação
> pelo DOM REAL (`fgts.jsf` na URL **e** radios `tipoDeVerba` **e** checkbox
> `multa` — ids de `fgts.xhtml`), com dump dos ids reais quando erra; retry ×3
> com Fechar+Reabrir; **nunca Salvar sem a página confirmada**; após o save,
> releitura do bean (#80-BK — reabrir por clique e comparar
> destino/compor/multa/tipo/percentual/incidência/467/LC110 com a prévia);
> divergência → nova tentativa; no fim, pendência `fgts_nao_aplicado` + guarda
> pós-PJC `fgts_divergente` (`<Fgts>` × prévia). A cascata A4J da multa
> (checkbox → reRender dos radios) é esperada antes de marcar os radios.
>
> Protegido por `test_inv155` e `test_inv156`.

---

## Regra obrigatória — Escopo deferido: ZERAR o valorDevido, não só desmarcar (#80-CG)

> **Quando a sentença defere 13º ou FÉRIAS apenas PROPORCIONAIS, as ocorrências
> das competências NÃO condenadas têm de sair do PJC com valor ZERO — desmarcar
> o checkbox `:ativo` NÃO basta.**
>
> **Auditoria (03/09/2026 — 516 prévias, 201 PJCs, 24 diffs contra PJC
> definitivo):** o mecanismo `janela_ocorrencias` do #72 nunca funcionou de
> ponta a ponta. Em **13 de 13** cálculos com janela o PJC exportado saiu com as
> ocorrências de anos não deferidos **ainda valoradas** — inclusive naqueles em
> que o log dizia `✓ desativada ocorrência 20/12/2025` (0000513-31: a ocorrência
> permaneceu com 3 avos e R$ 557,50). Além disso o filtro era **pulado em
> silêncio** em 5 runs (`linkOcorrencias do 13º não encontrado`), efeito da
> navegação durante operação pesada (LockTimeout, mesma raiz do #80-H).
>
> Excesso confirmado contra PJC definitivo: **R$ 25,6 mil** em 5 processos, mais
> **R$ 8,3 mil** no 0001107-45 (13º R$ 4.013,64 + férias R$ 4.329,51).
>
> **Remédio (o mesmo que o calculista aplica à mão):** ZERAR o `devido` da
> ocorrência, mantendo período e avos (0001107-45: 13º de 2022/2023/2024 →
> `devido=null`). Nas férias o período TEM de cobrir os períodos aquisitivos —
> por isso zerar é o único remédio que serve para as duas verbas.
>
> **Implementado em `_filtrar_ocorrencias_por_janela`:**
> 1. `_zerar_ocorrencia(idx)` seta `valorDevido='0,00'` (com `change`/`blur` —
>    o input é A4J `onchange`) **e** desmarca `:ativo`.
> 2. **Verificação no re-render** (`_ler_ocorrencias_da_grade` + `_valor_nao_zerado`)
>    — ground truth do bean. Sem ela o `✓` volta a ser falso-positivo.
> 3. Retry ×3 com gate `_aguardar_servidor_ocioso` (#80-H) antes de navegar.
> 4. Falha **NUNCA silenciosa**: `_registrar_pendencia_escopo` acumula e o
>    relatório final denuncia.
>
> **Guarda pós-PJC `_verificar_escopo_deferido_pjc` (READ-ONLY):** confere no PJC
> exportado se há competências valoradas fora do escopo. Nenhum alerta do
> PJE-Calc pega isso — a liquidação fecha com `totalErros=0` porque as
> ocorrências extras são internamente válidas, só não foram condenadas. Validada
> contra o corpus: pega os 4 excessos de 13º confirmados (R$ 19.414,46) e fica
> silenciosa nos 15 cálculos corretos. Resultado vai em
> `_fidelidade_resultado["escopo_deferido"]` (persistido em `.fidelidade.json`).
>
> ⚠️ **Limiar das férias = `len(ferias.periodos)`, SEM tolerância.** Medido nos 13
> pares gerado↔definitivo: com `+1` o gate perde os DOIS casos reais
> (0000565-27 R$ 4.186,84 e 0001972-05 R$ 2.018,94), ao passo que sem tolerância
> pega ambos ao custo de 2 alarmes falsos. Como é aviso READ-ONLY, recall vale
> mais que precisão. **NÃO afrouxar sem remedir o corpus.**
>
> ⚠️ As férias têm **detecção**, não zeragem automática: qual ocorrência
> corresponde a qual período aquisitivo não é derivável com segurança da grade
> (em 0001107-45 duas ocorrências dividem a data 11/10/2025, uma devida e outra
> não). Zerar por adivinhação subestimaria o título.
>
> Protegido por `test_inv120` e `test_inv121`.

---

## Regra obrigatória — Escopo deferido aplica-se ANTES do Liquidar, nunca na Fase 4 (#80-CM)

> **O filtro de escopo deferido (`_filtrar_ocorrencias_por_janela`) roda em
> `fase_liquidar_e_exportar`, seção 14.0b — imediatamente antes do Liquidar.
> NÃO mover de volta para o fim da Fase 4.**
>
> **Diagnóstico por sondas** (`_sonda_escopo`, 0000772-26, 04/09/2026):
>
> | sonda | estado da ocorrência 20/12/2022 (não deferida) |
> |---|---|
> | A — fim da Fase 4, pós-filtro | `ativo=False val='0,00'` |
> | B — início da Fase 14 | `ativo=True val=''` |
> | C — pós-liquidação | `ativo=True val='1.084,11'` |
>
> O save do filtro **PERSISTE** (A confirma, em navegação nova). Quem o desfaz
> são os **Regerar Ocorrências GLOBAIS** das fases intermediárias — correções
> pós-Recentes ("Regerar pós-ocorrências SALDO DE SALÁRIO", "Regerar Ocorrências
> proativo") e "Regerar Férias" da Fase 7. Desde o **#76c** o Regerar marca
> `selecionarTodos` (sem isso é no-op silencioso), então regerar por causa de
> QUALQUER verba **recria as ocorrências do 13º** e reativa as competências não
> deferidas. Entre a sonda B e o Liquidar não há Regerar algum — é o único
> ponto seguro do fluxo.
>
> ⚠️ **A ocorrência é INATIVADA, não zerada.** Em verba CALCULADO (13º/férias
> com `quantidade=AVOS`) a coluna de valor da grade é computada na liquidação,
> não digitada — por isso o PJC do calculista mostra `devido=null` com os avos
> preservados. A confirmação tem de ler o checkbox `:ativo` (#80-CK): verificar
> "valor != 0" dava sucesso trivial (o campo já vinha vazio) e o log declarava
> "✓ ZERADAS e confirmadas no bean" sem nada ter mudado.
>
> **Sondas de diagnóstico** (`_sonda_escopo`, desligadas por padrão): ligar por
> `DIAG_ESCOPO=1` ou criando `data/calculations/.diag_escopo` (o arquivo dispensa
> reiniciar o container). Cada sonda navega a mais — em cálculo pesado pode
> provocar a contenção do #80-H, por isso não fica ligada.
>
> Protegido por `test_inv127` e `test_inv128`.

---

## Regra obrigatória — Gate confere o PERÍODO de cada verba (prévia × PJC) (#80-CI)

> **Período da verba divergente entre a prévia e o PJC = save de parâmetros que
> NÃO persistiu.** Pela regra arquitetural do projeto a automação apenas APLICA
> o JSON que passou pela prévia; logo, divergência é sempre defeito.
>
> **Sintoma:** a verba fica com o DEFAULT do Expresso — período do contrato
> inteiro. Nas rescisórias (SALDO/AVISO/MULTA 477) isso alarga a base; no 13º
> faz apurar avos de anos não condenados.
>
> **Medição (03/09/2026, 89 PJCs comparáveis):** 20 têm ao menos uma verba com
> período diferente do da prévia — e é **sempre a verba que ficou sem o
> `comentarios`**, isto é, a que perdeu o save de parâmetros (`comentarios` é o
> indicador válido de que a fase rodou; `verbaAlterada` NÃO serve — vem `false`
> mesmo nos cálculos corretos).
>
> **Caso extremo — 0001919-24 (16/05/2026):** NENHUMA das 8 verbas recebeu
> parâmetros. O 13º deferido apenas para 2025 (`01/01/2025→28/11/2025`) saiu com
> `17/12/2021→20/10/2025` e liquidou 4 anos de avos (R$ 8.127,67 a maior).
> Não foi o #72 (que só entrou em 17/06/2026) nem a janela (`None`): o período
> estreito simplesmente nunca chegou ao PJE-Calc. Essa modalidade de falha TOTAL
> da fase aparece só em 16/05 e 01/06/2026, antes do endurecimento (#71 retry ×3,
> recoveries #80-W/Z/AA, gate #80-H e #80-BY). As falhas PARCIAIS (uma verba
> perde o save) seguem ocorrendo.
>
> **Implementado em `_verificar_escopo_deferido_pjc`** (mesmo gate READ-ONLY do
> #80-CG), chave `periodos_divergentes`, exibido no painel da página do processo.
>
> ⚠️ **Comparação por CONJUNTO de períodos por nome de verba** — o XStream do PJC
> repete a mesma verba ANINHADA dentro da `baseVerba` dos reflexos, e a prévia
> pode ter homônimas (0001919-24 tem 4× FÉRIAS + 1/3, uma por período
> aquisitivo). Comparar par a par daria falso positivo. Verba AUSENTE do PJC é
> assunto do #80-AK — não duplicar aqui.
>
> Validado no corpus: acusa exatamente os 20 casos conhecidos (inclusive as 7
> verbas do 0001919-24) e fica silencioso nos 69 restantes.
>
> Protegido por `test_inv125`.

---

## Regra obrigatória — Fase 7 (Férias) navega por CLIQUE no sidebar (#80-CU)

> **Princípio (regra do usuário, 08/09/2026):** *"o essencial é que a prévia
> seja fiel aos limites da condenação e que a automação seja fiel à prévia. No
> PJE-Calc as férias têm um campo específico, os parâmetros da verba têm o
> período de condenação e os parâmetros da verba — tudo bem alinhado ao
> conteúdo da condenação, não há como errar."*
>
> **A seção Férias é onde a condenação se declara — e ela estava sendo pulada.**
>
> Diagnóstico (0000977-55, 08/09/2026):
> ```
> → navegou para li_calculo_ferias via url-nav direto
> ℹ Diagnóstico Férias: 0 linha(s) auto-geradas
> → Período 1: aquisitivo 01/02/2024 → 31/01/2025
>   ⚠ JSON tem 2 períodos, mas só 0 linhas auto-geradas — pulando excedente
> ℹ Sem linhas de férias para salvar (página vazia)
> ```
>
> A tabela é `#{lista}`, populada pelo bean Seam. A **URL direta NÃO invoca o
> factory `@Begin`** (mesmo invariante já documentado para
> `prepararMinicrudsDasBasesCadastradas`), então a lista vem VAZIA e a fase
> inteira vira no-op: os períodos aquisitivos DEFERIDOS nunca chegam ao
> PJE-Calc, que passa a apurar as férias do **contrato inteiro**.
>
> **É a RAIZ do excesso de férias** que o #80-CT só detectava depois, no PJC
> exportado — e explica por que o excesso aparecia em quase todo cálculo com
> mais de um período aquisitivo.
>
> **Correção:** `_navegar_menu_via_click("li_calculo_ferias")` com F+R quando o
> sidebar vier incompleto, e **falha nunca silenciosa**: período aquisitivo sem
> linha vira `🛑 #80-CU` no log e `ferias_nao_informadas` no gate.
>
> **#80-CV — e o save tem de ser o botão CERTO.** Com a tabela finalmente
> populada, o save ainda não acontecia: `ferias.xhtml` tem DOIS botões e a
> cascata flex casava o errado —
> `<a4j:commandButton value="Confirmar" actionListener="importarCSV()">`
> (importar CSV) em vez de
> `<h:commandButton value="Salvar" onclick="$('formulario:isSalvarFerias').value='true'">`.
> O log dizia `✓ click salvar (cascata flex via value: value:CONFIRMAR)` e a
> página respondia **`Erro. Campo obrigatório: Selecionar Arquivo CSV`** — as
> situações (GOZADAS/INDENIZADAS) eram marcadas e jogadas fora.
>
> A Fase 7 clica o botão por `value == 'SALVAR'` e seta `isSalvarFerias=true`
> antes (é o flag que o bean lê p/ tratar a submissão como save de férias).
> **NÃO voltar a usar `_clicar_salvar_flex` nesta página.**
>
> Protegido por `test_inv136` e `test_inv137`.

---

## Regra obrigatória — Férias GOZADAS sem gozo na aba ocorrem no DESLIGAMENTO (#80-DS)

> **O PJE-Calc só pré-preenche o gozo da linha cujo concessivo termina até a
> dispensa (é a que ele mesmo sugere como GOZADAS — manual §7). Quando o
> revisor marca GOZADAS num PA cujo concessivo ainda corre na dispensa (o
> PJE-Calc sugerira INDENIZADAS), a linha fica SEM gozo (`gozo null` no PJC)
> e a ocorrência da verba cai no DESLIGAMENTO — mesma data do PA
> proporcional.**
>
> **0001065-93 (16/09/2026):** admissão 22/07/2023, dispensa 09/06/2026;
> sentença defere só as férias proporcionais 2025/2026. Aba: PA 2023/24
> GOZADAS (gozo auto 22/06/2025→21/07/2025), PA 2024/25 GOZADAS **sem gozo**
> (concessivo até 21/07/2026 > dispensa), proporcional sem linha (#80-DE).
> A cadeia `_fer_data_ocorrencia` previa p/ o PA 2024/25 o "gozo padrão"
> 22/06/2026 — depois da dispensa e fora do período da verba (22/07/2025→
> 09/06/2026) — logo 1 PA elegível; a grade tinha 2 linhas (ambas em
> 09/06/2026) e o #80-CX **abortou** ("não casa"). A ocorrência do PA gozado,
> NÃO deferido, ficou ATIVA e valorada: **R$ 2.717,80 a maior**. O calculista
> zerou-a à mão (definitivo: `devido=null` no PA 2024/25, R$ 2.734,73 só no
> proporcional). O gate #80-CG/CT acusou corretamente, mas só depois.
>
> **Fix (`_fer_data_ocorrencia`):** GOZADAS/PARCIAL_GOZADAS sem gozo declarado
> e `fim do concessivo > desligamento` ⇒ data da ocorrência = desligamento.
> Efeito: elegíveis = [PA 2024/25 (não deferido), proporcional (deferido)] =
> 2 × 2 linhas ⇒ o #80-CX zera a linha 0 e mantém a 1. O #80-CY (estreitar
> período) NÃO resolve este caso — a não deferida DIVIDE a data com a
> deferida; o remédio é a inativação por índice. O abort do #80-CX agora
> imprime (PA, data prevista) × datas da grade e avisa que as ocorrências
> não deferidas ficam ATIVAS.
>
> Ordem da grade com datas iguais: a do PJC (PA mais antigo primeiro) — é o
> pressuposto do #80-DF, confirmado neste PJC.
>
> Protegido por `test_inv159`.

---

## Regra obrigatória — Gate pós-PJC lê timestamps no fuso do PJE-Calc (#80-DT)

> **O PJC grava as datas como meia-noite BRT em milissegundos; o container
> roda em UTC.** `datetime.fromtimestamp()` devolvia 03:00 e a ocorrência do
> 13º de 09/06/2026 — exatamente a deferida (7/12 de 2026) — caía FORA da
> janela `01/01/2026–09/06/2026` (fim = 09/06/2026 00:00). O painel do
> 0001065-93 acusava "13º a maior R$ 1.192,02" à toa.
>
> Fix em `_verificar_escopo_deferido_pjc` (`_ms`) e na guarda
> `cartao_meses_zerados`: `fromtimestamp(ms/1000, tz=UTC−3).replace(tzinfo=None)`
> — o mesmo que `learning/pjc_diff.py` já fazia. Protegido por `test_inv160`.

---

## Regra obrigatória — Férias: linha = k-ésimo PA ELEGÍVEL (#80-CX/#80-DF)

> **As ocorrências de férias de período aquisitivo NÃO deferido são zeradas
> ANTES do Liquidar. Qual PA está em cada linha NÃO se adivinha por fórmula:**
>
> ```
> data da ocorrência = início do gozo (gozadas) | desligamento (indenizadas)
> elegível ⟺ data ∈ [periodo_inicio, periodo_fim]        31/31
> gozo padrão = fim do concessivo − (prazo − 1) dias    151/151
> linha[k] = k-ésimo PA elegível (a grade vem em ordem cronológica)
> ```
>
> ⚠️ **A fórmula anterior era um PROXY do gozo padrão** — `1º PA = max(admissão,
> aniversário ≤ periodo_inicio − 1 ano)`, `PA[k] = 1º PA + k`. Ela ficou
> **DESSINCRONIZADA** quando o #80-CY passou a derivar o período pela data da
> ocorrência: no 0000228-38 (09/09/2026) previu a série começando em 05/05/2023
> quando a grade tinha os PAs 2024 e 2025, e **zerou o PA 05/05/2024, deferido
> — R$ 13.300,00 a menos**. Subcálculo é justamente o erro que este filtro
> existe para não cometer.
>
> ⚠️ **Guardas obrigatórias:** o número de PAs elegíveis TEM de bater com o de
> linhas da grade — se não bate, **abortar** (não adivinhar); abortar se TODAS
> as linhas ficarem fora; `deferido` (DIREITO) manda, não `situacao` (FATO)
> — #80-DC; confirmação pelo **re-render do bean**, nunca pelo click (#80-CK).
>
> ⚠️ **Uma liquidação só** (regra do usuário, 09/09/2026): a série é derivável
> antes de liquidar, então não há segundo passe nem re-liquidação. O #80-CW
> (liquidar → exportar → ler o PA no PJC → zerar → re-liquidar) foi **removido**.
>
> **Caminhos refutados por medição (08–09/09/2026):**
>
> | tentativa | resultado |
> |---|---|
> | seção Férias (marcar GOZADAS) | com `✓ Férias salvas`, a verba **seguiu gerando** a ocorrência (#80-CU/CV) |
> | estreitar o período da verba (literal) | inócuo — a data de ocorrência é que filtra (#80-CY) |
> | derivar avos de `ferias.periodos` | erra **±1** (0001107-45 dá 18; o real é 19) |
> | casar ocorrência por data | ambíguo: várias dividem a data do desligamento (#80-CW) |
> | derivar o PA por fórmula de aniversário | proxy; dessincronizou e causou subcálculo (#80-DF) |
>
> Protegido por `test_inv138`.

---

## Regra obrigatória — Evolução salarial: esperar a `listagemMC` renderizar (#80-DJ)

> **A evolução do histórico só pode ser lida DEPOIS que a `listagemMC` renderiza
> — ela só existe após o round-trip A4J do `cmdGerarOcorrencias`.**
>
> Lendo na hora, a lista vinha VAZIA e a evolução era descartada: o histórico
> ficava com o valor ÚNICO em todas as competências, e **toda verba que usa o
> histórico passava a calcular pelo último salário**.
>
> O log denunciava a contradição em duas linhas seguidas, e ninguém tinha olhado:
> ```
> ✓ Ocorrências geradas para 'SALARIO BASE'
> ⚠ #80-L sem ocorrências geradas p/ 'SALARIO BASE' — evolução não aplicada
> ```
>
> **Medido no 0000763-64 (10/09/2026):** a prévia declara 6 degraus de evolução;
> as férias de 2021/2022/2023 saíram com base R$ 2.112,09 (último salário) em vez
> de 1.800,43 / 1.883,61 / 1.977,79 (a vigente em cada período) — **R$ 897 a mais**
> que o PJC do calculista, com os períodos aquisitivos JÁ corretos. As bases das
> ocorrências no PJC provam: definitivo `1800.43, 1883.61, 1977.79, 2112.09`;
> nosso, `2112.09` em todas.
>
> ⚠️ Não é problema de férias — atinge **qualquer cálculo com progressão
> salarial**, em toda verba que use o histórico.
>
> Protegido por `test_inv148`.

---

## Regra obrigatória — Bases compostas: históricos ADICIONAIS entram na base da verba (#80-DM)

> **`formula_calculado.base_calculo.bases_compostas` (`[{verba, integralizar}]`)
> é campo real da prévia e o bot o IGNORAVA.** No 0001156-86 (15/09/2026)
> 13º, FÉRIAS + 1/3, HE 50% e INTERVALO declaravam base `SALARIO BASE` +
> compostas `COMISSOES` (+ `ADICIONAL ACUMULO DE FUNCAO`); o PJC gerado saiu
> com **1** `HistoricoSalarialDaVerba` por verba, o PJC definitivo do
> calculista tem **2** (SALARIO BASE + COMISSOES) no 13º e nas férias.
> Violação direta da fidelidade prévia↔automação — e silenciosa.
>
> **DOM (`verba-calculo.xhtml`, região `tipoDaBaseTabelada == HISTORICO_SALARIAL`):**
> o PJE-Calc soma N históricos à base REPETINDO o ciclo
> `baseHistoricos` → `proporcionalizaHistorico` → `incluirBaseHistorico`;
> cada inclusão vira uma linha da tabela `listagemHistoricosDaVerba`
> (colunas *Histórico Salarial* / *Proporcionalizar*) — a mesma ground truth
> do bean já usada pelo #80-M para o histórico principal. Somar **outra
> VERBA** à base é outro bloco: `baseVerbaDeCalculo` + `integralizarBase` +
> `incluirItemProp` (tabela `listagem2`, colunas *Verbas/Reflexo* /
> *Integralizar*).
>
> **Implementado em `_incluir_bases_compostas_historico`** (chamado em
> `_preencher_form_parametros_verba` logo após a cadeia de tipos de base):
> 1. item cujo `verba` casa (sem acento/caixa) com o NOME de um histórico
>    salarial da prévia → select por label + click **NATIVO** em
>    `incluirBaseHistorico` + **verificação na tabela** + retry ×3;
> 2. `integralizar` **não existe para histórico** no PJE-Calc (só para verba,
>    via `integralizarBase`). O histórico adicional recebe o MESMO
>    *Proporcionalizar* da base (`base_calculo.proporcionaliza`) — é o que o
>    PJC definitivo mostra (`aplicarProporcionalidade=false` nos dois
>    históricos do 13º e das férias). O valor de `integralizar` é logado (`ℹ`);
> 3. item que NÃO é histórico (soma de outra verba) → `🛑 #80-DM … NÃO
>    suportada pelo bot; incluir manualmente`. **Nunca silencioso.**
> 4. a equivalência `MAIOR_REMUNERACAO ≡ HISTORICO+ÚLTIMA REMUNERAÇÃO` (skip do
>    re-render) é **desligada** quando há bases compostas — o painel de
>    históricos só renderiza em HISTORICO_SALARIAL.
>
> ⚠️ Ainda **não suportado**: base composta por OUTRA VERBA
> (`incluirItemProp`). O DOM está mapeado acima; o bot apenas denuncia.
>
> Protegido por `test_inv152` (grep) e `test_inv153` (fluxo com página stub).

---

## Regra obrigatória — FALTAS e FÉRIAS antes de Histórico/Verbas (#80-DH/#80-DI)

> **A ordem do manual é `Dados → Faltas → Férias → Histórico → Verbas → Cartão`.
> Faltas e Férias rodavam como fases 6 e 7, DEPOIS das Verbas — e o comentário
> do código afirmava seguir o manual. Não seguia.**
>
> Manual oficial, §"Sequência de Preenchimento Recomendada"
> (`knowledge/pje_calc_official/manual_completo.md:1102`):
> ```
> 1. Dados do Calculo > Salvar
> 2. Faltas > Salvar
> 3. Ferias (verificar sugestoes) > Salvar
> 4. Historico Salarial > Salvar
> 5. Verbas > Salvar
> ```
>
> **Por que não é preciosismo:**
> - as ocorrências da verba de FÉRIAS são geradas na fase de Verbas a partir do
>   que a **aba diz naquele momento**. Ajustar a aba depois deixa as ocorrências
>   com o gozo antigo, e a liquidação BLOQUEIA com *"Os períodos de gozo de
>   férias gravados nas ocorrências das verbas não podem divergir dos registros
>   de férias gozadas constantes da página Férias"* — 0000763-64 e 0000382-56
>   (09–10/09/2026). O #80-DG trata o sintoma; a ordem trata a causa.
> - as **FALTAS injustificadas mudam o PRAZO** de cada período aquisitivo
>   (manual §7: ≤5 faltas→30 dias, ≤14→24, ≤23→18, ≤32→12, >32→perdidas), logo
>   precisam estar lançadas antes de a aba ser conferida;
> - a aba é derivada de admissão/desligamento (fase 1) e **não depende de verba
>   alguma** — nada obrigava a deixá-la para o fim. Cedo, ainda pega uma conversa
>   Seam nova em vez da 5ª reabertura.
>
> ⚠️ **#80-DI — a fase CONFIRMA que a página carregou.**
> `_navegar_menu_via_click` devolve `True` pelo CLIQUE, não pelo destino. Com o
> bean Seam morto, a fase seguia adiante e reportava *"0 linha(s) auto-geradas"*
> + *"Sem linhas de férias para salvar (página vazia)"* — e os períodos
> aquisitivos deferidos NUNCA chegavam ao PJE-Calc (0000763-64, duas execuções
> seguidas: a aba ficou com a sugestão do PJE-Calc).
>
> Âncoras de `ferias.jsf`: botão Regerar, campo `prazoFeriasProporcionais`, ou
> qualquer `:situacao` de linha — mais a URL. Nenhuma presente ⇒ F+R + retry ×3
> ⇒ pendência explícita. **Nunca silencioso.**
>
> ⚠️ A ordem de Cartão↔Verbas NÃO muda: o cartão precede as verbas por causa do
> dropdown de colunas do `IMPORTADA_DO_CARTAO` (razão documentada em 18/05/2026).
>
> Protegido por `test_inv146` e `test_inv147`.

---

## Regra obrigatória — Situação não-gozada LIMPA o gozo (#80-DG)

> **Ao marcar um período aquisitivo como INDENIZADAS (ou qualquer situação
> não-gozada), o bot TEM de limpar os campos de gozo daquela linha.**
>
> O PJE-Calc pré-preenche o período de gozo de toda linha que ele sugere como
> GOZADAS (= fim do concessivo − (prazo − 1), medido 151/151). Quando a sentença
> diz que aquele período é INDENIZADO, trocar só a `situacao` deixa o gozo
> auto-gerado para trás — e a liquidação BLOQUEIA:
>
> *"Os períodos de gozo de férias gravados nas ocorrências das verbas não podem
> divergir dos registros de férias gozadas constantes da página Férias."*
>
> **Medido no 0000382-56 (10/09/2026), lendo o H2 direto** (admissão 19/08/2019,
> dispensa 19/10/2024 — o PJE-Calc sugeriu GOZADAS para quatro períodos e a
> sentença deferiu três como indenizados):
>
> ```
> 2019/2020 | G | gozo 20/07/2021   ok
> 2021/2022 | I | gozo 20/07/2023   ⚠ indenizada COM gozo
> 2020/2021, 2022/2023, 2023/2024 | I | null
> ```
>
> A prévia não declara gozo algum — o `20/07/2023` é resíduo do
> auto-preenchimento. **Uma linha basta** para travar o cálculo inteiro.
>
> ⚠️ **O id REAL do campo é `dataInicialDoPeriodoDeGozo{j}`** (e
> `dataFinalDoPeriodoDeGozo{j}`, `dobraDoPeriodoDeGozo{j}`). O id antigo **não
> casava com nada**: o gozo declarado na prévia era descartado em silêncio.
>
> ⚠️ A limpeza vem ANTES da escrita dos gozos declarados — invertido, apagaria o
> que a prévia acabou de informar. `PARCIAL_GOZADAS` não é limpo.
>
> Protegido por `test_inv145`.

---

## Regra obrigatória — Editar prévia no disco NÃO basta: há cache em memória

> **`_load_previa` consulta `_PREVIA_STORE` (memória) ANTES do arquivo.** Editar
> `data/calculations/previa_v2/<sessao>.json` direto é INÓCUO enquanto a sessão
> estiver em cache — a execução usa a versão antiga e o diagnóstico sai errado.
>
> **Custou um lote inteiro (0000763-64, 10/09/2026):** marquei os 5 períodos
> aquisitivos como deferidos no arquivo, rodei, e o log mostrou o período
> `15/08/2025` com apenas 2 deferidos — o estado ANTERIOR. A conclusão "a
> marcação de `deferido` não funciona" teria sido falsa.
>
> **Como editar de verdade:** `PATCH /api/previa/v2/{sessao}/salvar` com a
> prévia completa no corpo → `_save_previa` grava arquivo E cache. Reiniciar o
> container também limpa o cache (mas custa 3–5 min de Tomcat).
>
> Depois de qualquer manutenção em massa nos arquivos, **sincronizar o cache**
> reenviando cada prévia pelo endpoint.

---

## Regra obrigatória — Férias: a aba espelha o CONTRATO; `deferido` ≠ `situacao` (#80-DC)

> **A aba Férias lista TODOS os períodos aquisitivos do contrato — e um campo
> SEPARADO diz quais a condenação alcança.**
>
> O PJE-Calc gera a tabela de admissão + desligamento (manual §7). A prévia
> declarava só os que a IA julgou condenados, e a subdeclaração ficava
> **invisível** na revisão.
>
> **0000763-64 (09/09/2026):** a prévia declarou 2 dos 5 períodos; o PJC
> definitivo do calculista valorou os 5 (R$ 12.446,12 × R$ 4.915,89 nossos).
> Enquanto o erro do sistema era de EXCESSO a omissão ficava encoberta; com o
> #80-CY virou **subcálculo** — pior, porque não salta aos olhos.
>
> | campo | natureza | pergunta |
> |---|---|---|
> | `situacao` | **FATO** | o empregado gozou as férias? |
> | `deferido` | **DIREITO** | a sentença mandou pagar este período? |
>
> ⚠️ **São independentes.** Férias **GOZADAS mas não pagas** — ou pagas sem o
> terço — são `situacao=GOZADAS` **com `deferido=true`**. Foi exatamente o caso
> do 0000763-64, em que o calculista valorou três períodos gozados.
>
> `_norm_ferias_completar_periodos_do_contrato` acrescenta os PAs que faltam,
> com a situação sugerida pelo manual e **`deferido=False`**: o valor não muda —
> nascem fora da condenação — mas aparecem na prévia (destacados em âmbar, com
> checkbox) para o revisor marcar. `deferido=None` de prévias antigas resolve
> pelo comportamento anterior (gozado ⇒ não deferido).
>
> **Critério do período da verba** (`#80-CY`, agora exato): o menor
> `periodo_inicio` que ainda deixa de fora os PAs não deferidos —
> `(maior data de ocorrência indevida anterior à 1ª deferida) + 1 dia`.
>
> ⚠️ **CIRÚRGICO: só mexe quando há ocorrência INDEVIDA a excluir.** Sem essa
> guarda o critério estreitava **197 de 208** prévias do corpus, 189 delas sem
> nada a remover. Com ela: **10**.
>
> ⚠️ Erra-se de propósito para o lado **CEDO**: tarde demais PERDE um PA
> deferido (subcálculo irrecuperável); cedo demais inclui um a mais, que o
> #80-CX zera (recuperável).
>
> Efeito no corpus: aba completada em **24** prévias (+62 PAs); período
> estreitado em **10**.
>
> Protegido por `test_inv139` e `test_inv142`.


---

## Regra obrigatória — A aba Férias NÃO lista o PA proporcional (#80-DE)

> **A aba Férias só tem linha para períodos aquisitivos COMPLETOS. O
> PROPORCIONAL final não aparece — e isso NÃO é pendência.**
>
> Medido em **60/60** processos do corpus (09/09/2026): o número de linhas da
> aba é exatamente o número de PAs cujo ano se completou até o desligamento. O
> proporcional é apurado na **ocorrência da verba** (+ campo "Prazo das Férias
> Proporcionais"), não na aba.
>
> A tela do 0000228-38 confirma: contrato 05/05/2021→19/01/2026, **4 linhas**
> (2021/22 … 2024/25), sem 2025/26 — ainda que a verba gere a ocorrência do PA
> 05/05/2025 com 10 avos.
>
> **Duas consequências, ambas corrigidas:**
>
> 1. Período proporcional sem linha vira `ℹ`, nunca `🛑 #80-CU` — senão toda
>    rescisão fora do aniversário de admissão acusa pendência falsa ("as férias
>    vão apurar fora do deferido").
> 2. O mapeamento por PA (#80-DB) aceita casamento **PARCIAL**. Como o
>    proporcional NUNCA casa, exigir 100% fazia cair no índice **sempre** —
>    anulando o #80-DB justo depois de o #80-DC completar a aba. Sem o
>    mapeamento, com 5 declarados × 4 linhas, o índice só acerta por sorte.
>
> ⚠️ O PA proporcional CONTINUA em `ferias.periodos`: é ele que carrega o
> `deferido` da ocorrência proporcional, que o #80-CX consulta.
>
> Protegido por `test_inv144`.


---

## Regra obrigatória — Férias: contar linhas pela lista COMPLETA de `:situacao` (#80-DD)

> **A contagem de linhas da aba Férias usa a lista completa de `:situacao` —
> NUNCA `editaveis`, que é truncada em 40 ids.**
>
> Cada linha tem ~14 campos (prazo, situacao, dobra, abono, dias_abono e 3×
> gozo com início/fim/dobra). Contar linhas por `editaveis` parava em **3**:
> num contrato de 5 períodos aquisitivos, dois nunca eram vistos — e cada um
> virava `🛑 #80-CU período aquisitivo … SEM linha na tabela do PJE-Calc`, com
> as férias apurando fora do deferido.
>
> **Medido no 0000763-64 (09/09/2026):** contrato 13/09/2021→11/05/2026 = 5 PAs,
> e o log dizia *"3 linha(s) (extraído de editaveis)"*. É a origem da cascata de
> "período aquisitivo NÃO foi informado" que apareceu no lote do #80-CY.
>
> Protegido por `test_inv143`.

---

## Regra obrigatória — Férias: a linha é a do PERÍODO AQUISITIVO, não o índice (#80-DB)

> **Na seção Férias, a linha a editar é a que TEM aquele período aquisitivo —
> nunca a de mesmo índice na lista da prévia.**
>
> As linhas da tabela vêm do **CONTRATO**, em ordem cronológica; a prévia
> declara só os PAs relevantes. Com mais linhas que períodos declarados, o
> casamento por índice marca as PRIMEIRAS linhas — tipicamente os PAs
> **GOZADOS** — como INDENIZADAS, e deixa as deferidas no default. Inversão
> completa.
>
> O PJE-Calc então recusa a liquidação:
> *"Os períodos de gozo de férias gravados nas ocorrências das verbas não podem
> divergir dos registros de férias gozadas constantes da página Férias."*
>
> **Medido no 0000763-64 (09/09/2026):** 3 linhas na página × 2 períodos
> declarados (`13/09/2024`, `13/09/2025`, ambos INDENIZADAS).
>
> ⚠️ **Só passou a doer quando o save das Férias começou a funcionar
> (#80-CU/CV).** Antes o clique caía no botão de importar CSV e a fase inteira
> era um no-op — o erro de mapeamento nunca chegava ao bean. O PJC anterior
> desse processo mostra o efeito da fase morta: **5 ocorrências** de férias
> (PAs 2021–2025) valoradas em R$ 13.343,13, com três PAs gozados incluídos.
>
> **Fix:** ler o PA de cada linha (primeira data do `<tr>`), casar com
> `ferias.periodos` por PA (tolerância de 45 dias, como no #80-CT) e editar a
> linha casada. Se algum período não casar, cai no índice — **com log**, nunca
> em silêncio.
>
> Protegido por `test_inv141`.

---

## Regra obrigatória — Releitura NÃO confirma save RECUSADO (#80-CZ)

> **O #80-CO (confirmar o save de parâmetros por releitura do bean) vale APENAS
> para o save SILENCIOSO — sem mensagem de sucesso E sem erro. Mensagem
> EXPLÍCITA de recusa do servidor VETA a confirmação.**
>
> **Bug (0000228-38, 09/09/2026):** o `#80-N` capturou
> `['Campo obrigatório: Histórico Salarial…']` e, na linha seguinte, o `#80-CO`
> declarou `✓ save CONFIRMADO por releitura pós-Cancelar` — o período batia
> porque já estava gravado de uma execução anterior, enquanto o campo que
> faltava (a base histórico) ficara por preencher.
>
> O estrago não é o log enganoso: como o `#80-CO` retorna `True`,
> `ParametrosVerbaAbortadosError` NÃO é levantada e **o retry ×3 do #80-BY não
> engata** (`test_inv104`). Uma falha recuperável virou terminal — a liquidação
> travou em *"Falta selecionar pelo menos um Histórico Salarial para apurar o
> Valor Devido da Verba SALDO DE SALÁRIO"* e o cálculo saiu sem PJC.
>
> **Fix:** `_msgs_save_falho` guarda o que o `#80-N` leu; o `#80-CO` veta a
> confirmação quando alguma mensagem casa `campo obrigat | obrigatorio |
> invalid | incompativ | nao pode | erro:` (comparação sem acentos). O veto vem
> **antes** da releitura — não adianta navegar para depois desconsiderar.
>
> ⚠️ As mensagens são **zeradas por verba** (topo de
> `_configurar_parametros_pos_expresso`): erro de OUTRA verba não pode vetar a
> confirmação desta.
>
> Protegido por `test_inv140`.

---

## Regra obrigatória — Férias: os PAs vêm da ABA, e o período filtra pela DATA DA OCORRÊNCIA (#80-CY)

> **Os períodos aquisitivos NÃO são derivados do período da verba. Eles vêm da
> aba Férias, que o PJE-Calc gera de admissão + desligamento. O período da verba
> filtra quais deles geram ocorrência — pela DATA DA OCORRÊNCIA, que é o início
> do GOZO (gozadas) ou o DESLIGAMENTO (indenizadas).**
>
> Manual oficial, §7 (`knowledge/pje_calc_official/manual_completo.md:207`):
> *"O sistema gera automaticamente os dados de férias a partir de: datas de
> admissão e desligamento, regime de trabalho, registros de faltas
> injustificadas"*; *"Período Aquisitivo: períodos sucessivos de um ano contados
> da data de admissão"*. O mapeamento DOM diz o mesmo
> (`docs/dom-mapping/08-paginas-secundarias.md:192`): "Aquisitivo / Concessivo
> (datas — **derivadas das datas do contrato**)".
>
> **Cadeia completa, medida no corpus (09/09/2026):**
> ```
> 1. PA[k]          = admissão + k anos                          (manual §7)
> 2. concessivo[k]  = PA_fim[k] + 1 dia  →  + 1 ano              (manual §7)
> 3. situação       = GOZADAS se concessivo ≤ desligamento,
>                     INDENIZADAS se termina depois              (manual §7)
> 4. gozo padrão    = fim do concessivo − (prazo − 1) dias       151/151
> 5. data da ocorr. = início do gozo (gozadas) | desligamento (indenizadas)  31/31
> 6. a verba gera ocorrência do PA  ⟺  data ∈ [periodo_inicio, periodo_fim]  31/31
> ```
>
> ⚠️ **Isto CORRIGE a leitura anterior de que "o período da verba governa a série
> com 1 ano de atraso".** Aquela fórmula (`1º PA = max(admissão, aniversário ≤
> periodo_inicio, menos 1 ano)`) ajustava 54/54 por ser um **proxy**: o gozo
> padrão cai perto de um ano depois do início do PA (é o fim do concessivo menos
> o prazo). Ela descrevia a correlação, não o mecanismo. O passo 6 é o mecanismo.
>
> **Consequência prática do fix `_norm_ferias_periodo_limitado_ao_deferido`:**
> estreitar `periodo_inicio` exclui PAs **pela data do gozo** — o que coincide
> com "não deferido" no caso comum (a condenação alcança os ÚLTIMOS PAs), mas
> **não é o mesmo critério**. Quando a sentença defere PAs ANTIGOS, o
> estreitamento os elimina indevidamente:
>
> | 0000763-64 | PAs valorados | total |
> |---|---|---|
> | PJC definitivo do calculista | 2021, 2022, 2023, 2024, 2025 | R$ 12.446,12 |
> | sistema após o estreitamento | 2024, 2025 | R$ 4.915,89 |
>
> A prévia declarava só 2 dos 5 PAs; o estreitamento converteu a subdeclaração
> em **subcálculo de R$ 7.530,23**. Antes o erro era de excesso (~R$ 900 a
> maior); passou a ser de falta — pior, porque não salta aos olhos na
> conferência.
>
> ⚠️ **O critério EXATO, derivável da prévia**, é
> `periodo_inicio = min(data_da_ocorrência dos PAs deferidos)` — e não
> `1º PA deferido + 1 ano`. Com a cadeia acima, essa data é calculável sem que a
> IA declare o gozo.
>
> ⚠️ Só ESTREITA; `periodo_fim` fica INTOCADO (encurtá-lo mexeria nos avos do PA
> proporcional final); PA `GOZADAS`/`NAO_DIREITO` não conta como deferido.
> ⚠️ **GOZADAS ≠ não devido.** Férias gozadas mas não pagas (ou pagas sem o
> terço) seguem sendo condenação — foi o caso do 0000763-64.
>
> Efeito no corpus: **8 de 208** prévias com férias `PERIODO_AQUISITIVO`.
>
> Protegido por `test_inv139`.

---

## Regra obrigatória — Férias: DETECÇÃO, nunca zeragem automática (#80-CS)

> **O gate dimensiona o excesso das férias (avos gerados × deferidos) para
> orientar a conferência, mas NÃO decide o que zerar. NÃO automatizar.**
>
> **Por que (medido em 08/09/2026 contra ground truth):** derivar os avos
> deferidos de `ferias.periodos` erra **±1**:
>
> | caso | derivação | verdade |
> |---|---|---|
> | 0001107-45 (PJC definitivo) | 18 | **19** (o calculista manteve 12 + 7) |
> | 0000772-26 (sentença) | 12 | **13** (integrais + 1/12) |
>
> Um avo de erro faz a seleção automática escolher o subconjunto errado e
> **subestimar o título** — erro pior que o excesso que a regra combate.
>
> **Por que o 13º pode e as férias não:** o 13º tem `janela_ocorrencias_*`,
> uma janela de DATAS derivada do período deferido, e o bot inativa por data
> (#80-CM). A ocorrência de férias não carrega o período aquisitivo de origem,
> e várias dividem a mesma data (0000772-26 tem duas em 30/04/2026;
> 0001107-45 idem em 11/10/2025, uma devida e outra não). Não há chave.
>
> **O que o gate faz:** lista as ocorrências com data, avos e valor, e informa
> `avos_gerados × avos_deferidos_aprox (excesso ~N avos)`, com aviso explícito
> de estimativa ±1. Períodos aquisitivos `GOZADAS` contam zero.
>
> **#80-CT — a chave EXISTE no PJC (mas não na grade).** A ocorrência de férias
> carrega `dataInicialPeriodoAquisitivo` / `dataFinalPeriodoAquisitivo`. O gate
> passou a casar ocorrência ↔ `ferias.periodos` por essa chave (tolerância de
> **45 dias** no fim do PA — a data declarada pela IA diverge da apurada:
> 0000772-26 declarou 01/05/2026, o PJE-Calc apurou 08/06/2026; 45 dias não
> alcança o PA vizinho, que dista um ano). Agora o aviso NOMEIA as ocorrências
> a zerar, com PA e valor.
>
> **Validação contra o PJC definitivo do 0001107-45: 4/4.** As duas que o
> calculista manteve são exatamente as de PA declarado; as duas que ele zerou
> (R$ 2.101,71 + R$ 2.227,80 = R$ 4.329,51) têm PA de anos não deferidos.
>
> ⚠️ **Guarda obrigatória:** se NENHUMA ocorrência casar, o gate NÃO acusa todas
> — a declaração é que está fora do apurado. Sem isso, o 0000772-26 acusaria as
> 4 (R$ 8.831,40) em vez das 3 corretas (R$ 6.488,37).
>
> ⚠️ **Ainda assim NÃO automatiza a zeragem:** a grade editável
> (`parametrizar-ocorrencia.xhtml`) **não expõe** o período aquisitivo — só
> `dataInicial`, `valorDevido` e `ativo`. A chave existe no PJC exportado, não
> no formulário, então o bot não tem como casar em tempo de preenchimento.
> Automatizar exigiria que o PJE-Calc expusesse o PA na grade, ou um segundo
> passe pós-liquidação (liquidar → exportar → reabrir → zerar → religuidar).
>
> Protegido por `test_inv134` e `test_inv135`.

---

## Regra obrigatória — SALDO DE SALÁRIO: CALCULADO + proporcionalidade (#80-CR)

> **Regra do usuário (juiz/calculista, 08/09/2026):**
>
> > "O saldo de salário é sempre referente ao último mês de trabalho, em
> > proporcionalidade aos dias trabalhados. O período deve contemplar do início
> > do último mês de trabalho até a data da dispensa, **nunca** considerando o
> > aviso prévio indenizado projetado. A base é o último salário, sempre
> > selecionada a opção de proporcionalidade. **O preferido é que o PJE-Calc
> > apure o valor e o sistema apenas ajuste os parâmetros conforme a sentença.**"
>
> **Modelo obrigatório:** `valor=CALCULADO`, base `HISTORICO_SALARIAL` (último
> salário) com **`proporcionaliza=SIM`**, `divisor=OUTRO_VALOR=1`,
> `multiplicador=1`, `quantidade=INFORMADA=1`, período do **1º dia do mês da
> dispensa até a dispensa**. A proporcionalidade faz o PJE-Calc ratear a base
> pelos dias do período — **não se conta dias**.
>
> **Auditoria que motivou (56 processos, 08/09/2026):**
> - `proporcionaliza=SIM` em **0 de 56**;
> - **41 saldos como INFORMADO**, dos quais **28 sem exceção nenhuma** — a IA
>   fazia a conta à mão ("R$ 1.701,00 / 30 × 12 = R$ 680,40") e informava o
>   resultado, em vez de deixar o PJE-Calc apurar;
> - dos 15 CALCULADO, 13 usavam `divisor=30 + quantidade=<dias>`, modelo que
>   depende de a IA contar certo — e produziu `quantidade=30` num saldo e
>   `divisor=220` em outro. A proporcionalidade elimina a contagem.
>
> ⚠️ **SALDO ≠ SALÁRIO RETIDO.** Retido é mês **INTEGRAL** não pago (verba
> própria, período do mês inteiro); saldo é a fração do **mês da dispensa**. O
> normalizer **não coage** verba de saldo cujo período cai fora do mês da
> dispensa — apenas sinaliza, porque renomear mudaria a identidade da verba.
> Medido: 8 verbas nessa situação (0000200-70 tinha três "SALDO DE SALÁRIO",
> sendo dez/jan salários retidos e só fev o saldo real).
>
> ⚠️ **#80-DA — só coagir quando houver COMO NOMEAR a base.** Um
> `base_calculo` HISTORICO_SALARIAL sem `historico_nome` faz o bot tentar
> incluir o histórico `''` na tabela da verba; o PJE-Calc RECUSA o save
> (*"Campo obrigatório: Histórico Salarial"*) e a liquidação trava em *"Falta
> selecionar pelo menos um Histórico Salarial para apurar o Valor Devido da
> Verba SALDO DE SALÁRIO"* — a coerção transformava um saldo INFORMADO que
> funcionava num cálculo **sem PJC**. Medido em 0000228-38, 0000565-27 e
> 0001972-05 (09/09/2026).
>
> A base é escolhida por `_historico_base_do_saldo`, nesta ordem: (1) histórico
> único; (2) um chamado "ÚLTIMA REMUNERAÇÃO"; (3) exatamente UM vigente na
> dispensa. Com dois vigentes (`SALARIO BASE` + `ADICIONAL DE INSALUBRIDADE`,
> 0000565-27) a escolha é **jurídica, não mecânica**: o saldo fica como a IA
> emitiu e só o período é ajustado. Preservar o valor da IA é melhor que
> arriscar uma base incompleta — e muito melhor que não liquidar.
>
> **Defesas:** prompt (`extraction_v2.py`, §4.4.saldo) + normalizer
> (`_norm_saldo_salario_calculado_proporcional`). Efeito medido no corpus (203
> prévias com saldo): **35 coagidos**, 23 preservados (sem base nomeável ou
> salário retido).
>
> Protegido por `test_inv132` e `test_inv133`.

---

## Regra obrigatória — Súmula 340: divisão SÓ com determinação EXPRESSA na sentença (#80-DR)

> **Regra do usuário (16/09/2026, 0001065-93) — delimita o #80-DK abaixo:**
> *"A melhoria implementada em relação à remuneração variável somente deve
> ser usada quando a sentença expressamente determinar a utilização da Súmula
> 340 do TST."* Ter **duas bases** (salário-base + adicional noturno, Súmula
> 264) **NÃO é remuneração variável** — é UMA verba, hora cheia, com o
> adicional em `bases_compostas`.
>
> **Bug (0001065-93, sessão 357eba81, 16/09/2026):** sentença com base
> "salário-base + adicional noturno (Súmula 264)", silente quanto à 340. A IA
> concluiu na Etapa 1 que a súmula não se aplicava e emitiu UMA verba com
> `bases_compostas=[ADICIONAL NOTURNO]`, mult 1.5. O normalizer #80-DK
> **dividiu assim mesmo** — o histórico ADICIONAL NOTURNO estava
> `parcela=VARIAVEL` — gerando `HORAS EXTRAS 50% - TEMPO A - REMUNERAÇÃO
> VARIÁVEL` e `INTERVALO INTRAJORNADA - REMUNERAÇÃO VARIÁVEL` (mult 0.5 sobre
> o adicional noturno, divisor Hs Trabalhadas) e a fixa PERDEU o adicional da
> base. PJC definitivo do calculista (CALCULO_278804): as duas removidas; o
> ADICIONAL NOTURNO devolvido como histórico-base adicional (#80-DM) em HE,
> INTERVALO, 13º e FÉRIAS.
>
> **Defesas (3 camadas):**
> 1. **Prompt** (§4.4.sumula340.mista) — gatilho único: "SOMENTE quando a
>    sentença determinar EXPRESSAMENTE a Súmula 340"; "Ter DUAS BASES não é
>    remuneração variável"; `parcela=VARIAVEL` no histórico só p/ comissões/
>    produção/peça/gorjeta — adicionais legais são FIXA. O antigo "mesmo que a
>    sentença não cite" foi REVOGADO (`test_inv150` exige a ausência).
> 2. **Normalizer** (`_norm_sumula_340_base_mista_duas_verbas`,
>    `_menciona_sumula_340_expressa`): gate ANTES dos sinais. Fonte primária =
>    `sentenca_texto` (novo kwarg de `normalize_v2_json`, passado pela Etapa 2
>    via `_texto_sentenca_para_normalizer` — só o texto colado + o arquivo
>    "sentença/decisão principal", nunca CCT/contracheque). Sem o texto, a
>    menção na própria verba (`nome_pjecalc`/`nome_sentenca`/`comentarios`).
>    Menção NEGADA numa janela de ±70 chars ("não se aplica", "não menciona",
>    "sem aplicação", "afasta") não conta. Aceita OJ 397 SDI-1.
> 3. **Bot** — inalterado (só aplica a prévia).
>
> Validado: o JSON real da IA (0001065-93) passa pelo normalizer com HE e
> INTERVALO ÚNICOS, base SALÁRIO BASE + ADICIONAL NOTURNO, mult 1.5 — igual
> ao definitivo. Protegido por `test_inv158` (+ `test_inv149/150` ajustados).
> ⚠️ #80-CH (multiplicador só-adicional) NÃO foi alterado: continua a coagir
> quando a base é SÓ variável com sinal textual (comissionista etc.).

## Regra obrigatória — Súmula 340 base mista = DUAS verbas (#80-DK) — ver gate #80-DR

> **Regra do usuário (15/09/2026, 0001156-86):** verba de **duração do
> trabalho** (horas extras, adicional noturno, intervalos inter/intrajornada,
> sobreaviso, in itinere) com remuneração **parte FIXA + parte VARIÁVEL** exige
> **DUAS verbas**, uma por parcela, com indicação específica no nome. Nunca
> multiplicador médio. ~~mesmo que a sentença não cite a Súmula 340~~ —
> **REVOGADO em 16/09/2026 (#80-DR): só com a Súmula 340 determinada
> EXPRESSAMENTE na sentença.**
>
> **Bug (0001156-86, sessão b3d85551):** a IA emitiu UMA verba
> `HORAS EXTRAS 50%` com `historico_nome=SALARIO BASE` +
> `bases_compostas=[COMISSOES]` + mult 1.5 (idem INTERVALO INTERJORNADAS). O
> #80-CH detectava a base mista e só AVISAVA; o PJE-Calc aplicou a hora CHEIA
> também sobre as comissões. O calculista corrigiu à mão criando
> `HORAS EXTRAS 50% - REMUNERAÇÃO VARIÁVEL` e `INTERVALO INTERJORNADAS -
> REMUNERAÇÃO VARIAVEL` (PJC definitivo CALCULO_278573).
>
> **Receita (do PJC definitivo):**
>
> | campo | FIXA | VARIÁVEL |
> |---|---|---|
> | nome | `HORAS EXTRAS 50%` | `HORAS EXTRAS 50% - REMUNERAÇÃO VARIÁVEL` (≤50, #80-O) |
> | estratégia / alvo | `expresso_direto` / `HORAS EXTRAS 50%` | `expresso_adaptado` / **mesmo alvo** (passada extra #80-BY-12 cria a 2ª e renomeia; Manual fica Manual) |
> | `parcela` | FIXA | **VARIAVEL** |
> | base | histórico fixo (sem a variável em `bases_compostas`) | histórico `parcela=VARIAVEL` (COMISSOES) |
> | divisor | 220 / CARGA_HORARIA | **`IMPORTADA_DO_CARTAO` coluna "Hs Trabalhadas"** se a quantidade vem do cartão; senão o da fixa |
> | multiplicador | 1.5 | **0.5** (= mult − 1; mult ≤ 1 fica igual — adicional noturno 0.2) |
> | quantidade / período / incidências / ocorrência | — | idênticos |
> | reflexos | RSR/aviso/13º/férias | espelhados, alvo `<REFLEXO> SOBRE <nome variável>` |
>
> **Defesas (3 camadas + bot):**
> 1. **Prompt** (`extraction_v2.py`, §4.4.sumula340.mista) — tabela fixa × variável,
>    aplicada a HE/interjornada/intrajornada/adicional noturno; a linha do
>    ADICIONAL NOTURNO abre a exceção do divisor importado para a verba variável.
> 2. **Normalizer** (`_norm_sumula_340_base_mista_duas_verbas`, ANTES do #80-CH):
>    detecta histórico fixo + parcela variável (`bases_compostas` → histórico
>    `parcela=VARIAVEL` ou sinal de comissão; fallback: comentário cita comissão
>    e há UM histórico VARIAVEL) e DIVIDE na prévia. Idempotente (irmã
>    `- REMUNERAÇÃO VARIÁVEL` já existente ⇒ não divide). `#80-AF` deixa de
>    coagir o divisor quando `parcela=VARIAVEL` com coluna declarada. O aviso
>    "BASE MISTA" do #80-CH silencia quando a irmã existe.
> 3. **Bot** (`playwright_v2.py`) — só APLICA, mas tinha 3 lacunas que fariam a
>    verba variável sair errada em silêncio: (a) o Divisor `IMPORTADA_DO_CARTAO`
>    é um **mini-crud** (`tipoImportadadoDoCartaoDePontoDivisor` +
>    `incluirCartaoDePontoDivisor` + `listagemCartaoDePontoDivisor`,
>    verba-calculo.xhtml 979-1030) e o bot só selecionava a option — novo
>    `_vincular_cartao_ponto_divisor` com native click, verificação na listagem
>    e `🛑 #80-DK` no log; (b) a heurística de coluna mandava INTERJORNADAS para
>    "Intrajornada" — agora "Interjornada"; (c) com duas verbas de mesmo prefixo,
>    o Exibir e o checkbox do reflexo casavam por `includes()` — passada 0 por
>    célula EXATA (inv2) antes do includes.
>
> ⚠️ **Fidelidade prévia↔automação:** a divisão ocorre no normalizer, ANTES da
> prévia; o revisor vê as duas verbas e o bot apenas aplica.
>
> Protegido por `test_inv149`, `test_inv150` e `test_inv151`.

---

## Regra obrigatória — Súmula 340 do TST: multiplicador é SÓ o adicional (#80-CH)

> **Horas extras sobre PARCELA VARIÁVEL** (comissionista, produtividade, peça,
> gorjeta, tarefa) condenam **apenas o ADICIONAL** — a hora normal já foi paga
> embutida na parcela variável. Logo:
>
> `multiplicador = adicional / 100` → **0.5** (50%), **0.55** (55%), **0.6** (60%)
> — **NUNCA** 1.5 / 1.55 / 1.6, que é a hora cheia do mensalista.
>
> **Bug (0001002-68, 09/08/2026):** a verba `HORAS EXTRAS 55% - COMISSIONISTA -
> SUM 340 TST` saiu com `multiplicador 1.55` no PJC — R$ 14.302,70 liquidados
> contra ~R$ 5.075,15 devidos (**R$ 9,2 mil a maior, 2,8× o correto**). O
> comentário da própria extração dizia "adicional de 55%": a súmula foi
> compreendida e o multiplicador saiu cheio assim mesmo. Auditoria: a expressão
> "Súmula 340" **não existia em nenhuma camada** do sistema — das 2 ocorrências
> históricas, uma saiu 0.5 (certa) e outra 1.55 (errada). O acerto dependia do
> acaso da leitura.
>
> **Defesas (2 camadas + teste):**
> 1. **Prompt** (`extraction_v2.py`, §4.4.sumula340) — primária: tabela
>    adicional→multiplicador, regra mecânica e sinais de reconhecimento.
> 2. **Normalizer** (`_norm_sumula_340_multiplicador`) — salvaguarda: coage
>    `multiplicador > 1` para `multiplicador − 1` quando há sinal de parcela
>    variável no nome, comentário ou base de cálculo.
>
> ⚠️ **BASE MISTA (fixo + variável) NUNCA é coagida** — só sinalizada. Empregado
> com salário base + comissões recebe HE cheia (1.5) sobre a parte FIXA e
> só-adicional (0.5) sobre a VARIÁVEL; cortar o multiplicador único pela metade
> subestimaria a parte fixa — erro tão grave quanto o excesso que a regra
> combate. O correto são **duas verbas**. Descoberto na varredura de regressão
> sobre 336 prévias (0000855-42: base `SALARIO BASE` + `COMISSAO EXTRAFOLHA`).
>
> Protegido por `test_inv122` e `test_inv123`.

---

## Regra obrigatória — Regerar Ocorrências após cada alteração

> **TODA alteração de parâmetro ou ocorrência de qualquer verba DEVE ser
> seguida de "Regerar Ocorrências" para que o PJE-Calc recompute downstream.**
>
> Comportamento documentado pelo usuário (25/05/2026): "toda vez que houve
> alteracao em algum parametro ou ocorrencia de qualquer verba é preciso regerar".
>
> Implementação: helper `_regerar_com_modal_confirmacao(sobrescrever, ...)` em
> `modules/playwright_v2.py`. Chamado em 4 pontos:
>
> 1. **Após cada save de parâmetros** (em `_configurar_parametros_pos_expresso`,
>    pós `✓ Parâmetros 'XXX' salvos`) — `sobrescrever=False`
> 2. **PROATIVO antes de linkOcorrencias** de verba INFORMADO+DESLIGAMENTO
>    (em `_configurar_ocorrencias_informado_inline`) — `sobrescrever=True`
> 3. **Após cada save de ocorrências** (em `_configurar_ocorrencias_informado_inline`,
>    pós `✓ Ocorrências de 'XXX' salvas`) — `sobrescrever=False`
> 4. **Final de fase 4** (`_regerar_ocorrencias_verbas`) — `sobrescrever=False`
>
> O helper trata corretamente o `<rich:modalPanel>` "Confirmação" com botões
> Ok/Cancelar que o botão `regerarOcorrencias` abre — **NÃO usar `page.on("dialog")`**
> porque é um modal HTML, não dialog nativo do browser. Bug histórico
> documentado em commit `e9dd13f` (25/05/2026): bot anterior deixava o modal
> aberto, bloqueando navegação subsequente (`linkOcorrencias` falhava).
>
> ⚠️ **21/12/2026:** sucesso do Regerar = resposta "Operação realizada com
> sucesso" do servidor, e ainda assim não muda a grade se o menu Verbas foi
> aberto por clique naquela conversa: reabrir, abrir pela URL e reler (ver
> "Nenhuma ocorrência ATIVA fora do período da verba"). Os dois modos recriam a grade pelo período; Manter recopia os campos
> editados das ocorrências de mesmas datas.
>
> **Sobrescrever vs Manter:**
> - `sobrescrever=True` → descarta ocorrências antigas. Usar em PROATIVO antes
>   de linkOcorrencias de INFORMADO+DESLIGAMENTO+período curto (ocorrências
>   default do Expresso ficam fora do range)
> - `sobrescrever=False` → preserva edições manuais nas ocorrências. Usar
>   após save de parâmetros (queremos atualizar apenas o que mudou) e após
>   save de ocorrências (preservar valorDevido recém-editado)

---

## Regra obrigatória — Preservar progresso conquistado

> **TODA correção, refatoração ou melhoria DEVE preservar os avanços já alcançados.**
>
> Antes de remover/alterar código (especialmente recoveries, fallbacks, F+R, retries,
> ou qualquer lógica "defensiva"), valide:
>
> 1. **Identifique o avanço que aquele código representa** — qual cenário ele resolve?
>    Há git blame, comentário INVARIANTE ou regra em CLAUDE.md citando-o?
> 2. **Verifique se o cenário foi realmente resolvido pela mudança nova** — não basta
>    "achar" que está coberto. Rode um teste do cenário específico.
> 3. **Quando remover algo que servia de safety net, adicione uma proteção equivalente**
>    (assertion, monitoring, fallback alternativo) — ou explicitamente documente o
>    risco aceito + cenário em que falha.
> 4. **Em commits que removem código, citar os avanços específicos preservados** —
>    "Removido X porque novo Y cobre o caso Z testado no commit ABC".
>
> Razão: por meses esta automação foi construída via cascata de fixes incrementais.
> Cada Opção (B/C/D/F/Recovery LEVE/Recovery wrong-page/etc.) resolve uma falha
> específica observada num teste real. Remover sem cuidado faz regredir para o estado
> documentado na história de bugs. **A regressão é o inimigo silencioso.**

## Invariantes do bot — NÃO REVERTER (descobertas 25/05/2026 via DOM forense)

> Esta seção lista 7 invariantes do bot v2 descobertos via DOM dump forense
> da sessão proc. 0000296-85.2026 INDENIZAÇÃO POR DANO MORAL. Cada invariante foi validado
> por teste real e existe para impedir bug-regressão concreto.
>
> **Validação automática:** `tests/test_invariantes_indenizacao.py` (grep-based)
> falha em CI se qualquer dos 7 invariantes for revertido. Rode antes de editar
> `modules/playwright_v2.py`:
>
> ```bash
> pytest tests/test_invariantes_indenizacao.py -v
> ```

### Invariante 1 — Modal `rich:modalPanel` "Confirmação" do Regerar

**Bug histórico (commit `e9dd13f`):** Bot anterior usava
`self._page.once("dialog", lambda d: d.accept())` para o Regerar Ocorrências.
Mas o JSF `<rich:modalPanel>` "Confirmação" (com botões Ok/Cancelar) é overlay
HTML — NÃO um dialog nativo do browser. Modal ficava aberta, bloqueando
qualquer navegação subsequente.

**Fix:** método `_regerar_com_modal_confirmacao(sobrescrever, ...)` em
`modules/playwright_v2.py`. Localiza botão "Ok" no DOM (`offsetParent !== null`),
clica via onclick-exec ou native.

**Marcador no código:** `INVARIANTE PERMANENTE — modal Confirmação Regerar` deve
permanecer em `_regerar_com_modal_confirmacao`.

### Invariante 2 — Matcher EXATO POR TD em linkOcorrencias

**Bug histórico (commit `36fe24e`):** Matcher anterior usava
`tr.textContent.includes("INDENIZAÇÃO")`. PJE-Calc tem `<tr>` outermost de
layout que envolve sidebar+main e contém TODO texto da página. Match retornava
esse TR + primeira `a.linkOcorrencias` dentro = row 0 (13º SALÁRIO).

**Fix:** iterar `linksMain = [...a.linkOcorrencias].filter(a => !id.includes(':listaReflexo:'))`.
Para cada link, ler tds da MESMA linha (`a.closest('tr').querySelectorAll('td')`).
Match só se `td.textContent.trim() === alvo` (igualdade exata).

**Marcador no código:** comentário `# Bug histórico (...)` no início do helper.

### Invariante 3 — Native Playwright click em linkOcorrencias (não onclick-exec)

**Bug histórico (commit `1908b8d`):** Per CLAUDE.md já documentado para
linkParametrizar — `new Function(onclickStr).call(a, ev)` não dispara A4J.AJAX
de forma confiável em headless Firefox + JSF 1.2. Native `locator.click(force=True)`
dispara evento real do browser com event.target correto.

**Fix:** localizar id via JS (rapidez), clicar via `self._page.locator(f"a#{esc}").click(force=True)`.

### Invariante 4 — Regerar após CADA save (parâmetro OU ocorrência)

**Regra do usuário (25/05/2026, commit `cdd6c00`):** "toda vez que houve
alteracao em algum parametro ou ocorrencia de qualquer verba é preciso regerar".

**Fix:** chamadas em 4 pontos com `sobrescrever` apropriado — ver seção
"Regra obrigatória — Regerar Ocorrências após cada alteração" acima.

### Invariante 5 — Cascade A→B→C→D em linkOcorrencias

**Bug histórico (commit `2c9e60e`):** Strategy A (onclick-exec) sozinha NÃO
navegava para `parametrizar-ocorrencia.jsf` em PJE-Calc Cidadão H2 local.
Strategy B (native click) NAVEGOU pela primeira vez no DOM forense.

**Fix:** cascade defensivo com sucesso = `inputs valorDevido > 0`:
1. A onclick-exec
2. B native Playwright click(force=True)  ← funciona na maioria dos casos
3. C jsfcljs(form, {linkId}, '') — POST completo via helper PJE-Calc
4. D form.submit() com hidden input — bypass AJAX

Entre strategies, se URL ≠ verba-calculo.jsf, re-navega para listagem.
Se NENHUMA funciona, cai no recovery existente (Regerar+retry).

### Invariante 6 — Filtro DESLIGAMENTO desmarca ocorrências fora do período

**Bug histórico (commit `66228e6`):** PJE-Calc gera ocorrências MENSAIS para
o contrato inteiro (e.g. 9 rows apr-dec/2025), IGNORANDO o
ocorrencia_pagamento=DESLIGAMENTO do verba. Sobrescrever Regerar limpa
valorDevido mas mantém a estrutura de 9 rows.

**Fix (portado de `modules/playwright_pjecalc.py` v1):** para
ocorrencia_pagamento=DESLIGAMENTO + n > 1:
1. Iterar `input[type="checkbox"][id*=":listagem:"][id$=":ativo"]`
2. Ordenar por índice (`:listagem:N:ativo`)
3. Desmarcar TODAS exceto a última (mês de demissão)
4. Distribuição de valor: `[0,0,...,valor_total]` (última linha)

### Invariante 7 — Forensic DOM dump em 4 fases de INDENIZAÇÃO

**Justificativa:** Sem o dump, foi impossível identificar:
- onclick-exec não navegava (eduardo via `url_after`)
- matcher pegava row errada (`row_tds` no metadata)
- 9 rows existem mesmo após Sobrescrever (limite arquitetural H2)

**Fix:** `_dump_dom_indenizacao(verba, fase)` em pontos pre_click /
post_click / pre_recovery / post_recovery. Endpoints `/api/diag/dumps` e
`/api/diag/dump/{filename}` permitem inspeção.

Manter mesmo após INDENIZAÇÃO estar resolvida — é safety net para verbas
similares (futuras INFORMADO+DESLIGAMENTO+período curto).

---

## Melhorias pendentes — NÃO são limites arquiteturais

> Estas são pendências de investigação ativa. NÃO documentar como
> "limite arquitetural aceito" — são problemas reais a serem resolvidos.

### MP-1: INDENIZAÇÃO INFORMADO+DESLIGAMENTO+período curto — ✅ RESOLVIDO via H3

**Estado FINAL (25/05/2026, test 39, commit `6c66afe`):** ✅ 0 erros, **PJC exportado**.

**Solução adotada (H3 — Re-routing para Manual):**

Em `fase_verbas` (modules/playwright_v2.py), antes do split expresso/manual:
- Detecta verbas INFORMADO+DESLIGAMENTO
- Move da lista expresso para a lista manual
- `_lancar_verba_manual` cria com ocorrencia_pagamento=DESLIGAMENTO desde T0
- Sem alteração pós-geração → sem alert "param alterado APÓS geração"

**Hipóteses anteriores fracassadas (NÃO repetir — alert é temporalmente estrutural):**
1. ❌ Sobrescrever pós-params (`312839e` revertido `ac0c712`) — listagem vazia mid-loop.
2. ❌ Skip Regerar pós-params (`23f69ae` revertido `5bca99e`) — alert persiste mesmo
   sem o Regerar Manter, e mesmo com PROATIVO Sobrescrever depois. Comprova que
   o alert é gravado no momento do lançamento Expresso inicial (T0 com default MENSAL).

**Invariante novo (NÃO REVERTER):** o re-routing INFORMADO+DESLIGAMENTO → Manual
em `fase_verbas` deve ser preservado. Removê-lo regride INDENIZAÇÃO para o estado
"1 erro restante — manual edit required". Protegido em
`tests/test_invariantes_indenizacao.py::test_inv8_reroute_informado_desligamento_para_manual`.

### MP-2: HORAS EXTRAS 50% — quantidade=0 em modo INFORMADA

Já descrito acima na seção principal. Mantido como pendência ativa.

## Projeto Claude externo DESATIVADO (19/12/2026)

> **Decisão do usuário:** a liquidação é feita só pelo conector ou pela página
> do aplicativo; o Projeto Claude externo (claude.ai com o prompt colado nas
> Instructions) não é mais usado.
>
> **Removido:** `/api/prompt-externo`, `/admin/prompt-externo`, a cópia estática
> `docs/prompt-projeto-claude-externo.md` (parada desde 06/2026) e as menções
> nas telas. "Novo Cálculo" abre `/novo/ia`.
>
> **Mantido (NÃO remover):** `SYSTEM_PROMPT_V2_EXTERNAL` e `_FLUXO_2_ETAPAS` em
> `modules/extraction_v2.py` — apesar do nome, são o prompt da extração do app
> (`webapp_extracao.py`) e do guia do conector (`mcp_server.py`). Também a
> importação de JSON v2 pronto (`/novo` → `/processar/v2`), útil para reabrir
> uma prévia a partir de arquivo.
>
> Onde este arquivo cita "prompt externo" ou
> `docs/prompt-projeto-claude-externo.md` como camada de defesa, leia: o prompt
> em `modules/extraction_v2.py`.

---

## Regra obrigatória — Consultar manual antes de qualquer alteração

> **ANTES de corrigir, ajustar ou implementar qualquer funcionalidade relacionada ao PJE-Calc,
> SEMPRE consultar o manual oficial em `knowledge/pje_calc_official/manual_completo.md` e os
> excerpts em `knowledge/pje_calc_official/manual_excerpts.md`.**
>
> Isso inclui: preenchimento de campos, ordem de fases, fórmulas de cálculo, IDs de DOM,
> regras de salvamento, regeração de ocorrências, e qualquer aspecto operacional do PJE-Calc.
>
> Razão: muitos bugs foram causados por suposições incorretas que poderiam ter sido evitadas
> consultando a documentação oficial. O manual é a fonte da verdade.

## Invariantes do Prompt (NÃO REVERTER)

O prompt da IA externa (`SYSTEM_PROMPT_V2_EXTERNAL` em `modules/extraction_v2.py`)
contém **invariantes permanentes** marcados com `INVARIANTE PERMANENTE — NÃO REVERTER`.
Esses invariantes foram aprendidos em diagnóstico de bugs reais e cada um existe
para impedir a recorrência de um problema concreto:

| Invariante | Causa raiz que motivou |
|---|---|
| **Verba ÚNICA para 13º SALÁRIO / FÉRIAS+1/3 / AVISO / ADICIONAIS / DIF SALARIAL / HE / COMISSÃO/GORJETA** | IA gerava verba por ano → PJE-Calc duplicava INSS, conferência inviável |
| **`data_termino_calculo` = MAX(periodo_fim)** — não `data_demissao` | Aviso projetado, estabilidade pós-contrato e pensão vitalícia exigem cobertura |
| **Verbas DESLIGAMENTO: `periodo_inicio` = 1º dia do mês da demissão** | PJE-Calc gera ocorrência mensal — ocorrência fora do período declarado trava liquidação |
| **`valor_informado_brl` SEMPRE positivo** (mesmo em deduções) | PJE-Calc trata sinais internamente |
| **Verbas DEDUÇÃO (VALOR PAGO/DEVOLUÇÃO) usam `valor_pago.valor_brl`** | Se posto em `valor_devido`, soma em vez de abater |
| **Histórico salarial CALCULADO: schema = `{quantidade_pct, base_referencia}`** | IA confundia com schema de verba (`base_calculo.tipo`) |
| **Etapa 1 do resumo consolida verbas recorrentes** | IA listava períodos como itens separados no resumo, induzindo JSON errado |
| **`prescricao_quinquenal=true` SÓ se contrato ≥5 anos** | JSF rejeitava save da Fase 2 — cálculo nunca commitava no DB — cascata de falhas em todas as fases pós Fase 2 (proc. 0000296-85.2026 22/05/2026) |
| **Fidelidade ao dispositivo: toda verba precisa de alínea do DISPOSITIVO** (modalidade e padrões aprendidos nunca acrescentam verba; Etapa 1 cita a alínea de cada verba) | SALDO DE SALÁRIO lançado sem condenação por ser típico da dispensa e frequente nos padrões aprendidos (0001125-66, 07/12/2026) |

### Validação automática

`tests/test_prompt_invariants.py` valida que cada invariante está presente no prompt.
**Roda em CI e bloqueia merge** se algum invariante desaparecer. Antes de editar o
prompt, rode:

```bash
pytest tests/test_prompt_invariants.py -v
```

Se um teste falhar após sua edição, **não é o teste que está errado** — é a edição
que removeu uma proteção. Restaure o invariante ou justifique explicitamente a
remoção com o usuário.

## Commands

### Local development (Windows)
```bash
# Activate venv and run web server
venv\Scripts\activate
uvicorn webapp:app --reload --port 8000

# CLI mode (single sentence)
python main.py --sentenca path/to/sentenca.pdf

# Resume interrupted session
python main.py --sessao <UUID>
```

### Deploy (Oracle Cloud)
```bash
# Push to main triggers auto-deploy via GitHub Actions
git push origin main

# Manual deploy
./deploy/oracle-cloud/deploy.sh 147.15.26.201 ~/.ssh/oracle-pjecalc.pem

# SSH into VM
ssh -i ~/.ssh/oracle-pjecalc.pem opc@147.15.26.201

# Production URL (8000 e 9257 só respondem na própria VM; túnel: ssh -L 9257:localhost:9257)
https://147.15.26.201.sslip.io

# Diagnostic endpoints (produção)
GET /api/logs/java      # stdout+stderr do processo Java (Lancador + Tomcat)
GET /api/logs/tomcat    # catalina.out do Tomcat embarcado
GET /api/screenshot     # screenshot do display Xvfb :99
GET /api/ps             # processos em execução no container
GET /api/verificar_pjecalc  # testa se localhost:9257 responde
```

### Docker local
```bash
docker build -t pjecalc-agent .
docker run -p 8000:8000 \
  -e ANTHROPIC_API_KEY=... \
  -v pjecalc-dados:/opt/pjecalc/.dados \
  pjecalc-agent
```

## Architecture

### Caminhos de entrada (3 — TODOS preservados, NUNCA remover um em favor de outro)

| Caminho | Rota | Quem extrai | Status |
|---|---|---|---|
| **Extração IA in-app** | `/novo/ia` → `/processar/ia` | API Anthropic no próprio app (Sonnet 4.6, `SYSTEM_PROMPT_V2_EXTERNAL`) | padrão desde 12/06/2026 |
| **Importação de JSON v2** | `/novo` (colar/subir .json) → `/processar/v2` | JSON de prévia já pronto (o Projeto Claude externo foi desativado em 19/12/2026) | preservado |
| **Pipeline v1 legado** | `/processar` (PDF/DOCX direto) | `extraction.py` interno | legado |

### Extração IA in-app (`modules/webapp_extracao.py`, 12/06/2026)

Replica o fluxo do Projeto Claude externo dentro do app:

```
/novo/ia (colar sentença OU PDF/DOCX/TXT/MD + até 10 docs: PDF, fotos,
          MD/TXT, XLSX→markdown, textos colados com contexto)
    │ POST /processar/ia → worker thread → API Anthropic
    ▼
Etapa 1: resumo de validação em markdown (/resumo/ia/{id}, polling)
    │ usuário corrige (texto livre, iterativo) e/ou confirma
    ▼
Etapa 2: JSON v2 → normalize_v2_json → PreviaCalculoV2 → _save_previa
    ▼
/previa/v2/{id} — DAQUI EM DIANTE é 100% o pipeline v2 existente
```

**Invariantes (protegidos em `tests/test_webapp_extracao.py`):**
- **Fonte única do prompt**: importa `SYSTEM_PROMPT_V2_EXTERNAL` de
  `extraction_v2.py` — NUNCA copiar o texto do prompt para o módulo.
  Correções de prompt entram em vigor no deploy, sem recolar nada.
- **Prompt caching**: `cache_control ephemeral` no system E no último
  bloco da 1ª mensagem (prefixo inteiro: prompt + sentença + documentos).
  Correções/Etapa 2 leem o cache a 10% do preço de entrada (medido:
  39.6k tokens de cache_read por chamada no caso proc. 0000183-68.2025). NÃO remover.
- **IA-only**: falha da API → fase `erro` com mensagem; sem fallback regex.
- **Aditivo**: `/processar/v2`, a auto-detecção `.json` no `/processar` e
  a UI de colar JSON permanecem intocados.
- Etapa 2 tem retry único de reemissão estrita se o JSON vier inválido.
- Sessões de extração têm TTL de 7 dias (anexos até 150MB/sessão).
- Usage (input/output/cache) persistido por etapa em `estado["usage"]` e
  exposto em `GET /api/ia/{id}/estado` (custo visível na tela do resumo).
- Regra SD (inv27): seguro-desemprego SÓ com indenização substitutiva.
- **Correção com DOCUMENTOS (18/09/2026)**: `POST /api/ia/{id}/corrigir`
  aceita JSON (`{"correcoes"}`) OU multipart com `correcoes` +
  `doc_arquivo_N`/`doc_imagem_N`/`doc_texto_N`/`doc_contexto_N` (mesmo
  padrão do `/processar/ia`). Os anexos viram blocos de conteúdo do PRÓPRIO
  turno (`turno["arquivos"]`, lidos por `_montar_messages`) — a 1ª mensagem
  e seu cache NÃO mudam. `_texto_sentenca_para_normalizer` também lê anexos
  dos turnos (`_todos_arquivos`). Falha da API numa correção NÃO mata a
  sessão: volta a `resumo_pronto` com `aviso` e guarda `correcao_pendente`
  (texto volta ao campo; anexos são reenviados no próximo envio).
- **Erro em LINGUAGEM NATURAL (18/09/2026)**: falha da Etapa 2 por
  validação (Pydantic/normalizer/JSON inválido) → `_explicacao_deterministica`
  (nomeia a verba/seção pelo NOME, sem loc técnico) + `_explicar_erro_via_ia`
  (pergunta à IA, na mesma conversa, o que falta — turnos marcados `auto`,
  que não contam como "correção enviada"). Estado expõe `erro` (manchete),
  `erro_explicacao` (markdown) e `erro_tecnico` (bruto, colapsado na tela).
  Erros da API viram frase via `_descrever_excecao` (crédito, sobrecarga,
  rede, SDK). Testes: `test_traduzir_erro_validacao_nomeia_verba`,
  `test_erro_etapa2_explicado_pela_ia_na_mesma_conversa`,
  `test_corrigir_aceita_documentos_e_falha_nao_mata_sessao`.

### Pipeline de 6 fases
```
PDF/DOCX → ingestion.py → extraction.py → classification.py → prévia web → playwright_pjecalc.py → .PJC
```

1. **Ingestão** (`modules/ingestion.py`): PDF nativo via pdfplumber; OCR pytesseract como fallback; normalização de encoding e datas.
2. **Extração** (`modules/extraction.py`): Prompt estruturado ao Claude API (temperature=0). Parse tolerante a JSON inválido. Fallback regex para datas/valores. Retorna confidence scores 0–1 por campo.
3. **Classificação** (`modules/classification.py`): Tabela `VERBAS_PREDEFINIDAS` com 40+ verbas trabalhistas mapeadas para PJE-Calc (nome exato, incidências FGTS/INSS/IR, reflexas). Claude resolve verbas não reconhecidas.
4. **Prévia web** (`templates/previa.html` + `webapp.py`): Todos os campos editáveis via `salvarCampo()` com PATCH inline. Estado persiste em banco antes de qualquer automação.
5. **Automação** (`modules/playwright_pjecalc.py`): Playwright **Firefox** headless conecta ao Tomcat local (`:9257`). Firefox é o navegador nativo do PJE-Calc Cidadão (RichFaces/JSF). Navega pelo menu **"Novo"** (não "Cálculo Externo") para primeira liquidação de sentença. Fases: dados processo → histórico salarial → verbas → FGTS → INSS → honorários → liquidar.
6. **Export** (`modules/pjc_generator.py`): Gerador nativo de `.PJC` = ZIP com XML ISO-8859-1. Timestamps em ms BRT (UTC-3). IDs determinísticos via hash da sessão.

### Banco de dados (`database.py`)
SQLite local / PostgreSQL em produção (detectado por `DATABASE_URL`). Entidades principais:
- `Processo` (1) → `Calculo` (N): processo trabalhista agrupa múltiplos cálculos.
- `Calculo`: estado (`em_andamento` → `previa_gerada` → `confirmado` → `pjc_exportado`), `sessao_id` UUID para retomada, dados do contrato e verbas como JSON.
- `InteracaoHITL`: log auditável de intervenções humanas.

### Web app (`webapp.py`)
FastAPI com Jinja2. Fluxo principal:
- `POST /processar` → background task (extração + classificação) → redireciona para `/previa/{sessao_id}`
- `POST /previa/{sessao_id}/confirmar` → persiste no banco, redireciona para `/instrucoes/{sessao_id}`
- `GET /api/executar/{sessao_id}` → **SSE stream** que executa `playwright_pjecalc.py` e transmite logs linha a linha
- `GET /api/verificar_pjecalc` → verifica disponibilidade do Tomcat local (polling antes de iniciar automação)

O gerador SSE em `executar_automacao_sse()` faz polling de Tomcat (até 600s) antes de iniciar o Playwright — necessário porque o Tomcat demora 2–5 min para subir.

### Infraestrutura Docker / Oracle Cloud
- **VM**: Oracle Cloud Free Tier ARM64, 5.5GB RAM, Oracle Linux 9
- **IP**: `147.15.26.201` — Caddy nas 80/443; app (8000) e PJE-Calc (9257) só na própria VM
- **Base**: `eclipse-temurin:8-jre-jammy` (Java 8 obrigatório para PJE-Calc).
- **Sequência de inicialização** (`docker-entrypoint.sh`): PJE-Calc em background → uvicorn **imediatamente** → Tomcat inicializa em background (~3–5 min).
- **PJE-Calc headless** (`iniciarPjeCalc.sh`): Xvfb `:99` + `xdotool` para auto-dismiss de dialogs Swing do Lancador. Java redireciona para `/opt/pjecalc/java.log`.
- **pjecalc-dist/**: distribuição do PJE-Calc Cidadão sem JRE e sem navegador. Contém `bin/pjecalc.jar` + `tomcat/webapps/pjecalc/`. Commitado no repositório (91MB).
- **Deploy**: GitHub Actions (push to main) ou manual via `deploy/oracle-cloud/deploy.sh`.
- **Secrets GitHub Actions**: `ORACLE_SSH_KEY`, `ORACLE_HOST`, `ORACLE_USER`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `POSTGRES_PASSWORD`.
- **Volumes persistentes**: `/opt/pjecalc-data/calculations`, `/opt/pjecalc-data/pjecalc-dados`, `/opt/pjecalc-data/postgres`.

## Regra de negócio obrigatória — IA-only

> **A prévia do cálculo NÃO pode ser gerada sem extração via IA.**
>
> Extração somente via regex produz dados incompletos e não confiáveis para fins de liquidação
> trabalhista. Quando a IA (Claude API) estiver indisponível (sem créditos, timeout, erro 400/500),
> o processamento deve ser BLOQUEADO imediatamente com status `erro_ia`.
>
> - `extraction.py`: `_erro_ia=True` retornado quando `_extrair_via_llm` ou `_extrair_via_llm_pdf` falham
> - `webapp.py`: ao receber `_erro_ia`, cria calculo com `status="erro_ia"` e encerra sem gerar prévia
> - `novo_calculo.html`: exibe mensagem clara ao usuário com link para adicionar créditos
>
> **Nunca remover este comportamento.** A confiabilidade da liquidação depende da extração por IA.

## Convenções críticas

- **Datas no PJE-Calc**: sempre `DD/MM/AAAA` (barras). Nunca ISO.
- **Valores monetários**: vírgula decimal padrão BR (`1.234,56`). Usar `_fmt_br()` em `playwright_pjecalc.py`.
- **Menu de navegação**: sempre usar **"Novo"** para primeira liquidação. "Cálculo Externo" serve apenas para atualizar cálculos já existentes.
- **CLOUD_MODE**: auto-detectado pela presença do módulo `playwright`. Forçar via env `CLOUD_MODE=true|false`. Controla exibição do painel de automação em `instrucoes.html`.
- **`requirements-cloud.txt`** vs **`requirements.txt`**: Docker usa `requirements-cloud.txt` (sem pyautogui/pywinauto/OCR). Local Windows usa `requirements.txt`.

## Nova estrutura de diretórios (refatoração 2026)

```
infrastructure/   # Infraestrutura base (config Pydantic v2, DB ORM, logging structlog, launcher psutil)
core/             # Núcleo do agente (LLMOrchestrator, BrowserManager, StateManager)
knowledge/        # Knowledge base oficial PJE-Calc (manual, tutorial, catálogo de verbas)
learning/         # Learning Engine — auto-aprimoramento via correções do usuário
```

`config.py` e `database.py` na raiz são shims de backward compatibility (1 linha cada) que reexportam de `infrastructure/`. Todos os imports existentes continuam funcionando sem mudança.

## LLM Routing (Claude vs Gemini)

| TaskType | Modelo primário | Motivo |
|----------|----------------|--------|
| `LEGAL_EXTRACTION` | Claude Sonnet 4.6 | Raciocínio jurídico, contexto longo |
| `LEGAL_EXTRACTION_PDF` | Claude Sonnet 4.6 | Visão multimodal + parsing |
| `VERBA_CLASSIFICATION` | Claude Sonnet 4.6 | Domínio trabalhista |
| `LEARNING_ANALYSIS` | Claude Sonnet 4.6 | Raciocínio complexo sobre padrões |
| `SCREENSHOT_ANALYSIS` | Gemini 2.5 Flash | Visão nativa, rápido |
| `CRASH_RECOVERY` | Gemini 2.5 Flash | Decisão rápida a partir de screenshot |
| `QUICK_VALIDATION` | Gemini 2.5 Flash | Baixa latência |

Implementado em `core/llm_orchestrator.py`. O orquestrador também injeta automaticamente o conteúdo de `knowledge/pje_calc_official/` e as `RegrasAprendidas` ativas nos system prompts.

## Learning Engine

O Learning Engine opera em **dois planos de aprendizado complementares**:

### Plano 1 — Correções na Prévia (reativo, campo a campo)

A cada edição bem-sucedida na tela de Prévia:
1. `learning/correction_tracker.py` → `CorrectionTracker.record_field_correction()` salva a correção no DB (`CorrecaoUsuario`)
2. Ao atingir `LEARNING_FEEDBACK_THRESHOLD` (padrão: 10) correções não incorporadas → dispara `LearningEngine.run_learning_session()` como background task
3. O `LearningEngine` envia os pares (extração_original, correção) ao Claude → gera `RegrasAprendidas`
4. As regras são injetadas nos prompts futuros via `learning/rule_injector.py`

Esse plano captura **erros de extração**: o usuário corrigiu um campo porque a IA leu errado
a sentença (ex.: data de admissão errada, nome de verba trocado).

### Plano 2 — Estratégia de Preenchimento a partir de Cálculos Finalizados (generativo)

> **Este é o plano mais valioso a longo prazo.** Enquanto o Plano 1 corrige erros de leitura,
> o Plano 2 aprende **como configurar corretamente os parâmetros do PJE-Calc para cada
> verba em cada situação jurídica** — a estratégia de preenchimento — a partir de cálculos
> revisados, confirmados e exportados com sucesso pelo usuário.

**Gatilho:** quando um cálculo atinge `status = 'pjc_exportado'` → disparar
`EstrategiaEngine.extrair_estrategia(calculo)` como background task.

#### Granularidade: por verba + gatilho contextual (CRÍTICO)

> **A estratégia é sempre aprendida por verba individual, nunca por "tipo de processo".**
>
> Razão: um cálculo pode ter DIFERENÇA SALARIAL + ADICIONAL NOTURNO + DIÁRIAS. Num processo
> futuro, aparecem apenas DIFERENÇA SALARIAL + DIÁRIAS. O sistema deve aplicar as estratégias
> aprendidas para cada verba de forma independente — sem exigir que o contexto global do
> processo seja idêntico.

A unidade de aprendizado é o par `(nome_verba, gatilho_contexto)`:

| nome_verba | gatilho_contexto | parametros_aprendidos |
|---|---|---|
| DIFERENÇA SALARIAL | `{motivo: "equiparação_salarial"}` | gerarPrincipal=DIFERENCA, valor_pago=CALCULADO/historico_autor, base=historico_paradigma |
| DIFERENÇA SALARIAL | `{motivo: "desvio_de_funcao"}` | gerarPrincipal=DIFERENCA, valor_pago=INFORMADO, base=maior_remuneracao |
| DIÁRIAS - INTEGRAÇÃO AO SALÁRIO | `{}` (invariante — sempre igual) | comporPrincipal=NAO, proporcionalizar=NAO |
| ADICIONAL DE INSALUBRIDADE | `{grau: "medio"}` | base=SALARIO_MINIMO, mult=0.20 |
| ADICIONAL DE INSALUBRIDADE | `{grau: "maximo"}` | base=SALARIO_MINIMO, mult=0.40 |

**`gatilho_contexto`** é um dict com os sinais mínimos extraídos da sentença que são
específicos àquela verba — não ao processo como um todo. Verbas invariantes (DIÁRIAS) têm
`gatilho_contexto = {}`. Verbas dependentes de grau/motivo têm o sinal correspondente.

#### Identificação robusta do gatilho em novos processos

O problema central é: dado um novo processo, como saber que a DIFERENÇA SALARIAL desse caso
corresponde ao cenário `equiparação_salarial` e não a `desvio_de_funcao`?

**Abordagem híbrida (do mais rápido ao mais robusto):**

1. **Match direto por palavras-chave extraídas** (primeiro filtro, O(1)):
   O `extraction.py` já extrai o `motivo` de cada verba deferida. Se o JSON contiver
   `{verba: "DIFERENÇA SALARIAL", motivo: "equiparação salarial"}` → match exato com
   `{motivo: "equiparação_salarial"}`. Resolve a maioria dos casos.

2. **Julgamento LLM por similaridade semântica** (fallback para ambíguos):
   Quando o match direto não é conclusivo, o `rule_injector.py` envia ao Claude:
   - O trecho da sentença relativo àquela verba
   - As estratégias candidatas disponíveis para `nome_verba`
   - Pergunta: "Qual dessas estratégias se aplica a este caso? Ou nenhuma?"
   O LLM responde com o ID da estratégia ou `null` (aplicar defaults).

3. **Sem match → defaults neutros** (fallback final):
   Se nenhuma estratégia for identificada com confiança suficiente, o sistema usa os
   parâmetros padrão — nunca força uma estratégia errada.

#### Ciclo de vida da confiança

```
EstrategiaAprendida nasce com confiança = 0.5  (1ª ocorrência)
    │
    ├─ Aplicada em novo caso → usuário não alterou os params na prévia
    │       → confiança += 0.1  (estratégia validada)
    │
    ├─ Aplicada em novo caso → usuário alterou os params na prévia
    │       → confiança -= 0.2  (estratégia inadequada para esse caso)
    │       → registrar a correção como CorrecaoUsuario (Plano 1 também aprende)
    │
    └─ confiança < 0.2 → estratégia arquivada (não injetada mais em prompts)
```

#### Pipeline do Plano 2

```
Cálculo exportado (pjc_exportado)
    │
    ▼
EstrategiaEngine.extrair_estrategia(calculo)
    │  Para cada verba no cálculo:
    │  • Extrai (nome_verba, params_usados, contexto_verba_na_sentença)
    │  • Verifica se já existe EstrategiaAprendida para esse par (nome, gatilho)
    │    → SIM: incrementa n_calculos_origem, ajusta confiança
    │    → NÃO: Claude analisa se os params são generalizáveis → cria nova entrada
    │
    ▼
EstrategiaAprendida (DB) — por verba
    │  • nome_verba: str          # ex.: "DIFERENÇA SALARIAL"
    │  • gatilho_contexto: dict   # ex.: {"motivo": "equiparação_salarial"}
    │  • parametros: dict         # params confirmados (base, divisor, mult, etc.)
    │  • confianca: float         # 0–1
    │  • n_calculos_origem: int
    │  • calculos_origem: list[str]   # sessao_ids
    │
    ▼
rule_injector.py (em extraction.py / classification.py)
    │  Para cada verba identificada na sentença:
    │  • Busca EstrategiasAprendidas com nome_verba == verba.nome
    │  • Tenta match de gatilho_contexto (direto ou LLM)
    │  • Injeta parametros como defaults no JSON de saída
    │  • IA pode sobrescrever se o caso apresentar sinais distintos
```

**Diferença fundamental entre os dois planos:**

| | Plano 1 — Correções | Plano 2 — Estratégia |
|---|---|---|
| **Gatilho** | Edição na Prévia | Exportação do PJC |
| **Sinal** | Erro corrigido | Acerto confirmado |
| **Aprende** | O que a IA leu errado | Como configurar certo |
| **Escopo** | Campo individual | Combinação de parâmetros por verba/cenário |
| **DB** | `CorrecaoUsuario` | `EstrategiaAprendida` |
| **Natureza** | Reativo | Generativo |

Dashboard em `/admin/aprendizado`. Trigger manual via `POST /api/aprendizado/executar`.

### Plano 3 — PJC Definitivo (diff gerado ↔ corrigido manualmente) — 04/07/2026

> **O sinal mais valioso dos três planos**: o PJC DEFINITIVO que o calculista
> corrigiu manualmente no PJE-Calc e incorporou ao processo é o *ground truth*
> do título executivo.

**Fluxo (upload OPCIONAL)**: botão "📥 PJC definitivo" na home (só em
`pjc_exportado`) → `POST /api/pjc-definitivo/{sessao_id}` → diff estruturado
contra o PJC gerado (`calculo.arquivo_pjc`) → relatório persistido em
`data/calculations/aprendizado_pjc/` → análise LLM em background → regras.

**Módulos**: `learning/pjc_diff.py` (FATIA 1 — parser+differ) e
`learning/pjc_aprendizado.py` (FATIAS 2+3 — LLM, ciclo de confiança, injeção).

**Invariantes (NÃO REVERTER)**:
1. **Diff por PARÂMETROS, nunca valores recomputados** — `<ocorrencias>` e
   derivados (`baseHonorario`, `valorBaseCustasCalculadas`, `Honorario.valor`)
   são EXCLUÍDOS; 1 parâmetro alterado recalcula centenas de valores e o
   aprendizado precisa da CAUSA RAIZ (divisor 220→180, não 300 valores).
2. **CNJ do PJC vive no NOME** (arquivo + entry interna do ZIP,
   `PROCESSO_<CNJ>_CALCULO_...`) — PJCs reais do Cidadão 2.15.1 NÃO têm
   `<numeroDoProcesso>` no XML. Validação anti contaminação checa 3 fontes.
3. **Unidade de aprendizado = (verba, campo, contexto)** — nunca "tipo de
   processo". Regras em `RegrasAprendidas` com `tipo_regra='pjc_definitivo'`;
   dedup por (verba,campo,para) → reincidência reconfirma (+0.1).
4. **Confiança**: generalizável nasce 0.6 (injetável); caso-específico 0.4
   (só injeta se reincidir). Ciclo: correção NÃO repetida em novo PJC
   definitivo → acerto (+0.05); piso 0.2 arquiva (arquivar > bonificar).
5. **Injeção no MESMO canal do Plano 2** (`_bloco_aprendizado` na Etapa 2 da
   extração) — guardrails: sentença do caso e invariantes SEMPRE prevalecem.
6. **Best-effort em toda a cadeia** — falha de aprendizado NUNCA quebra
   upload/automação.
7. **FATIA 4 — CONFLITO com aprendizado consolidado (diálogo HITL, excepcional)**:
   se a nova correção atinge a MESMA (verba, campo) de regra CONSOLIDADA
   (ativa, confiança ≥ 0.6) com valor DIVERGENTE, NÃO cria regra concorrente —
   abre pendência de explicação (`learning/pjc_conflito.py`, JSONs em
   `aprendizado_pjc/conflitos/`). Card "🤝 Aprendizado" na home; o Claude
   avalia cada explicação e refina as CONDIÇÕES das duas regras (a antiga
   ganha o gatilho que a delimita; a nova nasce 0.7 — explicação humana
   direta) OU faz UMA nova pergunta — loop até compreensão plena. Reincidência
   do MESMO valor não é conflito (é reconfirmação); regra não consolidada não
   dispara o fluxo (excepcional). Endpoints: GET /api/aprendizado/conflitos,
   POST /api/aprendizado/conflitos/{id}/responder.

Validado E2E em produção (proc. 0000905-05: upload → "idêntico" → análise
background anexada ao relatório). Testes: `tests/test_pjc_diff.py` +
`tests/test_pjc_aprendizado.py`. XStream do PJC: verbas são
`<Calculada>/<Informada>`, reflexos `<Reflexo>` (nome completo em `<nome>`),
históricos `<HistoricoSalarial>`; 1ª ocorrência serializada inline, demais
como `<internalRef>` — o parser substitui definições aninhadas por `ref:<nome>`.

## Regra obrigatória — Plano 3: entidade ADICIONADA vai com PARÂMETROS, e falha do LLM NUNCA é silenciosa (#80-DP)

> **0001156-86 (15/09/2026):** o calculista desdobrou HORAS EXTRAS 50% e
> INTERVALO INTERJORNADAS em uma 2ª verba `- REMUNERAÇÃO VARIÁVEL` (base
> COMISSOES, divisor IMPORTADA_DO_CARTAO=Hs Trabalhadas, multiplicador 0,5 —
> Súmula 340) + 10 reflexos; o diff detectou 68 campos e 12 entidades, e o
> aprendizado saiu `regras_novas=0, resumo=""`. Duas causas, ambas corrigidas:
>
> 1. **`resumo_legivel` emitia a entidade adicionada só pelo NOME** — a IA não
>    tinha de onde derivar "base mista → duas verbas". Agora cada verba/reflexo/
>    histórico adicionado sai com os parâmetros relevantes (mesmo conjunto que
>    o differ compara em `alteradas`; nulos/boilerplate omitidos) e, quando há
>    entidade do gerado com nome-prefixo em comum, como **DESDOBRAMENTO de
>    '<origem>'** com as diferenças lado a lado (`diferencas_vs_origem`) e a
>    marca "MANTIDA/REMOVIDA no definitivo" (split × rename). Persistido em
>    `adicionadas_detalhe`/`removidas_detalhe` (as listas `adicionadas`/
>    `removidas` continuam iguais).
> 2. **A resposta do LLM veio TRUNCADA pelo `max_tokens=4096` do orquestrador**
>    → `_parse_response` devolveu str → `analisar_diff` tratou como "sem
>    regras" e gravou `analisado_em` sem motivo algum. Agora: `max_tokens=16000`
>    (`MAX_TOKENS_ANALISE`, via novo parâmetro de `LLMOrchestrator.complete`),
>    UMA reemissão estrita, e o motivo persistido no relatório
>    (`aprendizado.erro` + `aprendizado.resposta_bruta` truncada) — inclusive
>    quando a chamada levanta (antes o relatório ficava sem `aprendizado`).
>    `_call_claude` loga `stop_reason=max_tokens`.
>
> **Vínculos por `internalRef` agora resolvem para o nome** (`_mapa_refs`):
> `<HistoricoSalarial><internalRef>229292</internalRef>` → `ref:COMISSOES`;
> item de vínculo keyed pelo vinculado (`HistoricoSalarialDaVerba[COMISSOES]`,
> `CartaoDePontoDaVerba[HS TRABALHADAS]`, `ItemBaseVerba[<verba>]`). Sem isso
> o histórico-base e a coluna do cartão da verba nova eram DESCARTADOS do diff.
> Backrefs da entidade a si mesma saem dos params (entre verba e desdobramento
> sempre "diferem"); `(vazio) ≡ "null"` no diff; `versaoDoSistema` e faixas de
> IRPF dos honorários são ruído. Efeito no caso: 72 → 45 campos, sinal intacto.
>
> **Logs do app NÃO chegavam ao `docker logs`**: só o `_BufferHandler` no root
> desliga o `lastResort` do Python, e o uvicorn configura apenas os loggers
> dele. `webapp.py` instala `StreamHandler(stdout)` no root (`LOG_LEVEL`,
> default INFO; httpx/httpcore/urllib3 em WARNING). Sem isso, TODA falha
> best-effort (Plano 3, extração, automação) era invisível fora do buffer de
> 300 linhas — foi assim que o #80-BC nasceu "morto" sem rastro.
>
> Reanálise: `POST /api/pjc-definitivo/{sessao}/reanalisar` (re-diffa via
> `reprocessar_relatorio` preservando metadados e dispara a FATIA 2 com
> `reexecucao=True` — o ciclo de confiança NÃO roda de novo: não é idempotente).
> Rodada no 0001156-86: **12 regras novas + 1 reconfirmada** (fixa×variável
> Súmula 340, aviso indenizado sem INSS/IRPF, reflexos do interjornada
> inativos, históricos sem INSS em vínculo informal, FGTS DEPOSITAR+multa).
>
> ⚠️ Limitação conhecida: o LLM às vezes agrupa vários campos numa regra
> (`campo="incidenciaFGTS / incidenciaINSS"`); essas chaves nunca casam com um
> diff real, então o ciclo de confiança as trata sempre como "acerto".
>
> Testes: `tests/test_pjc_diff.py::test_dp_*` (5) e
> `tests/test_pjc_aprendizado.py::test_dp_*` (6).

## Regra obrigatória — Aprendizado: seleção por relevância, todas as etapas, contradições decididas pelo usuário (auditoria 06/12/2026) — NÃO REVERTER

> **Auditoria em produção (06/12/2026):** 302 regras ativas, mas o bloco usava
> top-25 por confiança com 245 empatadas no teto — nenhuma regra criada desde
> 09/2026 era injetada; a confiança subia +0,05 a cada PJC definitivo, com ou
> sem relação com o caso; ~metade do diff era ruído; correções por PJC
> definitivo não caíram (mediana 10 → 14 → 16).
>
> **Regras do usuário:** "o aprendizado deve valer para todas as etapas" e
> "devem ser detectadas as contradições, com alerta ao usuário para seleção: se
> altera, se mantém, ou se existe uma particularidade que torne o caso
> específico".
>
> 1. **Seleção pela verba do caso** (`relevancia_regra`): só entram regras cuja
>    verba está na sentença/resumo, ou gerais; ordem = relevância → nº de
>    cálculos → confiança. Sem regra relevante o bloco é no-op.
> 2. **Todas as etapas**: `_montar_messages` anexa o bloco no resumo, nas
>    correções e no JSON (sempre APÓS o breakpoint de cache). `aplicacoes` só
>    conta na Etapa 2 (`registrar_aplicacao`).
> 3. **Aprende da revisão** (`learning/revisao_aprendizado.py`): na confirmação
>    da prévia, as correções escritas ao resumo + o diff
>    `previa_v2/originais/<sessao>.json` → prévia confirmada viram regras no
>    mesmo estoque (`origem='revisao_previa'`). A automação é alcançada pela
>    prévia — o bot só aplica.
> 4. **Ciclo de confiança** só bonifica regra que foi injetada E cuja verba
>    estava no cálculo.
> 5. **Ruído fora do diff**: comentário apagado e `tipoCalculo`.
> 6. **Contradições** (`learning/pjc_conflito.py`): correção × regra, regra ×
>    regra (`auditar_estoque`, determinístico) e regra × sistema
>    (`auditar_contra_sistema`, LLM contra `SYSTEM_PROMPT_V2`; roda também para
>    cada regra recém-criada). Uma pendência por par, nunca reaberta. Card na
>    home com três saídas: `/decidir` `manter` | `alterar`, ou `/responder`
>    (particularidade → as condições são delimitadas; não nasce 3ª regra).
>    "Alterar" contra o sistema marca `prevalece_sobre_sistema` (vai no bloco)
>    e `revisao_sistema_pendente` — se a regra do sistema também estiver no
>    normalizer, ainda exige mudança de código.
>
> Saneamento do estoque antigo: `scripts/sanear_regras_aprendidas.py`
> (simula por padrão; `--aplicar` grava). Testes: `tests/test_pjc_aprendizado.py::test_aud_*`
> e `tests/test_pjc_diff.py::test_aud_*`.

## Aprendizado pelo conector (10/12/2026)

> **Pedido do usuário:** o uso do conector com assistentes de IA deve contribuir
> para o aprendizado, da leitura da sentença aos arquivos do cálculo.
>
> `learning/conector_aprendizado.py` guarda REGISTROS por sessão
> (`previa_v2/observacoes/<sessao>.json`, etapas `extracao | previa | automacao |
> arquivos`) e os entrega às duas análises que já geram regras — não cria regra
> por conta própria (estoque, dedup e contradições seguem nos módulos de sempre):
> - `aprender_da_revisao` recebe os registros de extração/prévia (o MOTIVO das
>   correções; no modo A, as correções ao resumo feitas na conversa);
> - `analisar_diff` (PJC definitivo) recebe todos + `sinais_automacao` (linhas 🛑
>   da ÚLTIMA execução e o relatório de fidelidade), com a instrução de que
>   correção que só repara falha da automação não vira regra de extração.
>
> Ferramentas: `motivo` em cada item de `pjecalc_alterar_previa`;
> `pjecalc_registrar_aprendizado` (exige `usuario_confirmou`);
> `pjecalc_enviar_calculo_corrigido` (o usuário devolve o .PJC, o PDF, ou os
> dois, pelo link de `pjecalc_enviar_arquivo`, com a explicação dele; com .PJC o
> núcleo é o do site, `webapp.registrar_pjc_definitivo`; só com PDF,
> `analisar_relatorio` compara os relatórios — valores — e só gera regra com a
> causa dita na explicação, que é obrigatória; origem `relatorio_corrigido`); `pjecalc_aprendizado` (situação do cálculo
> + contradições, estas só para o administrador); `pjecalc_decidir_contradicao`
> (manter | alterar | particularidade, exige `usuario_pediu`).
>
> **Evidências nas contradições (regra do usuário, 11/12/2026):** *"o mais
> complexo do aprendizado é perceber se a mudança é ligada àquele caso por suas
> particularidades ou uma alteração genérica"* — por isso os cálculos novos
> ajudam a decidir. Cada correção nova que toca a mesma (verba, campo) de uma
> pendência é anexada a ela (`pjc_conflito.anexar_evidencia`, chamada em
> `_persistir_regras`): lado `atual | novo | outro`, condição e contexto do
> caso; PJC definitivo em que o ponto NÃO foi corrigido entra como
> `sem_correcao`. Havendo pendência do mesmo ponto, o caso vira evidência em
> vez de abrir pendência duplicada. A decisão segue do usuário: a evidência
> aparece no card da home, em `pjecalc_aprendizado` (as que o cálculo toca vêm
> primeiro) e no prompt do diálogo que delimita as condições. Nunca resolve
> sozinha.
>
> **Cálculo usado sem correção = acerto (19/12/2026).** Regras do usuário:
> (1) basta UMA pergunta — "quer que este cálculo entre no aprendizado?";
> (2) observar se o texto da sentença mudou depois do cálculo (dito pelo
> usuário ou constatado na conversa); (3) atenção às particularidades do caso:
> nem tudo que se aprende vale para todos — muitas vezes vale em condições
> específicas.
>
> `pjecalc_confirmar_sem_correcao` (`usuario_autorizou`, `particularidades`,
> `sentenca_alterada` + `sentenca_texto`/`envio`) registra o próprio .PJC
> gerado como definitivo pelo núcleo do site (`registrar_pjc_definitivo`) →
> diff idêntico → `analisar_diff` na hora. O relatório ganha `sem_correcao:
> {confirmado_em, origem, particularidades, sentenca_alterada}`. Nesse fluxo o
> ciclo de confiança recebe um `filtro`: `regras_aplicaveis_ao_caso` pergunta à
> IA, regra a regra, se a CONDIÇÃO dela está presente no caso (prévia,
> particularidades, sentença definitiva, registros da conversa); regra fora
> das condições não é bonificada e é listada na resposta. Falha da IA → vale o
> critério da verba presente, com aviso. As particularidades entram também no
> contexto das evidências `sem_correcao` das contradições. Sentença marcada
> como alterada sem o texto novo é recusada. Repetir não conta duas vezes;
> recusa se já houver cálculo corrigido (.PJC ou PDF) da sessão.
>
> **O filtro por condições vale para TODO PJC definitivo** (site e conector,
> a pedido do usuário no mesmo dia): em `analisar_diff` o ciclo de confiança
> sempre recebe o `filtro`; no diff não idêntico o prompt leva também o que o
> calculista corrigiu nos outros pontos. Custa uma chamada à IA por PJC
> definitivo, só quando há regra candidata. O relatório guarda
> `aprendizado.condicoes` (id, aplicavel, motivo) e `aviso` se a IA falhou.
> Testes: `test_pjc_definitivo_so_bonifica_regra_cuja_condicao_o_caso_tem`.
>
> **Particularidades no site:** o modal "PJC definitivo" tem o campo opcional
> "Particularidades deste caso" (`particularidades`, até 4.000 caracteres).
> `registrar_pjc_definitivo` grava `rel["particularidades"]` e um registro
> (etapa `arquivos`) — assim o texto chega à análise das correções e à
> conferência das condições. O conector passa pelo mesmo parâmetro. A reanálise
> preserva `particularidades` e `sem_correcao` (`_CHAVES_PRESERVADAS`). Teste:
> `tests/test_pjc_definitivo_sentenca.py::test_particularidades_do_caso_vao_ao_relatorio_e_aos_registros`.
>
> **Quem identifica as particularidades é a IA (regra do usuário, 19/12/2026);
> o campo do usuário é complemento.** Para isso a sentença submetida ao cálculo
> (`texto_sentenca_da_sessao`, `previa_v2/sentencas/<sessao>.txt`) entra nas
> duas análises — a das correções e a das condições — por
> `_sentenca_original_txt` (até 60 mil caracteres), ao lado da definitiva
> quando o texto mudou. Antes a IA só via o resumo da prévia (datas, motivo da
> rescisão, nomes das verbas). Prévia vinda de JSON colado não tem texto
> guardado e segue só com o resumo. Teste:
> `test_sentenca_original_chega_as_duas_analises`.
>
> **A IA vê COMO cada verba foi lançada.** Teste real no 0001713-73
> (19/12/2026): com só o resumo da prévia, a IA afirmou "saldo lançado como
> valor informado" (estava CALCULADO) e excluiu quatro regras aplicáveis.
> `_contexto_da_previa(detalhado=True)` — usado nas duas análises do PJC
> definitivo — traz, por verba, valor, período, ocorrência, base, divisor,
> multiplicador, quantidade, valor pago, incidências e reflexos
> (`_parametros_da_verba`), mais históricos, FGTS, honorários e correção. O
> contexto das evidências e da revisão da prévia segue o resumo curto. Teste:
> `test_contexto_detalhado_mostra_como_cada_verba_foi_lancada`.
>
> **Acerto = condição presente E cálculo que seguiu a regra (19/12/2026).**
> Simulação no 0001713-73: a regra 56 (saldo calculado com divisor 30) tinha a
> condição presente, mas o cálculo aceito usou outro modelo (proporcionalidade,
> divisor 1) — o critério antigo lhe daria acerto. `regras_aplicaveis_ao_caso`
> pede à IA, por regra, `condicao_presente` e `calculo_seguiu` (a AÇÃO da regra
> × como a verba foi lançada na prévia); só bonifica com as duas. Regra não
> seguida não ganha nem perde. Resposta no formato antigo (`aplicavel`) ainda é
> aceita. ⚠️ A conferência oscila: 17 de 120 vereditos mudaram entre duas
> rodadas do mesmo caso. Teste:
> `test_acerto_exige_condicao_presente_e_calculo_que_seguiu_a_regra`.
>
> **Cálculo aceito que fez diferente da regra abre alerta (19/12/2026).**
> Pergunta do usuário: como o aprendizado evolui quando ele passa a preferir
> uma forma posterior de calcular? Sem correção no PJE-Calc a regra antiga só
> deixava de ganhar confiança e seguia orientando as extrações. Agora a
> conferência devolve também `verificado` (a IA LEU o parâmetro na prévia) e
> `pjc_conflito.abrir_aceito_diferente` abre pendência `tipo="aceito"`, par
> `aceito:<id>`, para regra consolidada com condição presente, não seguida e
> verificada: até 8 por cálculo (as de maior confiança), uma por regra, nunca
> reaberta depois de decidida; caso novo sobre pendência aberta vira evidência
> (`aceito_diferente`). Decisão do usuário: alterar = a regra é desativada
> (não nasce regra nova — a forma nova é a que o app já faz); manter = fica;
> particularidade = a condição da regra é delimitada. Card da home e
> `pjecalc_aprendizado`/`pjecalc_confirmar_sem_correcao` mostram. Testes:
> `tests/test_pjc_conflito.py::test_calculo_aceito_*`.
>
> **A execução grava a prévia que aplica** (`executar_v2_como_generator`): o
> que o normalizer muda na execução (regra nova do sistema) é salvo na prévia,
> com aviso no registro — antes valia só em memória e a tela e o aprendizado
> liam a versão antiga (0001713-73: "ÚLTIMA REMUNERAÇÃO" e 1,33 na prévia,
> "SALÁRIO BASE" e 1,33333333 no .PJC).
>
> Limpeza do teste com cálculo fictício (0000123-45): bônus das 44 regras
> desfeito e 25 evidências retiradas das contradições (cópia em
> `aprendizado_pjc/conflitos_backup_evid_ficticio`). Caso inventado não deve
> ser registrado como usado sem correção.
>
> A linha "LIMITAÇÃO À INICIAL" não é sinal de falha. Testes:
> `tests/test_conector_aprendizado.py`.

## Classificação das regras aprendidas e escolha das que vão à IA (19/12/2026) — NÃO REVERTER

> **Medido em produção:** 494 regras ativas presas a 246 nomes de verba. O
> casamento pelo nome contra o texto inteiro considerava 188–389 delas
> "relevantes" por cálculo e só 25 entravam, por evidência e confiança: até 5
> repetiam o mesmo ponto, até 11 eram de família ausente do caso, cobriam 7 das
> 15 famílias presentes e 293 regras nunca tinham sido levadas à IA.
>
> `learning/classificacao.py`. Cada regra ganha uma **classe** em
> `exemplos_json[0]["classe"]` (sem mudança de schema): `nivel` (geral |
> familia | verba), `familia` (18, em `FAMILIAS`), `verba_canonica`,
> `periodicidade` REAL da parcela (não o campo do PJE-Calc — semanal,
> trimestral, semestral, mês específico…), `atributos`, `assunto`. Regra nova
> nasce classificada (`classificar_pendentes`, em `_auditar_novas`; na dúvida
> entre família e verba, verba). Regra sem classe segue pelo nome.
>
> **Regras do usuário (19/12/2026):**
> - *"não basta a menção à verba, tem que entender se ela é principal ou
>   reflexa"* — `mencoes_do_texto`: o que vem depois de "reflexos em…/
>   repercussão em…/integração em…" e "<verba> sobre <outra>" é DESTINO de
>   reflexo e não torna a família presente; cláusula de improcedência não conta.
> - *"o dispositivo diz QUAIS verbas compõem a condenação e seus reflexos; a
>   fundamentação diz os PARÂMETROS de apuração"* — as famílias do caso vêm do
>   trecho decisório (`trecho_decisorio`); dentro da família, `afinidade` põe
>   primeiro a regra cuja condição o caso menciona. O prompt da extração traz a
>   mesma divisão de papéis.
> - o dispositivo é achado pelo título "DISPOSITIVO" ou, sem ele, pela ÚLTIMA
>   fórmula de fecho ("isto posto", "ante o exposto", "decide a … Vara") — nas
>   12 sentenças guardadas: 8 pelo título, 4 pela fórmula, 0 não achado.
>
> `selecionar` (em `montar_bloco_pjc_definitivo`): sai a regra de família
> ausente; regras do mesmo ponto (família + assunto) contam uma vez; as vagas
> são distribuídas em rodízio entre as famílias. Efeito medido: famílias
> presentes por caso 15 → 12; regras distintas usadas nos 12 casos 63 → 120;
> 18 das 25 passam a ser outras. ⚠️ Não medido se as prévias saem melhores; a
> classe do estoque veio da IA sem revisão humana (planilha em
> `docs/aprendizado/`). Testes: `tests/test_pjc_aprendizado.py` (classificação,
> seleção, principal × reflexo, fórmula de fecho, afinidade).

## Banco de dados — novos modelos (infrastructure/database.py)

Além dos 5 modelos existentes, **4 novos** para o Learning Engine:
- `CorrecaoUsuario` — cada correção do usuário na prévia (campo, valor_antes, valor_depois, confiança_ia) [Plano 1]
- `RegrasAprendidas` — regras de extração geradas pelo LLM a partir de correções (condição, ação, confiança, aplicações/acertos) [Plano 1]
- `SessaoAprendizado` — sessões periódicas de análise (status, N correções, N regras, resumo) [Plano 1]
- `EstrategiaAprendida` — padrões de parametrização do PJE-Calc extraídos de cálculos finalizados (cenario_juridico, nome_verba, parametros JSON, confiança, calculos_origem) [Plano 2]

## Descobertas críticas (abril/2026)

### ⚠️ INVARIANTE PERMANENTE — Match de verba no linkParametrizar (NUNCA mais quebrar)

> **Bug catastrófico descoberto 21/05/2026**: o match anterior fazia
> `tr.textContent.includes(nome_verba)` — pegava QUALQUER TR contendo o texto.
> Isso era catastrófico porque HE 50% tem reflexos como "FÉRIAS + 1/3 SOBRE
> HORAS EXTRAS 50%". Bot buscando "FÉRIAS + 1/3" matchava o TR de HE 50%,
> clicava no linkParametrizar dele e renomeava descricao → **HE 50% virava
> FÉRIAS + 1/3 no DB**. Listagem mostrava 2× FÉRIAS+1/3 e HE 50% sumia.

**Invariantes obrigatórios** (em `_configurar_parametros_pos_expresso`):

1. **Match EXATO no texto da célula** (não no TR inteiro):
   - Iterar `linkParametrizar` sem `:listaReflexo:` (só linhas de verba principal)
   - Para cada link, pegar `td` da row pai, comparar `td.textContent === alvo`
   - REJEITAR matches por substring/includes — só igualdade exata
   - Excluir texto "Exibir"/"Ocultar" dos links de detalhe

2. **NÃO renomear descricao para EXPRESSO_DIRETO**:
   - Verbas Expresso já vêm com nome canônico (54 nomes mapeados no PJE-Calc)
   - Mexer em descricao só faz sentido para EXPRESSO_ADAPTADO (rename intencional)
     ou MANUAL (form vazio precisa do nome)
   - Tocar descricao em EXPRESSO_DIRETO é desperdício — e em caso de match
     errado, corrompe a verba

3. **Salvaguarda de descricao no início de `_preencher_form_parametros_verba`**:
   - Para `com_identificacao=False` (pós-Expresso), LER `input[id$=':descricao']`
     atual ANTES de qualquer edição
   - Verificar que bate (case-insensitive) com `expresso_alvo` ou `nome_pjecalc`
   - Se divergir: **ABORTAR a edição** (return imediato, sem salvar) com log
     `🛑 ABORTANDO edição — form mostra verba ERRADA`
   - Evita corromper o DB silenciosamente

**Justificativa do usuário** (literal, 21/05/2026):
> "esses erros de falta de match não podem ocorrer, já que há um mapeamento
> completo das verbas de lançamento expresso contidas no pje calc (54 verbas)
> ... a necessidade de alterar nome da parcela somente ocorre qdo se trata
> de lancamento expresso adaptado, ou escrever o nome conforme condenação,
> no caso de lancamento manual ... torne perene os ajustes para que esse
> problema não retorne"

### ⚠️ HORAS EXTRAS 50% — quantidade=0 em modo INFORMADA (limite arquitetural)

> **NÃO RE-TENTAR as estratégias abaixo — todas falharam e algumas introduziram regressões graves.**

**Sintoma**: liquidação de HORAS EXTRAS 50% gera alerta não-bloqueante (`quantidade=0`) quando
o JSON especifica `quantidade.tipo=INFORMADA` com `valor` fixo (ex.: "20" horas/mês). O .PJC
liquida e exporta com sucesso, mas o usuário deve ajustar manualmente no PJE-Calc após import.

**Causa raiz identificada** (após investigação profunda): no PJE-Calc Cidadão local (H2),
o link `linkParametrizar` da listagem de verbas aciona `alterarVerba(verba)` via
`actionListener`, mas **a navegação para o form de Alteração não renderiza** mesmo após:
- `actionListener` executar com sucesso (`operacao=ALTERACAO` setado no bean)
- AJAX retornar 200 OK com `panelFormulario` no payload
- `panelFormulario.ajaxRendered=true` no template

O TRT7 em produção (PostgreSQL + JBoss real) renderiza o form normalmente — confirmado via
vídeo do usuário em 19/05/2026. O comportamento divergente sugere problema específico do
ambiente headless (H2 + Tomcat embarcado + Seam EPC).

**Estratégias TENTADAS e descartadas** (não repetir):
1. ❌ **GET refresh** em verba-calculo.jsf após linkParametrizar → quebrou Fase 5 com
   "Execution context destroyed because of a navigation"
2. ❌ **Post-processing do .PJC** mudando `<tipo>INFORMADA</tipo>` para
   `IMPORTADA_DO_CARTAO_DE_PONTO` → causou NPE em `Quantidade.resolverValor` no import
3. ❌ **Roteamento via fluxo Manual** (em vez de Expresso) → usuário rejeitou explicitamente
   ("use o lancamento expresso... o calcmachine consegue fazer")
4. ❌ **`<a4j:keepAlive beanName="apresentadorVerbaDeCalculo" />`** em verba-calculo.xhtml →
   introduziu `StaleObjectStateException` do Hibernate (versionamento otimista falha)
5. ❌ **Marcar `verbaSelecionada` antes de linkParametrizar** (Seam @DataModelSelection) →
   sem efeito
6. ❌ **Remover sidebar pré-click** (assumindo que bean SESSION-scoped não precisa init) →
   sem efeito, e na verdade o sidebar pre-click é necessário pra evitar NPE em
   `prepararMinicrudsDasBasesCadastradas:841` (verbaDeCalculoVO null)
7. ❌ **Combo "tudo junto"** (sidebar + native click + keepAlive) → herdou regressão do #4
8. ❌ **Patches no bytecode `ApresentadorVerbaDeCalculo.class`** → escopo grande demais, frágil
9. ❌ **`<f:setPropertyActionListener>` + reRender explícito em linkParametrizar**
   (Opção A — commit `3ee0645`, revertido em `d3735b5`/`e6eec53` em 20/05/2026) →
   **REGRESSÃO MASSIVA**: TODOS os saves de TODAS as fases passaram a falhar
   (`sucesso=False` em Fase 1 Dados, 8x Expresso, Honorários, Liquidar). Comparação
   com SSE v52 confirma: pré-patch tinha `sucesso=True` em tudo; pós-patch tudo falha.
   Causa raiz provável: `<f:setPropertyActionListener>` é **JSF 2.0**, mas PJE-Calc usa
   **JSF 1.2 + Seam 2.2** — a tag não existe nessa versão; Facelets pode estar abortando
   o parse do XHTML inteiro, fazendo `verba-calculo.jsf` retornar página vazia/NPE,
   o que cascateou para perda total do contexto Seam EPC em todas as fases.
   Não repetir tags JSF 2.0 (`<f:setPropertyActionListener>`, `<f:viewParam>`, etc.).
   Se precisar do efeito do `setPropertyActionListener`, usar a alternativa Seam:
   `<s:setPropertyActionListener>` (do namespace `http://jboss.com/products/seam/taglib`).
10. ❌ **`_navegar_menu` (URL direta) em vez de `_navegar_menu_via_click`** para evitar
    sidebar click após Fechar+Reabrir (commit `9419a23`, revertido em `cca2583` em
    20/05/2026) → Trouxe de volta o NPE em `prepararMinicrudsDasBasesCadastradas:841`
    que o sidebar click prevenia. URL direta NÃO chama `iniciar()` do bean Seam; só o
    sidebar click invoca o factory `@Begin` que popula `verbaDeCalculoVO`. Sem isso,
    `alterar()` lê `registroSelecionado` mas o bean explode em `prepararMinicruds`.
    **Conclusão**: o sidebar pré-click é arquiteturalmente necessário (já documentado
    como WIN preservado). Não tentar trocar por URL direta.

**Fixes mantidos que funcionam parcialmente** (Fechar+Reabrir + JS click):
- ✅ **Fechar+Reabrir pós-Expresso** (commit `96107f0`) — força @End da conv, garante
  que as 5 verbas Expresso são commitadas ao DB antes de tentar Ajustar parâmetros.
  Sem isso, a conv da última save só "via" 1 verba.
- ✅ **JS `element.click()` em vez de Playwright force=true** (commit `460d33a`) — o
  click puro do DOM dispara o `onclick` handler natural do browser, processando o
  AJAX corretamente. `force=true` tinha comportamento sutil errado em headless.

**Estado atual aceito (atualizado 20/05/2026)**: bot completa ciclo Sentença→PJC→
reimport→Liquidação. PJC tem todas as 5 verbas Expresso, FGTS, CS, Honorários,
Custas, Correção, etc. **Único alerta cosmético remanescente: HE 50% Quantidade fica
INFORMADA=0 em vez de IMPORTADA_DO_CARTAO**. Usuário ajusta manualmente (1 campo,
~30s). Tentar resolver arquitetonicamente até agora sempre arrisca regressões.

**Wins PRESERVADOS** que devem ser mantidos (não reverter):
- ✅ **H2 TCP server mode** (`jdbc:h2:tcp://localhost:9092/./pjecalc`) em `context.xml` +
  `iniciarPjeCalc.sh` — resolveu vários problemas de EPC do Seam
- ✅ **Native Playwright click** em `_configurar_parametros_pos_expresso` (vs JS onclick exec)
  — respeita `return false` do `A4J.AJAX.Submit`, evita `#irTopoPagina` quebrar AJAX
- ✅ **Sidebar pré-click** (`_navegar_menu_via_click("li_calculo_verbas")`) ANTES de
  linkParametrizar — evita NPE em `prepararMinicrudsDasBasesCadastradas` (bean precisa init)

**Estado atual aceito**: ~92% funcional. PJC liquida, exporta e importa. O alerta HE 50%
qtd=0 é cosmético — o usuário ajusta manualmente após import (1 campo, 30s). Tentar resolver
arquitetonicamente arrisca quebrar fases já funcionais.

### Novo cálculo: Seam em modo "criação" após save — menu lateral incompleto

Ao iniciar um **novo cálculo** (`Cálculo > Novo`), mesmo após o Salvar da Fase 1 (URL passa a
ter `conversationId`), a **conversa Seam permanece em modo "criação"**. Nesse estado, o menu
lateral exibe apenas itens globais (`li_calculo_novo`) e nunca os itens per-seção
(`li_calculo_ferias`, `li_calculo_historico_salarial`, etc.) — porque o backing bean JSF ainda
não "abriu" o cálculo para edição.

Isso **não se aplica** a cálculos já existentes abertos via Recentes ou URL direta numa sessão
ativa — nesses casos o menu lateral já aparece completo desde o carregamento.

**Consequência para a automação:** `_clicar_menu_lateral` não encontra os `<li>` per-seção e
cai no fallback de URL direta (`goto(historico-salarial.jsf?conversationId=X)`). Se o Seam
rejeitar essa URL no modo "criação", as seções são **puladas silenciosamente**.

**Correção implementada** (em `fase_dados_processo`, após o save):
1. Verificar se menu lateral tem `li_calculo_ferias` ou `li_calculo_historico` no DOM.
2. Se não tiver: tentar `goto(calculo.jsf?conversationId=X)` (pode transicionar Seam).
3. Se ainda incompleto: `_reabrir_calculo_recentes()` — cria nova conversa Seam em edit mode
   via duplo-clique nos Recentes (mesmo mecanismo que um humano usaria).

**Atenção:** após `_reabrir_calculo_recentes()`, `fase_parametros_gerais` deve clicar
explicitamente na aba "Parâmetros do Cálculo" — já implementado nessa função.

### Arquivo .PJC — gerador nativo vs exportação PJE-Calc
O `pjc_generator.py` gera um template **pré-liquidação** (~52KB) que o PJE-Calc **rejeita** na importação.
Arquivos válidos são **pós-liquidação** (~60-560KB) exportados pelo próprio PJE-Calc via botão Exportar.
**Regra:** nunca usar o gerador nativo como resultado final. A automação deve completar a liquidação
e exportar via interface do PJE-Calc.

### Browser — Firefox obrigatório
O PJE-Calc Cidadão é desenvolvido para Firefox. Playwright usa Firefox (`self._pw.firefox.launch()`).
Chromium causa incompatibilidades em eventos AJAX do RichFaces, calendários e popups JSF.

### Verbas manuais — campos obrigatórios
Verbas criadas via botão "Manual" (`id="incluir"`) precisam ter `caracteristica`, `ocorrencia` e
`base_calculo` preenchidos. Sem eles, a liquidação falha com HTTP 500. O modo Expresso preenche
automaticamente esses campos.

### Verba Manual — fluxo Assunto CNJ via modal-árvore

Para criar verba via "Manual" (botão `incluir` da listagem com value="Manual"):

1. Click `incluir` → abre `verba-calculo.jsf` em "Novo" mode (breadcrumb `Cálculo > Verbas > Novo`).
2. Campo "Nome" (DOM id `formulario:descricao`) — digitar nome customizado.
3. Campo "Assunto CNJ" — **NÃO digitar livre**. Click no botão lupa 🔎 → abre modal árvore.
4. Modal mostra categorias hierárquicas (ex.: 2581 Remuneração, 2662 Férias, 1654 Contrato Individual...).
5. Expandir folder + selecionar código específico. **Preferência padrão: clicar em `2581 - Remuneração, Verbas Indenizatórias e Benefícios`** (categoria mais ampla que cobre a maior parte das verbas trabalhistas). Refinar para subcódigos (2792 HE, 1666 Insalubridade, etc.) só quando a sentença for específica e o reflexo na liquidação se beneficiar.
6. Click botão "Selecionar" no modal.
7. Preencher demais campos (período, base, fórmula, etc.).
8. **Salvar UMA VEZ** ao final (não é por seção).

Para `_configurar_parametros_pos_expresso` (verba já criada via Expresso): o assunto CNJ JÁ vem populado, **não precisa tocar**. Só renomear via campo "Nome" se for `expresso_adaptado`.

### Verba Manual tipo REFLEXO — ✅ DOM MAPEADO (#80-AG, proc. 0000706-46, 02/07/2026)

> Lacuna resolvida via `verba-calculo.xhtml` + diagnóstico #80-N em runs reais.
> Implementado em `_criar_reflexo_manual` / `_vincular_verba_principal_no_reflexo`
> (`modules/playwright_v2.py`). Protegido por `test_inv78`. **NÃO REVERTER.**

**DOM real do form Tipo=REFLEXO:**
- **Vínculo com a principal é OBRIGATÓRIO** — mini-crud "Verba \*":
  - select `formulario:baseVerbaDeCalculo` (opções = `listaTodasAsVerbas`,
    `s:convertEntity` → value é a entidade; casar pela **label** = nome da verba;
    tem `a4j:support ajaxSingle onchange` — a seleção só chega ao bean com
    **evento nativo** (`select_option` do Playwright); `dispatchEvent` JS NÃO
    dispara o A4J confiável → bean vazio → "Adicionar Base" adiciona NADA)
  - a4j:commandLink `formulario:incluirItemProp` ("Adicionar Base",
    `immediate=true` — não valida o form incompleto) → **native click**
  - tabela do mini-crud com `excluirItem` por linha — **verificar** que o item
    entrou (ground truth do bean) antes de prosseguir
  - Sem ≥1 item: save falha **silenciosamente** com "Campo obrigatório: Verba"
    (`formulario:baseVerbaDeCalculoErro`)
- ⚠️ **O radio `tipoDeVerba` LIMPA a lista** (`actionListener
  itensDaBaseVerba.clear()`) — vincular SEMPRE **depois** de Tipo=REFLEXO.
- ⚠️ **`integralizarBase` (select SIM/NAO) dispara A4J que re-renderiza o form**
  — sem `wait_for_selector` no `tipoDaQuantidade` depois dele, os campos
  seguintes e o botão `salvar` "somem" mid-fill (13º da proc. 0000706-46.2026).
- Assunto CNJ permanece obrigatório (lupa→modal, default 2581).
- Característica (`FERIAS`/`DECIMO_TERCEIRO_SALARIO`/`COMUM`) configurável —
  o bot aplica default por tipo do reflexo quando o override não define.

**Regras do fluxo (bot):** criação com retry ×3 re-abrindo o form; gate #80-H
pré-form; save verificado (`_aguardar_operacao_sucesso` + dump #80-N das
mensagens JSF); sucesso SÓ com a verba **confirmada na listagem**
(`_verificar_verba_na_listagem`, nome truncado a 50 — #80-O). Log "criado"
baseado apenas no click é proibido.

**Aprendizados finais (runs 8–12 proc. 0000706-46.2026, ✅ 3/3 no PJC):**
- **Radio REFLEXO com verificação de estado do bean** (#80-AG-7): ground truth
  = `tipoDaBaseTabelada` DETACHED pós-A4J. Marcar via `.check()` nativo; o
  fallback dispatchEvent do `_marcar_radio` marca só o DOM (classe inv3).
- **Quantidade Informada** (#80-AG-8): após marcar INFORMADA, `wait_for_selector`
  do input `valorInformadoDaQuantidade` (a característica re-renderiza o painel).
- **⚠️ CARACTERÍSTICA FERIAS/DECIMO_TERCEIRO TRAVA A OCORRÊNCIA** (#80-AG-11 —
  descoberta empírica): o radio ocorrenciaPagto fica DISABLED em DEZEMBRO/
  PERÍODO AQUISITIVO, que o PJE-Calc REJEITA p/ período pós-demissão ("data
  final > demissão p/ ocorrências ≠ Mensal"). Beco sem saída. Solução:
  **característica COMUM + ocorrência MENSAL + fórmula de AVOS MENSAIS**
  (13º: div 12/mult 1/**qtd 1**; Férias: div 12/mult 1,33/**qtd 1**; FGTS:
  div 100/mult 8/qtd 1) — cada mês = um avo; acumulado do período = integral.
  qtd=12 daria 12× o devido.
- **Radios críticos com `_marcar_radio_verificado`** (#80-AG-10): re-ler o
  checked pós-AJAX (re-render restaura do bean).
- **Janela Drools** (#80-AG-6): 90s antes do 1º reflexo Manual + retries
  espaçados 60s (precedente #80-V) — o lock server-side é invisível ao
  networkidle.

### Reflexos pós-contratuais (Estabilidade Gestante/Acidentária, Lei 9.029) — fórmulas confirmadas via vídeo (NotebookLM)

Para verbas pós-demissão (estabilidade, dispensa discriminatória), o PJE-Calc **NÃO** gera reflexos automáticos. Cada um é uma **verba Manual com Tipo=REFLEXO** vinculada à principal:

| Reflexo | Característica | Divisor | Multiplicador | Quantidade | Integralizar | Ajustar Ocorrências |
|---|---|---|---|---|---|---|
| **Férias + 1/3** | FERIAS | 12 | **1.33** | 12 | ✅ SIM | Desmarcar meses intermediários, manter só último |
| **13º Salário** | DECIMO_TERCEIRO_SALARIO | 12 | 1 | 12 | ✅ SIM | Mesmo ajuste |
| **FGTS** | COMUM | 100 | **8** (ou 11.2 com multa 40%) | — | — | Mantém mensal todo período |

**Armadilhas críticas**:
1. **Esquecer "Integralizar"** → sistema puxa proporcional em vez do salário integral
2. **Não ajustar Ocorrências** após save → 13º/Férias geram pagamento duplicado de meses cheios
3. **Esperar FGTS automático** após demissão → não acontece; precisa Manual obrigatoriamente

**Verba principal (Estabilidade)**:
- Modo: Expresso "INDENIZAÇÃO ADICIONAL" (ou "INDENIZAÇÃO POR DANO MATERIAL" — facilidade)
- Característica: COMUM, Ocorrência: MENSAL
- Base: Maior Remuneração (do histórico) com **Proporcionalizar=SIM** (calcula pontas corretamente)
- Período: dia+1 da demissão até fim da garantia

Citações do vídeo (via NotebookLM):
- "O pjt cal ele não apura fundo de garantia após a demissão de forma automática" (00:02:10)
- "A importância de integralizar lá no reflexo: ele puxa de forma automática o valor total" (00:04:15)

### Reflexos — fluxo correto (PJE-Calc Cidadão, confirmado pelo usuário)

Para configurar um reflexo (ex.: "Aviso Prévio sobre Horas Extras"):

1. **Marcar checkbox** do reflexo no painel "Exibir" da verba principal (após click em `linkDestinacoes`).
2. **Salvar** (a verba principal — checkbox sozinho não persiste).
3. **Voltar** à listagem e re-abrir "Exibir" da principal.
4. Agora o **botão "Parâmetros"** do reflexo está disponível — clicar para editar parâmetros específicos (período, base, etc.).

**Ocorrências do reflexo**: NÃO existe página própria. As ocorrências dos reflexos aparecem **dentro da página de Ocorrências da verba principal** (mesma tabela mensal). Para alterar valores específicos por mês de um reflexo, navegar para `parametrizar-ocorrencia.jsf` da PRINCIPAL — todas as ocorrências (principal + reflexos) estão na mesma tabela.

### Expresso — DOM real (verbas-para-calculo.jsf, v2.15.1, confirmado 04/05/2026)
- **54 verbas total**, distribuídas em **3 colunas × 18 linhas** — TODAS visíveis sem scroll.
- Checkboxes têm IDs no padrão `formulario:j_id82:N:j_id84:M:selecionada` (gerados por `<a4j:repeat>` aninhado).
- **NÃO usa `<label for="...">`** — o texto da verba está no `<td>` que contém o checkbox.
- Para identificar uma verba: `cb.closest('td').textContent.trim()` (NÃO procurar `label[for=cb.id]`).
- Match deve ser por **igualdade exata** do texto canônico contra `expresso_alvo` do JSON v2.
- Correção anterior do CLAUDE.md afirmava que "apenas ~27 verbas visíveis" e exigia scroll — INCORRETO no PJE-Calc Cidadão TRT7. Sem scroll necessário.
- (Nota: Multa 467 NÃO é verba Expresso — é checkbox FGTS `multaDoArtigo467` + reflexa automática na aba Verbas.)

### Exportar .PJC — captura via listener pré-clique (confirmado 12/05/2026)

O fluxo real de exportação no PJE-Calc (verificado inspecionando `exportacao.xhtml`):

1. Clicar botão "Exportar" (`a4j:commandButton id="exportar"`) → AJAX re-render (text/xml, ~28KB)
2. O AJAX re-render inclui `<s:span rendered="#{downloadDisponivel}">` com `linkDownloadArquivo`
   e um **`<script>` inline** que auto-dispara `jsfcljs(form, {'formulario:linkDownloadArquivo':...}, '')`
   **imediatamente** durante o processamento do re-render (antes de qualquer código Python poder reagir)
3. O browser executa o script → POST para exportacao.jsf → ZIP bytes → Playwright emite evento `"download"`

**CRÍTICO**: registrar `page.on("download", ...)` e `page.on("response", ...)` **ANTES** de clicar
Exportar. O auto-jsfcljs dispara durante o AJAX, o evento `download` já foi emitido antes que qualquer
polling nosso execute. O código antigo (Fase A com `expect_response`, Fase B/E com poll por
`linkDownloadArquivo`) perdia o evento por chegar tarde.

Implementação correta (em `_exportar_pjc()`):
```python
_dl_data: list[bytes] = []
self._page.on("download", lambda dl: _dl_data.append(pathlib.Path(dl.path()).read_bytes()))
self._page.on("response", _on_response)  # também captura ZIP via HTTP
try:
    btn.click(force=True)
    self._page.wait_for_timeout(15000)
finally:
    self._page.remove_listener("download", _on_download)
    self._page.remove_listener("response", _on_response)
```

Validado: capturou `PROCESSO_..._CALCULO_71_DATA_12052026_HORA_005357.PJC` (8065 bytes) ✅

### H2 TCP server mode OBRIGATÓRIO — resolve Seam EPC + persistência (confirmado 19/05/2026)

**Descoberta crítica e RESOLUÇÃO definitiva**: H2 em modo **embedded** (default — `jdbc:h2:.dados/pjecalc`)
mantém um file-lock single-process que **rompe** o ciclo Seam EPC + JTA durante a automação
RPA (que executa múltiplas requisições JSF longas em sequência).

**Sintomas em embedded**:
- Cálculos novos criados via "Cálculo > Novo" não aparecem em Recentes
- Saves intermediários (verbas, FGTS, CS) não chegam à DB
- Liquidar abre conv fresca que lê estado stale → pendências falsas
- `h2 Shell` externo retorna: `"Database may be already in use: Locked by another process.
  Possible solutions: ... use the server mode"`

**Solução** (commits `142a2a9`):

1. `iniciarPjeCalc.sh` — iniciar H2 TCP server (porta 9092) ANTES do Tomcat subir:
   ```bash
   nohup java -cp "$H2_JAR" org.h2.tools.Server \
       -tcp -tcpPort 9092 -tcpAllowOthers \
       -baseDir "$PJECALC_DIR/.dados" &
   ```
2. `webapps/pjecalc/META-INF/context.xml` — DataSource via TCP:
   ```xml
   <Resource ... url="jdbc:h2:tcp://localhost:9092/./pjecalc" ... maxActive="20"/>
   ```

**Validação end-to-end (19/05/2026)** — sessão `cecf7937` com bot v45:
- Liquidação: `pendencia=False, sucesso=True`
- .PJC exportado: 12841 bytes
- Reimportação no PJE-Calc Cidadão: "Operação realizada com sucesso"

**NUNCA voltar para H2 embedded** em ambiente de automação. TCP server permite múltiplas conexões,
libera o file-lock e o Seam EPC se comporta corretamente com transações conv-scoped duradouras.

Bonus: o TCP mode permite diagnóstico externo via `h2 Shell` sem matar o Tomcat:
```bash
java -cp h2-1.3.154.jar org.h2.tools.Shell \
    -url "jdbc:h2:tcp://localhost:9092/./pjecalc" -user pjecalc -password "/pjecalc/"
```

### SSE stream — keepalive obrigatório
O SSE stream (endpoint `/api/executar/{sessao_id}`) precisa de keepalive a cada 10-15s para evitar
que o frontend (EventSource) desconecte durante operações longas (browser restart, AJAX pesado).
Thread de keepalive dedicada envia `"⏳ Processando…"` via queue.

### Histórico Salarial — extração obrigatória
O prompt de extração deve extrair histórico salarial SEMPRE (mesmo salário uniforme = 1 entrada).
Campos: nome, data_inicio, data_fim, valor, incidencia_fgts, incidencia_cs. O usuário pode
adicionar/remover entradas na prévia (botões + Adicionar / X Remover).

### Cartão de Ponto — Jornada regular × irregular (confirmado 17/05/2026)

**Decisão fundamental ao extrair sentença com Cartão de Ponto**:

| Tipo de jornada | Característica | `preenchimento` | Onde lançar |
|---|---|---|---|
| **REGULAR semanal** | Padrão repete a cada semana (ex: seg-sex 7h-18h) | `PROGRAMACAO` | `programacao_semanal` (8 dias × 6 turnos) |
| **REGULAR em escala** | Ciclo não-semanal (12x36, 5x1, etc) | `ESCALA` | `escala` (tipo + início + qtd_dias + jornadas) |
| **IRREGULAR** | Padrão semanal MAS com exceções (sábados alternados, plantões) | `PROGRAMACAO` ou `ESCALA` + `ocorrencias_override` | Padrão dominante na tabela + cada exceção em `ocorrencias_override` |
| **TOTALMENTE LIVRE** | Sem padrão (cada dia diferente) | `LIVRE` | `ocorrencias_override` listando cada dia |

**Mapeamento DOM confirmado** (v2.15.1):
- Programação: `formulario:listagemProgramacao:{D}:entradaM` / `:saidaM` onde D=0..7 (Seg..Feriado), M=1..6
- Escala: `formulario:escalas` (select), `formulario:valorHoraInicioEscala` (⚠ **HORA**, não data — size=6 timeMask), `formulario:qtdDiasTrabalhados`, `formulario:listagemEscala:{D}:entradaM`/`:saidaM`
- Tipos de escala (enum): `OUTRA`, `DOZE_POR_DOZE`, `DOZE_POR_VINTE_QUATRO`, `DOZE_POR_TRINTA_E_SEIS`, `DOZE_POR_QUARENTA_E_OITO`, `CINCO_POR_UM`, `SEIS_POR_UM`, `OITO_DOIS`

**Fluxo da automação**:
1. Salvar parâmetros do cartão (período, apuração, descanso, noturno, tolerância)
2. Preencher tabela Programação OU Escala conforme `preenchimento`
3. Salvar (PJE-Calc replica padrão para todo o período)
4. Para overrides: navegar Grade de Ocorrências → selecionar Mês/Ano → ajustar linhas pelas datas → salvar mês a mês

### ESCALA fixa (12x36 etc.) — #80-B (0000712-53, 27/06/2026) — NÃO REVERTER

> **Cadeia de A4J dependente**: o `select escalas` (onchange=`mudarTipoEscala`)
> HABILITA `valorHoraInicioEscala`; este ("Início Escala", size=6 timeMask = **HORA**,
> obrigatório) tem `onkeyup`=`atualizarListaEscala` que **AUTO-COMPUTA os turnos**
> da escala fixa a partir da hora de início (a tabela `listagemEscala` mostra os
> turnos DISABLED — auto, NÃO preencher). `qtdDiasTrabalhados` só é editável p/
> escala OUTRA.
>
> **Sem o fix**: o bot esperava só 800ms (campo disabled → pulado → "Campo
> obrigatório: Início Escala"), preenchia a DATA (esc.inicio) num campo de HORA,
> e setava via JS (`_preencher`) que NÃO dispara `onkeyup` → turnos não
> auto-computavam → "A jornada deve ter pelo menos um período de lançamento" →
> escala não salva → apuração 0 dias → verbas `IMPORTADA_DO_CARTAO` (INTERVALO)
> liquidavam qtd=0.
>
> **Fix**: aguardar o campo habilitar (`wait_for_function !disabled`); valor = HORA
> de entrada do 1º turno (ex.: "19:00"), não a data; **digitar via teclado real**
> (`press_sequentially`) p/ disparar o `onkeyup`+auto-compute; NÃO preencher os
> turnos. Validado run6: liquidação `painel_sucesso=True`, 0 erros, 0 alertas.
> `test_inv63`.

## Documentos de referência

@docs/diagnostico-falhas-automacao.md
@docs/analise-calc-machine-vs-agente.md

### INDENIZAÇÃO POR DANO MORAL (Expresso + INFORMADO + DESLIGAMENTO) — ✅ RESOLVIDO (#76c, 19/06/2026, inv48)

**Sintoma original**: para verbas com `valor=INFORMADO` (ex.: dano moral arbitrado em R$X) e
`ocorrencia_pagamento=DESLIGAMENTO`, a liquidação reclamava (totalErros=1):
- "O parâmetro Ocorrência de Pagamento foi alterado na página Verbas, após a geração
  das ocorrências da verba INDENIZAÇÃO POR DANO MORAL" (o **carimbo**).

**CAUSA RAIZ (descoberta via diag DOM direto na WASHINGTON 0000614-68)**: o botão Regerar
Ocorrências (`formulario:regerarOcorrencias`) **EXIGE ≥1 verba SELECIONADA** (checkbox
`formulario:listagem:selecionarTodos` ou `:N:verbaSelecionada`) antes do clique. Sem
seleção, o Ok do modal Confirmação retorna **"Erro. É necessário selecionar pelo menos
uma Verba Principal ou Reflexo"** e NÃO regenera nada. O bot
(`_regerar_com_modal_confirmacao`) **nunca marcava a verba** → TODO Regerar (Manter E
Sobrescrever) era **no-op silencioso**. O carimbo do dano moral só limpa via Sobrescrever
(regenera as ocorrências com a ocorrência DESLIGAMENTO já gravada nos parâmetros) — que
nunca rodava. As demais verbas funcionavam por não dependerem do Regerar (nascem corretas
do Expresso).

**FIX (#76c)**: `_regerar_com_modal_confirmacao` agora marca `selecionarTodos` (JS click)
ANTES de clicar Regerar. Combinado com:
1. **Routing Expresso** (#76): INDENIZAÇÃO POR DANO MORAL fica em
   `_VERBAS_EXPRESSO_DEFAULT_DESLIGAMENTO` (NÃO faz reroute p/ Manual) — entra via
   Expresso, parâmetros ajustados p/ `ocorrencia_pagamento=DESLIGAMENTO` +
   `valor=INFORMADO` (R$X) + `juros_aplicar_sumula_439=false`.
2. **Sobrescrever período curto** pós-parâmetros (agora executa) → limpa o carimbo.
3. **Inline ocorrências** seta `valorDevido=R$X` na ocorrência única DESLIGAMENTO.

**Validado end-to-end (run WASHINGTON 19/06/2026)**: dano moral R$5.000, DESLIGAMENTO,
totalErros=0, PJC exportado (CALCULO_102) com `ocorrenciaDePagamento=DESLIGAMENTO` +
`constante/valor=5000` + `devido=5000`. Protegido em
`tests/test_invariantes_indenizacao.py::test_inv48_regerar_seleciona_verbas`.

⚠️ **NÃO reverter** a seleção de verba no Regerar — sem ela TODOS os Regerar do bot
(Manter e Sobrescrever, em todas as verbas) voltam a ser no-op silencioso, regredindo
não só o dano moral mas qualquer correção que dependa de Regerar.

### Verba Expresso com reflexos auto-gerados (HORAS EXTRAS 50%) — ✅ RESOLVIDO (#79, 19/06/2026, inv51)

**Sintoma**: ao lançar HORAS EXTRAS 50% como 1ª verba via Expresso, o cálculo
liquidava SEM ela — no DB sobravam só os 5 reflexos candidatos órfãos
(`discriminador=R`, `ativo=N`: RSR/AVISO/FÉRIAS/13º/MULTA477) e o PRINCIPAL
`HORAS EXTRAS 50%` (C) não existia. A 2ª verba (INTERVALO, save leve) persistia.

**CAUSA RAIZ (diag DOM + consulta direta H2)**: o save Expresso de HORAS EXTRAS
50% faz o PJE-Calc auto-gerar 5 reflexos candidatos — save PESADO. Quando feito
na **conversa Seam INICIAL** (recém-criada na Fase 1), esse save NÃO commita o
principal (só os reflexos). A 2ª verba persiste porque é salva numa conversa
REABERTA (após o Fechar+Reabrir da 1ª). Comprovado: re-save da HE 50% em conversa
reaberta retorna `sucesso=True` e o H2 passa a ter o principal.

**FIX PREVENTIVO (#79)**: `_lancar_expresso` faz `_fechar_e_reabrir_calculo`
ANTES do loop, de modo que TODA verba (inclusive a 1ª) seja salva em conversa
reaberta limpa. Um retry CORRETIVO seria inviável: o save falho já deixa os 5
reflexos órfãos no DB, que um re-lançamento NÃO remove (duplicaria reflexos) —
por isso previne-se a falha na origem.

**Validado end-to-end (FRANCISCA 0001858-66, 22/06/2026)**: H2 confirma
`HORAS EXTRAS 50% | C | ativo=S | 2020-11-24 → 2025-09-02` (período capado pela
prescrição #78) + INTERVALO ativo; liquidação `totalErros=0`; PJC exportado com
ambas as verbas. A visibilidade da HE 50% na listagem do param-phase é resolvida
pela recovery "listagem vazia" já existente (Fechar+Reabrir → encontra a verba).
Protegido em `tests/test_invariantes_indenizacao.py::test_inv51_*`.

⚠️ **NÃO reverter** o Fechar+Reabrir pré-loop Expresso — sem ele a 1ª verba com
reflexos auto-gerados (HE 50%, ADICIONAIS, etc.) volta a sumir da liquidação.

### "Listagem de verbas fantasma" = LockTimeout no @Synchronized — ✅ RESOLVIDO (#80-D/G/H/I, 27/06/2026, GEOVANA 0000627-04, inv56–58)

**Sintoma (meses de fragilidade):** na fase de parâmetros, a listagem de verbas
vinha "vazia", disparando recoveries (Fechar+Reabrir) que NÃO convergiam (runs
com 0 "Parâmetros salvos" em ~600–1144 linhas SSE). Travava os fixes de valor
#80-A/C/E (forms nunca renderizavam).

**RAIZ (java.log + DIAG-#80-F + log persistido):** a "listagem vazia" é a página
**"Erro Interno no Servidor"** do
`org.jboss.seam.core.LockTimeoutException: could not acquire lock on
@Synchronized component: apresentadorVerbaDeCalculo`. `verba-calculo.xhtml`
renderiza via `#{apresentadorVerbaDeCalculo.verbaDeCalculoVO}` (@Synchronized, 1
req por vez). O bot NAVEGA à listagem/form enquanto o servidor ainda finaliza a
op pesada da verba anterior (save Expresso c/ reflexos + Regerar Drools, 20–40s
na VM pequena). O timeout do lock é o da **ANOTAÇÃO `@Synchronized` (~1000ms no
bytecode)** — `concurrent-request-timeout` do `<core:manager>` NÃO o afeta
(verificado: LockTimeout dispara mesmo com 120000). O LockTimeout no render
**MATA a conversa Seam** → redirect `principal.jsf` com **Recentes VAZIO
(nOpts=0) = cálculo IRREABRÍVEL** (perda total — por isso o recovery reativo
nunca convergia).

**Fix DEFINITIVO = PREVENÇÃO (não recovery):**
- **#80-H** (`_aguardar_servidor_ocioso`): esperar o networkidle ESTABILIZAR (2
  ciclos sem requisição em voo) ANTES de navegar — não navega = não mata a
  conversa. Chamado 2× em `_configurar_parametros_pos_expresso`: pré-listagem
  (antes do sidebar `li_calculo_verbas`) e pré-FORM (após o loop de reflexos,
  antes do click de Parâmetros). `test_inv58`.
- **#80-G** (rede de segurança p/ contenção residual com conversa VIVA): ao
  detectar a página de erro, poll 4s até ~84s recarregando a MESMA URL (sem nova
  conversa); bail imediato se redirecionar p/ principal.jsf. `test_inv57`.
- **#80-I**: reflexos MANUAL (RSR/FGTS criados como verba) navegam para o form do
  reflexo, SAINDO da listagem. Re-ancorar na listagem após o loop de reflexos se
  não houver `linkParametrizar` — senão o match exact-cell do PRINCIPAL falha e a
  quantidade da verba (HE 50%=157,5 / ADICIONAL=80) nunca é setada.
- **#80-E / _marcar_radio Estratégia 2**: JS por seletor (`page.evaluate`)
  robusto a detachment do A4J — o `locator.click(force=True)` dava timeout 30s
  "element detached" e engolia o dispatchEvent (afetava tipoDaQuantidade,
  multaDoFgts=40%, geraReflexo).
- **#80-J (reorder — RESOLVE o qtd=0 de HE 50%/ADICIONAL)**: reflexos MANUAL
  (RSR/FGTS, explícito OU fallback "sem checkbox") clicam Incluir e NAVEGAM p/
  o form do reflexo, SAINDO da listagem. Se criados ANTES do click de
  Parâmetros do principal, o principal não é mais encontrado → quantidade
  (157,5/80) nunca setada. Fix: `_configurar_reflexo(coletar_manual_em=lista)`
  DEFERE os Manual; o principal é configurado/salvo com o bot ANCORADO na
  listagem; os Manual deferidos são criados DEPOIS. Reflexos CHECKBOX (não
  navegam) seguem antes do save (invariante de flush). `test_inv59`.

**Validado end-to-end (run_K/L/N/O, GEOVANA):** liquidação `totalErros=0` + PJC
exportado em TODAS; "✓ #80-G listagem recuperada via reload leve (10 verbas) —
sem F+R" (conversa VIVA graças ao #80-H). **run_O (#80-J): PJC CALCULO_103 tem
`HORAS EXTRAS 50% valorInformado=157.5`, `ADICIONAL NOTURNO 80.0`,
`INTERVALO 7.5` — quantidades de cartão 100% fiéis ao JSON.** Alertas
remanescentes não-bloqueantes: CS histórico ÚLTIMA REMUNERAÇÃO (limite MP),
característica do reflexo Férias+1/3 sobre HE, e "Quantidade alterada após
geração" do INTERVALO (cosmético, ajustável via Regerar).

⚠️ **NÃO reverter** os gates `_aguardar_servidor_ocioso` nem o re-ancoramento
#80-I — sem eles a "listagem fantasma" e a morte-de-conversa (cálculo
irreabrível) voltam, regredindo a GEOVANA e qualquer cálculo pesado (3+ verbas de
cartão + reflexos). `concurrent-request-timeout=120000` é mantido (inofensivo,
cobre contenção de CONVERSA — NÃO é a alavanca do lock @Synchronized).

### Aborts de parâmetros PROPAGAM exceção — nunca `return` silencioso (#80-BY, MARCELA 0000852-87, 23/07/2026, inv104)

**Sintoma (run 451b187d, 3 tentativas SSE):** 5 verbas (ADICIONAL NOTURNO 20%,
GRATIFICAÇÃO QUINQUÊNIO, FERIADO EM DOBRO, DIFERENÇA SALARIAL, INTERVALO)
liquidavam sem base — "Falta selecionar pelo menos um Histórico Salarial" ×5.
No log, cada uma morria em `⚠ form ainda não visível após recovery — abortando`
e o loop seguia para a próxima verba como se tivesse dado certo.

**RAIZ:** os aborts internos de `_configurar_parametros_pos_expresso` (form de
Alteração não renderizou pós-recovery #80-Z/AA, retry não achou a verba, F+R
falhou, sem botão save) eram **`return` silenciosos**. A função retornava
NORMAL → o retry ×3 do `fase_verbas` (FIX #71) marcava `_cfg_ok=True` na 1ª
tentativa → nem re-tentava, nem logava o "🛑 NÃO configurada". O mesmo valia
para a salvaguarda de descricao divergente em `_preencher_form_parametros_verba`
(pior: o caller ainda clicava Salvar no form da verba ERRADA e logava
"✓ Parâmetros salvos" FALSO).

**Fix:** exceção `ParametrosVerbaAbortadosError` (module-level em
`playwright_v2.py`). TODOS os aborts levantam-na; os `except Exception`
intermediários das recoveries re-levantam (`except ParametrosVerbaAbortadosError:
raise` ANTES do genérico — senão engolem). O retry ×3 do `fase_verbas` captura,
re-ancora a listagem e re-executa a config numa conversa fresca (gates #80-H e
recoveries #80-G/Z/AA reengajam); após 3 falhas o "🛑 NÃO configurada após 3
tentativas" finalmente loga.

⚠️ **NÃO reintroduzir `return` de abort** nessa função — `test_inv104` varre o
corpo por `return` Python de linha inteira e falha se algum voltar.

## Limitações conhecidas (19/05/2026) — não-bloqueantes

Após resolução do bug Seam EPC via H2 TCP, o bot completa o ciclo end-to-end
Sentença → JSON → PJC → reimportação → Liquidação. Mas restam **2 alertas**
não-bloqueantes que afetam **precisão de valores específicos**:

### 1. HORAS EXTRAS 50% — quantidade = 0 (alerta RN50 Drools)

**Sintoma**: PJC exportado tem a verba HE 50% com `<Quantidade><tipo>INFORMADA</tipo>
<valorInformado>0E-25</valorInformado></Quantidade>`. Após reimportação no
PJE-Calc, gera alerta "Todas as ocorrências da verba HORAS EXTRAS 50% foram
salvas com quantidade igual a zero."

**Causa raiz**: o bot clica `linkParametrizar` da verba para ajustar
`tipoDaQuantidade=IMPORTADA_DO_CARTAO` + selecionar coluna `Hs EXT`, mas o
JSF retorna "Target component for id listagem not found" (view-state stale
após Recentes reabertura). O form de Alteração não carrega — bot pula o
ajuste e a verba fica com defaults Expresso.

**Tentativas que NÃO funcionam** (registrar para evitar repetir):
- Retry de click com timeout maior → form continua sem carregar
- GET refresh em `verba-calculo.jsf` antes do click → **QUEBRA a Fase 5** com
  "Execution context was destroyed" (revertido em commit `e4a2835`)
- Editar XML do PJC pós-export para mudar `tipo` para `IMPORTADA_DO_CARTAO_DE_PONTO`
  → NPE em `Quantidade.resolverValor()` ao Liquidar reimportado (revertido em `b4b4792`)

**Status atual**: PJC liquida com sucesso após reimport (HE 50% só fica com
valor 0). Usuário pode ajustar manualmente no PJE-Calc real ou aceitar.

### 2. Histórico Salarial ÚLTIMA REMUNERAÇÃO — CS sem valor por ocorrência (alerta)

**Sintoma**: alerta "O Histórico Salarial ÚLTIMA REMUNERAÇÃO não possui valor
cadastrado para todas as ocorrências da Contribuição Social sobre Salários
Devidos." Não bloqueia liquidação.

**Status atual**: o bot marca `inss=true` + `proporcionalizarINSS=true` +
preenche `valorParaBaseDeCalculo`, mas não consegue setar `incideINSS` em cada
ocorrência mensal individualmente (mesma issue de view-state JSF).

### 3. Hibernate ConstraintViolation `IIDCALCULO NULL` (Fase 10b)

Log Tomcat eventual:
```
NULL not allowed for column "IIDCALCULO"
insert into TBSEGURODESEMPREGO (...)
```

Fase 10b Seguro-Desemprego tenta persistir entidade quando FK ainda não foi
flushed. **Não afeta** o PJC final (cálculo principal já commitado antes).

### Resumo da funcionalidade

| Critério | Estado |
|---|---|
| Sentença → Prévia → PJC | ✅ |
| PJC reimporta no PJE-Calc | ✅ "Operação realizada com sucesso" |
| Liquidação após reimport | ✅ "Operação realizada com sucesso" |
| Verbas com `valor=INFORMADO` | ✅ valorInformadoDoDevido aplicado |
| Verbas Expresso simples (13º, AVISO, SALDO, etc.) | ✅ defaults corretos |
| Cartão de Ponto apurado | ✅ |
| Histórico Salarial CS+proporcionalizarINSS | ✅ |
| HE 50% com tipoDaQuantidade=IMPORTADA_DO_CARTAO | ❌ usa default Expresso (qtd=0) |
| CS incideINSS por ocorrência mensal | ❌ não setado |
| Cobertura de senças diversas | ⚠ Testado apenas com 1 (cecf7937 — Paulo Roberto) |

## Problema em aberto (Tomcat headless)

O Tomcat embarcado (`pjecalc.jar`) pode ter dificuldade para subir em ambientes headless. O Lancador Java (`Lancador.java:42`) executa validações de startup e pode mostrar `JOptionPane` dialogs (GUI Swing) que bloqueiam o thread principal. O Xvfb + xdotool tenta auto-dismissar, mas o Java pode não iniciar o Tomcat corretamente.

**Diagnóstico**: acessar `https://147.15.26.201.sslip.io/api/logs/java` após deploy para ver o stdout/stderr completo do Java (capturado em `/opt/pjecalc/java.log`).

**Abordagens alternativas a considerar**:
1. Iniciar Tomcat diretamente (bypassar Lancador) usando `org.apache.catalina.startup.Bootstrap` com as JARs de `bin/lib/`
2. Criar Java agent (`-javaagent`) para interceptar e silenciar `JOptionPane.showMessageDialog()`
3. Patch do bytecode de `Lancador.class` para remover a chamada GUI

---

# Karpathy Guidelines (diretrizes de comportamento)

<!-- Fonte: https://github.com/multica-ai/andrej-karpathy-skills (CLAUDE.md, MIT) -->

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

---

## Retificar cálculo (embargos de declaração) — importa, ajusta e liquida uma CÓPIA (01/01/2027)

> `modules/retificacao.py` (preparo, plano, conferência) + `modules/retificacao_pjecalc.py`
> (etapa dentro do PJE-Calc). Conector: `pjecalc_retificar_preparar` / `_executar` / `_resultado`.
> **O .PJC nunca é montado nem editado à parte**: a cópia é importada por Cálculo › Importar
> (`li_calculo_importar`, `formulario:arquivo:file`, `confirmarImportacao`), liquidada na data
> do original ("base"), alterada nas Ocorrências da verba, liquidada de novo ("retificado") e
> excluída do PJE-Calc. Original × base = índice novo; base × retificado = correção.
>
> - Só executa com `confirmado_pelo_usuario=true` e o código do plano. `PJECALC_RETIFICAR=0` desliga.
> - **Três tipos de ajuste feitos direto no cálculo importado:**
>   1. Ocorrência de verba PRINCIPAL ou de REFLEXO, por competência: quantidade, valor devido,
>      valor pago, ativa. O reflexo fica na grade de Ocorrências da principal (`formulario:reflexos:N:`,
>      campos `termoQuantReflexo|valorDevidoReflexo|valorPagoReflexo|ativo`); a linha não traz data,
>      casa pela ordem e pelo valor "antes" do .PJC.
>   2. Salário já pago no mês, nas Ocorrências da Contribuição Social (`campo=salario_pago`):
>      `baseHistoricoDevido`, Tipo tem de ficar "Informado", linha do 13º fora.
>   3. Parâmetro de página já MEDIDA (`parametro` = campo da prévia; `PAGINAS_MEDIDAS`): a prévia
>      guardada recebe a mudança e a fase do robô daquela página roda sobre o cálculo importado
>      (`aplicar_paginas`). Qualquer 🛑 da fase é falha. Hoje: Correção, Juros e Multa.
> - **Todo o resto do cálculo** (jornada, base, período, FGTS, honorários, verba nova) vai pela
>   prévia guardada + reexecução + `pjecalc_ler_pjc modo=comparar`, depois da conferência com os
>   autos. Cálculo alterado à mão depois: o ajuste é feito no PJE-Calc sobre o .PJC dos autos.
> - Para incluir uma página em `PAGINAS_MEDIDAS`: rodar a fase sobre um cálculo IMPORTADO e conferir
>   o resultado. As fases foram escritas para cálculo novo; em cálculo que já existe podem apagar e
>   recriar o que estava certo. Na de juros foram precisos dois ajustes no robô: não regravar a
>   Tabela de Juros igual (o change limpa as combinações) e manter a combinação que já confere.
> - Parada automática: ocorrência de verba que mudou sem depender do ajuste pedido
>   (`mudancas_nao_pedidas`) → falha, arquivos guardados sem entrega.
> - Um envio A4J por vez (`_Envios`); cada ajuste é relido na grade depois do Salvar e conferido
>   de novo no .PJC exportado.
> - A tela do cálculo importado não mostra o número dele: vem da lista de Recentes (outra aba).
> - Cópia não excluída → número no resultado e na exclusão do encerramento do sigiloso.
> - O relatório não imprime HORA da liquidação; a comparação com os autos usa número, data e totais.
> - Totais do relatório: só o valor logo depois do rótulo (a linha traz outros rótulos).
>
> **Medido em 01/01/2027** no PJE-Calc 2.16.0 fora do servidor, caso fictício (HE 50%, 6 meses):
> os quatro campos gravados e relidos; bruto 1.309,34 → 1.309,34 → 1.177,51; cópia excluída.
> Alertas esperados: "Quantidade foi alterado após a geração das ocorrências" e "divergência
> entre os valores gravados no campo valor pago".
>
> **Medido em 01/01/2027 com casos reais** (PJE-Calc 2.16.0 fora do servidor, .PJC baixados do
> Agente; gabarito = a execução seguinte do próprio caso): reflexo de férias, quantidade 7 → 8 =
> 83,66; original × cópia sem alteração = nenhuma diferença; salários pagos na Contribuição Social
> em dois casos, ida e volta, INSS do reclamante e total iguais ao centavo; juros da fase
> pré-judicial de não para sim = juros 295,96 e total 7.732,63. Com os juros da fase pré-judicial
> desligados o PJE-Calc apaga a combinação de juros: ao religar, ela é recriada pela prévia.
> ⚠️ Sem execução no servidor nem pelo conector com PJE-Calc real; FGTS, honorários, custas e
> demais páginas ainda não medidas sobre cálculo importado. Testes: `tests/test_retificacao.py`.

> **1ª retificação real no servidor (01/01/2027, registro 22 da caixa de melhorias):** ajuste de
> quantidade em reflexo parou com "a grade de Ocorrências … não abriu"; original intacto, cópia
> excluída. O resultado não dizia o passo nem mostrava o registro. **Causa não medida.** A hipótese
> (Verbas aberta duas vezes seguidas, clique na página que está saindo) NÃO se reproduziu: versão
> publicada 8 de 8 no PJE-Calc 2.16.0 local, com e sem 1,5 s de atraso por resposta, e na página
> simulada o clique saiu da página nova (a espera de rede já segurava). Restam o clique por script
> inerte (Invariante 3) e recusa do servidor, que o resultado antigo não deixava ver.
> - `_abrir_ocorrencias`, `_abrir_parametros` e `_abrir_ocorrencias_cs`: até 3 tentativas, cada uma
>   com a página recarregada; clique NATIVO no link (`_clique`, cai para script se encoberto).
> - `_menu` só devolve com o documento novo (até 20 s; `troca=False` no Excluir, que abre a
>   confirmação); `_sem_aguarde` espera sumir o `msgAguardeContainer` (#80-EE).
> - Falha: `resultado.passo` (um dos 4 de `PASSOS`), e `pjecalc_retificar_resultado` mostra o passo e
>   as 12 últimas linhas do registro; cada tentativa perdida registra endereço, mensagem da tela e a
>   última resposta ≥ 400 do PJE-Calc (`_Envios.recusas`). Vale para resultados já gravados: o
>   registro da execução que falhou já estava em `resultado.json`.
> - `retificacao._numero`: aceita "5.403,12" e "R$ 5.403,12" (totais dos autos e valor do ajuste); só
>   há vírgula decimal quando o texto traz vírgula ("5.403" segue sendo 5,403).
> Medido em 01/01/2027 no PJE-Calc local, caso fictício: reflexo de 13º, valor devido → 600,00,
> gravado, relido, liquidado, exportado, cópia excluída. ⚠️ Sem execução no servidor.

### Tabela das páginas (`retificacao.PAGINAS`) — medida em 01/01/2027, conferida com o manual

Cada rotina do robô foi reaplicada, sem mudança, sobre caso real importado no PJE-Calc 2.16.0 local
(sem números de processo aqui). "direto" = entra em `pjecalc_retificar_preparar` com `parametro`.

| página | reaplicar sem mudança | rota | depois dela (manual) |
|---|---|---|---|
| Correção, Juros e Multa | nada muda | direto | — (§21: honorários e multas têm atualização própria) |
| Custas | nada muda; com mudança só as custas | direto | — (§20) |
| FGTS | nada muda; multa desligada: só FGTS, custas e honorários (bases) | direto | — (§13) |
| Honorários | DUPLICA os registros (rotina clica "Novo") | limpar: exclui os existentes e recria pela prévia; alíquota 5→15% mediu só o honorário | — (§19 só descreve Novo + Salvar) |
| Imposto de Renda | nada muda; "apurar" de sim para não gravou no .PJC e nada mais mudou | direto | — |
| Multas e Indenizações | a rotina não edita a existente ("já está na listagem") | limpar: exclui e recria; 500 → 800 mudou só a multa e as bases de custas e honorários | — (§18 só descreve Novo + Salvar) |
| Faltas | a falta nova entra, mas a antiga PERMANECE e as verbas não são refeitas | prévia | férias, verbas, FGTS, CS (§6) |
| Dados do Processo | sozinha grava; depois de outra página a tela não abre ("DOM ID não encontrado: numero") | prévia | — |
| Férias, Dados do Cálculo | nada muda | prévia | Férias: "Regerar Férias" (§7) e Regerar das verbas |
| Contribuição Social (parâmetros) | o "Confirmar" regera as ocorrências (§14) e apaga os salários pagos | prévia | relançar salários pagos |
| Histórico Salarial | DUPLICA a base (FGTS em dobro) | prévia | verbas, FGTS, CS (§8) |
| Verbas (parâmetros) | DUPLICA as verbas (total em dobro) | prévia | Regerar Ocorrências (§9.9) |
| Cartão de Ponto (critérios) | o cartão não salva em cálculo que já o tem | prévia | Excluir + Apurar (§10.3) |
| Cartão de Ponto (horários de dias) | — | direto, pela planilha de horários (abaixo) | Excluir + Apurar, vínculo, Regerar das verbas do cartão |

**Jornada (pedido do usuário, 01/01/2027):**
- **Só a quantidade de horas de alguns meses** → ajuste de OCORRÊNCIA da verba (`campo: quantidade`). Medido:
  60 → 50 horas num mês, reflexos acompanharam, nada mais mudou. É o caminho pronto.
- **Planilha de quantidades** (Visualizar Cartão > Importar, §10.3) sobre cálculo que já existe: em cálculo com
  jornada diária o PJE-Calc devolve erro interno (`ConcurrentModificationException` em
  `CartaoDePonto.gerarCartaoDePontoEOcorrenciasDoCartaoDePonto`); em cálculo só de quantidades importa, mas TODAS
  as verbas perdem o vínculo ("não há cartão de ponto selecionado"). Não usar em retificação; fica para a prévia.
- **Planilha de horários** (Grade de Ocorrências > aba "Importar Jornada", §10.2; modelo
  `templateCartaoDePonto/ExemploJornadaCartaoDePonto.csv`: Data + 6 pares Entrada/Saída, `;`, ISO-8859-1): só
  existe quando o cálculo tem jornada diária. **Está na função** (ajuste `jornada: [{data, horarios}]`,
  `retificacao._item_jornada` + `retificacao_pjecalc.aplicar_jornada`). Cadeia, nesta ordem:
  1. lê o vínculo (colunas de Quantidade e de Divisor) de cada verba ligada ao cartão, nos Parâmetros da verba;
  2. importa o CSV (só os dias alterados; dia sem horários = sem trabalho) e exige "Sucesso";
  3. Visualizar Cartão: Excluir + Apurar (§10.3), com as rotinas do robô;
  4. repõe o vínculo de cada verba (a apuração nova o desfaz; o manual não avisa) e salva os Parâmetros;
  5. Regerar Ocorrências, opção Manter, SÓ dessas verbas (`somente=`), sem fechar o cálculo — sem ele as
     ocorrências ficam com as horas antigas e nada muda (medido);
  6. liquida; mudança em verba que não é do cartão nem reflexo dela para a retificação ("mudança não pedida").
  ⚠ NÃO usar `_configurar_parametros_pos_expresso` nem `_fechar_e_reabrir_calculo` aqui: a primeira regera as
  outras verbas (avos do 13º e das férias 6 → 7); a segunda reabre pelo número do processo da prévia, que não
  existe quando o .PJC vem do usuário (e poderia abrir outro cálculo do mesmo processo).
  Medido em caso real (PJE-Calc 2.16.0 local): 5 dias com saída às 21h → horas do mês 60 → 65; um dia sem
  trabalho + um de meio expediente → o mês caiu; nos dois, os reflexos da verba acompanharam, nada mais mudou e
  a cópia foi excluída. Em caso FICTÍCIO gerado pelo robô (dois cartões, três verbas ligadas: horas extras,
  adicional noturno, intervalo intrajornada; falta, multa e IR): os três vínculos repostos, cada um na sua
  coluna; dia com saída às 23h30 → adicional noturno e horas extras do mês sobem; mês inteiro trocado para
  turno noturno → adicional noturno 10,78 → 356,72, horas extras 1.525,61 → 139,34, intervalo → 0; só essas
  verbas e os reflexos mudaram. **Dia fora do período dos cartões é ignorado pelo PJE-Calc sem aviso**
  (importa, apura e nada muda): `_item_jornada` recusa no plano, lendo os períodos no .PJC; jornada que não
  muda nenhuma quantidade termina como falha. Pelo conector (preparar → autorizar → executar → resultado,
  pasta e banco temporários, PJE-Calc local): jornada + multa + quantidade de ocorrência + multa de 40% do
  FGTS num só plano, concluído, sem mudança não pedida. Sem medição: vínculo de Divisor; execução no servidor.
  O robô de cálculo novo continua gravando dia a dia na grade.
  **Dias de jornada no cálculo NOVO — corrigido em 01/01/2027 — NÃO REVERTER.** `_aplicar_ocorrencias_override`
  só digitava os turnos preenchidos e não limpava os demais: dia com `turnos=[]` (sem trabalho) e dia com
  menos turnos que a jornada padrão ficavam com os horários antigos, e o registro dizia "✓ … CONFIRMADOS"
  (a releitura só olhava a 1ª entrada do 1º dia). Medido em caso fictício: folga e meio expediente ficaram com
  11,5 h. Agora os dias sobem pela planilha de horários (aba "Importar Jornada", que substitui o dia inteiro e
  funciona antes da apuração), `_dias_divergentes_na_grade` relê os 6 pares de cada dia, a digitação fica de
  reserva (escreve os 6 pares; vazio limpa) e dia que não confere vira mês não confirmado (#80-BE). Medido
  com o robô completo: folga 0 h, meio expediente 4 h, entrada antecipada 12,5 h; horas extras do mês
  86,06 → 80,06. Sem medição: a digitação de reserva e execução no servidor.
  Testes: `tests/test_jornada_dias_planilha.py`.
