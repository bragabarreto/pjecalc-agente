"""Devido e pago POR COMPETÊNCIA nas ocorrências da verba (11/12/2026).

`verbas_principais[N].ocorrencias_override.valores_mensais` numa verba CALCULADA
era ignorado pelo bot: o .PJC saía com `pago` 0 em todas as ocorrências (13º
expresso_adaptado, reproduzido 3×) e a conferência prévia × PJC dizia ok.

Regra do juiz: dedução GLOBAL → bloco Valor Pago dos parâmetros; dedução POR
COMPETÊNCIA → página de Ocorrências, linha a linha, como ÚLTIMO passo da verba.
"""
import io
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

REPO = Path(__file__).resolve().parent.parent
PW_SRC = (REPO / "modules" / "playwright_v2.py").read_text(encoding="utf-8")


# ── fixtures ────────────────────────────────────────────────────────────────

def _verba(nome, valor, ocorr, ini, fim, itens, vp=None):
    return NS(
        nome_pjecalc=nome, expresso_alvo=nome,
        parametros=NS(valor=NS(value=valor), ocorrencia_pagamento=NS(value=ocorr),
                      periodo_inicio=ini, periodo_fim=fim,
                      valor_pago=vp or NS(tipo=NS(value="INFORMADO"), valor_brl=0.0),
                      janela_ocorrencias_inicio=None, janela_ocorrencias_fim=None),
        ocorrencias_override=(NS(modo="valores_mensais", valores_mensais=[
            NS(mes=m, valor_devido=d, valor_pago=p) for m, d, p in itens]) if itens is not None else None),
    )


class _Grade:
    """Grade de ocorrências falsa: o que se digita só vale depois do Salvar."""

    def __init__(self, linhas, persiste=True):
        # linhas: [(data, devido_txt, pago_txt, ativo)]
        self.bean = [{"idx": i, "dataInicial": d, "valor": v, "pago": p, "ativo": a}
                     for i, (d, v, p, a) in enumerate(linhas)]
        self.tela = {}
        self.persiste = persiste
        self.escritos = []
        self.saves = 0

    def evaluate(self, js, arg=None):
        idx, suf, valor = arg
        self.escritos.append((idx, suf, valor))
        self.tela[(idx, "valor" if suf == "valorDevido" else "pago")] = valor
        return True

    def wait_for_timeout(self, ms):
        pass

    def salvar(self):
        self.saves += 1
        if self.persiste:
            for (idx, chave), valor in self.tela.items():
                self.bean[idx][chave] = valor
        self.tela = {}
        return True


def _bot(grade):
    pw = pytest.importorskip("modules.playwright_v2")
    bot = object.__new__(pw.PlaywrightAutomatorV2)
    bot._page = grade
    bot.logs = []
    bot.log = bot.logs.append
    bot._abrir_ocorrencias_da_verba = lambda v: True
    bot._ler_ocorrencias_da_grade = lambda: [dict(r) for r in grade.bean]
    bot._aguardar_ajax = lambda *a, **k: None
    bot._aguardar_servidor_ocioso = lambda *a, **k: None
    bot._clicar_salvar_flex = grade.salvar
    bot._aguardar_operacao_sucesso = lambda **k: True
    return bot


# ── A. 13º anual com rescisão, CALCULADO ────────────────────────────────────

def test_a_decimo_terceiro_calculado_pago_por_competencia():
    g = _Grade([("20/12/2025", "", "0,00", True), ("09/09/2026", "", "0,00", True)])
    bot = _bot(g)
    v = _verba("13º SALÁRIO", "CALCULADO", "DEZEMBRO", "19/06/2025", "09/09/2026",
               [("12/2025", None, 768.22), ("09/2026", None, 1093.83)])
    assert bot._aplicar_valores_mensais_principal(v) is True
    assert [(i, s, x) for i, s, x in g.escritos] == [(0, "valorPago", "768,22"), (1, "valorPago", "1.093,83")]
    # devido vazio/null = manter o calculado: o campo Devido NUNCA é tocado
    assert not any(s == "valorDevido" for _, s, _ in g.escritos)
    assert g.bean[0]["pago"] == "768,22" and g.bean[1]["pago"] == "1.093,83"
    assert g.bean[0]["valor"] == "" and g.bean[1]["valor"] == ""
    assert g.saves == 1 and bot._ocorrencias_editadas is True
    assert bot._filtros_escopo_salvaram is True  # Fechar+Reabrir antes do Liquidar (#80-EG)
    assert not getattr(bot, "_pendencias_ocorrencias", [])


