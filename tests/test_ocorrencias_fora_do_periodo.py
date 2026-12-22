"""Ocorrências × período da verba (bloqueio da liquidação em 93%, 21/12/2026).

O PJE-Calc recusa liquidar quando há ocorrência ATIVA fora do período gravado
("Todas as ocorrências da verba X devem estar contidas no período …"). A grade
ficava a do contrato inteiro porque o Regerar não rodava — e o registro dizia ✓.
Etapa A: conferir e regerar depois dos parâmetros. Etapa B: barreira antes de
liquidar. Etapa C: reparo pela mensagem, uma única liquidação a mais.
"""
import calendar
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

pw = pytest.importorskip("modules.playwright_v2")
PW_SRC = (Path(__file__).resolve().parent.parent / "modules" / "playwright_v2.py").read_text(encoding="utf-8")


def _verba(nome, ini, fim, valor="CALCULADO", ocorr="MENSAL", carac="COMUM", janela=None, ativas=None):
    return NS(nome_pjecalc=nome, expresso_alvo=nome, ocorrencias_override=None, reflexos=[],
              parametros=NS(valor=NS(value=valor), ocorrencia_pagamento=NS(value=ocorr), caracteristica=carac,
                            periodo_inicio=ini, periodo_fim=fim, janela_ocorrencias_inicio=janela,
                            janela_ocorrencias_fim=None, competencias_ativas=ativas))


def _meses(ini, fim):
    """Linhas mensais de ini a fim (dd/mm/aaaa), com as pontas ajustadas — a
    grade que o PJE-Calc gera para esse período."""
    d1, m1, a1 = map(int, ini.split("/")); d2, m2, a2 = map(int, fim.split("/"))
    out = []
    for k in range(a1 * 12 + m1 - 1, a2 * 12 + m2):
        a, m = k // 12, k % 12 + 1
        pi = d1 if (a, m) == (a1, m1) else 1
        pf = d2 if (a, m) == (a2, m2) else calendar.monthrange(a, m)[1]
        out.append((f"{pi:02d}/{m:02d}/{a}", f"{pf:02d}/{m:02d}/{a}"))
    return out


class _Grade:
    """Grade falsa: desativar só vale depois do Salvar (e pode falhar N vezes)."""

    def __init__(self, linhas, falhas=0):
        self.bean = [{"idx": i, "dataInicial": a, "dataFinal": b, "valor": "", "pago": "0,00", "ativo": True}
                     for i, (a, b) in enumerate(linhas)]
        self.tela, self.saves, self.falhas = set(), 0, falhas

    def salvar(self):
        self.saves += 1
        if self.saves > self.falhas:
            for i in self.tela:
                self.bean[i]["ativo"] = False
        self.tela = set()

    def ativas(self):
        return [r["dataInicial"][3:] for r in self.bean if r["ativo"]]


def _bot(grades: dict, verbas: list, calculo=("01/01/2020", "31/12/2024")):
    bot = object.__new__(pw.PlaywrightAutomatorV2)
    bot.logs, bot.acoes, atual = [], [], {}
    bot.log = bot.logs.append
    bot._page = NS(wait_for_timeout=lambda ms: None)
    bot.previa = NS(verbas_principais=verbas, parametros_calculo=NS(
        data_inicio_calculo=calculo[0], data_termino_calculo=calculo[1], data_demissao=calculo[1]))

    def abrir(v):
        atual["g"] = grades[v.nome_pjecalc]
        return True
    bot._abrir_ocorrencias_da_verba = abrir
    bot._ler_ocorrencias_da_grade = lambda: [dict(r) for r in atual["g"].bean]
    bot._zerar_ocorrencia = lambda idx: atual["g"].tela.add(idx)
    bot._clicar_salvar_flex = lambda *a, **k: atual["g"].salvar()
    bot._aguardar_operacao_sucesso = lambda **k: True
    bot._aguardar_ajax = bot._aguardar_servidor_ocioso = lambda *a, **k: None
    bot._navegar_menu = bot._navegar_menu_via_click = lambda *a, **k: True
    bot._fechar_e_reabrir_calculo = lambda ctx="": bot.acoes.append("reabrir") or True
    return bot


