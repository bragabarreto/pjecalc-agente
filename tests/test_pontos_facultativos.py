"""Caixa de melhorias, registro 5: pontos facultativos que a sentença não
manda contar como feriado saem da lista do cálculo, pelo nome."""
import importlib.util
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SRC = (RAIZ / "modules" / "playwright_v2.py").read_text(encoding="utf-8")


def test_esquema_e_extracao_tem_o_campo():
    sp = importlib.util.spec_from_file_location("schema_v2_pf", RAIZ / "docs/schema-v2/99-pydantic-models.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    campos = m.ParametrosCalculo.model_fields if hasattr(m, "ParametrosCalculo") else {}
    assert "pontos_facultativos_excluir" in (RAIZ / "docs/schema-v2/99-pydantic-models.py").read_text(encoding="utf-8")
    assert not campos or "pontos_facultativos_excluir" in campos
    assert "pontos_facultativos_excluir" in (RAIZ / "modules/extraction_v2.py").read_text(encoding="utf-8")


def test_automacao_retira_pelo_nome_e_avisa_o_que_nao_achou():
    f = SRC.split("def _excluir_pontos_facultativos")[1].split("\n    def ")[0]
    xhtml = (RAIZ / "pjecalc-dist/tomcat/webapps/pjecalc/pages/calculo/calculo.xhtml").read_text(errors="replace")
    for ident in ("listagemPontosFacultativos", "excluirPontoFacultativo"):
        assert ident in f and f'id="{ident}"' in xhtml
    assert "não está na lista do cálculo" in f and "NÃO foi retirado" in f and "DIAG-facultativos" in f
    chamada = SRC.index("self._excluir_pontos_facultativos(")
    assert SRC.index('"consideraFeriadoMunicipal"') < chamada < SRC.index('self._preencher("valorCargaHorariaPadrao"')
