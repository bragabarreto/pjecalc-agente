"""Custas em valor fixo arbitrado na sentença (caixa de melhorias, registro 7)
e base das custas com o FGTS a depositar (registro 15)."""
import importlib.util
from pathlib import Path

import modules.pjc_leitura as L

RAIZ = Path(__file__).resolve().parent.parent


def _schema():
    sp = importlib.util.spec_from_file_location("schema_v2_custas", RAIZ / "docs/schema-v2/99-pydantic-models.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


def test_esquema_aceita_o_valor_das_custas_informadas():
    c = _schema().CustasJudiciais(custas_conhecimento_reclamado="INFORMADA", valor_conhecimento_reclamado_brl=400.0)
    assert c.valor_conhecimento_reclamado_brl == 400.0 and c.valor_liquidacao_brl is None


def test_automacao_preenche_o_valor_nos_campos_da_tela():
    src = (RAIZ / "modules/playwright_v2.py").read_text(encoding="utf-8")
    fase = src.split("def fase_custas_judiciais")[1].split("\n    def ")[0]
    xhtml = (RAIZ / "pjecalc-dist/tomcat/webapps/pjecalc/pages/calculo/custas-judiciais.xhtml").read_text(errors="replace")
    for campo in ("valorConhecimentoDoReclamado", "valorDeConhecimentoDoReclamante", "valorCustasDeLiquidacao"):
        assert f'"{campo}"' in fase and f'id="{campo}"' in xhtml
    assert fase.index("tipoDeCustasDeLiquidacao") < fase.index("valorConhecimentoDoReclamado") < fase.index('self._clicar("salvar")')
    assert "INFORMADA sem valor na prévia" in fase


def test_previa_e_extracao_conhecem_o_campo():
    assert 'data-campo="custas_judiciais.valor_conhecimento_reclamado_brl"' in (RAIZ / "templates/previa_v2.html").read_text(encoding="utf-8")
    assert "valor_conhecimento_reclamado_brl" in (RAIZ / "modules/extraction_v2.py").read_text(encoding="utf-8")


def _res(tipo, valor, base=10000.0):
    return {"verbas": [], "historicos": [], "honorarios": [], "multas": [],
            "totais": {"liquido_exequente": 8000.0, "inss_reclamante": 0.0, "imposto_de_renda": 0.0, "fgts_a_depositar": 2000.0},
            "custas": {"base": base, "base_para_calculadas": "BRUTO_DEVIDO_AO_RECLAMANTE",
                       "conhecimento_reclamado": {"tipo": tipo, "valor": valor, "piso": None, "teto": None},
                       "conhecimento_reclamante": {"tipo": "NAO_SE_APLICA", "valor": 0.0},
                       "liquidacao": {"tipo": "NAO_SE_APLICA", "valor": 0.0}}}


def _custas(cv):
    return [p for p in cv["pendencias"] if p["tipo"] == "custas"]


def test_conferencia_acusa_valor_informado_que_nao_chegou_ao_pjc():
    previa = {"custas_judiciais": {"custas_conhecimento_reclamado": "INFORMADA", "valor_conhecimento_reclamado_brl": 400.0}}
    assert not _custas(L.conferir_valores(previa, _res("INFORMADA", 400.0)))
    p = _custas(L.conferir_valores(previa, _res("INFORMADA", 0.0)))
    assert p and p[0]["campo"] == "valor informado" and p[0]["esperado"] == 400.0


def test_base_das_custas_com_fgts_a_depositar_nao_e_divergencia():
    previa = {"custas_judiciais": {"custas_conhecimento_reclamado": "CALCULADA_2_POR_CENTO"}}
    assert not _custas(L.conferir_valores(previa, _res("CALCULADA_2_POR_CENTO", 200.0, base=10000.0)))   # 8000 + 2000
    assert not _custas(L.conferir_valores(previa, _res("CALCULADA_2_POR_CENTO", 160.0, base=8000.0)))    # sem o FGTS
    assert _custas(L.conferir_valores(previa, _res("CALCULADA_2_POR_CENTO", 180.0, base=9000.0)))
