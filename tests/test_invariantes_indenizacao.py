"""Testes de INVARIANTES do bot v2 — descobertas 25/05/2026 via DOM forense.

Cada teste aqui valida que uma proteção crítica está presente em
`modules/playwright_v2.py`. Objetivo: IMPEDIR REGRESSÕES. Se alguém
remover acidentalmente uma proteção, este teste falha.

Os 7 invariantes estão documentados em CLAUDE.md seção
"Invariantes do bot — NÃO REVERTER".
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

# ─── Carregar source do bot v2 ──────────────────────────────────────────────

REPO_ROOT = Path(__file__).resolve().parents[1]
PLAYWRIGHT_V2 = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")


# ─── Invariante 1 — Modal Confirmação Regerar (Ok-handler) ─────────────────


def test_inv1_modal_handler_existe():
    """Helper _regerar_com_modal_confirmacao deve existir e tratar modal Ok."""
    assert "def _regerar_com_modal_confirmacao" in PLAYWRIGHT_V2
    # Marcador INVARIANTE preservado
    assert "INVARIANTE PERMANENTE — NÃO REVERTER" in PLAYWRIGHT_V2, \
        "Marcador INVARIANTE PERMANENTE no _regerar_com_modal_confirmacao removido!"
    # Não usa dialog handler (regressão crítica)
    # NÃO pode existir `page.once("dialog"` ou `page.on("dialog"` para o Regerar
    # (em outros contextos browser dialogs nativos pode ser OK; aqui buscamos
    # próximo ao botão regerarOcorrencias)
    pattern_regerar = re.search(
        r"def _regerar_com_modal_confirmacao.*?(?=\n    def |\Z)",
        PLAYWRIGHT_V2,
        re.DOTALL,
    )
    assert pattern_regerar, "helper não encontrado"
    body = pattern_regerar.group(0)
    # Excluir linhas de docstring/comentário ANTES de buscar regressões
    code_lines = []
    in_docstring = False
    for line in body.split("\n"):
        stripped = line.lstrip()
        if '"""' in line:
            in_docstring = not in_docstring
            continue
        if in_docstring or stripped.startswith("#"):
            continue
        # Excluir comentário JS dentro de strings JS (// ou /* */)
        if "// " in line or "/* " in line:
            continue
        code_lines.append(line)
    code_body = "\n".join(code_lines)
    assert 'page.once("dialog"' not in code_body and 'page.on("dialog"' not in code_body, \
        "REGRESSÃO: helper voltou a usar dialog handler — modal rich:modalPanel não é dialog!"


def test_inv1_botao_ok_busca():
    """Helper deve buscar botão 'Ok' visível (offsetParent !== null)."""
    assert re.search(r"\/\^Ok\$\/i", PLAYWRIGHT_V2), \
        "Helper deve fazer regex match exato em 'Ok' (case-insensitive)"
    assert "offsetParent !== null" in PLAYWRIGHT_V2, \
        "Verificação de visibilidade do botão Ok deve permanecer"


# ─── Invariante 2 — Matcher EXATO POR TD em linkOcorrencias ────────────────


def test_inv2_match_exato_td_em_link_ocorrencias():
    """linkOcorrencias deve usar match EXATO no td (não tr.textContent.includes)."""
    # Helper deve filtrar linksMain primeiro
    assert "a.linkOcorrencias" in PLAYWRIGHT_V2
    assert ":listaReflexo:" in PLAYWRIGHT_V2  # filter para excluir reflexos
    # Match exato: td.textContent === alvoN (não .includes)
    pattern_inline = re.search(
        r"def _configurar_ocorrencias_informado_inline.*?(?=\n    def |\Z)",
        PLAYWRIGHT_V2,
        re.DOTALL,
    )
    assert pattern_inline, "_configurar_ocorrencias_informado_inline não encontrado"
    body = pattern_inline.group(0)
    # CRITÉRIO: deve haver `=== alvoN` (igualdade exata)
    assert "=== alvoN" in body, \
        "REGRESSÃO: matcher deve usar igualdade exata (=== alvoN), " \
        "não substring (.includes)"


def test_inv2_nao_usa_tr_textcontent_includes_para_match():
    """Bug histórico: tr.textContent.includes(alvo) casava TR de layout outermost."""
    # NÃO pode haver match de tr.textContent.includes próximo ao linkOcorrencias
    # Buscamos especificamente o anti-padrão dentro de _configurar_ocorrencias_informado_inline
    pattern_inline = re.search(
        r"def _configurar_ocorrencias_informado_inline.*?(?=\n    def |\Z)",
        PLAYWRIGHT_V2,
        re.DOTALL,
    )
    body = pattern_inline.group(0)
    # Tolerar dentro de comentário (descrevendo o bug histórico)
    # Linhas sem comentário Python e sem comentário JS:
    code_lines = [l for l in body.split("\n")
                  if not l.lstrip().startswith("#")
                  and "// " not in l
                  and "/* " not in l]
    code_body = "\n".join(code_lines)
    assert "tr.textContent.includes" not in code_body, \
        "REGRESSÃO: matcher voltou a usar tr.textContent.includes — " \
        "vai casar TR outermost com sidebar + main"


# ─── Invariante 3 — Native Playwright click em linkOcorrencias ─────────────


def test_inv3_native_click_via_playwright_locator():
    """linkOcorrencias deve usar self._page.locator(...).click(force=True) — Strategy B."""
    pattern_inline = re.search(
        r"def _configurar_ocorrencias_informado_inline.*?(?=\n    def |\Z)",
        PLAYWRIGHT_V2,
        re.DOTALL,
    )
    body = pattern_inline.group(0)
    # Deve haver chamada Playwright nativa
    assert ".click(force=True)" in body, \
        "REGRESSÃO: Strategy B (native click force=True) ausente"


# ─── Invariante 4 — Regerar após cada save (parâmetro OU ocorrência) ───────


def test_inv4_regerar_pos_parametros_existe():
    """Após save de parâmetros de verba: Regerar."""
    assert "Regerar pós-parâmetros" in PLAYWRIGHT_V2
    assert "_regerar_com_modal_confirmacao" in PLAYWRIGHT_V2


def test_inv4_regerar_pos_ocorrencias_existe():
    """Após save de ocorrências de verba: Regerar."""
    assert "Regerar pós-ocorrências" in PLAYWRIGHT_V2


# ─── Invariante 5 — Cascade A→B→C→D em linkOcorrencias ─────────────────────


def test_inv5_cascade_4_strategies_em_linkocorrencias():
    """4 strategies de click linkOcorrencias devem estar presentes."""
    pattern_inline = re.search(
        r"def _configurar_ocorrencias_informado_inline.*?(?=\n    def |\Z)",
        PLAYWRIGHT_V2,
        re.DOTALL,
    )
    body = pattern_inline.group(0)
    # Os 4 mecanismos devem estar:
    # A onclick-exec, B native, C jsfcljs, D form.submit
    assert 'onclick-exec' in body.lower() or "onclick exec" in body.lower() or "Function('event'" in body, \
        "Strategy A (onclick-exec) ausente"
    assert ".click(force=True)" in body, \
        "Strategy B (native click) ausente"
    assert "jsfcljs" in body, \
        "Strategy C (jsfcljs) ausente"
    assert "f.submit()" in body, \
        "Strategy D (form.submit) ausente"
    # Iteração explícita das strategies
    assert re.search(r'\["A".*"B".*"C".*"D"\]', body), \
        "Loop de strategies A→B→C→D ausente"


# ─── Invariante 6 — Filtro DESLIGAMENTO (desmarcar ocorrências fora período) ─


def test_inv6_filtro_desligamento_existe():
    """Filtro DESLIGAMENTO: desmarcar ativo=true exceto última row."""
    assert "FILTRO DESLIGAMENTO" in PLAYWRIGHT_V2
    pattern_inline = re.search(
        r"def _configurar_ocorrencias_informado_inline.*?(?=\n    def |\Z)",
        PLAYWRIGHT_V2,
        re.DOTALL,
    )
    body = pattern_inline.group(0)
    # Deve desmarcar checkboxes :ativo de listagem
    assert ":listagem:" in body and ":ativo" in body
    # Para DESLIGAMENTO, distribuir valor em [0, 0, ..., valor_total] (última)
    assert "[0.0] * (n - 1) + [valor_total]" in body, \
        "REGRESSÃO: distribuição DESLIGAMENTO deve ter valor na ÚLTIMA row"


# ─── Invariante 7 — Forensic DOM dump ──────────────────────────────────────


def test_inv7_dom_dump_em_4_fases():
    """4 fases de dump: pre_click, post_click, pre_recovery, post_recovery."""
    pattern_inline = re.search(
        r"def _configurar_ocorrencias_informado_inline.*?(?=\n    def |\Z)",
        PLAYWRIGHT_V2,
        re.DOTALL,
    )
    body = pattern_inline.group(0)
    for fase in ("pre_click", "post_click", "pre_recovery", "post_recovery"):
        assert f'fase="{fase}"' in body, \
            f"REGRESSÃO: dump fase={fase} removido — investigação futura precisa"


def test_inv7_dump_helper_existe():
    """Helper _dump_dom_indenizacao deve existir."""
    assert "def _dump_dom_indenizacao" in PLAYWRIGHT_V2
    # Deve dumpar para /tmp/pjecalc_snapshots/
    assert "pjecalc_snapshots" in PLAYWRIGHT_V2


# ─── Invariante 8 — Re-routing INFORMADO+DESLIGAMENTO → Manual (MP-1 H3) ─


def test_inv8_reroute_informado_desligamento_para_manual():
    """INFORMADO+DESLIGAMENTO deve ser re-roteada de Expresso para Manual.

    Comprovação test 39 (commit 6c66afe, 25/05/2026): re-routing reduz
    erros de 1 → 0 → PJC exportado pela primeira vez no caso proc. 0000296-85.2026.
    Sem re-routing, alert "param Ocorrência de Pagamento alterado APÓS
    geração" persiste mesmo com modal handler + cascade + filtro DESLIGAMENTO.

    Causa raiz: PJE-Calc grava timestamp de geração no momento do lançamento
    Expresso (ocorrencia_pagamento=MENSAL default). Mudança subsequente
    para DESLIGAMENTO via parametrizar → flag "param alterado APÓS geração".
    Manual flow permite criar com DESLIGAMENTO desde T0.
    """
    # Verifica que existe a lógica de re-routing em fase_verbas
    assert "Re-roteado para Manual" in PLAYWRIGHT_V2, \
        "Log de re-routing INFORMADO+DESLIGAMENTO removido"
    assert "_is_inf_desligamento" in PLAYWRIGHT_V2 or "MP-1 H3" in PLAYWRIGHT_V2, \
        "Detecção INFORMADO+DESLIGAMENTO removida"
    # Verifica que reroute está antes do _lancar_expresso e antes do _lancar_verba_manual
    idx_reroute = PLAYWRIGHT_V2.find("Re-roteado para Manual")
    idx_expresso = PLAYWRIGHT_V2.find("self._lancar_expresso(verbas_expresso)")
    idx_manual = PLAYWRIGHT_V2.find("self._lancar_verba_manual(v)")
    assert 0 < idx_reroute < idx_expresso, \
        "Re-routing deve ocorrer ANTES de _lancar_expresso(verbas_expresso)"
    assert 0 < idx_reroute < idx_manual, \
        "Re-routing deve ocorrer ANTES de _lancar_verba_manual"


# ─── Invariante 9 — Divisor CLT para 13º e Férias+1/3 (no NORMALIZER!) ────


def test_inv9_divisor_clt_no_normalizer():
    """13º SALÁRIO e FÉRIAS + 1/3 SEMPRE divisor=12 (constante CLT).

    Bug histórico (26/05/2026): IA externa gerou divisor.valor=1 para essas
    verbas. PJE-Calc multiplicava cálculo por 12 → erro grave.

    ⚠ FIDELIDADE PRÉVIA↔AUTOMAÇÃO (CLAUDE.md): correção deve estar no
    NORMALIZER (antes da prévia), NÃO no bot. Caso contrário usuário vê
    divisor=1 na prévia e bot aplica 12 sem aviso — quebra fidelidade.

    Defesa em 3 camadas:
    - Camada 1 (prompt externo): IA não gera divisor=1
    - Camada 2 (normalizer): se IA escapar, corrige ANTES da prévia
    - Camada 3 (prompt interno fallback): regra reforçada
    Bot NÃO deve fazer override — apenas aplicar o JSON da prévia.
    """
    # Camada 2: normalizer (PRIMARY — preserva fidelidade prévia↔automação)
    normalizer = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "INVARIANTE CLT" in normalizer, \
        "Normalizer não tem correção CLT divisor=12 para 13º/Férias"
    assert "FÉRIAS + 1/3" in normalizer and "fidelidade prévia↔automação" in normalizer

    # Camada 3 (prompt interno fallback)
    extraction = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "DIVISOR CLT" in extraction or "divisor=OUTRO_VALOR=12" in extraction, \
        "Regra crítica no prompt interno sobre divisor=12 removida"
    assert "constante CLT" in extraction

    # Bot NÃO deve ter override — fidelidade prévia↔automação
    assert "CLT override" not in PLAYWRIGHT_V2, \
        "REGRESSÃO: bot voltou a fazer override CLT. Override deve estar no NORMALIZER, " \
        "não no bot — para preservar fidelidade prévia↔automação (CLAUDE.md)."


def test_inv9_normalizer_behavior_divisor_13o_e_ferias():
    """Teste de COMPORTAMENTO (não só grep): chama normalize_v2_json com
    payload simulando IA enviando divisor=1 e valida que corrige para 12."""
    import sys
    sys.path.insert(0, str(REPO_ROOT))
    from modules.json_normalizer import normalize_v2_json

    cases = [
        ("13º SALÁRIO", "DECIMO_TERCEIRO_SALARIO"),
        ("FÉRIAS + 1/3", "FERIAS"),
    ]
    for nome, caract in cases:
        payload = {
            "verbas_principais": [{
                "nome_pjecalc": nome,
                "expresso_alvo": nome,
                "parametros": {
                    "caracteristica": caract,
                    "valor": "CALCULADO",
                    "formula_calculado": {
                        "base_calculo": {"tipo": "HISTORICO_SALARIAL"},
                        "divisor": {"tipo": "OUTRO_VALOR", "valor": 1},
                        "multiplicador": 1.0,
                        "quantidade": {"tipo": "AVOS"},
                    },
                },
            }],
        }
        out = normalize_v2_json(payload)
        div = out["verbas_principais"][0]["parametros"]["formula_calculado"]["divisor"]
        assert float(div["valor"]) == 12.0, \
            f"Normalizer NÃO corrigiu divisor de '{nome}' para 12 (got {div['valor']})"


def test_inv9_normalizer_nao_toca_divisor_outras_verbas():
    """Normalizer NÃO deve forçar divisor=12 em verbas que NÃO são 13º/Férias."""
    import sys
    sys.path.insert(0, str(REPO_ROOT))
    from modules.json_normalizer import normalize_v2_json
    payload = {
        "verbas_principais": [{
            "nome_pjecalc": "MULTA DO ARTIGO 477 DA CLT",
            "expresso_alvo": "MULTA DO ARTIGO 477 DA CLT",
            "parametros": {
                "valor": "CALCULADO",
                "formula_calculado": {
                    "base_calculo": {"tipo": "MAIOR_REMUNERACAO"},
                    "divisor": {"tipo": "OUTRO_VALOR", "valor": 1},
                    "multiplicador": 1.0,
                    "quantidade": {"tipo": "INFORMADA"},
                },
            },
        }],
    }
    out = normalize_v2_json(payload)
    div = out["verbas_principais"][0]["parametros"]["formula_calculado"]["divisor"]
    assert float(div["valor"]) == 1.0, \
        f"Normalizer TOCOU divisor de MULTA 477 (deveria ser 1, got {div['valor']})"


# ─── Invariante 12 — Cartão de ponto MULTI-PERÍODO ────────────────────────


def test_inv12_cartoes_de_ponto_lista_schema():
    """Schema deve aceitar cartoes_de_ponto: list[CartaoDePonto] (proc. 0000296-85.2026 27/05/2026)."""
    schema_src = (REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py").read_text(encoding="utf-8")
    assert "cartoes_de_ponto:" in schema_src, \
        "Schema não tem campo cartoes_de_ponto (lista)"
    assert "list[CartaoDePonto]" in schema_src, \
        "cartoes_de_ponto não é list[CartaoDePonto]"
    # cartao_de_ponto (singular) mantido por retrocompat
    assert "cartao_de_ponto: Optional[CartaoDePonto]" in schema_src, \
        "cartao_de_ponto singular removido (quebra retrocompat)"


def test_inv12_normalizer_migra_singular_para_lista():
    """Normalizer deve migrar cartao_de_ponto singular → cartoes_de_ponto[1]."""
    import sys
    sys.path.insert(0, str(REPO_ROOT))
    from modules.json_normalizer import normalize_v2_json
    payload = {
        "cartao_de_ponto": {
            "data_inicial": "01/01/2024",
            "data_final": "31/12/2024",
            "preenchimento": "PROGRAMACAO",
            "jornada_padrao": {},
        },
    }
    out = normalize_v2_json(payload)
    assert "cartoes_de_ponto" in out, "Campo cartoes_de_ponto não criado"
    assert isinstance(out["cartoes_de_ponto"], list), "cartoes_de_ponto não é lista"
    assert len(out["cartoes_de_ponto"]) == 1, \
        f"Esperava 1 cartão, recebeu {len(out['cartoes_de_ponto'])}"


def test_inv12_bot_itera_cartoes():
    """Bot deve iterar cartoes_de_ponto via loop com _processar_um_cartao_de_ponto."""
    src = PLAYWRIGHT_V2
    assert "cartoes_de_ponto" in src, "Bot não consome cartoes_de_ponto"
    assert "_processar_um_cartao_de_ponto" in src, \
        "Helper _processar_um_cartao_de_ponto ausente"
    assert "for idx, cp in enumerate(cartoes_validos)" in src or "for cp in cartoes_validos" in src, \
        "Bot não itera cartoes_validos em loop"


def test_inv12_prompt_orienta_multi_periodo():
    """Prompt deve orientar uso de cartoes_de_ponto (lista) p/ multi-período."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "cartoes_de_ponto" in ext, "Prompt não menciona cartoes_de_ponto"
    assert "MULTI-PERÍODO" in ext or "multi-período" in ext.lower(), \
        "Regra multi-período ausente no prompt"


# ─── Invariante 11 — Comentário JG concordância de gênero ─────────────────


def test_inv11_comentarios_jg_formato_canonico():
    """Texto JG deve ser 'parte reclamante/reclamada - NOME, beneficiária'."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "parte reclamante" in ext.lower() or "parte reclamada" in ext.lower(), \
        "Prompt não orienta uso de 'parte reclamante/reclamada'"
    # Aceita qualquer das marcas de regra crítica
    assert any(s in ext for s in [
        "REGRA CRÍTICA DE CONCORDÂNCIA",
        "POLÍTICA — preencha APENAS FATOS",
        "justica_gratuita",
    ]), "Prompt não tem regra explícita JG"
    # Aviso explícito sobre evitar em-dash (Latin-1)
    assert "Latin-1" in ext or "ISO-8859" in ext or "hífen" in ext.lower(), \
        "Prompt não avisa sobre uso de hífen (vs em-dash)"
    # Fix proc. 0000447-51.2026 11/06/2026: o fallback do BOT foi removido (lógica errada —
    # assumia devedor=JG; violava fidelidade prévia↔automação). O formato
    # canônico agora é responsabilidade exclusiva do NORMALIZER.
    norm = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "beneficiária da Justiça" in norm, \
        "Normalizer não tem o texto canônico de suspensão de exigibilidade"
    assert "_build_comentarios_jg" in norm
    # NUNCA usar em-dash — PJE-Calc Latin-1 não suporta U+2014
    assert "pela parte {parte_lower} — " not in norm, \
        "REGRESSÃO: normalizer voltou a usar EM-DASH — PJE-Calc converte para ¿"


def test_inv11_normalizer_converte_legacy():
    """Normalizer deve converter 'pelo Reclamante, beneficiário' → formato novo."""
    import sys
    sys.path.insert(0, str(REPO_ROOT))
    from modules.json_normalizer import normalize_v2_json

    payload = {
        "processo": {
            "reclamante": {"nome": "MARIA SOUZA"},
            "reclamado": {"nome": "EMPRESA LTDA"},
        },
        "parametros_calculo": {
            "comentarios_jg": "Suspensão de exigibilidade dos honorários sucumbenciais devidos pelo Reclamante, beneficiário da Justiça Gratuita (art. 791-A, § 4º, da CLT).",
        },
        "honorarios": [{"tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMANTE"}],
    }
    out = normalize_v2_json(payload)
    novo = out["parametros_calculo"]["comentarios_jg"]
    assert "parte reclamante" in novo, f"Não converteu para 'parte reclamante': {novo}"
    assert "MARIA SOUZA" in novo, f"Nome ausente: {novo}"
    assert "beneficiária" in novo, f"Concordância feminina ausente: {novo}"
    # Idempotência
    out2 = normalize_v2_json(out)
    assert out2["parametros_calculo"]["comentarios_jg"] == novo, "Não é idempotente"


# ─── Invariante 10 — juros_combinacoes multi-fase (ADC 58 + TST E-ED-RR-20407) ─


def test_inv10_juros_combinacoes_schema_existe():
    """Schema v2 deve ter campo `juros_combinacoes: list[FaseJuros]` para
    suportar até N fases de juros (modelo TST 3 fases).
    """
    schema_src = (REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py").read_text(encoding="utf-8")
    assert "class FaseJuros" in schema_src, "Schema FaseJuros não definido"
    assert "juros_combinacoes:" in schema_src, "Campo juros_combinacoes ausente"
    assert "ADC 58" in schema_src and "E-ED-RR-20407" in schema_src, \
        "Motivação jurídica (ADC 58 + TST E-ED-RR-20407) deve estar documentada"


def test_inv10_bot_aplica_juros_combinacoes():
    """Bot deve iterar `juros_combinacoes` e clicar addOutroJuros para cada fase."""
    src = PLAYWRIGHT_V2
    assert "juros_combinacoes" in src, "Bot não consome juros_combinacoes"
    assert "addOutroJuros" in src, "Bot não clica botão '+' addOutroJuros"
    # Loop por fases
    assert "for idx, fase in enumerate(fases_juros)" in src or "for fase in fases_juros" in src, \
        "Bot não itera N fases — pode estar limitado a 1 combinação"


def test_inv10_prompt_orienta_modelo_TST():
    """Prompt interno deve orientar modelo TST E-ED-RR-20407 + Lei 14.905."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "E-ED-RR-20407" in ext, "Prompt interno não cita TST E-ED-RR-20407"
    assert "Lei 14.905" in ext, "Prompt interno não cita Lei 14.905/2024"
    assert "30/08/2024" in ext, "Data de corte Lei 14.905 ausente"
    # 2 casos cobertos (Caso A pós, Caso B antigo)
    assert "Caso A" in ext and "Caso B" in ext, \
        "Prompt não cobre os 2 casos (ajuizamento >=30/08/2024 vs <30/08/2024)"


# ─── Histórico Salarial — consolidação CALCULADO/SALARIO_MINIMO ────────────


def test_inv13_normalizer_consolida_sm_oficial():
    """2+ entradas INFORMADO com valor de SM oficial em períodos contíguos
    são consolidadas em 1 entrada CALCULADO/SALARIO_MINIMO (quantidade=1.0).

    Causa raiz histórica (proc. 0001849-07.2025 28/05/2026): IA gerava "SALARIO MINIMO
    2024" R$ 1.412 + "SALARIO MINIMO 2025" R$ 1.518 como entradas separadas.
    """
    from modules.json_normalizer import normalize_v2_json

    payload = {
        "historico_salarial": [
            {"nome": "SALARIO MINIMO 2024", "parcela": "FIXA",
             "incidencias": {"fgts": True, "cs_inss": True},
             "competencia_inicial": "08/2024", "competencia_final": "12/2024",
             "tipo_valor": "INFORMADO", "valor_brl": 1412.0, "calculado": None},
            {"nome": "SALARIO MINIMO 2025", "parcela": "FIXA",
             "incidencias": {"fgts": True, "cs_inss": True},
             "competencia_inicial": "01/2025", "competencia_final": "08/2025",
             "tipo_valor": "INFORMADO", "valor_brl": 1518.0, "calculado": None},
        ],
        "verbas_principais": [], "honorarios": [], "parametros_calculo": {},
    }
    res = normalize_v2_json(payload)
    hs = res["historico_salarial"]
    assert len(hs) == 1, f"esperava 1 entrada consolidada, got {len(hs)}"
    h = hs[0]
    assert h["tipo_valor"] == "CALCULADO"
    assert h["calculado"]["quantidade_pct"] == 1.0
    assert h["calculado"]["base_referencia"] == "SALARIO_MINIMO"
    assert h["competencia_inicial"] == "08/2024"
    assert h["competencia_final"] == "08/2025"


def test_inv13_normalizer_coerce_quantidade_pct_100_para_1():
    """quantidade_pct=100.0 com base SALARIO_MINIMO é coercido para 1.0.

    Bug histórico: prompt antigo dizia "100.0 = 100%" — PJE-Calc interpretaria
    como 100 salários mínimos (R$ 141.200). Normalizer protege como salvaguarda.
    """
    from modules.json_normalizer import normalize_v2_json

    payload = {
        "historico_salarial": [{
            "nome": "SALARIO", "parcela": "FIXA",
            "incidencias": {"fgts": True, "cs_inss": True},
            "competencia_inicial": "01/2024", "competencia_final": "12/2024",
            "tipo_valor": "CALCULADO", "valor_brl": None,
            "calculado": {"quantidade_pct": 100.0, "base_referencia": "SALARIO_MINIMO"},
        }],
        "verbas_principais": [], "honorarios": [], "parametros_calculo": {},
    }
    res = normalize_v2_json(payload)
    assert res["historico_salarial"][0]["calculado"]["quantidade_pct"] == 1.0


def test_inv13_normalizer_nao_consolida_entradas_mistas():
    """Não consolidar quando há entrada NÃO-SM (ex.: salário negociado fora da tabela)."""
    from modules.json_normalizer import normalize_v2_json

    payload = {
        "historico_salarial": [
            {"nome": "SM 2024", "parcela": "FIXA",
             "incidencias": {"fgts": True, "cs_inss": True},
             "competencia_inicial": "01/2024", "competencia_final": "12/2024",
             "tipo_valor": "INFORMADO", "valor_brl": 1412.0, "calculado": None},
            {"nome": "SALARIO NEGOCIADO", "parcela": "FIXA",
             "incidencias": {"fgts": True, "cs_inss": True},
             "competencia_inicial": "01/2025", "competencia_final": "12/2025",
             "tipo_valor": "INFORMADO", "valor_brl": 3500.0, "calculado": None},
        ],
        "verbas_principais": [], "honorarios": [], "parametros_calculo": {},
    }
    res = normalize_v2_json(payload)
    assert len(res["historico_salarial"]) == 2, "deve preservar entradas mistas"


def test_inv14_normalizer_anula_cartao_stub_vazio():
    """cartão {ocorrencias_override:[], preenchimento:'LIVRE'} sem datas → null.

    Bug recorrente (proc. 0000533-22.2026 01/06/2026, e proc. 0001849-07.2025 antes): IA emite stub vazio
    sem data_inicial/data_final → Pydantic rejeita em /confirmar → 422.
    Normalizer deve anular ANTES da prévia (fidelidade prévia↔automação).
    """
    from modules.json_normalizer import normalize_v2_json
    # Caso 1: stub clássico LIVRE
    res1 = normalize_v2_json({
        "cartao_de_ponto": {"ocorrencias_override": [], "preenchimento": "LIVRE"},
        "cartoes_de_ponto": [],
        "verbas_principais": [], "honorarios": [], "parametros_calculo": {},
    })
    assert res1.get("cartao_de_ponto") is None
    assert res1.get("cartoes_de_ponto") == []
    # Caso 2: lista com stub vazio
    res2 = normalize_v2_json({
        "cartoes_de_ponto": [{"ocorrencias_override": [], "preenchimento": "PROGRAMACAO"}],
        "verbas_principais": [], "honorarios": [], "parametros_calculo": {},
    })
    assert res2.get("cartoes_de_ponto") == []
    # Caso 3: cartão REAL com data deve ser preservado
    real = {
        "data_inicial": "01/01/2024", "data_final": "31/12/2024",
        "preenchimento": "PROGRAMACAO",
        "programacao_semanal": {"segunda": {"turnos": [{"entrada":"08:00","saida":"17:00"}]}},
    }
    res3 = normalize_v2_json({
        "cartao_de_ponto": real,
        "cartoes_de_ponto": [],
        "verbas_principais": [], "honorarios": [], "parametros_calculo": {},
    })
    cp_res = res3.get("cartao_de_ponto") or (res3.get("cartoes_de_ponto") or [None])[0]
    assert cp_res is not None, "cartão real foi indevidamente anulado"
    assert cp_res.get("data_inicial") == "01/01/2024"


def test_inv14_prompt_orienta_cartao_null_sem_jornada():
    """Prompt interno + externo devem ter regra explícita 'NÃO emitir stub vazio'."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "NUNCA emitir stub" in ext
    assert "SEM cartão: emitir EXATAMENTE" in ext or "EXATAMENTE `null`" in ext


def test_inv15_normalizer_consolida_historico_arbitrario_em_evolucao():
    """N entradas adjacentes mesma componente + contíguas → 1 entrada com evolucao.

    Causa raiz (proc. 0000533-22.2026 01/06/2026): IA emitia 5 entradas "SALÁRIO ABRIL/2021",
    "SALÁRIO MAIO-JUN/2021", "SALÁRIO JUL/2021-SET/2022" etc. — todas o mesmo
    componente "SALÁRIO" com valores diferentes. Schema com `evolucao` resolve.
    """
    from modules.json_normalizer import normalize_v2_json

    payload = {
        "historico_salarial": [
            {"nome":"SALÁRIO ABRIL/2021","parcela":"FIXA","incidencias":{"fgts":True,"cs_inss":True},
             "competencia_inicial":"04/2021","competencia_final":"04/2021",
             "tipo_valor":"INFORMADO","valor_brl":2577.20,"calculado":None},
            {"nome":"SALÁRIO MAIO-JUN/2021","parcela":"FIXA","incidencias":{"fgts":True,"cs_inss":True},
             "competencia_inicial":"05/2021","competencia_final":"06/2021",
             "tipo_valor":"INFORMADO","valor_brl":2650.31,"calculado":None},
            {"nome":"SALÁRIO JUL/2021-SET/2022","parcela":"FIXA","incidencias":{"fgts":True,"cs_inss":True},
             "competencia_inicial":"07/2021","competencia_final":"09/2022",
             "tipo_valor":"INFORMADO","valor_brl":2928.0,"calculado":None},
        ],
        "verbas_principais":[], "honorarios":[], "parametros_calculo":{},
    }
    res = normalize_v2_json(payload)
    hs = res["historico_salarial"]
    assert len(hs) == 1, f"esperava 1 entrada consolidada, got {len(hs)}"
    h = hs[0]
    assert h["nome"] == "SALÁRIO"
    assert h["competencia_inicial"] == "04/2021"
    assert h["competencia_final"] == "09/2022"
    assert len(h["evolucao"]) == 3
    assert h["evolucao"][0]["valor_brl"] == 2577.20
    assert h["evolucao"][2]["valor_brl"] == 2928.0


def test_inv15_normalizer_preserva_componentes_diferentes():
    """Componentes DIFERENTES (salário base + adicional) NÃO devem consolidar."""
    from modules.json_normalizer import normalize_v2_json
    payload = {
        "historico_salarial":[
            {"nome":"SALÁRIO BASE","parcela":"FIXA","incidencias":{"fgts":True,"cs_inss":True},
             "competencia_inicial":"01/2024","competencia_final":"12/2024",
             "tipo_valor":"INFORMADO","valor_brl":3000.0,"calculado":None},
            {"nome":"ADICIONAL DE PERICULOSIDADE","parcela":"FIXA","incidencias":{"fgts":True,"cs_inss":True},
             "competencia_inicial":"01/2024","competencia_final":"12/2024",
             "tipo_valor":"INFORMADO","valor_brl":900.0,"calculado":None},
        ],
        "verbas_principais":[], "honorarios":[], "parametros_calculo":{},
    }
    res = normalize_v2_json(payload)
    assert len(res["historico_salarial"]) == 2


def test_inv15_normalizer_nao_consolida_periodos_com_gap():
    """Entradas com mesmo nome canônico mas períodos NÃO-contíguos não consolidam."""
    from modules.json_normalizer import normalize_v2_json
    payload = {
        "historico_salarial":[
            {"nome":"SALÁRIO 2021","parcela":"FIXA","incidencias":{"fgts":True,"cs_inss":True},
             "competencia_inicial":"01/2021","competencia_final":"03/2021",
             "tipo_valor":"INFORMADO","valor_brl":2500.0,"calculado":None},
            # GAP de meses entre 03/2021 e 06/2022
            {"nome":"SALÁRIO 2022","parcela":"FIXA","incidencias":{"fgts":True,"cs_inss":True},
             "competencia_inicial":"06/2022","competencia_final":"12/2022",
             "tipo_valor":"INFORMADO","valor_brl":2700.0,"calculado":None},
        ],
        "verbas_principais":[], "honorarios":[], "parametros_calculo":{},
    }
    res = normalize_v2_json(payload)
    assert len(res["historico_salarial"]) == 2, "gap em períodos deve impedir consolidação"


def test_inv15_bot_aplica_evolucao_nas_ocorrencias():
    """#80-L (0000712-53, 27/06/2026): a evolução de valores de UM histórico
    salarial é aplicada às OCORRÊNCIAS mensais (1 histórico só), NÃO mais
    expandida em N históricos separados (bug: 'REMUNERACAO MENSAL' com 31 steps
    virava 31 históricos poluindo a listagem). O PJE-Calc suporta valores
    mensais distintos dentro de um único histórico (listagemMC editável).
    Fix: fase_historico_salarial itera os históricos da prévia DIRETO (sem
    _expandir_evolucao_historico) e, após 'Gerar Ocorrências', chama
    _aplicar_evolucao_ocorrencias_historico p/ editar o valor de cada mês."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # helper que aplica a evolução nas ocorrências mensais existe e é chamado
    assert "def _aplicar_evolucao_ocorrencias_historico" in pw
    assert "_aplicar_evolucao_ocorrencias_historico(hist)" in pw
    # a fase NÃO expande mais em N históricos (itera a prévia direto)
    fase = pw[pw.find("def fase_historico_salarial"):
              pw.find("def fase_historico_salarial") + 1500]
    assert "historicos_para_processar = list(self.previa.historico_salarial)" in fase, (
        "fase_historico_salarial deve iterar a prévia direto (sem expandir em N históricos)"
    )
    assert "_expandir_evolucao_historico(" not in fase, (
        "fase_historico_salarial NÃO deve mais chamar _expandir_evolucao_historico"
    )


def test_inv16_reroute_inf_desligamento_lista_excecoes():
    """Re-rotagem MP-1 H3 é SELETIVA: verbas Expresso cujo default é
    DESLIGAMENTO (Multa 477, Saldo Salário, Aviso Prévio) NÃO devem ser
    re-roteadas para Manual — funcionam direto pelo Expresso.

    Bug histórico (proc. 0000533-22.2026 02/06/2026): regra original re-roteava TODO
    INFORMADO+DESLIGAMENTO, causando falha no Manual flow para Multa 477
    (form não renderizava em tempo, verba salva vazia, PJC sem multa).
    """
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # Lista de exceções DEVE existir e conter Multa 477 / Saldo / Aviso
    assert "_VERBAS_EXPRESSO_DEFAULT_DESLIGAMENTO" in pw
    assert "MULTA DO ARTIGO 477 DA CLT" in pw
    assert "SALDO DE SAL" in pw  # SALDO DE SALÁRIO (com ou sem acento)
    assert "AVISO PR" in pw  # AVISO PRÉVIO
    # E a função _is_inf_desligamento deve consultar essa lista
    idx_func = pw.find("def _is_inf_desligamento")
    assert idx_func > 0
    # Após a definição da função, deve haver uso da lista para excluir
    func_block = pw[idx_func:idx_func + 1500]
    assert "_VERBAS_EXPRESSO_DEFAULT_DESLIGAMENTO" in func_block


def test_inv16_lancar_verba_manual_aguarda_form_visivel():
    """_lancar_verba_manual DEVE aguardar form visível antes de preencher.

    Bug histórico (proc. 0000533-22.2026 02/06/2026): após `click incluir` + `_aguardar_ajax`,
    o bot tentava preencher radios INSTANTANEAMENTE. O form Manual ainda não
    estava renderizado → todos os radios falhavam silenciosamente → verba
    salva vazia. Fix: wait_for_selector('input[id$=":descricao"]') por 15s.
    """
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    idx = pw.find("def _lancar_verba_manual")
    assert idx > 0
    func = pw[idx:idx + 3500]
    # DEVE haver wait_for_selector com descricao + state=visible
    assert "wait_for_selector" in func
    assert "descricao" in func
    assert "state=\"visible\"" in func or "state='visible'" in func
    # Timeout adequado (≥15s para JSF carregar form sob Seam EPC carregado)
    assert "timeout=15000" in func or "timeout=20000" in func
    # Defesa adicional: se form não abrir, deve PULAR (não salvar vazio)
    assert "Pulando" in func or "skip" in func.lower() or "return" in func


def test_inv17_normalizer_corrige_caso_a_para_b_quando_cruza_30_08_2024():
    """Cálculo que CRUZA 30/08/2024 (data-corte Lei 14.905) deve ser Caso B.

    Bug histórico (proc. 0000533-22.2026 02/06/2026): IA gerou Caso A (sem combinações,
    IPCA + TAXA_LEGAL) para cálculo com data_inicio_calculo=14/04/2021
    e data_ajuizamento=14/04/2026 — cruza 30/08/2024. Period 04/2021-08/2024
    teria IPCA + TAXA_LEGAL quando deveria ser IPCAE + SELIC pré-Lei.
    """
    from modules.json_normalizer import normalize_v2_json
    payload = {
        "parametros_calculo": {
            "data_admissao": "07/12/2016",
            "data_demissao": "01/09/2024",
            "data_ajuizamento": "14/04/2026",
            "data_inicio_calculo": "14/04/2021",
            "data_termino_calculo": "22/10/2024",
        },
        "correcao_juros_multa": {
            "indice_trabalhista": "IPCA",         # IA emitiu Caso A
            "combinar_outro_indice": False,
            "indice_combinado": None,
            "data_inicio_combinacao": None,
            "juros": "TAXA_LEGAL",
            "aplicar_juros_fase_pre_judicial": True,
            "juros_combinacoes": [],
        },
        "historico_salarial": [], "verbas_principais": [], "honorarios": [],
    }
    res = normalize_v2_json(payload)
    cjm = res["correcao_juros_multa"]
    # Após normalizer, DEVE virar Caso B
    assert cjm["indice_trabalhista"] == "IPCAE", f"esperava IPCAE, got {cjm['indice_trabalhista']}"
    assert cjm["combinar_outro_indice"] is True
    assert cjm["indice_combinado"] == "IPCA"
    assert cjm["data_inicio_combinacao"] == "30/08/2024"
    # Modelo TST (fix proc. 0000183-68.2025 10/06/2026, supersede 587f862): fase 1 = TRD
    # (art. 39 caput Lei 8.177 — pré-judicial) + combinação TAXA_LEGAL a
    # partir do AJUIZAMENTO. Com fase 1 TRD a combinação NÃO é redundante
    # (PJE-Calc não a converte para SEM_JUROS — comprovado no PJC proc. 0000183-68.2025).
    assert cjm["juros"] == "TRD_SIMPLES"
    assert cjm["aplicar_juros_fase_pre_judicial"] is True
    combs = cjm.get("juros_combinacoes") or []
    assert len(combs) == 1
    assert combs[0]["tabela"] == "TAXA_LEGAL"
    assert combs[0]["data_inicio"] == "14/04/2026"


def test_inv17_normalizer_caso_b_com_ajuizamento_pre_corte_tem_2_fases():
    """Caso B com ajuizamento ANTERIOR a 30/08/2024 deve ter 2 fases:
    SELIC (do ajuizamento até 29/08/2024) + TAXA_LEGAL (pós-30/08/2024).

    Cenário: contrato com pensão vitalícia ou aviso prévio projetando o
    cálculo até depois de 30/08/2024 (cruza o corte) — ajuizamento ainda
    antes da Lei 14.905.
    """
    from modules.json_normalizer import normalize_v2_json
    # Cenário realista: ação ajuizada DURANTE contrato (antes da Lei 14.905),
    # mas demissão posterior a 30/08/2024 → cálculo cruza corte.
    payload = {
        "parametros_calculo": {
            "data_admissao": "01/03/2018",
            "data_demissao": "01/06/2025",
            "data_ajuizamento": "01/03/2023",   # PRÉ-30/08/2024
            "data_inicio_calculo": "01/03/2018",
            "data_termino_calculo": "01/06/2025",   # PÓS-corte (cruza)
        },
        "correcao_juros_multa": {
            "indice_trabalhista": "IPCA",
            "combinar_outro_indice": False,
            "juros": "TAXA_LEGAL",
            "juros_combinacoes": [],
        },
        "historico_salarial": [], "verbas_principais": [], "honorarios": [],
    }
    res = normalize_v2_json(payload)
    cjm = res["correcao_juros_multa"]
    combs = cjm.get("juros_combinacoes") or []
    # Espera 2 fases: SELIC pós-ajuizamento + TAXA_LEGAL pós-30/08/2024
    assert len(combs) == 2
    fase_selic = next((c for c in combs if c.get("tabela") == "SELIC"), None)
    fase_legal = next((c for c in combs if c.get("tabela") == "TAXA_LEGAL"), None)
    assert fase_selic is not None and fase_selic["data_inicio"] == "01/03/2023"
    assert fase_legal is not None and fase_legal["data_inicio"] == "30/08/2024"
    # Fase 1 (pré-judicial) = TRD (fix proc. 0000183-68.2025 10/06/2026)
    assert cjm["juros"] == "TRD_SIMPLES"


def test_inv17_normalizer_preserva_caso_a_quando_tudo_pos_30_08_2024():
    """Cálculo TODO pós-30/08/2024: correção Caso A preservada (IPCA direto);
    juros normalizados para o modelo TST (TRD_SIMPLES + TAXA_LEGAL@ajuizamento)."""
    from modules.json_normalizer import normalize_v2_json
    payload = {
        "parametros_calculo": {
            "data_admissao": "10/04/2025",
            "data_demissao": "01/12/2025",
            "data_ajuizamento": "04/03/2026",
            "data_inicio_calculo": "10/04/2025",   # > 30/08/2024 ✓
            "data_termino_calculo": "01/12/2025",
        },
        "correcao_juros_multa": {
            "indice_trabalhista": "IPCA",
            "combinar_outro_indice": False,
            "juros": "TAXA_LEGAL",
            "juros_combinacoes": [],
        },
        "historico_salarial": [], "verbas_principais": [], "honorarios": [],
    }
    res = normalize_v2_json(payload)
    cjm = res["correcao_juros_multa"]
    # Caso A: CORREÇÃO preservada (IPCA direto, sem combinação de índice)
    assert cjm["indice_trabalhista"] == "IPCA"
    assert cjm["combinar_outro_indice"] is False
    # JUROS (fix proc. 0000183-68.2025 10/06/2026): fase 1 TRD_SIMPLES + TAXA_LEGAL a partir
    # do ajuizamento — TAXA_LEGAL "seca" na fase 1 aplicaria taxa legal desde
    # o VENCIMENTO (fase pré-judicial), majorando juros indevidamente.
    assert cjm["juros"] == "TRD_SIMPLES"
    combs = cjm.get("juros_combinacoes") or []
    assert len(combs) == 1
    assert combs[0]["tabela"] == "TAXA_LEGAL"
    assert combs[0]["data_inicio"] == "04/03/2026"


def test_inv17_prompt_orienta_verificar_ambas_condicoes():
    """Prompt interno deve enfatizar que Caso A exige AMBAS as condições simultaneamente."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    # Aviso explícito da verificação dupla
    assert "AMBAS" in ext and "simultaneamente" in ext
    # Erro recorrente documentado
    assert "ERRO RECORRENTE" in ext
    # Exemplo concreto proc. 0000533-22.2026
    assert "0000533-22" in ext


def test_inv13_extraction_explica_quantidade_pct_como_multiplicador():
    """Prompt interno deve explicar quantidade_pct como MULTIPLICADOR (1.0=100%),
    NÃO como percentual 0–100 (100.0=100%). Evita interpretação errada como 100× SM.
    """
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "MULTIPLICADOR" in ext
    assert "1.0` = 100%" in ext or "1.0 = 100%" in ext
    assert "NUNCA emitir 100.0" in ext
    # E exemplo correto está com 1.0 (não 100.0)
    assert '"quantidade_pct": 1.0' in ext


# ─── Marker: regressão de mudança Sobrescrever pós-params ──────────────────


def test_marker_sobrescrever_pos_params_condicional_periodo_curto():
    """Evolução da regra (fix proc. 0000183-68.2025 10/06/2026, SALÁRIO RETIDO):

    - 312839e (revertido ac0c712): Sobrescrever UNIVERSAL pós-params →
      listagem vazia mid-loop. NÃO repetir o modo universal.
    - Fix atual: Sobrescrever CONDICIONAL — somente quando
      (a) o período da verba é subconjunto ESTRITO do cálculo
          (_verba_periodo_curto) E
      (b) nenhuma ocorrência foi editada ainda (_ocorrencias_editadas False —
          Regerar é global e apagaria valorDevido de verbas INFORMADO), com
      (c) re-anchor da listagem pós-Sobrescrever (salvaguarda contra a
          regressão "listagem vazia mid-loop" do 312839e).
    """
    assert "_verba_periodo_curto" in PLAYWRIGHT_V2
    assert "_ocorrencias_editadas" in PLAYWRIGHT_V2
    # Condicional aplicado no Regerar pós-parâmetros
    assert "self._verba_periodo_curto(v)" in PLAYWRIGHT_V2
    assert 'not getattr(self, "_ocorrencias_editadas", False)' in PLAYWRIGHT_V2
    # Salvaguarda re-anchor pós-Sobrescrever documentando 312839e
    assert "312839e" in PLAYWRIGHT_V2
    assert "_regerar_com_modal_confirmacao" in PLAYWRIGHT_V2


# ─── INV-18: alias valor_mensal → valor (QuantidadeVerba) ───────────────────


def test_inv18_quantidade_aceita_valor_mensal_como_alias():
    """Bug proc. 0000183-68.2025 (10/06/2026): prompt ensinava `valor_mensal`, schema só lia
    `valor` (default 1.0) → quantidade 20 do SALDO DE SALÁRIO virou 1
    silenciosamente (R$ 1.614,79 → R$ 53,83 na liquidação).
    """
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location(
        "pyd_models", str(REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py")
    )
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    q = mod.QuantidadeVerba.model_validate(
        {"tipo": "INFORMADA", "valor_mensal": 20.0, "proporcionalizar": False}
    )
    assert q.valor == 20.0, f"valor_mensal=20 deve mapear para valor=20, got {q.valor}"
    # `valor` explícito tem precedência sobre o alias
    q2 = mod.QuantidadeVerba.model_validate(
        {"tipo": "INFORMADA", "valor": 5.0, "valor_mensal": 20.0}
    )
    assert q2.valor == 5.0


def test_inv18_prompt_usa_campo_valor_canonico():
    """Exemplos do prompt devem usar `valor` (canônico), não `valor_mensal`,
    em quantidade INFORMADA."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert '"quantidade": {"tipo": "INFORMADA", "valor_mensal"' not in ext
    assert 'preencher `valor`' in ext


# ─── INV-19: template prévia usa campos CANÔNICOS de juros ──────────────────


def test_inv19_template_previa_campos_canonicos_juros():
    """Bug proc. 0000183-68.2025 (10/06/2026): template gravava juros em campos-alias
    (juros_mora, aplicar_juros_pre_judicial, segundo_indice...) que o bot
    NÃO lê → edições do usuário na prévia eram ignoradas pela automação.
    """
    tpl = (REPO_ROOT / "templates" / "previa_v2.html").read_text(encoding="utf-8")
    # Canônicos presentes
    assert 'data-campo="correcao_juros_multa.juros"' in tpl
    assert 'data-campo="correcao_juros_multa.aplicar_juros_fase_pre_judicial"' in tpl
    assert 'data-campo="correcao_juros_multa.indice_combinado"' in tpl
    assert 'data-campo="correcao_juros_multa.data_inicio_combinacao"' in tpl
    assert 'data-campo="correcao_juros_multa.combinar_outro_indice"' in tpl
    # Aliases proibidos como data-campo
    assert 'data-campo="correcao_juros_multa.juros_mora"' not in tpl
    assert 'data-campo="correcao_juros_multa.aplicar_juros_pre_judicial"' not in tpl
    assert 'data-campo="correcao_juros_multa.segundo_indice"' not in tpl
    assert 'data-campo="correcao_juros_multa.combinar_a_partir_de"' not in tpl
    # base_juros_verbas com values do schema (não VERBAS_MENOS_CS)
    assert 'value="VERBA_INSS"' in tpl
    assert 'value="VERBAS_MENOS_CS"' not in tpl
    # Sync canônico juros_combinacoes presente
    assert "sincronizarJurosCombinacoes" in tpl


# ─── INV-20: modelo TST de juros (TRD fase 1) no prompt e no bot ────────────


def test_inv20_prompt_juros_trd_fase1_taxa_legal_ajuizamento():
    """Fix proc. 0000183-68.2025 (10/06/2026, supersede 587f862): fase 1 (pré-judicial) =
    TRD_SIMPLES (art. 39 caput Lei 8.177); TAXA_LEGAL entra como combinação
    a partir do AJUIZAMENTO. TAXA_LEGAL 'seca' na fase 1 aplicava taxa legal
    desde o vencimento — juros majorados indevidamente.
    """
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "TRD_SIMPLES" in ext
    assert 'NUNCA `TAXA_LEGAL` na fase 1' in ext
    # Exemplo Caso A com combinação TAXA_LEGAL@ajuizamento
    assert '"juros": "TRD_SIMPLES"' in ext


def test_inv20_bot_mapeia_trd_simples():
    """_JUROS_MAP do bot deve mapear TRD_SIMPLES/TRD_COMPOSTOS/SEM_JUROS
    (enum DOM confirmado via PJC proc. 0000183-68.2025: <juros>TRD_SIMPLES</juros>)."""
    assert '"TRD_SIMPLES": "TRD_SIMPLES"' in PLAYWRIGHT_V2
    assert '"TRD_COMPOSTOS": "TRD_COMPOSTOS"' in PLAYWRIGHT_V2
    assert '"SEM_JUROS": "SEM_JUROS"' in PLAYWRIGHT_V2


# ─── INV-21: fração deferida limita o período da verba (13º) ────────────────


def test_inv21_prompt_fracao_deferida_limita_periodo():
    """Bug proc. 0000183-68.2025 (10/06/2026): sentença deferiu APENAS 2/12 de 13º/2025
    (R$ 403,70); IA emitiu período do contrato inteiro → PJE-Calc liquidou
    7/12+12/12+2/12 = R$ 4.238,83 (R$ 3.835,13 a maior que o título)."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "FRAÇÃO DEFERIDA" in ext
    assert "MENOR período que gera exatamente os avos" in ext
    assert "0000183-68" in ext


# ─── INV-22..25: fixes do caso proc. 0000447-51.2026 (0000447-51, 11/06/2026) ─────────────


def test_inv22_bot_sem_fallback_jg_auto_detectado():
    """Bug proc. 0000447-51.2026: fallback 'JG auto-detectado' assumia que o DEVEDOR dos
    sucumbenciais era beneficiário da JG (sem consultar justica_gratuita) →
    comentário 'parte reclamado ... beneficiária da JG' sem deferimento.
    O bot deve aplicar APENAS pc.comentarios_jg da prévia (síntese é do
    normalizer — fidelidade prévia↔automação)."""
    assert "JG auto-detectado" not in PLAYWRIGHT_V2
    # Invariante documentado no lugar do fallback
    assert "comentarios_jg=None na prévia significa" in PLAYWRIGHT_V2


def test_inv23_combinacoes_fase13_verificadas_contra_listagem():
    """Bug proc. 0000447-51.2026: log '✓ click add' mas bean recebia o DEFAULT do select
    (combinação juros persistida como SEM_JUROS; combinação de índice nem
    criada). Fase 13 deve usar _add_combinacao_verificada: data primeiro,
    select por último, verificação da dataTable renderizada + retry."""
    assert "_add_combinacao_verificada" in PLAYWRIGHT_V2
    assert "listagemJurosCombinados" in PLAYWRIGHT_V2
    assert "listagemIndicesCombinados" in PLAYWRIGHT_V2
    # O fluxo antigo (add sem verificação) não pode voltar
    assert PLAYWRIGHT_V2.count("self._clicar(\"addOutroJuros\")") <= 1
    assert "Sem Juros" in PLAYWRIGHT_V2  # remoção de linhas erradas


def test_inv24_base_juros_map_enum_real():
    """Bug proc. 0000447-51.2026: _BASE_JUROS_MAP mapeava para 'VERBA'/'VERBA_MENOS_CS' —
    values INEXISTENTES (timeout 30s). Enum real (BaseDeJurosDasVerbasEnum
    do JAR): VERBAS | VERBA_INSS | VERBA_INSS_PP."""
    assert '"VERBAS": "VERBAS"' in PLAYWRIGHT_V2
    assert '"VERBA_INSS": "VERBA_INSS"' in PLAYWRIGHT_V2
    assert '"VERBA_INSS_PP": "VERBA_INSS_PP"' in PLAYWRIGHT_V2
    assert '"VERBAS": "VERBA",' not in PLAYWRIGHT_V2


def test_inv25_normalizer_multa_467_vira_reflexos():
    """Bug proc. 0000447-51.2026: IA emitiu MULTA 467 como verba principal autônoma
    (expresso_alvo=MULTA 477 + mult 0.5) → Expresso não criou, reflexos
    todos inativos, multa FALTOU. Normalizer converte em reflexos
    checkbox_painel + fgts.multa_artigo_467=true."""
    from modules.json_normalizer import normalize_v2_json
    payload = {
        "verbas_principais": [
            {"id": "v01", "nome_pjecalc": "SALDO DE SALÁRIO",
             "expresso_alvo": "SALDO DE SALÁRIO", "reflexos": []},
            {"id": "v05", "nome_pjecalc": "MULTA DO ARTIGO 467 DA CLT",
             "expresso_alvo": "MULTA DO ARTIGO 477 DA CLT", "reflexos": []},
            {"id": "v06", "nome_pjecalc": "MULTA DO ARTIGO 477 DA CLT",
             "expresso_alvo": "MULTA DO ARTIGO 477 DA CLT", "reflexos": []},
        ],
        "fgts": {"multa_artigo_467": False},
        "historico_salarial": [], "honorarios": [],
    }
    res = normalize_v2_json(payload)
    nomes = [v["nome_pjecalc"] for v in res["verbas_principais"]]
    assert "MULTA DO ARTIGO 467 DA CLT" not in nomes, "verba 467 autônoma deve ser removida"
    assert "MULTA DO ARTIGO 477 DA CLT" in nomes, "477 deve ser preservada"
    saldo = next(v for v in res["verbas_principais"] if v["nome_pjecalc"] == "SALDO DE SALÁRIO")
    alvos = [r["expresso_reflex_alvo"] for r in saldo["reflexos"]]
    assert "MULTA DO ARTIGO 467 DA CLT SOBRE SALDO DE SALÁRIO" in alvos
    multa477 = next(v for v in res["verbas_principais"] if v["nome_pjecalc"] == "MULTA DO ARTIGO 477 DA CLT")
    assert multa477["reflexos"] == [], "467 NÃO incide sobre a 477"
    assert res["fgts"]["multa_artigo_467"] is True


def test_inv25_prompt_multa_467_nunca_verba_autonoma():
    """Prompt deve conter a regra: MULTA 467 NUNCA é verba principal."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "MULTA DO ART. 467 DA CLT (INVARIANTE PERMANENTE" in ext
    assert "NUNCA é verba principal" in ext
    assert "MULTA DO ARTIGO 467 DA CLT SOBRE" in ext


def test_inv26_reflexo_espelha_carac_ocorrencia_submit_unico():
    """Bug proc. 0000447-51.2026 v18/v19 (12/06/2026): reflexo 467 sobre 13º multi-ano
    cobria só o avo do ano da rescisão (506,00 em vez de 1.201,75). A
    correção exige característica+ocorrência do reflexo ESPELHADAS da
    principal NUM ÚNICO SUBMIT: o a4j:support de cada radio valida o form
    intermediário e o servidor REJEITA ('verbas ... incompatíveis com a
    característica/ocorrência'), revertendo — DECIMO_TERCEIRO+DEZEMBRO é
    inalcançável por cliques sequenciais. Marcar via JS checked sem
    onchange; o Salvar full-form valida a combinação final e persiste."""
    assert "_ajustar_periodo_reflexo" in PLAYWRIGHT_V2
    # espelhamento em submit único via JS (NÃO _marcar_radio sequencial)
    assert "caracteristicaVerba" in PLAYWRIGHT_V2
    assert "submit único" in PLAYWRIGHT_V2 or "submit unico" in PLAYWRIGHT_V2
    assert "inalcançável por cliques" in PLAYWRIGHT_V2
    # o bloco JS marca ambos sem disparar onchange
    assert "r.checked = want" in PLAYWRIGHT_V2
    # NÃO regredir para clique sequencial no radio do reflexo
    sec = PLAYWRIGHT_V2.split("def _ajustar_periodo_reflexo")[1].split("\n    def ")[0]
    assert '_marcar_radio_se_diferente("ocorrenciaPagto"' not in sec, (
        "clique sequencial no radio do reflexo é rejeitado pelo servidor "
        "(validação de combinação) — usar o espelhamento JS em submit único"
    )
    # a correção via grade NÃO deve voltar (inputs de CALCULADO ficam vazios)
    assert "_corrigir_valor_reflexo_na_grade(verba_principal" not in sec, (
        "edição via grade é inviável p/ verba CALCULADO (dump v17: inputs vazios)"
    )


def test_inv27_seguro_desemprego_so_indenizacao_substitutiva():
    """Regra do usuário (12/06/2026): seguro-desemprego NÃO é apurado quando
    a sentença determina apenas habilitação no programa / expedição de
    ordem / entrega das guias — não há condenação pecuniária (o benefício
    é pago pelo órgão gestor, fora da liquidação). Apurar SOMENTE quando
    houver INDENIZAÇÃO SUBSTITUTIVA (conversão do benefício em dinheiro).
    Caso de origem: sentença proc. 0000183-68 ('expedição de ordem judicial
    para a habilitação da obreira no programa do seguro-desemprego')."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "INDENIZAÇÃO SUBSTITUTIVA" in ext
    assert "habilitação" in ext and "entrega das guias" in ext
    assert '`"seguro_desemprego": null`' in ext
    # a regra antiga ("reconhecer direito ao SD") não pode voltar
    assert "Preencher quando a sentença reconhecer direito ao SD" not in ext


def test_inv28_doc_fiscal_ausente_vira_string_vazia():
    """Caso proc. 0000566-12.2026 (12/06/2026, extração in-app): sentença sem CPF/CNPJ das
    partes → IA emitia doc_fiscal.numero=null e a Etapa 2 travava na
    validação Pydantic. Documento ausente deve virar "" (completável na
    prévia), nunca bloquear o fluxo."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_models_inv28", str(REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    df = mod.DocumentoFiscal.model_validate({"tipo": "CPF", "numero": None})
    assert df.numero == ""
    df2 = mod.DocumentoFiscal.model_validate({"tipo": "CNPJ", "numero": "32.567.442/0001-00"})
    assert df2.numero == "32.567.442/0001-00"
    # prompt instrui "" + aviso
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "NUNCA null" in ext and "OPCIONAL no PJE-Calc" in ext


def test_inv29_bot_nao_exige_cpf_cnpj_das_partes():
    """Caso proc. 0000566-12.2026 (13/06/2026): CPF/CNPJ das partes vazio abortava a Fase 1
    ('Campo obrigatório vazio: reclamanteNumeroDocumentoFiscal') e cascateava
    (Dados do Processo não salvava → históricos/verbas CALCULADO perdidos →
    PJC só com a verba INFORMADA). O PJE-Calc NÃO exige documento fiscal das
    partes (manual: obrigatório só p/ credor de honorários). O bot deve pular
    radio + número quando o documento está vazio, sem abortar."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # bloco condicional que só preenche doc quando presente
    assert 'if (proc.reclamante.doc_fiscal.numero or "").strip():' in src
    assert 'if (proc.reclamado.doc_fiscal.numero or "").strip():' in src
    assert "PJE-Calc não exige; seguindo sem documento" in src
    # marcar_radio do documento DENTRO do if (12 espaços), nunca incondicional
    assert '            self._marcar_radio("documentoFiscalReclamante"' in src


def test_inv30_salario_por_fora_parcela_direta():
    """Caso proc. 0000566-12.2026 #65 (14/06/2026, validado contra cálculo MANUAL 263753):
    salário por fora = DIFERENÇA SALARIAL com a PARCELA EXTRAFOLHA DIRETA
    (base = histórico 'SALÁRIO PAGO POR FORA' = o valor da parcela; valor_pago
    INFORMADO 0; divisor 1, mult 1, qtd 1; compor=NAO). PROIBIDO o modelo
    devido(SALÁRIO TOTAL) − pago(SALÁRIO REGISTRADO): o net dá a diferença mas
    a verba carrega o devido BRUTO e o reflexo de FÉRIAS lê o bruto e infla 30×.
    Comprovado: planilha manual 263753, FÉRIAS reflexo = R$ 11.742 (correto)."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "263753" in ext  # referência do cálculo manual
    assert "parcela extrafolha DIRETO" in ext or "parcela por fora" in ext
    assert '`valor_pago: {tipo: INFORMADO, valor_brl: 0.0}`' in ext
    assert "infla 30" in ext or "infla **30" in ext
    # proíbe o modelo antigo (total − registrado)
    assert "NUNCA" in ext and "SALÁRIO TOTAL" in ext and "SALÁRIO REGISTRADO" in ext


def test_inv31_bot_fallback_reflexo_manual_quando_sem_checkbox():
    """Defesa em profundidade (#64): quando o checkbox candidato do reflexo
    NUNCA aparece no painel 'Exibir', o bot deve criar o reflexo como Manual
    (em vez de desistir). Só dispara quando cb_visto=False — não afeta o fluxo
    Expresso-pareado (proc. 0000447-51.2026) onde o checkbox aparece e o retry trata."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "cb_visto = False" in src
    assert "cb_visto = True" in src
    # fallback condicionado a cb_visto False
    sec = src.split("def _configurar_reflexo")[1].split("\n    def ")[0]
    assert "if not cb_visto:" in sec
    assert "_criar_reflexo_manual(verba_principal, reflexo)" in sec
    assert "fallback: criando como reflexo Manual" in sec


def test_inv32_valor_pago_calculado_aceita_valor_brl_null():
    """Caso proc. 0000566-12.2026 DIFERENÇA SALARIAL (13/06/2026): valor_pago CALCULADO (base
    sobre histórico) emite valor_brl=null — o valor é apurado pelo PJE-Calc a
    partir do histórico, não digitado. O schema travava (valor_brl: float
    obrigatório), bloqueando a estratégia canônica. Validator coerce None→0.0;
    INFORMADO preserva o valor."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_m_inv32", str(REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    vp = m.ValorPagoVerba.model_validate(
        {"tipo": "CALCULADO", "base_tipo": "HISTORICO_SALARIAL",
         "base_historico_nome": "SALÁRIO REGISTRADO", "valor_brl": None})
    assert vp.valor_brl == 0.0
    vp2 = m.ValorPagoVerba.model_validate({"tipo": "INFORMADO", "valor_brl": 1091.10})
    assert vp2.valor_brl == 1091.10


def test_inv33_match_reflexo_tolerante_ao_rename_da_verba():
    """Caso proc. 0000566-12.2026 #64 (13/06/2026): o PJE-Calc rotula o reflexo candidato no
    painel com o nome ORIGINAL do Expresso da verba (ex.: 'FÉRIAS + 1/3 SOBRE
    DIFERENÇA SALARIAL'), não com o nome_pjecalc renomeado ('... — SALÁRIO
    EXTRAFOLHA'). O match do checkbox deve aceitar MÚLTIPLOS candidatos:
    o alvo completo + '{tipo} SOBRE {expresso_alvo}' + '{tipo} SOBRE
    {nome_pjecalc}' — senão o includes() falha e cai no fallback Manual
    (base errada)."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    sec = src.split("def _configurar_reflexo")[1].split("\n    def ")[0]
    assert "alvo_cands" in sec
    assert "expresso_alvo" in sec and "rindex(\" SOBRE \")" in sec
    # o JS deve casar por substring exata de QUALQUER candidato (nível 1)
    assert "cands.some(c => r.txt.includes(c))" in sec
    # #80-AL: e por SUBCONJUNTO DE TOKENS (nível 2) quando o rótulo do painel
    # tem palavras extras (RSR real = "... E FERIADOS SOBRE ...")
    assert "bestExtra" in sec and "rt.has(t)" in sec, (
        "REGRESSÃO #80-AL: matcher deve ter fallback por subconjunto de tokens")
    # #80-AL: e deve logar os rótulos disponíveis quando nada casa (ground truth)
    assert "#80-AL checkboxes de reflexo disponíveis" in sec, (
        "REGRESSÃO #80-AL: dump diagnóstico dos checkboxes do painel é obrigatório")
    # #80-AT: ordinal-insensível — '13o' (IA) deve casar '13º' (painel): o
    # tokenizer JS normaliza dígitos+O/A p/ dígitos ('13O'→'13'; '13º'→'13')
    assert r"replace(/^(\\d+)[OA]$/" in sec, (
        "REGRESSÃO #80-AT: tokenizer do matcher deve normalizar ordinais (13o≡13º)")


def test_inv34_saldo_informado_quando_fixado_deducao_ou_por_fora():
    """Caso proc. 0000566-12.2026 #65 (14/06/2026, sentença 0000566-12 item g): SALDO DE
    SALÁRIO CALCULADO com base composta (registrado + por fora) e/ou valor pago
    a deduzir (ConPag) liquida ERRADO — a ocorrência única do DESLIGAMENTO
    resolve a base só pelo histórico secundário (R$ 1.800 em vez de R$ 7.075 →
    saldo R$ 480 em vez de R$ 1.886,67) e não regenera com divisor/quantidade
    do parâmetro. Regra: emitir SALDO como INFORMADO (valor_devido = bruto
    fixado na sentença; valor_pago INFORMADO = depósito) → roteia pelo fluxo
    Manual estável. Saldo CALCULADO simples (single histórico, sem dedução)
    permanece válido."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "4.4.quater" in ext
    assert "0000566-12" in ext  # caso documentado
    assert "1.886,67" in ext  # valor bruto faithful à sentença
    # os 3 gatilhos da exceção INFORMADO
    assert "fixa o valor bruto" in ext
    assert "salário pago por fora" in ext
    # não quebra o saldo CALCULADO simples
    assert "Saldo CALCULADO simples" in ext


def test_inv35_so_verbas_efetivamente_deferidas():
    """Caso proc. 0000566-12.2026 #68 (15/06/2026): a extração é não-determinística numa
    armadilha — fundamentação cita 'férias vencidas + 1/3 se não pagas' (item
    49) mas o parágrafo seguinte (item 50) diz que NÃO havia (todas fruídas), e
    o dispositivo julga improcedentes férias proporcionais/13º (justa causa).
    A IA chegou a alucinar FÉRIAS+1/3 e 13º standalone, inflando o cálculo.
    Invariante: lançar SÓ verbas efetivamente deferidas no dispositivo; verba
    mencionada e depois negada/inexistente NÃO vira verba; reflexo ≠ verba
    autônoma."""
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "SÓ VERBAS EFETIVAMENTE DEFERIDAS" in ext
    assert "MENCIONA como potencialmente devida e em" in ext
    # caso concreto da armadilha (trecho contíguo, tolerante a quebra de linha)
    assert "férias vencidas pendentes" in ext.lower()
    assert "regularmente fruídos" in ext.lower()
    # reflexo não é verba autônoma
    assert "Reflexo ≠ verba autônoma" in ext
    # dispositivo é a fonte da verdade
    assert "DISPOSITIVO" in ext and "improcedente" in ext.lower()
    # regra consolidada de justa causa (Súmula 171) — gatilho que a IA perdia
    assert "MODALIDADE DA RESCISÃO" in ext
    assert "Súmula 171" in ext
    assert "férias VENCIDAS" in ext and "férias PROPORCIONAIS" in ext


def test_inv36_justa_causa_safeguard_deterministico():
    """Caso proc. 0000566-12.2026 #68 (15/06/2026): o prompt sozinho não zera a alucinação de
    rescisórias indevidas na justa causa (~25% erram). Safeguard determinístico:
    (a) campo modalidade_rescisao extraído; (b) normalizer AUTO-remove o
    inequivocamente indevido (aviso/40%FGTS/saque/seguro); (c) FÉRIAS/13º NÃO
    são removidos (vencidas podem ser devidas) — só preservados. Sem
    modalidade → nenhuma remoção (retrocompatível)."""
    from modules.json_normalizer import normalize_v2_json

    def _mk(mod):
        return {
            "parametros_calculo": {
                "estado_uf": "CE", "municipio": "X",
                "data_admissao": "01/11/2021", "data_demissao": "08/04/2026",
                "data_ajuizamento": "20/04/2026",
                "data_inicio_calculo": "01/11/2021",
                "data_termino_calculo": "08/04/2026",
                "modalidade_rescisao": mod,
            },
            "verbas_principais": [
                {"id": "v1", "nome_pjecalc": "SALDO DE SALÁRIO", "parametros": {}},
                {"id": "v2", "nome_pjecalc": "AVISO PRÉVIO INDENIZADO", "parametros": {}},
                {"id": "v3", "nome_pjecalc": "MULTA DE 40% DO FGTS", "parametros": {}},
                {"id": "v4", "nome_pjecalc": "SEGURO-DESEMPREGO", "parametros": {}},
                {"id": "v5", "nome_pjecalc": "FÉRIAS + 1/3", "parametros": {}},
                {"id": "v6", "nome_pjecalc": "MULTA DO ARTIGO 477 DA CLT", "parametros": {}},
            ],
        }

    jc = [v["nome_pjecalc"] for v in normalize_v2_json(_mk("justa_causa"))["verbas_principais"]]
    assert "AVISO PRÉVIO INDENIZADO" not in jc  # auto-removido
    assert "MULTA DE 40% DO FGTS" not in jc
    assert "SEGURO-DESEMPREGO" not in jc
    assert "FÉRIAS + 1/3" in jc  # NÃO remove (vencidas) — só FLAG no schema
    assert "MULTA DO ARTIGO 477 DA CLT" in jc  # 477 devida se não paga no prazo
    assert "SALDO DE SALÁRIO" in jc

    # sem_justa_causa → preserva tudo (rescisórias devidas)
    sjc = [v["nome_pjecalc"] for v in normalize_v2_json(_mk("sem_justa_causa"))["verbas_principais"]]
    assert "AVISO PRÉVIO INDENIZADO" in sjc and len(sjc) == 6

    # prompt instrui o campo + schema tem o campo
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "modalidade_rescisao" in ext
    assert "manteve a justa causa" in ext  # caso 'pediu indireta mas negada'
    sch = (REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py").read_text(encoding="utf-8")
    assert "modalidade_rescisao" in sch
    assert "Súmula 171 TST" in sch  # FLAG de revisão no validator


def test_inv37_fallback_manual_verba_expresso_nao_marcada():
    """#5 (VALOR PAGO NÃO TRIBUTÁVEL / verba Expresso não-marcada): quando uma
    verba Expresso não pode ser marcada (página vazia mesmo após F+R, ou alvo
    ausente da grade), ela DEVE ir para o fluxo Manual em vez de ser perdida
    silenciosamente (faltaria na liquidação). Mesmo padrão de inv8 (reroute
    INFORMADO+DESLIGAMENTO) e inv31 (reflexo sem checkbox → Manual)."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # acumulador de verbas não-marcadas
    assert "_verbas_expresso_falhadas" in src
    # batch: total_cbs==0 e naoEncontradas alimentam o acumulador
    assert "naoEncontradasIdx" in src
    # fase_verbas cria as falhadas via Manual e as remove do loop de parâmetros
    sec = src.split("def fase_verbas")[1].split("\n    def ")[0]
    assert "_verbas_expresso_falhadas" in sec
    assert "_lancar_verba_manual(v)" in sec
    assert "v.id not in _ids_falhadas" in sec


def test_inv38_fgts_por_fora_so_parcela_extrafolha():
    """#69 (proc. 0000566-12.2026, auditoria PJC 16/06/2026): no salário por fora o FGTS é
    deferido SÓ sobre a parcela extrafolha (item d); o FGTS do registrado já foi
    depositado. A IA invertia (registrado fgts=true, por fora=false) → FGTS sobre
    5.275 (R$ 21.254) em vez de sobre 1.800 (~R$ 7.776). Normalizer força: por
    fora=true, demais salariais=false; cs_inss preservado; sem histórico por
    fora não mexe."""
    from modules.json_normalizer import normalize_v2_json
    base = {
        "parametros_calculo": {
            "estado_uf": "CE", "municipio": "X",
            "data_admissao": "01/11/2021", "data_demissao": "08/04/2026",
            "data_ajuizamento": "20/04/2026",
            "data_inicio_calculo": "01/11/2021", "data_termino_calculo": "08/04/2026",
        },
        "historico_salarial": [
            {"nome": "SALÁRIO REGISTRADO", "incidencias": {"fgts": True, "cs_inss": True}},
            {"nome": "SALÁRIO PAGO POR FORA", "incidencias": {"fgts": False, "cs_inss": True}},
            {"nome": "ÚLTIMA REMUNERAÇÃO", "incidencias": {"fgts": True, "cs_inss": True}},
        ],
    }
    out = normalize_v2_json(base)
    inc = {h["nome"]: h["incidencias"] for h in out["historico_salarial"]}
    assert inc["SALÁRIO PAGO POR FORA"]["fgts"] is True
    assert inc["SALÁRIO REGISTRADO"]["fgts"] is False
    assert inc["ÚLTIMA REMUNERAÇÃO"]["fgts"] is False
    # #80-EI (10/11/2026): CS do histórico só com ordem expressa na sentença
    assert not any(h["incidencias"]["cs_inss"] for h in out["historico_salarial"])
    # sem histórico por fora → não generaliza
    base2 = {"parametros_calculo": base["parametros_calculo"],
             "historico_salarial": [{"nome": "SALÁRIO BASE", "incidencias": {"fgts": True, "cs_inss": True}}]}
    # #80-EI: sem sinal de FGTS do contrato na sentença, o histórico fica false
    assert normalize_v2_json(base2)["historico_salarial"][0]["incidencias"]["fgts"] is False
    # prompt instrui a regra
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "incidência SÓ sobre a parcela por fora" in ext
    assert "FGTS já recolhido" in ext or "FGTS já depositado" in ext


def test_inv39_retry_config_verba_execution_context_destroyed():
    """#71 (processo 0000610-31, 17/06/2026): a config de uma verba podia
    falhar com 'Execution context was destroyed' (page.evaluate corre contra a
    navegação Seam do sidebar click ainda em curso). ANTES o bot só logava e
    PULAVA para a próxima verba → a verba ficava sem base (13º CALCULADO sem
    histórico → liquidação bloqueada). Invariante: retry com re-anchor (até 3×)
    na config de verba; e wait_for_load_state após o sidebar click no helper."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # retry no loop de verbas
    assert "FIX #71" in src
    assert "_cfg_ok" in src
    assert "tentativa {_tent}/3" in src
    assert "NÃO configurada" in src and "pode liquidar sem base" in src
    # re-anchor + espera de navegação no helper
    assert 'wait_for_load_state(\n                "domcontentloaded"' in src or \
        'wait_for_load_state("domcontentloaded", timeout=8000)' in src


def test_inv40_13_proporcional_ano_rescisao_desligamento():
    """#72 (LUCAS 0000610-31): 13º proporcional do ano da rescisão com período
    SEM dezembro + ocorrencia=DEZEMBRO → ocorrência cai fora do período →
    liquidação travada ('ocorrências devem estar contidas no período'). Fix:
    normalizer troca para DESLIGAMENTO. 13º multi-ano (cruza dezembros) fica
    intocado. Prompt instrui a distinção."""
    from modules.json_normalizer import normalize_v2_json
    pc = {"estado_uf": "CE", "municipio": "X", "data_admissao": "13/01/2025",
          "data_demissao": "25/04/2026", "data_ajuizamento": "01/05/2026",
          "data_inicio_calculo": "13/01/2025", "data_termino_calculo": "25/05/2026"}

    def _13(pi, pf):
        return {"parametros_calculo": pc, "verbas_principais": [
            {"id": "v", "nome_pjecalc": "13º SALÁRIO", "parametros": {
                "caracteristica": "DECIMO_TERCEIRO_SALARIO",
                "ocorrencia_pagamento": "DEZEMBRO",
                "periodo_inicio": pi, "periodo_fim": pf}}]}

    # proporcional do ano da rescisão (sem dezembro) com CONTRATO multi-ano que
    # cruza dezembro → DEZEMBRO nativo e período ESTREITO mantido (#80-EJ —
    # a reexpansão ao contrato do #72 foi substituída; ver inv42/inv177).
    p1 = normalize_v2_json(_13("01/01/2026", "25/04/2026"))["verbas_principais"][0]["parametros"]
    assert p1["ocorrencia_pagamento"] == "DEZEMBRO"
    assert p1["periodo_inicio"] == "01/01/2026"  # condenação, não o contrato
    # multi-ano (período já cruza dezembros) → preservado
    o2 = normalize_v2_json(_13("01/01/2024", "25/04/2026"))["verbas_principais"][0]["parametros"]["ocorrencia_pagamento"]
    assert o2 == "DEZEMBRO"
    # ano completo (tem dezembro) → preservado
    o3 = normalize_v2_json(_13("01/01/2025", "31/12/2025"))["verbas_principais"][0]["parametros"]["ocorrencia_pagamento"]
    assert o3 == "DEZEMBRO"


def test_inv41_regerar_final_sobrescrever_REVERTIDO():
    """#72 (LUCAS 0000610-31): a tentativa de SOBRESCREVER no Regerar final
    (quando há CALCULADO período-curto) foi REVERTIDA — validado em 3 runs que
    NÃO resolve o 13º proporcional do ano da rescisão (a característica
    DECIMO_TERCEIRO_SALARIO força a ocorrência para dezembro independentemente
    do Sobrescrever; o erro 'ocorrências devem estar contidas no período'
    persiste). O Sobrescrever global ainda regrediria proc. 0000447-51.2026 13º multi-ano
    (inv26). Mantido Manter (sem argumento). Invariante: o Regerar final NÃO
    pode passar sobrescrever=True condicional por CALCULADO período-curto."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # o gatilho condicional foi removido
    assert "_sobrescrever_final = any(" not in src
    assert "_regerar_ocorrencias_verbas(sobrescrever=_sobrescrever_final)" not in src
    # marcador do revert presente
    assert "REVERTIDO #72 (inv41" in src
    # o helper preserva o parâmetro (default False — sem mudança de comportamento)
    assert "def _regerar_ocorrencias_verbas(self, sobrescrever: bool = False)" in src


def test_inv42_13_proporcional_periodo_contrato_mais_janela():
    """#72 (LUCAS, orientação do usuário validada em run real): 13º proporcional
    do ano da rescisão deve apurar NATIVAMENTE — período expandido ao contrato
    (para a ocorrência cair num dezembro válido) + JANELA de ocorrências
    deferidas, e o bot DESATIVA as ocorrências de anos pagos fora da janela."""
    from modules.json_normalizer import normalize_v2_json
    pc = {"estado_uf": "CE", "municipio": "X", "data_admissao": "13/01/2025",
          "data_demissao": "25/04/2026", "data_ajuizamento": "01/05/2026",
          "data_inicio_calculo": "13/01/2025", "data_termino_calculo": "25/05/2026"}
    base = {"parametros_calculo": pc, "verbas_principais": [
        {"id": "v", "nome_pjecalc": "13º SALÁRIO", "parametros": {
            "caracteristica": "DECIMO_TERCEIRO_SALARIO", "ocorrencia_pagamento": "DEZEMBRO",
            "periodo_inicio": "01/01/2026", "periodo_fim": "25/04/2026"}}]}
    p = normalize_v2_json(base)["verbas_principais"][0]["parametros"]
    # #80-EJ: período ESTREITO mantido (= condenação); janela = o mesmo período
    # (salvaguarda p/ ocorrência stale do Expresso); DEZEMBRO nativo
    assert p["periodo_inicio"] == "01/01/2026" and p["periodo_fim"] == "25/04/2026"
    assert p["janela_ocorrencias_inicio"] == "01/01/2026"
    assert p["janela_ocorrencias_fim"] == "25/04/2026"
    assert p["ocorrencia_pagamento"] == "DEZEMBRO"
    # contrato de ano único (sem dezembro em lugar nenhum) → fallback DESLIGAMENTO
    pc2 = dict(pc, data_admissao="01/02/2026", data_inicio_calculo="01/02/2026")
    base2 = {"parametros_calculo": pc2, "verbas_principais": [
        {"id": "v", "nome_pjecalc": "13º SALÁRIO", "parametros": {
            "caracteristica": "DECIMO_TERCEIRO_SALARIO", "ocorrencia_pagamento": "DEZEMBRO",
            "periodo_inicio": "01/02/2026", "periodo_fim": "25/04/2026"}}]}
    p2 = normalize_v2_json(base2)["verbas_principais"][0]["parametros"]
    assert p2["ocorrencia_pagamento"] == "DESLIGAMENTO"
    assert p2.get("janela_ocorrencias_inicio") is None
    # bot tem o método de filtro por janela
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "def _filtrar_ocorrencias_por_janela" in src
    assert "janela_ocorrencias_inicio" in src
    assert "_filtrar_ocorrencias_por_janela(_v)" in src


def test_inv43_loop_manual_resiliente_e_guard_anti_fantasma():
    """#73 (ONASSES 0000495-10, 18/06/2026): o loop de verbas Manual NÃO pode
    abortar a fase inteira por 'Execution context destroyed' numa única verba,
    e o bot NUNCA pode exportar um PJC-fantasma (cálculo sem verbas) reportando
    sucesso.

    Bug observado em run real: 'Execution context was destroyed' no loop Manual
    (sem try/except) → fase de Verbas abortada → bot liquidou/exportou um PJC de
    ~6KB SEM nenhuma verba, marcando 'sucesso'.

    Fix A: retry+re-anchor 3× por verba no loop Manual (espelha #71).
    Fix B: guard em fase_liquidar_e_exportar — conta verbas listadas e aborta
    (return None) se esperadas>0 e listadas==0.
    """
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    # Fix A — o loop Manual deve ter retry de 3 tentativas com re-anchor.
    idx_loop = src.find("# 4b. Manual (uma por vez)")
    assert idx_loop > 0, "bloco do loop Manual não encontrado"
    # janela ampliada p/ 3200 (#80-BQ inseriu a espera de 90s antes do re-anchor)
    bloco = src[idx_loop:idx_loop + 4600]
    assert "FIX #73" in bloco, "marcador do fix #73 ausente do loop Manual"
    assert "for _tent in range(1, 4):" in bloco, "retry 3× ausente do loop Manual"
    assert "_lancar_verba_manual(v)" in bloco
    assert '_navegar_menu("li_calculo_verbas")' in bloco, "re-anchor ausente"

    # Fix B — guard anti-PJC-fantasma na liquidação.
    idx_liq = src.find("def fase_liquidar_e_exportar")
    assert idx_liq > 0
    guard = src[idx_liq:idx_liq + 3000]
    assert "GUARD anti-PJC-fantasma" in guard, "guard anti-fantasma ausente"
    assert "capturar_snapshot_listagem_verbas" in guard
    # esperadas>0 e listadas==0 → return None (não exporta)
    assert "verbas_principais" in guard
    assert "ABORTANDO liquida" in guard
    assert "return None" in guard

    # Fix C — _lancar_verba_manual deve garantir o botão 'incluir' (escalando
    # para Fechar+Reabrir) antes de cliná-lo. Após o save de uma verba Manual
    # anterior a conv Seam fica stale e 'incluir' some → as verbas Manual
    # seguintes eram perdidas (PJC incompleto).
    assert "def _garantir_incluir_disponivel" in src, "helper de restauração de 'incluir' ausente"
    idx_man = src.find("def _lancar_verba_manual")
    assert idx_man > 0
    man = src[idx_man:idx_man + 600]
    assert "_garantir_incluir_disponivel()" in man, "_lancar_verba_manual não chama o guard de 'incluir'"
    idx_g = src.find("def _garantir_incluir_disponivel")
    gblock = src[idx_g:idx_g + 7200]
    # causa raiz: restaurar 'incluir' exige CLIQUE no sidebar (Seam @Begin),
    # não url-goto; e escalar para F+R como último recurso.
    assert "_navegar_menu_via_click" in gblock, "guard de 'incluir' deve usar click sidebar (Seam init)"
    assert "_fechar_e_reabrir_calculo" in gblock, "guard de 'incluir' não escala para F+R"
    # após o save Manual, re-capturar o conversationId (muda a cada save)
    man_full = src[idx_man:idx_man + 3600]
    assert "_capturar_conversation_id()" in man_full, "_lancar_verba_manual não re-captura conv após save"


def test_inv44_honorarios_base_bruto_e_incluir_reancora():
    """#74b (ONASSES 0000495-10, 18/06/2026): a página de Honorários ficava
    VAZIA porque (a) baseParaApuracao é obrigatória p/ honorário CALCULADO e a
    IA não a extraía → save falhava com 'Campo obrigatório: Base para Apuração';
    (b) após o 1º honorário o botão 'incluir' sumia → 2º sucumbencial recíproco
    perdido.

    Fix A (normalizer): default base_para_apuracao=BRUTO p/ honorário CALCULADO.
    Fix B (bot): default BRUTO no _selecionar + re-ancorar a listagem
    (_navegar_menu li_calculo_honorarios) antes de CADA 'incluir'.
    """
    # Fix A — normalizer
    from modules.json_normalizer import _norm_honorario
    h = {"tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMADO",
         "tipo_valor": "CALCULADO", "aliquota_pct": 7.5, "base_para_apuracao": None}
    assert _norm_honorario(dict(h))["base_para_apuracao"] == "BRUTO"
    # não sobrescreve quando já informado
    h2 = dict(h, base_para_apuracao="BRUTO_MENOS_CONTRIBUICAO_SOCIAL")
    assert _norm_honorario(dict(h2))["base_para_apuracao"] == "BRUTO_MENOS_CONTRIBUICAO_SOCIAL"

    # Fix B — bot
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    idx = src.find("def fase_honorarios")
    assert idx > 0
    bloco = src[idx:idx + 9500]
    # re-ancora a listagem antes de cada incluir (dentro do loop de honorários)
    assert bloco.count('_navegar_menu("li_calculo_honorarios")') >= 2, \
        "fase_honorarios deve re-ancorar a listagem antes de cada 'incluir'"
    # default BRUTO no preenchimento da base
    assert 'h.base_para_apuracao or "BRUTO"' in bloco, \
        "fase_honorarios deve usar default BRUTO na baseParaApuracao"


def test_inv45_cap_periodo_fim_na_demissao():
    """#75 (processo demissão 05/11/2025, 19/06/2026): o 13º (verba única
    multi-ano) ficava com periodo_fim = data_termino_calculo (07/12/2025, aviso
    projetado) + ocorrência DEZEMBRO → o validador (PreviaCalculoV2 Regra 1)
    marcava completude=INCOMPLETO ('ocorrência ≠ Mensal incompatível com
    periodo_fim POSTERIOR à demissão') e a AUTOMAÇÃO NÃO INICIAVA.

    Fix: normalizer capa periodo_fim em data_demissao para ocorrências
    NÃO-MENSAIS (DESLIGAMENTO/DEZEMBRO/PERIODO_AQUISITIVO).

    #80-EG (0000448-36 / 0001397-60, 07–08/10/2026): a exceção do AVISO PRÉVIO
    ("projeção legal") era FALSA — o PJE-Calc recusa o save com periodo_fim >
    demissão ('A data final não pode ser maior que a data demissão...') e a
    verba fica com os defaults do Expresso. O aviso também é capado; a
    projeção vive em Dados do Cálculo (projeta_aviso_indenizado + término).
    """
    from modules.json_normalizer import normalize_v2_json
    base = {
        "parametros_calculo": {
            "estado_uf": "CE", "municipio": "FORTALEZA",
            "data_admissao": "30/04/2021", "data_demissao": "05/11/2025",
            "data_inicio_calculo": "30/04/2021", "data_termino_calculo": "07/12/2025",
        },
        "verbas_principais": [
            {"id": "v13", "nome_pjecalc": "13º SALÁRIO", "parametros": {
                "caracteristica": "DECIMO_TERCEIRO_SALARIO",
                "ocorrencia_pagamento": "DEZEMBRO",
                "periodo_inicio": "30/04/2021", "periodo_fim": "07/12/2025"}},
            {"id": "vap", "nome_pjecalc": "AVISO PRÉVIO", "expresso_alvo": "AVISO PRÉVIO",
             "parametros": {"caracteristica": "AVISO_PREVIO",
                "ocorrencia_pagamento": "DESLIGAMENTO",
                "periodo_inicio": "05/11/2025", "periodo_fim": "05/12/2025"}},
        ],
    }
    out = normalize_v2_json(base)
    vs = {v["nome_pjecalc"]: v["parametros"] for v in out["verbas_principais"]}
    # 13º capado na demissão
    assert vs["13º SALÁRIO"]["periodo_fim"] == "05/11/2025"
    # #80-EG: aviso prévio TAMBÉM capado (o PJE-Calc recusa periodo_fim > demissão)
    assert vs["AVISO PRÉVIO"]["periodo_fim"] == "05/11/2025"
    # a função existe e está encadeada no normalize
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_cap_periodo_fim_na_demissao(data)" in src


def test_inv46_dano_moral_expresso_nao_manual():
    """#76 (WASHINGTON 0000614-68, orientação do usuário 19/06/2026): a
    INDENIZAÇÃO POR DANO MORAL deve ser lançada via EXPRESSO (verba canônica
    CNJ 1855) + INFORMADO + DESLIGAMENTO — NÃO re-roteada para Manual (cujo save
    não persistia: Assunto CNJ via fallback-by-text + Seam FlushMode.MANUAL).
    Está na lista de exceção do reroute INFORMADO+DESLIGAMENTO."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    idx = pw.find("_VERBAS_EXPRESSO_DEFAULT_DESLIGAMENTO = {")
    assert idx > 0
    bloco = pw[idx:idx + 1200]
    assert "INDENIZAÇÃO POR DANO MORAL" in bloco, \
        "dano moral deve estar na exceção do reroute (lançar via Expresso)"


def test_inv47_previa_editor_evolucao_salarial():
    """#77 (L'Oreal 0001858-66, orientação do usuário 19/06/2026): a prévia deve
    permitir registrar UM histórico salarial com a EVOLUÇÃO do valor ao longo do
    contrato (faixas competência→valor), não históricos separados por faixa.
    Schema (HistoricoSalarial.evolucao) suporta; o editor na prévia registra a
    evolução. O bot aplica essa evolução nas OCORRÊNCIAS de 1 único histórico
    (#80-L, ver test_inv15)."""
    tpl = (REPO_ROOT / "templates" / "previa_v2.html").read_text(encoding="utf-8")
    # editor de faixas no card de histórico
    assert "Evolução salarial" in tpl
    assert "function adicionarFaixaEvolucao" in tpl
    assert "function removerFaixaEvolucao" in tpl
    assert "function _sincEvolucao" in tpl
    # grava no campo canônico do schema
    assert ".evolucao[" in tpl
    # o bot aplica a evolução nas ocorrências de 1 histórico (não expande em N)
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "_aplicar_evolucao_ocorrencias_historico" in pw


def test_inv48_regerar_seleciona_verbas():
    """#76c (WASHINGTON, diag DOM): o PJE-Calc EXIGE ≥1 verba selecionada antes
    do Regerar Ocorrências ('É necessário selecionar pelo menos uma Verba
    Principal ou Reflexo') — o bot nunca marcava, então TODO Regerar (Manter e
    Sobrescrever) falhava silenciosamente e o carimbo 'ocorrência alterada' do
    dano moral nunca limpava. Fix: marcar selecionarTodos antes do Regerar."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    idx = pw.find("def _regerar_com_modal_confirmacao")
    assert idx > 0
    fim = pw.find("\n    def ", idx + 10)
    bloco = pw[idx:fim]
    assert "selecionarTodos" in bloco, \
        "_regerar_com_modal_confirmacao deve marcar as verbas antes do Regerar"
    # a seleção vem ANTES do click no botão Regerar (seletor real do botão)
    assert bloco.find("selecionarTodos") < bloco.find("':regerarOcorrencias'")


def test_inv49_cap_periodo_inicio_prescricao():
    """#78 (FRANCISCA/L'Oréal 0001858-66): com prescricao_quinquenal=True, o
    PJE-Calc rejeita verba cujo periodo_inicio < piso prescricional (ajuizamento
    − 5a) → save falha → liquidação aborta com listagem vazia. O normalizer capa
    periodo_inicio (verba) e data_inicio_calculo no piso ANTES da prévia."""
    import sys
    sys.path.insert(0, str(REPO_ROOT))
    from modules.json_normalizer import normalize_v2_json
    payload = {
        "meta": {"versao": "2.0", "validacao": {"completude": "OK",
                 "campos_faltantes": [], "avisos": []}},
        "processo": {"numero_processo": "0001858-66.2025.5.07.0003",
                     "reclamante": {"nome": "X"}, "reclamado": {"nome": "Y"}},
        "parametros_calculo": {
            "data_admissao": "16/04/2018", "data_demissao": "02/09/2025",
            "data_ajuizamento": "24/11/2025", "data_inicio_calculo": "04/07/2020",
            "prescricao_quinquenal": True,
        },
        "verbas_principais": [{
            "nome_pjecalc": "HORAS EXTRAS 50%", "expresso_alvo": "HORAS EXTRAS 50%",
            "parametros": {"periodo_inicio": "04/07/2020", "periodo_fim": "02/09/2025",
                           "ocorrencia_pagamento": "MENSAL"},
        }],
    }
    out = normalize_v2_json(payload)
    # piso = 24/11/2025 − 5a = 24/11/2020
    assert out["parametros_calculo"]["data_inicio_calculo"] == "24/11/2020"
    assert out["verbas_principais"][0]["parametros"]["periodo_inicio"] == "24/11/2020"

    # com prescricao_quinquenal=False, NÃO capa (PJE-Calc não aplica piso)
    payload2 = {**payload, "parametros_calculo": {
        **payload["parametros_calculo"], "prescricao_quinquenal": False}}
    payload2["verbas_principais"] = [{
        "nome_pjecalc": "HORAS EXTRAS 50%", "expresso_alvo": "HORAS EXTRAS 50%",
        "parametros": {"periodo_inicio": "04/07/2020", "periodo_fim": "02/09/2025",
                       "ocorrencia_pagamento": "MENSAL"}}]
    out2 = normalize_v2_json(payload2)
    assert out2["verbas_principais"][0]["parametros"]["periodo_inicio"] == "04/07/2020"

    # o hook está registrado no pipeline
    nz = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_cap_periodo_inicio_prescricao(data)" in nz


def test_inv50_reabertura_recentes_retry():
    """#78 (FRANCISCA 0001858-66): logo após o Fechar da 1ª verba Expresso, a
    lista 'Recentes' de principal.jsf às vezes ainda não renderizou → a detecção
    do select falhava na 1ª tentativa → reabertura falhava → a verba recém-salva
    ficava órfã (perdida). _reabrir_calculo_via_recentes deve RETRY o reload +
    detecção (espera crescente) antes de desistir."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    idx = pw.find("def _reabrir_calculo_via_recentes")
    assert idx > 0
    fim = pw.find("\n    def ", idx + 10)
    bloco = pw[idx:fim]
    # retry com reload de principal.jsf enquanto select não encontrado
    assert "while not _select_id" in bloco
    assert bloco.count("principal.jsf") >= 2  # goto inicial + goto no retry
    assert "_SELECT_RECENTES_JS" in bloco


def test_inv51_expresso_fechar_reabrir_pre_loop():
    """#79 (FRANCISCA HE 50%): o save Expresso de verbas que auto-geram reflexos
    (HORAS EXTRAS 50%) NÃO commita o principal quando feito na conversa Seam
    INICIAL (recém-criada) — só os reflexos órfãos sobram. A 2ª verba (conversa
    reaberta) persiste. Fix PREVENTIVO: _lancar_expresso faz Fechar+Reabrir ANTES
    do loop, p/ que mesmo a 1ª verba seja salva em conversa reaberta limpa. Um
    retry corretivo NÃO serve: os reflexos órfãos do save falho seriam
    duplicados (não há como removê-los re-lançando)."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    disp = pw[pw.find("def _lancar_expresso(self"):pw.find("def _lancar_expresso_batch")]
    assert 'pré-loop Expresso (#79)' in disp
    # o Fechar+Reabrir vem ANTES do dispatch p/ individual/batch
    assert disp.find("_fechar_e_reabrir_calculo") < disp.find("_lancar_expresso_individual")


def test_inv52_importada_cartao_native_click():
    """#80-A (0000715-08 HE 50%/INTERVALO): bot selecionava a coluna do cartão
    (Hs EXT) e clicava 'Incluir' via onclick-exec (new Function) — que NÃO
    dispara A4J.AJAX em headless Firefox/JSF 1.2 → coluna não entra no bean →
    tipoImportadadoDoCartaoDePonto=null → quantidade=0 (verba liquida R$0). Fix:
    NATIVE Playwright click no Incluir + verificação da coluna na listagem +
    retry."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn = pw[pw.find("def _vincular_cartao_ponto_quantidade"):pw.find("def _selecionar_primeira_opcao_cartao")]
    # Incluir via native click (force=True), não mais onclick-exec como primário
    assert "incluirCartaoDePontoQuantidade" in fn
    assert "click(force=True)" in fn, "Incluir deve usar native Playwright click"
    # verificação + retry da coluna
    assert "_label_presente" in fn
    assert "CONFIRMADA na listagem de quantidade" in fn


def test_inv53_ocorrencias_valores_mensais():
    """#80-C (0000715-08 DIFERENÇA SALARIAL): quando ocorrencias_override.modo=
    valores_mensais, o bot deve aplicar CADA valor mensal na ocorrência do mês
    correspondente (casado por dataInicial), em vez de jogar o total na 1ª
    linha. Sem isso, DIFERENÇA SALARIAL liquida com valor errado por mês."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn = pw[pw.find("def _configurar_ocorrencias_informado_inline"):pw.find("def _dump_dom_indenizacao")]
    assert "mes_to_valor" in fn
    assert "valores_mensais" in fn
    # casa por índice cronológico (periodo_inicio + i meses) — a grade inline não
    # expõe a data por linha; fallback DOM mantido
    assert "_add_meses" in fn
    assert fn.find("if mes_to_valor:") < fn.find("elif proporcionalizar:")
    # SALVAGUARDA: não zerar a verba se o casamento por mês falhar
    assert "casamento por mês falhou" in fn
    assert "valor_total na 1ª ocorrência" in fn


def test_inv54_listagem_vazia_recovery_proativo_pre_reflexos():
    """#80-D (0000715-08): após saves/Regerar a listagem de verbas volta VAZIA
    (Seam EPC stale). O loop de reflexos rodava nela e o FGTS sobre HE 50%
    falhava — a recovery Fechar+Reabrir só vinha depois (no click Parâmetros).
    Fix: detectar listagem vazia e Fechar+Reabrir PROATIVO ANTES dos reflexos,
    em _configurar_parametros_pos_expresso."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn = pw[pw.find("def _configurar_parametros_pos_expresso"):pw.find("def _configurar_parametros_pos_expresso")+14000]
    assert "#80-D listagem vazia pós-navegação" in fn
    # o recovery proativo vem ANTES do loop de reflexos
    assert fn.find("#80-D listagem vazia") < fn.find("for _r in getattr(v, \"reflexos\"")


def test_inv55_quantidade_informada_aguarda_render():
    """#80-E (GEOVANA 0000627-04): o radio tipoDaQuantidade=INFORMADA tem
    onchange=A4J que renderiza CONDICIONALMENTE o campo valorInformadoDaQuantidade.
    O native click dava timeout quando INFORMADA já era default, e sem o change
    o campo de valor não renderizava → HORAS EXTRAS 50% / ADICIONAL NOTURNO /
    INTERVALO saíam com quantidade=0 (capítulo Duração do Trabalho liquidava
    R$0). Fix: disparar 'change' via JS + aguardar o campo de valor ficar
    visível antes de preencher."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn = pw[pw.find("def _configurar_quantidade_radio"):pw.find("def _vincular_cartao_ponto_quantidade")]
    # dispara change via JS (não native click que dava timeout)
    assert "dispatchEvent(new Event('change'" in fn
    # espera o campo de valor renderizar antes de preencher
    assert "valorInformadoDaQuantidade" in fn
    assert fn.find("dispatchEvent(new Event('change'") < fn.find('state="visible", timeout=10000')


def test_inv56_seam_concurrent_request_timeout():
    """#80-D/G (GEOVANA, java.log): a 'listagem de verbas vazia' que travava
    A/C/E era na verdade a página de erro do LockTimeoutException no
    @Synchronized apresentadorVerbaDeCalculo — a verba-calculo.jsf falhava ao
    renderizar porque não conseguia o lock do bean (operação pesada o segura).

    ⚠ concurrent-request-timeout NÃO é a alavanca desse lock (verificado #80-G:
    o LockTimeout dispara mesmo com 120000 — o SynchronizationInterceptor usa o
    timeout da anotação @Synchronized, ~1000ms no bytecode). Mantém-se >=60000
    mesmo assim (inofensivo, cobre contenção de CONVERSA). O fix real é #80-G
    (bot-side, test_inv57). NÃO reverter p/ 5000."""
    cx = (REPO_ROOT / "pjecalc-dist" / "tomcat" / "webapps" / "pjecalc"
          / "WEB-INF" / "components.xml").read_text(encoding="latin-1")
    import re as _re
    m = _re.search(r'concurrent-request-timeout="(\d+)"', cx)
    assert m, "concurrent-request-timeout ausente no components.xml"
    assert int(m.group(1)) >= 60000, (
        f"concurrent-request-timeout={m.group(1)} curto demais — "
        f"causa LockTimeoutException na verba-calculo.jsf (#80-D)"
    )


def test_inv57_listagem_vazia_reload_leve_antes_de_fr():
    """#80-G (GEOVANA RAIZ DEFINITIVA): a 'listagem fantasma' é a página de
    erro do LockTimeoutException (@Synchronized apresentadorVerbaDeCalculo). O
    Fechar+Reabrir pesado dispara MAIS requisições concorrentes e REALIMENTA o
    lock (runs run_E/H: 0 'Parâmetros salvos' em ~600 linhas, loop infinito).
    Fix: ao detectar a listagem vazia, ESPERAR o lock liberar + RECARREGAR a
    MESMA URL (sem nova conversa), e só cair no F+R pesado se o reload leve
    falhar. Tanto no recovery PROATIVO (_configurar_parametros_pos_expresso)
    quanto no REATIVO (click de Parâmetros)."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # marcador #80-G presente nos dois caminhos
    assert pw.count("#80-G") >= 2, "fix #80-G ausente em um dos recoveries"
    # PROATIVO: reload leve vem ANTES do Fechar+Reabrir proativo
    fn = pw[pw.find("def _configurar_parametros_pos_expresso"):
             pw.find("def _configurar_parametros_pos_expresso") + 14000]
    assert "reload leve" in fn
    assert fn.find("#80-G") < fn.find("Fechar+Reabrir proativo"), (
        "reload leve #80-G deve vir ANTES do F+R proativo"
    )
    # o reload leve NÃO chama Fechar+Reabrir (é o ponto: sem realimentar o lock)
    bloco_proativo = fn[fn.find("#80-G"):fn.find("Fechar+Reabrir proativo")]
    assert "_fechar_e_reabrir_calculo" not in bloco_proativo, (
        "o reload leve #80-G não pode chamar Fechar+Reabrir (realimenta o lock)"
    )


def test_inv58_aguardar_servidor_ocioso_antes_de_navegar():
    """#80-H (GEOVANA RAIZ COMUM — PREVENÇÃO): os 2 modos de 'listagem
    fantasma' (LockTimeout E morte da conversa Seam) têm causa COMUM — o bot
    NAVEGA para a listagem enquanto o servidor ainda finaliza a op pesada da
    verba anterior (save Expresso + Regerar Drools, lock 20–40s na VM pequena).
    O LockTimeout no render MATA a conversa → Recentes VAZIO = cálculo
    irreabrível (run_J: nOpts=0). Fix: gate _aguardar_servidor_ocioso ANTES da
    navegação à listagem em _configurar_parametros_pos_expresso — espera o
    networkidle estabilizar (sem requisições em voo) antes de navegar; não
    navega (zero risco de matar a conversa). NÃO remover: sem ele os fixes de
    valor #80-A/C/E ficam bloqueados (forms nunca renderizam)."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "def _aguardar_servidor_ocioso" in pw, "helper #80-H ausente"
    fn = pw[pw.find("def _configurar_parametros_pos_expresso"):
             pw.find("def _configurar_parametros_pos_expresso") + 14000]
    # o gate é CHAMADO antes do sidebar click li_calculo_verbas
    assert "_aguardar_servidor_ocioso(" in fn, "gate #80-H não chamado na config de parâmetros"
    assert fn.find("_aguardar_servidor_ocioso(") < fn.find('_navegar_menu_via_click("li_calculo_verbas")'), (
        "o gate #80-H deve vir ANTES da navegação ao sidebar (prevenir navegar ocupado)"
    )


def test_inv59_reflexos_manual_deferidos_apos_principal():
    """#80-J (GEOVANA 0000627-04, reorder principal-antes-dos-reflexos):
    reflexos MANUAL (estrategia=MANUAL OU fallback 'sem checkbox') clicam
    Incluir e NAVEGAM para o form do reflexo, SAINDO da listagem. Se criados
    ANTES do click de Parâmetros do principal, o principal não é mais
    encontrado na listagem → quantidade da verba (HE 50%=157,5 / ADICIONAL=80)
    nunca setada (qtd=0 na liquidação, validado run_K/L/N). Fix:
    _configurar_reflexo aceita `coletar_manual_em` e DEFERE os Manual p/ uma
    lista; eles são criados DEPOIS do save do principal. Reflexos CHECKBOX
    (não navegam) seguem marcados antes do save (invariante de flush).
    VALIDADO run_O: HE 50%=157,5 / ADICIONAL=80 / INTERVALO=7,5 persistidos no
    PJC (CALCULO_103), totalErros=0. NÃO reverter."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # _configurar_reflexo tem o parâmetro de coleta
    assert "def _configurar_reflexo(self, verba_principal, reflexo, coletar_manual_em=None)" in pw, (
        "_configurar_reflexo deve aceitar coletar_manual_em (#80-J)"
    )
    # o loop de reflexos da config de parâmetros COLETA os Manual
    fn = pw[pw.find("def _configurar_parametros_pos_expresso"):
             pw.find("def _OLD_configurar_parametros_pos_expresso")]
    assert "_manuais_deferidos = []" in fn
    assert "coletar_manual_em=_manuais_deferidos" in fn
    # os deferidos são criados DEPOIS (loop for _rm) — após a coleta
    assert "for _rm in _manuais_deferidos" in fn
    assert fn.find("coletar_manual_em=_manuais_deferidos") < fn.find("for _rm in _manuais_deferidos"), (
        "a coleta deve vir ANTES da criação dos Manual deferidos"
    )


def test_inv60_honorario_reclamante_sempre_cobrar():
    """#80-K (bug recorrente 27/06/2026): honorários sucumbenciais devidos PELO
    reclamante devem ser SEMPRE "Cobrar do reclamante" (TipoCobrancaReclamante
    .COBRAR), NUNCA "Descontar dos créditos" (DESCONTAR_CREDITO, default do
    bean). O radio tipoCobrancaReclamante só renderiza após o onchange A4J de
    tipoDeDevedor; a marcação cedo/não-persistida deixava o default DESCONTAR.
    Fix: esperar o radio renderizar + marcar COBRAR (por value 'COBRAR'/'C' OU
    label 'Cobrar do reclamante') via JS + VERIFICAR + retry. NÃO reverter."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    i = pw.find("#80-K")
    assert i > 0, "fix #80-K ausente"
    seg = pw[i:i+3700]
    # espera o radio renderizar antes de marcar
    assert "tipoCobrancaReclamante" in seg
    assert "wait_for_selector" in seg
    # marca por value COBRAR/C ou label "Cobrar do reclamante"
    assert "COBRAR" in seg and "Cobrar do reclamante".upper() in seg.upper()
    # verifica persistência (confirmado)
    assert "confirmado=" in seg


def test_inv61_base_historico_verba_click_nativo_verificado():
    """#80-M (0000712-53, 27/06/2026): a base CALCULADO/HISTORICO_SALARIAL da
    verba exige clicar `incluirBaseHistorico` (<a4j:commandLink>) p/ adicionar o
    histórico à tabela `listagemHistoricosDaVerba`. O JS `btn.click()` reportava
    sucesso mas o bean NÃO recebia (padrão DOM≠bean) → base vazia → liquidação
    'Falta selecionar pelo menos um Histórico Salarial...' (e a verba CALCULADO
    liquidava 0). Fix: click NATIVO Playwright + VERIFICAR a tabela por NOME do
    histórico (ground truth do bean) + retry ×3. NÃO reverter p/ JS btn.click()."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    i = pw.find("#80-M")
    assert i > 0, "fix #80-M ausente"
    seg = pw[i:i + 4200]
    # verifica a tabela por nome (ground truth do bean)
    assert "_tabela_tem_hist" in seg
    assert "listagemHistoricosDaVerba" in seg
    # click NATIVO via locator (não JS btn.click)
    assert ".first.click(timeout=" in seg
    assert "incluirBaseHistorico" in seg
    # retry + confirmação
    assert "CONFIRMADO na base da verba" in seg


def test_inv62_preencher_respeita_maxlength():
    """#80-O (0000712-53, 27/06/2026): _preencher seta inputs via JS
    `el.value=...`, que BYPASSA o maxlength que o browser imporia ao digitar.
    O campo `descricao` (Nome) da verba tem maxlength=50; verbas
    expresso_adaptado com nome longo (>50) eram setadas inteiras → o servidor
    rejeitava o SAVE por validação de tamanho, SILENCIOSAMENTE (rich:message
    fora do re-render) → form sem sucesso/erro → bot Cancelava → base/params
    descartados → liquidação bloqueada. Fix: _preencher lê o maxlength do campo
    e TRUNCA o valor. NÃO reverter."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn = pw[pw.find("def _preencher(self"):pw.find("def _preencher_data_richfaces")]
    assert "#80-O" in fn, "fix #80-O ausente em _preencher"
    assert 'get_attribute("maxlength")' in fn
    assert "truncado a maxlength" in fn
    # o truncamento ocorre ANTES do set via JS (el.value)
    assert fn.find("truncado a maxlength") < fn.find("el.value = valor")


def test_inv63_escala_inicio_hora_e_aguarda_habilitar():
    """#80-B (0000712-53, 27/06/2026): cartão ESCALA não apurava dias → verbas
    IMPORTADA_DO_CARTAO (INTERVALO) liquidavam qtd=0. Causa: o campo
    valorHoraInicioEscala ('Início Escala', size=6 timeMask = HORA, não data)
    é obrigatório e só HABILITA após o a4j onchange=mudarTipoEscala do select
    'escalas'. O bot (a) esperava só 800ms → campo disabled → _preencher pulava
    → save 'Campo obrigatório: Início Escala' → escala não salva → 0 dias; e
    (b) preenchia esc.inicio (uma DATA) num campo de HORA. Fix: esperar o A4J +
    o campo habilitar (wait_for_function !disabled) e preencher com a HORA de
    entrada do 1º turno (ex.: 19:00). NÃO reverter."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn = pw[pw.find('elif preenchimento == "ESCALA"'):pw.find('elif preenchimento == "ESCALA"') + 6000]
    assert "#80-B" in fn, "fix #80-B ausente"
    # usa a hora de entrada do 1º turno (não a data esc.inicio)
    assert "_hora_ini" in fn and "turnos" in fn and "entrada" in fn
    # aguarda o campo habilitar antes de preencher
    assert "!e.disabled" in fn or "e.disabled" in fn
    # preenche via press_sequentially (dispara onkeyup→atualizarListaEscala) — NÃO via _preencher
    assert "press_sequentially" in fn and "valorHoraInicioEscala" in fn


def test_inv64_honorario_credor_sem_documento():
    """#80-P (orientação do usuário 27/06/2026): honorários NÃO registram
    CPF/documento do credor — basta o NOME ('ADVOGADO DO RECLAMANTE/RECLAMADO').
    O credor sucumbencial é o advogado da parte contrária (genérico, sem CPF na
    sentença); preencher o documento era desnecessário e disparava 'Erro: 19'
    (validadorDinamico) quando o tipo ia sem número. Fix: a fase de honorários
    NÃO preenche tipoDocumentoFiscalCredor nem numeroDocumentoFiscalCredor —
    só nomeCredor. NÃO reverter."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn = pw[pw.find("def fase_honorarios"):pw.find("def fase_custas_judiciais")]
    # ainda preenche o NOME do credor
    assert '_preencher("nomeCredor"' in fn
    # mas NÃO preenche/marca o documento do credor
    assert '"tipoDocumentoFiscalCredor"' not in fn, "honorários NÃO deve marcar tipoDocumentoFiscalCredor"
    assert '"numeroDocumentoFiscalCredor"' not in fn, "honorários NÃO deve preencher numeroDocumentoFiscalCredor"
    assert "#80-P" in fn


def test_inv65_override_grade_usa_salvar_editavel():
    """#80-Q (MARIA THAYSNARA 0000632-89, 27/06/2026): _aplicar_ocorrencias_override
    usa _clicar("salvarEditavel") na Grade de Ocorrências, NÃO _clicar("salvar").
    Em modo Grade (operacao=VISUALIZACAO ou OUTRO), o botão renderizado é
    `id="salvarEditavel"` (apuracao-cartaodeponto.xhtml:1219).
    `id="salvar"` só existe em emModoFormulario!=VISUALIZACAO — nunca em Grade.
    Sem este fix, 100% dos saves da Grade falhavam silenciosamente com
    'Botão não encontrado: salvar' → dobras de plantão nunca persistiam. NÃO reverter."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn_start = pw.find("def _aplicar_ocorrencias_override")
    fn_end = pw.find("\n    def ", fn_start + 1)
    fn = pw[fn_start:fn_end]
    assert '_clicar("salvarEditavel")' in fn, (
        "REGRESSÃO: _aplicar_ocorrencias_override deve usar salvarEditavel (não salvar) na Grade"
    )
    assert '_clicar("salvar")' not in fn or fn.count('_clicar("salvar")') == 0, (
        "REGRESSÃO: _aplicar_ocorrencias_override voltou a usar _clicar('salvar') — Grade usa salvarEditavel"
    )


def test_inv66_reabrir_retry_antes_expresso():
    """#80-S (MARIA THAYSNARA 0000632-89, 27/06/2026): após apuração pesada de
    cartão (130+ overrides × 61 meses 12x36), o PJE-Calc recusa a reabertura via
    Recentes imediatamente após o Fechar — URL fica em principal.jsf em vez de
    navegar para calculo.jsf. Causa: servidor ainda processando Hibernate/Drools
    side-effects pós-apuração. A mesma reabertura funciona minutos depois.

    FIX: (1) _fechar_e_reabrir_calculo faz retry com delays 30s→90s quando Recentes
    não navega; (2) _lancar_expresso recusa prosseguir com BATCH se Reabrir ainda
    falhar após retries (redirecionando verbas para Manual fallback). Sem (2),
    11 verbas Expresso eram salvas em conv órfã não associada ao cálculo correto,
    resultando em cálculo com 0 verbas e listagem fantasma irrecuperável. NÃO reverter."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    # (1) _fechar_e_reabrir_calculo tem retry #80-S
    fn_fr_start = pw.find("def _fechar_e_reabrir_calculo")
    fn_fr_end = pw.find("\n    def ", fn_fr_start + 1)
    fn_fr = pw[fn_fr_start:fn_fr_end]
    assert "#80-S" in fn_fr, (
        "REGRESSÃO #80-S: _fechar_e_reabrir_calculo deve ter retry #80-S pós-falha Recentes"
    )
    assert "retry" in fn_fr and ("30" in fn_fr or "30000" in fn_fr), (
        "REGRESSÃO #80-S: retry deve ter delay de 30s antes de nova tentativa"
    )

    # (2) _lancar_expresso recusa prosseguir se Reabrir falhou
    fn_le_start = pw.find("def _lancar_expresso(")
    fn_le_end = pw.find("\n    def ", fn_le_start + 1)
    fn_le = pw[fn_le_start:fn_le_end]
    assert "#80-S" in fn_le, (
        "REGRESSÃO #80-S: _lancar_expresso deve abortar Expresso quando Reabrir falha definitivamente"
    )
    assert "_verbas_expresso_falhadas" in fn_le and "return" in fn_le, (
        "REGRESSÃO #80-S: _lancar_expresso deve redirecionar verbas para Manual e retornar ao falhar"
    )


def test_inv67_garantir_incluir_gate80h_e_recovery80g():
    """#80-U (MARIA THAYSNARA 0000632-89, 28/06/2026): 3 de 4 verbas Manual
    não criadas porque _garantir_incluir_disponivel não tinha gate #80-H nem
    recovery #80-G — LockTimeout ao navegar para verba-calculo.jsf causava
    página de erro sem 'incluir', o que escalava para F+R que também falhava
    (pre-nav de F+R → novo LockTimeout → Fechar não encontrado → Reabrir direto
    → servidor ainda ocupado → LockTimeout no próximo sidebar). Ciclo de F+Rs
    sem resolver → verbas perdidas.

    FIX: gate #80-H (_aguardar_servidor_ocioso) ANTES de cada sidebar click +
    recovery #80-G (reload leve) se LockTimeout ocorrer. Aplicado em helper
    _tentar_sidebar, usado tanto pré-F+R quanto pós-F+R. NÃO REVERTER."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    fn_start = pw.find("def _garantir_incluir_disponivel(")
    fn_end = pw.find("\n    def ", fn_start + 1)
    fn = pw[fn_start:fn_end]

    assert "#80-U" in fn, (
        "REGRESSÃO #80-U: _garantir_incluir_disponivel deve ter marcador #80-U"
    )
    assert "_aguardar_servidor_ocioso" in fn, (
        "REGRESSÃO #80-U: _garantir_incluir_disponivel deve chamar _aguardar_servidor_ocioso "
        "(gate #80-H) antes de sidebar click — sem isso LockTimeout mata a conv"
    )
    assert "wait_for_function" in fn, (
        "REGRESSÃO #80-U v2: _garantir_incluir_disponivel deve usar wait_for_function "
        "(espera positiva 45s) em vez de timeout fixo — timeout fixo de 6.8s insuficiente "
        "para Drools pesado server-side que não produz AJAX em voo"
    )
    assert "_tem_locktimeout" in fn or "Erro Interno no Servidor" in fn, (
        "REGRESSÃO #80-U: _garantir_incluir_disponivel deve detectar LockTimeout "
        "(recovery #80-G) após sidebar click"
    )
    assert "reload" in fn, (
        "REGRESSÃO #80-U: _garantir_incluir_disponivel deve fazer reload leve "
        "para recovery #80-G ao detectar LockTimeout"
    )


def test_inv68_export_recentes_reopen_pos_liquidacao():
    """#80-T (MARIA THAYSNARA 0000632-89, 28/06/2026): após a liquidação, a página
    é liquidacao.jsf e o conversationId é o da liquidação (ex.: 691). Nesse estado:
      • o sidebar click em li_operacoes_exportar NÃO navega para exportacao.jsf
        (a conv de liquidação não transiciona para a conv de exportação);
      • URL nav direto para exportacao.jsf?conv=<liquidação> RENDERIZA a página
        (tem_export_btn=True) mas ao clicar Exportar o servidor retorna
        'Erro: 6' (Erro inesperado) — a conv de liquidação não é estado Seam
        válido para exportação. Fases A/E/F de captura todas falham.

    FIX: pre-check detecta liquidacao.jsf → Recentes reopen (→ calculo.jsf com conv
    fresca em edit-mode) → sidebar Exportar (do calculo.jsf a conv É válida e o
    link navega corretamente para exportacao.jsf). Validado RUN 8: PJC 126.332
    bytes capturado via Fase A após 'recentes-pre+sidebar:li_operacoes_exportar'.
    NÃO reverter — sem o pre-check o export pós-liquidação falha com Erro: 6."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    # Localizar o bloco de export (pre-check vive logo antes da estratégia 1 sidebar)
    idx = pw.find("# PRE-CHECK: se estamos em liquidacao.jsf")
    assert idx != -1, (
        "REGRESSÃO #80-T: bloco de export deve ter PRE-CHECK para liquidacao.jsf"
    )
    bloco = pw[idx:idx + 2500]
    assert "#80-T" in bloco, (
        "REGRESSÃO #80-T: pre-check de export deve ter marcador #80-T"
    )
    assert "_reabrir_calculo_via_recentes" in bloco, (
        "REGRESSÃO #80-T: pre-check deve fazer Recentes reopen ANTES do sidebar "
        "Exportar quando em liquidacao.jsf (conv de liquidação não exporta — Erro: 6)"
    )
    assert "recentes-pre+sidebar" in bloco, (
        "REGRESSÃO #80-T: pre-check deve marcar nav_exp='recentes-pre+sidebar' "
        "ao navegar Exportar a partir da conv fresca reaberta"
    )


def test_inv69_verba_manual_aguarda_drools_pos_save():
    """#80-V (MARIA THAYSNARA 0000632-89, 28/06/2026): verba Manual cujo save NÃO
    emite 'operação realizada com sucesso' (ex.: FGTS com base complexa PISO DA
    CATEGORIA) deixa o Drools processando reflexos em background, segurando o
    @Synchronized apresentadorVerbaDeCalculo por >3 min. Sem espera, a próxima
    verba dispara LockTimeout e é perdida — RUN 5/7 ficavam em 13/16 verbas
    (TEMPO A DISPOSICAO, 13º PROPORCIONAL, FÉRIAS PROPORCIONAIS faltando).

    FIX: ao detectar ausência de mensagem de sucesso em _lancar_verba_manual,
    aguardar 90s (wait_for_timeout) para o Drools finalizar antes de prosseguir.
    Validado RUN 7/8: 16/16 verbas criadas. NÃO reverter."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    fn_start = pw.find("def _lancar_verba_manual(")
    fn_end = pw.find("\n    def ", fn_start + 1)
    fn = pw[fn_start:fn_end]

    assert "#80-V" in fn, (
        "REGRESSÃO #80-V: _lancar_verba_manual deve ter marcador #80-V"
    )
    assert "90000" in fn, (
        "REGRESSÃO #80-V: _lancar_verba_manual deve aguardar 90s (wait_for_timeout 90000) "
        "após detectar ausência de mensagem de sucesso — Drools segura o lock por >3 min"
    )
    # A espera deve estar atrelada ao ramo de 'mensagem de sucesso não detectada'
    idx_msg = fn.find("mensagem de sucesso não detectada")
    assert idx_msg != -1, "REGRESSÃO #80-V: ramo de sucesso-não-detectado deve existir"
    assert "90000" in fn[idx_msg:idx_msg + 1600], (  # janela ampliada (#80-BU inseriu captura de msgs JSF antes do wait)
        "REGRESSÃO #80-V: o wait de 90s deve estar DENTRO do ramo de 'sucesso não "
        "detectado' (não incondicional — não atrasar verbas que salvam normalmente)"
    )


def test_inv70_expresso_batch_espera_botao_e_roteia_manual():
    """#80-W (proc. 0001876-87, 30/06/2026): no Expresso BATCH, logo após o
    Fechar+Reabrir pré-loop (#79), o botão lancamentoExpresso
    (rendered=#{apresentador.emModoListagem}) ainda não havia renderizado quando o
    bot procurou — e o `except` apenas fazia `return` SILENCIOSO. Resultado: as 8
    verbas nunca foram criadas, a listagem ficou VAZIA para sempre, e a liquidação
    abortou (cálculo travado em 'Confirmado', sem PJC).

    FIX (2 partes, NÃO REVERTER):
      1. Gate #80-H (_aguardar_servidor_ocioso) + wait-loop que re-navega via
         sidebar (resetando emModoListagem=true) até o botão ficar VISÍVEL antes
         de clicar — replicando a robustez já presente em _lancar_expresso_individual.
      2. Se o botão ainda não aparecer, rotear TODAS as verbas para o fallback
         Manual (_verbas_expresso_falhadas) em vez de `return` silencioso — assim
         as verbas são criadas e a liquidação não fica vazia."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    fn_start = pw.find("def _lancar_expresso_batch(")
    fn_end = pw.find("\n    def ", fn_start + 1)
    fn = pw[fn_start:fn_end]

    assert "#80-W" in fn, (
        "REGRESSÃO #80-W: _lancar_expresso_batch deve ter marcador #80-W"
    )
    assert "_aguardar_servidor_ocioso" in fn, (
        "REGRESSÃO #80-W: _lancar_expresso_batch deve chamar _aguardar_servidor_ocioso "
        "(gate #80-H) antes de procurar lancamentoExpresso (botão renderiza tarde pós-F+R)"
    )
    # O ramo de falha do clique NÃO pode ser um `return` silencioso — tem de rotear p/ Manual
    idx_fail = fn.find("click lancamentoExpresso falhou")
    assert idx_fail != -1, "REGRESSÃO #80-W: ramo de falha do clique deve existir"
    bloco_fail = fn[idx_fail:idx_fail + 400]
    assert "_verbas_expresso_falhadas = list(verbas)" in bloco_fail, (
        "REGRESSÃO #80-W: ao não encontrar lancamentoExpresso, _lancar_expresso_batch "
        "DEVE rotear TODAS as verbas para Manual (_verbas_expresso_falhadas = list(verbas)) "
        "em vez de `return` silencioso — senão a listagem fica vazia e a liquidação aborta"
    )


def test_inv71_execucao_limpa_cartao_vazio_antes_de_validar():
    """#80-X (proc. 0001876-87, 30/06/2026): a re-execução
    (executar_v2_como_generator) validava o JSON CRU com PreviaCalculoV2, sem o
    normalize/limpeza que a confirmação aplica. Se o JSON salvo tiver
    cartao_de_ponto = {ocorrencias_override: []} (objeto vazio que a UI da prévia
    inicializa no boot), Pydantic exige data_inicial/data_final → "validação
    Pydantic falhou" e a automação nem inicia.

    FIX: aplicar _limpar_cartao_ponto_vazio (+ normalize_v2_json) ANTES do
    model_validate na execução, idêntico ao path de confirmação — re-execuções
    sempre coerentes. NÃO REVERTER."""
    src = (REPO_ROOT / "modules" / "webapp_v2.py").read_text(encoding="utf-8")

    fn_start = src.find("def executar_v2_como_generator(")
    assert fn_start != -1, "executar_v2_como_generator deve existir"
    fn_end = src.find("\ndef ", fn_start + 1)
    fn = src[fn_start:fn_end]

    idx_validate = fn.find("PreviaCalculoV2.model_validate")
    assert idx_validate != -1, "execução deve validar com PreviaCalculoV2"
    antes = fn[:idx_validate]
    assert "_limpar_cartao_ponto_vazio" in antes, (
        "REGRESSÃO #80-X: executar_v2_como_generator deve chamar "
        "_limpar_cartao_ponto_vazio ANTES do model_validate — senão cartao vazio "
        "{ocorrencias_override:[]} quebra a validação e a automação nem inicia"
    )
    assert "normalize_v2_json" in antes, (
        "REGRESSÃO #80-X: executar_v2_como_generator deve normalizar (normalize_v2_json) "
        "ANTES do model_validate, igual ao path de confirmação"
    )

    # Comportamento: cartao vazio → None
    import importlib
    mod = importlib.import_module("modules.webapp_v2")
    p = mod._limpar_cartao_ponto_vazio({"cartao_de_ponto": {"ocorrencias_override": []}})
    assert p["cartao_de_ponto"] is None, (
        "REGRESSÃO #80-X: _limpar_cartao_ponto_vazio deve transformar cartao vazio em None"
    )


def test_inv72_salario_base_nao_e_historico_default():
    """#80-Y (proc. 0001876-87, 30/06/2026): "SALÁRIO BASE" NÃO pode estar em
    _HISTORICOS_DEFAULT. O commit e41b4ab (04/05/2026) assumia que o PJE-Calc
    auto-cria um histórico "SALÁRIO BASE" — FALSO. O PJE-Calc só auto-cria
    "ÚLTIMA REMUNERAÇÃO". Quando a prévia traz um histórico "SALÁRIO BASE" com
    valor real e verbas CALCULADO o referenciam (formula_calculado.base_calculo.
    historico_nome="SALÁRIO BASE", tipo=HISTORICO_SALARIAL — caso do 13º, FÉRIAS+1/3
    e HE de proc. 0001876-87.2025), pulá-lo deixava essas verbas SEM base salarial →
    liquidação bloqueada: "Falta selecionar pelo menos um Histórico Salarial" +
    "Campo obrigatório: Histórico Salarial" no save dos parâmetros.

    Removê-lo do skip faz o bot CRIAR o SALÁRIO BASE normalmente (fidelidade
    prévia↔automação). NÃO RE-ADICIONAR."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    import re
    m = re.search(r"_HISTORICOS_DEFAULT\s*=\s*\{(.*?)\}", pw, re.S)
    assert m, "_HISTORICOS_DEFAULT deve existir"
    corpo = m.group(1)
    assert "SALÁRIO BASE" not in corpo and "SALARIO BASE" not in corpo, (
        "REGRESSÃO #80-Y: 'SALÁRIO BASE' NÃO pode estar em _HISTORICOS_DEFAULT — "
        "o PJE-Calc não o auto-cria; pulá-lo deixa verbas CALCULADO sem base e "
        "bloqueia a liquidação. Ver caso proc. 0001876-87."
    )
    # ÚLTIMA REMUNERAÇÃO DEVE permanecer (genuinamente auto-criada pelo PJE-Calc)
    assert "REMUNERA" in corpo, (
        "REGRESSÃO #80-Y: 'ÚLTIMA REMUNERAÇÃO' deve PERMANECER em _HISTORICOS_DEFAULT "
        "(é o histórico genuinamente auto-criado pelo PJE-Calc)"
    )


def test_inv73_form_nao_carregou_sempre_recupera():
    """#80-Z (proc. 0001876-87, 30/06/2026): quando o form de Alteração da
    verba NÃO carrega (wait_for descricao falha), o recovery (LEVE goto + re-click,
    depois F+R) deve rodar SEMPRE — não só em wrong-page (principal.jsf). ANTES,
    quando a URL seguia em verba-calculo.jsf (form não renderizou por lock A4J
    transitório), caía num `return` SILENCIOSO ("de fato form não carregou") que
    PULAVA a verba sem ajustar parâmetros. Para CALCULADO (13º SALÁRIO de proc. 0001876-87.2025)
    isso deixava a base histórico sem selecionar → liquidação bloqueada com
    "Falta selecionar pelo menos um Histórico Salarial". NÃO REVERTER."""
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    fn_start = pw.find("def _configurar_parametros_pos_expresso(")
    assert fn_start != -1
    fn_end = pw.find("\n    def ", fn_start + 1)
    fn = pw[fn_start:fn_end]

    assert "#80-Z" in fn, (
        "REGRESSÃO #80-Z: _configurar_parametros_pos_expresso deve ter marcador #80-Z"
    )
    # O `return  # de fato form não carregou` (skip silencioso) NÃO pode voltar
    assert "de fato form não carregou" not in fn, (
        "REGRESSÃO #80-Z: o `return  # de fato form não carregou` foi removido — "
        "ele pulava a verba sem recovery quando o form não renderizava em "
        "verba-calculo.jsf. NÃO reintroduzir o gate wrong-page-only."
    )
    # #80-AA: o re-click pós-F+R deve esperar a listagem popular (linkParametrizar)
    assert "#80-AA" in fn, (
        "REGRESSÃO #80-AA: o recovery deve aguardar a listagem POPULAR "
        "(linkParametrizar presente) antes do re-click pós-F+R — senão o re-click "
        "roda com a listagem vazia (lock) e 'não acha' a verba (pulava o 13º)."
    )


def test_inv74_aviso_previo_divisor_30():
    """#80-AB (proc. 0001876-87): AVISO PRÉVIO CALCULADO deve usar divisor=30
    (base diária, Lei 12.506/2011 — aviso proporcional 30 + 3/ano). A IA emitia
    divisor=1/quantidade=1 ("1 mês") → só 30 dias, perdendo os proporcionais
    (33 dias deferidos saíram 30). Camadas: prompt + normalizer.
    """
    import importlib
    norm = importlib.import_module("modules.json_normalizer")
    # (1) divisor=1/qtd=1 → divisor=30/qtd=30 (valor preservado)
    d = {"verbas_principais": [{"nome_pjecalc": "AVISO PRÉVIO", "parametros": {
        "caracteristica": "AVISO_PREVIO", "valor": "CALCULADO",
        "formula_calculado": {"divisor": {"tipo": "OUTRO_VALOR", "valor": 1},
                              "quantidade": {"tipo": "INFORMADA", "valor": 1}}}}]}
    norm._norm_aviso_previo_divisor_30(d)
    fc = d["verbas_principais"][0]["parametros"]["formula_calculado"]
    assert fc["divisor"]["valor"] == 30.0, "REGRESSÃO #80-AB: divisor do aviso deve virar 30"
    assert fc["quantidade"]["valor"] == 30.0, "REGRESSÃO #80-AB: qtd deve escalar p/ preservar valor"
    # (2) já correto (30/33) preservado
    d2 = {"verbas_principais": [{"nome_pjecalc": "AVISO PRÉVIO", "parametros": {
        "caracteristica": "AVISO_PREVIO", "valor": "CALCULADO",
        "formula_calculado": {"divisor": {"tipo": "OUTRO_VALOR", "valor": 30},
                              "quantidade": {"tipo": "INFORMADA", "valor": 33}}}}]}
    norm._norm_aviso_previo_divisor_30(d2)
    fc2 = d2["verbas_principais"][0]["parametros"]["formula_calculado"]
    assert fc2["divisor"]["valor"] == 30 and fc2["quantidade"]["valor"] == 33, (
        "REGRESSÃO #80-AB: aviso já com divisor=30 deve ser preservado")
    # prompt tem a regra
    prompt = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "AVISO PRÉVIO (DIVISOR = 30" in prompt, (
        "REGRESSÃO #80-AB: prompt deve ter o invariante do divisor=30 do aviso")


def test_inv75_dano_moral_sumula_439_false():
    """#80-AC (proc. 0001876-87.2025): INDENIZAÇÃO POR DANO MORAL — Súmula 439 do TST deve ser
    False. Camadas: normalizer força false; bot desmarca (defensivo); prompt instrui.
    """
    import importlib
    norm = importlib.import_module("modules.json_normalizer")
    d = {"verbas_principais": [{"nome_pjecalc": "INDENIZAÇÃO POR DANO MORAL",
                                "parametros": {"juros_aplicar_sumula_439": True}}]}
    norm._norm_dano_moral_sumula_439_false(d)
    assert d["verbas_principais"][0]["parametros"]["juros_aplicar_sumula_439"] is False, (
        "REGRESSÃO #80-AC: normalizer deve forçar juros_aplicar_sumula_439=False no dano moral")
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    # #80-CD (28/07/2026): o campo real é o RADIO ocorrenciaAjuizamento
    # (JurosDoAjuizamentoEnum) — o #80-AC antigo chutava checkboxes
    # inexistentes e falhava em silêncio (Súmula 439 ficava sempre "Sim").
    assert "#80-CD" in pw and "ocorrenciaAjuizamento" in pw, (
        "REGRESSÃO #80-CD: bot deve marcar o radio ocorrenciaAjuizamento da Súmula 439")
    assert "OCORRENCIAS_VENCIDAS_E_VINCENDAS" in pw and "OCORRENCIAS_VENCIDAS" in pw, (
        "REGRESSÃO #80-CD: constantes reais do JurosDoAjuizamentoEnum removidas")
    assert "_marcar_radio_verificado(\"ocorrenciaAjuizamento\"" in pw, (
        "REGRESSÃO #80-CD: marcação sem verificação pós-AJAX (classe inv3)")
    prompt = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "SÚMULA 439 TST" in prompt or "Súmula nº 439" in prompt, (
        "REGRESSÃO #80-AC: prompt deve instruir Súmula 439=false no dano moral")


def test_inv76_deducao_valor_devido_zero_valida():
    """#80-AD (proc. 0000030-98): verba de DEDUÇÃO (VALOR PAGO / DEVOLUÇÃO) tem
    valor_devido=0 e o valor em valor_pago.valor_brl. Antes, isso travava o
    /confirmar da prévia: (a) o validador exigia valor_devido.valor_informado_brl>0
    sem exceção; (b) ValorDevidoInformado tinha Field(gt=0); (c) o normalizer só
    migrava valor→valor_pago quando valor_pago estava vazio (a IA punha em ambos,
    com valor_devido.tipo=CALCULADO → parseava errado). Fix 3 pontos:
    normalizer canoniza (valor_devido INFORMADO/0), Field ge=0, validator isenta
    dedução (valor_pago>0). NÃO REVERTER."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")
    W = importlib.import_module("modules.webapp_v2")
    # dedução com valor em AMBOS + tipo CALCULADO no valor_devido (caso proc. 0000030-98.2026)
    d = {"verbas_principais": [{
        "nome_pjecalc": "DEDUCAO - ACERTO RESCISORIO", "expresso_alvo": "VALOR PAGO - NÃO TRIBUTÁVEL",
        "parametros": {"valor": "INFORMADO",
                       "valor_devido": {"tipo": "CALCULADO", "valor_informado_brl": 4061.13},
                       "valor_pago": {"tipo": "INFORMADO", "valor_brl": 4061.13}}}]}
    nd = N.normalize_v2_json(d)
    v = nd["verbas_principais"][0]["parametros"]
    assert v["valor_devido"]["tipo"] == "INFORMADO", "normalizer deve canonizar valor_devido p/ INFORMADO"
    assert v["valor_devido"]["valor_informado_brl"] == 0.0, "dedução: valor_devido deve ser 0"
    assert v["valor_pago"]["valor_brl"] == 4061.13, "valor da dedução fica em valor_pago"
    # ParametrosVerba aceita a dedução (valor_devido=0 + valor_pago>0)
    W._pm.ParametrosVerba.model_validate(v)  # não deve levantar
    # A validação de COMPLETUDE (meta.validacao) TAMBÉM deve isentar a dedução
    # (2ª camada — mesma regra). Guard estrutural no código do schema:
    schema_src = (REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py").read_text(encoding="utf-8")
    idx_compl = schema_src.find("def _validate_completude")
    assert idx_compl != -1
    bloco_compl = schema_src[idx_compl: idx_compl + 4000]
    assert "EXCEÇÃO DEDUÇÃO" in bloco_compl and "_eh_deducao" in bloco_compl, (
        "REGRESSÃO #80-AD: a validação de completude deve isentar verbas de "
        "dedução (valor_devido=0 + valor_pago>0) — senão a prévia fica INCOMPLETA")
    # regressão: INFORMADO sem valor nenhum (nem devido nem pago) ainda falha
    import pytest as _pt
    with _pt.raises(Exception):
        W._pm.ParametrosVerba.model_validate({
            "valor": "INFORMADO",
            "valor_devido": {"tipo": "INFORMADO", "valor_informado_brl": 0},
            "valor_pago": {"tipo": "INFORMADO", "valor_brl": 0}})


def test_inv77_divisor_cartao_para_carga_horaria():
    """#80-AF (proc. 0000030-98): divisor=IMPORTADA_DO_CARTAO em verba CALCULADO
    (ex.: ADICIONAL NOTURNO) trava o save ("Campo obrigatório: Cartão de Ponto" —
    o bot só vincula a coluna da QUANTIDADE) e gera "divisor zero". O divisor é a
    CARGA HORÁRIA mensal fixa. Normalizer coage → OUTRO_VALOR (carga do cartão ou
    220); quantidade segue IMPORTADA_DO_CARTAO. NÃO REVERTER."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")
    # com carga horária no cartão → usa ela
    d = {
        "cartoes_de_ponto": [{"jornada_padrao": {"jornada_mensal_media": "181,00"}}],
        "verbas_principais": [{"nome_pjecalc": "ADICIONAL NOTURNO 20%", "parametros": {
            "valor": "CALCULADO",
            "formula_calculado": {
                "divisor": {"tipo": "IMPORTADA_DO_CARTAO", "valor": None},
                "quantidade": {"tipo": "IMPORTADA_DO_CARTAO", "valor": 1},
                "multiplicador": 0.20}}}],
    }
    N._norm_divisor_cartao_para_carga_horaria(d)
    fc = d["verbas_principais"][0]["parametros"]["formula_calculado"]
    assert fc["divisor"]["tipo"] == "OUTRO_VALOR" and fc["divisor"]["valor"] == 181.0
    assert fc["quantidade"]["tipo"] == "IMPORTADA_DO_CARTAO", "quantidade segue do cartão"
    # sem cartão → default 220
    d2 = {"verbas_principais": [{"nome_pjecalc": "X", "parametros": {
        "valor": "CALCULADO", "formula_calculado": {
            "divisor": {"tipo": "IMPORTADA_DO_CARTAO"}, "quantidade": {"tipo": "INFORMADA", "valor": 1}}}}]}
    N._norm_divisor_cartao_para_carga_horaria(d2)
    assert d2["verbas_principais"][0]["parametros"]["formula_calculado"]["divisor"]["valor"] == 220.0
    # prompt tem a regra
    prompt = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "NUNCA `divisor=IMPORTADA_DO_CARTAO`" in prompt


def test_inv78_reflexos_pos_contratuais_manual_verificado():
    """#80-AG (proc. 0000706-46, estabilidade gestante, 02/07/2026): os 3
    reflexos manuais da indenização de estabilidade NÃO foram criados. Cadeia:
    (a) IA emitiu estrategia=checkbox_painel, mas o PJE-Calc não pré-cadastra
    candidatos p/ verba adaptada pós-contratual → ×3 tentativas de checkbox
    inúteis; (b) 13º: form Manual quebrou mid-fill (A4J do integralizarBase
    re-renderizou; radio quantidade + salvar sumiram); (c) Férias: listagem em
    LockTimeout → principal não encontrada → pulado SEM tentar o Manual;
    (d) FGTS: "criado" no log SEM verificação — AUSENTE do PJC.

    Defesas (3 camadas — NÃO REVERTER):
    1. Normalizer coage reflexos de verba pós-contratual p/ estrategia=manual
       + característica default + período da principal.
    2. Prompt instrui estrategia "manual" p/ pós-contratual.
    3. Bot: _criar_reflexo_manual com retry ×3 + persistência CONFIRMADA na
       listagem (ground truth); pass deferido #80-J vai DIRETO ao Manual."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")

    # (1) normalizer — detecção por período pós-demissão E por nome ESTABILIDADE
    d = {
        "parametros_calculo": {"data_demissao": "23/12/2025"},
        "verbas_principais": [{
            "nome_pjecalc": "INDENIZAÇÃO SUBSTITUTIVA — ESTABILIDADE GESTANTE",
            "nome_sentenca": "estabilidade",
            "parametros": {"periodo_inicio": "23/01/2026", "periodo_fim": "01/01/2027"},
            "reflexos": [
                {"nome": "13º Salário sobre Indenização", "estrategia_reflexa": "checkbox_painel",
                 "parametros_override": None},
                {"nome": "Férias + 1/3 sobre Indenização", "estrategia_reflexa": "checkbox_painel",
                 "parametros_override": None},
                {"nome": "FGTS sobre Indenização", "estrategia_reflexa": "checkbox_painel",
                 "parametros_override": None},
            ],
        }],
    }
    N._norm_reflexos_pos_contratuais_manual(d)
    rs = d["verbas_principais"][0]["reflexos"]
    assert all(r["estrategia_reflexa"] == "manual" for r in rs), (
        "REGRESSÃO #80-AG: reflexos pós-contratuais devem virar estrategia=manual")
    cars = {r["nome"].split(" ")[0]: r["parametros_override"]["caracteristica"] for r in rs}
    # #80-AG-11: TODOS COMUM — FERIAS/DECIMO_TERCEIRO travam a ocorrência
    # (disabled) em valores que o PJE-Calc rejeita p/ período pós-demissão.
    assert cars["13º"] == "COMUM"
    assert cars["Férias"] == "COMUM"
    assert cars["FGTS"] == "COMUM"
    assert all(r["parametros_override"]["periodo_inicio"] == "23/01/2026" for r in rs)
    # #80-AG-9: ocorrência MENSAL obrigatória (PJE-Calc rejeita data final >
    # demissão p/ ocorrências ≠ Mensal; o reflexo pós-contratual exige o
    # período além da demissão)
    assert all(r["parametros_override"]["ocorrencia_pagamento"] == "MENSAL" for r in rs), (
        "REGRESSÃO #80-AG-9: reflexo pós-contratual deve ter ocorrencia_pagamento=MENSAL")

    # verba NÃO pós-contratual não é tocada
    d2 = {"parametros_calculo": {"data_demissao": "23/12/2025"},
          "verbas_principais": [{"nome_pjecalc": "HORAS EXTRAS 50%",
                                 "parametros": {"periodo_inicio": "01/01/2025"},
                                 "reflexos": [{"nome": "RSR sobre HE",
                                               "estrategia_reflexa": "checkbox_painel",
                                               "parametros_override": None}]}]}
    N._norm_reflexos_pos_contratuais_manual(d2)
    assert d2["verbas_principais"][0]["reflexos"][0]["estrategia_reflexa"] == "checkbox_painel", (
        "REGRESSÃO #80-AG: verba comum (pré-demissão) não pode ser coagida")

    # (2) prompt
    prompt = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "REFLEXOS DE VERBA PÓS-CONTRATUAL" in prompt

    # (3) bot — save cego proibido; persistência verificada; deferido vai direto
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fn_start = pw.find("def _criar_reflexo_manual(")
    fn = pw[fn_start:pw.find("\n    def _criar_reflexo_manual_tentativa")]
    assert "#80-AG" in fn and "_verificar_verba_na_listagem" in fn, (
        "REGRESSÃO #80-AG: _criar_reflexo_manual deve verificar persistência na listagem")
    assert "def _verificar_verba_na_listagem" in pw
    tent_start = pw.find("def _criar_reflexo_manual_tentativa(")
    tent = pw[tent_start:pw.find("\n    def ", tent_start + 1)]
    assert "_aguardar_servidor_ocioso" in tent, (
        "REGRESSÃO #80-AG: tentativa deve ter gate #80-H")
    assert "tipoDaQuantidade" in tent and "integralizar" in tent.lower(), (
        "REGRESSÃO #80-AG: tentativa deve aguardar re-render pós-integralizarBase")
    assert "_aguardar_operacao_sucesso" in tent, (
        "REGRESSÃO #80-AG: save do reflexo deve verificar mensagem de sucesso")
    # Vínculo da verba PRINCIPAL (mini-crud "Verba *" — causa raiz "Campo
    # obrigatório: Verba"): select baseVerbaDeCalculo + incluirItemProp,
    # SEMPRE após tipoDeVerba=REFLEXO (que limpa a lista no bean)
    assert "_vincular_verba_principal_no_reflexo" in tent, (
        "REGRESSÃO #80-AG: tentativa deve vincular a verba principal ao reflexo")
    assert "def _vincular_verba_principal_no_reflexo" in pw
    vinc_start = pw.find("def _vincular_verba_principal_no_reflexo(")
    vinc = pw[vinc_start:pw.find("\n    def ", vinc_start + 1)]
    assert "baseVerbaDeCalculo" in vinc and "incluirItemProp" in vinc, (
        "REGRESSÃO #80-AG: vínculo usa select baseVerbaDeCalculo + incluirItemProp")
    assert "excluirItem" in vinc, (
        "REGRESSÃO #80-AG: vínculo deve VERIFICAR o item na lista re-renderizada")
    # ordem: vínculo depois do tipoDeVerba=REFLEXO (que dá clear na lista)
    assert tent.find("tipoDeVerba") < tent.find("_vincular_verba_principal_no_reflexo"), (
        "REGRESSÃO #80-AG: vincular DEPOIS de tipoDeVerba=REFLEXO (clear da lista)")


def test_inv79_reflexos_he_expresso_nao_manual():
    """#80-AJ (proc. 0000905-05, 02/07/2026): reflexos de HORAS EXTRAS
    (verba IN-CONTRATO) devem ser SEMPRE Expresso (checkbox_painel) — o
    lançamento MANUAL é EXCEÇÃO reservada a verba pós-contratual (estabilidade).

    Dos 5 reflexos da HE, 2 caíram no manual indevido:
    (1) RSR — a IA qualificou o alvo com "(COMISSIONISTA)"; o rótulo do checkbox
        no painel NÃO tem o parêntese → o matcher includes() falhou (alvo mais
        longo que o rótulo) → fallback manual.
    (2) FGTS — "FGTS SOBRE X" NÃO é checkbox de reflexo; o FGTS incide via a
        seção FGTS (SOBRE_O_TOTAL_DEVIDO). Reflexo à parte = dupla contagem, sem
        checkbox → manual → falha.

    Defesas (NÃO REVERTER):
    - Normalizer `_norm_reflexos_expresso_saneados`: saneia o alvo (remove
      qualificador entre parênteses) e REMOVE reflexos "FGTS SOBRE X". Só toca
      `checkbox_painel` — reflexos `manual` (pós-contratual) intocados.
    - Bot: `alvo_cands` também tenta a variante sem parênteses."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")

    # (1) HE in-contrato — RSR saneado, FGTS removido, demais preservados
    d = {
        "parametros_calculo": {"data_demissao": "23/12/2025"},
        "verbas_principais": [{
            "nome_pjecalc": "HORAS EXTRAS 50%",
            "parametros": {"periodo_inicio": "01/01/2025", "periodo_fim": "23/12/2025"},
            "reflexos": [
                {"nome": "RSR sobre HE 50%", "estrategia_reflexa": "checkbox_painel",
                 "expresso_reflex_alvo": "REPOUSO SEMANAL REMUNERADO (COMISSIONISTA) SOBRE HORAS EXTRAS 50%"},
                {"nome": "Aviso sobre HE 50%", "estrategia_reflexa": "checkbox_painel",
                 "expresso_reflex_alvo": "AVISO PRÉVIO SOBRE HORAS EXTRAS 50%"},
                {"nome": "FGTS sobre HE 50%", "estrategia_reflexa": "checkbox_painel",
                 "expresso_reflex_alvo": "FGTS SOBRE HORAS EXTRAS 50%"},
            ],
        }],
    }
    N._norm_reflexos_expresso_saneados(d)
    rs = d["verbas_principais"][0]["reflexos"]
    nomes = [r["nome"] for r in rs]
    assert "FGTS sobre HE 50%" not in nomes, (
        "REGRESSÃO #80-AJ: reflexo 'FGTS SOBRE X' deve ser REMOVIDO (incide via seção FGTS)")
    assert len(rs) == 2, "REGRESSÃO #80-AJ: RSR e Aviso preservados, FGTS removido"
    rsr = next(r for r in rs if r["nome"].startswith("RSR"))
    assert "(" not in rsr["expresso_reflex_alvo"], (
        "REGRESSÃO #80-AJ: qualificador entre parênteses deve ser saneado do alvo")
    assert rsr["expresso_reflex_alvo"] == "REPOUSO SEMANAL REMUNERADO SOBRE HORAS EXTRAS 50%"
    assert all(r["estrategia_reflexa"] == "checkbox_painel" for r in rs), (
        "REGRESSÃO #80-AJ: reflexos de HE devem permanecer Expresso, NUNCA manual")

    # (2) reflexo MANUAL (pós-contratual) NÃO é tocado — inclusive FGTS manual
    d2 = {
        "verbas_principais": [{
            "nome_pjecalc": "INDENIZAÇÃO — ESTABILIDADE",
            "reflexos": [
                {"nome": "FGTS sobre Indenização", "estrategia_reflexa": "manual",
                 "expresso_reflex_alvo": "FGTS SOBRE INDENIZAÇÃO"},
            ],
        }],
    }
    N._norm_reflexos_expresso_saneados(d2)
    r2 = d2["verbas_principais"][0]["reflexos"]
    assert len(r2) == 1 and r2[0]["estrategia_reflexa"] == "manual", (
        "REGRESSÃO #80-AJ: reflexo FGTS MANUAL (estabilidade) NÃO pode ser removido")

    # (3) pipeline completo é idempotente e mantém a distinção
    out = N.normalize_v2_json(d)
    out2 = N.normalize_v2_json(out)
    import json as _json
    assert _json.dumps(out, sort_keys=True) == _json.dumps(out2, sort_keys=True), (
        "REGRESSÃO #80-AJ: normalize_v2_json não é idempotente")

    # (4) bot — alvo_cands tenta variante sem parênteses
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "#80-AJ" in pw and "alvo_cands" in pw, (
        "REGRESSÃO #80-AJ: bot deve gerar candidatos sem parênteses no matcher de reflexo")


def test_inv80_reconciliacao_fidelidade_previa_pjc():
    """#80-AK/#80-AN (proc. 0000905-05, 02-03/07/2026): reflexo/verba da prévia
    que falha na automação era perdido SILENCIOSAMENTE. Regra do usuário:
    "fidelidade 100% entre a prévia e a automação".

    Guarda estrutural `_reconciliar_fidelidade_pjc`: após exportar, lê o PJC e
    reconcilia contra a prévia. #80-AN: lê o `<nome>` COMPLETO do reflexo (o
    `<descricao>` vem truncado a 50 sem "SOBRE X") e casa por SUBCONJUNTO DE
    TOKENS (tolera "E FERIADO" que a prévia não tem; e um reflexo "X SOBRE Y" não
    casa o principal "X" sozinho). Detecta FALTANTES + DUPLICADOS + EXTRAS
    (over-emissão). READ-ONLY."""
    import io
    import zipfile
    import types
    import importlib
    mod = importlib.import_module("modules.playwright_v2")
    Bot = mod.PlaywrightAutomatorV2

    norm = Bot._norm_desc_fidelidade
    assert norm("13º SALÁRIO SOBRE INDENIZAÇÃO") == norm("13&#186; SAL&#193;RIO SOBRE INDENIZA&#199;&#195;O"), (
        "REGRESSÃO #80-AK: normalização deve casar entidade HTML com acento unicode")

    def _pjc(verbas_desc, reflexos_nome):
        """PJC sintético: verbas via <descricao>, reflexos ATIVOS via <Reflexo><nome>."""
        buf = io.BytesIO()
        xml = "<root>"
        for d in verbas_desc:
            xml += f"<descricao>{d}</descricao>"
        for n in reflexos_nome:
            xml += f"<Reflexo><nome>{n}</nome><descricao>{n[:36]}</descricao></Reflexo>"
        xml += "</root>"
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("CALC.PJC", xml.encode("iso-8859-1", "replace"))
        return buf.getvalue()

    def _fake_self(reflexos):
        logs: list[str] = []
        v = types.SimpleNamespace(
            nome_pjecalc="HORAS EXTRAS 50%", expresso_alvo="HORAS EXTRAS 50%",
            reflexos=reflexos)
        fs = types.SimpleNamespace(
            previa=types.SimpleNamespace(verbas_principais=[v]),
            log=logs.append,
            _norm_desc_fidelidade=Bot._norm_desc_fidelidade,
            _STOP_FID=Bot._STOP_FID)
        fs._tokens_fidelidade = types.MethodType(Bot._tokens_fidelidade, fs)
        return fs, logs

    R = lambda nome, alvo: types.SimpleNamespace(nome=nome, expresso_reflex_alvo=alvo)

    # (1) PJC completo — e o RSR do painel tem "E FERIADO" que a prévia NÃO tem:
    # o match por TOKENS casa mesmo assim (o prefixo falharia). Fidelidade 100%.
    refl = [R("RSR sobre HE", "REPOUSO SEMANAL REMUNERADO SOBRE HORAS EXTRAS 50%"),
            R("Aviso sobre HE", "AVISO PRÉVIO SOBRE HORAS EXTRAS 50%")]
    fs, logs = _fake_self(refl)
    res = Bot._reconciliar_fidelidade_pjc(fs, _pjc(
        ["HORAS EXTRAS 50%"],
        ["REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE HORAS EXTRAS 50%",
         "AVISO PRÉVIO SOBRE HORAS EXTRAS 50%"]))
    assert res["ok"] and not res["reflexos_faltantes"], (
        "REGRESSÃO #80-AN: token-match deve casar RSR com 'E FERIADO' (prefixo falharia)")
    assert any("fidelidade 100%" in l for l in logs)

    # (2) reflexo "X SOBRE Y" NÃO pode casar o principal "X" sozinho.
    fs, logs = _fake_self([R("Aviso sobre HE", "AVISO PRÉVIO SOBRE HORAS EXTRAS 50%")])
    res = Bot._reconciliar_fidelidade_pjc(fs, _pjc(["HORAS EXTRAS 50%", "AVISO PRÉVIO"], []))
    assert res["reflexos_faltantes"], (
        "REGRESSÃO #80-AN: reflexo não pode ser dado como presente casando só o principal")

    # (3) DUPLICADO — mesmo reflexo aparece 2x no PJC (Manual + Expresso)
    fs, logs = _fake_self([R("Férias sobre HE", "FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%")])
    res = Bot._reconciliar_fidelidade_pjc(fs, _pjc(
        ["HORAS EXTRAS 50%"],
        ["FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%",
         "FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50% SOBRE HORAS EXTRAS 50%"]))
    assert res["reflexos_duplicados"] and not res["ok"], (
        "REGRESSÃO #80-AN: reflexo em dobro deve ser flagrado como DUPLICADO")
    assert any("DUPLICADOS" in l for l in logs)

    # (4) EXTRA — reflexo ativo no PJC que NÃO estava na prévia (over-emissão)
    fs, logs = _fake_self([R("Aviso sobre HE", "AVISO PRÉVIO SOBRE HORAS EXTRAS 50%")])
    res = Bot._reconciliar_fidelidade_pjc(fs, _pjc(
        ["HORAS EXTRAS 50%"],
        ["AVISO PRÉVIO SOBRE HORAS EXTRAS 50%",
         "MULTA DO ARTIGO 477 DA CLT SOBRE HORAS EXTRAS 50%"]))
    assert any("MULTA" in e for e in res["reflexos_extras"]) and not res["ok"], (
        "REGRESSÃO #80-AN: reflexo ativo fora da prévia deve ser flagrado como EXTRA")
    assert any("EXTRAS" in l for l in logs)

    # (5) wiring: chamado após gravar o PJC
    assert "_reconciliar_fidelidade_pjc(pjc_bytes)" in PLAYWRIGHT_V2, (
        "REGRESSÃO #80-AK: reconciliação deve ser chamada após exportar o PJC")

    # (6) #80-AS — MULTA 467 ativada pela flag fgts.multa_artigo_467 NÃO é extra
    fs, logs = _fake_self([R("Aviso sobre HE", "AVISO PRÉVIO SOBRE HORAS EXTRAS 50%")])
    fs.previa.fgts = types.SimpleNamespace(multa_artigo_467=True)
    res = Bot._reconciliar_fidelidade_pjc(fs, _pjc(
        ["HORAS EXTRAS 50%"],
        ["AVISO PRÉVIO SOBRE HORAS EXTRAS 50%",
         "MULTA DO ARTIGO 467 DA CLT SOBRE HORAS EXTRAS 50%"]))
    assert not res["reflexos_extras"] and res["ok"], (
        "REGRESSÃO #80-AS: MULTA 467 via flag fgts.multa_artigo_467 é ESPERADA, não extra")
    # e o desmarcador #80-AQ também a preserva
    dm = PLAYWRIGHT_V2.split("def _desmarcar_reflexos_extras(")[1].split("\n    def ")[0]
    assert "multa_artigo_467" in dm, (
        "REGRESSÃO #80-AS: _desmarcar_reflexos_extras deve preservar MULTA 467 da flag FGTS")


def test_inv81_painel_vazio_reancora_e_dedup_manual():
    """#80-AO (proc. 0000905-05, 03/07/2026): o reflexo Férias caiu no Manual
    porque o painel 'Exibir' voltou VAZIO (0 checkboxes) num glitch de re-render
    Seam — e o defer-pro-Manual criou uma 2ª cópia (DUPLICADO → dupla contagem),
    já que o Expresso também acabou marcando o Férias.

    Dois fixes estruturais (NÃO REVERTER):
    1. PAINEL VAZIO (0 checkboxes) ≠ 'meu checkbox não está entre N' → re-ancorar
       na listagem (sidebar) + gate servidor-ocioso antes de reabrir o painel,
       com mais tentativas (5), em vez de deferir logo pro Manual.
    2. DEDUP: antes de criar reflexo via Manual, se um equivalente já está na
       listagem (match por tokens, tolera 'E FERIADO'), pular a criação."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    # (1) painel-vazio: re-âncora quando 0 checkboxes disponíveis
    sec = src.split("def _configurar_reflexo")[1].split("\n    def ")[0]
    assert "#80-AO" in sec and "len(_lbls) == 0" in sec, (
        "REGRESSÃO #80-AO: painel VAZIO (0 checkboxes) deve disparar re-âncora dedicada")
    assert "_MAX_REFL_TENT = 5" in sec, (
        "REGRESSÃO #80-AO: painel-vazio transiente precisa de mais tentativas")
    assert "li_calculo_verbas" in sec[sec.index("len(_lbls) == 0"):], (
        "REGRESSÃO #80-AO: re-âncora do painel-vazio deve re-navegar à listagem")

    # (2) dedup: _criar_reflexo_manual pula se já presente
    cm = src.split("def _criar_reflexo_manual(")[1].split("\n    def ")[0]
    assert "_reflexo_ja_na_listagem" in cm and "return True" in cm, (
        "REGRESSÃO #80-AO: _criar_reflexo_manual deve pular (dedup) se já presente")
    assert "def _reflexo_ja_na_listagem" in src
    dd = src.split("def _reflexo_ja_na_listagem(")[1].split("\n    def ")[0]
    assert "_tokens_fidelidade" in dd and "SOBRE" in dd, (
        "REGRESSÃO #80-AO: dedup usa match por tokens e só considera linhas de reflexo")
    # #80-AT: a linha do candidato existe mesmo DESMARCADA — o dedup só pode
    # dar "já presente" se o checkbox estiver MARCADO (ou linha sem checkbox =
    # verba real). Senão o Manual é pulado e o reflexo se perde silenciosamente.
    assert "marcado" in dd and "temCb" in dd, (
        "REGRESSÃO #80-AT: dedup deve exigir checkbox MARCADO p/ linha de candidato")


def test_inv82_limpar_verbas_inicio_limpo():
    """#80-AP (proc. 0000905-05, 03/07/2026): o PJE-Calc Cidadão NÃO tem UI de
    excluir cálculo, então cada re-run do MESMO processo reabria o mesmo cálculo
    e ACUMULAVA verbas/reflexos → duplicados (Férias ×2) e extras (multa 477 não
    deferido). Fix: no início de fase_verbas, remover TODAS as verbas do cálculo
    reaberto (início limpo). No-op em cálculo fresco (0 verbas); pulado em modo
    TESTE (reabre cálculo existente de propósito).

    NÃO REVERTER: usa o linkExcluir com o truque `lista.push(id)` (mesma lógica
    do confirma() do PJE-Calc) p/ excluir sem o modal jConfirm; gate #80-H entre
    exclusões."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    # chamado no início de fase_verbas, guardado por modo teste
    fv = src.split("def fase_verbas(")[1].split("\n    def ")[0]
    assert "_limpar_verbas_do_calculo()" in fv and "#80-AP" in fv, (
        "REGRESSÃO #80-AP: fase_verbas deve limpar verbas pré-existentes (início limpo)")
    assert "_calculo_teste_processo" in fv, (
        "REGRESSÃO #80-AP: limpeza deve ser PULADA em modo teste (reabre calc de propósito)")

    lv = src.split("def _limpar_verbas_do_calculo(")[1].split("\n    def ")[0]
    assert "linkExcluir" in lv and "lista.push" in lv, (
        "REGRESSÃO #80-AP: exclusão via linkExcluir + truque lista.push (sem modal jConfirm)")
    assert "verbaSelecionada" in lv, (
        "REGRESSÃO #80-AP: só excluir linhas de verba PRINCIPAL")
    assert "_aguardar_servidor_ocioso" in lv, (
        "REGRESSÃO #80-AP: gate #80-H entre exclusões (Drools/LockTimeout)")


def test_inv84_expresso_alvo_sempre_canonico():
    """#80-AR (regra do usuário, 04/07/2026): em expresso_direto/adaptado, o
    `expresso_alvo` DEVE ser o nome CANÔNICO EXATO do rol das 54 verbas — é por
    ele que a automação localiza o checkbox da tela Expresso, independentemente
    do `nome_pjecalc` renomeado pós-lançamento (EXPRESSO_ADAPTADO).

    Salvaguarda no normalizer (ANTES da prévia): (1) coage variações sutis p/
    o canônico; (2) se a IA pôs o nome RENOMEADO no alvo, resolve via
    nome_pjecalc/nome_sentenca; (3) se NADA resolver, rebaixa p/ manual (o
    Expresso jamais acharia o checkbox). NÃO REVERTER."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")

    def _verba(alvo, nome, estrategia="expresso_adaptado", sentenca=None):
        return {"nome_pjecalc": nome, "nome_sentenca": sentenca or nome,
                "expresso_alvo": alvo, "estrategia_preenchimento": estrategia,
                "parametros": {}}

    d = {"verbas_principais": [
        # (1) variação sutil (sem acento) → coagida p/ canônico
        _verba("INDENIZACAO ADICIONAL", "ESTABILIDADE GESTANTE"),
        # (2) IA pôs o nome RENOMEADO no alvo; canônico está no nome_pjecalc
        _verba("DANO MATERIAL — DESPESAS MÉDICAS", "INDENIZAÇÃO POR DANO MATERIAL"),
        # (3) nada resolve → rebaixa p/ manual
        _verba("VERBA INVENTADA XPTO", "PENALIDADE NORMATIVA CLÁUSULA 9",
               sentenca="penalidade da norma coletiva"),
        # (4) canônico exato → intocado
        _verba("HORAS EXTRAS 50%", "HORAS EXTRAS 50%", estrategia="expresso_direto"),
        # (5) manual não é tocado (mesmo com alvo estranho)
        _verba("QUALQUER COISA", "VERBA MANUAL", estrategia="manual"),
    ]}
    N._norm_expresso_alvo_canonico(d)
    vs = d["verbas_principais"]

    assert vs[0]["expresso_alvo"].strip() == "INDENIZAÇÃO ADICIONAL", (
        "REGRESSÃO #80-AR: variação do canônico deve ser coagida (acento)")
    assert vs[0]["estrategia_preenchimento"] == "expresso_adaptado"

    assert vs[1]["expresso_alvo"].strip() == "INDENIZAÇÃO POR DANO MATERIAL", (
        "REGRESSÃO #80-AR: alvo com nome renomeado deve resolver via nome_pjecalc")

    assert vs[2]["estrategia_preenchimento"] == "manual", (
        "REGRESSÃO #80-AR: alvo irresolvível deve rebaixar p/ manual")

    assert vs[3]["expresso_alvo"] == "HORAS EXTRAS 50%"
    assert vs[4]["expresso_alvo"] == "QUALQUER COISA" and \
        vs[4]["estrategia_preenchimento"] == "manual"

    # registrado no pipeline (antes da prévia) + invariante no prompt
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_expresso_alvo_canonico(data)" in src.split("def normalize_v2_json")[1], (
        "REGRESSÃO #80-AR: salvaguarda fora do normalize_v2_json")
    prompt = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "NOME CANÔNICO EXATO" in prompt, (
        "REGRESSÃO #80-AR: invariante do expresso_alvo canônico removido do prompt")


def test_inv85_integridade_referencial_historicos():
    """#80-AZ (0000544-51, 04/07/2026): a IA emitiu
    base_calculo.historico_nome='SALARIO BASE ACUMULO' mas o historico_salarial
    só tem 'SALARIO BASE' — referência SOLTA → select nunca tem a opção → save
    da verba rejeitado → liquidação bloqueada após 25min de run.

    Normalizer (ANTES da prévia): referência inexistente com EXATAMENTE 1
    candidato por continência → coagida; sem candidato único → ERROR explícito
    (sem coerção às cegas). NÃO REVERTER."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")

    def _dados(ref_base, ref_vp=None, historicos=("SALARIO BASE", "ÚLTIMA REMUNERAÇÃO")):
        return {
            "historico_salarial": [{"nome": h} for h in historicos],
            "verbas_principais": [{
                "nome_pjecalc": "ACUMULO DE FUNCAO",
                "parametros": {
                    "formula_calculado": {"base_calculo": {
                        "tipo": "HISTORICO_SALARIAL", "historico_nome": ref_base}},
                    "valor_pago": {"tipo": "CALCULADO",
                                   "base_historico_nome": ref_vp},
                },
            }],
        }

    # (1) sufixo inventado → coerção por continência (caso real 0000544-51)
    d = _dados("SALARIO BASE ACUMULO")
    N._norm_integridade_historicos(d)
    bc = d["verbas_principais"][0]["parametros"]["formula_calculado"]["base_calculo"]
    assert bc["historico_nome"] == "SALARIO BASE", (
        "REGRESSÃO #80-AZ: referência com sufixo inventado deve coagir p/ o histórico real")

    # (2) valor_pago.base_historico_nome também é saneado
    d = _dados("SALARIO BASE", ref_vp="ULTIMA REMUNERACAO DO AUTOR")
    N._norm_integridade_historicos(d)
    vp = d["verbas_principais"][0]["parametros"]["valor_pago"]
    assert vp["base_historico_nome"] == "ÚLTIMA REMUNERAÇÃO"

    # (3) referência válida (só acento/caixa) → normalizada p/ o nome real, sem ruído
    d = _dados("salario base")
    N._norm_integridade_historicos(d)
    assert d["verbas_principais"][0]["parametros"]["formula_calculado"][
        "base_calculo"]["historico_nome"] == "SALARIO BASE"

    # (4) ambíguo (2 candidatos por continência) → NÃO coage às cegas
    d = _dados("SALARIO", historicos=("SALARIO BASE", "SALARIO PARADIGMA"))
    N._norm_integridade_historicos(d)
    assert d["verbas_principais"][0]["parametros"]["formula_calculado"][
        "base_calculo"]["historico_nome"] == "SALARIO", (
        "REGRESSÃO #80-AZ: referência ambígua não pode ser coagida às cegas")

    # (5) registrado no pipeline
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_integridade_historicos(data)" in src.split("def normalize_v2_json")[1]


def test_inv83_desmarca_reflexos_extras_auto_gerados():
    """#80-AQ (proc. 0000905-05, 03/07/2026): o PJE-Calc AUTO-GERA o reflexo
    "MULTA 477 SOBRE HE" (ativa o candidato) quando há verba principal MULTA 477
    + HE com reflexos — mesmo NÃO estando na prévia. Confirmado em cálculo FRESCO
    (não é acumulação). Regra do usuário: reflexo só se a sentença determinar.

    Fix: após marcar os reflexos da prévia e ANTES do save de parâmetros,
    _desmarcar_reflexos_extras desmarca os checkboxes ATIVOS cujo texto NÃO casa
    (por tokens) nenhum reflexo da prévia. NÃO REVERTER."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    # chamado no fluxo pós-marcação de reflexos (antes do save)
    sec = src.split("def _configurar_parametros_pos_expresso(")[1].split("\n    def ")[0]
    assert "_desmarcar_reflexos_extras(v)" in sec and "#80-AQ" in sec, (
        "REGRESSÃO #80-AQ: pós-Expresso deve desmarcar reflexos extras auto-gerados")

    dm = src.split("def _desmarcar_reflexos_extras(")[1].split("\n    def ")[0]
    assert "_tokens_fidelidade" in dm, (
        "REGRESSÃO #80-AQ: match de 'extra' por tokens (mesmo do guarda #80-AN)")
    assert "uncheck" in dm and "listaReflexo" in dm, (
        "REGRESSÃO #80-AQ: desmarca via uncheck o checkbox de reflexo ativo")
    assert "checked" in dm and ("re-ativado" in dm or "Drools" in dm), (
        "REGRESSÃO #80-AQ: verifica que desmarcou (detecta re-ativação por Drools)")


def test_inv86_nomes_sem_caracteres_fora_iso8859():
    """#80-BD (0000200-70, PJC definitivo): o PJE-Calc grava em ISO-8859-1 —
    travessão '—' vira '¿' no banco/PJC ('DIFERENÇA SALARIAL ¿ SALÁRIO PAGO
    POR FORA') e o calculista teve de RECRIAR verbas só p/ corrigir nomes.
    Normalizer saneia ANTES da prévia; acentos (Ç/Á/º) são preservados."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")
    d = {
        "verbas_principais": [{
            "nome_pjecalc": "DIFERENÇA SALARIAL — SALÁRIO PAGO POR FORA",
            "reflexos": [{"nome": "13º sobre Diferença — por fora"}],
        }],
        "historico_salarial": [{"nome": "SALÁRIO “REAL”"}],
    }
    N._norm_nomes_iso8859(d)
    v = d["verbas_principais"][0]
    assert v["nome_pjecalc"] == "DIFERENÇA SALARIAL - SALÁRIO PAGO POR FORA", (
        "REGRESSÃO #80-BD: travessão deve virar hífen (ISO-8859-1)")
    assert "—" not in v["reflexos"][0]["nome"]
    assert d["historico_salarial"][0]["nome"] == 'SALÁRIO "REAL"'
    # acentos/ordinal preservados (existem em ISO-8859-1)
    assert "DIFERENÇA" in v["nome_pjecalc"] and "13º" in v["reflexos"][0]["nome"]
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_nomes_iso8859(data)" in src.split("def normalize_v2_json")[1], (
        "REGRESSÃO #80-BD: saneamento fora do pipeline normalize_v2_json")


def test_inv87_overrides_mes_retry_e_verificacao():
    """#80-BE (0000226-68, 13/07/2026): 16/40 meses de overrides (sábado
    mensal) foram perdidos SILENCIOSAMENTE — "Save do mês X sem confirmação"
    era só logado, sem retry. Invariantes: retry ×3 por mês com gate
    servidor-ocioso, verificação GROUND-TRUTH re-lendo a grade (re-select do
    mês descarta edições não salvas), e relatório em bloco dos meses falhos."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    corpo = src.split("def _aplicar_ocorrencias_override")[1].split("def fase_faltas")[0]
    assert "#80-BE retry" in corpo, (
        "REGRESSÃO #80-BE: mês sem confirmação deve ter retry (não apenas log)")
    assert "_aguardar_servidor_ocioso" in corpo, (
        "REGRESSÃO #80-BE: retry sem gate servidor-ocioso re-alimenta o LockTimeout")
    assert "input_value" in corpo and "entrada1" in corpo, (
        "REGRESSÃO #80-BE: falta verificação ground-truth do turno na grade re-lida")
    assert "meses_falhos" in corpo and "OVERRIDES NÃO CONFIRMADOS" in corpo, (
        "REGRESSÃO #80-BE: meses definitivamente falhos devem ser reportados em bloco")
    # O sucesso final não pode ser incondicional
    assert "Overrides aplicados e CONFIRMADOS" in corpo


def test_inv88_cartao_nao_salvo_nao_apura():
    """#80-BF (0000565-27, 13/07/2026): save do cartão falhou ("Erro
    inesperado JSF") e o bot SEGUIU para a apuração, que "sucedeu" sobre um
    cartão INEXISTENTE — mascarando a perda total (jornada lançada à mão pelo
    usuário). Invariantes: fill+save é unidade retryável (×2, gate ocioso),
    ground-truth na listagem antes de re-preencher (anti-duplicata), e
    apuração/overrides SÓ executam com save confirmado."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    orq = src.split("def _processar_um_cartao_de_ponto")[1].split(
        "def _cartao_presente_na_listagem")[0]
    assert "_preencher_e_salvar_cartao" in orq and "#80-BF re-tentativa" in orq, (
        "REGRESSÃO #80-BF: fill+save do cartão deve ser retryável no orquestrador")
    assert "_cartao_presente_na_listagem" in orq, (
        "REGRESSÃO #80-BF: sem ground-truth na listagem, retry pode duplicar cartão")
    assert "CARTÃO DE PONTO NÃO SALVO" in orq and orq.index("CARTÃO DE PONTO NÃO SALVO") < orq.index("_apurar_cartao_de_ponto"), (
        "REGRESSÃO #80-BF: apuração deve ser PULADA quando o cartão não salvou")
    # O return da falha deve vir ANTES da apuração (guard clause)
    falha = orq.split("CARTÃO DE PONTO NÃO SALVO")[1]
    assert "return" in falha.split("_apurar_cartao_de_ponto")[0], (
        "REGRESSÃO #80-BF: falta o return que impede apurar cartão inexistente")
    # O método de fill/save retorna bool e não apura por conta própria
    fill = src.split("def _preencher_e_salvar_cartao")[1].split("\n    def ")[0]
    assert "return bool(sucesso)" in fill
    assert "_apurar_cartao_de_ponto" not in fill, (
        "REGRESSÃO #80-BF: apuração voltou para dentro do fill/save (executaria mesmo sem save)")


def test_inv89_previa_nao_bloqueia_deducao_com_valor_pago():
    """#80-BG (sessão 88a993da, 13/07/2026): verba de DEDUÇÃO (VALOR PAGO /
    DEVOLUÇÃO) tem valor_devido=0 de propósito — o valor a abater vive em
    valor_pago.valor_brl (#80-AD já isenta no schema E no normalizer). Mas o
    validarPrevia() do template não conhecia a exceção: acusava "valor
    informado ausente ou zero" e DESABILITAVA o Confirmar — o usuário era
    forçado a pôr 0,01 no Devido e corrigir o PJC depois. O JS deve espelhar
    a mesma exceção do backend."""
    tpl = (REPO_ROOT / "templates" / "previa_v2.html").read_text(encoding="utf-8")
    corpo = tpl.split("async function validarPrevia")[1].split("async function confirmarPreviaV2")[0]
    assert "ehDeducao" in corpo and "valor_pago?.valor_brl" in corpo, (
        "REGRESSÃO #80-BG: validarPrevia sem a exceção de dedução — "
        "verba VALOR PAGO com devido=0 volta a bloquear o Confirmar")
    assert "!ehDeducao" in corpo, (
        "REGRESSÃO #80-BG: a exceção deve condicionar o erro de valor zero")
    # Backend continua com a exceção #80-AD (fonte espelhada)
    sch = (REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py").read_text(encoding="utf-8")
    assert "_eh_deducao" in sch, "REGRESSÃO #80-AD: exceção de dedução sumiu do schema"


def test_inv90_selecionar_fallback_normalizado():
    """#80-BH (0000556-65, 13/07/2026): a prévia traz nomes ASCII ("ULTIMA
    REMUNERACAO") mas o PJE-Calc lista o histórico default ACENTUADO ("ÚLTIMA
    REMUNERAÇÃO"). O _selecionar só tentava value/label EXATOS → base da verba
    nunca selecionada → liquidação bloqueada com "Falta selecionar pelo menos
    um Histórico Salarial" (2 pendências na ANNA KAROLINE). Invariante:
    fallback de match normalizado (NFD sem diacríticos, caixa, espaços) com
    seleção APENAS quando o match é único."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    corpo = src.split("def _selecionar(")[1].split("def _setar_text_se_diferente")[0]
    assert "#80-BH" in corpo and "normalize('NFD')" in corpo, (
        "REGRESSÃO #80-BH: _selecionar sem fallback normalizado — "
        "'ULTIMA REMUNERACAO' × 'ÚLTIMA REMUNERAÇÃO' volta a falhar")
    assert "m.length === 1" in corpo, (
        "REGRESSÃO #80-BH: fallback deve exigir match ÚNICO (ambiguidade não seleciona)")


def test_inv91_diff_pjc_cobre_fgts_cartao_e_filtra_derivados():
    """#80-BI (14/07/2026): _SECOES_GLOBAIS usava nomes de tag INEXISTENTES
    ("juros", "imposto", "contribuicao", "atualizacaoMonetaria") e omitia
    fgts/inss/irpf/cartão — edições manuais nessas seções NÃO entravam no
    aprendizado do PJC definitivo (auditado contra 2 PJCs reais). Invariantes:
    (a) seções reais cobertas — fgts, inss, irpf, parametrosDeAtualizacao e
    apuracoesCartaoDePonto (a DEFINIÇÃO do cartão; cartoesDePonto são as
    colunas APURADAS = resultado, fora); (b) derivados recomputados pela
    liquidação (taxas/índices acumulados, valorCorrigido*) são ruído."""
    import importlib
    D = importlib.import_module("learning.pjc_diff")
    sec = set(D._SECOES_GLOBAIS)
    for s in ("fgts", "inss", "irpf", "parametrosDeAtualizacao",
              "apuracoesCartaoDePonto", "honorarios", "custasJudiciais",
              "seguroDesemprego"):
        assert s in sec, f"REGRESSÃO #80-BI: seção real '{s}' fora do diff de aprendizado"
    for s in ("juros", "imposto", "contribuicao", "atualizacaoMonetaria"):
        assert s not in sec, f"REGRESSÃO #80-BI: '{s}' não é tag real do PJC (nome fantasma)"
    assert "cartoesDePonto" not in sec and "apuracoesDeJuros" not in sec, (
        "REGRESSÃO #80-BI: resultado recomputado (colunas apuradas / apurações de juros) não é parâmetro")
    ruido = D._TAGS_RUIDO
    for t in ("taxaDeJuros", "indiceAcumulado", "valorCorrigido",
              "informacaoUltimoIndice", "ocorrenciasJornadaApuracaoCartao"):
        assert t in ruido, f"REGRESSÃO #80-BI: derivado '{t}' fora do ruído — diff vira lixo a cada re-liquidação"
    # 'ativo' e 'valorInformado' continuam FORA do ruído (parâmetros do usuário)
    assert "ativo" not in ruido and "valorInformado" not in ruido


def test_inv92_diff_pjc_discrimina_itens_de_colecao():
    """#80-BJ (0000054-29, 14/07/2026): itens de coleção (<Set> com N
    <Honorario>) COLAPSAVAM no mesmo caminho aplainado — honorário pericial
    ADICIONADO ao lado da sucumbência saía no diff como MUTAÇÃO da sucumbência
    e o aprendizado não via a adição (queixa do usuário). Invariantes: itens
    de coleção keyed por discriminador natural (descricao/nome/credor/...) e
    o filtro de derivados ignora os '[...]' do caminho."""
    import xml.etree.ElementTree as ET
    import importlib
    D = importlib.import_module("learning.pjc_diff")
    el = ET.fromstring(
        "<Set>"
        "<Honorario><descricao>HONORÁRIOS DE SUCUMBÊNCIA</descricao>"
        "<aliquota>9</aliquota><valor>2984.73</valor></Honorario>"
        "<Honorario><descricao>HONORÁRIOS PERICIAIS - ENGENHEIRO</descricao>"
        "<tipoHonorario>PERICIAIS_ENGENHEIRO</tipoHonorario></Honorario>"
        "</Set>"
    )
    flat = D._flatten(el)
    assert "Honorario[HONORÁRIOS DE SUCUMBÊNCIA].aliquota" in flat, (
        "REGRESSÃO #80-BJ: itens de Set voltaram a colapsar no mesmo caminho")
    assert "Honorario[HONORÁRIOS PERICIAIS - ENGENHEIRO].tipoHonorario" in flat, (
        "REGRESSÃO #80-BJ: 2º item da coleção perdido (último-vence)")
    # Derivado Honorario.valor continua filtrado MESMO com discriminador
    assert not any(k.endswith(".valor") for k in flat), (
        "REGRESSÃO #80-BJ: filtro de derivados não ignora '[...]' — "
        "valor recomputado da alíquota vira ruído a cada re-liquidação")


def test_inv93_reflexos_verificados_pos_save():
    """#80-BK (0000092-41, 17/07/2026): o '✓ Reflexo CONFIRMADO no painel' da
    marcação é FALSO-POSITIVO sob contenção — o fallback JS cb.click() deixa o
    DOM checked mesmo quando o request A4J se perde e o bean nunca recebe; o
    save persiste sem o reflexo (4 reflexos da prévia saíram ativo=false no
    PJC). Invariantes: verificação ground-truth APÓS o flush (reabrir Exibir =
    re-render do bean), re-marcação + re-save em caso de falta, e chamada no
    fluxo pós-'Parâmetros salvos'."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "def _verificar_reflexos_pos_save" in src, (
        "REGRESSÃO #80-BK: método de verificação pós-flush removido")
    corpo = src.split("def _verificar_reflexos_pos_save")[1].split("def _ajustar_periodo_reflexo")[0]
    assert "linkDestinacoes" in corpo and "listaReflexo" in corpo, (
        "REGRESSÃO #80-BK: verificação deve reler os checkboxes do painel Exibir (bean)")
    assert "_clicar_salvar_flex" in corpo and "_regerar_com_modal_confirmacao" in corpo, (
        "REGRESSÃO #80-BK: re-marcação sem re-save não flusha (regra 4b) — checkbox morre de novo")
    assert "_aguardar_servidor_ocioso" in corpo, (
        "REGRESSÃO #80-BK: navegação sem gate re-alimenta o LockTimeout")
    # Hook no fluxo pós-save
    pos = src.split("Regerar pós-parâmetros: {_e}")[1][:800]
    assert "_verificar_reflexos_pos_save" in pos, (
        "REGRESSÃO #80-BK: verificação não é chamada após 'Parâmetros salvos'")


def test_inv94_honorario_informado_valor_vencimento_save_verificado():
    """#80-BL (0000092-41, 17/07/2026): honorários periciais (INFORMADO) se
    perdiam em silêncio — o campo `valor` só renderiza após o A4J do radio
    tipoValor (bot pulava com 'valor não existe'), a Data de Vencimento é
    obrigatória e não era preenchida, e o save rejeitado ('Campo obrigatório')
    não tinha retry nem alerta. Invariantes: wait do re-render, preenchimento
    do vencimento (default data_termino_calculo) e save verificado ×2 com
    aviso 🛑 em falha definitiva."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    corpo = src.split("def fase_honorarios")[1].split("def fase_custas_judiciais")[0]
    assert "#80-BL" in corpo and "wait_for_selector" in corpo, (
        "REGRESSÃO #80-BL: falta o wait do re-render do campo valor (INFORMADO)")
    assert "dataVencimentoInputDate" in corpo and "data_termino_calculo" in corpo, (
        "REGRESSÃO #80-BL: Data de Vencimento não preenchida — save do pericial rejeitado")
    assert "NÃO SALVO" in corpo, (
        "REGRESSÃO #80-BL: falha definitiva do save de honorário deve gritar (🛑)")
    # Prompt: valor do pericial = o FIXADO na sentença
    pr = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "Honorários PERICIAIS — INVARIANTE PERMANENTE" in pr
    assert "DISPOSITIVO prevalece sobre a fundamentação nos" in pr, (
        "REGRESSÃO #80-BK/prompt: invariante do rol de reflexos do dispositivo removido")


def test_inv95_saldo_extrato_fgts_deduzido():
    """#80-BM/BN (0001972-05, 18/07/2026): a dedução do saldo do EXTRATO FGTS
    era perdida em 3 camadas: (1) IA emitia o saldo em recolhimentos_existentes
    com campo `valor_brl` (não lido por ninguém) e o normalizer somava 0 →
    saldos_a_deduzir vazio; (2) o prompt nunca ensinou saldos_a_deduzir;
    (3) o bot usava IDs CHUTADOS (dataSaldoFGTS/valorSaldoFGTS/'+') que nunca
    bateram com o DOM real da seção 'Saldo e/ou Saque'."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")
    fgts = {"recolhimentos_existentes": [{
        "tipo": "DEPOSITO_REGULAR", "data_referencia": "12/01/2026",
        "valor_brl": 2314.10, "valor_total_depositado_brl": None,
        "competencia_inicio": None, "competencia_fim": None,
    }], "saldos_a_deduzir": []}
    out = N._norm_fgts(fgts, parametros={"data_demissao": "10/12/2025"})
    assert out.get("saldos_a_deduzir") == [{"data": "12/01/2026", "valor_brl": 2314.1}], (
        "REGRESSÃO #80-BN: saldo do extrato (valor_brl) não migra p/ saldos_a_deduzir")
    assert out.get("deduzir_do_fgts") is True
    # Bot: IDs REAIS do fgts.xhtml + ordem operação→checkbox + ground truth
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    corpo = src.split("def fase_fgts")[1].split("def fase_contribuicao_social")[0]
    assert "competenciaInputDate" in corpo and "cmdIncluir" in corpo, (
        "REGRESSÃO #80-BM: IDs reais da seção Saldo e/ou Saque removidos")
    assert "deduzirDoFGTS" in corpo, (
        "REGRESSÃO #80-BM: checkbox real deduzirDoFGTS (case exato) removido")
    assert "CONFIRMADA na listagem" in corpo, (
        "REGRESSÃO #80-BM: falta ground truth da operação na listagem")
    assert corpo.index("cmdIncluir") < corpo.index("deduzirDoFGTS"), (
        "REGRESSÃO #80-BM: checkbox antes da operação — nasce disabled com lista vazia")
    # Prompt ensina saldos_a_deduzir
    pr = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "saldos_a_deduzir" in pr and "Saldo do EXTRATO FGTS" in pr, (
        "REGRESSÃO #80-BN: prompt não ensina mais a dedução do extrato FGTS")


def test_inv96_cap_periodo_inicio_na_admissao():
    """#80-BO (0000771-41, 18/07/2026): a IA emite periodo_inicio = 1º dia do
    MÊS da admissão (admissão 08/12/2025 → período 01/12/2025); o validador da
    prévia bloqueia o /confirmar ('periodo_inicio ANTERIOR à data_admissao') e
    o botão 'Confirmar e Iniciar Automação' parece morto. O normalizer capa na
    admissão ANTES da prévia (mesmo padrão dos caps #75/#78); o /confirmar
    re-normaliza, então o próximo clique resolve sem edição manual."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")
    data = {
        "parametros_calculo": {"data_admissao": "08/12/2025"},
        "verbas_principais": [
            {"nome_pjecalc": "RESTITUICAO DE DESCONTOS",
             "parametros": {"periodo_inicio": "01/12/2025", "periodo_fim": "10/06/2026"},
             "reflexos": [{"nome": "R1", "parametros_override": {"periodo_inicio": "01/12/2025"}}]},
            {"nome_pjecalc": "OK",
             "parametros": {"periodo_inicio": "08/12/2025", "periodo_fim": "10/06/2026"}},
        ],
    }
    N._norm_cap_periodo_inicio_admissao(data)
    v0 = data["verbas_principais"][0]
    assert v0["parametros"]["periodo_inicio"] == "08/12/2025", (
        "REGRESSÃO #80-BO: periodo_inicio anterior à admissão não é capado")
    assert v0["reflexos"][0]["parametros_override"]["periodo_inicio"] == "08/12/2025"
    assert data["verbas_principais"][1]["parametros"]["periodo_inicio"] == "08/12/2025"
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_cap_periodo_inicio_admissao(data)" in src.split("def normalize_v2_json")[1], (
        "REGRESSÃO #80-BO: cap fora do pipeline normalize_v2_json")


def test_inv97_painel_historico_garantido_e_skip_sem_acento():
    """#80-BP (0000771-41, 18/07/2026): liquidação bloqueada com 'Para apurar a
    verba informada X deve existir pelo menos uma ocorrência com valor
    diferente de zero' — a base histórico das verbas de dedução ficou VAZIA.
    Duas causas: (a) skip_equivalente só reconhecia 'ÚLTIMA REMUNERAÇÃO'
    acentuada (prévia traz ASCII) → troca de base desnecessária em 7/9 verbas;
    (b) o painel do histórico (baseHistoricos + incluirBaseHistorico) só
    renderiza após o A4J do tipoDaBaseTabelada e o bot não esperava — skips
    SILENCIOSOS deixavam a base vazia (Manual '13 SALARIO' morreu na mesma
    janela de LockTimeout)."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    corpo = src.split("SUB-BLOCO CALCULADO")[1].split("def ")[0]
    assert '_hist_ascii == "ULTIMA REMUNERACAO"' in corpo, (
        "REGRESSÃO #80-BP: skip_equivalente voltou a exigir acento — "
        "prévia ASCII força troca de base e o dance #80-M sem necessidade")
    assert "#80-BP painel Histórico não renderizou" in corpo, (
        "REGRESSÃO #80-BP: falta a espera/retry do painel de histórico pós-A4J")
    assert "_aguardar_servidor_ocioso" in corpo.split("#80-BP painel")[1][:1200], (
        "REGRESSÃO #80-BP: retry do painel sem gate re-alimenta o LockTimeout")
    assert "#80-BP baseHistoricos NÃO setado" in corpo, (
        "REGRESSÃO #80-BP: falha do set da base voltou a ser silenciosa")


def test_inv98_manual_retry_gate_fidelidade_ordinal_historico_sem_acento():
    """#80-BQ/BR/BS (re-run 0000771-41, 18/07/2026): (BQ) a 1ª verba Manual
    pós-Expresso morre no A4J (Drools) e as 3 tentativas caíam na MESMA janela
    — '13 SALARIO' perdido em 2 runs; retry agora espera 90s + gate. (BR) o
    guarda de fidelidade acusava falso FALTANTE+EXTRA do mesmo reflexo porque
    '13º'→token '13O' ≠ '13' da prévia; ordinais normalizados como no matcher
    de checkbox. (BS) matchers de histórico (tabela da verba + persist JSF do
    select) comparavam COM acento — 'ULTIMA REMUNERACAO' nunca casava a option
    'ÚLTIMA REMUNERAÇÃO'."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "#80-BQ aguardando {_esp_ca}s" in src, (
        "REGRESSÃO #80-BQ: retry do Manual sem espera do Drools — cai na mesma janela")
    tk = src.split("def _tokens_fidelidade")[1].split("def _reconciliar_fidelidade_pjc")[0]
    assert r"^(\d+)[OA]$" in tk, (
        "REGRESSÃO #80-BR: tokens de fidelidade sem normalização de ordinal (13º≠13)")
    seg_tab = src.split("listagemHistoricosDaVerba']\");")[0][-800:]
    assert "u0300" in seg_tab, (
        "REGRESSÃO #80-BS: _tabela_tem_hist voltou a comparar com acento")
    seg_pers = src.split("select não existe'}")[1][:900]
    assert "u0300" in seg_pers, (
        "REGRESSÃO #80-BS: persist JSF do baseHistoricos voltou a exigir match acentuado")
    # Instância real do bug BR:
    import types
    class _T:
        _STOP_FID = {"SOBRE", "DE", "DA", "DO", "E", "A", "O", "AO", "NA", "NO", "COM"}
    import importlib
    PW = importlib.import_module("modules.playwright_v2")
    inst = object.__new__(PW.PlaywrightAutomatorV2)
    t1 = inst._tokens_fidelidade("13 Salario sobre Horas Extras 50%")
    t2 = inst._tokens_fidelidade("13&#186; SAL&#193;RIO SOBRE HORAS EXTRAS 50% - MINUTOS DE ANTECEDENCIA")
    assert t1 <= t2, f"REGRESSÃO #80-BR: {t1} não é subconjunto de {t2}"


def test_inv99_manual_only_fecha_reabre_antes_do_loop():
    """#80-BT (0000198-03, 19/07/2026): run 100% Manual (todas as verbas
    re-roteadas INFORMADO+DESLIGAMENTO) não passa pelo F+R pré-loop do #79
    (vive em _lancar_expresso) — as 3 verbas eram criadas na conversa Seam
    INICIAL, onde o save não commita, e morriam no Fechar pré-Liquidar (guard
    anti-fantasma: 'esperadas=3 listadas=0' apesar de 3× criado). Invariante:
    com verbas_manual e SEM Expresso, Fechar+Reabrir ANTES do 1º Manual."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    corpo = src.split("def fase_verbas")[1].split("def _lancar_expresso")[0]
    assert "#80-BT" in corpo, "REGRESSÃO #80-BT: gate do run 100% Manual removido"
    assert "if verbas_manual and not verbas_expresso:" in corpo, (
        "REGRESSÃO #80-BT: condição do F+R pré-Manual alterada")
    seg = corpo.split("if verbas_manual and not verbas_expresso:")[1][:400]
    assert "_fechar_e_reabrir_calculo" in seg, (
        "REGRESSÃO #80-BT: F+R pré-loop Manual removido — verbas Manual voltam "
        "a nascer na conversa inicial e morrer no Fechar pré-Liquidar")
    assert corpo.index("#80-BT") < corpo.index("for v in verbas_manual:"), (
        "REGRESSÃO #80-BT: gate deve vir ANTES do loop Manual")


def test_inv100_desligamento_fora_do_mes_vira_mensal_e_manual_confirmado():
    """#80-BU (0000198-03, 19/07/2026): 3 verbas 'FERIADO EM DOBRO - DIFERENÇA'
    com ocorrência DESLIGAMENTO e período MESES ANTES da demissão (11/07/2025)
    — o PJE-Calc gera a ocorrência DESLIGAMENTO no mês da demissão, fora do
    período, e REJEITA o save SEM mensagem; o '✓ Manual criado' incondicional
    mascarou e o guard anti-fantasma só abortou no pré-Liquidar (2 runs).
    Invariantes: (a) normalizer coage DESLIGAMENTO→MENSAL quando periodo_fim <
    mês da demissão; (b) _lancar_verba_manual captura msgs JSF e SÓ declara
    criado com a verba CONFIRMADA na listagem (raise → retry ×3 do loop)."""
    import importlib
    N = importlib.import_module("modules.json_normalizer")
    data = {
        "parametros_calculo": {"data_demissao": "11/07/2025"},
        "verbas_principais": [
            {"nome_pjecalc": "FERIADO EM DOBRO - DIFERENCA 07/09/2024",
             "parametros": {"ocorrencia_pagamento": "DESLIGAMENTO",
                            "periodo_inicio": "01/09/2024", "periodo_fim": "07/09/2024"}},
            {"nome_pjecalc": "SALDO DE SALÁRIO",
             "parametros": {"ocorrencia_pagamento": "DESLIGAMENTO",
                            "periodo_inicio": "01/07/2025", "periodo_fim": "11/07/2025"}},
        ],
    }
    N._norm_ocorrencia_desligamento_fora_do_mes(data)
    assert data["verbas_principais"][0]["parametros"]["ocorrencia_pagamento"] == "MENSAL", (
        "REGRESSÃO #80-BU: DESLIGAMENTO com período antes do mês da demissão não coagido a MENSAL")
    assert data["verbas_principais"][1]["parametros"]["ocorrencia_pagamento"] == "DESLIGAMENTO", (
        "REGRESSÃO #80-BU: rescisória legítima (mês da demissão) não pode ser tocada")
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_ocorrencia_desligamento_fora_do_mes(data)" in src.split("def normalize_v2_json")[1]
    # Bot: ground truth do Manual
    pw = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    corpo = pw.split("def _lancar_verba_manual")[1].split("def fase_cartao_de_ponto")[0]
    assert "#80-BU msg JSF" in corpo, (
        "REGRESSÃO #80-BU: msgs JSF do save Manual rejeitado não são mais capturadas")
    assert "CONFIRMADO na listagem" in corpo and "NÃO apareceu na listagem pós-save" in corpo, (
        "REGRESSÃO #80-BU: '✓ criado' voltou a ser incondicional — perda silenciosa de verba Manual")
    # Prompt
    pr = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "DESLIGAMENTO é SÓ para verbas pagas na rescisão" in pr


def test_inv101_manual_pos_expresso_espera_drools_e_aborta_form_morto():
    """#80-BV (0000740-55, 20/07/2026): a 1ª verba Manual logo após o batch
    Expresso (8 verbas c/ reflexos → Drools por minutos) morria no A4J do
    tipoDaBaseTabelada — LockTimeout troca o form pela página de erro e o bot
    preenchia um cadáver ('campo não encontrado' em cascata até 'Botão não
    encontrado: salvar'). O gate cliente não vê o lock (rede ociosa, servidor
    ocupado). Invariantes: (a) 90s fixos + gate ANTES do loop Manual quando
    houve Expresso (precedente #80-V/#80-AG-6); (b) no fluxo Manual, se o
    próprio tipoDaBaseTabelada sumiu após o A4J, raise imediato → retry do
    loop reabre o form."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    fv = src.split("def fase_verbas")[1].split("def _lancar_expresso")[0]
    assert "if verbas_manual and verbas_expresso:" in fv and "#80-BV" in fv, (
        "REGRESSÃO #80-BV: espera Drools pré-loop Manual pós-Expresso removida")
    seg = fv.split("if verbas_manual and verbas_expresso:")[1][:600]
    assert "90000" in seg and "_aguardar_servidor_ocioso" in seg, (
        "REGRESSÃO #80-BV: 90s + gate ausentes do pré-loop Manual")
    corpo = src.split("SUB-BLOCO CALCULADO")[1].split("\n    def ")[0]
    assert "form Manual morreu durante o A4J da base" in corpo, (
        "REGRESSÃO #80-BV: página morta volta a ser preenchida como cadáver")
    assert "com_identificacao" in corpo.split("form Manual morreu")[0][-800:], (
        "REGRESSÃO #80-BV: o abort precisa ser restrito ao fluxo Manual (com_identificacao)")


def test_inv102_desmarcador_extras_fallback_js():
    """#80-BW (0000740-55, 21/07/2026): o desmarcador #80-AQ exigia checkbox
    VISÍVEL e desistia quando o painel re-colapsava ('não fica visível —
    desistindo' 7×, 0 desmarcações) — reflexos EXTRAS auto-gerados pelo
    Expresso sobreviviam em TODAS as runs (guard #80-AK: 10 extras no PJC).
    A MARCAÇÃO já usa fallback JS p/ checkbox oculto; a DESMARCAÇÃO agora
    espelha, com releitura pós-AJAX antes de aceitar."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    i = src.find("não fica visível — desistindo")
    assert i > 0
    seg = src[max(0, i - 2000):i]
    assert "#80-BW" in seg and "desmarcado via JS" in seg, (
        "REGRESSÃO #80-BW: desmarcador voltou a desistir sem fallback JS — "
        "reflexos extras ficam ativos no PJC em toda run")
    bw = seg.split("#80-BW")[1]
    assert "cb.checked : null" in bw or "checked" in bw.split("desmarcado via JS")[0], (
        "REGRESSÃO #80-BW: fallback JS sem releitura pós-AJAX (DOM≠bean)")


def test_inv103_liquidacao_500_recovery_reopen():
    """#80-BX (0000852-87, 22/07/2026): 500 'registro resolved to null' na
    liquidação longa (16 verbas) = conversa da página morta com o Drools ainda
    processando; o bot desistia com raise. Invariante: recovery com reopen via
    Recentes + re-liquidar + re-avaliar (×6) antes de declarar falha."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    i = src.find("Liquidação retornou erro técnico")
    seg = src[src.find("if _liq_result['tem_erro_500']:"):i + 100]
    assert "#80-BX" in seg and "_fechar_e_reabrir_calculo" in seg, (
        "REGRESSÃO #80-BX: 500 da liquidação volta a ser fatal sem reopen")
    assert "_aguardar_servidor_ocioso" in seg and "range(1, 7)" in seg, (
        "REGRESSÃO #80-BX: recovery sem gate/paciência")


def test_inv104_aborts_parametros_propagam_excecao():
    """#80-BY (MARCELA 0000852-87, 23/07/2026): os aborts internos de
    _configurar_parametros_pos_expresso eram `return` SILENCIOSOS — o retry ×3
    do fase_verbas (FIX #71) marcava _cfg_ok=True e a verba era PULADA sem
    parâmetros/base (5 verbas × 3 tentativas → liquidação bloqueada com
    'Falta selecionar Histórico Salarial'). Invariante: aborts levantam
    ParametrosVerbaAbortadosError, que o caller captura e re-tenta."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    # 1. Classe de exceção existe
    assert "class ParametrosVerbaAbortadosError(RuntimeError)" in src, (
        "REGRESSÃO #80-BY: exceção ParametrosVerbaAbortadosError removida")

    # 2. NENHUM `return` Python de abort dentro da função (só raises).
    ini = src.find("def _configurar_parametros_pos_expresso")
    fim = src.find("def _OLD_configurar_parametros_pos_expresso")
    corpo = src[ini:fim]
    import re
    # returns Python de linha inteira (exclui `return` dentro de strings JS,
    # que aparecem em linhas com `=>`, `{`, `;` ou aspas de template)
    py_returns = [
        ln for ln in corpo.splitlines()
        if re.match(r"^\s{8,}return\s*(#.*)?$", ln)
    ]
    assert not py_returns, (
        f"REGRESSÃO #80-BY: `return` silencioso reintroduzido em "
        f"_configurar_parametros_pos_expresso: {py_returns}")

    # 3. O ponto exato do bug (form não visível pós wrong-page recovery) levanta
    i = corpo.find("form ainda não visível após recovery")
    assert i != -1 and "raise ParametrosVerbaAbortadosError" in corpo[i:i + 400], (
        "REGRESSÃO #80-BY: abort 'form não visível' não propaga exceção")

    # 4. Os except genéricos intermediários re-levantam a exceção (não engolem)
    assert corpo.count("except ParametrosVerbaAbortadosError:") >= 3, (
        "REGRESSÃO #80-BY: except genérico volta a engolir o abort")

    # 5. Salvaguarda de descricao divergente também propaga (antes: return +
    #    save do form da verba ERRADA + '✓ salvos' falso)
    ini_p = src.find("def _preencher_form_parametros_verba")
    seg_p = src[ini_p:ini_p + 8000]
    j = seg_p.find("ABORTANDO edição")
    assert j != -1 and "raise ParametrosVerbaAbortadosError" in seg_p[j:j + 900], (
        "REGRESSÃO #80-BY: salvaguarda descricao voltou ao return silencioso")

    # 6. Caller (fase_verbas) mantém o retry ×3 que captura a exceção
    assert "Falha ajustar parâmetros" in src and "NÃO configurada" in src, (
        "REGRESSÃO #80-BY/#71: retry ×3 do fase_verbas removido")


def test_inv105_espera_paciente_form_verba():
    """#80-BY-2 (MARCELA 0000852-87, 23/07/2026): o POST do linkParametrizar de
    verba pesada (DIFERENÇA SALARIAL, 5 reflexos) segura o lock @Synchronized
    20-60s; esperar só 10s e NAVEGAR (recovery) contendia com o lock, matava a
    conversa (LockTimeoutException no render — java.log) e o ciclo F+R nunca
    convergia. Invariante: espera PACIENTE do form (~90s, sem navegar) via
    _aguardar_form_verba_paciente nos 3 pontos (click inicial, recovery LEVE,
    re-click pós-F+R)."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "def _aguardar_form_verba_paciente" in src, (
        "REGRESSÃO #80-BY-2: helper de espera paciente removido")
    ini = src.find("def _configurar_parametros_pos_expresso")
    fim = src.find("def _OLD_configurar_parametros_pos_expresso")
    corpo = src[ini:fim]
    assert corpo.count("_aguardar_form_verba_paciente(") >= 3, (
        "REGRESSÃO #80-BY-2: espera paciente não usada nos 3 pontos "
        "(click inicial, recovery LEVE, re-click pós-F+R)")
    # o helper baila cedo em conversa morta (não gastar 90s numa conv morta)
    helper = src[src.find("def _aguardar_form_verba_paciente"):ini]
    assert "principal.jsf" in helper and "Erro Interno" in helper, (
        "REGRESSÃO #80-BY-2: bail antecipado (erro/conversa morta) removido")


def test_inv106_reflexos_bean_ground_truth_by3():
    """#80-BY-3 (MARCELA 0000852-87, 23/07/2026): PJC saiu com os 32 reflexos
    da prévia TODOS ativo=false. Cadeia: (a) checkbox invisível (painel Exibir
    colapsado) → check() falha → fallback JS click sem A4J → bean nunca recebe
    (falso CONFIRMADO); (b) a verificação ground-truth #80-BK estava atrás do
    gate `marcar_reflexos` que NENHUM call site passa True — nunca rodava;
    (c) o reconciler #80-AK considerava '<nome> não-vazio = ativo' e reportou
    '37 ativos' com todos false, mascarando a perda."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")

    # (a) #80-BY-5: helper com confirmação do POST A4J real usado na marcação,
    #     na re-marcação do BK e na desmarcação de extras; abre o Exibir da
    #     linha dona pelo PREFIXO do id (não por texto)
    assert "def _setar_checkbox_reflexo_confirmado" in src, (
        "REGRESSÃO #80-BY-5: helper de checkbox confirmado por A4J removido")
    assert src.count("_setar_checkbox_reflexo_confirmado(") >= 4, (
        "REGRESSÃO #80-BY-5: helper não usado em marcação+BK+desmarcador")
    assert "expect_response" in src.split("def _setar_checkbox_reflexo_confirmado")[1][:4000], (
        "REGRESSÃO #80-BY-5: confirmação do POST A4J removida do helper")
    assert "listagem:\\\\d+:)listaReflexo" in src, (
        "REGRESSÃO #80-BY-3/5: abertura do painel da linha dona do checkbox removida")

    # (b) #80-BK roda sempre que a verba tem reflexos (gate órfão removido)
    pos = src.split("Regerar pós-parâmetros: {_e}")[1][:600]
    assert "marcar_reflexos and" not in pos, (
        "REGRESSÃO #80-BY-3: #80-BK voltou ao gate marcar_reflexos (que nunca é True)")
    assert "_verificar_reflexos_pos_save" in pos

    # (c) reconciler lê <ativo> explícito do bloco Reflexo
    ini = src.find("def _reconciliar_fidelidade_pjc")
    corpo = src[ini:ini + 22000]
    assert "<ativo>(true|false)</ativo>" in corpo, (
        "REGRESSÃO #80-BY-3: reconciler não lê o <ativo> real do Reflexo")
    # e usa atribuição 1-para-1 (melhor ajuste) p/ não gerar duplicados falsos
    assert "best_extra" in corpo, (
        "REGRESSÃO #80-BY-3: matching por melhor ajuste removido (duplicados falsos voltam)")


def test_inv107_reflexo_manual_clamp_e_bk_trunc50():
    """#80-BY-4 (MARCELA 0000852-87, 23/07/2026): (a) save do reflexo Manual
    rejeitado com 'Data Inicial deve ser igual ou maior que Data Inicial da
    Verba Principal' quando o override começa antes da principal (capada pela
    prescrição) — clamp ao período da principal; (b) matchers do #80-BK usavam
    igualdade EXATA da célula, mas nomes >50 aparecem truncados na listagem
    (#80-O) → 'painel não encontrado' e verificação pulada."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    ini = src.find("def _criar_reflexo_manual_tentativa")
    corpo = src[ini:ini + 20000]
    assert "#80-BY-4" in corpo and "clamp" in corpo, (
        "REGRESSÃO #80-BY-4: clamp do período do reflexo Manual removido")
    ini_bk = src.find("def _verificar_reflexos_pos_save")
    corpo_bk = src[ini_bk:src.find("def _ajustar_periodo_reflexo")]
    assert corpo_bk.count("a.startsWith(td)") >= 2, (
        "REGRESSÃO #80-BY-4: tolerância a truncamento-50 nos matchers do #80-BK removida")


def test_inv108_desmarcador_extras_escopo_linha_e_previa_global():
    """#80-BY-6 (MARCELA 0000852-87, 23/07/2026) — NÃO REVERTER: o
    _desmarcar_reflexos_extras escaneava TODOS os checkboxes marcados da
    listagem comparando só com os reflexos da VERBA CORRENTE → desmarcava os
    reflexos LEGÍTIMOS das verbas anteriores (24 kills na run 5; H2 voltou a
    37×SFLATIVO=N). Invariantes: (a) esperados = reflexos de TODAS as verbas
    da prévia; (b) scan restrito à linha da verba corrente via prefixo do id;
    (c) sem linha identificada → não desmarca nada."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    ini = src.find("def _desmarcar_reflexos_extras")
    corpo = src[ini:src.find("def ", ini + 50)]
    assert "verbas_principais" in corpo, (
        "REGRESSÃO #80-BY-6: esperados voltou a ser só da verba corrente")
    assert "cb.id.startsWith(prefixo)" in corpo, (
        "REGRESSÃO #80-BY-6: scan global de checkboxes voltou (mata reflexos de outras verbas)")
    assert "if (!prefixo) return null" in corpo, (
        "REGRESSÃO #80-BY-6: sem linha da verba deve desmarcar NADA")


def test_inv109_save_falho_aborta_e_pre_save_nao_insiste():
    """#80-BY-7 (MARCELA run 5, 23/07/2026): (a) save de parâmetros REJEITADO
    ("Erro: 65") seguia silencioso → verba sem base ("Falta selecionar
    Histórico Salarial" ×4); agora aborta via ParametrosVerbaAbortadosError
    (retry ×3 do caller re-executa em conversa fresca); (b) a marcação de
    reflexo PRÉ-save usa max_tent=1 e sai na rejeição server-side — insistir
    bombardeava o Seam e corrompia o save; o #80-BK pós-save ativa."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    i = src.find("Falha cancelar form")
    seg = src[i:i + 900]
    assert "raise ParametrosVerbaAbortadosError" in seg, (
        "REGRESSÃO #80-BY-7: save falho voltou a seguir silencioso")
    assert "_by5_rejeitado_pelo_servidor" in src and "max_tent=1" in src, (
        "REGRESSÃO #80-BY-7: marcação pré-save voltou a insistir na rejeição")


def test_inv110_reflexo_manual_periodo_default_da_principal():
    """#80-BY-8 (MARCELA run 6, 23/07/2026): reflexo Manual com
    parametros_override VAZIO ficava com o período DEFAULT do PJE-Calc
    (admissão→término), anterior ao da principal capada → save rejeitado
    ("Data Inicial deve ser igual ou maior que Data Inicial da Verba
    Principal") ×3 → RSR sobre QUINQUENIO/DIFERENÇA/FERIADO perdidos.
    Invariante: período do reflexo = override (clampado) ou o DA PRINCIPAL."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    ini = src.find("def _criar_reflexo_manual_tentativa")
    corpo = src[ini:ini + 22000]
    assert "#80-BY-8" in corpo and "(base: principal)" in corpo, (
        "REGRESSÃO #80-BY-8: período default do reflexo Manual não vem da principal")
    assert 'or _ppi' in corpo and 'or _ppf' in corpo, (
        "REGRESSÃO #80-BY-8: fallback do período ao da principal removido")


def test_inv111_assunto_cnj_fallback_2581():
    """#80-BY-11 (MARCELA run 7, 23/07/2026): nó CNJ da prévia inexistente na
    árvore local (2108) fechava o modal SEM selecionar → Assunto CNJ
    (obrigatório) vazio → save da verba Manual rejeitado SILENCIOSAMENTE →
    verba perdida (2ª HE intrajornada, 3 runs seguidas). Invariante: fallback
    ao default 2581 e verificação aceita o 2581 do fallback."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    ini = src.find("def _selecionar_assunto_cnj")
    corpo = src[ini:src.find("def _fechar_modal_cnj")]
    assert "#80-BY-11" in corpo and '"2581"' in corpo, (
        "REGRESSÃO #80-BY-11: fallback CNJ 2581 removido")
    assert 'or "2581" in (valor_atual or "")' in corpo, (
        "REGRESSÃO #80-BY-11: verificação não aceita o 2581 do fallback")


def test_inv112_duplicata_de_alvo_via_passada_extra_expresso():
    """#80-BY-12 (regra do usuário, 23/07/2026): duplicata de alvo canônico
    (2ª HE 50%, MULTA CONVENCIONAL ×5) vai por PASSADA EXTRA de Expresso — o
    PJE-Calc aceita criar 2ª verba do mesmo canônico; o rename diferencia
    depois. CNJ pré-populado; Manual vira último recurso. Ordem: adaptadas
    (rename) parametrizadas ANTES da irmã canônica (evita rebatizar a linha
    já parametrizada da principal — classe inv2)."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "def _lancar_expresso_passada_extra" in src, (
        "REGRESSÃO #80-BY-12: passada extra de Expresso removida")
    i = src.find("criando via Manual (fallback #5)")
    antes = src[:i]
    assert "_lancar_expresso_passada_extra(v)" in antes[-3000:], (
        "REGRESSÃO #80-BY-12: Manual voltou a ser o 1º destino das duplicatas")
    assert "adaptadas primeiro" in src, (
        "REGRESSÃO #80-BY-12: ordenação adaptadas-antes-da-canônica removida")


def test_inv113_bk_ground_truth_h2():
    """#80-BY-15 (MARCELA run 8, 24/07/2026): o checked do painel MENTIA mesmo
    pós-reload — reflexos 'VERIFICADOS' (FÉRIAS/RSR pré-save) estavam
    SFLATIVO=N no DB; só os re-marcados pela remediação persistiam. O BK agora
    consulta o H2 (TCP, mesmo container) como ground truth; bean true +
    DB N = não-flushado → só re-save (clicar togglaria p/ false); re-save com
    espera paciente do form (10s seco abortava a verificação)."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "def _reflexos_ativos_h2" in src and "SFLATIVO='S'" in src, (
        "REGRESSÃO #80-BY-15: consulta ground-truth ao H2 removida")
    ini = src.find("def _verificar_reflexos_pos_save")
    corpo = src[ini:src.find("def _ajustar_periodo_reflexo")]
    assert "_reflexos_ativos_h2()" in corpo, (
        "REGRESSÃO #80-BY-15: BK voltou a confiar só no checked do painel")
    assert "só re-save (flush)" in corpo, (
        "REGRESSÃO #80-BY-15: proteção contra toggle de bean true não-flushado removida")
    assert "_aguardar_form_verba_paciente" in corpo, (
        "REGRESSÃO #80-BY-15: re-save do BK sem espera paciente do form")


def test_inv114_tokens_mais_stopword_e_rsr_expandido():
    """#80-BY-17 (MARCELA run 9, 24/07/2026): a prévia diz "Ferias MAIS 1/3" e
    "RSR sobre X"; o PJE-Calc rotula "FÉRIAS + 1/3" e "REPOUSO SEMANAL
    REMUNERADO [E FERIADO]". O subset com token MAIS/RSR nunca casava →
    desmarcador matava FÉRIAS/RSR legítimos como "extras", o BK os PULAVA em
    silêncio (linha None → continue) e o dedup deixava Manuais redundantes.
    Invariantes: MAIS é stopword; RSR expande p/ REPOUSO/SEMANAL/REMUNERADO;
    tokenizer do desmarcador JS = do Python (dígitos soltos, ordinal)."""
    import importlib
    mod = importlib.import_module("modules.playwright_v2")
    Bot = mod.PlaywrightAutomatorV2
    import types
    fs = types.SimpleNamespace(_norm_desc_fidelidade=Bot._norm_desc_fidelidade,
                               _STOP_FID=Bot._STOP_FID)
    toks = types.MethodType(Bot._tokens_fidelidade, fs)
    previa_ferias = toks("Ferias mais 1/3 sobre Horas Extras 50%")
    rotulo_ferias = toks("FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50%")
    assert previa_ferias <= rotulo_ferias, (
        "REGRESSÃO #80-BY-17: 'Ferias mais 1/3' não casa 'FÉRIAS + 1/3'")
    previa_rsr = toks("RSR sobre Horas Extras 50%")
    rotulo_rsr = toks("REPOUSO SEMANAL REMUNERADO E FERIADO SOBRE HORAS EXTRAS 50%")
    assert previa_rsr <= rotulo_rsr, (
        "REGRESSÃO #80-BY-17: 'RSR sobre X' não casa 'REPOUSO SEMANAL REMUNERADO...'")
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    ini = src.find("def _desmarcar_reflexos_extras")
    corpo = src[ini:src.find("def ", ini + 50)]
    assert "'MAIS'" in corpo and "tokenizer IGUAL" in corpo, (
        "REGRESSÃO #80-BY-17: tokenizer JS do desmarcador divergiu do Python")


def test_inv115_jornada_noturna_em_duas_linhas():
    """#80-BZ (0000042-58, 27/07/2026; regra do calculista): o PJE-Calc rejeita
    jornada que ultrapassa o dia seguinte. Registro CORRETO em DUAS linhas:
    dia = turnos até 23:59; dia seguinte = 00:00→saída (na escala cíclica, os
    dias intermediários acumulam sobra da véspera + início do próprio dia; a
    sobra do último trabalhado cai na folga). O normalizer converte tanto o
    par quebrado ((X→00:00)+(00:00→Y)) quanto o overnight único (X→Y, Y<X).
    E o auto-compute (#80-B) só se aplica a escalas de PLANTÃO (DOZE_*)."""
    from modules.json_normalizer import normalize_v2_json
    data = {
        "cartao_de_ponto": {
            "preenchimento": "ESCALA",
            "escala": {
                "tipo": "CINCO_POR_UM",
                "jornadas": [
                    {"turnos": [{"entrada": "17:00", "saida": "20:30"},
                                {"entrada": "21:00", "saida": "00:00"},
                                {"entrada": "00:00", "saida": "06:00"}]},
                    {"turnos": [{"entrada": "21:00", "saida": "06:00"}]},
                    {"turnos": []},
                ],
            },
        },
    }
    out = normalize_v2_json(data)
    j = out["cartao_de_ponto"]["escala"]["jornadas"]
    # linha 1 (exemplo literal do usuário): 17:00-20:30, 21:00-23:59
    assert j[0]["turnos"] == [{"entrada": "17:00", "saida": "20:30"},
                              {"entrada": "21:00", "saida": "23:59"}], (
        "REGRESSÃO #80-BZ: par quebrado deve capar em 23:59 na linha do dia")
    # linha 2: sobra da véspera (00:00-06:00) + overnight próprio capado (21:00-23:59)
    assert j[1]["turnos"][0] == {"entrada": "00:00", "saida": "06:00"}, (
        "REGRESSÃO #80-BZ: sobra pós-meia-noite deve abrir a linha seguinte")
    assert {"entrada": "21:00", "saida": "23:59"} in j[1]["turnos"], (
        "REGRESSÃO #80-BZ: overnight único deve ser capado em 23:59 na própria linha")
    # linha 3 (folga): recebe a sobra do overnight da linha 2
    assert j[2]["turnos"] == [{"entrada": "00:00", "saida": "06:00"}], (
        "REGRESSÃO #80-BZ: sobra do último dia trabalhado deve cair na folga")
    src2 = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert '_escala_plantao = str(tipo_escala).startswith("DOZE")' in src2, (
        "REGRESSÃO #80-BZ: auto-compute voltou a rodar em escala semanal")


def test_inv116_honorario_informado_sem_placeholder_001():
    """#80-BZ-2 (0000042-58, 27/07/2026): honorário do RECLAMANTE gravado com
    R$ 0,01 — a IA emitia placeholder quando a sentença fixa % sobre base não
    computável ("pedidos improcedentes, a apurar em liquidação"). Invariantes:
    normalizer zera o placeholder (campo vazio p/ o calculista informar na
    prévia) e o bot RECUSA criar honorário INFORMADO sem valor real."""
    from modules.json_normalizer import normalize_v2_json
    data = {"honorarios": [{
        "tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMANTE",
        "tipo_valor": "INFORMADO", "valor_informado_brl": 0.01,
        "comentarios": "10% sobre pedidos improcedentes",
    }]}
    out = normalize_v2_json(data)
    h = out["honorarios"][0]
    assert h["valor_informado_brl"] is None, (
        "REGRESSÃO #80-BZ-2: placeholder 0,01 não foi zerado pelo normalizer")
    assert "VALOR A INFORMAR" in (h.get("comentarios") or "").upper(), (
        "REGRESSÃO #80-BZ-2: comentário de alerta ao calculista removido")
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    i = src.find("def fase_honorarios")
    corpo = src[i:i + 6000]
    assert "#80-BZ-2" in corpo and "NÃO criado" in corpo, (
        "REGRESSÃO #80-BZ-2: bot voltou a criar honorário INFORMADO sem valor")


def test_inv117_save_lento_nao_e_falha_e_fidelidade_persistida():
    """#80-CA/#80-CB (0000127-78, 27/07/2026): (a) save de parâmetros sem
    NENHUMA mensagem JSF = provavelmente LENTO (Drools >30s) — abortar era
    falso negativo: o save persistia mas o pós-save (Regerar+BK) não rodava e
    os reflexos da verba ficavam inativos (PLUS SALARIAL: 3 faltantes). Poll
    paciente extra (~120s) antes de decidir. (b) O relatório de fidelidade
    #80-AK é persistido (<sessao>.fidelidade.json) e exibido na página do
    processo p/ guiar a correção manual."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "#80-CA sem mensagem de erro" in src and "save pode estar LENTO" in src, (
        "REGRESSÃO #80-CA: poll paciente do save lento removido")
    assert "_fidelidade_resultado = self._reconciliar_fidelidade_pjc" in src, (
        "REGRESSÃO #80-CB: resultado da fidelidade não é mais guardado no bot")
    web = (REPO_ROOT / "modules" / "webapp_v2.py").read_text(encoding="utf-8")
    assert ".fidelidade.json" in web and "Fidelidade 100%" in web, (
        "REGRESSÃO #80-CB: persistência/painel de fidelidade removidos da página do processo")


def test_inv118_verba_nao_casa_string_de_reflexo():
    """#80-CC (0000127-78, 27/07/2026): a verba '13º SALÁRIO' INEXISTENTE no
    PJC passava como presente casando a string do reflexo '13º SALÁRIO SOBRE
    HORAS EXTRAS 50%' (falso 'verbas 8/8') — a verba Manual perdida sumia do
    relatório de fidelidade. Strings com ' SOBRE ' ficam fora do universo de
    match de VERBAS."""
    import io
    import zipfile
    import types
    import importlib
    mod = importlib.import_module("modules.playwright_v2")
    Bot = mod.PlaywrightAutomatorV2
    buf = io.BytesIO()
    xml = ("<root><descricao>HORAS EXTRAS 50%</descricao>"
           "<Reflexo><nome>13º SALÁRIO SOBRE HORAS EXTRAS 50%</nome>"
           "<descricao>13º SALÁRIO SOBRE HORAS EXTRAS</descricao><ativo>true</ativo></Reflexo>"
           "</root>")
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("CALC.PJC", xml.encode("iso-8859-1", "replace"))
    v13 = types.SimpleNamespace(nome_pjecalc="13o SALARIO", expresso_alvo="13o SALARIO", reflexos=[])
    vhe = types.SimpleNamespace(nome_pjecalc="HORAS EXTRAS 50%", expresso_alvo="HORAS EXTRAS 50%", reflexos=[])
    logs = []
    fs = types.SimpleNamespace(
        previa=types.SimpleNamespace(verbas_principais=[v13, vhe]),
        log=logs.append,
        _norm_desc_fidelidade=Bot._norm_desc_fidelidade,
        _STOP_FID=Bot._STOP_FID)
    fs._tokens_fidelidade = types.MethodType(Bot._tokens_fidelidade, fs)
    res = Bot._reconciliar_fidelidade_pjc(fs, buf.getvalue())
    assert "13o SALARIO" in res["verbas_faltantes"], (
        "REGRESSÃO #80-CC: verba inexistente casou string de reflexo (falso presente)")
    assert "HORAS EXTRAS 50%" not in res["verbas_faltantes"], (
        "REGRESSÃO #80-CC: verba realmente presente foi dada como faltante")


def test_inv119_fase_cs_com_retry():
    """#80-CE (0000408-54, 28/07/2026): a Fase 9 (CS/INSS) morria de primeira
    ("Execution context was destroyed" — corrida com navegação Seam) sem
    retry: parâmetros de CS da prévia pulados + risco RN02 (página nem
    visitada/salva). Retry ×3 com estabilização."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "def _fase_contribuicao_social_impl" in src, (
        "REGRESSÃO #80-CE: impl da Fase 9 sem wrapper de retry")
    ini = src.find("def fase_contribuicao_social")
    corpo = src[ini:src.find("def _fase_contribuicao_social_impl")]
    assert "range(1, 4)" in corpo and "Fase 9 CS (tentativa" in corpo, (
        "REGRESSÃO #80-CE: retry ×3 da Fase 9 removido")
    assert "🛑 Fase 9 CS falhou após 3 tentativas" in corpo, (
        "REGRESSÃO #80-CE: exaustão do retry deve ser ALTA, não silenciosa")


def test_inv120_escopo_deferido_zera_valordevido_nao_so_desmarca():
    """#80-CG (auditoria 03/09/2026 — 516 prévias / 201 PJCs / 24 diffs): a
    aplicação do escopo deferido (13º/férias proporcionais) DEVE zerar o
    `valorDevido` da ocorrência, não apenas desmarcar o checkbox `:ativo`.

    Medido: em 13 de 13 cálculos com janela o PJC exportado saiu com as
    ocorrências de anos NÃO condenados ainda valoradas — inclusive naqueles em
    que o log dizia "✓ desativada" (0000513-31: 20/12/2025 permaneceu com 3
    avos e R$ 557,50). Desmarcar `:ativo` não remove o valor do PJC. O remédio
    que o calculista aplica à mão é ZERAR o devido (0001107-45: 13º de
    2022/2023/2024 → devido=null). Excesso confirmado: R$ 25,6 mil."""
    src = PLAYWRIGHT_V2
    ini = src.find("def _filtrar_ocorrencias_por_janela")
    assert ini > 0, "REGRESSÃO #80-CG: _filtrar_ocorrencias_por_janela sumiu"
    corpo = src[ini:src.find("def _configurar_ocorrencias_informado_inline")]
    # zera o valorDevido (não só desmarca ativo)
    assert "_zerar_ocorrencia" in corpo, (
        "REGRESSÃO #80-CG: voltou a apenas desmarcar :ativo — o valor persiste no PJC")
    assert "def _zerar_ocorrencia" in src
    zer = src[src.find("def _zerar_ocorrencia"):]
    assert "valorDevido" in zer[:1600] and "'0,00'" in zer[:1600], (
        "REGRESSÃO #80-CG: _zerar_ocorrencia deve setar valorDevido=0,00")
    # verificação no re-render (ground truth do bean) — não confiar no click
    assert "_ler_ocorrencias_da_grade" in corpo, (
        "REGRESSÃO #80-CG: sem re-leitura da grade o '✓' volta a ser falso-positivo")
    assert "_valor_nao_zerado" in corpo
    # falha NUNCA silenciosa (o 'filtro pulado' custou 5 cálculos)
    assert "_registrar_pendencia_escopo" in corpo, (
        "REGRESSÃO #80-CG: falha de aplicação do escopo voltou a ser silenciosa")
    assert "ESCOPO DEFERIDO NÃO APLICADO" in corpo
    # retry + gate #80-H antes de navegar (causa do skip silencioso)
    assert "_aguardar_servidor_ocioso" in corpo
    assert "range(1, 4)" in corpo, "REGRESSÃO #80-CG: retry ×3 do linkOcorrencias removido"


def test_inv121_guarda_escopo_deferido_pos_pjc():
    """#80-CG: guarda READ-ONLY que confere, no PJC exportado, se há
    competências valoradas FORA do escopo deferido pela sentença.

    Nenhum alerta do PJE-Calc pega isso — a liquidação fecha com totalErros=0
    porque as ocorrências extras são internamente válidas; só não foram
    condenadas. Validada contra o corpus real: pega os 4 excessos de 13º
    confirmados por PJC definitivo (R$ 19.414,46) e fica silenciosa nos 15
    cálculos corretos."""
    src = PLAYWRIGHT_V2
    assert "def _verificar_escopo_deferido_pjc" in src, (
        "REGRESSÃO #80-CG: guarda de escopo deferido removida")
    corpo = src[src.find("def _verificar_escopo_deferido_pjc"):
                src.find("def _norm_desc_fidelidade")]
    assert "excessos_13" in corpo and "ferias_suspeitas" in corpo
    # limiar de férias SEM tolerância (+1 perde os dois casos reais medidos)
    assert "limite = len(pas)" in corpo, (
        "REGRESSÃO #80-CG: limiar de férias afrouxado — com len(pas)+1 o gate "
        "perde 0000565-27 (R$ 4.186,84) e 0001972-05 (R$ 2.018,94)")
    assert "limite = len(pas) + 1" not in corpo
    # encadeada ao export, junto da fidelidade #80-AK, e best-effort
    assert "_verificar_escopo_deferido_pjc(pjc_bytes)" in src
    assert '["escopo_deferido"] = _esc' in src


def test_inv122_sumula_340_multiplicador_so_adicional():
    """#80-CH: Súmula 340 do TST — horas extras sobre PARCELA VARIÁVEL
    (comissionista/produtividade/peça/gorjeta) condenam SÓ o ADICIONAL:
    multiplicador 0.5 / 0.55 / 0.6 …, NUNCA 1.5 / 1.55 / 1.6 (hora cheia do
    mensalista).

    Antes desta regra a expressão "Súmula 340" não existia em NENHUMA camada do
    sistema: das 2 ocorrências históricas uma saiu 0.5 (certa) e outra 1.55
    (errada, exportada no PJC do 0001002-68 — R$ 14.302,70 contra ~R$ 5.075,15
    devidos, R$ 9,2 mil a maior)."""
    from modules.json_normalizer import normalize_v2_json
    pc = {"estado_uf": "CE", "municipio": "X", "data_admissao": "01/01/2020",
          "data_demissao": "01/01/2024", "data_ajuizamento": "01/02/2024",
          "data_inicio_calculo": "01/01/2020", "data_termino_calculo": "01/01/2024"}

    def _mult(nome, mult, com="", base=None):
        d = {"parametros_calculo": pc, "verbas_principais": [
            {"id": "v", "nome_pjecalc": nome, "parametros": {
                "comentarios": com,
                "formula_calculado": {"multiplicador": mult, "base_calculo": base}}}]}
        out = normalize_v2_json(d)
        return out["verbas_principais"][0]["parametros"]["formula_calculado"]["multiplicador"]

    var = {"tipo": "HISTORICO_SALARIAL", "historico_nome": "SALARIO POR PRODUTIVIDADE"}
    fixo = {"tipo": "HISTORICO_SALARIAL", "historico_nome": "SALARIO BASE",
            "bases_compostas": [{"verba": "COMISSAO EXTRAFOLHA", "integralizar": "NAO"}]}

    # coage a hora cheia quando a base é (só) parcela variável
    assert _mult("HORAS EXTRAS 55% - COMISSIONISTA - SUM 340 TST", 1.55, base=var) == 0.55
    assert _mult("HORAS EXTRAS 50%", 1.5, com="comissionista", base=var) == 0.5
    assert _mult("HORAS EXTRAS 100%", 2.0, com="Sumula 340 TST", base=var) == 1.0

    # NÃO toca HE de mensalista (salário fixo, sem sinal de parcela variável)
    assert _mult("HORAS EXTRAS 50%", 1.5, com="HE sobre salario fixo mensal") == 1.5
    # NÃO toca multiplicador que já é só-adicional
    assert _mult("HORAS EXTRAS 100%", 1.0, com="Sumula 340", base=var) == 1.0
    # NÃO toca verba que não é hora extra
    assert _mult("ADICIONAL NOTURNO", 1.2, com="comissionista", base=var) == 1.2

    # ⚠ BASE MISTA (fixo + variável): NUNCA coagir — cortar pela metade
    # subestimaria a parte FIXA. Súmula 340 pede DUAS verbas. (0000855-42)
    assert _mult("HORAS EXTRAS 50%", 1.5, com="salario + comissoes", base=fixo) == 1.5


def test_inv123_sumula_340_no_prompt():
    """#80-CH: a regra da Súmula 340 tem de estar no prompt (camada primária) —
    o normalizer é apenas salvaguarda."""
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    assert "Súmula 340" in P, "REGRESSÃO #80-CH: regra da Súmula 340 sumiu do prompt"
    assert "INVARIANTE PERMANENTE" in P
    # a tabela adicional→multiplicador precisa dos valores corretos
    for m in ("0.5", "0.55", "0.6"):
        assert m in P, f"REGRESSÃO #80-CH: multiplicador {m} sumiu da tabela"
    assert "multiplicador = adicional / 100" in P, (
        "REGRESSÃO #80-CH: a regra mecânica do multiplicador sumiu")


def test_inv124_painel_escopo_nao_e_encoberto_por_fidelidade_ok():
    """#80-CG: o painel da página do processo tem de mostrar o excesso de
    competências MESMO quando a fidelidade prévia↔PJC está 100%.

    Um PJC pode conter todas as verbas da prévia (fidelidade OK) e ainda assim
    liquidar 13º/férias além do deferido — foi o que passou despercebido em 13
    de 13 cálculos. Se o '✅ Fidelidade 100%' continuar gateado só por
    `_fid['ok']`, ele encobre o excesso."""
    src = (REPO_ROOT / "modules" / "webapp_v2.py").read_text(encoding="utf-8")
    assert 'if _fid.get("ok") and (not _esc or _esc.get("ok")):' in src, (
        "REGRESSÃO #80-CG: '✅ Fidelidade 100%' voltou a ignorar o escopo deferido")
    assert "_fid_html += _esc_html" in src, (
        "REGRESSÃO #80-CG: bloco do escopo deferido não é anexado ao painel")
    assert "PJC diverge do deferido" in src
    assert "excessos_13" in src and "ferias_suspeitas" in src
    assert "pendencias_aplicacao" in src


def test_inv125_gate_confere_periodo_da_verba_previa_vs_pjc():
    """#80-CI: o gate tem de conferir o PERÍODO de cada verba (prévia × PJC).

    Regra arquitetural do projeto: a automação APENAS APLICA o JSON que passou
    pela prévia. Período divergente = save de parâmetros que não persistiu — a
    verba ficou com o default do Expresso (contrato inteiro), o que infla as
    rescisórias (SALDO/AVISO/MULTA 477) e, no 13º, faz apurar avos de anos não
    condenados.

    Medido no corpus (03/09/2026): 20 dos 89 PJCs comparáveis têm ao menos uma
    verba com período diferente do da prévia — sempre a verba que ficou sem o
    `comentarios`, isto é, a que perdeu o save. No extremo (0001919-24) NENHUMA
    das 8 verbas recebeu parâmetros e o 13º deferido só para 2025 liquidou de
    2021 a 2025. Nada no sistema acusava isso: o #80-AK confere PRESENÇA da
    verba, não seus parâmetros."""
    src = PLAYWRIGHT_V2
    corpo = src[src.find("def _verificar_escopo_deferido_pjc"):
                src.find("def _norm_desc_fidelidade")]
    assert "periodos_divergentes" in corpo, (
        "REGRESSÃO #80-CI: checagem de período prévia↔PJC removida do gate")
    # o índice do PJC precisa carregar o período de cada verba
    assert '"pi": _pi.strftime' in corpo and '"pf": _pf.strftime' in corpo
    # comparação por CONJUNTO de períodos (XStream repete a verba aninhada nos
    # reflexos; a prévia pode ter homônimas, ex.: 4× FÉRIAS + 1/3)
    assert "_per_pjc" in corpo and "achados" in corpo, (
        "REGRESSÃO #80-CI: comparação por conjunto de períodos removida — "
        "voltaria a dar falso positivo com verba aninhada/homônima")
    # verba AUSENTE do PJC é assunto do #80-AK; não duplicar aqui
    assert "não duplicar aqui" in corpo
    # painel da página do processo mostra a divergência
    web = (REPO_ROOT / "modules" / "webapp_v2.py").read_text(encoding="utf-8")
    assert "periodos_divergentes" in web, (
        "REGRESSÃO #80-CI: divergência de período sumiu do painel do processo")


def test_inv126_anthropic_sdk_com_teto_de_versao():
    """#80-CJ (produção, 04/09/2026): o SDK `anthropic` PRECISA de teto <1.0.

    A 1.x REMOVEU `temperature` de `Messages.create()` (trocado por
    `output_config`, que só expõe `effort`/`format` — sem controle de
    sampling). Com o requirement aberto (`anthropic>=0.40.0`), o rebuild da
    imagem no deploy puxou a 1.3.0 e TODA extração via IA passou a falhar com
    `Messages.create() got an unexpected keyword argument 'temperature'` —
    a UI reportava o erro como falta de crédito na API, o que despistava.

    A extração jurídica exige `temperature=0` por reprodutibilidade
    (CLAUDE.md). Migrar para a 1.x = abrir mão disso; é decisão deliberada,
    não pode voltar a acontecer por um rebuild."""
    import re as _re
    for nome in ("requirements.txt", "requirements-cloud.txt"):
        txt = (REPO_ROOT / nome).read_text(encoding="utf-8")
        linha = [l for l in txt.splitlines()
                 if l.strip().startswith("anthropic") and not l.strip().startswith("#")]
        assert linha, f"{nome}: requirement do anthropic sumiu"
        assert _re.search(r"<\s*1\.0", linha[0]), (
            f"REGRESSÃO #80-CJ: {nome} voltou a permitir anthropic 1.x "
            f"({linha[0]!r}) — a extração quebra com 'unexpected keyword "
            f"argument temperature'")
    # o código realmente depende de temperature nas 3 camadas de extração
    for mod in ("modules/webapp_extracao.py", "modules/extraction_v2.py"):
        assert "temperature=" in (REPO_ROOT / mod).read_text(encoding="utf-8")


def test_inv127_verificacao_do_escopo_usa_o_checkbox_ativo():
    """#80-CK (piloto 0000772-26, 04/09/2026): a confirmação de que uma
    ocorrência saiu do cálculo tem de olhar o checkbox `:ativo`, NUNCA só o
    valorDevido.

    Em verba CALCULADO (13º/férias com quantidade=AVOS) a coluna de valor da
    grade vem VAZIA — o devido é computado na liquidação, não digitado (o mesmo
    fato já registrado no #80-AG/v17). Verificar "valor != 0" dava sucesso
    trivial para toda ocorrência e o log declarava "✓ ZERADAS e confirmadas no
    bean" sem nada ter mudado: o PJC do piloto saiu com os mesmos R$ 5.962,59
    de 13º das 4 competências não deferidas.

    No PJC definitivo do calculista a ocorrência removida aparece com
    `devido=null` e os avos preservados — ou seja, ela é INATIVADA, não zerada.
    """
    src = PLAYWRIGHT_V2
    ini = src.find("def _filtrar_ocorrencias_por_janela")
    corpo = src[ini:src.find("def _configurar_ocorrencias_informado_inline")]
    assert 'inativa = cur.get("ativo") is False' in corpo, (
        "REGRESSÃO #80-CK: a verificação voltou a ignorar o checkbox :ativo")
    assert 'cur["valor"] != ""' in corpo, (
        "REGRESSÃO #80-CK: valor vazio (verba CALCULADO) voltaria a contar como "
        "'zerado' — falso positivo que declara sucesso sem alterar nada")
    # a grade precisa expor o estado do checkbox p/ a verificação
    assert "ativo: ativo" in src or "'ativo':" in src or '"ativo"' in src
    grade = src[src.find("def _ler_ocorrencias_da_grade"):]
    assert "checkbox" in grade[:1800] and "ativo" in grade[:1800]


def test_inv128_escopo_deferido_aplicado_antes_do_liquidar():
    """#80-CM: o filtro de escopo deferido roda IMEDIATAMENTE ANTES do Liquidar
    (Fase 14.0b) — NUNCA no fim da Fase 4.

    Diagnóstico por sondas (0000772-26, 04/09/2026):
        A (fim da Fase 4, pós-filtro) → 20/12/2022 ativo=False val='0,00'
        B (início da Fase 14)         → 20/12/2022 ativo=True  val=''
        C (pós-liquidação)            → 20/12/2022 ativo=True  val='1.084,11'

    O save do filtro PERSISTE (A confirma em navegação nova). Quem desfaz são
    os Regerar Ocorrências GLOBAIS das fases intermediárias: desde o #76c o
    Regerar marca `selecionarTodos` (sem isso é no-op), então regerar por causa
    de QUALQUER verba recria as ocorrências do 13º e reativa as competências
    não deferidas. Entre B e o Liquidar não há Regerar algum — é o único ponto
    seguro do fluxo."""
    src = PLAYWRIGHT_V2
    fase14 = src[src.find("def fase_liquidar_e_exportar"):]
    assert "_filtrar_ocorrencias_por_janela(_v)" in fase14[:9000], (
        "REGRESSÃO #80-CM: filtro de escopo saiu da Fase 14 (pré-Liquidar)")
    assert "14.0b" in fase14[:9000]
    # e NÃO pode ter voltado para o fim da Fase 4
    fase4 = src[:src.find("def fase_liquidar_e_exportar")]
    assert "_filtrar_ocorrencias_por_janela(_v)" not in fase4, (
        "REGRESSÃO #80-CM: filtro voltou para a Fase 4 — os Regerar globais "
        "das fases seguintes o desfazem (ativo=False → ativo=True)")
    # o motivo tem de ficar registrado no ponto onde ele NÃO roda mais
    assert "selecionarTodos" in fase4[fase4.find("#72/#80-CM"):][:900]


def test_inv129_save_sem_mensagem_verificado_por_releitura_pos_cancelar():
    """#80-CO: ausência de mensagem de sucesso NÃO prova save falho — o bot
    relê o período no bean. E a releitura tem de vir DEPOIS do Cancelar.

    Diagnóstico (0000977-55, 04/09/2026):
    - #80-CN: no save "falho" os campos ficam com os valores NOVOS
      (periodoInicial=01/05/2026) e não há erro de campo — o servidor não
      rejeitou. Falta só a mensagem, instável nesse form.
    - O form de Alteração é STICKY: com ele aberto, navegar para
      li_calculo_verbas NÃO leva à listagem. A 1ª versão da releitura rodava
      ANTES do Cancelar e media `nLinks: 0, celulas: []` — não media nada.

    Efeito antes do fix: 19 processos com a verba rescisória mantendo o período
    do Expresso (contrato inteiro), que é o que o #80-CI denuncia."""
    src = PLAYWRIGHT_V2
    assert "def _reler_periodo_da_verba" in src and "def _save_persistiu_por_releitura" in src, (
        "REGRESSÃO #80-CO: verificação do save por releitura removida")
    h = src[src.find("def _save_persistiu_por_releitura"):
            src.find("def _reler_periodo_da_verba")]
    assert "STICKY" in h, (
        "REGRESSÃO #80-CO: perdeu-se o registro de que a releitura só funciona "
        "após o Cancelar (form sticky)")
    rel = src[src.find("def _reler_periodo_da_verba"):
              src.find("def _configurar_parametros_pos_expresso")]
    assert "periodoInicialInputDate" in rel and "linkParametrizar" in rel
    assert "_aguardar_servidor_ocioso" in rel, (
        "REGRESSÃO #80-CO: releitura sem o gate #80-H volta a arriscar LockTimeout")
    assert "nLinks" in rel, (
        "REGRESSÃO #80-CO: releitura sem diagnóstico volta a falhar em silêncio")
    # a chamada fica DEPOIS do Cancelar e ANTES do raise
    cfg = src[src.find("def _configurar_parametros_pos_expresso"):]
    i_cancel = cfg.find("Falha cancelar form")
    i_chama = cfg.find("_save_persistiu_por_releitura(v)")
    i_raise = cfg.find("raise ParametrosVerbaAbortadosError", i_cancel)
    assert 0 < i_cancel < i_chama < i_raise, (
        "REGRESSÃO #80-CO: releitura saiu de entre o Cancelar e o raise — antes "
        "do Cancelar ela lê o form, não a listagem, e não mede nada")


def test_inv130_radio_valor_espera_painel_renderizar():
    """#80-CP: após trocar o radio `valor` (CALCULADO ⇄ INFORMADO) o bot tem de
    ESPERAR o painel novo existir — `_aguardar_ajax` sozinho não basta.

    Medido no 0000977-55 (05/09/2026): logo após `radio valor = INFORMADO` vinha
    `radio geraReflexo: Element is not attached to the DOM`. O bot seguia
    preenchendo (e "confirmando") num form já substituído e clicava um `salvar`
    morto — nada era submetido: campos guardavam o digitado, o servidor não
    devolvia sucesso NEM erro (por isso o #80-CN não achava erro de campo) e o
    bean ficava com o período antigo (`#80-CO`: bean 01/02/2024, esperado
    01/05/2026, 3 tentativas).

    Prova de que é o radio `valor`: no mesmo cálculo AVISO PRÉVIO, FÉRIAS + 1/3
    e MULTA 477 usam o MESMO caminho de save e persistem — nenhuma delas troca
    `valor`. Efeito acumulado: 19 processos com a verba rescisória no período
    do Expresso (contrato inteiro), denunciados pelo #80-CI."""
    src = PLAYWRIGHT_V2
    i = src.find('valor_mudou = self._marcar_radio_se_diferente("valor"')
    assert i > 0, "REGRESSÃO #80-CP: troca do radio valor sumiu"
    seg = src[i:i + 2200]
    assert "#80-CP" in seg, "REGRESSÃO #80-CP: espera do painel removida"
    assert "wait_for_selector" in seg and 'state="visible"' in seg, (
        "REGRESSÃO #80-CP: voltou a confiar só em _aguardar_ajax — o campo "
        "seguinte pega o DOM antigo e o save não submete")
    assert "valorInformadoDoDevido" in seg and "tipoDaBaseTabelada" in seg, (
        "REGRESSÃO #80-CP: âncoras dos dois painéis (INFORMADO/CALCULADO) perdidas")


def test_inv131_checarValor_reneutralizado_antes_do_click():
    """#80-CQ: `checarValor` tem de ser re-neutralizado IMEDIATAMENTE antes do
    click em Salvar — neutralizar só no topo do helper não basta.

    Medido no 0000977-55 (08/09/2026): o silenciador do topo funcionava (não
    houve aviso de "NÃO neutralizado"), mas no momento do save `checarValor`
    era de novo a função ORIGINAL do PJE-Calc — o re-render A4J re-executa o
    <script> do xhtml e apaga a sobrescrita.

    Com a original no ar e `valor` alterado (CALCULADO⇄INFORMADO), ela chama
    confirma(), que abre modal jQuery e devolve FALSE: o onclick devolve false
    e NADA é submetido. Daí o quadro que nenhuma outra hipótese explicava —
    sem mensagem de sucesso, sem erro de campo (#80-CN), campos com os valores
    digitados e bean inalterado (#80-CO: 01/02/2024 em vez de 01/05/2026).

    Só dispara em verba que muda `valor`: no mesmo cálculo AVISO PRÉVIO,
    FÉRIAS + 1/3 e MULTA 477 salvam pelo mesmo caminho e persistem."""
    src = PLAYWRIGHT_V2
    ini = src.find("def _clicar_salvar_flex")
    assert ini > 0
    corpo = src[ini:ini + 4200]
    i_hover = corpo.find("target.hover(")
    i_sil = corpo.find("_silenciar_dialog_confirma_valor()", i_hover)
    i_click = corpo.find("target.click(timeout=timeout_ms)")
    assert 0 < i_hover < i_sil < i_click, (
        "REGRESSÃO #80-CQ: a re-neutralização de checarValor saiu de imediatamente "
        "antes do click — o re-render A4J restaura a original e o modal bloqueia "
        "o save em silêncio")
    # o silenciador precisa continuar reportando se a sobrescrita valeu
    sil = src[src.find("def _silenciar_dialog_confirma_valor"):]
    assert "neutralizado" in sil[:2600], (
        "REGRESSÃO #80-CQ: silenciador voltou a não verificar a própria sobrescrita")


def test_inv132_saldo_salario_calculado_com_proporcionalidade():
    """#80-CR: SALDO DE SALÁRIO é SEMPRE CALCULADO com proporcionalidade, e o
    período vai do 1º dia do mês da dispensa até a dispensa.

    Regra do usuário (juiz/calculista, 08/09/2026): o saldo é sempre a fração
    do último mês trabalhado; a base é o último salário com a opção de
    proporcionalidade marcada, que faz o PJE-Calc ratear pelos dias do período.
    O aviso prévio indenizado projetado NUNCA entra. E o preferido é que o
    PJE-Calc apure — o sistema só ajusta os parâmetros.

    Auditoria de 56 processos: `proporcionaliza=SIM` aparecia em ZERO; 41
    saldos eram INFORMADO (28 sem exceção nenhuma), com a IA fazendo a conta à
    mão. Dos 15 CALCULADO, 13 usavam divisor=30 + quantidade=<dias contados>,
    modelo que já produziu `quantidade=30` num saldo e `divisor=220` em outro."""
    from modules.json_normalizer import normalize_v2_json
    pc = {"estado_uf": "CE", "municipio": "X", "data_admissao": "01/02/2024",
          "data_demissao": "13/05/2026", "data_ajuizamento": "01/06/2026",
          "data_inicio_calculo": "01/02/2024", "data_termino_calculo": "18/06/2026"}

    _hist = [{"nome": "ULTIMA REMUNERACAO", "tipo_valor": "INFORMADO",
              "valor_brl": 1800.0, "competencia_inicial": "01/02/2024",
              "competencia_final": "13/05/2026"}]

    def _saldo(historicos=None, **par):
        base = {"id": "v", "nome_pjecalc": "SALDO DE SALÁRIO", "parametros": par}
        return normalize_v2_json(
            {"parametros_calculo": pc, "verbas_principais": [base],
             "historico_salarial": _hist if historicos is None else historicos}
        )["verbas_principais"][0]["parametros"]

    # INFORMADO com valor calculado à mão → CALCULADO + proporcionalidade
    p = _saldo(valor="INFORMADO", periodo_inicio="01/05/2026", periodo_fim="13/05/2026",
               valor_devido={"tipo": "INFORMADO", "valor_informado_brl": 775.14})
    assert p["valor"] == "CALCULADO", "REGRESSÃO #80-CR: saldo voltou a ser INFORMADO"
    fc = p["formula_calculado"]
    assert fc["base_calculo"]["proporcionaliza"] == "SIM", (
        "REGRESSÃO #80-CR: proporcionalidade do saldo removida — é ela que faz "
        "o PJE-Calc ratear pelos dias do período")
    assert fc["divisor"]["valor"] == 1 and fc["multiplicador"] == 1
    assert fc["quantidade"]["valor"] == 1, (
        "REGRESSÃO #80-CR: voltou a contar dias na quantidade")
    assert p["valor_devido"]["valor_informado_brl"] is None

    # período com AP projetado → cortado na dispensa; início no 1º do mês
    p2 = _saldo(valor="CALCULADO", periodo_inicio="09/05/2026", periodo_fim="18/06/2026")
    assert p2["periodo_inicio"] == "01/05/2026" and p2["periodo_fim"] == "13/05/2026", (
        "REGRESSÃO #80-CR: período do saldo deve ir do 1º dia do mês da dispensa "
        "até a dispensa, sem projeção de aviso prévio")

    # SALÁRIO RETIDO rotulado como saldo → NÃO coagir (é verba de mês integral)
    p3 = _saldo(valor="INFORMADO", periodo_inicio="01/03/2026", periodo_fim="31/03/2026",
                valor_devido={"tipo": "INFORMADO", "valor_informado_brl": 2000.0})
    assert p3["valor"] == "INFORMADO", (
        "REGRESSÃO #80-CR: salário retido (mês fora da dispensa) não pode ser "
        "coagido para o modelo do saldo")

    # #80-DA: a base tem de ser NOMEADA — base HISTORICO_SALARIAL sem
    # `historico_nome` faz o bot incluir o histórico '' e o PJE-Calc recusa o
    # save ("Campo obrigatório: Histórico Salarial").
    assert fc["base_calculo"].get("historico_nome") == "ULTIMA REMUNERACAO", (
        "REGRESSÃO #80-DA: base do saldo sem histórico nomeado")

    # sem histórico identificável → NÃO coagir (preservar o valor da IA)
    p4 = _saldo(historicos=[
        {"nome": "SALARIO BASE", "tipo_valor": "INFORMADO", "valor_brl": 1500.0,
         "competencia_inicial": "01/02/2024", "competencia_final": "13/05/2026"},
        {"nome": "ADICIONAL DE INSALUBRIDADE", "tipo_valor": "INFORMADO",
         "valor_brl": 300.0, "competencia_inicial": "01/02/2024",
         "competencia_final": "13/05/2026"}],
        valor="INFORMADO", periodo_inicio="01/05/2026", periodo_fim="13/05/2026",
        valor_devido={"tipo": "INFORMADO", "valor_informado_brl": 775.14})
    assert p4["valor"] == "INFORMADO", (
        "REGRESSÃO #80-DA: saldo coagido para CALCULADO sem base nomeável — "
        "o PJE-Calc recusa o save e a liquidação trava")
    assert p4["periodo_inicio"] == "01/05/2026", (
        "REGRESSÃO #80-DA: o período deve ser ajustado mesmo sem coerção")

    # histórico único → serve de base mesmo com nome qualquer
    p5 = _saldo(historicos=[{"nome": "SALARIO", "tipo_valor": "INFORMADO",
                             "valor_brl": 1500.0,
                             "competencia_inicial": "01/02/2024",
                             "competencia_final": "13/05/2026"}],
                valor="INFORMADO", periodo_inicio="01/05/2026",
                periodo_fim="13/05/2026",
                valor_devido={"tipo": "INFORMADO", "valor_informado_brl": 775.14})
    assert p5["valor"] == "CALCULADO"
    assert p5["formula_calculado"]["base_calculo"]["historico_nome"] == "SALARIO"


def test_inv133_saldo_salario_no_prompt():
    """#80-CR: a regra do saldo tem de estar no prompt (camada primária)."""
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    assert "§4.4.saldo" in P, "REGRESSÃO #80-CR: seção do saldo sumiu do prompt"
    assert "proporcionaliza: SIM" in P or "`proporcionaliza: SIM`" in P
    assert "SALÁRIO RETIDO" in P, (
        "REGRESSÃO #80-CR: distinção saldo × salário retido removida do prompt")
    assert "NUNCA incluir a projeção do aviso prévio" in P


def test_inv134_ferias_alerta_traz_avos_e_nao_decide():
    """#80-CS: o alerta de férias informa avos gerados × deferidos (estimativa)
    para orientar a conferência — e NUNCA decide o que zerar.

    Por que não automatizar: a derivação dos avos a partir de `ferias.periodos`
    erra ±1 contra o ground truth. Medido (08/09/2026): no PJC DEFINITIVO do
    0001107-45 o calculista manteve 19 avos (12 + 7) e a derivação dá 18; no
    0000772-26 a sentença defere 13 e a derivação dá 12. Um avo de erro faz a
    seleção automática escolher o subconjunto errado e SUBESTIMAR o título —
    erro pior que o excesso que a regra combate.

    Diferente do 13º, que tem janela de datas derivada do período deferido, a
    ocorrência de férias não carrega o período aquisitivo de origem e várias
    dividem a mesma data (0000772-26 tem duas em 30/04/2026). Enquanto não
    houver declaração explícita por ocorrência, o gate DETECTA e o humano
    decide."""
    src = PLAYWRIGHT_V2
    corpo = src[src.find("def _verificar_escopo_deferido_pjc"):
                src.find("def _norm_desc_fidelidade")]
    assert "avos_deferidos_aprox" in corpo and "avos_gerados" in corpo, (
        "REGRESSÃO #80-CS: alerta de férias voltou a não dimensionar o excesso")
    assert "excesso_aprox" in corpo
    assert "GOZADAS" in corpo, (
        "REGRESSÃO #80-CS: período aquisitivo GOZADO voltou a contar como deferido")
    assert "±1 avo" in corpo or "estimativa" in corpo, (
        "REGRESSÃO #80-CS: sumiu o aviso de que a estimativa não é exata — sem "
        "ele o número vira decisão automática, que é o que NÃO se quer aqui")
    # a zeragem automática continua restrita ao 13º (janela de datas)
    filt = src[src.find("def _filtrar_ocorrencias_por_janela"):
               src.find("def _configurar_ocorrencias_informado_inline")]
    assert "janela_ocorrencias_inicio" in filt and "avos" not in filt.split("def ")[0][:400]


def test_inv135_ferias_casadas_por_periodo_aquisitivo():
    """#80-CT: a ocorrência de férias no PJC carrega `dataInicialPeriodoAquisitivo`
    e `dataFinalPeriodoAquisitivo` — é a CHAVE que casa ocorrência ↔
    `ferias.periodos`. O gate usa isso e nomeia exatamente o que zerar.

    Validado contra o PJC DEFINITIVO do 0001107-45 (08/09/2026): as duas
    ocorrências que o calculista manteve são exatamente as cujo PA consta de
    ferias.periodos; as duas que ele zerou (R$ 2.101,71 + R$ 2.227,80 =
    R$ 4.329,51) têm PA de anos não deferidos. 4/4.

    Tolerância de 45 dias no fim do PA: a data declarada pela IA diverge da
    apurada pelo PJE-Calc (0000772-26 declarou 01/05/2026, apurado 08/06/2026).
    45 dias não alcança o PA vizinho, que dista um ano.

    ⚠ Continua sendo DETECÇÃO, não zeragem: a grade editável
    (parametrizar-ocorrencia.xhtml) NÃO expõe o período aquisitivo — só
    dataInicial, valorDevido e ativo. A chave existe no PJC exportado, não no
    formulário, então o bot não tem como casar em tempo de preenchimento."""
    src = PLAYWRIGHT_V2
    corpo = src[src.find("def _verificar_escopo_deferido_pjc"):
                src.find("def _norm_desc_fidelidade")]
    assert "dataFinalPeriodoAquisitivo" in corpo, (
        "REGRESSÃO #80-CT: chave do período aquisitivo removida do índice")
    assert '"criterio": "periodo_aquisitivo"' in corpo
    assert "45" in corpo, "REGRESSÃO #80-CT: tolerância do fim do PA removida"
    # guarda: se NADA casar, não acusar tudo (a declaração é que está fora)
    assert "if _dentro:" in corpo, (
        "REGRESSÃO #80-CT: sem a guarda, uma declaração divergente faria o gate "
        "acusar TODAS as ocorrências como indevidas")
    # e segue sem zeragem automática de férias
    filt = src[src.find("def _filtrar_ocorrencias_por_janela"):
               src.find("def _configurar_ocorrencias_informado_inline")]
    assert "PeriodoAquisitivo" not in filt, (
        "REGRESSÃO #80-CT: o filtro do browser não pode usar o PA — a grade "
        "editável não o expõe")


def test_inv136_ferias_navega_por_clique_no_sidebar_e_nao_pula_calado():
    """#80-CU: a Fase 7 (Férias) navega por CLIQUE no sidebar, e período
    aquisitivo sem linha na tabela NUNCA é pulado em silêncio.

    Diagnóstico (0000977-55, 08/09/2026): a fase caiu no fallback de URL direta
    ("→ navegou para li_calculo_ferias via url-nav direto") e a tabela veio
    vazia — a URL direta não invoca o factory @Begin do Seam, e a tabela é
    `#{lista}`, populada pelo bean (mesmo invariante já documentado para
    `prepararMinicrudsDasBasesCadastradas`). Resultado no log:

        ℹ Diagnóstico Férias: 0 linha(s) auto-geradas
        → Período 1: aquisitivo 01/02/2024 → 31/01/2025
          ⚠ JSON tem 2 períodos, mas só 0 linhas — pulando excedente
        ℹ Sem linhas de férias para salvar (página vazia)

    Ou seja: os períodos aquisitivos DEFERIDOS nunca chegavam ao PJE-Calc, que
    então apurava as férias do contrato inteiro. É a RAIZ do excesso que o
    #80-CT apenas detectava depois, no PJC.

    Princípio (regra do usuário): a prévia é fiel aos limites da condenação e a
    automação é fiel à prévia. A seção Férias é justamente onde a condenação se
    declara — pulá-la em silêncio quebra as duas pontas."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 22000]
    assert '_navegar_menu_via_click("li_calculo_ferias")' in corpo, (
        "REGRESSÃO #80-CU: Férias voltou a navegar por URL — a tabela `#{lista}` "
        "vem vazia e os períodos deferidos não são informados")
    assert "_fechar_e_reabrir_calculo" in corpo, (
        "REGRESSÃO #80-CU: sem o F+R, sidebar incompleto deixa a fase sem tabela")
    assert "#80-CU período aquisitivo" in corpo and "_pendencias_ferias" in corpo, (
        "REGRESSÃO #80-CU: período sem linha voltou a ser pulado em silêncio")
    # e a pendência aparece no gate
    gate = src[src.find("def _verificar_escopo_deferido_pjc"):
               src.find("def _norm_desc_fidelidade")]
    assert "ferias_nao_informadas" in gate


def test_inv137_ferias_salva_pelo_botao_certo():
    """#80-CV: o save da Fase 7 clica o botão 'Salvar' das Férias, NUNCA a
    cascata flex — que casava o 'Confirmar' de importar CSV.

    `ferias.xhtml` tem dois botões:
        <a4j:commandButton value="Confirmar" actionListener="importarCSV()"
                           process="pnlFileUpload">
        <h:commandButton   value="Salvar"    actionListener="salvar"
             onclick="$('formulario:isSalvarFerias').value='true'; ...">

    Medido no 0000977-55 (09/09/2026): o log dizia
    `✓ click salvar (cascata flex via value: value:CONFIRMAR)` e a página
    respondia `Erro. Campo obrigatório: Selecionar Arquivo CSV`. Resultado: com
    a tabela populada pelo #80-CU e as situações já marcadas (GOZADAS /
    INDENIZADAS), o save NUNCA acontecia e o PJC saía idêntico.

    O `isSalvarFerias` é o flag que o bean lê para tratar a submissão como save
    de férias — tem de ser setado antes do click."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 32000]
    i_save = corpo.find("#80-CV")
    assert i_save > 0, "REGRESSÃO #80-CV: save específico das Férias removido"
    bloco = corpo[i_save:i_save + 2000]
    assert "isSalvarFerias" in bloco, (
        "REGRESSÃO #80-CV: flag isSalvarFerias não é mais setado antes do click")
    assert "'SALVAR'" in bloco, (
        "REGRESSÃO #80-CV: o botão deixou de ser casado por value=='SALVAR'")
    assert "_clicar_salvar_flex" not in bloco, (
        "REGRESSÃO #80-CV: voltou a cascata flex, que casa o 'Confirmar' de "
        "importar CSV e faz o save das férias virar erro de arquivo")


def test_inv138_ferias_filtradas_por_indice_antes_do_liquidar():
    """#80-CX: as ocorrências de férias de período aquisitivo NÃO deferido são
    zeradas ANTES do Liquidar, e a chave é o ÍNDICE da linha — nunca a data.

    Por que não a data: duas ocorrências podem dividi-la (0000977-55 tem o PA
    integral e o proporcional em 13/05/2026; 0001107-45 idem em 11/10/2025).
    O 2º passe por data (#80-CW) casou 3/3 linhas e abortou pela guarda — a
    guarda funcionou, a chave é que estava errada.

    Sequência dos PAs, derivável só da prévia (validada em 33/33 PJCs reais):
        1º PA = max(admissão, aniversário da admissão ≤ (início do período da
                verba) − 1 ano);  PA[k] = 1º PA + k anos.

    Como é derivável antes de liquidar, NÃO se liquida duas vezes (observação
    do usuário, 09/09/2026): ajusta-se o parâmetro e liquida-se uma vez.

    Caminhos refutados por medição: a seção Férias não filtra a verba
    (#80-CU/#80-CV); a derivação por avos erra ±1.

    ⚠️ O período da verba GOVERNA a série (medido depois, #80-CY): o PJE-Calc a
    deriva do `periodo_inicio` com 1 ano de ATRASO. Este filtro segue sendo
    necessário para o excesso à DIREITA e para PAs não contíguos."""
    src = PLAYWRIGHT_V2
    assert "def _filtrar_ferias_por_periodo_aquisitivo" in src, (
        "REGRESSÃO #80-CX: filtro de férias por período aquisitivo removido")
    corpo = src[src.find("def _filtrar_ferias_por_periodo_aquisitivo"):
                src.find("def _abrir_ocorrencias_da_verba")]
    assert "enumerate(linhas)" in corpo and "elegiveis[k2]" in corpo, (
        "REGRESSÃO #80-CX/#80-DF: a linha voltou a não ser casada com o "
        "k-ésimo PA ELEGÍVEL (data de ocorrência dentro do período da verba)")
    assert "len(elegiveis) != len(linhas)" in corpo, (
        "REGRESSÃO #80-DF: guarda de contagem removida — zerar a linha errada "
        "é SUBCÁLCULO (0000228-38 perdeu R$ 13.300,00 assim)")
    assert "_fer_data_ocorrencia" in corpo, (
        "REGRESSÃO #80-DF: o filtro voltou a adivinhar o PA por fórmula em vez "
        "de usar a data da ocorrência")
    assert "zeraria a verba inteira" in corpo, (
        "REGRESSÃO #80-CX: guarda anti-zerar-tudo removida")
    assert "_fer_deferido" in corpo, (
        "REGRESSÃO #80-DC: o filtro voltou a decidir por `situacao` (FATO) em "
        "vez de `deferido` (DIREITO) — férias gozadas e NÃO PAGAS são condenação")
    assert "resist" in corpo, (
        "REGRESSÃO #80-CX: confirmação no bean removida (lição do #80-CK)")
    # roda ANTES do Liquidar, junto do filtro do 13º — e sem 2ª liquidação
    fase = src[src.find("def fase_liquidar_e_exportar"):]
    assert "_filtrar_ferias_por_periodo_aquisitivo(_v)" in fase
    # Única reliquidação permitida (21/12/2026): a da mensagem "devem estar
    # contidas no período", UMA vez, sem refazer o filtro de férias.
    fase = fase.split("\n    def ")[0]
    assert fase.count("return self.fase_liquidar_e_exportar()") == 1, (
        "REGRESSÃO #80-CX: voltou a re-liquidar — desnecessário, a sequência de "
        "PAs é derivável da prévia antes de liquidar")
    antes = fase.split("return self.fase_liquidar_e_exportar()")[0]
    assert "self._reparo_periodo_feito = True" in antes.split("_nomes_no_erro_de_periodo")[1]
    assert "for _v in ([] if _reparo_c else" in antes


def test_inv139_ferias_periodo_estreitado_ate_a_1a_ocorrencia_deferida():
    """#80-CY/#80-DC: o período da verba de FÉRIAS é estreitado até a 1ª DATA DE
    OCORRÊNCIA deferida, para o PJE-Calc não gerar os PAs não deferidos.

    **Mecanismo** (manual §7 + corpus, 09/09/2026): os PAs vêm da ABA Férias,
    gerada de admissão + desligamento. O período da verba FILTRA quais geram
    ocorrência, pela data da ocorrência::

        gozo padrão    = fim do concessivo − (prazo − 1) dias        151/151
        data da ocorr. = gozo (gozadas) | desligamento (indenizadas)  31/31
        gera ocorrência ⟺ data ∈ [periodo_inicio, periodo_fim]        31/31

    Critério: o menor `periodo_inicio` que ainda deixa de fora todos os não
    deferidos — `(maior data não deferida anterior à 1ª deferida) + 1 dia`.
    Erra-se para o lado CEDO de propósito: tarde demais PERDE um PA deferido
    (subcálculo irrecuperável); cedo demais inclui um a mais, que o #80-CX zera.

    Substitui o proxy `1º PA deferido + 1 ano`, que só funcionava porque o gozo
    padrão cai perto de um ano depois do início do PA — e que eliminava PAs
    ANTIGOS deferidos (0000763-64).

    ⚠️ Só ESTREITA; `periodo_fim` INTOCADO (mexeria nos avos do proporcional)."""
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_ferias_periodo_limitado_ao_deferido" in src, (
        "REGRESSÃO #80-CY: normalização do período das férias removida")
    corpo = src[src.find("def _norm_ferias_periodo_limitado_ao_deferido"):]
    corpo = corpo[:corpo.find("\ndef _norm_cap_periodo_fim_na_demissao")]
    assert "nunca alargar" in corpo, (
        "REGRESSÃO #80-CY: guarda anti-alargamento removida")
    assert "_fer_data_ocorrencia" in corpo and "_fer_deferido" in corpo, (
        "REGRESSÃO #80-DC: voltou a derivar o período por fórmula de PA em vez "
        "da data da ocorrência")

    from modules.json_normalizer import (
        _norm_ferias_periodo_limitado_ao_deferido as _norm,
        _fer_data_ocorrencia, _fer_deferido)
    from datetime import datetime

    # A cadeia do gozo padrão: PA 01/02/2024→31/01/2025, concessivo até
    # 31/01/2026, prazo 30 ⇒ gozo começa em 02/01/2026 (medido 151/151).
    gozada = {"periodo_aquisitivo_inicio": "01/02/2024",
              "periodo_aquisitivo_fim": "31/01/2025",
              "prazo_dias": 30, "situacao": "GOZADAS"}
    assert _fer_data_ocorrencia(gozada, datetime(2026, 5, 13)) == datetime(2026, 1, 2), (
        "REGRESSÃO #80-DC: gozo padrão ≠ fim do concessivo − (prazo − 1)")
    # gozo DECLARADO prevalece sobre o padrão
    com_gozo = dict(gozada, gozo_1={"data_inicio": "05/04/2025"})
    assert _fer_data_ocorrencia(com_gozo, datetime(2026, 5, 13)) == datetime(2025, 4, 5)
    # indenizadas ocorrem no desligamento
    indeniz = {"periodo_aquisitivo_inicio": "01/02/2025", "situacao": "INDENIZADAS"}
    assert _fer_data_ocorrencia(indeniz, datetime(2026, 5, 13)) == datetime(2026, 5, 13)

    # `situacao` é FATO, `deferido` é DIREITO — e o segundo manda
    assert _fer_deferido({"situacao": "GOZADAS"}) is False
    assert _fer_deferido({"situacao": "GOZADAS", "deferido": True}) is True, (
        "REGRESSÃO #80-DC: férias gozadas e NÃO PAGAS seguem sendo condenação")
    assert _fer_deferido({"situacao": "INDENIZADAS"}) is True

    # 0000977-55: gozado ocorre em 02/01/2026, deferido em 13/05/2026 ⇒ 03/01/2026
    data = {
        "parametros_calculo": {"data_admissao": "01/02/2024",
                               "data_demissao": "13/05/2026"},
        "ferias": {"periodos": [gozada,
                                {"periodo_aquisitivo_inicio": "01/02/2025",
                                 "periodo_aquisitivo_fim": "31/01/2026",
                                 "situacao": "INDENIZADAS"}]},
        "verbas_principais": [{"nome_pjecalc": "FERIAS + 1/3", "parametros": {
            "caracteristica": "FERIAS",
            "ocorrencia_pagamento": "PERIODO_AQUISITIVO",
            "periodo_inicio": "01/02/2025", "periodo_fim": "13/05/2026"}}],
    }
    _norm(data)
    p = data["verbas_principais"][0]["parametros"]
    assert p["periodo_inicio"] == "03/01/2026", (
        f"#80-CY não estreitou até depois do gozo não deferido: {p['periodo_inicio']}")
    assert p["periodo_fim"] == "13/05/2026", "#80-CY mexeu no periodo_fim"
    _norm(data)  # idempotente, nunca alarga
    assert data["verbas_principais"][0]["parametros"]["periodo_inicio"] == "03/01/2026"

    # PA gozado mas DEFERIDO (gozadas não pagas) → não pode ser excluído
    devido = {
        "parametros_calculo": {"data_admissao": "01/02/2024",
                               "data_demissao": "13/05/2026"},
        "ferias": {"periodos": [dict(gozada, deferido=True),
                                {"periodo_aquisitivo_inicio": "01/02/2025",
                                 "situacao": "INDENIZADAS"}]},
        "verbas_principais": [{"nome_pjecalc": "FERIAS + 1/3", "parametros": {
            "caracteristica": "FERIAS",
            "ocorrencia_pagamento": "PERIODO_AQUISITIVO",
            "periodo_inicio": "01/02/2025", "periodo_fim": "13/05/2026"}}],
    }
    _norm(devido)
    # pode estreitar, mas NUNCA além da ocorrência do gozado deferido (02/01/2026)
    _pi = datetime.strptime(
        devido["verbas_principais"][0]["parametros"]["periodo_inicio"], "%d/%m/%Y")
    assert _pi <= datetime(2026, 1, 2), (
        f"REGRESSÃO #80-DC: PA gozado e DEFERIDO excluído pelo estreitamento ({_pi:%d/%m/%Y})")

    # nada deferido → não mexe
    nada = {
        "parametros_calculo": {"data_admissao": "01/02/2024",
                               "data_demissao": "13/05/2026"},
        "ferias": {"periodos": [gozada]},
        "verbas_principais": [{"nome_pjecalc": "FERIAS + 1/3", "parametros": {
            "caracteristica": "FERIAS",
            "ocorrencia_pagamento": "PERIODO_AQUISITIVO",
            "periodo_inicio": "01/02/2025", "periodo_fim": "13/05/2026"}}],
    }
    _norm(nada)
    assert nada["verbas_principais"][0]["parametros"]["periodo_inicio"] == "01/02/2025"


def test_inv142_ferias_aba_espelha_o_contrato():
    """#80-DC: a aba Férias espelha o CONTRATO INTEIRO, não só o deferido.

    O PJE-Calc gera a tabela de PAs a partir de admissão + desligamento (manual
    §7). A prévia declarava só o que a IA julgou condenado — e a subdeclaração
    ficava INVISÍVEL na revisão.

    **0000763-64 (09/09/2026):** a prévia declarou 2 dos 5 períodos; o PJC
    definitivo do calculista valorou os 5 (R$ 12.446,12 × R$ 4.915,89 nossos).
    Enquanto o erro do sistema era de excesso, a omissão ficava encoberta; com o
    #80-CY ela virou SUBCÁLCULO — pior, porque não salta aos olhos.

    Os períodos acrescentados nascem `deferido=False`: o valor não muda, mas
    aparecem na prévia para o revisor marcar."""
    from modules.json_normalizer import (
        _norm_ferias_completar_periodos_do_contrato as _compl)

    # 0000763-64: admissão 13/09/2021, desligamento 11/05/2026, prévia com 2 PAs
    d = {
        "parametros_calculo": {"data_admissao": "13/09/2021",
                               "data_demissao": "11/05/2026"},
        "ferias": {"periodos": [
            {"periodo_aquisitivo_inicio": "13/09/2024",
             "periodo_aquisitivo_fim": "12/09/2025", "situacao": "INDENIZADAS"},
            {"periodo_aquisitivo_inicio": "13/09/2025",
             "periodo_aquisitivo_fim": "11/05/2026", "situacao": "INDENIZADAS"},
        ]},
    }
    _compl(d)
    pas = d["ferias"]["periodos"]
    inicios = [p["periodo_aquisitivo_inicio"] for p in pas]
    assert inicios == ["13/09/2021", "13/09/2022", "13/09/2023",
                       "13/09/2024", "13/09/2025"], (
        f"REGRESSÃO #80-DC: aba não espelha o contrato — {inicios}")
    por_ini = {p["periodo_aquisitivo_inicio"]: p for p in pas}
    # acrescentados: situação sugerida pelo manual + FORA da condenação
    for i in ("13/09/2021", "13/09/2022", "13/09/2023"):
        assert por_ini[i]["situacao"] == "GOZADAS", (
            f"#80-DC: {i} deveria vir GOZADAS (concessivo ≤ desligamento)")
        assert por_ini[i]["deferido"] is False, (
            "REGRESSÃO #80-DC: período acrescentado entrou no cálculo sem "
            "revisão humana")
    # declarados pela IA seguem deferidos
    for i in ("13/09/2024", "13/09/2025"):
        assert por_ini[i]["deferido"] is True

    # o último PA é PROPORCIONAL (termina no desligamento) e é indenizado
    assert por_ini["13/09/2025"]["periodo_aquisitivo_fim"] == "11/05/2026"

    # idempotente: rodar de novo não duplica
    _compl(d)
    assert len(d["ferias"]["periodos"]) == 5, "REGRESSÃO #80-DC: duplicou PAs"

    # PA declarado como GOZADO continua fora da condenação por padrão…
    d2 = {
        "parametros_calculo": {"data_admissao": "01/02/2024",
                               "data_demissao": "13/05/2026"},
        "ferias": {"periodos": [
            {"periodo_aquisitivo_inicio": "01/02/2024",
             "periodo_aquisitivo_fim": "31/01/2025", "situacao": "GOZADAS"}]},
    }
    _compl(d2)
    por2 = {p["periodo_aquisitivo_inicio"]: p for p in d2["ferias"]["periodos"]}
    assert por2["01/02/2024"]["deferido"] is False
    # …e o proporcional final do contrato é criado
    assert "01/02/2026" in por2 and por2["01/02/2026"]["deferido"] is False

def test_inv140_releitura_nao_confirma_save_recusado():
    """#80-CZ: o #80-CO só vale para o save SILENCIOSO — mensagem EXPLÍCITA de
    recusa do servidor VETA a confirmação por releitura.

    Medido no 0000228-38 (09/09/2026): o #80-N capturou "Campo obrigatório:
    Histórico Salarial" e o #80-CO ainda assim declarou "✓ CONFIRMADO por
    releitura" — o período batia por já estar gravado de execução anterior,
    enquanto a base histórico ficara por preencher. Como o #80-CO retorna True,
    `ParametrosVerbaAbortadosError` não é levantada e o retry ×3 do #80-BY NÃO
    engata: uma falha recuperável virou terminal, com a liquidação travada em
    "Falta selecionar pelo menos um Histórico Salarial para apurar o Valor
    Devido da Verba SALDO DE SALÁRIO".

    As mensagens são zeradas por verba — erro de OUTRA verba não pode vetar
    esta."""
    src = PLAYWRIGHT_V2
    corpo = src[src.find("def _save_persistiu_por_releitura"):
                src.find("def _reler_periodo_da_verba")]
    assert "_msgs_save_falho" in corpo, (
        "REGRESSÃO #80-CZ: o #80-CO voltou a ignorar as mensagens JSF do save")
    assert "campo obrigat" in corpo, (
        "REGRESSÃO #80-CZ: sinais de recusa do servidor removidos do veto")
    # o veto precisa vir ANTES da releitura (senão navega à toa e confirma)
    assert corpo.find("_msgs_save_falho") < corpo.find("_reler_periodo_da_verba"), (
        "REGRESSÃO #80-CZ: veto deixou de preceder a releitura")
    assert "self._msgs_save_falho = list(_msgs or [])" in src, (
        "REGRESSÃO #80-CZ: as mensagens do #80-N deixaram de ser guardadas")
    assert "self._msgs_save_falho = []" in src, (
        "REGRESSÃO #80-CZ: mensagens não são mais zeradas por verba — erro de "
        "uma verba vetaria a confirmação de outra")


def test_inv141_ferias_linha_casada_por_periodo_aquisitivo():
    """#80-DB: na seção Férias, a linha é a que TEM aquele período aquisitivo —
    não a de mesmo índice na lista da prévia.

    As linhas da tabela vêm do CONTRATO, em ordem cronológica, e a prévia
    declara só os PAs relevantes. Quando há mais linhas que períodos, o
    casamento por índice marca as PRIMEIRAS linhas (tipicamente os PAs
    GOZADOS) como INDENIZADAS e deixa as deferidas no default — inversão
    completa. O PJE-Calc recusa a liquidação: "Os períodos de gozo de férias
    gravados nas ocorrências das verbas não podem divergir dos registros de
    férias gozadas constantes da página Férias" (0000763-64, 09/09/2026: 3
    linhas × 2 períodos declarados).

    Só passou a doer quando o save das Férias começou a funcionar (#80-CU/CV):
    antes a fase era um no-op e o erro de mapeamento não chegava ao bean.

    Fallback para o índice quando nem todos os períodos casam — mas com log."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 20000]
    assert "_mapa_linha" in corpo, (
        "REGRESSÃO #80-DB: mapeamento PA→linha removido da fase Férias")
    assert "_mapa_linha.get(i, i)" in corpo, (
        "REGRESSÃO #80-DB: a linha voltou a ser o índice da prévia")
    assert "45" in corpo[corpo.find("_mapa_linha"):corpo.find("_mapa_linha") + 3000], (
        "REGRESSÃO #80-DB: tolerância de casamento do PA removida")
    assert "caindo no índice" in corpo, (
        "REGRESSÃO #80-DB: fallback por índice deixou de ser anunciado")


def test_inv143_ferias_conta_todas_as_linhas_da_tabela():
    """#80-DD: a contagem de linhas da aba Férias usa a lista COMPLETA de
    `:situacao` — nunca a `editaveis`, que é truncada.

    `editaveis` volta no máximo 40 ids e cada linha da tabela tem ~14 campos
    (prazo, situacao, dobra, abono, dias_abono, 3× gozo com início/fim/dobra).
    Contar linhas por ela parava em **3**: num contrato de 5 períodos
    aquisitivos, dois nunca eram vistos — e cada um virava
    "🛑 #80-CU período aquisitivo … SEM linha na tabela do PJE-Calc", com as
    férias apurando fora do deferido.

    Medido no 0000763-64 (09/09/2026): contrato 13/09/2021→11/05/2026 = 5 PAs,
    e o log dizia "3 linha(s) (extraído de editaveis)"."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 32000]
    assert "situacoes" in corpo, (
        "REGRESSÃO #80-DD: lista completa de `:situacao` removida do diagnóstico")
    assert 'diag.get("situacoes")' in corpo, (
        "REGRESSÃO #80-DD: a contagem de linhas voltou a depender de `editaveis`")
    # a lista completa tem de vir ANTES do fallback truncado
    i_full = corpo.find('diag.get("situacoes")')
    i_trunc = corpo.find('e.endswith(":situacao")')
    assert i_full < i_trunc, (
        "REGRESSÃO #80-DD: `editaveis` (truncada) voltou a ter precedência")


def test_inv144_aba_ferias_nao_lista_o_pa_proporcional():
    """#80-DE: a aba Férias só lista períodos aquisitivos COMPLETOS — o
    PROPORCIONAL final NÃO tem linha, e isso não é pendência.

    Medido em 60/60 processos do corpus (09/09/2026): o número de linhas da aba
    é exatamente o número de PAs cujo ano se completou até o desligamento. O
    proporcional é apurado na OCORRÊNCIA da verba (+ campo "Prazo das Férias
    Proporcionais"), não na aba. A tela do usuário no 0000228-38 confirma:
    contrato 05/05/2021→19/01/2026, 4 linhas (2021/22 … 2024/25), sem 2025/26.

    Duas consequências, ambas cobertas aqui:

    1. O período proporcional sem linha vira `ℹ`, nunca `🛑 #80-CU` — senão
       toda rescisão fora do aniversário de admissão acusaria uma pendência
       falsa ("as férias vão apurar fora do deferido").
    2. O mapeamento por PA (#80-DB) precisa aceitar casamento PARCIAL. Como o
       proporcional NUNCA casa, exigir 100% fazia cair no índice SEMPRE,
       anulando o #80-DB justo depois de o #80-DC completar a aba."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 32000]
    assert "#80-DE" in corpo, (
        "REGRESSÃO #80-DE: tratamento do PA proporcional removido")
    assert "_proporcional" in corpo and "data_demissao" in corpo, (
        "REGRESSÃO #80-DE: detecção do período proporcional removida")
    assert "Medir pelo SPAN declarado não serve" in corpo, (
        "REGRESSÃO #80-DE: voltou a medir o proporcional pelo span declarado — "
        "a IA emite o ano cheio (0000228-38: 05/05/2025→04/05/2026 com "
        "dispensa em 19/01/2026)")
    # o ℹ do proporcional tem de vir ANTES do 🛑 do #80-CU
    i_prop = corpo.find("é PROPORCIONAL — sem linha")
    i_cu = corpo.find("🛑 #80-CU período aquisitivo")
    assert 0 < i_prop < i_cu, (
        "REGRESSÃO #80-DE: proporcional voltou a ser acusado como pendência")
    # mapeamento parcial preservado
    assert "if not _mapa_linha:" in corpo, (
        "REGRESSÃO #80-DE: mapeamento parcial por PA voltou a ser descartado")
    assert "_mapa_linha = {}" not in corpo.split("#80-DE")[1][:1500], (
        "REGRESSÃO #80-DE: o mapa por PA volta a ser zerado quando algum "
        "período não casa — e o proporcional nunca casa")


def test_inv145_situacao_nao_gozada_limpa_o_gozo():
    """#80-DG: período marcado como NÃO gozado tem de ter o gozo LIMPO.

    O PJE-Calc pré-preenche o período de gozo de toda linha que ele sugere como
    GOZADAS (= fim do concessivo − (prazo − 1), medido 151/151). Quando a
    sentença diz que aquele período é INDENIZADO, o bot troca a `situacao` — e
    o gozo auto-gerado ficava lá. A liquidação BLOQUEIA:

        "Os períodos de gozo de férias gravados nas ocorrências das verbas não
         podem divergir dos registros de férias gozadas constantes da página
         Férias."

    Medido no 0000382-56 (10/09/2026), lendo o H2 direto::

        2019/2020 | G | 2021-07-20   ok
        2021/2022 | I | 2023-07-20   ⚠ indenizada COM gozo
        2020/2021, 2022/2023, 2023/2024 | I | null

    A prévia não declara gozo nenhum — o 2023-07-20 é resíduo do
    auto-preenchimento. **Uma linha basta** para travar o cálculo inteiro.

    ⚠️ O id REAL do campo é `dataInicialDoPeriodoDeGozo{j}`. O
    `gozoInicio{j}InputDate` usado antes não casava com nada: o gozo declarado
    na prévia era descartado em silêncio."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 32000]
    assert "#80-DG" in corpo, (
        "REGRESSÃO #80-DG: limpeza do gozo em período não-gozado removida")
    assert "dataInicialDoPeriodoDeGozo" in corpo, (
        "REGRESSÃO #80-DG: voltou o id inexistente `gozoInicio{j}InputDate` — "
        "o gozo da prévia é descartado em silêncio")
    assert "gozoInicio" not in corpo, (
        "REGRESSÃO #80-DG: id antigo (que não casa com nada) reintroduzido")
    # a limpeza tem de vir ANTES da escrita dos gozos declarados
    i_limpa = corpo.find("#80-DG")
    i_escreve = corpo.find("# Gozos (até 3)")
    assert 0 < i_limpa < i_escreve, (
        "REGRESSÃO #80-DG: a limpeza deixou de preceder a escrita — apagaria o "
        "gozo que a prévia acabou de declarar")
    assert "PARCIAL_GOZADAS" in corpo, (
        "REGRESSÃO #80-DG: gozo parcial voltou a ser limpo como se não fosse gozo")


def test_inv146_faltas_e_ferias_antes_do_historico():
    """#80-DH: FALTAS e FÉRIAS rodam ANTES de Histórico/Verbas, como manda o
    manual (§"Sequência de Preenchimento Recomendada": Dados → Faltas → Férias
    → Histórico → Verbas → Cartão → …).

    Estavam como fases 6 e 7, DEPOIS das Verbas — e o comentário do código
    afirmava seguir o manual, o que não era verdade.

    Por que a ordem importa:
    - as ocorrências da verba de FÉRIAS são geradas na fase de Verbas a partir
      do que a ABA diz naquele momento; ajustá-la depois deixa as ocorrências
      com o gozo antigo e a liquidação bloqueia com "Os períodos de gozo de
      férias gravados nas ocorrências das verbas não podem divergir dos
      registros de férias gozadas constantes da página Férias" (0000763-64 e
      0000382-56);
    - as FALTAS injustificadas mudam o PRAZO de cada período aquisitivo
      (manual §7), logo precedem a conferência da aba;
    - a aba é derivada de admissão/desligamento (fase 1) e não depende de verba
      alguma."""
    src = PLAYWRIGHT_V2
    i_faltas = src.find('_run_fase("Fase 2a (Faltas)"')
    i_ferias = src.find('_run_fase("Fase 2b (Férias)"')
    i_hist = src.find('_run_fase("Fase 3 (Histórico)"')
    i_verbas = src.find('_run_fase("Fase 5 (Verbas)"')
    assert i_faltas > 0 and i_ferias > 0, (
        "REGRESSÃO #80-DH: Faltas/Férias saíram da posição do manual")
    assert i_faltas < i_ferias < i_hist < i_verbas, (
        "REGRESSÃO #80-DH: a ordem do manual (Faltas → Férias → Histórico → "
        "Verbas) foi quebrada")
    assert '_run_fase("Fase 7 (Férias)"' not in src, (
        "REGRESSÃO #80-DH: Férias voltou a rodar depois das Verbas")


def test_inv147_pagina_de_ferias_confirmada_antes_de_preencher():
    """#80-DI: a fase Férias CONFIRMA que a página carregou antes de preencher.

    `_navegar_menu_via_click` devolve True pelo CLIQUE, não pelo destino.
    Quando o bean Seam não inicia, a fase seguia adiante e reportava
    "0 linha(s) auto-geradas" + "Sem linhas de férias para salvar (página
    vazia)" — e os períodos aquisitivos deferidos NUNCA chegavam ao PJE-Calc.
    Medido no 0000763-64 (09–10/09/2026) em duas execuções seguidas: a aba
    ficou com as situações que o PJE-Calc sugeriu.

    Âncoras: botão Regerar, campo Prazo das Férias Proporcionais, ou qualquer
    `:situacao` de linha — mais a URL. Nenhuma presente = página morta →
    F+R + retry ×3 → pendência explícita (nunca silencioso)."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 32000]
    assert "#80-DI" in corpo, (
        "REGRESSÃO #80-DI: confirmação da página de Férias removida")
    assert "prazoFeriasProporcionais" in corpo and "regerarFeriasColetivas" in corpo, (
        "REGRESSÃO #80-DI: âncoras da página de Férias removidas")
    assert "_fechar_e_reabrir_calculo" in corpo, (
        "REGRESSÃO #80-DI: recovery (F+R) da página de Férias removido")
    assert "_pendencias_ferias" in corpo, (
        "REGRESSÃO #80-DI: falha da página voltou a ser silenciosa")
    # a confirmação precisa vir ANTES de qualquer preenchimento
    i_conf = corpo.find("#80-DI")
    i_preenche = corpo.find("Campos globais (no topo da página)")
    assert 0 < i_conf < i_preenche, (
        "REGRESSÃO #80-DI: a confirmação deixou de preceder o preenchimento")


def test_inv148_evolucao_espera_a_listagem_renderizar():
    """#80-DJ: a evolução salarial só é lida DEPOIS que a `listagemMC` renderiza.

    A tabela de ocorrências mensais só existe após o round-trip A4J do
    `cmdGerarOcorrencias`. Lendo na hora, a lista vinha VAZIA e a evolução era
    descartada com um aviso — o histórico ficava com o valor ÚNICO em todas as
    competências, e toda verba que usa o histórico passava a calcular pelo
    último salário.

    Medido no 0000763-64 (10/09/2026): as férias de 2021/2022/2023 saíram com
    base R$ 2.112,09 (último salário) em vez de 1.800,43 / 1.883,61 / 1.977,79
    (a vigente em cada período) — R$ 897 a mais que o PJC do calculista, com os
    períodos aquisitivos já corretos.

    O log denunciava a contradição em duas linhas seguidas::

        ✓ Ocorrências geradas para 'SALARIO BASE'
        ⚠ #80-L sem ocorrências geradas p/ 'SALARIO BASE' — evolução não aplicada
    """
    src = PLAYWRIGHT_V2
    i = src.find("def _aplicar_evolucao_ocorrencias_historico")
    assert i > 0, "REGRESSÃO #80-L: aplicação da evolução removida"
    corpo = src[i:i + 9000]
    assert "#80-DJ" in corpo, (
        "REGRESSÃO #80-DJ: espera pela listagemMC removida")
    assert "wait_for_selector" in corpo, (
        "REGRESSÃO #80-DJ: leitura da listagem voltou a ser imediata")
    i_wait = corpo.find("#80-DJ")
    i_read = corpo.find("Ler o mês (coluna `data`)")
    assert 0 < i_wait < i_read, (
        "REGRESSÃO #80-DJ: a espera deixou de preceder a leitura")
    assert "sem ocorrências geradas" in corpo, (
        "REGRESSÃO #80-L: aviso de evolução não aplicada removido — a falha "
        "voltaria a ser silenciosa")


def _previa_sumula_340_mista(nome="HORAS EXTRAS 50%", alvo="HORAS EXTRAS 50%",
                             qtd_tipo="IMPORTADA_DO_CARTAO", mult=1.5,
                             estrategia="expresso_direto",
                             comentarios="HE 50% — Súmula 340 do TST determinada na sentença",
                             bases_compostas=None, hist_var_parcela="VARIAVEL"):
    pc = {"estado_uf": "CE", "municipio": "X", "data_admissao": "10/07/2025",
          "data_demissao": "17/04/2026", "data_ajuizamento": "01/05/2026",
          "data_inicio_calculo": "10/07/2025", "data_termino_calculo": "17/04/2026"}
    if bases_compostas is None:
        bases_compostas = [{"verba": "COMISSOES", "integralizar": "NAO"}]
    return {"parametros_calculo": pc,
            "historico_salarial": [
                {"nome": "SALARIO BASE", "parcela": "FIXA"},
                {"nome": "COMISSOES", "parcela": hist_var_parcela}],
            "verbas_principais": [
                {"id": "v07", "nome_sentenca": nome.title(), "nome_pjecalc": nome,
                 "estrategia_preenchimento": estrategia, "expresso_alvo": alvo,
                 "parametros": {"parcela": "FIXA", "valor": "CALCULADO",
                                "periodo_inicio": "10/07/2025", "periodo_fim": "17/04/2026",
                                "caracteristica": "COMUM", "ocorrencia_pagamento": "MENSAL",
                                "comentarios": comentarios,
                                "formula_calculado": {
                                    "base_calculo": {"tipo": "HISTORICO_SALARIAL",
                                                     "historico_nome": "SALARIO BASE",
                                                     "proporcionaliza": "NAO",
                                                     "bases_compostas": bases_compostas},
                                    "divisor": {"tipo": "OUTRO_VALOR", "valor": 220},
                                    "multiplicador": mult,
                                    "quantidade": {"tipo": qtd_tipo, "valor": 8}}},
                 "reflexos": [
                     {"id": "r1", "nome": f"Aviso Previo sobre {nome.title()}",
                      "estrategia_reflexa": "checkbox_painel",
                      "expresso_reflex_alvo": f"AVISO PRÉVIO SOBRE {nome}"},
                     {"id": "r2", "nome": f"13o sobre {nome.title()}",
                      "estrategia_reflexa": "checkbox_painel",
                      "expresso_reflex_alvo": f"13º SALÁRIO SOBRE {nome}"}]}]}


def test_inv149_sumula_340_base_mista_divide_em_duas_verbas():
    """#80-DK (0001156-86, 15/09/2026): verba de DURAÇÃO DO TRABALHO com base
    MISTA (histórico FIXO em `historico_nome` + parcela VARIÁVEL em
    `bases_compostas`) é DIVIDIDA em duas na prévia — nunca uma verba só com
    hora cheia sobre as comissões, nunca multiplicador médio.

    Receita do PJC definitivo do calculista (CALCULO_278573):
      fixa     → base SALARIO BASE, divisor 220, mult 1.5, qtd cartão, reflexos
      variável → parcela VARIAVEL, base COMISSOES, divisor IMPORTADA_DO_CARTAO
                 "Hs Trabalhadas", mult 0.5, mesma qtd, reflexos espelhados,
                 nome "<verba> - REMUNERAÇÃO VARIÁVEL"."""
    from modules.json_normalizer import normalize_v2_json

    out = normalize_v2_json(_previa_sumula_340_mista())
    vs = out["verbas_principais"]
    assert [v["nome_pjecalc"] for v in vs] == [
        "HORAS EXTRAS 50%", "HORAS EXTRAS 50% - REMUNERAÇÃO VARIÁVEL"]
    fixa, var = vs
    ff, fv = (v["parametros"]["formula_calculado"] for v in vs)

    # FIXA: perde a base variável; hora cheia e divisor intocados (#80-CH não coage)
    assert ff["base_calculo"]["historico_nome"] == "SALARIO BASE"
    assert ff["base_calculo"]["bases_compostas"] == []
    assert ff["multiplicador"] == 1.5
    assert ff["divisor"] == {"tipo": "OUTRO_VALOR", "valor": 220}
    assert fixa["parametros"]["parcela"] == "FIXA"
    assert fixa["estrategia_preenchimento"] == "expresso_direto"

    # VARIÁVEL: receita do calculista
    assert var["id"] != fixa["id"]
    assert var["parametros"]["parcela"] == "VARIAVEL"
    assert fv["base_calculo"]["historico_nome"] == "COMISSOES"
    assert fv["base_calculo"]["bases_compostas"] == []
    assert fv["multiplicador"] == 0.5, "só o adicional (mult − 1)"
    assert fv["divisor"]["tipo"] == "IMPORTADA_DO_CARTAO"
    assert fv["divisor"]["tipo_cartao_ponto"] == "Hs Trabalhadas"
    assert fv["quantidade"] == ff["quantidade"]
    for k in ("periodo_inicio", "periodo_fim", "caracteristica", "ocorrencia_pagamento"):
        assert var["parametros"][k] == fixa["parametros"][k]
    # 2ª verba do MESMO alvo Expresso → expresso_adaptado (#80-BY-12 cria e renomeia)
    assert var["estrategia_preenchimento"] == "expresso_adaptado"
    assert var["expresso_alvo"] == "HORAS EXTRAS 50%"
    # reflexos espelhados com o rótulo real do painel
    assert [r["expresso_reflex_alvo"] for r in var["reflexos"]] == [
        "AVISO PRÉVIO SOBRE HORAS EXTRAS 50% - REMUNERAÇÃO VARIÁVEL",
        "13º SALÁRIO SOBRE HORAS EXTRAS 50% - REMUNERAÇÃO VARIÁVEL"]
    assert {r["id"] for r in var["reflexos"]}.isdisjoint({r["id"] for r in fixa["reflexos"]})
    # #80-AF NÃO desfaz o divisor da parcela variável
    assert fv["divisor"]["tipo"] == "IMPORTADA_DO_CARTAO"

    # idempotência: re-normalizar a prévia já dividida NÃO cria 3ª verba
    out2 = normalize_v2_json(out)
    assert len(out2["verbas_principais"]) == 2

    # sem cartão (quantidade INFORMADA): divisor da variável = divisor da fixa
    out = normalize_v2_json(_previa_sumula_340_mista(qtd_tipo="INFORMADA"))
    fv = out["verbas_principais"][1]["parametros"]["formula_calculado"]
    assert fv["divisor"] == {"tipo": "OUTRO_VALOR", "valor": 220}
    assert fv["multiplicador"] == 0.5

    # intervalo interjornadas e adicional noturno seguem a mesma receita;
    # adicional (mult ≤ 1) NÃO é reduzido — já é só adicional
    out = normalize_v2_json(_previa_sumula_340_mista(nome="INTERVALO INTERJORNADAS",
                                                     alvo="INTERVALO INTERJORNADAS"))
    assert out["verbas_principais"][1]["nome_pjecalc"] == "INTERVALO INTERJORNADAS - REMUNERAÇÃO VARIÁVEL"
    out = normalize_v2_json(_previa_sumula_340_mista(nome="ADICIONAL NOTURNO",
                                                     alvo="ADICIONAL NOTURNO", mult=0.2))
    assert out["verbas_principais"][1]["parametros"]["formula_calculado"]["multiplicador"] == 0.2

    # nome respeita o maxlength=50 do PJE-Calc (#80-O) — trunca a base, não o sufixo
    out = normalize_v2_json(_previa_sumula_340_mista(
        nome="HORAS EXTRAS 50% ALEM DA 8A DIARIA E 44A SEMANAL", alvo="HORAS EXTRAS 50%"))
    n = out["verbas_principais"][1]["nome_pjecalc"]
    assert len(n) <= 50 and n.endswith(" - REMUNERAÇÃO VARIÁVEL")

    # verba MANUAL permanece manual (sem expresso_alvo)
    out = normalize_v2_json(_previa_sumula_340_mista(estrategia="manual", alvo=None))
    assert out["verbas_principais"][1]["estrategia_preenchimento"] == "manual"
    assert out["verbas_principais"][1]["expresso_alvo"] is None

    # a IA marca `parametros.parcela=VARIAVEL` na verba ÚNICA mista (55 prévias
    # do corpus) — isso NÃO é "já dividida": divide e a fixa volta a FIXA
    d = _previa_sumula_340_mista(); d["verbas_principais"][0]["parametros"]["parcela"] = "VARIAVEL"
    out = normalize_v2_json(d)
    assert [v["parametros"]["parcela"] for v in out["verbas_principais"]] == ["FIXA", "VARIAVEL"]
    # já dividida pela IA no padrão "PARTE FIXA / PARTE VARIÁVEL": não divide de novo
    d = _previa_sumula_340_mista(nome="HORAS EXTRAS 50% - PARTE FIXA", bases_compostas=[], comentarios="comissoes")
    d["verbas_principais"].append({"id": "v09", "nome_sentenca": "HE var",
        "nome_pjecalc": "HORAS EXTRAS 50% - PARTE VARIÁVEL (SÚMULA 340 TST)",
        "estrategia_preenchimento": "expresso_adaptado", "expresso_alvo": "HORAS EXTRAS 50%",
        "parametros": {"parcela": "VARIAVEL", "valor": "CALCULADO",
                       "formula_calculado": {"base_calculo": {"tipo": "HISTORICO_SALARIAL", "historico_nome": "COMISSOES"},
                                             "divisor": {"tipo": "OUTRO_VALOR", "valor": 220}, "multiplicador": 0.5,
                                             "quantidade": {"tipo": "INFORMADA", "valor": 8}}}})
    assert len(normalize_v2_json(d)["verbas_principais"]) == 2

    # sinal secundário: sem bases_compostas, mas comentário cita comissões e
    # há exatamente UM histórico VARIAVEL → divide também (com a súmula expressa)
    out = normalize_v2_json(_previa_sumula_340_mista(
        bases_compostas=[], comentarios="HE sobre salario fixo + comissoes (Súmula 340 TST)"))
    assert len(out["verbas_principais"]) == 2

    # NÃO divide: base composta só de parcelas FIXAS
    out = normalize_v2_json(_previa_sumula_340_mista(hist_var_parcela="FIXA",
                                                     comentarios="HE (Súmula 340 TST)"))
    assert len(out["verbas_principais"]) == 1
    # NÃO divide: verba que não é de duração do trabalho
    out = normalize_v2_json(_previa_sumula_340_mista(nome="ADICIONAL DE INSALUBRIDADE",
                                                     alvo="ADICIONAL DE INSALUBRIDADE"))
    assert len(out["verbas_principais"]) == 1


def test_inv150_sumula_340_duas_verbas_no_prompt():
    """#80-DK: a receita das DUAS verbas (fixa × variável) tem de estar no
    prompt — camada primária; o normalizer é salvaguarda.

    #80-DR (16/09/2026): o gatilho é a determinação EXPRESSA da Súmula 340 na
    sentença — o antigo "mesmo que a sentença não cite" foi REVOGADO pelo
    usuário (0001065-93: duas bases ≠ remuneração variável)."""
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    assert "§4.4.sumula340.mista" in P, "REGRESSÃO #80-DK: seção da remuneração mista sumiu"
    for frag in (
        "uma por parcela",
        "- REMUNERAÇÃO VARIÁVEL",
        "Hs Trabalhadas",
        "SOMENTE quando a sentença\ndeterminar EXPRESSAMENTE a aplicação da Súmula 340",
        "Ter DUAS BASES não é remuneração variável",
        "INTERVALO INTERJORNADAS", "INTERVALO INTRAJORNADA", "ADICIONAL NOTURNO",
        "`parametros.parcela`", "`VARIAVEL`",
        "NUNCA** multiplicador médio",
    ):
        assert frag in P, f"REGRESSÃO #80-DK/#80-DR: '{frag}' sumiu do prompt"
    assert "mesmo que a sentença não cite a Súmula 340" not in P, (
        "REGRESSÃO #80-DR: o prompt voltou a mandar dividir sem a súmula expressa")
    # a proibição de divisor importado do cartão abre exceção para a parcela variável
    assert "Única exceção: a verba **`- REMUNERAÇÃO VARIÁVEL`**" in P


def test_inv151_bot_vincula_coluna_do_divisor_e_casa_nome_exato():
    """#80-DK: (1) o divisor IMPORTADA_DO_CARTAO é um MINI-CRUD (select +
    Incluir + listagem) — só selecionar a option não vincula nada; o bot tem
    de clicar `incluirCartaoDePontoDivisor` com verificação e denunciar a
    lacuna no log (🛑), nunca em silêncio. (2) Com "HORAS EXTRAS 50%" e
    "HORAS EXTRAS 50% - REMUNERAÇÃO VARIÁVEL" na listagem, o Exibir e o
    checkbox do reflexo casam por célula EXATA antes do includes()."""
    src = PLAYWRIGHT_V2
    i = src.index("def _vincular_cartao_ponto_divisor(")
    corpo = src[i:i + 6000]
    assert "incluirCartaoDePontoDivisor" in corpo
    assert "listagemCartaoDePontoDivisor" in corpo
    assert "🛑 #80-DK" in corpo, "falha do vínculo do divisor tem de ser denunciada"
    assert '"Hs Trabalhadas"' in corpo
    # o preenchimento do form usa o helper (não o select solto de antes)
    assert "self._vincular_cartao_ponto_divisor(" in src
    assert 'self._selecionar_se_diferente("tipoImportadadoDoCartaoDePontoDivisor"' not in src
    # heurística de coluna: interjornadas não cai em Intrajornada
    assert 'preferir = "Interjornada"' in src
    # match exato antes do includes (Exibir e checkbox do reflexo)
    assert src.count("#80-DK") >= 4
    assert "tight(td.textContent) === cT" in src
    assert "cands.includes(norm(td.textContent))" in src

# ─── #80-DM — Bases compostas: históricos ADICIONAIS na base da verba ────────


def test_inv152_bases_compostas_historicos_adicionais_incluidos():
    """#80-DM (0001156-86, 15/09/2026): a prévia declara
    `formula_calculado.base_calculo.bases_compostas` ([{verba, integralizar}])
    em 13º/FÉRIAS/HE/INTERVALO e o bot IGNORAVA o campo (`grep bases_compostas`
    no bot não retornava nada). O PJC saía com 1 `HistoricoSalarialDaVerba`
    (SALARIO BASE) onde o PJC definitivo do calculista tinha SALARIO BASE +
    COMISSOES — violação da fidelidade prévia↔automação.

    DOM (`verba-calculo.xhtml`): históricos adicionais entram repetindo
    `baseHistoricos` → `proporcionalizaHistorico` → `incluirBaseHistorico`, e
    cada um vira linha da tabela `listagemHistoricosDaVerba` (ground truth do
    bean, a mesma do #80-M). `integralizar` só existe p/ OUTRA VERBA
    (`integralizarBase`/`incluirItemProp`) — item que não é histórico é
    logado como NÃO suportado, nunca silencioso.
    """
    src = PLAYWRIGHT_V2
    i = src.find("def _incluir_bases_compostas_historico")
    assert i > 0, "REGRESSÃO #80-DM: helper de bases compostas removido"
    corpo = src[i:i + 9000]
    # ground truth do bean: tabela listagemHistoricosDaVerba
    assert "_tabela_historicos_verba_tem" in corpo
    assert "listagemHistoricosDaVerba" in src[src.find("_JS_TABELA_HIST_VERBA_TEM"):i]
    # click NATIVO (não JS btn.click) + retry + confirmação
    assert "incluirBaseHistorico" in corpo
    assert ".first.click(timeout=" in corpo
    assert "range(1, 4)" in corpo
    assert "CONFIRMADO na base da verba" in corpo
    # falha nunca silenciosa
    assert "NÃO confirmado na base" in corpo
    assert "NÃO é histórico salarial da" in corpo
    assert "NÃO suportada pelo" in corpo
    # Proporcionalizar do histórico adicional segue o da base
    assert "proporcionalizaHistorico" in corpo
    # call site dentro de _preencher_form_parametros_verba
    j = src.find("def _preencher_form_parametros_verba")
    k = src.find("def _verba_periodo_curto")
    assert 0 < j < k
    fn = src[j:k]
    assert "self._incluir_bases_compostas_historico(" in fn, (
        "REGRESSÃO #80-DM: bases compostas não são mais aplicadas no form")
    # a equivalência MAIOR_REMUNERACAO≡HISTORICO NÃO pode esconder o painel
    # de históricos quando há bases compostas
    a = fn.find("skip_equivalente = (")
    b = fn.find("CRÍTICO (21/05/2026)")
    assert 0 < a < b
    assert "bases_compostas" in fn[a:b] and "skip_equivalente = False" in fn[a:b], (
        "REGRESSÃO #80-DM: equivalência preservaria MAIOR_REMUNERACAO e os "
        "históricos adicionais ficariam de fora")


def test_inv153_bases_compostas_fluxo_com_stub():
    """#80-DM — exercita o helper com uma página stub: histórico da prévia é
    incluído (select → Proporcionalizar da base → click nativo → confirmação na
    tabela), o próprio principal é pulado, e item que não é histórico vira
    🛑 explícito sem clique."""
    pytest.importorskip("pydantic")
    import unicodedata
    from types import SimpleNamespace as NS

    pw = pytest.importorskip("modules.playwright_v2")
    Bot = pw.PlaywrightAutomatorV2

    def norm(s):
        s = "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))
        return " ".join(s.split()).upper()

    class _Loc:
        def __init__(self, page):
            self._p = page
        @property
        def first(self):
            return self
        def click(self, timeout=None):
            self._p.clicks += 1
            if self._p.selecionado:
                self._p.tabela.add(norm(self._p.selecionado))

    class _Page:
        OPTS = ["SALARIO BASE", "COMISSÕES", "ADICIONAL ACUMULO DE FUNCAO"]
        def __init__(self):
            self.tabela = {norm("SALARIO BASE")}
            self.selecionado = None
            self.clicks = 0
        def evaluate(self, js, arg=None):
            if "listagemHistoricosDaVerba" in js:
                return norm(arg) in self.tabela
            if "baseHistoricos" in js:
                m = [o for o in self.OPTS if norm(o) == norm(arg)]
                if m:
                    self.selecionado = m[0]
                    return {"ok": True, "value": "9", "label": m[0]}
                return {"ok": False, "why": "option não encontrada", "opts": self.OPTS}
            raise AssertionError("JS inesperado")
        def wait_for_timeout(self, ms):
            pass
        def locator(self, sel):
            assert "incluirBaseHistorico" in sel
            return _Loc(self)

    bot = object.__new__(Bot)
    bot._page = _Page()
    bot.previa = NS(historico_salarial=[NS(nome="SALARIO BASE"), NS(nome="COMISSOES"),
                                        NS(nome="ADICIONAL ACUMULO DE FUNCAO")])
    logs, selects = [], []
    bot.log = logs.append
    bot._aguardar_ajax = lambda *a, **k: None
    bot._selecionar_se_diferente = lambda dom_id, val, **k: selects.append((dom_id, val)) or True

    f = NS(base_calculo=NS(
        tipo="HISTORICO_SALARIAL", historico_nome="SALARIO BASE",
        proporcionaliza=NS(value="NAO"),
        bases_compostas=[
            NS(verba="COMISSOES", integralizar=NS(value="NAO")),      # histórico → inclui
            NS(verba="SALARIO BASE", integralizar="SIM"),             # principal → skip
            NS(verba="ADICIONAL NOTURNO 20%", integralizar="SIM"),    # outra verba → 🛑
        ]))
    Bot._incluir_bases_compostas_historico(bot, f, painel_historico=True)

    assert norm("COMISSOES") in bot._page.tabela
    assert bot._page.clicks == 1, "só o histórico adicional real deve ser clicado"
    assert ("proporcionalizaHistorico", "NAO") in selects, "Proporcionalizar segue o da base"
    txt = "\n".join(logs)
    assert "✓ #80-DM histórico adicional 'COMISSOES' CONFIRMADO" in txt
    assert "próprio histórico principal — skip" in txt
    assert "🛑 #80-DM base composta 'ADICIONAL NOTURNO 20%' NÃO é histórico salarial" in txt

    # painel de históricos ausente (base MAIOR_REMUNERACAO etc.) → 🛑 e nada clicado
    bot2 = object.__new__(Bot)
    bot2._page = _Page()
    bot2.previa = bot.previa
    logs2 = []
    bot2.log = logs2.append
    bot2._aguardar_ajax = lambda *a, **k: None
    bot2._selecionar_se_diferente = lambda *a, **k: True
    Bot._incluir_bases_compostas_historico(bot2, f, painel_historico=False)
    assert bot2._page.clicks == 0
    assert sum("🛑 #80-DM base composta" in l for l in logs2) == 3

def test_inv154_apuracao_do_cartao_verificada_com_retry():
    """#80-DN (0001156-86, sessão b3d85551, 15/09/2026): no Cartão 2/2 a página
    "Montar" não carregou (navegação logo após o save pesado, com o servidor
    ocupado — raiz do #80-H), o fallback por URL abriu conversa NOVA sem o bean
    (1060→1111) e a apuração foi PULADA com "Fase 5 concluída" limpo. Hs EXT /
    Hs Trabalhadas / Hs Interjornada ficaram ZERO de 11/2025 a 04/2026: HE 50%
    liquidou R$ 6.637,50 contra R$ 24.432,97 no PJC definitivo e INTERVALO
    INTERJORNADAS R$ 0 contra R$ 2.965,91. Nenhum gate acusou.

    Invariantes: (a) gate #80-H antes de navegar; (b) retry ×3 com
    Fechar+Reabrir e sidebar por CLIQUE — sem `goto` de URL; (c) tabela de
    ocorrências LIDA e Hs Trabalhadas > 0 exigido nos meses do cartão;
    (d) falha registra pendência e o "Fase 5 concluída" deixa de ser limpo.
    """
    src = PLAYWRIGHT_V2
    i = src.find("def _apurar_cartao_de_ponto")
    assert i > 0
    corpo = src[i:src.find("def _aplicar_ocorrencias_override", i)]
    assert "_aguardar_servidor_ocioso" in corpo, (
        "REGRESSÃO #80-DN: gate #80-H removido da apuração do cartão")
    assert "_fechar_e_reabrir_calculo" in corpo and "range(1, 4)" in corpo, (
        "REGRESSÃO #80-DN: retry ×3 com Fechar+Reabrir removido")
    assert ".goto(" not in corpo and "/pages/cartaodeponto/cartaodeponto.jsf" not in corpo, (
        "REGRESSÃO #80-DN: fallback por URL direta voltou — não invoca o @Begin "
        "do bean e abre conversa sem o cálculo (1060→1111 na 0001156-86)")
    assert "_navegar_menu_via_click(\"li_calculo_cartao_ponto\")" in corpo, (
        "REGRESSÃO #80-DN: fallback do sidebar deve ser por CLIQUE")
    assert "_ler_ocorrencias_cartao_apuradas" in corpo and "_meses_cartao_sem_apuracao" in corpo, (
        "REGRESSÃO #80-DN: apuração deixou de ser verificada na tabela")
    assert "_registrar_pendencia_cartao" in corpo, (
        "REGRESSÃO #80-DN: falha da apuração voltou a ser silenciosa")
    # leitura da tabela: id real do rich:dataTable + coluna Hs Trabalhadas
    j = src.find("def _ler_ocorrencias_cartao_apuradas")
    assert "tabOcorrencias" in src[j:j + 3000]
    k = src.find("def _meses_cartao_sem_apuracao")
    assert "trabalhad" in src[k:k + 2000]
    # orquestrador: Fase 5 só é "concluída" limpa com apuração confirmada
    orq = src.split("def _processar_um_cartao_de_ponto")[1].split(
        "def _cartao_presente_na_listagem")[0]
    assert "ok_apuracao = self._apurar_cartao_de_ponto(cp, idx=idx, total=total)" in orq
    assert "Fase 5 concluída COM PENDÊNCIA" in orq and "subapuradas" in orq, (
        "REGRESSÃO #80-DN: 'Fase 5 concluída' voltou a sair limpo sem apuração")
    fase = src.split("def fase_cartao_de_ponto")[1].split("def _processar_um_cartao_de_ponto")[0]
    assert "_pendencias_cartao" in fase and "#80-DN ATENÇÃO" in fase, (
        "REGRESSÃO #80-DN: resumo em bloco dos cartões não apurados removido")


def test_inv155_fgts_pagina_confirmada_e_releitura_do_bean():
    """#80-DO (0001156-86, sessão b3d85551, 15/09/2026): o clique no menu FGTS
    não navegou; o diag só CONTAVA radios+checkboxes ("pós-click-menu: 24") —
    eram os 23 componentes de calculo.xhtml, não os de fgts.xhtml. Todos os
    campos "não encontrado — pulando", e o "✓ click salvar / Operação
    realizada com sucesso" foi o save de DADOS DO CÁLCULO. PJC saiu com
    destinoDoFgts=PAGAR e multa=false contra multa.ativa=true na prévia; log
    disse "Fase 8 concluída".

    Invariantes: página confirmada pelo DOM real (url fgts.jsf + radios
    tipoDeVerba + checkbox multa) ANTES de preencher; dump dos ids reais quando
    erra; retry ×3 com Fechar+Reabrir; Salvar NUNCA sem a página confirmada;
    releitura do bean pós-save comparada com a prévia; falha vira pendência.
    """
    src = PLAYWRIGHT_V2
    corpo = src.split("def fase_fgts")[1].split("def fase_contribuicao_social")[0]
    assert "_abrir_pagina_fgts" in corpo and "range(1, 4)" in corpo, (
        "REGRESSÃO #80-DO: página FGTS deixou de ser confirmada/retryada")
    assert "_fechar_e_reabrir_calculo" in corpo, (
        "REGRESSÃO #80-DO: retry sem Fechar+Reabrir")
    # o Salvar vem DEPOIS da confirmação da página (nunca por cima de outra página)
    assert corpo.index("_abrir_pagina_fgts") < corpo.index('_clicar("salvar")')
    assert "gravaria OUTRA página" in corpo
    assert "_ler_estado_fgts" in corpo and "_divergencias_fgts" in corpo, (
        "REGRESSÃO #80-DO: releitura do bean pós-save removida")
    assert corpo.index('_clicar("salvar")') < corpo.index("_ler_estado_fgts")
    assert "_registrar_pendencia_fgts" in corpo and "Fase 8 concluída COM PENDÊNCIA" in corpo, (
        "REGRESSÃO #80-DO: falha do FGTS voltou a ser silenciosa")
    # helper de abertura: ids REAIS de fgts.xhtml + dump dos ids reais
    h = src.split("def _abrir_pagina_fgts")[1].split("\n    def ")[0]
    assert "fgts.jsf" in h and ":tipoDeVerba" in h and ":multa'" in h, (
        "REGRESSÃO #80-DO: confirmação pelo DOM real (fgts.jsf/tipoDeVerba/multa) removida")
    assert "_aguardar_servidor_ocioso" in h and "_navegar_menu_via_click(\"li_calculo_fgts\")" in h
    assert "DIAG-fgts-ids" in h, "REGRESSÃO #80-DO: dump dos ids reais removido"
    # cascata A4J da multa: esperar os radios habilitarem após o checkbox
    assert "tipoDoValorDaMulta']\");" in corpo and "!r.disabled" in corpo, (
        "REGRESSÃO #80-DO: espera pelo re-render dos radios da multa removida")
    # a contagem cega de radios+checkboxes não pode voltar como critério
    assert "radios+checkboxes pós-click-menu" not in corpo


def test_inv156_guarda_pos_pjc_cartao_zerado_e_fgts_divergente():
    """#80-DN/#80-DO: a guarda READ-ONLY pós-PJC (`_verificar_escopo_deferido_pjc`)
    denuncia (1) meses do período de um cartão da prévia com as ocorrências de
    cartão TODAS zeradas no PJC e (2) parâmetros do <Fgts> diferentes da
    prévia — além das pendências acumuladas pelas fases. Validado contra o
    PJC gerado do 0001156-86 (acusa 11/2025–04/2026 e multa=false) e contra o
    PJC definitivo do calculista (cartão silencioso)."""
    src = PLAYWRIGHT_V2
    g = src.split("def _verificar_escopo_deferido_pjc")[1].split("def _cartao_meses_zerados_pjc")[0]
    for chave in ("cartao_meses_zerados", "cartoes_nao_apurados",
                  "fgts_divergente", "fgts_nao_aplicado"):
        assert f'res["{chave}"]' in g, f"REGRESSÃO: chave {chave} removida da guarda pós-PJC"
    assert "_pendencias_cartao" in g and "_pendencias_fgts" in g
    h = src.split("def _cartao_meses_zerados_pjc")[1].split("\n    def ")[0]
    assert "OcorrenciaDoCartaoDePonto" in h and "dataOcorrencia" in h, (
        "REGRESSÃO #80-DN: guarda não lê mais as ocorrências de cartão do PJC")
    f = src.split("def _fgts_divergente_pjc")[1].split("\n    def ")[0]
    assert "destinoDoFgts" in f and "multaDoFgts" in f
    # webapp exibe as novas chaves no painel do processo
    web = (REPO_ROOT / "modules" / "webapp_v2.py").read_text(encoding="utf-8")
    for chave in ("cartao_meses_zerados", "cartoes_nao_apurados",
                  "fgts_divergente", "fgts_nao_aplicado"):
        assert chave in web, f"REGRESSÃO: painel do processo não exibe {chave}"


def test_inv157_apuracao_unica_multi_cartao_e_excluir_apuracao_anterior():
    """#80-DQ (0001156-86, 15/09/2026): com N cartões, o bot apurava após CADA
    cartão. A página Montar (cartaodeponto.xhtml:32) só renderiza o painel com
    o botão "Apurar Cartão de Ponto" quando `lista.rowCount eq 0`; a apuração
    do cartão 1 preenchia a lista (com zeros nos meses do cartão 2) e, para o
    cartão 2, a página mostrava `tabOcorrencias` + Excluir/Voltar — "botão
    Apurar ausente" nas 3 tentativas com Fechar+Reabrir (URL já em
    cartaodeponto.jsf). HE 50% seguia com Hs EXT = 0 de 11/2025 a 04/2026.

    Invariantes: (a) com total > 1 a apuração é adiada e feita UMA vez por
    fase_cartao_de_ponto após o último cartão; (b) a verificação da tabela
    cobre os meses de TODOS os cartões (`cartoes=`); (c) se a Montar já tem
    apuração (retry parcial), Excluir + jConfirm `#popup_ok` e reabrir — nunca
    pular; (d) sem `goto` de URL (mantém #80-DN).
    """
    src = PLAYWRIGHT_V2
    fase = src.split("def fase_cartao_de_ponto")[1].split("def _processar_um_cartao_de_ponto")[0]
    assert "self._cartoes_fase5" in fase and "cartoes=_salvos" in fase, (
        "REGRESSÃO #80-DQ: apuração única multi-cartão removida de fase_cartao_de_ponto")
    assert "apuração ÚNICA" in fase and "Fase 5 concluída COM PENDÊNCIA" in fase
    proc = src.split("def _processar_um_cartao_de_ponto")[1].split("def _cartao_presente_na_listagem")[0]
    assert "if total > 1:" in proc and "apuração adiada" in proc, (
        "REGRESSÃO #80-DQ: cartão intermediário voltou a apurar (esconde o botão Apurar p/ os seguintes)")
    i = src.find("def _tentar_apurar_cartao")
    corpo = src[i:src.find("def _aplicar_ocorrencias_override", i)]
    assert "_pagina_montar_tem_apuracao_anterior" in corpo and "_excluir_apuracao_anterior_cartao" in corpo, (
        "REGRESSÃO #80-DQ: Montar com apuração anterior deixou de ser tratada (Excluir + reabrir)")
    assert "#popup_ok" in corpo and "[id$=':excluir']" in corpo, (
        "REGRESSÃO #80-DQ: Excluir precisa confirmar o jConfirm (#popup_ok) do confirma() de geral.js")
    assert "tabOcorrencias" in corpo
    assert ".goto(" not in corpo, "REGRESSÃO #80-DN: fallback por URL voltou"
    # verificação global: união dos meses de todos os cartões
    assert "cartoes: list | None = None" in corpo and "for _c in _alvos" in corpo, (
        "REGRESSÃO #80-DQ: verificação da tabela deixou de cobrir todos os cartões")


# ─── #80-DR — divisão Súmula 340 SÓ com determinação EXPRESSA na sentença ───


def test_inv158_sumula_340_divisao_so_com_determinacao_expressa():
    """#80-DR (0001065-93, 16/09/2026): a divisão em duas verbas (#80-DK) só é
    usada quando a sentença determina EXPRESSAMENTE a Súmula 340 do TST.

    Bug: sentença com base "salário-base + adicional noturno" (Súmula 264),
    sem citar a Súmula 340; a IA concluiu na Etapa 1 que a súmula não se
    aplicava e emitiu UMA verba com `bases_compostas=[ADICIONAL NOTURNO]`;
    o normalizer dividiu assim mesmo porque o histórico ADICIONAL NOTURNO
    estava `parcela=VARIAVEL` — e a fixa PERDEU o adicional da base. O
    calculista removeu `... - REMUNERAÇÃO VARIÁVEL` e devolveu o adicional
    como histórico-base (PJC definitivo CALCULO_278804)."""
    from modules.json_normalizer import (
        normalize_v2_json, _menciona_sumula_340_expressa as men)

    # o caso real: adicional noturno VARIAVEL no histórico, sentença silente
    d = _previa_sumula_340_mista(
        nome="HORAS EXTRAS 50% - TEMPO A DISPOSICAO", alvo="HORAS EXTRAS 50%",
        bases_compostas=[{"verba": "ADICIONAL NOTURNO", "integralizar": "NAO"}],
        comentarios="Base Sumula 264 TST: salario-base + adicional noturno. Divisor 220.")
    d["historico_salarial"] = [{"nome": "SALÁRIO BASE", "parcela": "FIXA"},
                               {"nome": "ADICIONAL NOTURNO", "parcela": "VARIAVEL"}]
    out = normalize_v2_json(d)
    vs = out["verbas_principais"]
    assert len(vs) == 1, "REGRESSÃO #80-DR: dividiu sem a Súmula 340 expressa"
    fc = vs[0]["parametros"]["formula_calculado"]
    assert fc["multiplicador"] == 1.5
    assert fc["base_calculo"]["bases_compostas"] == [
        {"verba": "ADICIONAL NOTURNO", "integralizar": "NAO"}], (
        "a fixa NÃO pode perder o adicional noturno da base (Súmula 264)")

    # com o TEXTO da sentença: ele manda, mesmo que a verba cite a súmula
    sent_sem = "Base de cálculo composta por salário-base + adicional noturno (Súmula 264 do TST)."
    sent_com = "Horas extras sobre comissões, apenas o adicional, na forma da Súmula 340 do TST."
    d2 = _previa_sumula_340_mista()  # comentário cita a súmula
    assert len(normalize_v2_json(d2, sentenca_texto=sent_sem)["verbas_principais"]) == 1
    assert len(normalize_v2_json(d2, sentenca_texto=sent_com)["verbas_principais"]) == 2
    # sem texto da sentença: a menção na PRÓPRIA verba decide
    assert len(normalize_v2_json(_previa_sumula_340_mista(comentarios="HE 50%"))["verbas_principais"]) == 1
    assert len(normalize_v2_json(_previa_sumula_340_mista(
        comentarios="na forma da OJ 397 da SDI-1"))["verbas_principais"]) == 2
    # menção NEGADA não é determinação expressa
    assert len(normalize_v2_json(_previa_sumula_340_mista(
        comentarios="a sentença não menciona Súmula 340; base Súmula 264"))["verbas_principais"]) == 1

    # detector
    assert men("aplica-se a Súmula 340 do TST") is True
    assert men("Súmula nº 340 do C. TST") is True
    assert men("OJ 397 da SDI-1") is True
    assert men("Súmula 264 do TST") is False
    assert men("não se aplica a Súmula 340") is False
    assert men("sem aplicação da Súmula 340") is False
    assert men("") is False and men(None) is False

    # a Etapa 2 da extração in-app PASSA o texto da sentença ao normalizer
    src = (REPO_ROOT / "modules" / "webapp_extracao.py").read_text(encoding="utf-8")
    assert "def _texto_sentenca_para_normalizer" in src
    assert "normalize_v2_json(\n            payload, sentenca_texto=_texto_sentenca_para_normalizer(estado)" in src, (
        "REGRESSÃO #80-DR: Etapa 2 deixou de passar a sentença ao normalizer")
    # só a sentença, não os documentos extras (CCT/contracheque podem citar a súmula)
    assert '"senten" not in str(meta.get("contexto")' in src


# ─── #80-DS — férias GOZADAS sem gozo na aba ⇒ ocorrência no desligamento ───


def test_inv159_ferias_gozadas_sem_gozo_na_aba_ocorrem_no_desligamento():
    """#80-DS (0001065-93, 16/09/2026): o PJE-Calc só pré-preenche o gozo da
    linha cujo concessivo termina até a dispensa. GOZADAS marcada num PA cujo
    concessivo ainda corre fica SEM gozo (`gozo null` no PJC) e a ocorrência
    da verba cai no DESLIGAMENTO — mesma data do PA proporcional.

    A cadeia antiga previa o "gozo padrão" (22/06/2026, depois da dispensa de
    09/06/2026 e fora do período da verba): o #80-CX abortava com "1 PA
    elegível × 2 linhas" e a ocorrência do PA gozado (NÃO deferido) ficava
    ATIVA e valorada — R$ 2.717,80 a maior; o calculista zerou-a à mão."""
    from datetime import datetime
    from modules.json_normalizer import _fer_data_ocorrencia, normalize_v2_json

    dem = datetime(2026, 6, 9)
    # PA 2023/24: concessivo até 21/07/2025 ≤ dispensa ⇒ gozo padrão 22/06/2025
    pa1 = {"periodo_aquisitivo_inicio": "22/07/2023", "periodo_aquisitivo_fim": "21/07/2024",
           "prazo_dias": 30, "situacao": "GOZADAS", "deferido": False}
    assert _fer_data_ocorrencia(pa1, dem) == datetime(2025, 6, 22)
    # PA 2024/25: concessivo até 21/07/2026 > dispensa ⇒ sem gozo ⇒ DESLIGAMENTO
    pa2 = {"periodo_aquisitivo_inicio": "22/07/2024", "periodo_aquisitivo_fim": "21/07/2025",
           "prazo_dias": 30, "situacao": "GOZADAS", "deferido": False}
    assert _fer_data_ocorrencia(pa2, dem) == dem, (
        "REGRESSÃO #80-DS: GOZADAS sem gozo possível voltou a prever gozo após a dispensa")
    # gozo DECLARADO segue prevalecendo
    assert _fer_data_ocorrencia(dict(pa2, gozo_1={"data_inicio": "01/02/2026"}), dem) == datetime(2026, 2, 1)
    # proporcional (INDENIZADAS) no desligamento
    pa3 = {"periodo_aquisitivo_inicio": "22/07/2025", "periodo_aquisitivo_fim": "09/06/2026",
           "prazo_dias": 30, "situacao": "INDENIZADAS", "deferido": True}
    assert _fer_data_ocorrencia(pa3, dem) == dem

    # #80-CY não estreita o período (a não deferida divide a data com a deferida):
    # o remédio é o #80-CX zerar a linha 0 — e agora as contagens casam (2 × 2)
    d = {"parametros_calculo": {"estado_uf": "CE", "municipio": "X",
                                "data_admissao": "22/07/2023", "data_demissao": "09/06/2026",
                                "data_ajuizamento": "07/07/2026",
                                "data_inicio_calculo": "22/07/2023", "data_termino_calculo": "15/07/2026"},
         "ferias": {"periodos": [pa1, pa2, pa3]},
         "verbas_principais": [{"id": "v04", "nome_pjecalc": "FÉRIAS + 1/3",
                                "expresso_alvo": "FÉRIAS + 1/3",
                                "estrategia_preenchimento": "expresso_direto",
                                "parametros": {"caracteristica": "FERIAS",
                                               "ocorrencia_pagamento": "PERIODO_AQUISITIVO",
                                               "periodo_inicio": "22/07/2025",
                                               "periodo_fim": "09/06/2026"}}]}
    out = normalize_v2_json(d)
    p = out["verbas_principais"][0]["parametros"]
    assert p["periodo_inicio"] == "22/07/2025" and p["periodo_fim"] == "09/06/2026"
    pi, pf = datetime(2025, 7, 22), datetime(2026, 6, 9)
    eleg = [pa for pa in (pa1, pa2, pa3) if pi <= _fer_data_ocorrencia(pa, dem) <= pf]
    assert [e["periodo_aquisitivo_inicio"] for e in eleg] == ["22/07/2024", "22/07/2025"], (
        "linha 0 = PA 2024/25 (NÃO deferido → zerar), linha 1 = proporcional (deferido)")
    # o bot documenta a regra e o abort NUNCA é silencioso sobre a consequência
    corpo = PLAYWRIGHT_V2[PLAYWRIGHT_V2.find("def _filtrar_ferias_por_periodo_aquisitivo"):
                          PLAYWRIGHT_V2.find("def _abrir_ocorrencias_da_verba")]
    assert "#80-DS" in corpo
    assert "ficam ATIVAS" in corpo


# ─── #80-DT — gate pós-PJC lê os timestamps no fuso do PJE-Calc ─────────────


def test_inv160_gate_pos_pjc_timestamps_no_fuso_do_pjecalc():
    """#80-DT (0001065-93, 16/09/2026): o PJC grava meia-noite BRT em ms e o
    container roda em UTC. `fromtimestamp()` devolvia 03:00, e a ocorrência
    de 09/06/2026 (exatamente a deferida) caía FORA da janela cujo fim é
    09/06/2026 00:00 — o painel acusava "13º a maior R$ 1.192,02" à toa."""
    src = PLAYWRIGHT_V2
    i = src.find("def _verificar_escopo_deferido_pjc")
    corpo = src[i:i + 3000]
    assert "tz=_dtm.timezone(_dtm.timedelta(hours=-3))" in corpo, (
        "REGRESSÃO #80-DT: o gate voltou a converter os ms do PJC no fuso do container")
    assert ".replace(tzinfo=None)" in corpo
    import datetime as _dtm
    ms = 1780974000000  # 09/06/2026 00:00 BRT (= 03:00 UTC)
    dt = _dtm.datetime.fromtimestamp(ms / 1000, tz=_dtm.timezone(_dtm.timedelta(hours=-3))).replace(tzinfo=None)
    assert dt == _dtm.datetime(2026, 6, 9, 0, 0), dt
    assert _dtm.datetime(2026, 1, 1) <= dt <= _dtm.datetime(2026, 6, 9)



def test_inv161_evolucao_admite_mes_zerado_em_parcela_variavel():
    """#80-DU (18/09/2026): comissões/produção têm meses SEM a parcela. O
    schema rejeitava `valor_brl: 0` na evolução para QUALQUER parcela e a
    prévia inteira caía (3 sessões em produção: 357eba81, b48b9007, fa2f5f1f
    — 'evolucao[].valor_brl deve ser > 0 (got 0.0)'). Agora: 0 admitido em
    VARIAVEL; FIXA e negativo continuam rejeitados; o normalizer coage a
    parcela por sinal no nome e garante base > 0."""
    import modules.webapp_v2 as _w2
    from modules.json_normalizer import normalize_v2_json

    HS = _w2._pm.HistoricoSalarial
    inc = {"fgts": True, "cs_inss": True}
    base = {"nome": "COMISSÕES", "incidencias": inc, "competencia_inicial": "01/2025",
            "competencia_final": "04/2025", "tipo_valor": "INFORMADO", "valor_brl": 244.4}
    ev = [{"competencia": "01/2025", "valor_brl": 244.4},
          {"competencia": "02/2025", "valor_brl": 0.0},
          {"competencia": "03/2025", "valor_brl": 310.0}]

    h = HS.model_validate({**base, "parcela": "VARIAVEL", "evolucao": ev})
    assert h.evolucao[1].valor_brl == 0.0
    # salário (parcela FIXA) com mês 0 → rejeitado
    with pytest.raises(Exception, match="parcela VARIAVEL"):
        HS.model_validate({**base, "nome": "SALARIO BASE", "parcela": "FIXA", "evolucao": ev})
    # adicional LEGAL (FIXA por natureza, #80-DR) com mês 0 → aceito pelo nome
    for nome in ("ADICIONAL NOTURNO", "ADICIONAL DE INSALUBRIDADE", "PERICULOSIDADE"):
        hn = HS.model_validate({**base, "nome": nome, "parcela": "FIXA", "evolucao": ev})
        assert hn.parcela.value == "FIXA" and hn.evolucao[1].valor_brl == 0.0
    with pytest.raises(Exception, match=">= 0"):
        HS.model_validate({**base, "parcela": "VARIAVEL",
                           "evolucao": [{"competencia": "01/2025", "valor_brl": -5}]})

    # normalizer: nome sinaliza parcela variável → VARIAVEL; base 0 → 1º degrau positivo;
    # degrau sem valor descartado
    res = normalize_v2_json({
        "historico_salarial": [{**base, "parcela": "FIXA", "valor_brl": 0.0,
                                "evolucao": [{"competencia": "01/2025", "valor_brl": 0.0},
                                             {"competencia": "02/2025", "valor_brl": None},
                                             {"competencia": "03/2025", "valor_brl": 310.0}]},
                               {"nome": "SALARIO BASE", "parcela": "FIXA", "incidencias": inc,
                                "competencia_inicial": "01/2025", "competencia_final": "04/2025",
                                "tipo_valor": "INFORMADO", "valor_brl": 1500.0,
                                "evolucao": [{"competencia": "01/2025", "valor_brl": 1500.0},
                                             {"competencia": "03/2025", "valor_brl": 1600.0}]}],
        "verbas_principais": [], "honorarios": [], "parametros_calculo": {},
    })
    com = next(x for x in res["historico_salarial"] if x["nome"] == "COMISSÕES")
    assert com["parcela"] == "VARIAVEL"
    assert com["valor_brl"] == 310.0
    assert [s["valor_brl"] for s in com["evolucao"]] == [0.0, 310.0]
    HS.model_validate(com)  # passa no schema após o normalizer
    sal = next(x for x in res["historico_salarial"] if x["nome"] == "SALARIO BASE")
    assert sal["parcela"] == "FIXA" and sal["valor_brl"] == 1500.0  # intocado

    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
    assert "Meses SEM a parcela variável = `valor_brl: 0`" in SYSTEM_PROMPT_V2_EXTERNAL
    js = (REPO_ROOT / "templates" / "previa_v2.html").read_text(encoding="utf-8")
    assert "const pos = ev.filter(e => e.valor_brl > 0);" in js


def test_inv162_previa_aceita_verbas_principais_vazias():
    """#80-DV (0000050-89 JOSE WILSON, 19/09/2026): a condenação era SÓ FGTS +
    multa de 40% (seção FGTS, com saldo do extrato a deduzir) e a IA emitiu
    corretamente `verbas_principais: []`. O validarPrevia() do template
    acusava "Verbas Principais: ao menos 1 verba deferida" e DESABILITAVA o
    Confirmar — o revisor foi forçado a inventar um SALDO DE SALÁRIO não
    condenado só para liberar a automação, e a verba espúria foi parar no
    PJC. O PJE-Calc liquida sem verba alguma; schema (`default_factory=list`)
    e bot (`fase_verbas` pula com "Sem verbas principais") já aceitavam a
    lista vazia. O JS deve espelhar o backend."""
    tpl = (REPO_ROOT / "templates" / "previa_v2.html").read_text(encoding="utf-8")
    corpo = tpl.split("async function validarPrevia")[1].split("async function confirmarPreviaV2")[0]
    assert "ao menos 1 verba" not in corpo, (
        "REGRESSÃO #80-DV: validarPrevia voltou a exigir verba principal — "
        "condenação só de FGTS/multa 40% fica bloqueada na prévia")
    assert "verbas_principais.length === 0" not in corpo, (
        "REGRESSÃO #80-DV: bloqueio por verbas_principais vazia reintroduzido")
    # Backend continua tolerante (fontes espelhadas)
    sch = (REPO_ROOT / "docs" / "schema-v2" / "99-pydantic-models.py").read_text(encoding="utf-8")
    assert "verbas_principais: list[VerbaPrincipal] = Field(default_factory=list)" in sch, (
        "REGRESSÃO #80-DV: schema passou a exigir verbas_principais")
    bot = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    assert "Sem verbas principais — pulando" in bot, (
        "REGRESSÃO #80-DV: fase_verbas deixou de pular a lista vazia")


def test_inv163_sidebar_click_espera_documento_novo_e_reflexo_linha_certa():
    """#80-DX (0000348-36 PATRICK, 29/09/2026): cálculo terminou SEM PJC.

    (a) `_navegar_menu_via_click` devolvia o controle com o documento ANTIGO
    ainda ativo (networkidle volta na hora após A4J; verba-calculo.jsf tem
    ~1,2 MB). O click seguinte no Liquidar era postado pela página antiga e
    descartado — access log: `GET verba-calculo` e, 2s depois, `POST
    principal.jsf` inerte. A marca `window.__pjcNavTok` prova a troca.
    (b) a Fase 14 ancorava em Dados do Cálculo por URL direta (POST caiu em
    logon.jsf); âncora = Verbas por CLIQUE.
    (c) após o onclick-exec a URL era lida antes do commit — o bot SAÍA da
    Liquidação que acabara de abrir.
    (d) `_ajustar_periodo_reflexo` expandia o Exibir por
    `tr.textContent.includes` (TR de layout — Invariante 2): link do reflexo
    oculto, 13º multi-ano sobre o ADICIONAL sem ajuste."""
    src = PLAYWRIGHT_V2
    nav = src.split("def _navegar_menu_via_click")[1].split("\n    def ")[0]
    assert "__pjcNavTok" in nav and "_aguardar_documento_trocar(" in nav
    assert "def _aguardar_documento_trocar" in src
    liq = src.split("def fase_liquidar_e_exportar")[1].split("\n    def ")[0]
    ini = liq.split("# ── 14b.")[0]
    assert '_navegar_menu("li_calculo_dados_do_calculo")' not in ini, (
        "REGRESSÃO #80-DX: âncora do Liquidar voltou a ser Dados por URL")
    assert '_navegar_menu_via_click("li_calculo_verbas")' in ini
    assert 'for _q in range(60)' in liq, "poll da URL pós onclick-exec removido"
    ref = src.split("def _ajustar_periodo_reflexo")[1].split("\n    def ")[0]
    assert "querySelectorAll('tr')" not in ref, (
        "REGRESSÃO #80-DX: Exibir do reflexo voltou a casar a TR de layout")
    assert "listaReflexo:" in ref and "offsetParent" in ref
    assert "a.click()" in ref or "if (a) a.click()" in ref, "fallback JS click removido"


def test_inv164_ajuste_13_multiano_so_reflexo_do_13_e_cancela_save_recusado():
    """#80-DY (0000348-36, 29/09/2026): a prévia repetia '13º SALÁRIO SOBRE
    ADICIONAL' sob o 13º; a subfase multi-ano forçou o período do 13º nesse
    reflexo do ADICIONAL → save RECUSADO em silêncio → apresentador preso no
    form → listagem 'vazia' → Fase 14 abortou sem PJC."""
    src = PLAYWRIGHT_V2
    i = src.find("ajustes finos dos reflexos do 13º multi-ano")
    bloco = src[i:i + 3000]
    assert '"SOBRE " + n' in bloco and "#80-DY" in bloco, (
        "REGRESSÃO #80-DY: subfase multi-ano voltou a ajustar reflexo de OUTRA verba")
    ref = src.split("def _ajustar_periodo_reflexo")[1].split("\n    def ")[0]
    assert '_clicar("cancelar"' in ref, (
        "REGRESSÃO #80-DY: save recusado do reflexo sem Cancelar prende o form")


def test_inv165_gozo_declarado_no_concessivo_vai_para_gozo_1():
    """#80-DZ (0000348-36): 'usufruído de 01/08/2025 a 30/08/2025' foi para
    periodo_concessivo_*; a aba ficou com o gozo padrão e o PJE-Calc descontou
    01–07/09 do adicional. Concessivo ≤60 dias em PA gozado = gozo."""
    from modules.json_normalizer import _norm_ferias_gozo_declarado_como_concessivo as f
    d = {"ferias": {"periodos": [
        {"periodo_aquisitivo_inicio": "08/09/2023", "periodo_aquisitivo_fim": "07/09/2024",
         "periodo_concessivo_inicio": "01/08/2025", "periodo_concessivo_fim": "30/08/2025",
         "situacao": "GOZADAS", "gozo_1": {"data_inicio": None, "data_fim": None, "dobra": False}},
        {"periodo_aquisitivo_inicio": "08/09/2024", "periodo_aquisitivo_fim": "07/09/2025",
         "periodo_concessivo_inicio": "08/09/2025", "periodo_concessivo_fim": "07/09/2026",
         "situacao": "GOZADAS", "gozo_1": None},
    ]}}
    f(d)
    a, b = d["ferias"]["periodos"]
    assert a["gozo_1"]["data_inicio"] == "01/08/2025" and a["gozo_1"]["data_fim"] == "30/08/2025"
    assert a["periodo_concessivo_inicio"] == "08/09/2024" and a["periodo_concessivo_fim"] == "07/09/2025"
    assert b["gozo_1"] is None, "concessivo real (1 ano) não pode virar gozo"
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "Período CONCESSIVO ≠ período de GOZO (#80-DZ)" in ext


# ─── Caso proc. 0000725-37 (03/10/2026) — #80-EA..EE ───────────────────


def test_inv166_gerar_diferenca_quando_ha_valor_pago():
    """#80-EA: valor_pago CALCULADO (ou INFORMADO > 0) ⇒ gerar_reflexa e
    gerar_principal = DIFERENCA. Com DEVIDO os reflexos incidiam sobre o piso
    inteiro (R$ 2.808,98) em vez da diferença (R$ 195,09) — R$ 280 mil."""
    from modules.json_normalizer import _norm_gerar_diferenca_com_valor_pago as f
    d = {"verbas_principais": [
        {"nome_pjecalc": "DIFERENCA SALARIAL - CCT", "expresso_alvo": "DIFERENÇA SALARIAL",
         "parametros": {"gerar_reflexa": "DEVIDO", "gerar_principal": "DEVIDO",
                        "valor_pago": {"tipo": "CALCULADO", "valor_brl": 0.0}}},
        {"nome_pjecalc": "HORAS EXTRAS 50%", "expresso_alvo": "HORAS EXTRAS 50%",
         "parametros": {"gerar_reflexa": "DEVIDO", "gerar_principal": "DEVIDO",
                        "valor_pago": {"tipo": "INFORMADO", "valor_brl": 0.0}}},
        {"nome_pjecalc": "VALOR PAGO - TRIBUTÁVEL", "expresso_alvo": "VALOR PAGO - TRIBUTÁVEL",
         "parametros": {"gerar_reflexa": "DEVIDO", "gerar_principal": "DEVIDO",
                        "valor_pago": {"tipo": "INFORMADO", "valor_brl": 500.0}}},
        {"nome_pjecalc": "SALÁRIO RETIDO", "expresso_alvo": "SALÁRIO RETIDO",
         "parametros": {"gerar_reflexa": "DEVIDO", "gerar_principal": "DEVIDO",
                        "valor_pago": {"tipo": "INFORMADO", "valor_brl": 300.0}}},
    ]}
    f(d)
    v = d["verbas_principais"]
    assert v[0]["parametros"]["gerar_reflexa"] == "DIFERENCA" and v[0]["parametros"]["gerar_principal"] == "DIFERENCA"
    assert v[1]["parametros"]["gerar_reflexa"] == "DEVIDO", "sem valor pago, DEVIDO ≡ DIFERENÇA — não tocar"
    assert v[2]["parametros"]["gerar_reflexa"] == "DEVIDO", "verba de DEDUÇÃO preserva o default (#80-AD)"
    assert v[3]["parametros"]["gerar_reflexa"] == "DIFERENCA" and v[3]["parametros"]["gerar_principal"] == "DIFERENCA"
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    assert "_norm_gerar_diferenca_com_valor_pago(data)" in src


def test_inv167_ferias_pa_concessivo_encerrado_antes_da_dispensa_e_gozadas():
    """#80-EB: INDENIZADAS num PA cujo concessivo terminou antes da dispensa
    zera o reflexo de férias (o PJE-Calc apura na rescisão). Coage GOZADAS
    preservando `deferido`; PA completo passa a ter 1 ano; guardas: sentença
    fala em férias não gozadas / verba de FÉRIAS cobre o PA / gozo declarado."""
    from modules.json_normalizer import _norm_ferias_situacao_coerente_com_contrato as f

    def _base():
        return {
            "parametros_calculo": {"data_admissao": "26/08/2020", "data_demissao": "02/04/2026"},
            "verbas_principais": [],
            "ferias": {"periodos": [
                {"periodo_aquisitivo_inicio": "26/08/2020", "periodo_aquisitivo_fim": "25/08/2021",
                 "periodo_concessivo_inicio": "26/08/2021", "periodo_concessivo_fim": "25/08/2022",
                 "situacao": "INDENIZADAS", "deferido": True, "gozo_1": None, "dobra": False},
                {"periodo_aquisitivo_inicio": "26/08/2022", "periodo_aquisitivo_fim": "25/08/2023",
                 "periodo_concessivo_inicio": "26/08/2023", "periodo_concessivo_fim": "25/08/2024",
                 "situacao": "INDENIZADAS", "deferido": None, "gozo_1": None, "dobra": False},
                {"periodo_aquisitivo_inicio": "26/08/2024", "periodo_aquisitivo_fim": "02/04/2026",
                 "situacao": "INDENIZADAS", "deferido": False, "gozo_1": None, "dobra": False},
                {"periodo_aquisitivo_inicio": "26/08/2025", "periodo_aquisitivo_fim": "02/04/2026",
                 "situacao": "INDENIZADAS", "deferido": False, "gozo_1": None, "dobra": False},
            ]},
        }

    d = _base()
    f(d)
    pas = d["ferias"]["periodos"]
    assert pas[0]["situacao"] == "GOZADAS" and pas[0]["deferido"] is True
    assert pas[1]["situacao"] == "GOZADAS" and pas[1]["deferido"] is True, (
        "deferido=None resolve ANTES de mudar o fato (senão GOZADAS viraria não-deferido)")
    assert pas[2]["periodo_aquisitivo_fim"] == "25/08/2025", "PA completo tem exatamente 1 ano"
    assert pas[2]["periodo_concessivo_fim"] == "25/08/2026"
    assert pas[2]["situacao"] == "INDENIZADAS", "concessivo em curso na dispensa segue INDENIZADAS"
    assert pas[3]["situacao"] == "INDENIZADAS", "proporcional não é tocado"

    d = _base()
    f(d, sentenca_texto="Condeno ao pagamento das férias vencidas 2020/2021 não gozadas, em dobro.")
    assert d["ferias"]["periodos"][0]["situacao"] == "INDENIZADAS", "sentença fala em férias não gozadas — não coagir"

    d = _base()
    d["verbas_principais"] = [{"nome_pjecalc": "FÉRIAS + 1/3", "expresso_alvo": "FÉRIAS + 1/3",
                               "parametros": {"periodo_inicio": "26/08/2020", "periodo_fim": "25/08/2021"}}]
    f(d)
    assert d["ferias"]["periodos"][0]["situacao"] == "INDENIZADAS", "verba de FÉRIAS cobre o PA — não coagir"
    assert d["ferias"]["periodos"][1]["situacao"] == "GOZADAS"

    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    pipe = src.split("def normalize_v2_json(")[1]
    assert pipe.find("_norm_ferias_situacao_coerente_com_contrato(data") < pipe.find(
        "_norm_ferias_completar_periodos_do_contrato(data)"), "#80-EB roda ANTES do #80-DC/#80-CY"


def test_inv168_reflexo_sem_checkbox_expresso_vira_manual_com_formula():
    """#80-EC: periculosidade/HE SOBRE diferença não têm checkbox no painel;
    viram `manual` com multiplicador pelo % do nome (0,3 / 1,5), divisor 1 ou
    220, COMUM/MENSAL, período e incidências da principal. 13º/Férias/Aviso/
    477/467/RSR continuam checkbox_painel."""
    from modules.json_normalizer import _norm_reflexos_sem_checkbox_viram_manual as f
    inc = {"irpf": True, "cs_inss": True, "fgts": True, "previdencia_privada": False, "pensao_alimenticia": False}
    d = {"verbas_principais": [{
        "nome_pjecalc": "DIFERENCA SALARIAL - CCT", "expresso_alvo": "DIFERENÇA SALARIAL",
        "parametros": {"periodo_inicio": "13/05/2021", "periodo_fim": "28/02/2022", "incidencias": inc},
        "reflexos": [
            {"nome": "Periculosidade", "estrategia_reflexa": "checkbox_painel",
             "expresso_reflex_alvo": "ADICIONAL DE PERICULOSIDADE 30% SOBRE DIFERENCA SALARIAL",
             "parametros_override": {"caracteristica": None, "outro_valor_multiplicador": None}},
            {"nome": "HE", "estrategia_reflexa": "checkbox_painel",
             "expresso_reflex_alvo": "HORAS EXTRAS 50% SOBRE DIFERENCA SALARIAL", "parametros_override": None},
            {"nome": "13", "estrategia_reflexa": "checkbox_painel",
             "expresso_reflex_alvo": "13 SALARIO SOBRE DIFERENCA SALARIAL", "parametros_override": None},
            {"nome": "Férias", "estrategia_reflexa": "checkbox_painel",
             "expresso_reflex_alvo": "FÉRIAS + 1/3 SOBRE DIFERENCA SALARIAL", "parametros_override": None},
            {"nome": "RSR", "estrategia_reflexa": "checkbox_painel",
             "expresso_reflex_alvo": "REPOUSO SEMANAL REMUNERADO E FERIADOS SOBRE HORAS EXTRAS 50%",
             "parametros_override": None},
        ]}]}
    f(d)
    r = d["verbas_principais"][0]["reflexos"]
    assert r[0]["estrategia_reflexa"] == "manual"
    ov = r[0]["parametros_override"]
    assert ov["outro_valor_multiplicador"] == 0.3 and ov["outro_valor_divisor"] == 1.0
    assert ov["caracteristica"] == "COMUM" and ov["ocorrencia_pagamento"] == "MENSAL"
    assert ov["periodo_inicio"] == "13/05/2021" and ov["periodo_fim"] == "28/02/2022"
    assert ov["incidencias"]["fgts"] is True
    assert r[1]["estrategia_reflexa"] == "manual"
    assert r[1]["parametros_override"]["outro_valor_multiplicador"] == 1.5
    assert r[1]["parametros_override"]["outro_valor_divisor"] == 220.0
    assert "QUANTIDADE" in r[1]["parametros_override"]["comentarios"]
    for i in (2, 3, 4):
        assert r[i]["estrategia_reflexa"] == "checkbox_painel", r[i]["nome"]
    src = (REPO_ROOT / "modules" / "json_normalizer.py").read_text(encoding="utf-8")
    pipe = src.split("def normalize_v2_json(")[1]
    assert pipe.find("_norm_reflexos_expresso_saneados(data)") < pipe.find(
        "_norm_reflexos_sem_checkbox_viram_manual(data)"), "#80-EC roda DEPOIS do #80-AJ"


def test_inv169_informado_ocorrencia_unica_restringe_periodo_ao_mes():
    """#80-EE: INFORMADO + MENSAL + valores_mensais com UM mês ⇒ período = o
    mês (o PJE-Calc gera 1 ocorrência; antes gerava uma por mês do período:
    10 × R$ 1.419,53 na multa normativa). Multi-mês (kit natalino) não muda."""
    from modules.json_normalizer import _norm_informado_ocorrencia_unica_periodo_mes as f
    d = {"verbas_principais": [
        {"nome_pjecalc": "MULTA NORMATIVA PLR - CCT 2021/2023",
         "parametros": {"valor": "INFORMADO", "ocorrencia_pagamento": "MENSAL",
                        "periodo_inicio": "13/05/2021", "periodo_fim": "28/02/2022",
                        "valor_devido": {"tipo": "INFORMADO", "valor_informado_brl": 1419.53}},
         "ocorrencias_override": {"modo": "valores_mensais",
                                  "valores_mensais": [{"mes": "02/2022", "valor_devido": 1419.53, "valor_pago": 0.0}]}},
        {"nome_pjecalc": "MULTA NORMATIVA PLR - ACT 2025/2026",
         "parametros": {"valor": "INFORMADO", "ocorrencia_pagamento": "MENSAL",
                        "periodo_inicio": "01/04/2025", "periodo_fim": "02/04/2026",
                        "valor_devido": {"tipo": "INFORMADO", "valor_informado_brl": 1833.27}},
         "ocorrencias_override": {"modo": "valores_mensais",
                                  "valores_mensais": [{"mes": "04/2026", "valor_devido": 1833.27}]}},
        {"nome_pjecalc": "KIT NATALINO",
         "parametros": {"valor": "INFORMADO", "ocorrencia_pagamento": "MENSAL",
                        "periodo_inicio": "13/05/2021", "periodo_fim": "31/12/2023",
                        "valor_devido": {"tipo": "INFORMADO", "valor_informado_brl": 336.58}},
         "ocorrencias_override": {"modo": "valores_mensais", "valores_mensais": [
             {"mes": "12/2021", "valor_devido": 336.58}, {"mes": "12/2022", "valor_devido": 577.0},
             {"mes": "12/2023", "valor_devido": 650.0}]}},
        {"nome_pjecalc": "INDENIZAÇÃO POR DANO MORAL",
         "parametros": {"valor": "INFORMADO", "ocorrencia_pagamento": "DESLIGAMENTO",
                        "periodo_inicio": "01/04/2026", "periodo_fim": "02/04/2026",
                        "valor_devido": {"tipo": "INFORMADO", "valor_informado_brl": 5000.0}},
         "ocorrencias_override": {"modo": "valores_mensais", "valores_mensais": [{"mes": "04/2026", "valor_devido": 5000.0}]}},
    ]}
    f(d)
    v = d["verbas_principais"]
    assert (v[0]["parametros"]["periodo_inicio"], v[0]["parametros"]["periodo_fim"]) == ("01/02/2022", "28/02/2022")
    assert (v[1]["parametros"]["periodo_inicio"], v[1]["parametros"]["periodo_fim"]) == ("01/04/2026", "02/04/2026"), \
        "clamp ao fim da verba (dispensa 02/04) quando cai dentro do mês"
    assert (v[2]["parametros"]["periodo_inicio"], v[2]["parametros"]["periodo_fim"]) == ("13/05/2021", "31/12/2023"), \
        "3 meses distintos — período preservado"
    assert v[3]["parametros"]["periodo_inicio"] == "01/04/2026", "DESLIGAMENTO não é tocado"


def test_inv170_bot_vinculo_exato_painel_por_linha_proativo_condicional_override_reflexo():
    """Bot (0000725-37): (a) o vínculo da principal no reflexo Manual nunca
    casa opção com ' SOBRE ' (um reflexo) e confirma por IGUALDADE da célula —
    o includes() ligou o 13º como base ('E 13º SALÁRIO', periculosidade dobrou
    em dezembro); (b) a fórmula do reflexo Manual honra o override e deriva o
    multiplicador do % do nome; (c) o painel de reflexos é restrito à LINHA
    da principal; (d) o Regerar proativo da Fase 5 é condicional e há gate no
    msgAguardeContainer; (e) overrides de reflexo checkbox são aplicados na
    sub-fase #80-ED (não mais um stub)."""
    pw = PLAYWRIGHT_V2
    vinc = pw.split("def _vincular_verba_principal_no_reflexo")[1].split("\n    def ")[0]
    assert "if (t.includes(' SOBRE ') && !c.includes(' SOBRE ')) continue;" in vinc
    assert "tds.some(t => cs.includes(t))" in vinc, "verificação por igualdade da célula removida"
    assert "return links.length > 0;" not in vinc, "fallback 'qualquer linha' voltou (falso-positivo)"
    assert "_principal_ja_vinculada()" in vinc
    tent = pw.split("def _criar_reflexo_manual_tentativa")[1].split("\n    def ")[0]
    assert "outro_valor_multiplicador" in tent and "outro_valor_divisor" in tent
    assert '"PERICULOSIDADE" in _tipo_r' in tent and '_mult = 0.3' in tent
    assert 'divisor = "220" if _eh_hora else "1"' in tent
    cfg = pw.split("def _configurar_reflexo(self, verba_principal, reflexo, coletar_manual_em=None)")[1].split("\n    def ")[0]
    assert "window.__pjcPrincipalPrefix" in cfg and "cb.id.startsWith(pfx)" in cfg
    assert "Implementação detalhada via doc 07 — pular nesta versão MVP" not in cfg
    assert "_reflexo_override_aplicavel(reflexo)" in cfg
    f5 = pw.split("def _configurar_ocorrencias_informado_inline")[1].split("\n    def ")[0]
    assert "_precisa_proativo" in f5 and 'getattr(self, "_ocorrencias_editadas", False)' in f5, "Sobrescrever proativo é GLOBAL: nunca após grade INFORMADO editada (run 3 apagou o Kit)"
    assert "formulario:msgAguardeContainer" in f5
    assert '_aguardar_servidor_ocioso(contexto="#80-EE pré-linkOcorrencias")' in f5
    assert "mes_to_pago" in f5 and "':valorPago'" in f5
    assert "def _aplicar_override_reflexo_checkbox" in pw
    ov = pw.split("def _aplicar_override_reflexo_checkbox")[1].split("\n    def ")[0]
    assert '_marcar_radio_verificado("comportamentoDoReflexo"' in ov
    assert '_clicar("cancelar"' in ov, "save recusado deve cancelar o form (#80-DY)"
    fv = pw.split("def fase_verbas")[1].split("\n    def ")[0]
    assert "self._aplicar_override_reflexo_checkbox(v, r)" in fv


def test_inv171_quantidade_mensal_dos_reflexos_na_grade_da_principal():
    """#80-EF (0000725-37): horas extras pagas por mês vão na seção "Reflexos"
    da grade de ocorrências da principal (`reflexos:N:listagem:M:termoQuantReflexo`);
    seção casada pelo NOME do reflexo (nunca por índice); meses não listados = 0;
    save verificado + `_ocorrencias_editadas` + Regerar Manter."""
    pw = PLAYWRIGHT_V2
    assert "def _aplicar_quantidades_mensais_reflexos" in pw
    sec = pw.split("def _aplicar_quantidades_mensais_reflexos")[1].split("\n    def ")[0]
    assert "termoQuantReflexo" in sec and "valorDevidoReflexo" in sec and "valorPagoReflexo" in sec
    assert "não se adivinha" in sec, "seção sem casamento único deve abortar, não chutar"
    assert "self._ocorrencias_editadas = True" in sec
    assert "_regerar_com_modal_confirmacao(sobrescrever=False" in sec
    pos = pw.split("def fase_pos_recentes_correcoes")[1].split("\n    def ")[0]
    assert "self._aplicar_quantidades_mensais_reflexos(v)" in pos
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "#80-EF" in ext and '"quantidade": 8.18' in ext


def test_inv172_13_salario_sem_ordinal_resolve_para_expresso():
    """#80-EG (0000448-36, 08/10/2026): a IA emitiu `expresso_alvo="13 SALARIO"`
    (sem º) e o #80-AR, sem resolver o canônico, rebaixou o 13º para MANUAL —
    cujo form morreu 3× (LockTimeout) e o cálculo liquidou SEM o 13º. O
    resolvedor canônico tolera o indicador ordinal e o extenso."""
    from modules.expresso_verbas_canonicas import resolver_verba_expresso
    for q in ("13 SALARIO", "13 SALÁRIO", "13o SALARIO", "DECIMO TERCEIRO SALARIO",
              "13º SALARIO", "13º SALÁRIO"):
        assert resolver_verba_expresso(q) == "13º SALÁRIO", q
    from modules.json_normalizer import normalize_v2_json
    out = normalize_v2_json({
        "parametros_calculo": {"data_admissao": "20/06/2023", "data_demissao": "01/04/2026"},
        "verbas_principais": [{
            "id": "v06", "estrategia_preenchimento": "expresso_direto",
            "expresso_alvo": "13 SALARIO", "nome_pjecalc": "13 SALARIO",
            "parametros": {"caracteristica": "DECIMO_TERCEIRO_SALARIO",
                           "ocorrencia_pagamento": "DESLIGAMENTO",
                           "periodo_inicio": "01/01/2026", "periodo_fim": "06/05/2026"},
        }],
    })
    v = out["verbas_principais"][0]
    assert v["estrategia_preenchimento"] == "expresso_direto"
    assert v["expresso_alvo"] == "13º SALÁRIO"
    # #72 + #75: apuração nativa com janela deferida e período capado na demissão
    assert v["parametros"]["janela_ocorrencias_inicio"] == "01/01/2026"
    assert v["parametros"]["periodo_fim"] == "01/04/2026"


def test_inv173_he_de_domingo_importa_coluna_de_repousos():
    """#80-EG: HE 100% de domingo importada do cartão com descanso separado usa
    a coluna "Hs Ext Diárias em Repousos" (declarada na prévia), não "Hs EXT"
    (que fica zerada numa programação de 8h). Bot prefere a label declarada."""
    from modules.json_normalizer import normalize_v2_json
    base = {
        "parametros_calculo": {"data_admissao": "20/06/2023", "data_demissao": "01/04/2026"},
        "cartao_de_ponto": {"extras_domingos_separado": True,
                            "descanso": {"apurar_domingos_trabalhados": True}},
        "verbas_principais": [
            {"id": "v03", "estrategia_preenchimento": "expresso_direto",
             "expresso_alvo": "HORAS EXTRAS 100%", "nome_pjecalc": "HORAS EXTRAS 100%",
             "parametros": {"ocorrencia_pagamento": "MENSAL",
                            "periodo_inicio": "20/06/2023", "periodo_fim": "01/04/2026",
                            "formula_calculado": {"quantidade": {"tipo": "IMPORTADA_DO_CARTAO"}}}},
            {"id": "v02", "estrategia_preenchimento": "expresso_direto",
             "expresso_alvo": "HORAS EXTRAS 50%", "nome_pjecalc": "HORAS EXTRAS 50%",
             "parametros": {"ocorrencia_pagamento": "MENSAL",
                            "periodo_inicio": "20/06/2023", "periodo_fim": "01/04/2026",
                            "formula_calculado": {"quantidade": {"tipo": "IMPORTADA_DO_CARTAO"}}}},
        ],
    }
    out = normalize_v2_json(base)
    q = {v["id"]: v["parametros"]["formula_calculado"]["quantidade"] for v in out["verbas_principais"]}
    assert q["v03"]["tipo_cartao_ponto"] == "Hs Ext Diárias em Repousos"
    assert not q["v02"].get("tipo_cartao_ponto"), "HE 50% (dias úteis) continua em Hs EXT"
    # sem descanso separado, nada muda
    base2 = {**base, "cartao_de_ponto": {"extras_domingos_separado": False, "descanso": {}}}
    out2 = normalize_v2_json(base2)
    assert not out2["verbas_principais"][0]["parametros"]["formula_calculado"]["quantidade"].get("tipo_cartao_ponto")
    pw = PLAYWRIGHT_V2
    vq = pw.split("def _vincular_cartao_ponto_quantidade")[1].split("\n    def ")[0]
    assert 'preferir = "em Repousos"' in vq
    assert "preferir_label=val" in vq, "label declarada na prévia deve ter prioridade"
    assert "def _norm_ascii" in pw


def test_inv174_apuracao_do_cartao_click_nativo_e_espera_pelo_resultado():
    """#80-EG: o Apurar do cartão é a4j:commandButton — onclick-exec era inerte
    (nenhum POST no access log) e o networkidle voltava com o POST em voo; o
    bot navegava e matava a conversa (500 LockTimeout). Agora: click NATIVO +
    poll pela tabela `tabOcorrencias` (até 10 min) + re-click se ocioso +
    gate #80-H. E o #80-CX regera (Sobrescrever) quando a grade das férias tem
    ocorrência fora do período estreitado, antes de abortar por contagem."""
    pw = PLAYWRIGHT_V2
    ap = pw.split("def _clicar_apurar_e_verificar")[1].split("\n    def ")[0]
    assert "loc.click(force=True, timeout=8000)  # NATIVE" in ap
    assert "table[id$=':tabOcorrencias']" in ap and "_LIMITE_S = 600.0" in ap
    assert "re-click" in ap and '_aguardar_servidor_ocioso("pós-apuração do cartão (#80-EG)")' in ap
    assert "self._aguardar_ajax(120000)" not in ap, "espera cega de 120s removida"
    cx = pw.split("def _filtrar_ferias_por_periodo_aquisitivo")[1].split("\n    def ")[0]
    assert "casando pela lista AMPLA" in cx, "grade com PA anterior ao período estreitado deve casar pela lista ampla e zerar"
    assert "_regerar_ocorrencias_verbas(sobrescrever=True)" not in cx, "Regerar global antes do Liquidar reativa o 13º filtrado (#80-CM) e matou a conversa"
    assert "_ociosos >= 20" in ap, "re-click do Apurar só após ~80 s ocioso (duplicidade)"
    rg = pw.split("def _regerar_com_modal_confirmacao")[1].split("\n    def ")[0]
    assert "o Regerar pode NÃO ter rodado" in rg, "modal ausente nunca silencioso"
    assert "não marcado — Regerar sairá como MANTER" in rg
    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "EXCEÇÃO: pode estender até 90 dias" not in ext
    assert "`periodo_fim = data_demissao` — NUNCA a data projetada" in ext


def test_inv175_grade_stale_de_calculado_recebe_quantidade_e_pago_da_previa():
    """#80-EH (0000448-36, 09/10/2026): o Regerar pós-parâmetros não propagou a
    quantidade INFORMADA (24,5) nem o valor pago CALCULADO (histórico HORAS
    EXTRAS PAGAS) às ocorrências de HE 50%/100% — liquidaram R$ 0 com alertas
    "Quantidade alterada após a geração" / "quantidade igual a zero". Pós-
    Recentes, o bot lê a grade e, se Σqtd=0/Σpago=0, grava mês a mês o que a
    prévia declara (quantidade proporcional aos dias do mês; pago do histórico)."""
    pw = PLAYWRIGHT_V2
    assert "def _garantir_ocorrencias_principal_calculado" in pw
    sec = pw.split("def _garantir_ocorrencias_principal_calculado")[1].split("\n    def ")[0]
    assert "':termoQuant'" in sec and ":valorPago" in sec
    assert "soma_q == 0" in sec and "soma_p == 0" in sec, "só age com a grade stale"
    assert "_frac_mes" in sec, "quantidade proporcional aos dias do mês no período"
    assert "self._ocorrencias_editadas = True" in sec
    assert "IMPORTADA_DO_CARTAO com grade ZERADA" in sec, "cartão zerado nunca é adivinhado"
    pos = pw.split("def fase_pos_recentes_correcoes")[1].split("\n    def ")[0]
    assert "self._garantir_ocorrencias_principal_calculado(v)" in pos



def _hist_ei(nome, ini="01/2023", fim="12/2024"):
    return {"nome": nome, "incidencias": {"fgts": True, "cs_inss": True},
            "competencia_inicial": ini, "competencia_final": fim}


def test_inv176_incidencias_do_historico_cs_nunca_fgts_conforme_sentenca():
    """#80-EI (10/11/2026): CS/INSS do histórico só com ordem expressa (a JT não
    executa contribuição sobre os salários do contrato); FGTS do histórico só se
    a sentença manda apurar o FGTS do contrato, sem dupla incidência."""
    import sys
    sys.path.insert(0, str(REPO_ROOT))
    from modules.json_normalizer import normalize_v2_json as n

    # sem sinal de FGTS do contrato: tudo falso
    d = n({"historico_salarial": [_hist_ei("SALARIO BASE")], "fgts": {}},
          sentenca_texto="Condeno ao FGTS + 40% sobre as verbas deferidas.")
    assert d["historico_salarial"][0]["incidencias"] == {"fgts": False, "cs_inss": False}

    # FGTS do contrato (extrato a deduzir): salário real marcado, referência e duplicata não
    d = n({"historico_salarial": [_hist_ei("ÚLTIMA REMUNERAÇÃO"), _hist_ei("SALARIO BASE"),
                                  _hist_ei("PISO CATEGORIA"), _hist_ei("COMISSOES")],
           "fgts": {"saldos_a_deduzir": [{"data": "01/01/2025", "valor_brl": 1}]}})
    inc = {h["nome"]: h["incidencias"] for h in d["historico_salarial"]}
    assert inc["PISO CATEGORIA"]["fgts"] is False
    assert [inc["ÚLTIMA REMUNERAÇÃO"]["fgts"], inc["SALARIO BASE"]["fgts"]].count(True) == 1
    assert inc["COMISSOES"]["fgts"] is True
    assert all(v["cs_inss"] is False for v in inc.values())

    # CS expressa na sentença preserva cs_inss
    d = n({"historico_salarial": [_hist_ei("SALARIO BASE")], "fgts": {}},
          sentenca_texto="Determino o recolhimento das contribuições previdenciárias sobre os salários pagos durante todo o contrato.")
    assert d["historico_salarial"][0]["incidencias"]["cs_inss"] is True

    prompt = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "INCIDÊNCIAS DO HISTÓRICO SALARIAL — INVARIANTE PERMANENTE" in prompt


def test_inv176b_ultima_remuneracao_nunca_incide_cs_nem_fgts():
    """#80-EI: histórico 'ÚLTIMA REMUNERAÇÃO' nunca marca CS/FGTS (mesmo com
    sinal de FGTS do contrato e CS expressa); o bot desmarca o default."""
    from modules.json_normalizer import normalize_v2_json
    d = {"fgts": {"incide_sobre_historico_contrato": True},
         "historico_salarial": [
             {"nome": "ÚLTIMA REMUNERAÇÃO", "tipo_valor": "INFORMADO", "valor_brl": 3900,
              "competencia_inicial": "10/2025", "competencia_final": "04/2027",
              "incidencias": {"fgts": True, "cs_inss": True}},
             {"nome": "SALARIO", "tipo_valor": "INFORMADO", "valor_brl": 3900,
              "competencia_inicial": "10/2025", "competencia_final": "04/2027",
              "incidencias": {"fgts": True, "cs_inss": True}}]}
    out = normalize_v2_json(d, sentenca_texto="Incide contribuição previdenciária sobre os salários pagos.")
    u = out["historico_salarial"][0]["incidencias"]
    assert u == {"fgts": False, "cs_inss": False}
    import pathlib
    src = pathlib.Path("modules/playwright_v2.py").read_text()
    assert "_desmarcar_incidencias_default_historico" in src


# ─── INV-177: período da verba = limites da condenação (#80-EJ, 0001484-16) ──


_DISP_0001484 = (
    "FUNDAMENTAÇÃO ... Improcedem os pedidos de férias e décimo terceiro.\n"
    "DISPOSITIVO\nDiante do exposto, decide:\n"
    "d) condenar a reclamada a: 1) pagar as comissões, com os reflexos em "
    "diferenças de férias com o terço constitucional, décimo terceiro salário, "
    "depósitos do FGTS; 3) reconhecer a rescisão indireta, com extinção em "
    "03/12/2026, e pagar o saldo de salário, o aviso prévio indenizado, o "
    "décimo terceiro salário proporcional de 2026 e as férias dos períodos "
    "aquisitivos 2025/2026, na forma integral, e 2026/2027, na forma "
    "proporcional, com o terço constitucional;\n"
    "e) julgar improcedentes os pedidos de pagamento de férias e de décimo "
    "terceiro salário enquanto parcelas principais;\n"
)


def _previa_0001484():
    pc = {"estado_uf": "CE", "municipio": "FORTALEZA", "data_admissao": "01/06/2016",
          "data_demissao": "03/12/2026", "data_ajuizamento": "18/09/2026",
          "data_inicio_calculo": "18/09/2021", "data_termino_calculo": "01/02/2027"}
    pas = []
    for a in range(2016, 2027):
        fim = f"31/05/{a + 1}" if a < 2026 else "03/12/2026"
        sit = "GOZADAS" if a < 2025 else "INDENIZADAS"
        gozo = ({"data_inicio": f"04/08/{a + 1}", "data_fim": f"02/09/{a + 1}", "dobra": False}
                if 2020 <= a < 2025 else None)
        pas.append({"periodo_aquisitivo_inicio": f"01/06/{a}", "periodo_aquisitivo_fim": fim,
                    "situacao": sit, "deferido": a >= 2021, "prazo_dias": 30, "gozo_1": gozo})
    return {"parametros_calculo": pc, "ferias": {"periodos": pas}, "verbas_principais": [
        {"id": "v13", "nome_pjecalc": "13º SALÁRIO", "parametros": {
            "caracteristica": "DECIMO_TERCEIRO_SALARIO", "ocorrencia_pagamento": "DEZEMBRO",
            "periodo_inicio": "18/09/2021", "periodo_fim": "03/12/2026"}},
        {"id": "vf", "nome_pjecalc": "FÉRIAS + 1/3", "parametros": {
            "caracteristica": "FERIAS", "ocorrencia_pagamento": "PERIODO_AQUISITIVO",
            "periodo_inicio": "18/09/2021", "periodo_fim": "03/12/2026"}},
    ]}


def test_inv177_periodo_da_verba_limitado_a_condenacao():
    """#80-EJ (0001484-16, 04/12/2026): o dispositivo condenou só o 13º
    proporcional de 2026 e as férias 2025/26 + 2026/27; anos anteriores só com
    diferenças REFLEXAS (comissões). A IA manteve 13º 2021→2026 e deferido=true
    nos PAs gozados → R$ 14,2 mil a maior. Regra do usuário: período da verba =
    limites da condenação, observadas as particularidades (férias filtram pela
    DATA DA OCORRÊNCIA, não pelo início do PA)."""
    from modules.json_normalizer import normalize_v2_json
    out = normalize_v2_json(_previa_0001484(), sentenca_texto=_DISP_0001484)
    v13, vf = out["verbas_principais"]
    p13 = v13["parametros"]
    assert p13["periodo_inicio"] == "01/01/2026" and p13["periodo_fim"] == "03/12/2026"
    assert p13["ocorrencia_pagamento"] == "DEZEMBRO"
    assert p13["janela_ocorrencias_inicio"] == "01/01/2026"  # salvaguarda pré-Liquidar
    defer = {pa["periodo_aquisitivo_inicio"][-4:]: pa["deferido"] for pa in out["ferias"]["periodos"]}
    assert defer["2025"] is True and defer["2026"] is True
    assert not any(defer[str(a)] for a in range(2016, 2025))
    # Férias: início = dia seguinte ao último GOZO não deferido (04/08/2025),
    # NÃO o início do PA deferido (01/06/2025 deixaria o PA 2024/25 dentro).
    assert vf["parametros"]["periodo_inicio"] == "05/08/2025"

    # Sem texto da sentença: nada de adivinhação — 13º/férias intocados.
    out2 = normalize_v2_json(_previa_0001484())
    assert out2["verbas_principais"][0]["parametros"]["periodo_inicio"] == "18/09/2021"

    # 13º com OUTRA condenação principal além do proporcional → não estreita.
    disp_amb = _DISP_0001484.replace(
        "o décimo terceiro salário proporcional de 2026",
        "o décimo terceiro salário de 2025 e o décimo terceiro salário proporcional de 2026")
    out3 = normalize_v2_json(_previa_0001484(), sentenca_texto=disp_amb)
    assert out3["verbas_principais"][0]["parametros"]["periodo_inicio"] == "18/09/2021"

    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "PERÍODO DA VERBA = LIMITES DA CONDENAÇÃO PRINCIPAL" in ext
    assert "DIFERENÇAS REFLEXAS NÃO ALARGAM O PERÍODO" in ext


# ─── INV-178: marco prescricional fixado na sentença (#80-EK, 0001484-16) ────


def test_inv178_marco_prescricional_da_sentenca_desmarca_quinquenal():
    """#80-EK: a sentença somou os 141 dias da Lei 14.010/2020 e fixou o marco
    em 30/04/2021 (quinquênio = 18/09/2021). Com o checkbox quinquenal o
    PJE-Calc impõe ajuizamento − 5 anos e o #78 capava tudo → 4,5 meses de
    comissões perdidos. Com sinal da sentença: quinquenal=false + Data Inicial
    = marco. Sem sinal, o #78 continua capando (a IA também erra datas)."""
    from modules.json_normalizer import normalize_v2_json

    def _prev():
        return {"parametros_calculo": {
            "estado_uf": "CE", "municipio": "X", "data_admissao": "01/06/2016",
            "data_demissao": "03/12/2026", "data_ajuizamento": "18/09/2026",
            "data_inicio_calculo": "30/04/2021", "data_termino_calculo": "01/02/2027",
            "prescricao_quinquenal": True, "prescricao_fgts": True},
            "verbas_principais": [{"id": "v", "nome_pjecalc": "COMISSÃO", "parametros": {
                "caracteristica": "COMUM", "ocorrencia_pagamento": "MENSAL",
                "periodo_inicio": "30/04/2021", "periodo_fim": "03/12/2026"}}]}

    sent = ("PRESCRIÇÃO ... a Lei nº 14.010/2020 suspendeu os prazos prescricionais "
            "... Assim, o marco prescricional não é 18/09/2021, mas 30/04/2021, "
            "estando fulminadas as pretensões de exigibilidade anterior a essa data.")
    out = normalize_v2_json(_prev(), sentenca_texto=sent)
    pc = out["parametros_calculo"]
    assert pc["prescricao_quinquenal"] is False
    assert pc["data_inicio_calculo"] == "30/04/2021"
    assert out["verbas_principais"][0]["parametros"]["periodo_inicio"] == "30/04/2021"
    # #80-EP: o checkbox do FGTS faria o mesmo corte (18/09/2021) nos depósitos
    assert pc["prescricao_fgts"] is False

    # #80-EP: prévia já normalizada (quinquenal false, FGTS ainda true) é corrigida
    _p3 = _prev()
    _p3["parametros_calculo"].update(prescricao_quinquenal=False, prescricao_fgts=True)
    out3 = normalize_v2_json(_p3, sentenca_texto=sent)
    assert out3["parametros_calculo"]["prescricao_fgts"] is False

    # sem a data perto de "prescri" na sentença → #78 capa no quinquênio
    out2 = normalize_v2_json(_prev(), sentenca_texto="Sentença sem marco próprio.")
    assert out2["parametros_calculo"]["prescricao_quinquenal"] is True
    assert out2["parametros_calculo"]["prescricao_fgts"] is True
    assert out2["parametros_calculo"]["data_inicio_calculo"] == "18/09/2021"
    assert out2["verbas_principais"][0]["parametros"]["periodo_inicio"] == "18/09/2021"

    ext = (REPO_ROOT / "modules" / "extraction_v2.py").read_text(encoding="utf-8")
    assert "MARCO PRESCRICIONAL FIXADO PELA SENTENÇA" in ext
    assert "prescricao_fgts = false" in ext


def test_inv179_gozo_ferias_verificado_e_save_recusado_nao_silencioso():
    """#80-EL (0001484-16, 04/12/2026): o início do gozo do PA 2022/23 não
    fixou (o DOM manteve o default 02/05/2024 > fim 31/10/2023), o save da aba
    Férias foi RECUSADO e a fase seguia "concluída" — a aba inteira ficou com
    os gozos default e a verba gerou a ocorrência do PA 2024/25 (R$ 2.209,13
    a maior). Gozo escrito tem de ser CONFERIDO no DOM; recusa do save tem de
    gerar retry ×3 e, no fim, pendência explícita."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 40000]
    assert "_escrever_gozo_verificado(" in corpo, (
        "REGRESSÃO #80-EL: gozo voltou a ser escrito sem verificação")
    assert "_mensagens_recusa_ferias()" in corpo and "range(1, 4)" in corpo, (
        "REGRESSÃO #80-EL: save das Férias sem leitura da recusa / retry ×3")
    assert "_pendencias_ferias_save" in corpo and "ferias_save_recusado" in src, (
        "REGRESSÃO #80-EL: save recusado voltou a ser silencioso")
    assert "fallback fill+Tab NÃO confirmou" in src, (
        "REGRESSÃO #80-EL: fallback de data volta a logar ✓ sem conferir")

    # ── fluxo com página stub: 1ª escrita do início é revertida pelo A4J ──
    pytest.importorskip("pydantic")
    pw = pytest.importorskip("modules.playwright_v2")
    Bot = pw.PlaywrightAutomatorV2

    vals = {"g6InputDate": "02/05/2024", "f6InputDate": "31/05/2024"}

    class _Loc:
        def __init__(self, key):
            self.k, self.buf = key, None
        def count(self):
            return 1 if self.k else 0
        @property
        def first(self):
            return self
        def input_value(self, timeout=None):
            return vals[self.k]
        def click(self, timeout=None):
            pass
        def press(self, key):
            if key == "Tab" and self.buf is not None:
                vals[self.k] = self.buf
        def press_sequentially(self, v, delay=None):
            self.buf = v

    class _Page:
        def locator(self, sel):
            return _Loc(next((k for k in vals if k in sel), None))
        def wait_for_timeout(self, ms):
            pass

    bot = Bot.__new__(Bot)
    logs = []
    bot.log = logs.append
    bot._page = _Page()
    bot._aguardar_ajax = lambda *a, **k: None
    chamadas = []

    def _preencher_revertido(dom_id, valor, obrigatorio=True):
        chamadas.append(dom_id)
        if dom_id.startswith("g"):
            return  # re-render A4J restaura o default (caso real)
        vals[dom_id] = valor
    bot._preencher = _preencher_revertido

    ok = bot._escrever_gozo_verificado("g6InputDate", "f6InputDate",
                                       "02/10/2023", "31/10/2023", rotulo="7")
    assert ok, logs
    assert vals == {"g6InputDate": "02/10/2023", "f6InputDate": "31/10/2023"}
    assert any("#80-EL" in m and "tentativa 2" in m for m in logs), logs

    # nunca fixa → False + 🛑
    vals.update({"g6InputDate": "02/05/2024"})
    _Loc.press_sequentially = lambda self, v, delay=None: None
    assert bot._escrever_gozo_verificado("g6InputDate", "f6InputDate",
                                         "01/01/2023", "31/10/2023", rotulo="7") is False
    assert any("🛑 #80-EL" in m for m in logs)


def test_inv180_gate_ferias_casa_pa_pelo_inicio():
    """#80-EM (0001484-16, 05/12/2026): o fim do PA PROPORCIONAL é estendido
    pela projeção do aviso (declarado 03/12/2026, apurado 01/02/2027 = 60 dias
    > 45) e o gate pós-PJC mandava ZERAR a ocorrência DEFERIDA (R$ 1.472,75).
    O início do PA (derivado da admissão) não se desloca — casar também por ele."""
    src = PLAYWRIGHT_V2
    ini = src.find("#80-CT: casar por PERÍODO AQUISITIVO")
    bloco = src[ini:ini + 4000]
    assert "#80-EM" in bloco and 'o["pa_ini"] - i' in bloco, (
        "REGRESSÃO #80-EM: gate de férias voltou a casar só pelo FIM do PA")
    assert 'o["pa_fim"] - f' in bloco and "<= 45" in bloco, (
        "REGRESSÃO #80-CT: casamento pelo fim do PA (tolerância 45) removido")


def test_inv181_reflexo_de_principal_com_sobre_no_nome_nao_duplica():
    """#80-EN (0001484-16, 05/12/2026): principal renomeada "DIFERENÇA DE
    ADICIONAL DE PERICULOSIDADE 30% SOBRE COMISSÕES" (Expresso adaptado de
    ADICIONAL DE PERICULOSIDADE 30%). O prefixo do reflexo era cortado no
    ÚLTIMO " SOBRE " → candidato sem sentido → reflexo deferido como Manual;
    o #80-BK depois ativou o checkbox (rótulo já renomeado) e o Manual foi
    criado ASSIM MESMO → Férias/13º/Aviso sobre a diferença ×2 no PJC."""
    src = PLAYWRIGHT_V2
    i = src.find("def _configurar_reflexo")
    corpo = src[i:i + 9000]
    assert "#80-EN" in corpo and '_AU.endswith(_suf)' in corpo, (
        "REGRESSÃO #80-EN: prefixo do reflexo voltou a ser cortado só no último ' SOBRE '")
    assert "_reflexos_checkbox_ativos" in src[src.find("def _verificar_reflexos_pos_save"):], (
        "REGRESSÃO #80-EN: #80-BK deixou de registrar os reflexos ativos por checkbox")
    j = src.find("criando {len(_manuais_deferidos)}")
    assert "_reflexos_checkbox_ativos" in src[j - 2500:j], (
        "REGRESSÃO #80-EN: Manual deferido volta a recriar reflexo já ativo (duplica)")

    # o prefixo correto reconstrói o rótulo do painel (nome ORIGINAL do Expresso)
    alvo = "FÉRIAS + 1/3 SOBRE DIFERENÇA DE ADICIONAL DE PERICULOSIDADE 30% SOBRE COMISSÕES"
    nome = "DIFERENÇA DE ADICIONAL DE PERICULOSIDADE 30% SOBRE COMISSÕES"
    suf = f" SOBRE {nome.upper()}"
    assert alvo.upper().endswith(suf)
    assert alvo[: len(alvo) - len(suf)] + " SOBRE ADICIONAL DE PERICULOSIDADE 30%" == \
        "FÉRIAS + 1/3 SOBRE ADICIONAL DE PERICULOSIDADE 30%"


def test_inv182_exclusoes_e_proporcionalidade_aplicadas_nos_dois_sentidos():
    """#80-EO (0001484-16, 05/12/2026): o bot só MARCAVA Proporcionalizar e
    Exclusões. SALDO (Expresso nasce com Proporcionalizar marcado) saiu
    R$ 49,63 em vez de R$ 496,30; COMISSÃO teve os meses de gozo cortados com
    a prévia mostrando as exclusões desmarcadas. A prévia nasce com o padrão
    do PJE-Calc (TBVERBA) e o bot aplica nos dois sentidos."""
    pytest.importorskip("pydantic")
    from modules.json_normalizer import normalize_v2_json

    def verba(nome, alvo, estr="expresso_direto", exc=None):
        return {"nome_pjecalc": nome, "expresso_alvo": alvo,
                "estrategia_preenchimento": estr,
                "parametros": {"tipo": "PRINCIPAL", "exclusoes": exc or {}}}

    data = {"verbas_principais": [
        verba("COMISSÃO", "COMISSÃO"),
        verba("DIFERENÇA DE ADICIONAL DE PERICULOSIDADE 30% SOBRE COMISSÕES",
              "ADICIONAL DE PERICULOSIDADE 30%", "expresso_adaptado"),
        verba("SALDO DE SALÁRIO", "SALDO DE SALÁRIO"),
        verba("AVISO PRÉVIO", "AVISO PRÉVIO"),
        verba("VERBA MANUAL X", None, "manual"),
        verba("HORAS EXTRAS 50%", "HORAS EXTRAS 50%",
              exc={"faltas_nao_justificadas": True}),
    ]}
    n = normalize_v2_json(data)
    ex = [v["parametros"]["exclusoes"] for v in n["verbas_principais"]]
    t = lambda e: (bool(e.get("faltas_justificadas")), bool(e.get("faltas_nao_justificadas")),
                   bool(e.get("ferias_gozadas")))
    assert t(ex[0]) == (True, True, True)
    assert t(ex[1]) == (False, True, True)
    assert t(ex[2]) == (False, True, True)
    assert t(ex[3]) == (False, False, False)
    assert not any(ex[4].get(k) for k in ("faltas_justificadas", "faltas_nao_justificadas", "ferias_gozadas"))
    assert ex[5].get("faltas_nao_justificadas") is True and not ex[5].get("ferias_gozadas"), (
        "escolha explícita da IA não pode ser sobrescrita pelo padrão")
    assert all(e.get("padrao_pjecalc_aplicado") for e in ex)
    # revisor desmarca → re-normalização da execução NÃO remarca
    n["verbas_principais"][0]["parametros"]["exclusoes"]["ferias_gozadas"] = False
    n2 = normalize_v2_json(n)
    assert n2["verbas_principais"][0]["parametros"]["exclusoes"]["ferias_gozadas"] is False

    src = PLAYWRIGHT_V2
    assert '"aplicarProporcionalidadeAoValorDevido",\n                    bool(' in src, (
        "REGRESSÃO #80-EO: Proporcionalizar voltou a ser só marcado (nunca desmarcado)")
    for cid in ("excluirFaltaJustificada", "excluirFaltaNaoJustificada", "excluirFeriasGozadas"):
        assert f'("{cid}",' in src, f"REGRESSÃO #80-EO: {cid} não é aplicado pelo bot"
    assert '"dobraValorDevido"' in src and '"dobrarValorDevido"' not in src, (
        "REGRESSÃO #80-EO: voltou o id inexistente dobrarValorDevido")


def test_inv183_desmarcar_cs_historico_default_verificado():
    """#80-EQ (0001484-16, 05/12/2026): o form de Alteração do 'ÚLTIMA
    REMUNERAÇÃO' era aberto por link.click() JS sem espera — em 6/8 execuções
    não abriu ("Botão não encontrado: salvar") e o PJC saiu com
    incidenciaINSS=true (alerta da CS). Agora: linha pela célula exata, click
    nativo, espera do checkbox inss, save verificado, retry ×3, pendência."""
    src = (REPO_ROOT / "modules" / "playwright_v2.py").read_text(encoding="utf-8")
    i = src.find("def _desmarcar_incidencias_default_historico(")
    j = src.find("def _editar_default_historico_para_cs(", i)
    corpo = src[i:j]
    assert "#80-EQ" in corpo
    assert ":alterarHistorico']" in corpo           # link da listagem, não layout TR
    assert "strip(td.textContent) === alvo" in corpo  # célula exata
    assert ".click(force=True)" in corpo              # click nativo
    assert "link.click()" not in corpo                # nunca JS click
    assert "wait_for_selector" in corpo and ":inss']" in corpo
    assert "for tent in range(1, 4)" in corpo
    assert "_aguardar_servidor_ocioso" in corpo
    assert "_pendencias_historico_default" in corpo
    assert 'res["historico_default_com_cs"]' in src


def test_inv184_ferias_pagina_morta_refaz_a_fase():
    """#80-ES (0001484-16, 06/12/2026): o A4J da situação devolveu 500 ("row
    is unavailable") na 5ª linha — 5 POSTs em 1s, todos de linhas que JÁ
    estavam em GOZADAS. A fase seguiu editando a página de erro ("campo não
    localizado" ×5, gozo "não fixou", "botão Salvar não encontrado") e a aba
    ficou com a sugestão default. Além disso o 'Regerar Férias' só abria o
    jConfirm, nunca confirmado."""
    src = PLAYWRIGHT_V2
    ini = src.find("def fase_ferias")
    corpo = src[ini:ini + 45000]
    assert "já = {p.situacao}" in corpo and "expect_response(" in corpo, (
        "REGRESSÃO #80-ES: situação voltou a ser re-selecionada sem necessidade / sem esperar o A4J")
    assert "raise FeriasPaginaMortaError(" in corpo, (
        "REGRESSÃO #80-ES: página morta no meio da edição voltou a ser ignorada")
    assert "_tabela_populada" in corpo and "#popup_ok" in corpo, (
        "REGRESSÃO #80-ES: Regerar Férias sem confirmar o jConfirm / com a tabela já populada")
    assert "self._ferias_com_recuperacao," in src, (
        "REGRESSÃO #80-ES: a fase voltou a ser chamada sem a recuperação")

    pytest.importorskip("pydantic")
    pw = pytest.importorskip("modules.playwright_v2")
    Bot = pw.PlaywrightAutomatorV2

    class Stub:
        def __init__(self, falhas):
            self.falhas, self.chamadas, self.reaberturas, self.logs = falhas, 0, 0, []
        log = lambda self, m: self.logs.append(m)
        _aguardar_servidor_ocioso = lambda self, *a, **k: None
        def _fechar_e_reabrir_calculo(self, *a, **k):
            self.reaberturas += 1
        def fase_ferias(self):
            self.chamadas += 1
            if self.chamadas <= self.falhas:
                raise pw.FeriasPaginaMortaError("sem campos")

    ok = Stub(falhas=1)
    Bot._ferias_com_recuperacao(ok)
    assert ok.chamadas == 2 and ok.reaberturas == 1 and not hasattr(ok, "_pendencias_ferias_save")
    ruim = Stub(falhas=9)
    Bot._ferias_com_recuperacao(ruim)
    assert ruim.chamadas == 3 and ruim._pendencias_ferias_save, (
        "REGRESSÃO #80-ES: esgotadas as tentativas, tem de virar pendência")


def test_inv185_menus_do_reflexo_selecionados_pelo_rotulo():
    """#80-ET (0001484-16, 06/12/2026): "Período da Média" e "Tratamento da
    Fração de Mês" do reflexo são <h:selectOneMenu> SEM id (verba-calculo.xhtml).
    O bot procurava radios (`id*='FracaoDeMes'`), não achava e PULAVA em
    silêncio: a prévia dizia INTEGRALIZAR e o PJC saía MANTER (reflexos das
    comissões lendo o mês cortado pelo gozo: férias R$ 0–414 em vez de
    R$ 2.666,67). Agora: select localizado pelo rótulo, valor relido no DOM,
    ausência/erro vira falha logada."""
    pw = PLAYWRIGHT_V2
    assert "def _selecionar_menu_por_rotulo" in pw
    h = pw.split("def _selecionar_menu_por_rotulo")[1].split("\n    def ")[0]
    assert "following::select[1]" in h and "selectedOptions" in h
    assert "return False" in h
    ov = pw.split("def _aplicar_override_reflexo_checkbox")[1].split("\n    def ")[0]
    assert '_selecionar_menu_por_rotulo("Tratamento da Fração de Mês", tf)' in ov
    assert '_selecionar_menu_por_rotulo("Período da Média", str(pm))' in ov
    assert "id*='FracaoDeMes'" not in ov and "id*='periodoMediaReflexo'" not in ov
    xhtml = (REPO_ROOT / "pjecalc-dist/tomcat/webapps/pjecalc/pages/calculo/verba/verba-calculo.xhtml").read_text(encoding="iso-8859-1")
    assert 'selectOneMenu value="#{registro.tratamentoDaFracaoDeMesDoReflexo}"' in xhtml
    assert 'label value="Tratamento da Fração de Mês"' in xhtml.replace("outputLabel", "label")
