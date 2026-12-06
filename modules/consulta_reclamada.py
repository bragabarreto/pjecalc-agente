"""Consulta da reclamada pelo CNPJ: Simples Nacional e atividade econômica.

Fonte: dados abertos da Receita Federal (via BrasilAPI). O resultado preenche,
na GERAÇÃO da prévia, dois campos reais da tela "Contribuição Social >
Ocorrências > Regerar" do PJE-Calc:

- "Atividade Econômica" (o PJE-Calc deriva Empresa, SAT/RAT e Terceiros da
  sua própria tabela — `knowledge/pje_calc_official/atividades_economicas.json`
  é a cópia dessa tabela, só para casar a descrição e informar o RAT);
- "Períodos em que o RECLAMADO optava pelo SIMPLES".

A sentença prevalece: quem chama só aplica quando ela não decide o ponto.
Tudo é best-effort — falha de rede nunca impede a prévia.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

_URL = "https://brasilapi.com.br/api/cnpj/v1/{cnpj}"
_TABELA = Path(__file__).resolve().parent.parent / "knowledge" / "pje_calc_official" / "atividades_economicas.json"


def _chave(texto: str) -> str:
    sem = unicodedata.normalize("NFD", texto or "")
    sem = "".join(c for c in sem if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[^a-z0-9]+", " ", sem).strip()


@lru_cache(maxsize=1)
def _atividades() -> dict[str, list[dict]]:
    por_chave: dict[str, list[dict]] = {}
    for item in json.loads(_TABELA.read_text(encoding="utf-8")):
        por_chave.setdefault(_chave(item["descricao"]), []).append(item)
    return por_chave


def _data(valor) -> Optional[date]:
    if not valor:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(valor)[:10], fmt).date()
        except ValueError:
            continue
    return None


def _rat_em(item: dict, quando: date) -> Optional[float]:
    for faixa in item.get("rat", []):
        ini, fim = _data(faixa["inicio"]), _data(faixa["fim"])
        if ini and ini <= quando and (fim is None or quando <= fim):
            return faixa["aliquota"]
    return None


def atividade_pjecalc(descricao_cnae: str, quando: Optional[date] = None) -> dict:
    """Casa a descrição do CNAE com a tabela do PJE-Calc.

    Devolve {"atividade": str|None, "rat_pct": float|None}. Descrição repetida
    na tabela com RAT diferente é ambígua: não escolhe.
    """
    achados = _atividades().get(_chave(descricao_cnae), [])
    if not achados:
        return {"atividade": None, "rat_pct": None}
    quando = quando or date.today()
    rats = {_rat_em(a, quando) for a in achados}
    if len(rats) > 1:
        return {"atividade": None, "rat_pct": None}
    return {"atividade": achados[0]["descricao"], "rat_pct": rats.pop()}


def _buscar_cnpj(cnpj: str) -> dict:
    import httpx

    resp = httpx.get(_URL.format(cnpj=cnpj), timeout=15, headers={"User-Agent": "pjecalc-agente"})
    resp.raise_for_status()
    return resp.json()


def consultar_reclamada(cnpj: str, data_admissao=None, data_demissao=None) -> dict:
    """Simples Nacional no contrato e atividade econômica da reclamada.

    Retorno: {"ok", "erro", "simples": {"optante_hoje", "periodo_no_contrato":
    {"inicio","fim"} em MM/AAAA | None, "aviso"}, "atividade", "rat_pct",
    "cnae_descricao"}.
    """
    digitos = re.sub(r"\D", "", cnpj or "")
    if len(digitos) != 14:
        return {"ok": False, "erro": "CNPJ deve ter 14 dígitos"}
    try:
        dados = _buscar_cnpj(digitos)
    except Exception as exc:  # rede, 404, limite da API
        return {"ok": False, "erro": f"consulta à Receita falhou: {str(exc)[:120]}"}

    adm, dem = _data(data_admissao), _data(data_demissao)
    optante = bool(dados.get("opcao_pelo_simples"))
    d_opcao, d_exclusao = _data(dados.get("data_opcao_pelo_simples")), _data(dados.get("data_exclusao_do_simples"))
    ini = fim = None
    if optante and d_opcao:
        ini, fim = d_opcao, None
    elif d_opcao and d_exclusao and d_exclusao > d_opcao:
        ini, fim = d_opcao, d_exclusao

    periodo, aviso = None, None
    if ini:
        p_ini = max(ini, adm) if adm else ini
        p_fim = min(fim, dem) if (fim and dem) else (fim or dem or date.today())
        # o PJE-Calc recusa período do Simples que termina depois do mês corrente
        p_fim = min(p_fim, date.today())
        if p_ini <= p_fim:
            periodo = {"inicio": p_ini.strftime("%m/%Y"), "fim": p_fim.strftime("%m/%Y")}
        if adm and adm < ini:
            aviso = (f"A Receita informa só a última opção pelo Simples (desde {ini.strftime('%d/%m/%Y')}); "
                     "não dá para saber se a empresa era optante antes disso.")

    ativ = atividade_pjecalc(dados.get("cnae_fiscal_descricao") or "", dem or date.today())
    return {
        "ok": True,
        "erro": None,
        "simples": {"optante_hoje": optante, "periodo_no_contrato": periodo, "aviso": aviso},
        "atividade": ativ["atividade"],
        "rat_pct": ativ["rat_pct"],
        "cnae_descricao": dados.get("cnae_fiscal_descricao"),
    }


_RE_SENTENCA_DECIDE = re.compile(r"simples\s+nacional|optante\s+(?:do|pelo)\s+simples|\bSAT\b|\bRAT\b|grau\s+de\s+risco", re.I)


def aplicar_na_previa(payload: dict, sentenca_texto: str = "", consultar=consultar_reclamada) -> Optional[dict]:
    """Preenche `empregador_cs` no JSON da prévia a partir do CNPJ da reclamada.

    Não age quando: a prévia já traz `empregador_cs`, a sentença trata do
    Simples ou do SAT/RAT (ela prevalece), ou a reclamada não tem CNPJ.
    Devolve o resultado da consulta (para o registro) ou None se não consultou.
    """
    if payload.get("empregador_cs") or _RE_SENTENCA_DECIDE.search(sentenca_texto or ""):
        return None
    doc = ((payload.get("processo") or {}).get("reclamado") or {}).get("doc_fiscal") or {}
    if str(doc.get("tipo") or "").upper() != "CNPJ" or len(re.sub(r"\D", "", str(doc.get("numero") or ""))) != 14:
        return None
    par = payload.get("parametros_calculo") or {}
    # fim = término do cálculo: a projeção do aviso também é período do Simples
    res = consultar(doc["numero"], par.get("data_admissao"),
                    par.get("data_termino_calculo") or par.get("data_demissao"))
    if not res.get("ok"):
        return res
    periodo = res["simples"]["periodo_no_contrato"]
    if res["atividade"] or periodo:
        payload["empregador_cs"] = {
            "atividade_economica": res["atividade"],
            "periodos_simples": [periodo] if periodo else [],
        }
    return res
