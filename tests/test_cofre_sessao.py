"""Cifra em repouso do cálculo sob sigilo: no disco e no banco nada legível; reabre após reinício."""
import json

import pytest

import modules.webapp_v2 as _W2
from modules import cofre_sessao as C
from modules import sigilo_sessao as S
from tests.test_partes_pje import NUM, _previa, cen  # noqa: F401
from tests.test_webapp_mcp import amb  # noqa: F401

_GRAVA = _W2._save_previa            # a função de verdade, antes dos dublês do cenário
SENT = "SENTENÇA. Fulana de Tal contra Empresa X Ltda. Condeno ao pagamento de horas extras."


@pytest.fixture
def loja(cen, tmp_path, monkeypatch):
    import modules.webapp_extracao as WE
    import modules.webapp_v2 as W2
    monkeypatch.setattr(W2, "_save_previa", _GRAVA)     # aqui grava de verdade
    monkeypatch.setattr(W2, "_STORE_DIR", tmp_path / "previa")
    monkeypatch.setattr(WE, "_STORE_DIR", tmp_path / "extracao")
    monkeypatch.setattr(W2, "_PREVIA_STORE", {})
    monkeypatch.setenv("SIGILO_CHAVE_ARQUIVO", str(tmp_path / "chave"))
    (tmp_path / "previa").mkdir()
    (tmp_path / "extracao" / cen.sid).mkdir(parents=True)
    C._mestra_cache.clear(), C._chaves.clear(), S._cache.clear()
    yield W2, WE, tmp_path
    C._mestra_cache.clear(), C._chaves.clear(), S._cache.clear()


def _reinicia(W2):
    """O que se perde quando o servidor reinicia: tudo o que estava só na memória."""
    W2._PREVIA_STORE.clear(), C._mestra_cache.clear(), C._chaves.clear(), S._cache.clear()


def test_sessao_comum_grava_como_antes(cen, loja):
    W2, WE, tmp = loja
    W2._save_previa(cen.sid, _previa())
    bruto = (tmp / "previa" / f"{cen.sid}.json").read_text(encoding="utf-8")
    assert json.loads(bruto)["processo"]["numero_processo"] == NUM
    assert not (tmp / "chave").exists()                  # nem o segredo do servidor é criado


def test_sessao_marcada_nada_legivel_e_reabre_depois_do_reinicio(cen, loja):
    W2, WE, tmp = loja
    S.marcar(cen.sid, "segredo", "t")
    W2._save_previa(cen.sid, _previa())
    W2.salvar_previa_original(cen.sid, _previa())
    W2.texto_sentenca_da_sessao(cen.sid, SENT)
    WE._save_estado(cen.sid, {"fase": "resumo_pronto", "texto_colado": SENT})
    assert W2.registrar_calculo_db(cen.sid, _previa())
    arquivos = [tmp / "previa" / f"{cen.sid}.json", tmp / "previa" / "originais" / f"{cen.sid}.json",
                tmp / "previa" / "sentencas" / f"{cen.sid}.txt", tmp / "extracao" / cen.sid / "estado.json"]
    for f in arquivos:
        b = f.read_bytes()
        assert b.startswith(C.MAGIA) and b"FULANA" not in b.upper() and NUM.encode() not in b, f
    from infrastructure.database import Calculo, Processo, SessaoSigilo, SessionLocal
    db = SessionLocal()
    try:
        calc = db.query(Calculo).filter_by(sessao_id=cen.sid).first()
        assert calc.dados_json.startswith("SIGILO1:") and "FULANA" not in calc.dados_json.upper()
        assert calc.dados()["processo"]["numero_processo"] == NUM
        proc = db.query(Processo).filter_by(numero_processo=NUM).first()
        assert proc.reclamante == proc.reclamado == "(segredo de justiça)"
        guardada = db.query(SessaoSigilo).filter_by(sessao_id=cen.sid).first().chave
    finally:
        db.close()
    assert guardada and (tmp / "chave").stat().st_mode & 0o777 == 0o600
    assert guardada.encode() not in (tmp / "chave").read_bytes()         # a chave da sessão não está em claro
    _reinicia(W2)
    assert W2._load_previa(cen.sid)["processo"]["reclamante"]["nome"] == "FULANA DE TAL"
    assert W2.texto_sentenca_da_sessao(cen.sid) == SENT
    assert WE._load_estado(cen.sid)["texto_colado"] == SENT
    (tmp / "previa" / f"{cen.sid}.json").unlink()                        # arquivo perdido: recupera do banco
    _reinicia(W2)
    assert W2._load_previa(cen.sid)["processo"]["numero_processo"] == NUM
    assert (tmp / "previa" / f"{cen.sid}.json").read_bytes().startswith(C.MAGIA)


def test_apagada_a_chave_o_dado_nao_volta(cen, loja):
    W2, WE, tmp = loja
    S.marcar(cen.sid, "documento", "t")
    W2._save_previa(cen.sid, _previa())
    C.esquecer(cen.sid)
    _reinicia(W2)
    with pytest.raises(C.SemChave):
        C.le(tmp / "previa" / f"{cen.sid}.json")


def test_marcada_no_meio_do_caminho_le_o_antigo_e_cifra_o_novo(cen, loja):
    W2, WE, tmp = loja
    W2._save_previa(cen.sid, _previa())                                  # nasceu comum
    S.marcar(cen.sid, "segredo", "pje:partes")                           # o conector do PJe marcou depois
    W2._PREVIA_STORE.clear()
    d = W2._load_previa(cen.sid)
    W2._save_previa(cen.sid, d)
    assert (tmp / "previa" / f"{cen.sid}.json").read_bytes().startswith(C.MAGIA)


