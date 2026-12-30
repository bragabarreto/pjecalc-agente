"""Aprendizado alimentado pelo CONECTOR (MCP) — 10/12/2026.

O assistente que conduz o cálculo pelo conector vê o que o app não vê: o
trecho da sentença que motivou cada correção, o que o usuário disse na
conversa, o que a execução deixou pendente e o que o relatório final mostrou.
Este módulo guarda esses registros por sessão e os entrega às duas análises
que já geram regras (revisão da prévia e PJC definitivo). Não cria regra por
conta própria: o estoque, a deduplicação e as contradições continuam nos
módulos `revisao_aprendizado`, `pjc_aprendizado` e `pjc_conflito`.

Etapas: extracao (leitura da sentença/resumo), previa (campos da prévia),
automacao (o que o PJE-Calc recebeu) e arquivos (.PJC e relatório).

Best-effort em tudo: falha aqui nunca interfere no cálculo.
"""
from __future__ import annotations
from learning import anonimo as _anonimo

import json
import logging
import re
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

ETAPAS = ("extracao", "previa", "automacao", "arquivos")
_ROTULO = {"extracao": "leitura da sentença", "previa": "prévia",
           "automacao": "automação", "arquivos": "arquivos do cálculo"}
_MAX_POR_SESSAO = 200
_MAX_CAMPO = 600


def _arquivo(sessao_id: str) -> Path:
    from modules.webapp_v2 import _STORE_DIR
    d = _STORE_DIR / "observacoes"
    d.mkdir(exist_ok=True)
    return d / f"{sessao_id}.json"