def _so_o_geral(bot):
    """Regerar de todas as verbas, em Manter — nada de Sobrescrever global."""
    chamadas = []

    def regerar(sobrescrever=False, somente=None, **k):
        assert sobrescrever is False and somente is None
        chamadas.append(1)
        return True
    bot._regerar_com_modal_confirmacao = regerar
    return chamadas


def _pend(bot):
    return [(p["verba"], p["competencia"]) for p in getattr(bot, "_pendencias_ocorrencias", [])]


# 1
def test_grade_do_contrato_inteiro_fica_so_com_o_periodo():
    v = _verba("INSALUBRIDADE", "01/03/2023", "31/10/2023")
    g = _Grade(_meses("01/01/2020", "31/12/2024"))
    bot = _bot({v.nome_pjecalc: g}, [v])
    assert bot._barreira_periodo_ocorrencias(v) is True
    assert g.ativas() == [f"{m:02d}/2023" for m in range(3, 11)]
    assert bot._filtros_escopo_salvaram is True
    # a grade era a antiga: o revisor é avisado de conferir os meses que ficaram
    assert _pend(bot) == [("INSALUBRIDADE", "—")] and "desativadas" in bot._pendencias_ocorrencias[0]["motivo"]


# 2
def test_grade_correta_nao_grava_nada():
    v = _verba("INSALUBRIDADE", "01/03/2023", "31/10/2023")
    g = _Grade(_meses("01/03/2023", "31/10/2023"))
    bot = _bot({v.nome_pjecalc: g}, [v])
    chamadas = _so_o_geral(bot)
    assert bot._conferir_grades_apos_parametros() is True and len(chamadas) == 1
    assert bot._barreira_periodo_ocorrencias(v) is True
    assert g.saves == 0 and bot.acoes == [] and not getattr(bot, "_filtros_escopo_salvaram", False)


# 3
def test_complementares_com_troca_no_meio_do_mes():
    a = _verba("INSALUBRIDADE 40%", "01/03/2023", "07/06/2023")
    b = _verba("INSALUBRIDADE 20%", "08/06/2023", "31/12/2023")
    velha = _meses("01/03/2023", "31/12/2023")  # Expresso: junho inteiro nas duas
    ga, gb = _Grade(velha), _Grade(velha)
    bot = _bot({a.nome_pjecalc: ga, b.nome_pjecalc: gb}, [a, b])
    assert bot._barreira_periodo_ocorrencias(a) is False
    assert bot._barreira_periodo_ocorrencias(b) is False
    assert "06/2023" in ga.ativas() and "06/2023" in gb.ativas()  # nunca desativada
    assert ga.ativas() == ["03/2023", "04/2023", "05/2023", "06/2023"]
    assert _pend(bot) == [("INSALUBRIDADE 40%", "06/2023"), ("INSALUBRIDADE 40%", "—"),
                          ("INSALUBRIDADE 20%", "06/2023"), ("INSALUBRIDADE 20%", "—")]
    # grade refeita: 7 dias numa, 23 na outra, sem pendência
    ga, gb = _Grade(_meses("01/03/2023", "07/06/2023")), _Grade(_meses("08/06/2023", "31/12/2023"))
    bot = _bot({a.nome_pjecalc: ga, b.nome_pjecalc: gb}, [a, b])
    assert bot._barreira_periodo_ocorrencias(a) and bot._barreira_periodo_ocorrencias(b)
    assert ga.saves == gb.saves == 0 and _pend(bot) == []


# 4
def test_pontas_no_meio_do_mes_permanecem_ativas():
    v = _verba("NOTURNO", "11/02/2022", "19/09/2022")
    g = _Grade(_meses("11/02/2022", "19/09/2022"))
    bot = _bot({v.nome_pjecalc: g}, [v])
    assert bot._barreira_periodo_ocorrencias(v) is True
    assert g.saves == 0 and len(g.ativas()) == 8