class _Up:
    def __init__(self, nome, dados):
        self.filename, self._d, self.content_type = nome, dados, "application/octet-stream"

    async def read(self):
        return self._d


def test_anexo_cifrado_e_lido_pelos_leitores(cen, loja):
    import asyncio
    import base64
    W2, WE, tmp = loja
    S.marcar(cen.sid, "segredo", "t")
    sdir = tmp / "extracao" / cen.sid
    (sdir / "files").mkdir()
    txt = asyncio.run(WE._salvar_upload(_Up("contracheque.txt", "salário de Fulana de Tal".encode()), sdir, 0, "contracheques", False))
    pdf = asyncio.run(WE._salvar_upload(_Up("sentenca.pdf", b"%PDF-1.4 conteudo"), sdir, 1, "sentença", False))
    for m in (txt, pdf):
        assert open(m["caminho"], "rb").read().startswith(C.MAGIA)
    assert "salário de Fulana de Tal" in WE._arquivo_para_bloco(txt)[0]["text"]
    assert "DOCUMENTO: contracheque.txt" in WE._arquivo_para_bloco(txt)[0]["text"]          # o nome é o do anexo
    assert base64.b64decode(WE._arquivo_para_bloco(pdf)[1]["source"]["data"]) == b"%PDF-1.4 conteudo"
    with C.aberto(txt["caminho"]) as copia:
        assert copia.read_text(encoding="utf-8") == "salário de Fulana de Tal" and str(copia) != txt["caminho"]
    assert not copia.exists()                                                               # a cópia legível some


def test_anexo_de_sessao_comum_e_do_envio_ficam_como_antes(cen, loja):
    import asyncio
    W2, WE, tmp = loja
    sdir = tmp / "extracao" / cen.sid
    (sdir / "files").mkdir()
    m = asyncio.run(WE._salvar_upload(_Up("a.txt", b"texto"), sdir, 0, "", False))
    assert open(m["caminho"], "rb").read() == b"texto"
    with C.aberto(m["caminho"]) as mesmo:
        assert str(mesmo) == m["caminho"]
    S.marcar(cen.sid, "documento", "t")
    C.cifra_no_lugar(m["caminho"], cen.sid)                    # o que o conector trouxe em claro
    assert open(m["caminho"], "rb").read().startswith(C.MAGIA)
    C.cifra_no_lugar(m["caminho"], cen.sid)                    # duas vezes não cifra de novo
    assert C.abre(open(m["caminho"], "rb").read()) == b"texto"


def _pjc_liquidado():
    import io
    import zipfile
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("CALCULO_1.PJC", "<calculo><numero>0000001</numero><hashCodeLiquidacao>abc</hashCodeLiquidacao>"
                   "<dataDeLiquidacao>2026-12-30</dataDeLiquidacao>" + "<x>y</x>" * 300 + "</calculo>")
    return b.getvalue()


def test_pjc_e_pdf_cifrados_validam_e_baixam(cen, loja):
    import webapp
    W2, WE, tmp = loja
    S.marcar(cen.sid, "segredo", "t")
    claro = _pjc_liquidado()
    pjc, pdf = tmp / "PROCESSO_X.pjc", tmp / "PROCESSO_X.pdf"
    pjc.write_bytes(C.fecha(cen.sid, claro))
    pdf.write_bytes(C.fecha(cen.sid, b"%PDF-1.4 relatorio"))
    assert pjc.read_bytes().startswith(C.MAGIA) and b"PK" != pjc.read_bytes()[:2]
    assert webapp._validar_pjc_para_download(pjc) == (True, "ok")
    r = C.resposta(pjc, pjc.name, "application/zip")
    assert r.body == claro and "PROCESSO_X.pjc" in r.headers["content-disposition"]
    assert C.resposta(pdf, pdf.name, "application/pdf").body == b"%PDF-1.4 relatorio"
    assert W2._cofre_bytes(pjc) == claro
    comum = tmp / "comum.pjc"                                   # arquivo em claro: entrega como sempre
    comum.write_bytes(claro)
    assert webapp._validar_pjc_para_download(comum) == (True, "ok")
    assert type(C.resposta(comum, "comum.pjc", "application/zip")).__name__ == "FileResponse"


def test_registro_da_execucao_cifrado_linha_a_linha(cen, loja):
    from modules import pjc_leitura, progresso_automacao
    W2, WE, tmp = loja
    S.marcar(cen.sid, "segredo", "t")
    log = tmp / "s_automation.log"
    linhas = ["══ Automação v2 iniciada", "===== RUN 2026-12-30T10:00:00 =====", "Reclamante: FULANA DE TAL", "PJC_GERADO:/x/y.pjc"]
    log.write_text("\n" + "\n".join(C.fecha_linha(cen.sid, l) for l in linhas) + "\n", encoding="utf-8")
    assert "FULANA" not in log.read_text(encoding="utf-8") and "RUN" not in log.read_text(encoding="utf-8")
    assert C.texto_de_linhas(log).split("\n")[1:] == linhas
    assert progresso_automacao.linhas_da_ultima_execucao(log) == linhas
    assert pjc_leitura.execucoes_do_registro(log) == []          # o arquivo citado não existe: nada a listar, sem erro
    misto = tmp / "m.log"                                         # registro que nasceu em claro e seguiu cifrado
    misto.write_text("linha antiga\n" + C.fecha_linha(cen.sid, "linha nova") + "\n", encoding="utf-8")
    assert C.texto_de_linhas(misto) == "linha antiga\nlinha nova"
    C.esquecer(cen.sid)
    _reinicia(W2)
    assert C.texto_de_linhas(misto) == "linha antiga"            # encerrado: a linha cifrada não volta
