# Proposta de classificação das regras aprendidas

Gerada em 19/12/2026 a partir das 494 regras ativas em produção. **Nada foi alterado no aplicativo**: é uma classificação sugerida pela IA, regra a regra, para avaliação. A planilha `classificacao-regras-proposta.csv` (mesma pasta) traz a classificação de cada regra.

## 1. O problema medido

- 494 regras ativas amarradas a **246 nomes de verba** diferentes (o nome do caso em que cada uma nasceu).
- É esse nome que decide hoje se a regra é levada à IA num cálculo novo.
- Depois de classificadas, as mesmas regras cabem em **18 famílias**; só 240 dependem de fato de uma verba específica, e essas se reduzem a 105 verbas canônicas.

## 2. A classificação proposta

Cada regra recebe quatro marcações:

| Marcação | O que diz | Para que serve |
|---|---|---|
| **Nível** | geral, família ou verba | decide a que cálculos a regra é levada |
| **Família** | grupo de verbas de mesma natureza | propaga a lição entre verbas de nomes diferentes |
| **Periodicidade real** | como a parcela vence na vida real | reúne as dinâmicas de lançamento de parcelas fora do padrão mensal |
| **Atributos** | em que parâmetros a regra se apoia | permite conferir a regra contra a prévia sem adivinhar |

### Nível

| Nível | Regras | Quando entra no cálculo |
|---|---|---|
| Geral | 71 | sempre |
| Família | 183 | quando o caso tem alguma verba da família |
| Verba | 240 | quando o caso tem aquela verba |

### Famílias

| Família | Regras | geral | família | verba |
|---|---|---|---|---|
| duracao_do_trabalho | 79 | 2 | 15 | 62 |
| reflexos | 71 | 1 | 25 | 45 |
| rescisorias | 46 | 4 | 13 | 29 |
| historico_salarial | 45 | 7 | 24 | 14 |
| fgts | 41 | 8 | 25 | 8 |
| decimo_terceiro | 32 | 0 | 6 | 26 |
| ferias | 27 | 0 | 20 | 7 |
| honorarios_custas | 25 | 7 | 14 | 4 |
| pos_contratuais | 24 | 0 | 6 | 18 |
| correcao_juros | 22 | 22 | 0 | 0 |
| diferencas_salariais | 17 | 0 | 13 | 4 |
| adicionais | 13 | 0 | 7 | 6 |
| parcelas_variaveis | 12 | 0 | 5 | 7 |
| tributos_ir_cs | 12 | 9 | 3 | 0 |
| geral_do_calculo | 10 | 10 | 0 | 0 |
| indenizacoes_valor_fixo | 7 | 0 | 3 | 4 |
| deducoes | 7 | 1 | 3 | 3 |
| beneficios_normativos | 4 | 0 | 1 | 3 |

### Periodicidade real

| Periodicidade | Regras |
|---|---|
| mensal | 163 |
| nao_se_aplica | 102 |
| unica_no_desligamento | 83 |
| anual | 62 |
| unica_eventual | 35 |
| por_periodo_aquisitivo | 35 |
| diaria_ou_por_jornada | 11 |
| semanal | 3 |

Não há hoje **nenhuma** regra aprendida sobre parcela trimestral, semestral ou de mês específico, e só 3 sobre parcela semanal. O aplicativo trata esses casos por regra fixa (valor informado, com valores só nos meses de vencimento), não por aprendizado.

## 3. Parcelas fora do manual: dinâmicas de lançamento

O PJE-Calc só conhece quatro ocorrências de pagamento (mensal, dezembro, período aquisitivo, desligamento). Parcela semanal, trimestral, semestral, anual fora de dezembro ou de mês específico não tem campo próprio: precisa de uma **dinâmica**, isto é, um modo de traduzi-la para o que o PJE-Calc aceita.

Proposta: a periodicidade real passa a ser percebida na leitura da sentença e a selecionar uma dinâmica. As dinâmicas iniciais sairiam do que o aplicativo já faz; as seguintes, das suas correções.

**Dinâmica preferida — seguir o manual (decisão do usuário, 19/12/2026).** O manual, no item das ocorrências da verba, diz que o sistema gera uma ocorrência por mês, todas ativas, e que "o usuário deve desmarcar as não devidas". Para parcela periódica fora do padrão, a verba é lançada como **mensal** e ficam ativas só as competências de vencimento.

| Caso | Dinâmica | Quem faz a conta | Situação hoje |
|---|---|---|---|
| Parcela periódica que depende de uma base (PLR de 40% do salário, gratificação semestral) | verba **calculada**, ocorrência mensal, meses fora do vencimento **desmarcados** | o PJE-Calc, com a base de cada época | **não existe** — a automação só desmarca por data no 13º |
| Parcela periódica de valor fixado na sentença (kit natalino, abono, multa normativa) | verba de valor **informado**, ocorrência mensal, valor só nos meses de vencimento | a sentença já deu o valor | existe e foi validada em execução real |

