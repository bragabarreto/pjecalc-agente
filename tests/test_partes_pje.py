"""CPF/CNPJ das partes enviados pelo conector do PJe (números fictícios)."""
import json
import logging
import types
import uuid

import pytest

from modules import partes_pje as P
from tests.test_webapp_mcp import SENHA, _autorizar, _chamar, _cli, amb  # noqa: F401

CPF, CNPJ = "111.444.777-35", "11.222.333/0001-81"        # exemplos clássicos, de ninguém
NUM = "0000001-11.2026.5.07.0003"
PARTES = {"ATIVO": [{"nome": "Fulana de Tal", "documento": "11144477735"}],
          "PASSIVO": [{"nome": "EMPRESA X LTDA", "documento": CNPJ}]}


def _previa(**meta):
    return {"meta": {"confirmada": False, **meta},
            "processo": {"numero_processo": NUM,
                         "reclamante": {"nome": "FULANA DE TAL", "doc_fiscal": {"tipo": "CPF", "numero": ""}},
                         "reclamado": {"nome": "Empresa X Ltda.", "doc_fiscal": {"tipo": "CNPJ", "numero": ""}}},
            "verbas_principais": [{"nome_pjecalc": "A"}]}


@pytest.fixture
def cen(amb, monkeypatch):  # noqa: F811
    A, D, M, WE, app, _ = amb
    import webapp
    import modules.webapp_v2 as W2
    P._bilhetes.clear()
    monkeypatch.setattr(webapp, "_automacao_runners", {})
    sid = str(uuid.uuid4())
    A.registrar_dono(sid, 0)
    loja = {sid: _previa()}
    monkeypatch.setattr(M, "_previa", lambda s: loja.get(s))
    monkeypatch.setattr(W2, "_save_previa", lambda s, d: loja.__setitem__(s, d))
    nav = _cli(app)
    nav.post("/login", data={"senha": SENHA})
    ia, _, _, tk = _autorizar(app, nav)
    c = types.SimpleNamespace(M=M, app=app, sid=sid, loja=loja, webapp=webapp, anon=_cli(app))
    c.usa = lambda nome, **a: _chamar(ia, tk["access_token"], nome, **a)

    def bilhete(**a):
        txt, erro = c.usa("pjecalc_receber_partes", sessao=sid, **a)
        assert not erro, txt
        return txt.split("bilhete: ")[1].split()[0]
    c.bilhete = bilhete
    c.manda = lambda b, partes=PARTES, numero=NUM: c.anon.post(f"/mcp/partes/{b}", json={"numero": numero, "partes": partes})
    return c


def test_preenche_so_os_dois_campos_e_nao_mostra_numero(cen, caplog):
    antes = _previa()
    with caplog.at_level(logging.DEBUG):
        r = cen.manda(cen.bilhete())
    assert r.status_code == 200, r.text
    assert r.json()["situacao"] == {"reclamante": "preenchido", "reclamado": "preenchido"}
    g = cen.loja[cen.sid]
    assert g["processo"]["reclamante"].pop("doc_fiscal") == {"tipo": "CPF", "numero": CPF}
    assert g["processo"]["reclamado"].pop("doc_fiscal") == {"tipo": "CNPJ", "numero": CNPJ}
    for lado in ("reclamante", "reclamado"):
        antes["processo"][lado].pop("doc_fiscal")
    assert g == antes
    for n in (CPF, CNPJ, "11144477735", "11222333000181"):
        assert n not in r.text and n not in caplog.text


def test_bilhete_uso_unico_vencido_e_inventado(cen):
    b = cen.bilhete()
    assert cen.manda(b).status_code == 200 and cen.manda(b).status_code == 404
    velho, novo = cen.bilhete(), cen.bilhete()
    assert cen.manda(velho).status_code == 404          # só o último da sessão vale
    P._bilhetes[novo]["expira"] = 0
    assert cen.manda(novo).status_code == 404
    assert cen.manda("x" * 43).status_code == 404 and cen.manda("curto").status_code == 404
    assert cen.anon.get("/mcp/partes/" + "x" * 43).status_code == 405        # não lê nada


def test_outro_processo_corpo_ruim_e_grande(cen):
    assert cen.manda(cen.bilhete(), numero="0000002-22.2026.5.07.0003").status_code == 409
    b = cen.bilhete()
    assert cen.anon.post(f"/mcp/partes/{b}", content=b"nada").status_code == 400
    for ruim in ([], {"numero": NUM}, {"numero": 1, "partes": {}}, {"numero": NUM, "partes": []}):
        assert cen.anon.post(f"/mcp/partes/{cen.bilhete()}", json=ruim).status_code == 400
    assert cen.anon.post(f"/mcp/partes/{cen.bilhete()}", content=b"x" * 70000).status_code == 413
    assert cen.loja[cen.sid] == _previa()