def test_a_devido_so_e_escrito_quando_informado():
    g = _Grade([("20/12/2025", "", "0,00", True), ("09/09/2026", "", "0,00", True)])
    bot = _bot(g)
    v = _verba("13º SALÁRIO", "CALCULADO", "DEZEMBRO", "19/06/2025", "09/09/2026",
               [("12/2025", 820.38, 768.22), ("09/2026", None, 1093.83)])
    assert bot._aplicar_valores_mensais_principal(v) is True
    assert (0, "valorDevido", "820,38") in g.escritos
    assert not any(i == 1 and s == "valorDevido" for i, s, _ in g.escritos)


def test_a_devido_zero_da_previa_e_gravado_em_verba_calculada():
    """Campo Devido vazio = calculado; `valor_devido: 0` manda zerar (21/12/2026).
    Antes o vazio era lido como zero e a ordem nunca era gravada."""
    g = _Grade([(f"01/{m:02d}/2025", "", "0,00", True) for m in range(1, 5)])
    bot = _bot(g)
    v = _verba("PRÊMIO", "CALCULADO", "MENSAL", "01/01/2025", "30/04/2025",
               [("01/2025", 0, 0.0), ("02/2025", None, 0.0), ("03/2025", 150.0, 0.0)])
    assert bot._aplicar_valores_mensais_principal(v) is True
    assert sorted(g.escritos) == [(0, "valorDevido", "0,00"), (2, "valorDevido", "150,00")]
    assert [r["valor"] for r in g.bean] == ["0,00", "", "150,00", ""]
    assert g.saves == 1  # gravado e confirmado na releitura: não repete


def test_a_devido_zero_que_nao_fixa_vira_pendencia():
    g = _Grade([("01/01/2025", "", "0,00", True)], persiste=False)
    bot = _bot(g)
    v = _verba("PRÊMIO", "CALCULADO", "MENSAL", "01/01/2025", "31/01/2025", [("01/2025", 0, 0.0)])
    assert bot._aplicar_valores_mensais_principal(v) is False
    assert g.saves == 3 and "não fixou" in bot._pendencias_ocorrencias[0]["motivo"]


# ── B. verba mensal: pago só nas competências listadas ──────────────────────

def test_b_mensal_pago_so_nas_competencias_listadas():
    g = _Grade([(f"01/{m:02d}/2025", "", "0,00", True) for m in range(1, 7)])
    bot = _bot(g)
    v = _verba("HORAS EXTRAS 50%", "CALCULADO", "MENSAL", "01/01/2025", "30/06/2025",
               [("02/2025", None, 100.0), ("05/2025", None, 250.5)])
    assert bot._aplicar_valores_mensais_principal(v) is True
    assert sorted(g.escritos) == [(1, "valorPago", "100,00"), (4, "valorPago", "250,50")]
    assert [r["pago"] for r in g.bean] == ["0,00", "100,00", "0,00", "0,00", "250,50", "0,00"]
    assert all(r["valor"] == "" for r in g.bean)  # devido segue calculado


# ── C. semestral INFORMADA (PLR): devido e pago só nos vencimentos ──────────

def test_c_semestral_informada_devido_e_pago_nos_vencimentos():
    g = _Grade([(f"01/{m:02d}/2025", "500,00", "0,00", True) for m in range(1, 13)])
    bot = _bot(g)
    v = _verba("PLR", "INFORMADO", "MENSAL", "01/01/2025", "31/12/2025",
               [("02/2025", 2000.0, 1279.14), ("08/2025", 2100.0, 0.0)])
    assert bot._aplicar_valores_mensais_principal(v) is True
    assert g.bean[1]["valor"] == "2.000,00" and g.bean[1]["pago"] == "1.279,14"
    assert g.bean[7]["valor"] == "2.100,00" and g.bean[7]["pago"] == "0,00"
    # competência não listada em verba INFORMADA = devido 0 (#80-EE); pago intocado
    outros = [r for i, r in enumerate(g.bean) if i not in (1, 7)]
    assert all(r["valor"] == "0,00" and r["pago"] == "0,00" for r in outros)