# 5
def test_mes_do_periodo_sem_linha_vira_pendencia():
    v = _verba("PRÊMIO", "01/01/2024", "30/04/2024")
    g = _Grade([x for x in _meses("01/01/2024", "30/04/2024") if "/03/" not in x[0]])
    bot = _bot({v.nome_pjecalc: g}, [v])
    assert bot._barreira_periodo_ocorrencias(v) is False
    assert _pend(bot) == [("PRÊMIO", "03/2024")]
    assert bot._pendencias_ocorrencias[0]["tipo"] == "periodo"


# 6
def test_gravacao_que_nao_fixa_e_repetida_e_so_depois_confirmada():
    v = _verba("PRÊMIO", "01/01/2024", "30/04/2024")
    g = _Grade(_meses("01/01/2024", "31/12/2024"), falhas=1)
    bot = _bot({v.nome_pjecalc: g}, [v])
    assert bot._barreira_periodo_ocorrencias(v) is True
    assert g.saves == 2 and len(g.ativas()) == 4
    g = _Grade(_meses("01/01/2024", "31/12/2024"), falhas=99)
    bot = _bot({v.nome_pjecalc: g}, [v])
    assert bot._barreira_periodo_ocorrencias(v) is False
    assert g.saves == 3 and _pend(bot) == [("PRÊMIO", "—")]


# 7 — Regerar: sucesso só com a resposta do servidor
class _Ctx:
    def __init__(self, value=None, erro=None):
        self.value, self.erro = value, erro

    def __enter__(self):
        return self

    def __exit__(self, tipo, *a):
        if tipo is None and self.erro:
            raise self.erro


class _PaginaRegerar:
    def __init__(self, marcadas=3, modal=True, envia=True, corpo="", responde=True):
        self.marcadas, self.modal, self.envia, self.corpo, self.responde = marcadas, modal, envia, corpo, responde
        self.cliques, self.somente = 0, "?"

    def evaluate(self, js, arg=None):
        if "selecionarTodos" in js:
            self.somente = arg
            return self.marcadas
        return True

    def wait_for_function(self, js, timeout=0):
        if "Ok" in js and not self.modal:
            raise TimeoutError("sem modal")

    def locator(self, sel):
        def click(**k):
            self.cliques += 1
        return NS(count=lambda: 1, first=NS(click=click))

    def expect_request(self, pred, timeout=0):
        return _Ctx(erro=None if self.envia else TimeoutError("sem POST"))

    def expect_response(self, pred, timeout=0):
        return _Ctx(NS(text=lambda: self.corpo), None if self.responde else TimeoutError("sem resposta"))

    def wait_for_timeout(self, ms):
        pass


def _regerar(pagina, **k):
    bot = _bot({}, [])
    bot._page = pagina
    return bot._regerar_com_modal_confirmacao(**k), bot


OK = "<span>Opera&#231;&#227;o realizada com sucesso.</span>"


def test_regerar_so_confirma_com_resposta_de_sucesso():
    r, bot = _regerar(_PaginaRegerar(corpo=OK))
    assert r is True and bot._regerar_resultado == "ok"


@pytest.mark.parametrize("pagina, cliques", [
    (_PaginaRegerar(modal=False), 3),                       # modal não apareceu
    (_PaginaRegerar(envia=False), 3),                       # Ok não gerou POST
    (_PaginaRegerar(marcadas=0), 0),                        # nenhuma verba marcada
    (_PaginaRegerar(corpo="Erro. É necessário selecionar pelo menos uma Verba Principal ou Reflexo."), 3),
    (_PaginaRegerar(corpo="<html/>"), 3),                   # resposta sem confirmação
    (_PaginaRegerar(responde=False), 1),                    # servidor ainda processando: não repete
    (_PaginaRegerar(corpo="Operação parcialmente realizada. Algumas verbas…"), 1),
])
def test_regerar_sem_confirmacao_nao_retorna_sucesso(pagina, cliques):
    r, bot = _regerar(pagina)
    assert r is False and pagina.cliques == cliques
    assert not any("✓" in l for l in bot.logs)