def test_sessao_alheia_nao_recebe_bilhete(cen):
    assert cen.usa("pjecalc_receber_partes", sessao=str(uuid.uuid4()))[1]


def test_confirmada_e_em_execucao(cen):
    cen.loja[cen.sid] = _previa(confirmada=True)
    txt, erro = cen.usa("pjecalc_receber_partes", sessao=cen.sid)
    assert erro and "reabrir=true" in txt
    r = cen.manda(cen.bilhete(reabrir=True)).json()
    assert r["confirmacao_desfeita"] is True and cen.loja[cen.sid]["meta"]["confirmada"] is False
    # nada a preencher: a confirmação não é desfeita à toa
    cen.loja[cen.sid]["meta"]["confirmada"] = True
    r = cen.manda(cen.bilhete(reabrir=True)).json()
    assert r["confirmacao_desfeita"] is False and cen.loja[cen.sid]["meta"]["confirmada"] is True
    # confirmada depois de emitido o bilhete
    cen.loja[cen.sid] = _previa()
    b = cen.bilhete()
    cen.loja[cen.sid]["meta"]["confirmada"] = True
    assert cen.manda(b).status_code == 409
    # execução começou depois do bilhete
    cen.loja[cen.sid] = _previa()
    b = cen.bilhete()
    cen.webapp._automacao_runners[cen.sid] = types.SimpleNamespace(done=False)
    assert cen.manda(b).status_code == 409 and cen.usa("pjecalc_receber_partes", sessao=cen.sid)[1]
    assert cen.loja[cen.sid] == _previa()


def test_escolha_da_parte_e_digito():
    duas = [{"nome": "Outra SA", "documento": "11444777000161"}, {"nome": "EMPRESA X  LTDA", "documento": CNPJ}]
    g, s = P.aplicar(_previa(), {"ATIVO": [{"nome": "Espólio de Fulana", "documento": CPF}], "PASSIVO": duas})
    assert s == {"reclamante": "preenchido_nome_diferente", "reclamado": "preenchido"}
    assert g["processo"]["reclamado"]["doc_fiscal"]["numero"] == CNPJ
    duas[1]["nome"] = "Empresa Y"
    g, s = P.aplicar(_previa(), {"ATIVO": [{"nome": "Fulana de Tal", "documento": "111.444.777-36"}], "PASSIVO": duas})
    assert s == {"reclamante": "sem_numero_valido_no_pje", "reclamado": "mais_de_uma_parte"} and g == _previa()
    assert set(P.aplicar(_previa(), {})[1].values()) == {"parte_nao_encontrada"}
    assert P.documento(None) is None and P.documento({"a": 1}) is None and P.documento("1" * 11) is None
    # número já posto na prévia não é trocado
    p = _previa()
    p["processo"]["reclamante"]["doc_fiscal"]["numero"] = "529.982.247-25"
    g, s = P.aplicar(p, PARTES)
    assert s["reclamante"] == "ja_havia_outro" and g["processo"]["reclamante"] == p["processo"]["reclamante"]


def test_numero_nao_volta_a_conversa(cen, monkeypatch):
    cen.manda(cen.bilhete())
    txt, erro = cen.usa("pjecalc_conferir_previa", sessao=cen.sid)
    assert not erro and CPF not in txt and CNPJ not in txt and P.OCULTO in txt
    cen.loja[cen.sid]["processo"]["reclamante"]["doc_fiscal"]["numero"] = "11144477735"   # digitado sem ponto
    assert "11144477735" not in cen.usa("pjecalc_conferir_previa", sessao=cen.sid)[0]
    for nome in cen.M._OCULTAM_DOCUMENTO:
        assert nome in cen.M._EXEC
        monkeypatch.setitem(cen.M._EXEC, nome, lambda a, b: f"x = {CPF}; {CNPJ}. R$ 1.234.567,89")
        txt = cen.usa(nome, sessao=cen.sid)[0]
        assert CPF not in txt and CNPJ not in txt and "1.234.567,89" in txt


def test_consulta_da_reclamada_pela_sessao(cen, monkeypatch):
    import modules.consulta_reclamada as C
    vistos = []
    monkeypatch.setattr(C, "consultar_reclamada", lambda c, *a: vistos.append(c) or {"ok": False, "erro": "x"})
    assert cen.usa("pjecalc_consultar_reclamada", sessao=cen.sid)[1]
    cen.manda(cen.bilhete())
    assert not cen.usa("pjecalc_consultar_reclamada", sessao=cen.sid)[1] and vistos == [CNPJ]


def test_aprendizado_nao_ve_o_numero():
    from learning.revisao_aprendizado import diff_previa
    assert diff_previa(_previa(), P.aplicar(_previa(), PARTES)[0]) == []