Meses de vencimento por periodicidade (ponto de partida; a sentença ou a norma coletiva prevalecem):

| Periodicidade real | Competências ativas |
|---|---|
| semestral | junho e dezembro (ou os meses fixados) |
| trimestral | a cada três meses a partir do primeiro vencimento |
| anual fora de dezembro | o mês de vencimento de cada ano |
| mês específico | só aquele mês (período da verba = o mês) |
| semanal | todos os meses; quantidade = semanas do mês ou cartão de ponto |
| diária ou por jornada | todos os meses; quantidade vinda do cartão de ponto (dias trabalhados) |

Para a forma calculada é preciso: marcar na prévia quais competências ficam ativas (campo real da página de ocorrências), a automação desmarcar as demais depois de gerar as ocorrências e conferir na releitura, e a conferência pós-cálculo acusar competência ativa fora do vencimento. **Não verificado no PJE-Calc:** como a liquidação se comporta com meses desmarcados no meio do período de uma verba calculada.

Como o aprendizado alcança essas parcelas:

1. **Perceber.** Na leitura da sentença, a IA marca a periodicidade real de cada parcela, inclusive as que não estão no manual.
2. **Aplicar.** A dinâmica da periodicidade define ocorrência, período e onde vão os valores; a prévia mostra o resultado nos campos reais do PJE-Calc, como hoje.
3. **Aprender.** Quando você corrige uma parcela dessas, a regra é guardada sob a periodicidade (e a família), não sob o nome da verba. Assim uma correção feita numa PLR semestral alcança qualquer outra parcela semestral.
4. **Criar dinâmica nova.** Se aparecer uma periodicidade sem dinâmica, o aplicativo lança pela mais próxima, avisa que é a primeira vez e pede a sua conferência; a correção vira a dinâmica daquela periodicidade.

## 4. Regras sobre o mesmo ponto

A classificação encontrou **65 grupos** de regras que tratam do mesmo ponto, somando 168 regras. Parte é repetição (pode ser fundida); parte pode ser contradição (vai para a sua decisão). Os maiores:

| Família | Ponto | Regras |
|---|---|---|
| historico_salarial | desativar inss em historico base referencial | #108, #109, #124, #137, #157 |
| correcao_juros | ipca-e pre-judicial ipca pos-ajuizamento | #409, #415, #428, #439, #441 |
| historico_salarial / ultima remuneracao | desativar inss no historico ultima remuneracao | #23, #24, #33, #50 |
| honorarios_custas | honorarios sucumbenciais desconto credito reclamante | #53, #61, #74, #87 |
| historico_salarial | inss historico referencia nao tributavel | #178, #188, #199, #208 |
| historico_salarial | nomenclatura da parcela fixa no historico | #360, #364, #391, #398 |
| duracao_do_trabalho / horas extras noturnas | base de calculo horas extras noturnas oj97 | #403, #413, #424, #435 |
| fgts / fgts parcelas trct mes rescisao | fgts parcelas trct mes rescisao historico salarial | #410, #416, #423, #433 |
| pos_contratuais | reflexos do limbo em 13º e ferias rescisorios | #448, #455, #461, #471 |
| correcao_juros | correcao hibrida ipca-e pre-judicial ipca judicial | #450, #456, #469, #482 |
| fgts | deducao duplicada depositos fgts fora da previa | #451, #457, #468, #479 |
| ferias | remover historico vinculado ao usar maior remuneracao ferias | #126, #130, #159 |
| honorarios_custas | configuracao honorarios sucumbencia reclamado | #168, #174, #196 |
| historico_salarial | desmarcar encargos historico salario base referencia | #272, #279, #290 |
| ferias | base composta com adicional pago total | #311, #320, #326 |

O agrupamento é por semelhança do assunto atribuído pela IA; pode ter juntado regras que não são a mesma e deixado de juntar outras. Precisa de conferência antes de qualquer fusão.

## 5. Salvaguardas

- **Subida de nível com evidência.** Uma regra só passa de verba para família quando a mesma lição aparecer em duas verbas da família, ou quando você aprovar.
- **Condição continua valendo.** A classificação decide o que é *considerado*; a conferência das condições, caso a caso, continua decidindo o que é *aplicado*.
- **Reversível.** A classificação seria um dado a mais em cada regra; a seleção atual pelo nome continua disponível como reserva.
- **Regra do caso.** 21 regras foram marcadas como reprodução de um valor ou nome do caso de origem; são candidatas a arquivamento.

## 6. Limites desta proposta

- A classificação foi feita pela IA em uma passada, sem revisão humana. Não medi a taxa de erro.
- Os números de famílias e grupos mudam se a lista de famílias mudar.
- Não testei o efeito na extração: quantas regras a mais ou a menos chegariam a cada cálculo.