def observacoes(sessao_id: str) -> list[dict]:
    try:
        return json.loads(_arquivo(sessao_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False)
    return re.sub(r"\s+", " ", str(v)).strip()[:_MAX_CAMPO]


def registrar(sessao_id: str, itens: list, origem: str = "assistente") -> int:
    """Acrescenta observações à sessão. Item sem etapa válida ou sem conteúdo é
    ignorado; repetição idêntica não duplica. Devolve quantas foram gravadas."""
    atuais = observacoes(sessao_id)
    vistos = {json.dumps({k: o.get(k) for k in ("etapa", "verba", "campo", "de", "para", "motivo")},
                         ensure_ascii=False, sort_keys=True) for o in atuais}
    from learning import anonimo
    novas = 0
    for it in itens or []:
        if not isinstance(it, dict):
            continue
        it = anonimo.limpa_obj(sessao_id, it)      # sessão sob sigilo: sem nome nem dado pessoal
        o = {"etapa": _txt(it.get("etapa")).lower(), "verba": _txt(it.get("verba")),
             "campo": _txt(it.get("campo")), "de": _txt(it.get("de")),
             "para": _txt(it.get("para")), "motivo": _txt(it.get("motivo"))}
        if o["etapa"] not in ETAPAS or not (o["motivo"] or o["para"]):
            continue
        chave = json.dumps(o, ensure_ascii=False, sort_keys=True)
        if chave in vistos or len(atuais) >= _MAX_POR_SESSAO:
            continue
        vistos.add(chave)
        atuais.append({**o, "origem": origem, "em": datetime.utcnow().isoformat() + "Z"})
        novas += 1
    if novas:
        _arquivo(sessao_id).write_text(json.dumps(atuais, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    return novas


_RE_PASSO = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]")


def _contido(pedido, ficou) -> bool:
    if isinstance(pedido, dict):
        return isinstance(ficou, dict) and all(_contido(v, ficou.get(k)) for k, v in pedido.items())
    if isinstance(pedido, list):
        return (isinstance(ficou, list) and len(ficou) == len(pedido)
                and all(_contido(a, b) for a, b in zip(pedido, ficou)))
    if isinstance(pedido, bool) or isinstance(ficou, bool):
        return str(pedido).lower() == str(ficou).lower()
    try:
        return abs(float(pedido) - float(ficou)) < 1e-9
    except (TypeError, ValueError):
        return str(pedido) == str(ficou)


def _estado_final(o: dict, previa) -> str:
    """Nota quando a alteração registrada NÃO é o que ficou na prévia final
    (0001713-73: o saldo alterado para INFORMADO voltou a CALCULADO por regra
    do sistema; o registro dizia INFORMADO e a IA do aprendizado, que lê os
    registros, descrevia o cálculo errado mesmo instruída a seguir a prévia).
    Só marca o que dá para conferir com segurança; na dúvida, não marca."""
    campo, para = o.get("campo") or "", o.get("para") or ""
    if (o.get("etapa") != "previa" or not isinstance(previa, dict) or not para
            or "[+]" in campo or "PREVALECEU" in (o.get("motivo") or "")
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])*", campo)):
        return ""
    passos = [m.group(1) if m.group(1) else int(m.group(2)) for m in _RE_PASSO.finditer(campo)]
    # a lista de verbas pode ter mudado de ordem: confere a verba pelo nome
    if o.get("verba") and len(passos) > 1 and passos[0] == "verbas_principais":
        try:
            v = previa["verbas_principais"][passos[1]]
            if o["verba"] not in (str(v.get("nome_pjecalc") or ""), str(v.get("nome_sentenca") or "")):
                return ""
        except (KeyError, IndexError, TypeError, AttributeError):
            return ""
    ficou = previa
    for p_ in passos:
        try:
            ficou = ficou[p_]
        except (KeyError, IndexError, TypeError):
            ficou = None
            break
    if para == "(removido)":
        igual = ficou in (None, "", [], {})
    elif para[:1] in "{[":
        try:
            igual = _contido(json.loads(para), ficou)
        except ValueError:
            return ""                      # registro cortado: não dá para conferir
    else:
        igual = _contido(para, getattr(ficou, "value", ficou)) if not isinstance(ficou, (dict, list)) else False
    if igual:
        return ""
    return f" [NÃO É O ESTADO FINAL: na prévia confirmada este campo ficou {_txt(ficou)[:160] or '(vazio)'}]"


def linhas(sessao_id: str, etapas: tuple = ETAPAS) -> list[str]:
    out = []
    try:
        from modules.webapp_v2 import _load_previa
        previa = _load_previa(sessao_id)
    except Exception:  # noqa: BLE001
        previa = None
    for o in observacoes(sessao_id):
        if o.get("etapa") not in etapas:
            continue
        alvo = " / ".join(x for x in (o.get("verba"), o.get("campo")) if x)
        troca = (f"{o.get('de') or '(vazio)'} → {o['para']}" if o.get("para") else "")
        partes = [x for x in (alvo, troca) if x]
        linha = f"[{_ROTULO[o['etapa']]}] " + ": ".join(partes)
        if o.get("motivo"):
            linha += (" — " if partes else "") + o["motivo"]
        out.append(linha + _estado_final(o, previa))
    return out


# ── sinais da execução (o que a automação deixou registrado) ─────────────────

_RE_SINAL = re.compile(r"🛑|PENDÊNCIA|PENDENCIA|FALTANTES|NÃO configurada|não apurado", re.I)
_MAX_SINAIS = 25


def sinais_automacao(sessao_id: str) -> list[str]:
    """Pendências da ÚLTIMA execução: linhas 🛑 do registro e o que a
    conferência prévia × PJC acusou. Serve para a análise separar o que foi
    falha da automação do que foi erro de leitura da sentença."""
    out: list[str] = []
    try:
        from modules.webapp_v2 import _STORE_DIR
        log = _STORE_DIR / "logs" / f"{sessao_id}_automation.log"
        if log.exists():
            from modules import cofre_sessao
            texto = cofre_sessao.texto_de_linhas(log)
            ultima = texto.rsplit("===== RUN", 1)[-1]
            vistos = set()
            for l in ultima.splitlines():
                l = l.strip()
                if _RE_SINAL.search(l) and "LIMITAÇÃO À INICIAL" not in l and "HONORÁRIOS SEM AS MULTAS" not in l and l not in vistos:
                    vistos.add(l)
                    out.append(l[:300])
        fid = _STORE_DIR / f"{sessao_id}.fidelidade.json"
        if fid.exists():
            from modules import cofre_sessao
            d = json.loads(cofre_sessao.le(fid))
            for k, v in (d.items() if isinstance(d, dict) else []):
                if k in ("verbas_faltantes", "reflexos_faltantes", "reflexos_duplicados",
                         "reflexos_extras", "escopo_deferido") and v:
                    out.append(f"conferência prévia × PJC — {k}: "
                               + json.dumps(v, ensure_ascii=False)[:500])
    except Exception as e:  # noqa: BLE001
        logger.warning("sinais_automacao(%s): %s", sessao_id, e)
    return out[-_MAX_SINAIS:]


def bloco_para_analise(sessao_id: str, etapas: tuple = ETAPAS,
                       com_sinais: bool = False) -> str:
    """Trecho de prompt com o que o conector registrou (vazio se nada houver)."""
    try:
        partes = []
        obs = linhas(sessao_id, etapas)
        if obs:
            partes.append(
                "\n\n## Registros do assistente que conduziu o cálculo (aprovados pelo calculista)\n"
                "Dizem o MOTIVO das correções e o que foi observado em cada etapa. Use-os para "
                "escrever a condição da regra; não são regra por si.\n"
                + "\n".join(f"- {l}" for l in obs))
        if com_sinais:
            sin = sinais_automacao(sessao_id)
            if sin:
                partes.append(
                    "\n\n## Pendências que a automação registrou nesta execução\n"
                    "Correção que apenas repara um destes pontos é FALHA DA AUTOMAÇÃO, não erro "
                    "de leitura da sentença: não gere regra de extração para ela.\n"
                    + "\n".join(f"- {l}" for l in sin))
        return "".join(partes)
    except Exception as e:  # noqa: BLE001
        logger.warning("bloco_para_analise(%s): %s", sessao_id, e)
        return ""


# ── relatório (PDF) do cálculo corrigido, quando não há o .PJC ───────────────
# O PDF só traz VALORES; a causa (o parâmetro alterado) não está nele. Por isso
# a análise depende da explicação do calculista e só gera regra quando a causa
# é identificável — diferença de valor sem causa não vira regra.

_MAX_DIFF_PDF = 400
_MAX_TEXTO_PDF = 30000

_SYSTEM_RELATORIO = """Você é um especialista em Direito do Trabalho e no PJE-Calc.

Um cálculo foi gerado automaticamente e o CALCULISTA o corrigiu à mão. Você NÃO
tem o arquivo de parâmetros corrigido: tem a EXPLICAÇÃO do calculista e, quando
houver, as linhas que mudaram entre o relatório gerado e o relatório corrigido
(valores). Valor diferente é SINTOMA; a regra precisa da CAUSA (qual parâmetro
ou leitura da sentença estava errado).

Gere regra SOMENTE quando a causa estiver dita na explicação ou for inequívoca
pelas linhas. Sem causa identificável, devolva "regras": [] e diga no resumo o
que faltou saber. Nunca gere regra sobre valor, data ou nome que só existe
neste processo. Correção que apenas repara falha da automação não é regra.

Responda APENAS com JSON:
{"regras": [{"verba": "...", "campo": "...", "de": "...", "para": "...",
  "condicao": "QUANDO aplicar (sinais observáveis na sentença)",
  "acao": "o que fazer em casos semelhantes", "generalizavel": true,
  "justificativa": "1 frase"}],
 "resumo": "1-2 frases"}"""


def _arq_relatorio(sessao_id: str) -> Path:
    from learning.pjc_aprendizado import _APRENDIZADO_DIR
    _APRENDIZADO_DIR.mkdir(parents=True, exist_ok=True)
    return _APRENDIZADO_DIR / f"{sessao_id}_relatorio.json"


def diff_relatorios(gerado: str, corrigido: str) -> list[str]:
    """Linhas que saíram (-) e entraram (+) entre os dois relatórios."""
    import difflib
    a = [re.sub(r"\s+", " ", l).strip() for l in (gerado or "").splitlines()]
    b = [re.sub(r"\s+", " ", l).strip() for l in (corrigido or "").splitlines()]
    return [l for l in difflib.unified_diff([x for x in a if x], [x for x in b if x],
                                            n=0, lineterm="")
            if l[:1] in "+-" and not l.startswith(("+++", "---"))][:_MAX_DIFF_PDF]


def guardar_relatorio_corrigido(sessao_id: str, texto_corrigido: str,
                                texto_gerado: str, explicacao: str) -> dict:
    reg = {"sessao_id": sessao_id, "em": datetime.utcnow().isoformat() + "Z",
           "explicacao": (explicacao or "").strip(),
           "tem_relatorio_gerado": bool((texto_gerado or "").strip()),
           "diff": diff_relatorios(texto_gerado, texto_corrigido) if (texto_gerado or "").strip() else [],
           "texto_corrigido": "" if (texto_gerado or "").strip() else (texto_corrigido or "")[:_MAX_TEXTO_PDF]}
    _arq_relatorio(sessao_id).write_text(json.dumps(reg, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    return reg


@_anonimo.na_sessao
def analisar_relatorio(sessao_id: str, db, orchestrator=None) -> dict:
    """Regras a partir do relatório corrigido + explicação. Nunca levanta."""
    out: dict = {"regras_novas": 0, "regras_reconfirmadas": 0, "conflitos_abertos": 0, "resumo": ""}
    arq = _arq_relatorio(sessao_id)
    try:
        reg = json.loads(arq.read_text(encoding="utf-8"))
        from core.llm_orchestrator import TaskType
        from learning.pjc_aprendizado import (
            _auditar_novas, _chamar_llm, _contexto_da_previa, _persistir_regras)
        if orchestrator is None:
            from core.llm_orchestrator import LLMOrchestrator
            from infrastructure.config import get_settings
            orchestrator = LLMOrchestrator(settings=get_settings())
        contexto = _contexto_da_previa(sessao_id)
        prompt = "## Contexto do caso (prévia confirmada)\n" + contexto
        prompt += ("\n\n## Explicação do calculista sobre o que corrigiu\n"
                   + (reg.get("explicacao") or "(não informada)"))
        if reg.get("diff"):
            prompt += ("\n\n## Linhas que mudaram no relatório (- gerado, + corrigido)\n"
                       + "\n".join(reg["diff"]))
        elif reg.get("texto_corrigido"):
            prompt += ("\n\n## Relatório corrigido (não há relatório gerado para comparar)\n"
                       + reg["texto_corrigido"])
        prompt += bloco_para_analise(sessao_id, com_sinais=True)
        prompt += "\n\n## Tarefa\nGere as regras conforme o formato. Responda APENAS com JSON válido."
        result, erro, bruta = _chamar_llm(orchestrator, TaskType.LEARNING_ANALYSIS,
                                          prompt, system=_SYSTEM_RELATORIO)
        if erro:
            out["erro"], out["resposta_bruta"] = erro, bruta
        regras = result.get("regras", []) if isinstance(result, dict) else []
        out["resumo"] = str(result.get("resumo") or "") if isinstance(result, dict) else ""
        novas_objs: list = []
        novas, reconf, conflitos = _persistir_regras(
            db, sessao_id, regras, contexto=contexto,
            origem="relatorio_corrigido", novas_objs=novas_objs)
        conflitos += _auditar_novas(db, novas_objs, orchestrator)
        out.update(regras_novas=novas, regras_reconfirmadas=reconf, conflitos_abertos=conflitos)
    except Exception as e:  # noqa: BLE001
        out["erro"] = f"{type(e).__name__}: {e}"
        logger.warning("analisar_relatorio(%s): %s", sessao_id, e, exc_info=True)
    try:
        reg = json.loads(arq.read_text(encoding="utf-8"))
        reg["aprendizado"] = {**out, "analisado_em": datetime.utcnow().isoformat() + "Z"}
        arq.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return out


def analisar_relatorio_em_background(sessao_id: str) -> None:
    try:
        from infrastructure.database import SessionLocal
        db = SessionLocal()
        try:
            analisar_relatorio(sessao_id, db)
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("analisar_relatorio_em_background(%s): %s", sessao_id, e)


def situacao(sessao_id: str) -> dict:
    """O que o aplicativo já aprendeu (ou tem para aprender) com este cálculo."""
    out: dict = {"observacoes": len(observacoes(sessao_id)), "revisao": None,
                 "pjc_definitivo": None, "sinais_automacao": len(sinais_automacao(sessao_id))}
    try:
        from learning.revisao_aprendizado import _REVISOES_DIR, _carregar_json
        r = _carregar_json(_REVISOES_DIR / f"{sessao_id}.json")
        if r:
            out["revisao"] = {"em": r.get("em"), **(r.get("resultado") or {})}
    except Exception:  # noqa: BLE001
        pass
    try:
        from learning.pjc_aprendizado import _APRENDIZADO_DIR
        from learning.pjc_diff import carregar_relatorio
        rel = carregar_relatorio(sessao_id, _APRENDIZADO_DIR)
        if rel:
            out["pjc_definitivo"] = {"resumo": rel.get("resumo"),
                                     "aprendizado": rel.get("aprendizado"),
                                     "sem_correcao": rel.get("sem_correcao")}
    except Exception:  # noqa: BLE001
        pass
    try:
        r = json.loads(_arq_relatorio(sessao_id).read_text(encoding="utf-8"))
        out["relatorio_corrigido"] = {"linhas": len(r.get("diff") or []),
                                      "aprendizado": r.get("aprendizado")}
    except Exception:  # noqa: BLE001
        out["relatorio_corrigido"] = None
    return out