def test_regerar_so_das_verbas_pedidas():
    p = _PaginaRegerar(marcadas=1, corpo=OK)
    assert _regerar(p, somente=["PRÊMIO"])[0] is True and p.somente == ["PRÊMIO"]
    assert _regerar(_PaginaRegerar(marcadas=1, corpo=OK), somente=["A", "B"])[0] is False


def test_regerar_sem_efeito_nao_e_dado_por_resolvido():
    """O PJE-Calc respondeu sucesso e a grade continuou antiga: duas repetições
    com reabertura, e a etapa devolve False."""
    v = _verba("PRÊMIO", "01/01/2024", "30/04/2024")
    bot = _bot({v.nome_pjecalc: _Grade(_meses("01/01/2024", "31/12/2024"))}, [v])
    chamadas = []
    bot._regerar_com_modal_confirmacao = lambda **k: chamadas.append(k) or True
    assert bot._conferir_grades_apos_parametros() is False
    assert [k.get("somente") for k in chamadas] == [None, None, ["PRÊMIO"], None, ["PRÊMIO"]]
    assert bot.acoes == ["reabrir", "reabrir"]
    assert any("🛑" in l for l in bot.logs)


def test_listagem_da_etapa_a_e_aberta_pela_url():
    """Medido no PJE-Calc 2.16.0 (10 de 10): depois do CLIQUE em Verbas no menu
    lateral o Regerar responde sucesso e a grade gravada não muda."""
    corpo = PW_SRC.split("def _conferir_grades_apos_parametros")[1].split("\n    def ")[0]
    assert "_navegar_menu_via_click" not in corpo
    ajuda = PW_SRC.split("def _abrir_ocorrencias_da_verba")[1].split("\n    def ")[0]
    assert "_navegar_menu_via_click" not in ajuda
    v = _verba("NOTURNO", "01/11/2023", "31/12/2024")
    bot = _bot({v.nome_pjecalc: _Grade(_meses("01/11/2023", "31/12/2024"))}, [v])
    bot._navegar_menu_via_click = lambda *a, **k: pytest.fail("clique no menu anula o Regerar")
    _so_o_geral(bot)
    assert bot._conferir_grades_apos_parametros() is True


def test_regerar_geral_nao_confirmado_vira_pendencia():
    """Sem ele o valor pago do 13º/férias/aviso sai 0 sem erro na liquidação."""
    v = _verba("AVISO PRÉVIO", "01/04/2024", "25/04/2024", ocorr="DESLIGAMENTO")
    bot = _bot({v.nome_pjecalc: _Grade([])}, [v])
    bot._regerar_com_modal_confirmacao = lambda **k: False
    assert bot._conferir_grades_apos_parametros() is False
    assert bot.acoes == ["reabrir", "reabrir"] and _pend(bot) == [("Todas as verbas", "—")]


# 8
def test_informada_ja_editada_e_regerada_com_manter():
    c = _verba("PRÊMIO", "01/01/2024", "30/04/2024")
    i = _verba("MULTA CCT", "01/01/2024", "30/04/2024", valor="INFORMADO")
    ok = _verba("NOTURNO", "01/01/2024", "30/04/2024", valor="INFORMADO")
    certa = _meses("01/01/2024", "30/04/2024")
    gs = {c.nome_pjecalc: _Grade(_meses("01/01/2024", "31/12/2024")),
          i.nome_pjecalc: _Grade(_meses("01/01/2024", "31/12/2024")), ok.nome_pjecalc: _Grade(certa)}
    gs["NOTURNO"].bean[0]["valor"] = "123,45"
    bot = _bot(gs, [c, i, ok])
    chamadas = []

    def regerar(sobrescrever=False, somente=None, **k):
        chamadas.append((sobrescrever, somente))
        if len(chamadas) > 1:
            for n in somente or ["MULTA CCT"]:
                gs[n] = _Grade(certa)
        return True
    bot._regerar_com_modal_confirmacao = regerar
    assert bot._conferir_grades_apos_parametros() is True
    assert chamadas == [(False, None), (False, None), (True, ["PRÊMIO"])]  # INFORMADA nunca vai com Sobrescrever  # a grade certa não é tocada
    assert gs["NOTURNO"].bean[0]["valor"] == "123,45"


