"""Saneamento das regras do Plano 3 (auditoria de 06/12/2026).

Corrige o ESTOQUE de RegrasAprendidas tipo 'pjc_definitivo', acumulado com os
defeitos que a auditoria encontrou:

  1. RUÍDO      — regras sobre campos que não são correção (comentário apagado,
                  tipoCalculo, versão do sistema, faixas de IRPF do honorário):
                  desativadas.
  2. DUPLICATAS — mesma (verba genérica, campo final, valor): os exemplos são
                  fundidos na regra mais antiga e as demais desativadas.
  3. CONFIANÇA  — recalculada pela EVIDÊNCIA (nº de cálculos distintos que
                  mostraram a correção), não pela idade:
                  base 0,6 (0,4 se a justificativa diz que não generaliza)
                  + 0,1 por cálculo adicional, teto 0,95.
                  `acertos` volta a zero (o contador antigo bonificava toda
                  regra a cada PJC definitivo, relevante ou não).

Por padrão só SIMULA e imprime o que faria. Para gravar: --aplicar

    python scripts/sanear_regras_aprendidas.py            # simulação
    python scripts/sanear_regras_aprendidas.py --aplicar  # grava
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_RUIDO = re.compile(
    r"comentario|tipocalculo|versaodosistema|faixaisencao|faixareducao|"
    r"descontosimplificado|indicecorrecaocustas", re.I)
_NAO_GENERALIZA = re.compile(r"n[aã]o\s+(é\s+)?generaliz|espec[ií]fic[oa] d(est|o)", re.I)


def _norm(s) -> str:
    n = unicodedata.normalize("NFKD", str(s or ""))
    return " ".join("".join(c for c in n if not unicodedata.combining(c)).lower().split())


def _chave_generica(ex: dict) -> str:
    verba = re.sub(r"\d+\s*%?", "", _norm(ex.get("verba")))
    campo = re.sub(r"\[.*?\]", "", _norm(ex.get("campo"))).split(".")[-1].split("—")[-1].strip()
    return f"{verba.strip()}::{campo}::{_norm(ex.get('para'))}"


def _eh_ruido(ex: dict, para_vazio_so_comentario: bool = True) -> bool:
    campo = _norm(ex.get("campo")).replace(" ", "")
    if "comentario" in campo:
        # só o comentário APAGADO é ruído; reescrito pode ser correção real
        return _norm(ex.get("para")) in ("", "null", "none", "(vazio)")
    return bool(_RUIDO.search(campo))


def main(aplicar: bool) -> int:
    from infrastructure.database import RegrasAprendidas, SessionLocal

    db = SessionLocal()
    try:
        regras = (db.query(RegrasAprendidas)
                  .filter(RegrasAprendidas.tipo_regra == "pjc_definitivo",
                          RegrasAprendidas.ativa == True)  # noqa: E712
                  .order_by(RegrasAprendidas.id).all())
        print(f"Regras ativas: {len(regras)}")

        ruido, grupos, sem_exemplo = [], defaultdict(list), 0
        for r in regras:
            try:
                exs = json.loads(r.exemplos_json or "[]")
            except (json.JSONDecodeError, TypeError):
                exs = []
            if not exs:
                sem_exemplo += 1
                continue
            if _eh_ruido(exs[0]):
                ruido.append(r)
                continue
            grupos[_chave_generica(exs[0])].append((r, exs))

        duplicadas, mudancas = [], []
        for chave, itens in grupos.items():
            principal, exs_p = itens[0]
            sessoes = {e.get("sessao_id") for e in exs_p}
            for outra, exs_o in itens[1:]:
                for e in exs_o:
                    if e.get("sessao_id") not in sessoes:
                        exs_p.append(e)
                        sessoes.add(e.get("sessao_id"))
                duplicadas.append((outra, principal))
            texto = " ".join(str(e.get("justificativa") or "") for e in exs_p)
            base = 0.4 if _NAO_GENERALIZA.search(texto) else 0.6
            nova = round(min(0.95, base + 0.1 * (len(sessoes) - 1)), 2)
            mudancas.append((principal, exs_p, nova))

        faixa = defaultdict(int)
        for _r, _e, nova in mudancas:
            faixa[nova] += 1
        injetaveis = sum(n for c, n in faixa.items() if c >= 0.6)
        print(f"  ruído (desativar):           {len(ruido)}")
        print(f"  duplicatas (fundir):         {len(duplicadas)}")
        print(f"  sem exemplo (intocadas):     {sem_exemplo}")
        print(f"  regras que permanecem:       {len(mudancas)}  (injetáveis ≥0,6: {injetaveis})")
        print("  confiança recalculada:       "
              + ", ".join(f"{c:.2f}→{n}" for c, n in sorted(faixa.items())))
        print("\n--- ruído (amostra)")
        for r in ruido[:8]:
            print(f"  #{r.id}: {r.acao[:110]}")
        print("\n--- duplicatas (amostra)")
        for outra, principal in duplicadas[:12]:
            print(f"  #{outra.id} → funde em #{principal.id}: {outra.acao[:90]}")
        print("\n--- mais evidência (cálculos distintos)")
        for r, exs, nova in sorted(mudancas, key=lambda t: -len({e.get('sessao_id') for e in t[1]}))[:10]:
            n = len({e.get("sessao_id") for e in exs})
            print(f"  #{r.id} ({n} cálculos, {r.confianca:.2f}→{nova:.2f}): {r.acao[:95]}")

        if not aplicar:
            print("\nSIMULAÇÃO — nada foi gravado. Use --aplicar para gravar.")
            return 0

        agora = datetime.utcnow()
        for r in ruido:
            r.ativa, r.atualizado_em = False, agora
        for outra, _p in duplicadas:
            outra.ativa, outra.atualizado_em = False, agora
        for r, exs, nova in mudancas:
            r.exemplos_json = json.dumps(exs, ensure_ascii=False)
            r.confianca, r.acertos, r.atualizado_em = nova, 0, agora
        db.commit()
        print("\nGRAVADO.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main("--aplicar" in sys.argv))
