"""Parcela periódica (trimestral, semestral, anual em mês certo): verba MENSAL
com os meses sem vencimento DESMARCADOS (manual §9.9) — 19/12/2026."""
import importlib.util
import pathlib
import types

import pytest

from modules.json_normalizer import _norm_competencias_ativas
from modules.playwright_v2 import PlaywrightAutomatorV2 as Bot

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _verba(**p):
    base = {"periodo_inicio": "10/02/2024", "periodo_fim": "20/07/2025", "ocorrencia_pagamento": "MENSAL"}
    base.update(p)
    return {"verbas_principais": [{"nome_pjecalc": "PLR", "parametros": base}]}


def test_normalizer_deriva_as_competencias_dos_meses_de_pagamento():
    d = _verba(meses_de_pagamento=[12, 6])
    _norm_competencias_ativas(d)
    p = d["verbas_principais"][0]["parametros"]
    assert p["competencias_ativas"] == ["06/2024", "12/2024", "06/2025"] and p["meses_de_pagamento"] == [6, 12]
    # o que o revisor marcou na prévia prevalece sobre os meses
    d = _verba(meses_de_pagamento=[6, 12], competencias_ativas=["12/2024"])
    _norm_competencias_ativas(d)
    assert d["verbas_principais"][0]["parametros"]["competencias_ativas"] == ["12/2024"]
    # todos os meses = sem restrição: os campos somem
    d = _verba(meses_de_pagamento=list(range(1, 13)))
    _norm_competencias_ativas(d)
    assert "competencias_ativas" not in d["verbas_principais"][0]["parametros"]


def test_schema_recusa_competencia_fora_do_periodo_e_ocorrencia_nao_mensal():
    import copy
    sp = importlib.util.spec_from_file_location("schema_v2", ROOT / "docs/schema-v2/99-pydantic-models.py")
    M = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(M)
    base = {"id": "v1", "nome_sentenca": "PLR", "nome_pjecalc": "PLR", "estrategia_preenchimento": "manual",
            "parametros": {"periodo_inicio": "10/02/2024", "periodo_fim": "20/07/2025",
                           "ocorrencia_pagamento": "MENSAL", "valor": "INFORMADO",
                           "valor_devido": {"valor_informado_brl": 10}}}

    def verba(**p):
        d = copy.deepcopy(base)
        d["parametros"].update(p)
        return M.VerbaPrincipal(**d)

    assert verba().parametros.competencias_ativas == []
    assert verba(competencias_ativas=["06/2024"], meses_de_pagamento=[6]).parametros.competencias_ativas == ["06/2024"]
    with pytest.raises(Exception, match="fora do período da verba"):
        verba(competencias_ativas=["06/2026"])
    with pytest.raises(Exception, match="cai dentro do período"):
        verba(meses_de_pagamento=[9], periodo_fim="20/07/2024")
    with pytest.raises(Exception, match="só valem com ocorrência de pagamento MENSAL"):
        verba(competencias_ativas=["06/2024"], ocorrencia_pagamento="DESLIGAMENTO", periodo_inicio="01/07/2025")


class _Bot:
    """Grade simulada: `linhas` é o estado do 'bean'; desmarcar só vale após salvar."""
    _ler_grade_com_competencia = Bot._ler_grade_com_competencia
    _aplicar_competencias_ativas = Bot._aplicar_competencias_ativas

    def __init__(self, meses, teimosa=None, inativa=None):
        self.bean = [{"idx": i, "dataInicial": f"01/{m}", "valor": "", "ativo": m != inativa, "pago": ""}
                     for i, m in enumerate(meses)]
        self.pend, self.logs, self.rasc, self.teimosa, self.saves = [], [], set(), teimosa, 0

    def log(self, m): self.logs.append(m)
    def _abrir_ocorrencias_da_verba(self, v): self.rasc = set(); return True
    def _ler_ocorrencias_da_grade(self): return [dict(r) for r in self.bean]
    def _zerar_ocorrencia(self, idx): self.rasc.add(idx)
    def _clicar_salvar_flex(self):
        self.saves += 1
        for r in self.bean:
            if r["idx"] in self.rasc and r["dataInicial"][3:] != self.teimosa:
                r["ativo"] = False
    def _aguardar_operacao_sucesso(self, **k): return True
    def _aguardar_servidor_ocioso(self, **k): pass
    def _registrar_pendencia_ocorrencias(self, n, c, m): self.pend.append((c, m))


def _v(ativas):
    return types.SimpleNamespace(nome_pjecalc="PLR", expresso_alvo=None, parametros=types.SimpleNamespace(
        competencias_ativas=ativas, periodo_inicio="01/01/2025", ocorrencia_pagamento="MENSAL"))


MESES = [f"{m:02d}/2025" for m in range(1, 13)]


def test_bot_desmarca_os_meses_sem_vencimento_e_confere_na_grade():
    b = _Bot(MESES)
    assert b._aplicar_competencias_ativas(_v(["06/2025", "12/2025"])) is True
    assert [r["dataInicial"][3:] for r in b.bean if r["ativo"]] == ["06/2025", "12/2025"]
    assert b.saves == 1 and not b.pend and b._ocorrencias_editadas
    # sem competências ativas a grade não é tocada
    b = _Bot(MESES)
    assert b._aplicar_competencias_ativas(_v([])) is True and b.saves == 0


def test_bot_nunca_silencioso_linha_que_nao_desmarca_competencia_sem_linha_ou_inativa():
    b = _Bot(MESES, teimosa="03/2025")
    assert b._aplicar_competencias_ativas(_v(["06/2025", "12/2025"])) is False
    assert b.saves == 3 and "03/2025" in b.pend[-1][1]
    b = _Bot(MESES[:6])                                   # 12/2025 não existe na grade
    assert b._aplicar_competencias_ativas(_v(["06/2025", "12/2025"])) is False
    assert ("12/2025", "competência ativa sem ocorrência na grade") in b.pend
    b = _Bot(MESES, inativa="06/2025")                    # devida, mas já inativa
    assert b._aplicar_competencias_ativas(_v(["06/2025", "12/2025"])) is False
    assert any(c == "06/2025" for c, _ in b.pend)


def test_ordem_na_fase_final_prompt_e_previa():
    bot = (ROOT / "modules/playwright_v2.py").read_text(encoding="utf-8")
    i = bot.index("self._aplicar_competencias_ativas(_v)")
    assert i < bot.index("self._aplicar_valores_mensais_principal(_v)", i)   # antes do devido/pago
    assert "competencias_ativas_divergentes" in bot
    from modules.extraction_v2 import SYSTEM_PROMPT_V2_EXTERNAL as P
    assert "PERIODICIDADE REAL DA PARCELA" in P and "meses_de_pagamento" in P
    assert "sem `meses_de_pagamento`" in P
    tpl = (ROOT / "templates/previa_v2.html").read_text(encoding="utf-8")
    assert "function ocSetAtiva" in tpl and ">Ativa</th>" in tpl
