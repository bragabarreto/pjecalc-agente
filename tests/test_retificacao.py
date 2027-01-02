"""Retificar cálculo (embargos de declaração): comparação com a planilha dos autos,
origem do .PJC, plano, recusa sem o sim do usuário, original intacto, separação
entre índice novo e correção, sigilo antes e depois do encerramento.

Processo e partes fictícios. O PJE-Calc é substituído por um dublê: a função
nunca monta .PJC — só entrega uma cópia ao acionador e confere o que ele devolve.
"""
import datetime as dt
import hashlib
import io
import json
import re
import zipfile

import pytest

from modules import cofre_sessao as C
from modules import encerramento as E
from modules import pjc_leitura as L
from modules import retificacao as R
from modules import sigilo_sessao as S
from tests.test_cofre_sessao import loja  # noqa: F401
from tests.test_partes_pje import NUM, cen  # noqa: F401
from tests.test_webapp_mcp import amb  # noqa: F401

BRT = dt.timezone(dt.timedelta(hours=-3))
VERBA = "HORAS EXTRAS 50%"
BRUTO = 8452.89
INDICE, CORRECAO = 120.00, -310.50          # o que o dublê do PJE-Calc acrescenta ao bruto em cada liquidação
AUTOS = {"numero_calculo": "7", "data_liquidacao": "11/12/2026",
         "totais": {"Bruto Devido ao Reclamante": BRUTO, "Líquido Devido ao Reclamante": 8000.00}}
AJUSTES = [{"verba": "horas extras 50%", "competencia": "11/2025", "campo": "quantidade", "valor": 12,
            "motivo": "Embargos acolhidos: em novembro de 2025 são 12 horas extras, não 20."}]


def _ms(d: str) -> int:
    dia, mes, ano = (int(x) for x in d.split("/"))
    return int(dt.datetime(ano, mes, dia, tzinfo=BRT).timestamp() * 1000)