# 9
@pytest.mark.parametrize("v", [
    _verba("13º SALÁRIO", "01/01/2024", "25/04/2024", ocorr="DEZEMBRO", carac="DECIMO_TERCEIRO_SALARIO", janela="01/01/2024"),
    _verba("13º SALÁRIO", "01/01/2024", "25/04/2024", ocorr="DEZEMBRO", carac="DECIMO_TERCEIRO_SALARIO"),
    _verba("FÉRIAS + 1/3", "01/01/2024", "25/04/2024", ocorr="PERIODO_AQUISITIVO", carac="FERIAS"),
    _verba("AVISO PRÉVIO", "01/04/2024", "25/04/2024", ocorr="DESLIGAMENTO"),
], ids=["13-janela", "13-rescisao", "ferias", "desligamento"])
def test_verbas_com_tratamento_proprio_nao_mudam(v):
    g = _Grade([("20/12/2024", "20/12/2024")])
    bot = _bot({v.nome_pjecalc: g}, [v])
    _so_o_geral(bot)
    assert bot._verba_mensal_comum(v) is False
    assert bot._conferir_grades_apos_parametros() is True
    bot._registrar_fora_do_periodo(v)
    assert g.saves == 0 and g.ativas() == ["12/2024"] and _pend(bot) == []
    assert any("fora de" in l for l in bot.logs)


def test_parcela_periodica_fica_com_o_tratamento_proprio():
    fase = PW_SRC.split("def fase_liquidar_e_exportar")[1].split("\n    def ")[0]
    trecho = fase.split("# Etapa B")[1].split("# Devido/Pago por competência")[0]
    assert 'not getattr(_v.parametros, "competencias_ativas", None)' in trecho
    assert "_registrar_fora_do_periodo" in trecho
    i = [fase.index(x) for x in ("_filtrar_ferias_por_periodo_aquisitivo(_v)", "_barreira_periodo_ocorrencias(_v)",
                                 "_aplicar_competencias_ativas(_v)", "_aplicar_valores_mensais_principal(_v)",
                                 "# ── 14a. Navegar para Liquidar")]
    assert i == sorted(i)
    corpo = PW_SRC.split("def _barreira_periodo_ocorrencias")[1].split("\n    def ")[0]
    assert "_regerar" not in corpo  # #80-EG: nada de Regerar na Fase 14


def test_etapa_a_roda_reaberta_e_antes_das_edicoes():
    r = PW_SRC.split("def run(")[1].split("\n    def ")[0]
    i = [r.index(x) for x in ('_fechar_e_reabrir_calculo("pós-Verbas")', "self._conferir_grades_apos_parametros",
                              "self.fase_pos_recentes_correcoes")]
    assert i == sorted(i)


# 10
MSG = "Todas as ocorrências da verba {} devem estar contidas no período estabelecido na página parâmetro da verba."


def test_mensagem_com_duas_verbas_repara_as_duas():
    a = _verba("ADICIONAL DE INSALUBRIDADE 40%", "01/03/2023", "31/05/2023")
    b = _verba("PRÊMIO", "01/01/2024", "30/04/2024")
    fora = _verba("COMISSÃO", "01/01/2024", "30/04/2024")
    gs = {v.nome_pjecalc: _Grade(_meses("01/01/2023", "31/12/2024")) for v in (a, b, fora)}
    bot = _bot(gs, [a, b, fora])
    nomes = bot._nomes_no_erro_de_periodo([MSG.format("Adicional de  Insalubridade 40%") + " " + MSG.format("PREMIO")])
    assert nomes == ["Adicional de Insalubridade 40%", "PREMIO"]
    assert bot._reparar_periodo_citado(nomes) is True
    assert len(gs[a.nome_pjecalc].ativas()) == 3 and len(gs["PRÊMIO"].ativas()) == 4
    assert gs["COMISSÃO"].saves == 0          # só as citadas
    assert bot.acoes == ["reabrir"]


