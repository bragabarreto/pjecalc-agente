"""Roda "Atualizar Online" (Tabelas > Atualização de Tabelas e Índices) no
PJE-Calc local, fora da rotina semanal do aplicativo.

Uso (dentro do container):  python3 scripts/atualizar_tabelas_pjecalc.py [TRT7]

Exige PJE-Calc 2.16.0 ou posterior (com a 2.14.0 a importação falha: falta a
coluna RVLPARCELAFAIXAREDUCAO da tabela do IR). Não rodar com automação em
andamento — a rotina do aplicativo (modules/tabelas_pjecalc.py) entra na fila
dos cálculos; este script não.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from modules.tabelas_pjecalc import atualizar_online  # noqa: E402


def main() -> int:
    regional = next((a for a in sys.argv[1:] if not a.startswith("--")), None)
    r = atualizar_online(regional)
    print(f"{'OK' if r['ok'] else 'FALHOU'} em {r['segundos']} s ({r['regional']}): {r['mensagem']}")
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