def test_previa_continua_valida():
    """O que é gravado passa na validação do esquema (tipo e número)."""
    from modules.webapp_v2 import PreviaCalculoV2
    parte = PreviaCalculoV2.model_fields["processo"].annotation.model_fields["reclamante"].annotation
    g = P.aplicar(_previa(), PARTES)[0]["processo"]
    assert parte.model_validate(g["reclamante"]).doc_fiscal.numero == CPF
    assert parte.model_validate(g["reclamado"]).doc_fiscal.tipo.value == "CNPJ"
    json.dumps(g)


def test_varias_reclamadas_num_nome_so_vale_a_primeira():
    p = _previa()
    p["processo"]["reclamado"]["nome"] = "Empresa X Ltda / Outra S/A / Terceira Ltda"
    tres = [{"nome": "OUTRA S/A", "documento": "11444777000161"}, {"nome": "TERCEIRA LTDA", "documento": None},
            {"nome": "EMPRESA X LTDA", "documento": CNPJ}]
    g, s = P.aplicar(p, {"PASSIVO": tres})
    assert s["reclamado"] == "preenchido_nome_diferente"       # pede ao usuário que confira
    assert g["processo"]["reclamado"]["doc_fiscal"]["numero"] == CNPJ
    assert g["processo"]["reclamado"]["nome"] == p["processo"]["reclamado"]["nome"]
    # um nome que o PJe não tem, ou repetido: não se escolhe
    assert P.aplicar(p, {"PASSIVO": tres[1:]})[1]["reclamado"] == "mais_de_uma_parte"
    assert P.aplicar(p, {"PASSIVO": tres + [tres[2]]})[1]["reclamado"] == "mais_de_uma_parte"


def test_xml_do_pjc_sem_os_numeros():
    xml = ("<numeroDocumentoFiscal>11144477735</numeroDocumentoFiscal><docFiscalDevedor>11222333000181</docFiscalDevedor>"
           "<documentoFiscalBeneficiario>111.444.777-35</documentoFiscalBeneficiario>"
           "<tipoDocumentoFiscal>CPF</tipoDocumentoFiscal><docFiscalCredor>null</docFiscalCredor><dataCalculo>11144477735</dataCalculo>")
    t = P.ocultar_no_texto(xml)
    assert t.count(P.OCULTO) == 3 and "11222333000181" not in t
    assert "<tipoDocumentoFiscal>CPF<" in t and "<docFiscalCredor>null<" in t and "<dataCalculo>11144477735<" in t


def test_credor_dos_sucumbenciais_com_nome():
    from modules.playwright_v2 import credor_sucumbencial as c
    adv = lambda n: types.SimpleNamespace(advogados=[types.SimpleNamespace(nome=n)])  # noqa: E731
    proc = types.SimpleNamespace(reclamante=adv("ANA A"), reclamado=adv("BIA B"))
    assert c("RECLAMADO", "Ana  A", proc) == "Ana A" and c("RECLAMANTE", "BIA B", proc) == "BIA B"
    # nome do lado errado, desconhecido ou ausente: o genérico, como sempre foi
    for n in ("BIA B", "OUTRO", "", None):
        assert c("RECLAMADO", n, proc) == "ADVOGADO DO RECLAMANTE"
    assert c("RECLAMANTE", None, types.SimpleNamespace()) == "ADVOGADO DO RECLAMADO"
    assert c("RECLAMANTE_ARCADO_PELA_UNIAO", "X", proc) is None


def test_capa_preenche_valor_da_causa_e_autuacao_so_quando_vazios(cen):
    """Defeito da prévia: saía sem valor da causa e sem data de autuação, que a
    sentença não traz. Vêm da capa do PJe, junto com as partes."""
    r = cen.anon.post(f"/mcp/partes/{cen.bilhete()}", json={
        "numero": NUM, "partes": PARTES, "capa": {"valor": 45210.5, "autuado": "2026-03-19T10:22:00"}})
    assert r.status_code == 200, r.text
    assert r.json()["capa"] == {"valor_da_causa": "preenchido", "data_autuacao": "preenchido"}
    proc = cen.loja[cen.sid]["processo"]
    assert proc["valor_da_causa_brl"] == 45210.5 and proc["data_autuacao"] == "19/03/2026"
    # o que já está na prévia não é sobrescrito
    r = cen.anon.post(f"/mcp/partes/{cen.bilhete()}", json={
        "numero": NUM, "partes": PARTES, "capa": {"valor": 1.0, "autuado": "01/01/2020"}})
    assert r.json()["capa"] == {"valor_da_causa": "ja_estava", "data_autuacao": "ja_estava"}
    assert cen.loja[cen.sid]["processo"]["valor_da_causa_brl"] == 45210.5