# ── D. controle: pago global não mexe nas ocorrências ───────────────────────

def test_d_pago_global_nao_abre_a_grade():
    g = _Grade([("20/12/2025", "", "0,00", True)])
    bot = _bot(g)
    bot._abrir_ocorrencias_da_verba = lambda v: pytest.fail("não deve abrir a grade")
    v = _verba("13º SALÁRIO", "CALCULADO", "DEZEMBRO", "19/06/2025", "09/09/2026", None,
               vp=NS(tipo=NS(value="INFORMADO"), valor_brl=768.22))
    assert bot._aplicar_valores_mensais_principal(v) is True
    assert g.escritos == [] and g.saves == 0


# ── pendências: nunca silencioso ────────────────────────────────────────────

def test_competencia_sem_linha_vira_pendencia():
    g = _Grade([("09/09/2026", "", "0,00", True)])  # a grade não tem o 13º de 2025
    bot = _bot(g)
    v = _verba("13º SALÁRIO", "CALCULADO", "DEZEMBRO", "19/06/2025", "09/09/2026",
               [("12/2025", None, 768.22), ("09/2026", None, 1093.83)])
    assert bot._aplicar_valores_mensais_principal(v) is False
    assert g.bean[0]["pago"] == "1.093,83"  # o que existe é lançado
    pend = bot._pendencias_ocorrencias
    assert [(p["verba"], p["competencia"]) for p in pend] == [("13º SALÁRIO", "12/2025")]


def test_valor_que_nao_fixa_vira_pendencia_apos_tres_gravacoes():
    g = _Grade([("20/12/2025", "", "0,00", True)], persiste=False)
    bot = _bot(g)
    v = _verba("13º SALÁRIO", "CALCULADO", "DEZEMBRO", "19/06/2025", "31/12/2025", [("12/2025", None, 768.22)])
    assert bot._aplicar_valores_mensais_principal(v) is False
    assert g.saves == 3
    assert "não fixou" in bot._pendencias_ocorrencias[0]["motivo"]


def test_ocorrencia_inativa_vira_pendencia_e_nao_e_escrita():
    g = _Grade([("20/12/2025", "", "0,00", False)])
    bot = _bot(g)
    v = _verba("13º SALÁRIO", "CALCULADO", "DEZEMBRO", "19/06/2025", "31/12/2025", [("12/2025", None, 768.22)])
    assert bot._aplicar_valores_mensais_principal(v) is False
    assert g.escritos == [] and "inativa" in bot._pendencias_ocorrencias[0]["motivo"]


def test_ferias_duas_ocorrencias_na_mesma_competencia_casam_pela_ordem():
    g = _Grade([("09/09/2026", "", "0,00", True), ("09/09/2026", "", "0,00", True)])
    bot = _bot(g)
    v = _verba("FÉRIAS + 1/3", "CALCULADO", "PERIODO_AQUISITIVO", "19/06/2025", "09/09/2026",
               [("09/2026", None, 0.0), ("09/2026", None, 300.0)])
    assert bot._aplicar_valores_mensais_principal(v) is True
    assert g.escritos == [(1, "valorPago", "300,00")]


def test_e_o_ultimo_passo_da_verba_sem_regerar_depois():
    """A edição roda na 14.0b — depois dos filtros de escopo e de todo Regerar
    (global: recria a grade, #80-CM) — e o helper não regera."""
    fase = PW_SRC.split("def fase_liquidar_e_exportar")[1].split("\n    def ")[0]
    i_filtro = fase.index("self._filtrar_ferias_por_periodo_aquisitivo(_v)")
    i_oc = fase.index("self._aplicar_valores_mensais_principal(_v)")
    i_liq = fase.index("# ── 14a. Navegar para Liquidar")
    assert i_filtro < i_oc < i_liq
    corpo = PW_SRC.split("def _aplicar_valores_mensais_principal")[1].split("\n    def ")[0]
    assert "_regerar_com_modal_confirmacao(" not in corpo


