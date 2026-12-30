"""Encerramento do cálculo sob sigilo: nada legível fica; só com confirmação; só em sessão marcada."""
import pytest

from modules import cofre_sessao as C
from modules import encerramento as E
from modules import sigilo_sessao as S
from tests.test_cofre_sessao import SENT, _pjc_liquidado, loja  # noqa: F401
from tests.test_partes_pje import NUM, _previa, cen  # noqa: F401
from tests.test_webapp_mcp import amb  # noqa: F401


def _monta(cen, W2, WE, tmp):
    """Um cálculo inteiro no disco e no banco."""
    S.marcar(cen.sid, "segredo", "t")
    W2._save_previa(cen.sid, _previa())
    W2.salvar_previa_original(cen.sid, _previa())
    W2.texto_sentenca_da_sessao(cen.sid, SENT)
    WE._save_estado(cen.sid, {"fase": "previa_pronta", "texto_colado": SENT})
    (tmp / "extracao" / cen.sid / "files").mkdir()
    (tmp / "extracao" / cen.sid / "files" / "0_a.txt").write_bytes(C.fecha(cen.sid, b"anexo"))
    pjc = tmp / "PROCESSO_X.pjc"
    pjc.write_bytes(C.fecha(cen.sid, _pjc_liquidado()))
    pjc.with_suffix(".pdf").write_bytes(C.fecha(cen.sid, b"%PDF-1.4"))
    (tmp / "previa" / "logs").mkdir()
    (tmp / "previa" / "logs" / f"{cen.sid}_automation.log").write_text(
        "\n".join(C.fecha_linha(cen.sid, l) for l in ("===== RUN 2026-12-30T10:00:00 =====", f"PJC_GERADO:{pjc}")) + "\n",
        encoding="utf-8")
    assert W2.registrar_calculo_db(cen.sid, _previa())
    return pjc


def test_encerra_e_nada_legivel_fica(cen, loja):
    W2, WE, tmp = loja
    pjc = _monta(cen, W2, WE, tmp)
    r = E.encerrar(cen.sid)
    assert r["arquivos_apagados"] >= 8
    sobras = [f for f in tmp.rglob("*") if f.is_file() and f.name not in ("chave", "acesso.json") and f.suffix != ".db"]
    assert sobras == [], sobras
    assert not pjc.exists() and not (tmp / "extracao" / cen.sid).exists()
    assert W2._load_previa(cen.sid) is None and W2.texto_sentenca_da_sessao(cen.sid) is None
    from infrastructure.database import Calculo, SessaoSigilo, SessionLocal
    db = SessionLocal()
    try:
        calc = db.query(Calculo).filter_by(sessao_id=cen.sid).first()
        assert calc.status == "encerrado" and calc.dados_json is None and calc.arquivo_pjc is None
        marca = db.query(SessaoSigilo).filter_by(sessao_id=cen.sid).first()
        assert marca.chave is None and marca.encerrado_em is not None and marca.nivel == "segredo"
    finally:
        db.close()
    assert E.encerrada(cen.sid)


def test_so_marcado_e_so_parado(cen, loja, monkeypatch):
    import webapp
    W2, WE, tmp = loja
    with pytest.raises(E.NaoPode, match="não está marcado"):
        E.encerrar(cen.sid)
    S.marcar(cen.sid, "documento", "t")
    W2._save_previa(cen.sid, _previa())
    monkeypatch.setattr(webapp, "_sessoes_automacao", {cen.sid: 1.0})
    with pytest.raises(E.NaoPode, match="em execução"):
        E.encerrar(cen.sid)
    assert W2._load_previa(cen.sid)["processo"]["numero_processo"] == NUM       # nada foi tocado


def test_ferramenta_exige_as_duas_confirmacoes(cen, loja):
    W2, WE, tmp = loja
    _monta(cen, W2, WE, tmp)
    for a in ({}, {"confirmado_pelo_usuario": True}, {"baixei_os_arquivos": True}):
        txt, erro = cen.usa("pjecalc_encerrar_sigiloso", sessao=cen.sid, **a)
        assert erro and "não tem volta" in txt
    assert W2._load_previa(cen.sid) is not None
    txt, erro = cen.usa("pjecalc_encerrar_sigiloso", sessao=cen.sid, baixei_os_arquivos=True, confirmado_pelo_usuario=True)
    assert not erro and "Cálculo encerrado" in txt and "PJE-Calc" in txt
    assert W2._load_previa(cen.sid) is None