def _pjc(qtd_nov="20.0000", bruto=BRUTO, liquidado=True) -> bytes:
    ocs = "".join(
        f"<OcorrenciaDeVerba><id>{i}</id><dataInicial>{_ms(d)}</dataInicial><dataFinal>{_ms(d)}</dataFinal>"
        f"<quantidade>{q}</quantidade><devido>{float(q) * 15:.2f}</devido><pago>0E-25</pago><ativo>true</ativo>"
        "</OcorrenciaDeVerba>"
        for i, (d, q) in enumerate((("01/10/2025", "20.0000"), ("01/11/2025", qtd_nov), ("01/12/2025", "20.0000")), 11))
    xml = f"""<?xml version="1.0" encoding="ISO-8859-1"?>
<Calculo><id>7</id>{'<hashCodeLiquidacao>ABC</hashCodeLiquidacao>' if liquidado else ''}
<dataAdmissao>{_ms('02/01/2025')}</dataAdmissao><dataDemissao>{_ms('09/09/2026')}</dataDemissao>
<dataDeLiquidacao>{_ms('11/12/2026')}</dataDeLiquidacao>
<verbas><Set><Calculada><id>1</id><nome>{VERBA}</nome><descricao>{VERBA}</descricao>
<incidenciaINSS>true</incidenciaINSS><incidenciaIRPF>true</incidenciaIRPF><incidenciaFGTS>true</incidenciaFGTS>
<ocorrenciaDePagamento>MENSAL</ocorrenciaDePagamento><gerarPrincipal>DEVIDO</gerarPrincipal>
<periodoInicial>{_ms('01/10/2025')}</periodoInicial><periodoFinal>{_ms('31/12/2025')}</periodoFinal><ativo>true</ativo>
<comporPrincipal>SIM</comporPrincipal><ocorrencias><List>{ocs}</List></ocorrencias></Calculada></Set></verbas>
<custasJudiciais><CustasJudiciais><baseParaCustasCalculadas>BRUTO_DEVIDO_AO_RECLAMANTE</baseParaCustasCalculadas>
<valorConhecimentoDoReclamado>{bruto * 0.02:.2f}</valorConhecimentoDoReclamado>
<valorBaseCustasCalculadas>{bruto:.2f}</valorBaseCustasCalculadas></CustasJudiciais></custasJudiciais></Calculo>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("PROCESSO_T_CALCULO_7.PJC", xml.encode("iso-8859-1"))
    return buf.getvalue()


def _br(v: float) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _pdf(bruto=BRUTO, liquido=8000.00, ipca="10/2026") -> bytes:
    return ("%PDF" + f"Processo: {NUM}  Cálculo: 7\n"
            "Período do Cálculo: 02/01/2025 a 09/09/2026 Data Ajuizamento: 01/10/2026 Data Liquidação: 11/12/2026\n"
            f"Bruto Devido ao Reclamante {_br(bruto)}\nLíquido Devido ao Reclamante {_br(liquido)}\n"
            f"Última taxa 'IPCA' relativa a {ipca}\n").encode("utf-8")


@pytest.fixture
def ret(cen, loja, monkeypatch):
    """Ambiente da retificação: leitura do "PDF" de teste, execução na hora, dublê do PJE-Calc."""
    W2, WE, tmp = loja
    monkeypatch.setattr(L, "texto_do_pdf", lambda caminho: C.bytes_de(caminho)[4:].decode("utf-8").split("\f"))
    monkeypatch.setattr(R, "_disparar", lambda fn, *a: fn(*a))
    monkeypatch.setattr(cen.M, "_calculo", lambda s: None)
    R._em_curso.clear()
    chamadas = []

    def pjecalc(copia, ajustes, data_liquidacao, pasta, sid, log, aplica=True):
        chamadas.append({"copia": copia.read_bytes(), "ajustes": ajustes, "data": data_liquidacao, "sid": sid})
        log("importado; liquidado; ajustado; liquidado")
        qtd = f"{ajustes[0]['depois']:.4f}" if aplica else "20.0000"
        saida = {}
        for nome, dados, pdf in (("base", _pjc(bruto=BRUTO + INDICE), _pdf(BRUTO + INDICE, 8100.00, "11/2026")),
                                 ("retificado", _pjc(qtd, BRUTO + INDICE + CORRECAO),
                                  _pdf(BRUTO + INDICE + CORRECAO, 7800.00, "11/2026"))):
            (pasta / f"saida_{nome}.pjc").write_bytes(dados)
            (pasta / f"saida_{nome}.pdf").write_bytes(pdf)
            saida[nome] = {"pjc": pasta / f"saida_{nome}.pjc", "pdf": pasta / f"saida_{nome}.pdf"}
        return saida
    R.registrar_acionador(pjecalc)
    yield type("Ret", (), {"cen": cen, "tmp": tmp, "chamadas": chamadas, "pjecalc": staticmethod(pjecalc)})
    R.registrar_acionador(None)
    R._em_curso.clear()


def _guarda_calculo(cen, tmp, sigilo=None, pdf=True, bruto=BRUTO):
    """Um cálculo liquidado guardado pelo Agente: .PJC, relatório e registro da execução."""
    if sigilo:
        S.marcar(cen.sid, sigilo, "t")
    exp = tmp / "exports"
    exp.mkdir(exist_ok=True)
    pjc = exp / "PROCESSO_T_20261211_175400.pjc"
    pjc.write_bytes(C.fecha(cen.sid, _pjc(bruto=bruto)))
    if pdf:
        pjc.with_suffix(".pdf").write_bytes(C.fecha(cen.sid, _pdf(bruto)))
    (tmp / "previa" / "logs").mkdir(exist_ok=True)
    (tmp / "previa" / "logs" / f"{cen.sid}_automation.log").write_text(
        "\n".join(C.fecha_linha(cen.sid, l) for l in ("===== RUN 2026-12-11T17:20:00 =====", f"PJC_GERADO:{pjc}")) + "\n",
        encoding="utf-8")
    return pjc


def _ids(txt):
    return (re.search(r"sessao=([0-9a-f-]{36})", txt)[1], re.search(r"retificacao=(r\w+)", txt)[1],
            re.search(r"codigo_do_plano=(\w+)", txt)[1])


def _envia(cen, pjc: bytes, pdf: bytes, **a):
    txt, erro = cen.usa("pjecalc_enviar_arquivo", **a)
    assert not erro, txt
    codigo = re.search(r"/mcp/envio/(\S+)", txt)[1]
    arquivos = [("documentos", ("PROCESSO_T_CALCULO_7.PJC", pjc, "application/octet-stream"))]
    if pdf:
        arquivos.append(("documentos", ("relatorio.pdf", pdf, "application/pdf")))
    assert cen.anon.post(f"/mcp/envio/{codigo}", files=arquivos).status_code == 200
    return codigo


def _pasta(tmp, sid):
    return tmp / "previa" / "retificacoes" / sid


# ── comparação com a planilha dos autos ─────────────────────────────────────

def test_identidade_do_relatorio_e_hora_so_quando_os_dois_lados_trazem():
    pag = _pdf()[4:].decode().split("\f")
    assert R.identidade_do_relatorio(pag) == {"numero_calculo": "7", "data_liquidacao": "11/12/2026", "hora_liquidacao": None}
    c = R.comparar_com_autos(R.validar_autos({**AUTOS, "hora_liquidacao": "14:54"}), pag, "11/12/2026")
    assert c["coincide"] and c["hora_nao_comparada"]
    com_hora = [pag[0].replace("Data Liquidação: 11/12/2026", "Data Liquidação: 11/12/2026 14:54")]
    assert R.comparar_com_autos(R.validar_autos({**AUTOS, "hora_liquidacao": "14:54"}), com_hora, None)["coincide"]
    c = R.comparar_com_autos(R.validar_autos({**AUTOS, "hora_liquidacao": "09:10"}), com_hora, None)
    assert not c["coincide"] and [i["item"] for i in c["itens"] if not i["igual"]] == ["hora da liquidação"]
    with pytest.raises(R.Recusa, match="totais"):
        R.validar_autos({"numero_calculo": "7", "data_liquidacao": "11/12/2026"})


def test_calculo_igual_ao_do_banco_usa_o_pjc_guardado_e_so_prepara(ret):
    cen, tmp = ret.cen, ret.tmp
    pjc = _guarda_calculo(cen, tmp)
    antes = pjc.read_bytes()
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)
    assert not erro, txt
    assert "é a mesma guardada no Agente" in txt and "NADA FOI ALTERADO" in txt
    assert "Quantidade: de 20,00 para 12,00" in txt and "Embargos acolhidos" in txt
    sid, rid, codigo = _ids(txt)
    assert sid == cen.sid and ret.chamadas == []                 # o PJE-Calc não foi acionado
    assert pjc.read_bytes() == antes
    assert sorted(f.name for f in (_pasta(tmp, sid) / rid).iterdir()) == ["origem.pdf", "origem.pjc", "plano.json"]
    txt, erro = cen.usa("pjecalc_retificar_resultado", sessao=cen.sid)
    assert not erro and "ainda não executada" in txt and codigo in txt


@pytest.mark.parametrize("autos, diferente", [
    ({**AUTOS, "totais": {"Bruto Devido ao Reclamante": 8452.90}}, "total — Bruto Devido ao Reclamante"),
    ({**AUTOS, "numero_calculo": "8"}, "número do cálculo"),
    ({**AUTOS, "data_liquidacao": "12/12/2026"}, "data da liquidação"),
    ({**AUTOS, "totais": {"Total Devido pelo Reclamado": 9000.00}}, "total — Total Devido pelo Reclamado"),
])
def test_calculo_diferente_do_banco_pede_os_arquivos(ret, autos, diferente):
    cen, tmp = ret.cen, ret.tmp
    _guarda_calculo(cen, tmp)
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=autos, ajustes=AJUSTES)
    assert not erro, txt
    assert "NÃO dá para usar" in txt and "não é igual à guardada" in txt and "JUNTADOS AO PROCESSO" in txt
    assert f"- {diferente}:" in txt and "DIFERENTE" in txt
    assert not _pasta(tmp, cen.sid).exists() and ret.chamadas == []


def test_sem_relatorio_guardado_ou_sem_dados_dos_autos_nao_presume_igualdade(ret):
    cen, tmp = ret.cen, ret.tmp
    _guarda_calculo(cen, tmp, pdf=False)
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)
    assert not erro and "relatório em PDF não está guardado" in txt
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, ajustes=AJUSTES)
    assert erro and "planilha juntada ao processo" in txt
    assert not _pasta(tmp, cen.sid).exists()


def test_sem_calculo_salvo_pede_os_arquivos_e_com_eles_abre_sessao_propria(ret):
    cen, tmp = ret.cen, ret.tmp
    txt, erro = cen.usa("pjecalc_retificar_preparar", autos=AUTOS, ajustes=AJUSTES)
    assert not erro and "não há cálculo liquidado guardado" in txt
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)
    assert not erro and "não há cálculo liquidado guardado" in txt     # sessão sem execução
    so_pjc = _envia(cen, _pjc(), b"")
    txt, erro = cen.usa("pjecalc_retificar_preparar", ajustes=AJUSTES, envio=so_pjc)
    assert erro and "DOIS arquivos" in txt and "só o .PJC" in txt
    envio = _envia(cen, _pjc(), _pdf())
    txt, erro = cen.usa("pjecalc_retificar_preparar", ajustes=AJUSTES, envio=envio)
    assert not erro, txt
    sid, rid, codigo = _ids(txt)
    assert sid != cen.sid and "arquivos enviados pelo usuário" in txt
    assert C.bytes_de(_pasta(tmp, sid) / rid / "origem.pjc") == _pjc()
    assert cen.M._envio_ler(envio) is None                             # o envio foi consumido
    txt, erro = cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo,
                        confirmado_pelo_usuario=True)
    assert not erro, txt
    txt, erro = cen.usa("pjecalc_retificar_resultado", sessao=sid, retificacao=rid)
    assert not erro and "Retificação concluída" in txt


def test_pjc_nao_liquidado_e_ajuste_fora_do_alcance_sao_recusados(ret):
    cen, tmp = ret.cen, ret.tmp
    _guarda_calculo(cen, tmp)
    envio = _envia(cen, _pjc(liquidado=False), _pdf())
    txt, erro = cen.usa("pjecalc_retificar_preparar", ajustes=AJUSTES, envio=envio)
    assert erro and "não está liquidado" in txt
    for ajuste, trecho in (
            ({"campo": "periodo"}, "não é um ajuste que esta função faz"),
            ({"verba": "ADICIONAL NOTURNO"}, "não existe neste cálculo"),
            ({"competencia": "01/2026"}, "não tem ocorrência em 01/2026"),
            ({"motivo": ""}, "falta o motivo"),
            ({"valor": 20}, "Nenhum ajuste muda o cálculo"),
            ({"valor": -1}, "negativo")):
        txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=[{**AJUSTES[0], **ajuste}])
        assert erro and trecho in txt, txt
    assert not _pasta(tmp, cen.sid).exists()


# ── execução: só com o sim; original intacto; índice × correção ─────────────

def test_recusa_alterar_ou_liquidar_sem_o_sim_do_usuario(ret):
    cen, tmp = ret.cen, ret.tmp
    pjc = _guarda_calculo(cen, tmp)
    sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
    for a, trecho in (({"confirmado_pelo_usuario": False, "codigo_do_plano": codigo}, "só é feita com o sim do usuário"),
                      ({"confirmado_pelo_usuario": "sim", "codigo_do_plano": codigo}, "só é feita com o sim do usuário"),
                      ({"confirmado_pelo_usuario": True, "codigo_do_plano": "000000000000"}, "não confere com o plano"),
                      ({"confirmado_pelo_usuario": True, "codigo_do_plano": ""}, "não confere com o plano")):
        txt, erro = cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, **a)
        assert erro and trecho in txt, txt
    # plano refeito com outro ajuste: o código antigo (o sim antigo) não serve para o novo
    _, rid2, codigo2 = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS,
                                    ajustes=[{**AJUSTES[0], "valor": 5}])[0])
    assert codigo2 != codigo
    txt, erro = cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid2, codigo_do_plano=codigo,
                        confirmado_pelo_usuario=True)
    assert erro and "não confere com o plano" in txt
    R.registrar_acionador(None)                                   # sem o PJE-Calc instalado, nem com o sim
    txt, erro = cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo,
                        confirmado_pelo_usuario=True)
    assert erro and "ainda não está instalada" in txt
    assert ret.chamadas == [] and R.ler(sid, rid)["estado"] == "preparada"
    assert sorted(f.name for f in (_pasta(tmp, sid) / rid).iterdir()) == ["origem.pdf", "origem.pjc", "plano.json"]
    assert C.bytes_de(pjc) == _pjc()


def test_executa_com_o_sim_original_intacto_e_separa_indice_novo_da_correcao(ret):
    cen, tmp = ret.cen, ret.tmp
    pjc = _guarda_calculo(cen, tmp)
    antes = hashlib.sha256(pjc.read_bytes()).hexdigest(), hashlib.sha256(pjc.with_suffix(".pdf").read_bytes()).hexdigest()
    sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
    txt, erro = cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo,
                        confirmado_pelo_usuario=True)
    assert not erro, txt
    # o PJE-Calc recebeu uma CÓPIA do original, os ajustes do plano e a data da liquidação original
    assert len(ret.chamadas) == 1 and ret.chamadas[0]["copia"] == _pjc() and ret.chamadas[0]["data"] == "11/12/2026"
    assert ret.chamadas[0]["ajustes"][0]["depois"] == 12.0
    # original intacto, no lugar; o retificado é outro arquivo
    assert (hashlib.sha256(pjc.read_bytes()).hexdigest(), hashlib.sha256(pjc.with_suffix(".pdf").read_bytes()).hexdigest()) == antes
    d = _pasta(tmp, sid) / rid
    assert sorted(f.name for f in d.iterdir()) == ["base.pdf", "base.pjc", "origem.pdf", "origem.pjc", "plano.json",
                                                   "resultado.json", "retificado.pdf", "retificado.pjc"]
    assert (d / "retificado.pjc").read_bytes() != pjc.read_bytes()
    r = R.ler(sid, rid)["resultado"]
    assert r["estado"] == "concluida" and r["original_intacto"] and r["falhas"] == []
    bruto = next(t for t in r["comparacao"]["totais"] if t["total"] == "Bruto devido ao reclamante (.PJC)")
    assert (bruto["original"], bruto["sem_alteracao"], bruto["retificado"]) == (BRUTO, round(BRUTO + INDICE, 2),
                                                                                 round(BRUTO + INDICE + CORRECAO, 2))
    assert bruto["efeito_indice"] == INDICE and bruto["efeito_correcao"] == CORRECAO
    liquido = next(t for t in r["comparacao"]["totais"] if t["total"].startswith("Líquido"))
    assert (liquido["efeito_indice"], liquido["efeito_correcao"]) == (100.00, -300.00)
    # a quantidade corrigida só aparece no efeito da correção, nunca no do índice
    assert not any("11/2025" in json.dumps(x) for x in r["comparacao"]["indice"])
    assert any("11/2025" in json.dumps(x) for x in r["comparacao"]["correcao"])
    assert r["comparacao"]["ultimas_taxas"] == {"original": [{"indice": "IPCA", "competencia": "10/2026"}],
                                                "sem_alteracao": [{"indice": "IPCA", "competencia": "11/2026"}]}
    txt, erro = cen.usa("pjecalc_retificar_resultado", sessao=sid, retificacao=rid)
    assert not erro and "índice novo: 120,00; correção: -310,50" in txt and "original está intacto" in txt
    txt, erro = cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo,
                        confirmado_pelo_usuario=True)
    assert erro and "já foi executada" in txt and len(ret.chamadas) == 1


def test_resultado_do_pjecalc_sem_o_ajuste_nao_e_dado_como_concluido(ret, monkeypatch):
    cen, tmp = ret.cen, ret.tmp
    pjc = _guarda_calculo(cen, tmp)
    R.registrar_acionador(lambda *a: ret.pjecalc(*a, aplica=False))
    sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
    cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo, confirmado_pelo_usuario=True)
    txt, erro = cen.usa("pjecalc_retificar_resultado", sessao=sid, retificacao=rid)
    assert "NÃO foi concluída" in txt and "pedido 12,00, saiu 20,00" in txt and "está intacto" in txt
    assert C.bytes_de(pjc) == _pjc() and not R.em_curso(sid)

    def quebra(*a):
        raise RuntimeError("a página de Importação não abriu")
    R.registrar_acionador(quebra)
    sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
    cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo, confirmado_pelo_usuario=True)
    txt, _ = cen.usa("pjecalc_retificar_resultado", sessao=sid, retificacao=rid)
    assert "NÃO foi concluída" in txt and "Importação não abriu" in txt
    assert not (_pasta(tmp, sid) / rid / "trabalho").exists() and not R.em_curso(sid)


def test_a_funcao_nao_monta_pjc(ret):
    """Os únicos .PJC que a função grava são a cópia do original e os que o PJE-Calc devolveu."""
    cen, tmp = ret.cen, ret.tmp
    _guarda_calculo(cen, tmp)
    sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
    cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo, confirmado_pelo_usuario=True)
    d = _pasta(tmp, sid) / rid
    assert (d / "origem.pjc").read_bytes() == _pjc()
    assert (d / "base.pjc").read_bytes() == _pjc(bruto=BRUTO + INDICE)
    assert (d / "retificado.pjc").read_bytes() == _pjc("12.0000", BRUTO + INDICE + CORRECAO)


# ── sigilo ──────────────────────────────────────────────────────────────────

def test_sigiloso_antes_do_encerramento_usa_a_copia_cifrada_e_nada_fica_legivel(ret):
    cen, tmp = ret.cen, ret.tmp
    pjc = _guarda_calculo(cen, tmp, sigilo="segredo")
    assert pjc.read_bytes().startswith(C.MAGIA)
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)
    assert not erro and "na cópia cifrada" in txt, txt
    sid, rid, codigo = _ids(txt)
    txt, erro = cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo,
                        confirmado_pelo_usuario=True)
    assert not erro, txt
    d = _pasta(tmp, sid) / rid
    assert len(list(d.iterdir())) == 8
    for f in d.iterdir():
        b = f.read_bytes()
        assert b.startswith(C.MAGIA) and VERBA.encode() not in b and NUM.encode() not in b, f.name
    assert ret.chamadas[0]["copia"] == _pjc()                    # o PJE-Calc recebe a cópia aberta, em pasta temporária
    assert R.ler(sid, rid)["resultado"]["estado"] == "concluida"


def test_encerramento_apaga_a_retificacao_e_guarda_so_o_codigo_de_conferencia(ret):
    cen, tmp = ret.cen, ret.tmp
    from tests.test_partes_pje import _previa
    import modules.webapp_v2 as W2
    pjc = _guarda_calculo(cen, tmp, sigilo="segredo")
    W2._save_previa(cen.sid, _previa())
    sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
    cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo, confirmado_pelo_usuario=True)
    E.encerrar(cen.sid)
    assert not pjc.exists() and not _pasta(tmp, cen.sid).exists()
    sobras = [f for f in tmp.rglob("*") if f.is_file() and f.name not in ("chave", "acesso.json") and f.suffix != ".db"]
    assert sobras == [], sobras
    from infrastructure.database import SessaoSigilo, SessionLocal
    db = SessionLocal()
    try:
        marca = db.query(SessaoSigilo).filter_by(sessao_id=cen.sid).first()
        guardado = marca.codigos_pjc
    finally:
        db.close()
    codigos = json.loads(guardado)
    assert {c["sha256"] for c in codigos} == {hashlib.sha256(_pjc()).hexdigest(),
                                              hashlib.sha256(_pjc("12.0000", BRUTO + INDICE + CORRECAO)).hexdigest()}
    assert {c["tipo"] for c in codigos} == {"execucao", "retificacao"}
    assert all(set(c) == {"sha256", "tipo", "gerado"} for c in codigos)          # só o código e a data
    assert "PROCESSO" not in guardado and NUM not in guardado and VERBA not in guardado
    for nome in ("pjecalc_retificar_resultado", "pjecalc_retificar_executar"):
        txt, erro = cen.usa(nome, sessao=cen.sid, retificacao=rid, codigo_do_plano=codigo, confirmado_pelo_usuario=True)
        assert erro and "ENCERRADO" in txt


def test_sigiloso_depois_do_encerramento_sempre_pede_os_arquivos_e_confere_o_codigo(ret):
    cen, tmp = ret.cen, ret.tmp
    from tests.test_partes_pje import _previa
    import modules.webapp_v2 as W2
    _guarda_calculo(cen, tmp, sigilo="segredo")
    W2._save_previa(cen.sid, _previa())
    E.encerrar(cen.sid)
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)
    assert not erro and "sigiloso e já foi encerrado" in txt and "com o mesmo `sigilo`" in txt
    # o mesmo arquivo que o Agente gerou: reconhecido pelo código
    envio = _envia(cen, _pjc(), _pdf(), sigilo="segredo")
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, ajustes=AJUSTES, envio=envio)
    assert not erro and "é o mesmo que o Agente gerou" in txt, txt
    sid, rid, codigo = _ids(txt)
    assert sid != cen.sid and S.nivel(sid) == "segredo"          # sessão nova, com a mesma marca
    for f in (_pasta(tmp, sid) / rid).iterdir():
        assert f.read_bytes().startswith(C.MAGIA), f.name
    # arquivo alterado depois: aceito (é o dos autos), mas avisado
    envio = _envia(cen, _pjc(bruto=9000.00), _pdf(9000.00), sigilo="segredo")
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, ajustes=AJUSTES, envio=envio)
    assert not erro and "NÃO é igual a nenhum dos que o Agente gerou" in txt
    # a sessão nova executa e depois é encerrada como qualquer cálculo sigiloso
    txt, erro = cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo,
                        confirmado_pelo_usuario=True)
    assert not erro, txt
    assert R.ler(sid, rid)["resultado"]["estado"] == "concluida"
    txt, erro = cen.usa("pjecalc_encerrar_sigiloso", sessao=sid, baixei_os_arquivos=True, confirmado_pelo_usuario=True)
    assert not erro and "Cálculo encerrado" in txt
    assert not _pasta(tmp, sid).exists() and R.codigos_guardados(sid)


def test_encerramento_espera_a_retificacao_em_curso(ret):
    cen, tmp = ret.cen, ret.tmp
    _guarda_calculo(cen, tmp, sigilo="documento")
    R._em_curso.add(cen.sid)
    with pytest.raises(E.NaoPode, match="retificação deste cálculo em execução"):
        E.encerrar(cen.sid)


def test_retificacao_de_outra_conta_nao_abre(ret, monkeypatch):
    """As três ferramentas passam pela mesma regra de dono da sessão das demais."""
    import modules.acesso as A
    cen, tmp = ret.cen, ret.tmp
    _guarda_calculo(cen, tmp)
    sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
    monkeypatch.setattr(A, "pode_ver", lambda s: False)          # como se a sessão fosse de outra conta
    for nome in ("pjecalc_retificar_preparar", "pjecalc_retificar_executar", "pjecalc_retificar_resultado"):
        txt, erro = cen.usa(nome, sessao=sid, retificacao=rid, codigo_do_plano=codigo, confirmado_pelo_usuario=True,
                            autos=AUTOS, ajustes=AJUSTES)
        assert erro and "Sessão não encontrada" in txt
    assert ret.chamadas == [] and R.ler(sid, rid)["estado"] == "preparada"


# ── etapa dentro do PJE-Calc (modules/retificacao_pjecalc.py) ────────────────

def test_totais_do_relatorio_pegam_so_o_valor_do_rotulo():
    """Linhas do quadro-resumo do Relatório do Cálculo 2.16.0 (caso fictício)."""
    pag = ["   Descrição do Bruto Devido ao Reclamante     Valor Corrigido      Juros     Total\n"
           "        Bruto Devido ao Reclamante 1.309,34            IRPF DEVIDO PELO RECLAMANTE        0,00\n"
           "        Total de Descontos  (67,50)                    Total Devido pelo Reclamado 1.618,90\n"
           "        Líquido Devido ao Reclamante 1.241,84\n"
           "   Composição de Base: Bruto Devido ao Reclamante\n"]
    assert R.valores_do_rotulo(pag, "Bruto Devido ao Reclamante") == [1309.34]
    assert R.valores_do_rotulo(pag, "Líquido Devido ao Reclamante") == [1241.84]
    assert R.valores_do_rotulo(pag, "Total Devido pelo Reclamado") == [1618.90]
    assert R.valores_do_rotulo(pag, "IRPF devido pelo reclamante") == [0.0]


def test_grade_de_ocorrencias_linha_formato_e_conferencia():
    from modules import retificacao_pjecalc as X
    assert X._br(4, 4) == "4,00" and X._br(12.5, 4) == "12,50" and X._br(1.3333, 4) == "1,3333"
    assert X._br(1234.5) == "1.234,50"
    assert X._num("1.234,50") == 1234.5 and X._num("") is None
    grade = [{"prefixo": "f:listagem:0", "data": "01/08/2024", "termoQuant": "10,00", "valorDevido": "", "valorPago": "50,00", "ativo": True},
             {"prefixo": "f:listagem:1", "data": "01/09/2024", "termoQuant": "4,00", "valorDevido": "60,00", "valorPago": "0,00", "ativo": False}]
    assert X._linha(grade, "09/2024", "V")["prefixo"] == "f:listagem:1"
    with pytest.raises(X.FalhaNoPJECalc):
        X._linha(grade, "10/2024", "V")
    with pytest.raises(X.FalhaNoPJECalc):                       # competência repetida: não adivinha
        X._linha(grade + [dict(grade[1])], "09/2024", "V")
    ok = lambda campo, v, i: X._confere(grade[i], {"campo": campo, "depois": v})
    assert ok("quantidade", 4, 1) and not ok("quantidade", 10, 1)
    assert ok("valor_pago", 50, 0) and ok("ativa", False, 1) and not ok("ativa", False, 0)
    assert not ok("valor_devido", 99.5, 0)                       # campo vazio = calculado, não confere


def test_conector_liga_a_etapa_do_pjecalc_e_a_variavel_desliga(monkeypatch):
    from modules import mcp_server, retificacao_pjecalc as X
    R.registrar_acionador(None)
    monkeypatch.setenv("PJECALC_RETIFICAR", "0")
    mcp_server._registrar_retificacao()
    assert R.acionador() is None
    monkeypatch.delenv("PJECALC_RETIFICAR")
    mcp_server._registrar_retificacao()
    assert R.acionador() is X.acionar
    R.registrar_acionador(None)


def test_copia_que_ficou_no_pjecalc_vai_ao_resultado_e_ao_encerramento(ret):
    """A exclusão automática da cópia importada falhou: o número fica no resultado
    (também quando a execução falha) e entra na exclusão do encerramento."""
    cen, tmp = ret.cen, ret.tmp
    _guarda_calculo(cen, tmp)

    def roda(acionador):
        R.registrar_acionador(acionador)
        sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
        cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo,
                confirmado_pelo_usuario=True)
        return sid, cen.usa("pjecalc_retificar_resultado", sessao=sid, retificacao=rid)[0]

    def deixa(*a):
        return {**ret.pjecalc(*a), "calculos_no_pjecalc": ["77"]}
    sid, txt = roda(deixa)
    assert "Retificação concluída" in txt and "cálculo nº 77" in txt

    def quebra(*a):
        e = RuntimeError("o PJE-Calc recusou a liquidação")
        e.calculos_no_pjecalc = ["78"]
        raise e
    sid, txt = roda(quebra)
    assert "NÃO foi concluída" in txt and "cálculo nº 78" in txt and "está intacto" in txt
    assert R.calculos_deixados_no_pjecalc(sid) == ["77", "78"]
    from modules import encerramento
    assert encerramento._no_pjecalc(sid)[1][-2:] == ["77", "78"]


def test_etapa_do_pjecalc_entra_e_sai_da_fila_unica(monkeypatch):
    import webapp
    from modules import retificacao_pjecalc as X
    visto = {}
    monkeypatch.setattr(X, "retificar", lambda *a: visto.update(
        fila=list(webapp._fila_exec), dono=webapp._automacao_global_lock.get("sessao")) or {"ok": True})
    assert X.acionar("c.pjc", [], "31/01/2027", ".", "s", print) == {"ok": True}
    assert visto == {"fila": [X.SESSAO_FILA], "dono": X.SESSAO_FILA}
    assert X.SESSAO_FILA not in webapp._fila_exec and not webapp._automacao_global_lock.get("sessao")


def test_mudanca_em_verba_que_nao_depende_do_ajuste_e_apontada():
    from modules import retificacao as R
    plano = [{"verba": "HORAS EXTRAS 50%", "competencia": "09/2024", "campo": "quantidade", "antes": 10, "depois": 4}]
    dif = [{"secao": "Verba", "item": "HORAS EXTRAS 50%", "competencia": "01/09/2024", "campo": "devido", "antes": 1, "depois": 2},
           {"secao": "Verba", "item": "13º SALÁRIO SOBRE HORAS EXTRAS 50%", "competencia": "20/12/2024", "campo": "devido", "antes": 1, "depois": 2},
           {"secao": "Verba", "item": "FÉRIAS + 1/3 SOBRE HORAS EXTRAS 50% E REPOUSO SEMANAL REMUNERADO E FERIADO", "competencia": "x", "campo": "devido", "antes": 1, "depois": 2},
           {"secao": "Totais", "item": "custas", "competencia": "", "campo": "valor", "antes": 1, "depois": 2}]
    assert R.mudancas_nao_pedidas(plano, dif) == []
    dif.append({"secao": "Verba", "item": "ADICIONAL NOTURNO 20%", "competencia": "01/09/2024", "campo": "devido", "antes": 5, "depois": 6})
    fora = R.mudancas_nao_pedidas(plano, dif)
    assert len(fora) == 1 and "ADICIONAL NOTURNO 20%" in fora[0]


def test_ajuste_de_parametro_usa_a_previa_e_so_pagina_ja_medida():
    previa = {"correcao_juros_multa": {"aplicar_juros_fase_pre_judicial": False, "juros": "TRD_SIMPLES"},
              "honorarios": [{"aliquota_pct": 0.05}]}
    item = R._item_parametro(previa, {"parametro": "correcao_juros_multa.aplicar_juros_fase_pre_judicial",
                                      "valor": True, "motivo": "embargos: juros desde o vencimento"}, 1, set())
    assert (item["secao"], item["fase"], item["antes"], item["depois"]) == (
        "parametro", "fase_correcao_juros_multa", False, True)
    nova = R.previa_com_parametros(previa, [item])
    assert nova["correcao_juros_multa"]["aplicar_juros_fase_pre_judicial"] is True
    assert previa["correcao_juros_multa"]["aplicar_juros_fase_pre_judicial"] is False    # a guardada não muda
    assert "de não para sim" in R.texto_do_plano({"id": "r", "data_liquidacao": "31/12/2026", "plano": [item], "codigo": "c"})
    assert R._conferir_ajustes([item], _pjc()) == []
    # página reaplicada não mexe em ocorrência de verba: se mexer, é mudança não pedida
    assert R.mudancas_nao_pedidas([item], [{"secao": "Verba", "item": "X", "competencia": "01/2026", "campo": "quantidade", "antes": 1, "depois": 2}])
    a = {"valor": 0.1, "motivo": "embargos"}
    with pytest.raises(R.Recusa, match="pjecalc_alterar_previa"):        # página não medida: caminho geral, pela prévia
        R._item_parametro(previa, {**a, "parametro": "historico_salarial.0.valor_brl"}, 1, set())
    h = R._item_parametro(previa, {**a, "parametro": "honorarios.0.aliquota_pct"}, 1, set())
    assert (h["fase"], h["limpar"]) == ("fase_honorarios", "li_calculo_honorarios")   # lista: exclui antes de recriar
    assert item["limpar"] is None
    # medidos em 01/01/2027: IR direto; Multas e Indenizações excluindo e recriando
    pv = {"imposto_de_renda": {"apurar_irpf": True}, "multas_indenizacoes": [{"valor_brl": 500.0}], "faltas": [{"justificada": False}]}
    assert R._item_parametro(pv, {"parametro": "imposto_de_renda.apurar_irpf", "valor": False, "motivo": "m"}, 1, set())["limpar"] is None
    assert R._item_parametro(pv, {"parametro": "multas_indenizacoes.0.valor_brl", "valor": 800.0, "motivo": "m"}, 1, set())["limpar"] \
        == "li_calculo_multas_e_indenizacoes"
    with pytest.raises(R.Recusa, match="pjecalc_alterar_previa"):        # faltas: a antiga permanece (medido)
        R._item_parametro(pv, {"parametro": "faltas.0.justificada", "valor": True, "motivo": "m"}, 1, set())
    with pytest.raises(R.Recusa, match="prévia do cálculo guardada"):    # sem prévia: ajuste no PJE-Calc
        R._item_parametro(None, {**a, "parametro": "correcao_juros_multa.juros"}, 1, set())
    with pytest.raises(R.Recusa, match="não existe na prévia"):
        R._item_parametro(previa, {**a, "parametro": "correcao_juros_multa.nao_existe.x"}, 1, set())
    with pytest.raises(R.Recusa, match="já está com esse valor"):
        R._item_parametro(previa, {"parametro": "correcao_juros_multa.juros", "valor": "TRD_SIMPLES", "motivo": "m"}, 1, set())


def test_salario_pago_na_contribuicao_social_entra_no_plano_e_e_conferido(monkeypatch):
    monkeypatch.setattr(R, "salarios_pagos_cs", lambda b: {"04/2026": 2000.0, "05/2026": 0.0})
    a = {"campo": "salario_pago", "competencia": "05/2026", "valor": 1500, "motivo": "embargos: salário pago em maio"}
    item = R._item_cs(b"", a, 1, set())
    assert (item["secao"], item["verba"], item["antes"], item["depois"]) == ("contribuicao_social", "Contribuição Social", 0.0, 1500.0)
    with pytest.raises(R.Recusa, match="não tem ocorrência em 06/2026"):
        R._item_cs(b"", {**a, "competencia": "06/2026"}, 1, set())
    assert R._conferir_ajustes([item], _pjc())                      # o .PJC que saiu traz 0,00 em maio: acusa
    monkeypatch.setattr(R, "salarios_pagos_cs", lambda b: {"05/2026": 1500.0})
    assert R._conferir_ajustes([item], _pjc()) == []


def test_tabela_das_paginas_cobre_todas_as_secoes_da_previa_e_todas_as_fases_existem():
    from modules import playwright_v2 as P
    for secao, pg in R.PAGINAS.items():
        assert pg["rota"] in ("direto", "limpar", "previa") and hasattr(P.PlaywrightAutomatorV2, pg["fase"]), secao
        assert pg["rota"] != "limpar" or pg.get("menu")
    campos = set(P.PreviaCalculoV2.model_fields) - {"meta", "liquidacao", "limitacao_inicial", "salarios_pagos_cs",
                                                    "salario_familia", "seguro_desemprego", "previdencia_privada",
                                                    "pensao_alimenticia"}
    assert not (campos - set(R.PAGINAS)), campos - set(R.PAGINAS)


def _pjc_com_jornada() -> bytes:
    """O .PJC de teste com um dia de jornada no cartão e a verba ligada a uma coluna dele."""
    buf = io.BytesIO(_pjc())
    with zipfile.ZipFile(buf) as z:
        nome = z.namelist()[0]
        xml = z.read(nome).decode("iso-8859-1")
    xml = xml.replace("<comporPrincipal>SIM</comporPrincipal>",
                      "<comporPrincipal>SIM</comporPrincipal><cartoes><CartaoDePontoDaVerba><id>1</id></CartaoDePontoDaVerba></cartoes>")
    xml = xml.replace("</Calculo>", "<apuracoes><ApuracaoCartaoDePonto><id>9</id><versao>0</versao><dataInicial>1761966000000</dataInicial>"
                      "<dataFinal>1764471600000</dataFinal></ApuracaoCartaoDePonto>"   # cartão de 01/11 a 30/11/2025
                      "<ApuracaoDiariaCartao><id>1</id></ApuracaoDiariaCartao></apuracoes></Calculo>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(nome, xml.encode("iso-8859-1"))
    return out.getvalue()


def test_jornada_por_horarios_so_em_calculo_com_jornada_diaria_e_no_formato_do_modelo_do_pjecalc():
    dia = {"data": "05/11/2025", "horarios": ["08:00", "12:00", "13:00", "21:00"]}
    with pytest.raises(R.Recusa, match="não tem jornada diária"):
        R.montar_plano(_pjc(), [{"jornada": [dia], "motivo": "decisão"}])
    for ruim, msg in (([{"data": "5/11", "horarios": []}], "inválida"), ([dia, dia], "duas vezes"),
                      ([{"data": "05/11/2025", "horarios": ["08:00"]}], "pares"),
                      ([{"data": "05/11/2025", "horarios": ["8h", "12h"]}], "pares")):
        with pytest.raises(R.Recusa, match=msg):
            R.montar_plano(_pjc_com_jornada(), [{"jornada": ruim, "motivo": "decisão"}])
    with pytest.raises(R.Recusa, match="motivo"):
        R.montar_plano(_pjc_com_jornada(), [{"jornada": [dia]}])
    # dia fora do período dos cartões: o PJE-Calc o ignora sem aviso (medido), então a função recusa
    with pytest.raises(R.Recusa, match="fora do período dos cartões de ponto deste cálculo .01/11/2025 a 30/11/2025"):
        R.montar_plano(_pjc_com_jornada(), [{"jornada": [{"data": "01/12/2025", "horarios": []}], "motivo": "decisão"}])
    folga = {"data": "04/11/2025", "horarios": []}
    (it,) = R.montar_plano(_pjc_com_jornada(), [{"jornada": [dia, folga], "motivo": "decisão"}])
    linhas = it["csv"].split("\r\n")
    assert linhas[0] == "Data;Entrada1;Saída1;Entrada2;Saída2;Entrada3;Saída3;Entrada4;Saída4;Entrada5;Saída5;Entrada6;Saída6"
    assert linhas[1] == "04/11/2025" + ";" * 12 and linhas[2] == "05/11/2025;08:00;12:00;13:00;21:00" + ";" * 8
    it["csv"].encode("latin-1")
    assert it["secao"] == "jornada" and it["verbas_do_cartao"] == [VERBA]
    assert "horários de 2 dia(s)" in R.texto_do_plano({"id": "r", "data_liquidacao": "11/12/2026", "plano": [it], "codigo": "c"})
    # só as verbas ligadas ao cartão (e os reflexos delas) podem mudar
    muda = lambda item: [{"secao": "Verba", "item": item, "competencia": "11/2025", "campo": "devido", "antes": 1, "depois": 2}]
    assert R.mudancas_nao_pedidas([it], muda(VERBA)) == [] and R.mudancas_nao_pedidas([it], muda("13º SALÁRIO SOBRE " + VERBA)) == []
    assert len(R.mudancas_nao_pedidas([it], muda("13º SALÁRIO"))) == 1
    assert R._conferir_ajustes([it], _pjc_com_jornada()) == []


def test_liquido_do_exequente_e_hora_do_rodape_sao_lidos_do_relatorio():
    """Teste no servidor (01/01/2027): "EXEQ. LÍQUIDO" não era achado por causa do ponto,
    e a hora só existe no rodapé ("Cálculo liquidado por ... em ... às ...")."""
    from modules import retificacao as R
    pag = ["   Cálculo:   1\n   Data Liquidação: 31/01/2027\n"
           "   EXEQ. LÍQUIDO                26.673,28 \n   INSS BENEFICIÁRIO    874,94\n"
           "   Cálculo liquidado por offline na versão 2.16.0 em 01/01/2027 às 14:20:00.   Pág. 1 de 22"]
    assert R.valores_do_rotulo(pag, "EXEQ. LÍQUIDO") == [26673.28]
    ident = R.identidade_do_relatorio(pag)
    assert ident["hora_liquidacao"] == "14:20" and ident["data_liquidacao"] == "31/01/2027"
    autos = R.validar_autos({"numero_calculo": "1", "data_liquidacao": "31/01/2027", "hora_liquidacao": "14:20:00",
                             "totais": {"EXEQ. LÍQUIDO": 26673.28}})
    c = R.comparar_com_autos(autos, pag, "31/01/2027")
    assert c["coincide"] and not c["hora_nao_comparada"]
    autos["hora_liquidacao"] = "09:05"
    assert not R.comparar_com_autos(autos, pag, "31/01/2027")["coincide"]


def test_liquidacao_da_retificacao_parte_da_pagina_verbas():
    """No servidor o clique em Liquidar dado de Dados do Cálculo (pós-importação) não abriu a tela."""
    import inspect
    from modules import retificacao_pjecalc as RP
    src = inspect.getsource(RP._abrir_liquidacao)
    assert src.index("li_calculo_verbas") < src.index("li_operacoes_liquidar")
    assert "range(1, 4)" in src and "_abrir_liquidacao(page, env, log)" in inspect.getsource(RP.liquidar)


def test_arquivos_retificados_ficam_junto_do_calculo_sem_prazo(tmp_path, monkeypatch, request):
    """Decisão do usuário (01/01/2027): o retificado fica no link do cálculo como 2º .PJC e 2º PDF, sem prazo."""
    import json
    from modules import retificacao as R
    import time
    monkeypatch.setenv("TZ", "UTC")            # o servidor roda em UTC
    time.tzset()
    request.addfinalizer(lambda: (monkeypatch.undo(), time.tzset()))
    monkeypatch.setattr(R, "pasta_da_sessao", lambda sid: tmp_path / sid)
    monkeypatch.setattr(R, "_ler_json", lambda arq: json.loads(arq.read_text()))
    sid = "11111111-1111-1111-1111-111111111111"
    for rid, estado, com_pdf in (("r20270101120000aaaa", "falhou", True), ("r20270101130000bbbb", "concluida", True),
                                 ("r20270102090000cccc", "concluida", False)):
        d = tmp_path / sid / rid
        d.mkdir(parents=True)
        (d / "plano.json").write_text(json.dumps({"id": rid, "estado": estado, "arquivo_original": "/x/PROCESSO_1_CALCULO_1.PJC"}))
        (d / "resultado.json").write_text(json.dumps({"concluida_em": "2027-01-01 13:05:00"}))
        (d / "retificado.pjc").write_bytes(b"x")
        if com_pdf:
            (d / "retificado.pdf").write_bytes(b"%PDF")
    arqs = R.arquivos_retificados(sid)
    assert [(a["id"], a["ordem"]) for a in arqs] == [("r20270101130000bbbb", 2), ("r20270102090000cccc", 3)]
    # o servidor grava em UTC (13:05); página, conversa e nome do arquivo mostram Brasília (10:05)
    assert arqs[0]["concluida_em"] == "2027-01-01 10:05:00"
    assert arqs[0]["nome_pjc"] == "PROCESSO_1_CALCULO_1_RETIFICADO_20270101_1005.PJC" and arqs[1]["pdf"] is None
    assert R.arquivo_retificado(sid, "r20270101120000aaaa", "pjc") is None          # a que falhou não é entregue
    assert R.arquivo_retificado(sid, "r20270102090000cccc", "pdf") is None
    t = R.texto_dos_arquivos(sid, "https://s", "r20270101130000bbbb")
    assert f"https://s/download/{sid}/retificado/r20270101130000bbbb/pjc" in t and "sem prazo" in t and "2º .PJC" in t
    src = open("webapp.py", encoding="utf-8").read()
    assert '"/download/{sessao_id}/retificado/{rid}/{tipo}"' in src
    assert "retificados-area" in open("modules/webapp_v2.py", encoding="utf-8").read()


# ── registro 22 da caixa de melhorias (01/01/2027) ──────────────────────────

def test_total_em_formato_brasileiro_e_aceito_ao_preparar(ret):
    """"5.403,12" era recusado com "não é número"."""
    assert [R._numero(x) for x in (5403.12, "5403.12", "5.403,12", "R$ 5.403,12", "1.234.567", "5.403")] == \
        [5403.12, 5403.12, 5403.12, 5403.12, 1234567.0, 5.403]
    for ruim in ("abc", "", None, True, "1,2,3", "5.4.3", "nan"):
        with pytest.raises(ValueError):
            R._numero(ruim)
    cen = ret.cen
    _guarda_calculo(cen, ret.tmp)
    autos = {**AUTOS, "totais": {"Bruto Devido ao Reclamante": _br(BRUTO), "Líquido Devido ao Reclamante": "R$ 8.000,00"}}
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=autos,
                        ajustes=[{**AJUSTES[0], "valor": "12,5"}])
    assert not erro and "codigo_do_plano=" in txt, txt
    txt, erro = cen.usa("pjecalc_retificar_preparar", sessao=cen.sid,
                        autos={**AUTOS, "totais": {"Bruto Devido ao Reclamante": "oito mil"}}, ajustes=AJUSTES)
    assert erro and "não é número" in txt


def test_falha_diz_em_que_passo_parou_e_mostra_o_fim_do_registro(ret):
    """A 1ª retificação real parou e o resultado só trazia a mensagem final."""
    from modules import retificacao_pjecalc as RP
    cen = ret.cen
    _guarda_calculo(cen, ret.tmp)

    def quebra(copia, plano, data, pasta, sid, log):
        for i in range(20):
            log(f"linha {i} do registro")
        e = RP.FalhaNoPJECalc("a grade de Ocorrências de \"X\" não abriu em três tentativas: sem resposta")
        e.passo = RP.PASSOS[2]
        raise e
    R.registrar_acionador(quebra)
    sid, rid, codigo = _ids(cen.usa("pjecalc_retificar_preparar", sessao=cen.sid, autos=AUTOS, ajustes=AJUSTES)[0])
    cen.usa("pjecalc_retificar_executar", sessao=sid, retificacao=rid, codigo_do_plano=codigo, confirmado_pelo_usuario=True)
    txt = cen.usa("pjecalc_retificar_resultado", sessao=sid, retificacao=rid)[0]
    assert "NÃO foi concluída" in txt and "Parou no passo: gravar os ajustes." in txt
    assert "Últimas linhas do registro" in txt and "linha 19 do registro" in txt and "linha 7 do registro" not in txt
    assert "está intacto" in txt


def test_etapa_do_pjecalc_marca_o_passo_na_falha(monkeypatch, tmp_path):
    from modules import retificacao_pjecalc as RP
    monkeypatch.setattr(RP, "_Envios", lambda page: None)
    monkeypatch.setattr(RP, "importar", lambda *a: {"calculo": "9", "antes": []})
    monkeypatch.setattr(RP, "liquidar", lambda *a: {})
    monkeypatch.setattr(RP, "exportar", lambda page, env, destino, log: destino)
    monkeypatch.setattr(RP, "imprimir", lambda *a: None)
    monkeypatch.setattr(RP, "excluir_aberto", lambda *a: True)

    def falha(*a):
        raise RP.FalhaNoPJECalc("não gravou")
    monkeypatch.setattr(RP, "aplicar", falha)
    linhas = []
    with pytest.raises(RP.FalhaNoPJECalc) as e:
        RP._retificar_na_pagina(None, tmp_path / "c.pjc", [], "11/12/2026", tmp_path, linhas.append)
    assert e.value.passo == "gravar os ajustes"
    assert [l for l in linhas if l.startswith("Passo")] == [f"Passo {i + 1} de 4: {p}" for i, p in enumerate(RP.PASSOS[:3])]


_VERBAS_HTML = """<html><body><ul><li id="li_calculo_verbas"><a href="/pjecalc/pages/calculo/verba/verba-calculo.jsf">Verbas</a></li></ul>
<table><tr><td><a class="linkOcorrencias" id="formulario:listagem:0:j_id99" href="#"></a></td><td>HORAS EXTRAS 50%</td>
<td><table><tr><td><span id="formulario:listagem:0:listaReflexo:0:nome">13º SALÁRIO SOBRE HORAS EXTRAS 50%</span></td></tr></table></td></tr></table>
<script>const carga = __CARGA__;
document.querySelector('a.linkOcorrencias').addEventListener('click', ev => { ev.preventDefault();
  fetch('/pjecalc/a4j?carga=' + carga, {method: 'POST'}).then(r => r.text())
    .then(t => { if (t === 'abre') location.href = '/pjecalc/pages/calculo/verba/parametrizar-ocorrencia.jsf'; }); });
