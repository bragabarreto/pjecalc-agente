"""FGTS já depositado, mês a mês: coluna "Recolhido" das Ocorrências do FGTS
(23/12/2026)."""
import importlib.util
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL
from modules.json_normalizer import normalize_v2_json

RAIZ = Path(__file__).resolve().parent.parent


def _schema():
    sp = importlib.util.spec_from_file_location("schema_v2_fgr", RAIZ / "docs/schema-v2/99-pydantic-models.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


def _previa(fgts, hist_fgts=True, inicio="02/01/2024"):
    return {
        "processo": {"numero_processo": "0000114-29.2025.5.07.0003", "valor_da_causa_brl": 1000.0,
                     "data_autuacao": "10/03/2025",
                     "reclamante": {"nome": "FULANA", "doc_fiscal": {"tipo": "CPF", "numero": ""}},
                     "reclamado": {"nome": "EMPRESA", "doc_fiscal": {"tipo": "CNPJ", "numero": ""}}},
        "parametros_calculo": {"estado_uf": "CE", "municipio": "FORTALEZA", "data_admissao": "02/01/2024",
                               "data_demissao": "31/01/2025", "data_ajuizamento": "10/03/2025",
                               "data_inicio_calculo": inicio, "data_termino_calculo": "31/01/2025",
                               "valor_maior_remuneracao_brl": 1000.0, "valor_ultima_remuneracao_brl": 1000.0,
                               "apuracao_aviso_previo": "NAO_APURAR", "prescricao_quinquenal": False,
                               "prescricao_fgts": False},
        "historico_salarial": [{"nome": "SALARIO BASE", "parcela": "FIXA",
                                "incidencias": {"fgts": hist_fgts, "cs_inss": False},
                                "competencia_inicial": "01/2024", "competencia_final": "01/2025",
                                "tipo_valor": "INFORMADO", "valor_brl": 1000.0}],
        "verbas_principais": [], "fgts": fgts,
    }


def _rec(*pares):
    return [{"competencia": c, "valor_brl": v} for c, v in pares]


def _valida(d):
    p = _schema().PreviaCalculoV2.model_validate(d)
    return p, " ".join(p.meta.validacao.campos_faltantes)


def test_normalizer_ordena_soma_o_13_em_dezembro_e_tira_mes_prescrito():
    d = normalize_v2_json(_previa({"recolhidos_mensais": _rec(
        ("12/2024", 80.0), ("13/2024", 80.0), ("3/2024", 40.0), ("01/2024", 80.0), ("06/2024", 0))},
        inicio="01/02/2024"))
    assert d["fgts"]["recolhidos_mensais"] == _rec(("03/2024", 40.0), ("12/2024", 160.0))
    assert not d["fgts"].get("saldos_a_deduzir")  # não vira Saldo e/ou Saque
    assert normalize_v2_json(d)["fgts"]["recolhidos_mensais"] == d["fgts"]["recolhidos_mensais"]
    _, falta = _valida(d)
    assert "FGTS" not in falta


def test_deposito_lancado_duas_vezes_e_pendencia():
    saldo = [{"data": "31/01/2025", "valor_brl": 80.0}]
    d = normalize_v2_json(_previa({"recolhidos_mensais": _rec(("01/2024", 80.0)),
                                   "saldos_a_deduzir": saldo, "deduzir_do_fgts": True}))
    assert "abatidos duas vezes" in _valida(d)[1]
    d = normalize_v2_json(_previa({"recolhidos_mensais": _rec(("01/2024", 80.0)), "saldos_a_deduzir": saldo,
                                   "incidencia": "SOBRE_TOTAL_DEVIDO_MAIS_SAQUE_E_OU_SALDO",
                                   "deduzir_do_fgts": False}))
    p, falta = _valida(d)
    assert "FGTS" not in falta
    assert any("já inclui os depósitos" in a for a in p.meta.validacao.avisos)


def test_sem_historico_com_fgts_ou_mes_depois_do_fim_e_pendencia():
    assert "nenhum histórico salarial" in _valida(
        _previa({"recolhidos_mensais": _rec(("01/2024", 80.0))}, hist_fgts=False))[1]
    assert "02/2025" in _valida(_previa({"recolhidos_mensais": _rec(("02/2025", 80.0))}))[1]


def test_prompt_ensina_o_recolhido_mensal():
    s = SYSTEM_PROMPT_V2_EXTERNAL
    assert "→ `recolhidos_mensais`" in s
    assert "abateria\n  duas vezes" in s and "não inclua" not in s.split("→ `recolhidos_mensais`")[1][:10]


# ── automação com a página simulada ─────────────────────────────────────────
class _Pagina:
    """Grade do FGTS: o valor só fica se o Tipo virar "Informado" e houver save."""

    campo = "depositado"

    def __init__(self, meses, falha_saves=0):
        self.bean = {m: ("0,00", "Calculado") for m in meses}
        self.tela = dict(self.bean)
        self.falha, self.saves, self.url = falha_saves, 0, "http://x/fgts.jsf"

    def evaluate(self, js, arg=None):
        if arg is None:
            return [{"id": f"formulario:listagem:{i}:{self.campo}", "campo": self.campo, "valor": v, "mes": m, "tipo": t}
                    for i, (m, (v, t)) in enumerate(self.tela.items())]
        mes = list(self.tela)[int(re.search(r":(\d+):", arg[0])[1])]
        self.tela[mes] = (arg[1], "Informado")

    @contextmanager
    def expect_response(self, _pred, timeout=0):
        yield SimpleNamespace(value=SimpleNamespace(status=200))

    def wait_for_function(self, *a, **k):
        pass

    def locator(self, _sel):
        def click(**_k):
            self.saves += 1
            if self.saves > self.falha:
                self.bean = dict(self.tela)
        return SimpleNamespace(first=SimpleNamespace(click=click), count=lambda: 1)


def _bot(pagina, rec):
    from modules.playwright_v2 import PlaywrightAutomatorV2
    b = PlaywrightAutomatorV2.__new__(PlaywrightAutomatorV2)
    b._page, b.logs = pagina, []
    b.log = b.logs.append
    b.previa = SimpleNamespace(fgts=SimpleNamespace(
        bases_historico_mensais=[], recolhidos_mensais=[SimpleNamespace(competencia=c, valor_brl=v) for c, v in rec]))
    b._abrir_pagina_fgts = lambda t=1: True

    def abrir():
        pagina.tela = dict(pagina.bean)  # reabrir mostra o que foi gravado
        return True
    b._abrir_ocorrencias_fgts = abrir
    b._aguardar_operacao_sucesso = lambda **k: True
    return b


def test_bot_grava_rele_e_repete_quando_o_save_nao_fica():
    pg = _Pagina(["01/2024", "02/2024", "03/2024"], falha_saves=1)
    b = _bot(pg, [("01/2024", 80.0), ("03/2024", 1040.5)])
    assert b._aplicar_ocorrencias_fgts() is True
    assert pg.saves == 2
    assert pg.bean == {"01/2024": ("80,00", "Informado"), "02/2024": ("0,00", "Calculado"),
                       "03/2024": ("1.040,50", "Informado")}
    assert not getattr(b, "_pendencias_fgts", [])


def test_bot_registra_mes_sem_linha_e_valor_que_nao_ficou():
    b = _bot(_Pagina(["01/2024"]), [("01/2024", 80.0), ("02/2024", 80.0)])
    assert b._aplicar_ocorrencias_fgts() is False
    assert "02/2024" in b._pendencias_fgts[0]
    b = _bot(_Pagina(["01/2024"], falha_saves=99), [("01/2024", 80.0)])
    assert b._aplicar_ocorrencias_fgts() is False
    assert "01/2024" in b._pendencias_fgts[0] and any("🛑" in x for x in b.logs)


def test_conferencia_acusa_recolhido_diferente():
    from modules import pjc_leitura as pl

    def oc(m, dep):
        return {"competencia": m, "base_historico": 1000.0, "base_verbas": 0.0, "base": 1000.0,
                "depositado": dep, "valor": 80.0 - dep}
    res = {"verbas": [], "historicos": [], "totais": {}, "fgts": {
        "competencias": [oc("01/2024", 80.0), oc("02/2024", 0.0), oc("03/2024", 80.0)],
        "total": {"base_historico": 3000.0, "base_verbas": 0.0, "base": 3000.0, "depositado": 160.0}}}
    pend = pl.conferir_valores(_previa({"recolhidos_mensais": _rec(("01/2024", 80.0), ("02/2024", 40.0))}), res)
    achados = {(p["competencia"], p["esperado"], p["encontrado"]) for p in pend["pendencias"]
               if p["tipo"] == "fgts_recolhido"}
    assert achados == {("02/2024", 40.0, 0.0), ("03/2024", 0.0, 80.0)}


def test_um_envio_por_mes():
    """Foco no campo seguinte + 'blur' sintético = dois POSTs sobrepostos → 500."""
    src = (RAIZ / "modules/playwright_v2.py").read_text(encoding="utf-8")
    corpo = src.split("def _aplicar_ocorrencias_fgts")[1].split("\n    def ")[0]
    assert "el.blur();" in corpo and "dispatchEvent" not in corpo and "expect_response" in corpo


def test_leitura_do_pjc_nao_compensa_mes_recolhido_a_maior():
    import xml.etree.ElementTree as ET

    from modules import pjc_leitura as pl

    def oc(ms, dep):
        return (f"<OcorrenciaDeFgts><ocorrencia>{ms}</ocorrencia><baseHistorico>1000</baseHistorico>"
                f"<baseVerba>0</baseVerba><depositado>{dep}</depositado>"
                "<aliquotaDoFgtsEnum>OITO_POR_CENTO</aliquotaDoFgtsEnum></OcorrenciaDeFgts>")
    root = ET.fromstring("<Calculo><fgts><Fgts><ocorrencias><Set>" + oc(1704078000000, "130.5")
                         + oc(1706756400000, "30") + "</Set></ocorrencias></Fgts></fgts></Calculo>")
    f = pl._fgts(root)
    assert [o["valor"] for o in f["competencias"]] == [0.0, 50.0]
    assert f["total"]["valor_nominal"] == 50.0