# ── conferência prévia × PJC ────────────────────────────────────────────────

def _ms(d):
    import datetime as dt
    dia, mes, ano = map(int, d.split("/"))
    return int(dt.datetime(ano, mes, dia, tzinfo=dt.timezone(dt.timedelta(hours=-3))).timestamp() * 1000)


def _pjc(ocs):
    itens = "".join(
        f"<OcorrenciaDeVerba><dataInicial>{_ms(d)}</dataInicial><devido>{dv}</devido><pago>{pg}</pago></OcorrenciaDeVerba>"
        for d, dv, pg in ocs)
    xml = ("<?xml version='1.0' encoding='ISO-8859-1'?><Calculo><verbas><Calculada>"
           "<descricao>13º SALÁRIO</descricao><caracteristica>DECIMO_TERCEIRO_SALARIO</caracteristica>"
           f"<periodoInicial>{_ms('19/06/2025')}</periodoInicial><periodoFinal>{_ms('09/09/2026')}</periodoFinal>"
           f"<ocorrencias><list>{itens}</list></ocorrencias></Calculada></verbas></Calculo>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("PROCESSO_X.PJC", xml.encode("iso-8859-1"))
    return buf.getvalue()


def _gate(ocs, itens):
    pw = pytest.importorskip("modules.playwright_v2")
    bot = object.__new__(pw.PlaywrightAutomatorV2)
    bot.log = lambda *a, **k: None
    v = _verba("13º SALÁRIO", "CALCULADO", "DEZEMBRO", "19/06/2025", "09/09/2026", itens)
    v.parametros.caracteristica = "DECIMO_TERCEIRO_SALARIO"
    bot.previa = NS(verbas_principais=[v], ferias=NS(periodos=[]), cartao_de_ponto=None,
                    cartoes_de_ponto=[], fgts=None)
    return bot._verificar_escopo_deferido_pjc(_pjc(ocs))


ITENS_A = [("12/2025", None, 768.22), ("09/2026", None, 1093.83)]


def test_gate_pjc_acusa_pago_zerado():
    res = _gate([("20/12/2025", 820.38, 0), ("09/09/2026", 1230.56, 0)], ITENS_A)
    assert res["ok"] is False
    assert [(d["competencia"], d["campo"], d["previa"], d["pjc"]) for d in res["ocorrencias_divergentes"]] == [
        ("12/2025", "pago", 768.22, 0.0), ("09/2026", "pago", 1093.83, 0.0)]


def test_gate_pjc_silencioso_quando_confere():
    res = _gate([("20/12/2025", 820.38, 768.22), ("09/09/2026", 1230.56, 1093.83)], ITENS_A)
    assert "ocorrencias_divergentes" not in res


def test_gate_pjc_confere_devido_informado_e_pago_fora_das_competencias():
    res = _gate([("20/12/2025", 900.0, 768.22), ("09/09/2026", 1230.56, 50.0)],
                [("12/2025", 820.38, 768.22)])
    campos = {(d["competencia"], d["campo"]) for d in res["ocorrencias_divergentes"]}
    assert campos == {("12/2025", "devido"), ("09/2026", "pago")}


def test_gate_pjc_leva_as_pendencias_da_automacao():
    pw = pytest.importorskip("modules.playwright_v2")
    bot = object.__new__(pw.PlaywrightAutomatorV2)
    bot.log = lambda *a, **k: None
    bot._pendencias_ocorrencias = [{"verba": "13º SALÁRIO", "competencia": "12/2025", "motivo": "x"}]
    bot.previa = NS(verbas_principais=[], ferias=NS(periodos=[]), cartao_de_ponto=None,
                    cartoes_de_ponto=[], fgts=None)
    res = bot._verificar_escopo_deferido_pjc(_pjc([("20/12/2025", 1, 0)]))
    assert res["ok"] is False and res["ocorrencias_nao_aplicadas"][0]["competencia"] == "12/2025"
    w = (REPO / "modules" / "webapp_v2.py").read_text(encoding="utf-8")
    assert "ocorrencias_divergentes" in w and "ocorrencias_nao_aplicadas" in w


# ── prévia: schema, normalizer, tela e prompt ───────────────────────────────

def _verba_json(itens, valor="CALCULADO", ini="19/06/2025", fim="09/09/2026"):
    return {
        "id": "v1", "nome_sentenca": "13º salário", "nome_pjecalc": "13º SALÁRIO",
        "estrategia_preenchimento": "expresso_adaptado", "expresso_alvo": "13º SALÁRIO",
        "parametros": {"valor": valor, "periodo_inicio": ini, "periodo_fim": fim,
                       "ocorrencia_pagamento": "DEZEMBRO",
                       "formula_calculado": {"base_calculo": {"tipo": "HISTORICO_SALARIAL", "historico_nome": "SALÁRIO"},
                                             "divisor": {"tipo": "OUTRO_VALOR", "valor": 12}, "multiplicador": 1,
                                             "quantidade": {"tipo": "AVOS"}}},
        "ocorrencias_override": {"modo": "valores_mensais", "valores_mensais": itens},
    }


def _modelo_verba():
    import importlib
    W = importlib.import_module("modules.webapp_v2")
    campo = W.PreviaCalculoV2.model_fields["verbas_principais"].annotation
    return campo.__args__[0]


def test_schema_competencia_fora_do_periodo_e_erro():
    VP = _modelo_verba()
    ok = VP.model_validate(_verba_json([{"mes": "12/2025", "valor_pago": 768.22}, {"mes": "09/2026", "valor_pago": 1093.83}]))
    assert ok.ocorrencias_override.valores_mensais[0].valor_devido is None  # vazio ≠ zero
    with pytest.raises(Exception) as e:
        VP.model_validate(_verba_json([{"mes": "12/2026", "valor_pago": 10}]))
    assert "12/2026" in str(e.value) and "fora do período da verba" in str(e.value)
    with pytest.raises(Exception):
        VP.model_validate(_verba_json([{"mes": "05/2025", "valor_pago": 10}]))
    with pytest.raises(Exception):
        VP.model_validate(_verba_json([{"mes": "dez/2025", "valor_pago": 10}]))


def test_normalizer_devido_zero_com_pago_em_verba_calculada_vira_vazio():
    from modules.json_normalizer import _norm_ocorrencias_calculada_devido_zero as n
    d = {"verbas_principais": [
        _verba_json([{"mes": "12/2025", "valor_devido": 0, "valor_pago": 768.22},
                     {"mes": "09/2026", "valor_devido": 1230.56, "valor_pago": 1093.83}]),
        _verba_json([{"mes": "12/2025", "valor_devido": 0, "valor_pago": 5}], valor="INFORMADO"),
    ]}
    n(d)
    a, b = d["verbas_principais"]
    assert [o["valor_devido"] for o in a["ocorrencias_override"]["valores_mensais"]] == [None, 1230.56]
    assert b["ocorrencias_override"]["valores_mensais"][0]["valor_devido"] == 0  # INFORMADA: 0 é zero


def test_previa_tem_secao_de_ocorrencias_ligada_ao_campo_que_o_bot_le():
    t = (REPO / "templates" / "previa_v2.html").read_text(encoding="utf-8")
    assert "${htmlOcorrenciasVerba(v, idx)}" in t
    assert "tabela_ocorrencias" not in t, "seção antiga gravava um campo que a automação não lê"
    sec = t.split("function htmlOcorrenciasVerba")[1].split("\nfunction ")[0]
    assert "Global — bloco Valor Pago dos Parâmetros" in sec and "Por competência — coluna Pago das Ocorrências" in sec
    assert "if (p.ocorrencia_pagamento === 'DESLIGAMENTO') return '';" in sec
    val = t.split("async function validarPrevia")[1].split("\nasync function ")[0]
    assert "das Ocorrências fora do período da verba" in val
    assert "escolha um" in val


def test_prompt_ensina_global_x_por_competencia():
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    assert "DEDUÇÃO GLOBAL × POR COMPETÊNCIA — INVARIANTE PERMANENTE — NÃO REVERTER" in P
    assert "mês a mês" in P and "parametros.valor_pago.valor_brl: 0" in P
    assert re.search(r'\{"mes": "12/2025", "valor_pago": 768\.22\}', P)
    assert "CALCULADA, OMITA" in P
