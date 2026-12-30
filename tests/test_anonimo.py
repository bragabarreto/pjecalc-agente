"""Aprendizado sem nomes nem dados pessoais nas sessões sob sigilo; intacto nas demais."""
import pytest

from learning import anonimo as A
from learning import conector_aprendizado as CA
from modules import sigilo_sessao as S
from tests.test_partes_pje import NUM, cen  # noqa: F401
from tests.test_webapp_mcp import amb  # noqa: F401

TXT = ("A reclamante Fulana de Tal (CPF 111.444.777-35) trabalhou para a EMPRESA X LTDA, CNPJ 11.222.333/0001-81. "
       "A testemunha Beltrano Souza Lima confirmou a jornada; o Sr. Sicrano de Almeida negou. "
       "Processo 0000001-11.2026.5.07.0003. Regra: horas extras com divisor 220 e adicional de 50%.")


@pytest.fixture(autouse=True)
def _limpa(cen, monkeypatch):
    import modules.webapp_v2 as W2
    monkeypatch.setattr(W2, "_load_previa", lambda s: cen.loja.get(s))     # a prévia do cenário
    S._cache.clear()
    yield
    S._cache.clear()


def test_sessao_comum_fica_como_estava(cen):
    assert A.limpa(cen.sid, TXT) == TXT
    obj = {"a": [TXT]}
    assert A.limpa_obj(cen.sid, obj) is obj


def test_sessao_marcada_perde_nomes_e_documentos_e_guarda_a_regra(cen):
    S.marcar(cen.sid, "segredo", "t")
    t = A.limpa(cen.sid, TXT)
    for vazou in ("Fulana", "EMPRESA X", "Empresa X", "Beltrano", "Sicrano", "111.444", "11.222.333"):
        assert vazou not in t, t
    assert NUM in t                                           # o número do processo é público: fica
    assert "horas extras com divisor 220 e adicional de 50%" in t
    assert A.limpa(cen.sid, "empresa x ltda. e FULANA DE TAL") == "[parte] e [parte]"     # caixa e sufixo
    assert A.limpa_obj(cen.sid, {"motivo": "pedido de Fulana de Tal", "n": 3}) == {"motivo": "pedido de [parte]", "n": 3}


def test_documento_sigiloso_tambem_filtra(cen):
    S.marcar(cen.sid, "documento", "t")
    assert "Fulana" not in A.limpa(cen.sid, TXT)


def test_observacao_gravada_sem_nome(cen, tmp_path, monkeypatch):
    monkeypatch.setattr(CA, "_arquivo", lambda sid: tmp_path / f"{sid}.json")
    S.marcar(cen.sid, "segredo", "t")
    assert CA.registrar(cen.sid, [{"etapa": CA.ETAPAS[0], "verba": "Horas extras", "campo": "divisor",
                                   "de": "200", "para": "220", "motivo": "a Fulana de Tal era mensalista"}]) == 1
    o = CA.observacoes(cen.sid)[0]
    assert o["motivo"] == "a [parte] era mensalista" and o["para"] == "220"


def test_o_que_vai_a_ia_sai_limpo_so_dentro_da_analise(cen):
    S.marcar(cen.sid, "segredo", "t")
    assert A.limpa_ctx(TXT) == TXT                           # fora de uma análise, o orquestrador não mexe

    @A.na_sessao
    def analise(sessao_id):
        return A.limpa_ctx(TXT)
    assert "Fulana" not in analise(cen.sid) and "Fulana" not in analise(sessao_id=cen.sid)
    assert A.limpa_ctx(TXT) == TXT                           # e a sessão não fica presa depois