def test_uma_unica_liquidacao_a_mais():
    fase = PW_SRC.split("def fase_liquidar_e_exportar")[1].split("\n    def ")[0]
    c = fase.split("# ── Etapa C")[1].split("# ── RETRY")[0]
    assert c.count("return self.fase_liquidar_e_exportar()") == 1
    assert c.index("self._reparo_periodo_feito = True") < c.index("return self.fase_liquidar_e_exportar()")
    assert "self._liq_retry_done = True" in c  # substitui a 2ª tentativa antiga


# 11
def test_mensagem_persistente_ou_de_reflexo_para_com_descricao():
    v = _verba("PRÊMIO", "15/01/2024", "30/04/2024")
    g = _Grade(_meses("01/01/2024", "31/03/2024"))  # janeiro parcial, abril sem linha
    bot = _bot({"PRÊMIO": g}, [v])
    assert bot._reparar_periodo_citado(["PRÊMIO"]) is False and bot.acoes == []
    d = bot._descrever_erro_de_periodo(["PRÊMIO"])
    assert "15/01/2024 a 30/04/2024" in d and "a mais: 01/2024" in d and "faltando: 04/2024" in d
    assert bot._reparar_periodo_citado(["13º SALÁRIO SOBRE PRÊMIO"]) is False
    assert "reflexo" in bot._descrever_erro_de_periodo(["13º SALÁRIO SOBRE PRÊMIO"])
    fase = PW_SRC.split("def fase_liquidar_e_exportar")[1].split("\n    def ")[0]
    assert "ocorrências fora do período da verba. {_erro_periodo}" in fase


# 12
def test_mensagem_de_outro_tipo_segue_o_fluxo_atual():
    bot = _bot({}, [])
    assert bot._nomes_no_erro_de_periodo(["Falta selecionar pelo menos um Histórico Salarial para apurar o Valor "
                                          "Devido da Verba SALDO DE SALÁRIO", None]) == []


# ── conferência prévia × PJC ────────────────────────────────────────────────

def _conferir(ocs, periodo="01/01/2024 a 30/04/2024", **extra):
    from modules.pjc_leitura import conferir_valores
    previa = {"verbas_principais": [{"nome_pjecalc": "PRÊMIO", "parametros": {
        "valor": "CALCULADO", "ocorrencia_pagamento": "MENSAL", **extra}}]}
    res = {"verbas": [{"nome": "PRÊMIO", "tipo": "principal calculada", "ativa": True, "periodo": periodo,
                       "ocorrencia_de_pagamento": "MENSAL",
                       "incidencias": {"fgts": False, "cs_inss": False, "irpf": False}, "ocorrencias": ocs}]}
    return [p for p in conferir_valores(previa, res)["pendencias"] if p["tipo"] == "ocorrencia_periodo"]


def _oc(a, b, **k):
    return {"data": a, "ate": b, "competencia": a[3:], "devido": 1.0, "pago": 0.0, "diferenca": 1.0, **k}


def test_conferencia_acusa_ativa_fora_e_mes_sem_ocorrencia():
    ocs = [_oc(a, b) for a, b in _meses("01/01/2024", "30/04/2024")]
    assert _conferir(ocs) == []
    assert _conferir(ocs + [_oc("01/05/2024", "31/05/2024", ativa=False)]) == []  # inativa não é erro
    p = _conferir([o for o in ocs if o["competencia"] != "02/2024"] + [_oc("01/05/2024", "31/05/2024")])
    assert sorted((x["item"], x["competencia"], x["campo"]) for x in p) == [
        ("PRÊMIO", "02/2024", "ocorrência"), ("PRÊMIO", "05/2024", "ocorrência ativa")]
    assert _conferir(ocs[:1], competencias_ativas=["01/2024"]) == []  # parcela periódica
