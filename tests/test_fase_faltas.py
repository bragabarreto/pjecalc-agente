"""Página Faltas: abertura pelo menu, conferência na listagem e pendência
(24/12/2026)."""
import inspect
from contextlib import contextmanager
from types import SimpleNamespace as NS

from modules.playwright_v2 import PlaywrightAutomatorV2


class _Pagina:
    """`falta.jsf` simulada. `perde`: quantos cliques em Salvar não têm efeito;
    `recusa`: datas que o PJE-Calc não aceita; `status`: resposta do servidor."""

    def __init__(self, perde=0, recusa=(), status=200):
        self.linhas, self.form, self.marcada = [], {}, False
        self.perde, self.recusa, self.status, self.envios = perde, set(recusa), status, []

    def evaluate(self, js, arg=None):
        return [list(x) for x in self.linhas] if ":inicio" in js else ["Data inválida"]

    def wait_for_selector(self, *a, **k):
        pass

    def wait_for_timeout(self, *a):
        pass

    @contextmanager
    def expect_response(self, _pred, timeout=0):
        yield NS(value=NS(status=self.status))

    def locator(self, sel):
        def click(**_k):
            if "faltaJustificada" in sel:
                self.marcada = not self.marcada
                self.envios.append("justificada")
                return
            self.envios.append("salvar")
            f = (self.form["dataInicioPeriodoFaltaInputDate"], self.form["dataTerminoPeriodoFaltaInputDate"])
            if self.perde:
                self.perde -= 1
            elif f[0] not in self.recusa and self.status < 500:
                self.linhas.append((*f, self.marcada, False))
            self.marcada = False
        return NS(first=NS(click=click, is_checked=lambda: self.marcada))


def _bot(pg, faltas):
    b = PlaywrightAutomatorV2.__new__(PlaywrightAutomatorV2)
    b._page, b.logs, b.menus, b.reabriu = pg, [], [], 0
    b.log = b.logs.append
    b.previa = NS(faltas=[NS(data_inicio=i, data_fim=f, justificada=j, reinicia_ferias=False, justificativa=None)
                          for i, f, j in faltas])
    b._preencher = lambda c, v, **k: pg.form.__setitem__(c, v)
    b._ler_valor_input = pg.form.get
    b._marcar_checkbox_se_diferente = lambda *a: False
    b._navegar_menu_via_click = lambda m: b.menus.append(m) or True
    b._aguardar_servidor_ocioso = lambda **k: None

    def reabrir(**k):
        b.reabriu += 1
    b._fechar_e_reabrir_calculo = reabrir
    return b


F1, F2 = ("05/05/2021", "07/05/2021", False), ("01/06/2021", "02/06/2021", True)


def test_lanca_todas_e_confere_na_listagem():
    pg = _Pagina()
    b = _bot(pg, [F1, F2])
    b.fase_faltas()
    assert pg.linhas == [(*F1, False), (*F2, False)]
    assert pg.envios == ["salvar", "justificada", "salvar"]
    assert b.menus == ["li_calculo_faltas"] and not hasattr(b, "_pendencias_faltas")


def test_repete_so_a_que_nao_entrou():
    pg = _Pagina(perde=1)
    b = _bot(pg, [F1, F2])
    b.fase_faltas()
    assert sorted(pg.linhas) == sorted([(*F1, False), (*F2, False)])
    assert b.reabriu == 1 and not hasattr(b, "_pendencias_faltas")


def test_recusa_vira_pendencia_e_nao_derruba_as_outras():
    pg = _Pagina(recusa=["05/05/2021"])
    b = _bot(pg, [F1, F2])
    b.fase_faltas()
    assert pg.linhas == [(*F2, False)]
    assert b._pendencias_faltas == ["05/05/2021 a 07/05/2021: Data inválida"]
    assert any("🛑" in x for x in b.logs)


def test_erro_do_servidor_vira_pendencia():
    b = _bot(_Pagina(status=500), [F1])
    b.fase_faltas()
    assert "500" in b._pendencias_faltas[0] and b.reabriu == 2


def test_cada_falta_pendente_leva_o_proprio_motivo():
    pg = _Pagina(recusa=["05/05/2021", "01/06/2021"])
    b = _bot(pg, [F1, F2])
    pg.evaluate = lambda js, arg=None: ([] if ":inicio" in js else
                                        [f"Data inválida {pg.form['dataInicioPeriodoFaltaInputDate']}"])
    b.fase_faltas()
    assert b._pendencias_faltas == ["05/05/2021 a 07/05/2021: Data inválida 05/05/2021",
                                    "01/06/2021 a 02/06/2021: Data inválida 01/06/2021"]


def test_nao_abre_a_pagina_pela_url():
    src = inspect.getsource(PlaywrightAutomatorV2.fase_faltas)
    assert "_navegar_menu_via_click(" in src and "._navegar_menu(" not in src


def test_gate_compara_faltas_da_previa_com_o_pjc():
    src = inspect.getsource(PlaywrightAutomatorV2._verificar_escopo_deferido_pjc)
    assert 'res["faltas_nao_lancadas"]' in src and "faltas/Set/Falta" in src