</script></body></html>"""
_OCORRENCIAS_HTML = """<html><body><ul><li id="li_calculo_verbas"><a href="/pjecalc/pages/calculo/verba/verba-calculo.jsf">Verbas</a></li></ul>
<table><tr><td><input value="01/10/2026"><input id="formulario:listagem:0:valorDevido" value="427,94">
<input id="formulario:listagem:0:termoQuant" value="20,0000"><input id="formulario:listagem:0:valorPago" value="0,00">
<input type="checkbox" id="formulario:listagem:0:ativo" checked></td></tr></table>
<div id="formulario:reflexos:0:panelReflexo"><label class="labelOcorrencia">13º SALÁRIO SOBRE HORAS EXTRAS 50%</label>
<table><tr><td><input id="formulario:reflexos:0:listagem:0:valorDevidoReflexo" value="570,54">
<input id="formulario:reflexos:0:listagem:0:termoQuantReflexo" value="7,0000">
<input id="formulario:reflexos:0:listagem:0:valorPagoReflexo" value="0,00"></td></tr></table></div></body></html>"""


def _pagina_simulada(perde: int, atraso_ms: int):
    """Firefox real contra páginas locais com a forma das do PJE-Calc: o link de Ocorrências é um
    envio A4J seguido de troca de página, como em `verba-calculo.xhtml`. `perde` = quantos
    envios o servidor simulado deixa sem efeito; `atraso_ms` = demora para entregar a página Verbas."""
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    try:
        nav = pw.firefox.launch(headless=True)
    except Exception as e:  # noqa: BLE001
        pw.stop()
        pytest.skip(f"Firefox do Playwright indisponível: {type(e).__name__}")
    page = nav.new_page()
    est = {"cargas": 0, "envios": [], "perde": perde}

    def servidor(route):
        url = route.request.url
        if route.request.method == "POST":
            est["envios"].append(int(url.split("carga=")[1]))
            if est["perde"] > 0:
                est["perde"] -= 1
                return route.fulfill(status=200, content_type="text/plain", body="nada")
            return route.fulfill(status=200, content_type="text/plain", body="abre")
        if "parametrizar-ocorrencia.jsf" in url:
            return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_OCORRENCIAS_HTML)
        est["cargas"] += 1
        corpo = _VERBAS_HTML.replace("__CARGA__", str(est["cargas"]))
        if atraso_ms and est["cargas"] > 1:
            page.wait_for_timeout(atraso_ms)
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=corpo)
    page.route("**/*", servidor)
    page.goto("http://teste.local/pjecalc/pages/calculo/verba/verba-calculo.jsf")
    return pw, nav, page, est


def test_reflexo_com_a_pagina_verbas_aberta_duas_vezes_seguidas_clica_na_pagina_nova():
    """Registro 22: no ajuste de reflexo a página Verbas é aberta duas vezes seguidas. O clique em
    Ocorrências tem de sair da página recém-carregada, não da que está saindo. Guarda de regressão:
    a versão publicada em 01/01/2027 também passava aqui e no PJE-Calc local com 1,5 s de atraso —
    a hipótese do clique na página antiga não se confirmou como causa da falha no servidor."""
    from modules import retificacao_pjecalc as RP
    pw, nav, page, est = _pagina_simulada(perde=0, atraso_ms=1200)
    try:
        env = RP._Envios(page)
        principal = RP._principal_do_reflexo(page, env, "13º SALÁRIO SOBRE HORAS EXTRAS 50%")
        assert principal == "HORAS EXTRAS 50%"
        cargas_antes = est["cargas"]
        linhas = RP._abrir_ocorrencias_do_reflexo(page, env, "13º SALÁRIO SOBRE HORAS EXTRAS 50%", principal)
        assert [l["valorDevidoReflexo"] for l in linhas] == ["570,54"]
        assert est["cargas"] == cargas_antes + 1
        assert est["envios"] == [est["cargas"]], "o clique saiu de uma página antiga"
    finally:
        nav.close()
        pw.stop()


def test_grade_de_ocorrencias_tenta_de_novo_quando_o_clique_se_perde():
    """Clique sem efeito (como no servidor em 01/01/2027): reabre a página Verbas e repete, até 3 vezes,
    e diz no registro o que houve; na terceira falha, para dizendo onde estava."""
    from modules import retificacao_pjecalc as RP
    src = __import__("inspect").getsource(RP._abrir_ocorrencias)
    assert "_clique(page, tid[0])" in src and "document.getElementById(id).click()" not in src   # clique nativo (Invariante 3)
    pw, nav, page, est = _pagina_simulada(perde=1, atraso_ms=0)
    try:
        env, linhas = RP._Envios(page), []
        espera = page.wait_for_url
        page.wait_for_url = lambda u, timeout=0: espera(u, timeout=2500)          # não esperar 45 s no teste
        grade = RP._abrir_ocorrencias(page, env, "HORAS EXTRAS 50%", linhas.append)
        assert [g["valorDevido"] for g in grade] == ["427,94"] and len(est["envios"]) == 2
        assert len(linhas) == 1 and "tentativa 1/3" in linhas[0] and "não abriu a grade" in linhas[0]
        est["perde"] = 9
        with pytest.raises(RP.FalhaNoPJECalc) as e:
            RP._abrir_ocorrencias(page, env, "HORAS EXTRAS 50%", linhas.append)
        assert "três tentativas" in str(e.value) and "verba-calculo.jsf" in str(e.value)
        assert len(est["envios"]) == 5
    finally:
        nav.close()
        pw.stop()
