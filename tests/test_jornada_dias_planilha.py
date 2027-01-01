"""Dias de jornada do cartão (cálculo novo): o dia inteiro é substituído pela planilha de horários do
PJE-Calc e conferido na grade. Medido em 01/01/2027: a digitação só escrevia os turnos preenchidos;
folga e dia com menos turnos que a jornada padrão ficavam com os horários antigos e o registro dizia ✓."""
from pathlib import Path

SRC = (Path(__file__).parent.parent / "modules" / "playwright_v2.py").read_text(encoding="utf-8")


def _corpo(nome: str) -> str:
    i = SRC.index(f"    def {nome}(")
    return SRC[i:SRC.index("\n    def ", i + 10)]


def test_dias_de_jornada_entram_pela_planilha_e_sao_conferidos_dia_a_dia():
    c = _corpo("_aplicar_ocorrencias_override")
    assert "tabImportar_lbl" in c and "confirmarImportacao" in c and 'encode("iso-8859-1")' in c
    assert c.index("confirmarImportacao") < c.index("_dias_divergentes_na_grade(esperado)")
    # sem trabalho = 12 campos vazios: a linha vai na planilha e é conferida
    assert 'esperado[data] = hs + [""] * (12 - len(hs))' in c
    # a digitação de reserva escreve os 6 pares (vazio limpa), não só os turnos preenchidos
    assert "for m in range(1, 7):" in c and "if ent:" not in c and "if sai:" not in c
    # conferência final de todos os dias; divergência vira mês não confirmado
    assert c.count("_dias_divergentes_na_grade(") >= 2 and "_overrides_meses_falhos = meses_falhos" in c


def test_conferencia_le_os_seis_pares_de_cada_dia():
    c = _corpo("_dias_divergentes_na_grade")
    assert 'for c in ("entrada", "saida")' in c and "range(1, 7)" in c and "_linha_do_dia_na_grade(data)" in c
    assert "!= esperado[data]" in c
