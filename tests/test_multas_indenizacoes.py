"""Página Multas e Indenizações (20/12/2026, 0001097-98).

Duas execuções saíram com <multas><Set></Set></multas>: o bot clicava "Novo",
procurava os campos antes de o formulário existir, pulava todos com ⚠ e a
conferência prévia × PJC respondia ok. Cobre: schema (bases reais, nomes
antigos), normalizer (limites), bot (form confirmado, save verificado,
pendência), leitura/conferência do PJC e honorários sem as multas na base.
"""
import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

from modules import honorarios_sem_multa as H
from modules import pjc_leitura as L
from modules.json_normalizer import normalize_v2_json

RAIZ = Path(__file__).resolve().parent.parent
BOT = (RAIZ / "modules/playwright_v2.py").read_text(encoding="utf-8")
XHTML = (RAIZ / "pjecalc-dist/tomcat/webapps/pjecalc/pages/calculo/multas-indenizacoes.xhtml"
         ).read_text(encoding="latin-1")


def _schema():
    sp = importlib.util.spec_from_file_location("schema_v2_multas", RAIZ / "docs/schema-v2/99-pydantic-models.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


MA_FE = {"descricao": "MULTA POR LITIGÂNCIA DE MÁ-FÉ (ART. 793-C CLT)", "credor_devedor": "RECLAMANTE_RECLAMADO",
         "tipo_valor": "INFORMADO", "valor_brl": 963.76, "data_vencimento": "13/07/2026",
         "correcao_monetaria": "INDICE_TRABALHISTA", "aplicar_juros": False}


# ── schema ───────────────────────────────────────────────────────────────────

def test_schema_usa_os_values_reais_do_pjecalc_e_aceita_os_nomes_antigos():
    M = _schema().MultaIndenizacao
    m = M(**MA_FE)
    assert m.correcao_monetaria == "UTILIZAR_INDICE_TRABALHISTA" and m.aplicar_juros is False
    c = M(descricao="MULTA", tipo_valor="CALCULADO", aliquota_pct=2, tipo_base="PRINCIPAL_MENOS_CS")
    assert c.tipo_base == "PRINCIPAL_MENOS_CONTRIBUICAO_SOCIAL"
    assert M(descricao="MULTA", tipo_valor="CALCULADO", aliquota_pct=2, tipo_base="VALOR_CAUSA").tipo_base == "VALOR_CAUSA"
    # o que a tela da prévia gravava até 20/12/2026
    t = M(descricao="X", tipo_valor="INFORMADO", valor_brl=10, vencimento="01/02/2026",
          indice_correcao="OUTRO_INDICE", juros=True, outro_indice_correcao="IPCA")
    assert (t.data_vencimento, t.correcao_monetaria, t.aplicar_juros) == ("01/02/2026", "UTILIZAR_OUTRO_INDICE", True)


def test_schema_exige_o_que_o_formulario_exige():
    M = _schema().MultaIndenizacao
    with pytest.raises(Exception, match="data_vencimento"):
        M(descricao="X", tipo_valor="INFORMADO", valor_brl=10)
    with pytest.raises(Exception, match="terceiro_nome"):
        M(descricao="X", credor_devedor="TERCEIRO_RECLAMADO", tipo_valor="INFORMADO", valor_brl=10,
          data_vencimento="01/02/2026")
    with pytest.raises(Exception):
        M(descricao="X", tipo_valor="CALCULADO", aliquota_pct=2, tipo_base="SALARIO")


# a versão do PJE-Calc muda com o pjecalc-dist: achar o jar pelo padrão do nome
JAR_NEGOCIO = next((RAIZ / "pjecalc-dist/tomcat/webapps/pjecalc/WEB-INF/lib").glob("pjecalc-negocio-*.jar"))


def test_values_do_schema_existem_no_jar_e_no_formulario():
    """Os values do schema são os nomes das constantes dos enums do PJE-Calc."""
    for campo in ('id="descricao"', 'maxlength="60"', 'id="credorDevedor"', 'id="valor"', 'id="tipoBaseMulta"',
                  'id="aliquota"', 'id="dataVencimento"', 'id="valor2"', 'id="correcaoMonetaria"',
                  'id="aplicarJuros"', 'id="incluir"', 'id="salvar"', 'id="cancelar"'):
        assert campo in XHTML, campo
    assert 'id="identificacao"' not in XHTML  # não é campo desta versão
    jar = JAR_NEGOCIO
    z = zipfile.ZipFile(jar)
    base = z.read("br/jus/trt8/pjecalc/negocio/constantes/BaseParaApuracaoDeMultaEnum.class")
    for v in (b"PRINCIPAL", b"PRINCIPAL_MENOS_CONTRIBUICAO_SOCIAL",
              b"PRINCIPAL_MENOS_CONTRIBUICAO_SOCIAL_MENOS_PREVIDENCIA_PRIVADA", b"VALOR_CAUSA"):
        assert v in base
    idx = z.read("br/jus/trt8/pjecalc/negocio/constantes/OpcaoDeIndiceDeCorrecaoEnum.class")
    assert b"UTILIZAR_INDICE_TRABALHISTA" in idx and b"UTILIZAR_OUTRO_INDICE" in idx


# ── normalizer ───────────────────────────────────────────────────────────────

def test_normalizer_limita_descricao_e_guarda_a_aliquota_da_sentenca():
    longa = "MULTA POR LITIGÂNCIA DE MÁ-FÉ PREVISTA NO ARTIGO 793-C DA CONSOLIDAÇÃO DAS LEIS DO TRABALHO"
    d = {"multas_indenizacoes": [dict(MA_FE, descricao=longa)],
         "honorarios": [{"tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMADO", "aliquota_pct": 10.0,
                         "excluir_multas_da_base": True},
                        {"tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMANTE", "aliquota_pct": 5.0}]}
    out = normalize_v2_json(d)
    desc = out["multas_indenizacoes"][0]["descricao"]
    assert len(desc) <= 60 and longa.startswith(desc.rstrip("…"))
    h0, h1 = out["honorarios"]
    assert h0["aliquota_sentenca_pct"] == 10.0 and not h1.get("aliquota_sentenca_pct")
    # desmarcado depois de ajustado: a alíquota da sentença volta
    h0.update(aliquota_pct=8.62, excluir_multas_da_base=False)
    h0 = normalize_v2_json(out)["honorarios"][0]
    assert h0["aliquota_pct"] == 10.0 and h0["aliquota_sentenca_pct"] is None


# ── bot ──────────────────────────────────────────────────────────────────────

def _fase() -> str:
    return BOT[BOT.index("    def _registrar_pendencia_multa"):BOT.index("    def fase_honorarios(self)")]


def test_bot_espera_o_formulario_e_verifica_o_save():
    f = _fase()
    abre = f[f.index('self.log("  ✓ click incluir")'):]
    # o formulário é CONFIRMADO pelo campo descricao antes de qualquer preenchimento
    assert abre.index("wait_for_selector(\"input[id$=':descricao']\"") < abre.index("self._lancar_multa(m)")
    assert "_aguardar_servidor_ocioso(\"pré-Multas e Indenizações\")" in f
    assert "dataVencimentoInputDate" in f and '_preencher("dataVencimento",' not in f
    assert '_multa_radio("correcaoMonetaria"' in f and '_selecionar("correcaoMonetaria"' not in f
    assert "select[id$=':tipoBaseMulta']" in f and "aplicarJuros" in f
    assert "_aguardar_operacao_sucesso" in f and "_multas_na_listagem()" in f
    assert "for tentativa in range(1, 4)" in f and "input[id$=':cancelar']" in f
    assert "🛑" in f and "_registrar_pendencia_multa(desc" in f
    # nenhuma falha de campo é só aviso: cada uma entra em `falhas`
    assert f.count("falhas.append(") >= 10


def test_gate_pos_pjc_acusa_multa_da_previa_ausente_do_pjc():
    g = BOT[BOT.index("# ── Multas e Indenizações: prévia × PJC (20/12/2026) ──"):]
    g = g[:g.index("# ── #80-CU")]
    assert 'root.findall("multas/Set/Multa")' in g and 'res["multas_nao_lancadas"] = _pm' in g
    assert 'res["ok"] = False' in g
    assert "res.get(\"multas_nao_lancadas\", [])" in BOT


# ── leitura e conferência do PJC ─────────────────────────────────────────────

def _pjc(multas="", aliq="10.00", base_hon="6963.76", valor_hon="696.38"):
    xml = ("<?xml version='1.0' encoding='ISO-8859-1'?><Calculo><id>1</id>"
           "<dataDeLiquidacao>1798686000000</dataDeLiquidacao><hashCodeLiquidacao>x</hashCodeLiquidacao>"
           "<verbas><Set></Set></verbas>"
           f"<multas><Set>{multas}</Set></multas>"
           "<honorarios><Set><Honorario><id>1</id><descricao>HONORARIOS</descricao>"
           "<tipoHonorario>SUCUMBENCIAIS</tipoHonorario><tipoDeDevedor>RECLAMADO</tipoDeDevedor>"
           f"<tipoValor>CALCULADO</tipoValor><valor>{valor_hon}</valor><aliquota>{aliq}</aliquota>"
           f"<baseParaApuracao>BRUTO</baseParaApuracao><baseHonorario>{base_hon}</baseHonorario>"
           "</Honorario></Set></honorarios></Calculo>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("PROCESSO_00010979820265070003_CALCULO_1.PJC", xml.encode("iso-8859-1"))
    return buf.getvalue()


MULTA_XML = ("<Multa><id>7</id><descricao>MULTA POR LITIG&#194;NCIA DE M&#193;-F&#201; (ART. 793-C CLT)</descricao>"
             "<tipoCredorDevedor>RECLAMANTE_RECLAMADO</tipoCredorDevedor><nomeTerceiro>null</nomeTerceiro>"
             "<tipoValorDaMulta>INFORMADO</tipoValorDaMulta><valorMulta>963.76</valorMulta>"
             "<dataVencimentoMulta>1783911600000</dataVencimentoMulta>"
             "<opcaoIndiceDeCorrecaoDaMulta>UTILIZAR_INDICE_TRABALHISTA</opcaoIndiceDeCorrecaoDaMulta>"
             "<aplicarJurosSobreMulta>false</aplicarJurosSobreMulta><aliquotaMulta>null</aliquotaMulta>"
             "<tipoBaseMulta>null</tipoBaseMulta><baseMulta>null</baseMulta>"
             "<indiceCorrecaoMulta>1.0000000000</indiceCorrecaoMulta><taxaJurosMulta>null</taxaJurosMulta></Multa>")

PREVIA = {"multas_indenizacoes": [dict(MA_FE)],
          "honorarios": [{"tipo_honorario": "SUCUMBENCIAIS", "tipo_devedor": "RECLAMADO", "tipo_valor": "CALCULADO",
                          "aliquota_pct": 10.0, "base_para_apuracao": "BRUTO"}]}


def test_resumo_le_as_multas_e_o_total():
    r = L.resumo(_pjc(MULTA_XML))
    assert "multas" in L.SECOES
    (m,) = r["multas"]
    assert m["descricao"].startswith("MULTA POR LITIGÂNCIA") and m["valor"] == 963.76
    assert m["vencimento"] == "13/07/2026" and m["aplicar_juros"] is False and m["total"] == 963.76
    assert L.multas_na_base_do_bruto(r["multas"]) == 963.76
    # a devida ao reclamado sai do bruto; a de terceiro não entra
    assert L.multas_na_base_do_bruto([{"credor_devedor": "RECLAMADO_RECLAMANTE", "total": 100.0},
                                      {"credor_devedor": "TERCEIRO_RECLAMADO", "total": 50.0}]) == -100.0


def test_conferencia_acusa_multa_ausente_e_campo_divergente():
    cv = L.conferir_valores(PREVIA, L.resumo(_pjc("")))  # o caso real: PJC sem a multa
    assert cv["ok"] is False
    assert any(p["tipo"] == "multas" and p["encontrado"] == "não existe no PJC" for p in cv["pendencias"])
    cv = L.conferir_valores(PREVIA, L.resumo(_pjc(MULTA_XML)))
    assert not [p for p in cv["pendencias"] if p["tipo"] == "multas"]
    assert cv["numeros"]["multas"][0]["total"] == 963.76
    com_juros = MULTA_XML.replace("<aplicarJurosSobreMulta>false", "<aplicarJurosSobreMulta>true")
    cv = L.conferir_valores(PREVIA, L.resumo(_pjc(com_juros)))
    assert [p["campo"] for p in cv["pendencias"] if p["tipo"] == "multas"] == ["aplicar juros"]
    # multa no PJC que a prévia não tem
    cv = L.conferir_valores(dict(PREVIA, multas_indenizacoes=[]), L.resumo(_pjc(MULTA_XML)))
    assert any(p["esperado"] == "não prevista na prévia" for p in cv["pendencias"])


# ── honorários sem as multas na base ─────────────────────────────────────────

def test_base_bruto_dos_honorarios_soma_as_multas_do_reclamante_no_pjecalc():
    """Premissa lida no bytecode (2.14.0 e 2.16.0): `calcularBrutoDevidoAoReclamante` chama
    `getValorTotalMultasDoTipoReclamanteReclamado`."""
    z = zipfile.ZipFile(JAR_NEGOCIO)
    calc = z.read("br/jus/trt8/pjecalc/negocio/dominio/calculo/Calculo.class")
    assert b"calcularBrutoDevidoAoReclamante" in calc and b"getValorTotalMultasDoTipoReclamanteReclamado" in calc
    hon = z.read("br/jus/trt8/pjecalc/negocio/dominio/calculo/honorarios/MaquinaDeCalculoDeHonorarios.class")
    assert b"calcularBrutoDevidoAoReclamante" in hon


def test_aliquota_ajustada_depois_da_liquidacao_e_estavel_na_reexecucao():
    previa = {"multas_indenizacoes": [dict(MA_FE)],
              "honorarios": [dict(PREVIA["honorarios"][0], excluir_multas_da_base=True, aliquota_sentenca_pct=10.0)]}
    assert H.calcular(PREVIA, L.resumo(_pjc(MULTA_XML))) is None  # sem a marca, nada muda
    r = H.calcular(previa, L.resumo(_pjc(MULTA_XML)))
    (l,) = r["linhas"]
    assert l["multas_na_base"] == 963.76 and l["aliquota_a_lancar_pct"] == 8.62 and l["valor_exato"] == 600.0
    assert r["ha_ajuste"] and abs(l["diferenca"]) <= 6963.76 * 0.00005 + 0.01
    feitas = H.aplicar_na_previa(previa, r)
    assert feitas and previa["honorarios"][0]["aliquota_pct"] == 8.62
    assert previa["honorarios"][0]["aliquota_sentenca_pct"] == 10.0
    # reexecução: o PJC já traz 8,62% → nada a ajustar, e a conferência fecha
    pjc2 = _pjc(MULTA_XML, aliq="8.62", valor_hon="600.28")
    r2 = H.calcular(previa, L.resumo(pjc2))
    assert not r2["ha_ajuste"] and H.aplicar_na_previa(previa, r2) == []
    cv = L.conferir_valores(previa, L.resumo(pjc2))
    assert not [p for p in cv["pendencias"] if p["tipo"] == "honorarios"]
    # e acusa se a alíquota cheia ficou no PJC com a multa na base
    cv = L.conferir_valores(previa, L.resumo(_pjc(MULTA_XML)))
    assert any("sem as multas na base" in p["campo"] for p in cv["pendencias"])


# ── prompt e tela ────────────────────────────────────────────────────────────

def test_prompt_ensina_as_bases_e_a_regra_das_custas():
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    sec = P[P.index("## 8.5 Multas e Indenizações"):P.index("## 8.6 Correção")]
    for t in ("NO MÁXIMO 60", "VALOR_CAUSA", "PRINCIPAL_MENOS_CONTRIBUICAO_SOCIAL", "art. 793-C",
              "APURE o valor e lance como INFORMADO", "excluir_multas_da_base",
              "NUNCA use `BRUTO_DEVIDO_AO_RECLAMANTE_MAIS_DEBITOS_RECLAMADO`"):
        assert t in sec, t
    assert "PRINCIPAL_MENOS_CS " not in sec and '"INDICE_TRABALHISTA"' not in sec


def test_tela_da_previa_grava_os_campos_que_o_bot_le():
    html = (RAIZ / "templates/previa_v2.html").read_text(encoding="utf-8")
    js = html[html.index("function renderMultas()"):html.index("function adicionarMulta()")]
    for campo in (".data_vencimento=", ".correcao_monetaria=", ".aplicar_juros=", ".tipo_base=", 'maxlength="60"'):
        assert campo in js, campo
    for antigo in (".vencimento=", ".indice_correcao=", ".juros=", ".base=", "RECLAMANTE_E_RECLAMADO"):
        assert antigo not in js, antigo
    assert "['VALOR_CAUSA', 'Valor Corrigido da Causa']" in html


# ── tabelas de índices paradas ───────────────────────────────────────────────

def test_relatorio_com_ultima_taxa_anterior_a_liquidacao_gera_aviso():
    import datetime as dt
    pag = ["Período do Cálculo: 10/02/2026 a 16/06/2026 Data Ajuizamento: 13/07/2026 Data Liquidação: 31/12/2026",
           "1. Valores corrigidos pelo índice 'IPCA', acumulado a partir do mês subsequente ao vencimento, "
           "conforme súmula nº 381 do TST. Última taxa 'IPCA' relativa a 02/2026."]
    t = L.taxas_do_relatorio(pag, hoje=dt.date(2026, 12, 20))
    assert t["desatualizado"] and t["ultimas_taxas"] == [{"indice": "IPCA", "competencia": "02/2026"}]
    assert "IPCA até 02/2026" in t["aviso"] and "31/12/2026" in t["aviso"]
    # índice pós-fixado: taxa de outubro para liquidação em dezembro ainda não é atraso
    em_dia = [pag[0], pag[1].replace("02/2026", "10/2026")]
    assert L.taxas_do_relatorio(em_dia, hoje=dt.date(2026, 12, 20))["desatualizado"] is False
    assert L.taxas_do_relatorio(["sem frase nenhuma"]) is None