def test_capa_ausente_ou_ruim_nao_muda_nada():
    for capa in (None, "x", {}, {"valor": "abc", "autuado": "ontem"}, {"valor": -5, "autuado": None}):
        p = _previa()
        assert P.aplicar_capa(p, capa) == {"valor_da_causa": "sem_dado", "data_autuacao": "sem_dado"}
        assert p == _previa()


def test_correcao_pede_o_resumo_em_texto():
    src = open("modules/webapp_extracao.py", encoding="utf-8").read()
    corpo = src.split("def _worker_correcao")[1].split("\ndef ")[0]
    assert "NÃO gere o JSON ainda" in corpo and corpo.index("NÃO gere o JSON") < corpo.index("_chamar_claude")


def test_reclamadas_juntas_no_campo_com_outro_separador():
    """Caixa de melhorias, registro 9: com os nomes das reclamadas juntos no
    campo, o envio era recusado por não haver parte com nome igual."""
    duas = [{"nome": "Outra Empresa SA", "documento": "11444777000161"}, {"nome": "EMPRESA X LTDA", "documento": CNPJ}]
    for junto in ("Empresa X Ltda. e Outra Empresa S.A.", "EMPRESA X LTDA; OUTRA EMPRESA SA", "Empresa X Ltda, Outra Empresa SA (subsidiária)"):
        p = _previa()
        p["processo"]["reclamado"]["nome"] = junto
        g, s = P.aplicar(p, {"ATIVO": PARTES["ATIVO"], "PASSIVO": duas})
        assert s["reclamado"] == "preenchido_nome_diferente", (junto, s)
        assert g["processo"]["reclamado"]["doc_fiscal"]["numero"] == CNPJ
    # nenhum nome do polo dentro do nome da prévia: continua sem escolher
    p = _previa()
    p["processo"]["reclamado"]["nome"] = "Terceira Empresa e Quarta Empresa"
    assert P.aplicar(p, {"ATIVO": PARTES["ATIVO"], "PASSIVO": duas})[1]["reclamado"] == "mais_de_uma_parte"


def test_demais_reclamadas_do_polo_ficam_na_previa_so_com_o_nome(cen):
    """Caixa de melhorias, registro 9: o cálculo leva uma reclamada; as outras
    do polo passivo se perdiam."""
    polo = PARTES["PASSIVO"] + [{"nome": "Outra Empresa SA", "documento": "11444777000161"},
                                {"nome": "Município de Exemplo", "documento": ""}]
    r = cen.anon.post(f"/mcp/partes/{cen.bilhete()}", json={"numero": NUM, "partes": {"ATIVO": PARTES["ATIVO"], "PASSIVO": polo}})
    assert r.status_code == 200, r.text
    assert r.json()["demais_reclamadas"] == 2 and "11444777" not in r.text and "11.444.777" not in r.text
    proc = cen.loja[cen.sid]["processo"]
    assert proc["demais_reclamadas"] == [{"nome": "Outra Empresa SA", "responsabilidade": "NAO_INFORMADA"},
                                         {"nome": "Município de Exemplo", "responsabilidade": "NAO_INFORMADA"}]
    assert "11444777" not in str(proc["demais_reclamadas"])
    # de novo: não repete; e o que o usuário já ajustou fica
    proc["demais_reclamadas"][0]["responsabilidade"] = "SUBSIDIARIA"
    g = __import__("copy").deepcopy(cen.loja[cen.sid])
    assert P.aplicar_demais(g, {"PASSIVO": polo}) == 0 and g["processo"]["demais_reclamadas"][0]["responsabilidade"] == "SUBSIDIARIA"
    # uma reclamada só, ou a do cálculo não reconhecida no polo: nada
    g = _previa()
    assert P.aplicar_demais(g, PARTES) == 0 and "demais_reclamadas" not in g["processo"]
    g["processo"]["reclamado"]["nome"] = "Nome que não está no polo"
    assert P.aplicar_demais(g, {"PASSIVO": polo}) == 0
    # o esquema guarda a lista e recusa responsabilidade inventada
    import importlib, pytest as _pt
    Proc = importlib.import_module("modules.webapp_v2").PreviaCalculoV2.model_fields["processo"].annotation
    D = Proc.model_fields["demais_reclamadas"].annotation.__args__[0]
    assert D(nome="X", responsabilidade="SOLIDARIA").model_dump()["responsabilidade"] == "SOLIDARIA"
    with _pt.raises(Exception):
        D(nome="X", responsabilidade="TOTAL")
    from modules.extraction_v2 import SYSTEM_PROMPT_V2
    assert "demais_reclamadas" in SYSTEM_PROMPT_V2

