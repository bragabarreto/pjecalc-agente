# learning/revisao_aprendizado.py — aprendizado a partir da REVISÃO do usuário
#
# Regra do usuário (06/12/2026): "o aprendizado deve valer para todas as
# etapas". O Plano 3 só aprendia do PJC definitivo (fim do fluxo). Este módulo
# aprende das duas revisões humanas que acontecem ANTES da automação:
#
#   • Etapa 1 — as correções que o revisor escreveu ao resumo da IA
#     (compreensão da sentença);
#   • Prévia  — o que o revisor mudou entre a prévia que a IA gerou
#     (`previa_v2/originais/<sessao>.json`) e a prévia que ele confirmou
#     (verbas e parâmetros).
#
# As regras entram no MESMO estoque do Plano 3 (`RegrasAprendidas`,
# tipo_regra='pjc_definitivo', exemplo com `origem='revisao_previa'`): mesma
# deduplicação, mesma seleção por verba do caso, mesmo canal de injeção e a
# mesma detecção de contradições. A automação é alcançada por meio da prévia —
# o bot só aplica o que a prévia traz.
#
# Disparado em background na confirmação da prévia. Best-effort e idempotente
# (o mesmo conteúdo revisado não é analisado duas vezes).

from __future__ import annotations
from learning import anonimo as _anonimo

import hashlib
import json
import logging
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_REVISOES_DIR = Path("data/calculations/aprendizado_pjc/revisoes")
_MAX_LINHAS = 250

# Campos que não são decisão de cálculo (metadados, texto livre de apoio)
_IGNORAR = {"meta", "comentarios", "comentario", "observacoes", "observacao",
            "comentarios_jg", "confianca", "id", "_ocorrencias_editadas",
            "padrao_pjecalc_aplicado", "nome_sentenca",
            "doc_fiscal"}      # CPF/CNPJ: dado pessoal, nunca vai à IA do aprendizado
# Chaves que identificam um item dentro de uma lista
_CHAVES_NOME = ("nome_pjecalc", "nome", "alvo", "descricao", "periodo_aquisitivo_inicio",
                "competencia", "data_inicial", "data")

_SYSTEM_REVISAO = """Você é um especialista em Direito do Trabalho e no PJE-Calc.

Uma IA leu uma sentença trabalhista, apresentou um RESUMO para validação e
depois gerou a PRÉVIA do cálculo (parâmetros do PJE-Calc). O CALCULISTA revisou
as duas coisas: escreveu correções ao resumo e editou campos da prévia antes de
confirmá-la. Você recebe essas correções e o contexto do caso.

Sua tarefa: para cada correção, decidir se ela revela uma REGRA GENERALIZÁVEL
(algo que a IA deveria ter compreendido ou parametrizado diferente em casos
semelhantes) ou um ajuste específico deste caso.

Formato obrigatório da resposta (JSON válido, sem markdown):
{
  "regras": [
    {
      "verba": "NOME DA VERBA/REFLEXO/SEÇÃO afetada (ou 'GLOBAL')",
      "campo": "campo da prévia alterado (copiar do diff) ou, em correção do resumo, o aspecto corrigido (ex.: 'periodo', 'base de cálculo', 'verba deferida')",
      "de": "o que a IA havia posto", "para": "o que o calculista definiu",
      "condicao": "QUANDO aplicar (sinais observáveis na sentença/contexto)",
      "acao": "o que a IA deve fazer em casos semelhantes",
      "generalizavel": true,
      "justificativa": "fundamento jurídico/operacional em 1 frase"
    }
  ],
  "resumo": "1-2 frases sobre o que esta revisão ensinou"
}

Diretrizes:
- Valor, data ou nome que só existe NESTE processo (salário, datas do
  contrato, valor arbitrado) não é regra: omita ou marque generalizavel=false.
- A condição deve citar SINAIS OBSERVÁVEIS na sentença — nunca "sempre" sem
  qualificação, exceto para constantes legais.
- Uma regra por correção raiz; várias linhas do diff com a mesma causa viram
  uma regra só.
- Nunca gere regra sobre comentários/observações.
- Se a correção apenas supre dado que a sentença não trazia (o calculista
  consultou outro documento), não é erro da IA: omita."""


def _norm(s: Any) -> str:
    n = unicodedata.normalize("NFKD", str(s or ""))
    return " ".join("".join(c for c in n if not unicodedata.combining(c)).lower().split())


def _nome_item(item: Any, idx: int) -> str:
    if isinstance(item, dict):
        for k in _CHAVES_NOME:
            if item.get(k):
                return str(item[k])
    return f"#{idx + 1}"


def _vazio(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _fmt(v: Any) -> str:
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)[:160]
    return str(v)


def diff_previa(original: Any, confirmada: Any, caminho: str = "") -> list[str]:
    """Linhas legíveis com o que mudou entre a prévia gerada pela IA e a
    confirmada pelo revisor. Listas de objetos são casadas pelo NOME do item
    (verba, reflexo, histórico), não pela posição."""
    linhas: list[str] = []
    if isinstance(original, dict) and isinstance(confirmada, dict):
        for k in sorted(set(original) | set(confirmada)):
            if k in _IGNORAR:
                continue
            sub = f"{caminho}.{k}" if caminho else k
            linhas.extend(diff_previa(original.get(k), confirmada.get(k), sub))
        return linhas
    if isinstance(original, list) and isinstance(confirmada, list) and (
            any(isinstance(i, dict) for i in original + confirmada)):
        def _indexar(lst):
            out: dict[str, Any] = {}
            for i, it in enumerate(lst):
                chave = _norm(_nome_item(it, i))
                while chave in out:          # homônimos: preserva a ordem
                    chave += "'"
                out[chave] = (it, _nome_item(it, i))
            return out
        a, b = _indexar(original), _indexar(confirmada)
        for chave in list(a) + [c for c in b if c not in a]:
            if chave in a and chave in b:
                linhas.extend(diff_previa(a[chave][0], b[chave][0],
                                          f"{caminho}[{a[chave][1]}]"))
            elif chave in a:
                linhas.append(f"{caminho}[{a[chave][1]}]: REMOVIDO pelo revisor "
                              f"(a IA havia emitido {_fmt(a[chave][0])})")
            else:
                linhas.append(f"{caminho}[{b[chave][1]}]: ADICIONADO pelo revisor "
                              f"→ {_fmt(b[chave][0])}")
        return linhas
    if original != confirmada and not (_vazio(original) and _vazio(confirmada)):
        linhas.append(f"{caminho}: {_fmt(original)} → {_fmt(confirmada)}")
    return linhas


def correcoes_do_resumo(estado: dict | None) -> list[str]:
    """Textos que o revisor escreveu para corrigir o resumo (Etapa 1)."""
    out = []
    for turno in (estado or {}).get("conversa", []):
        if turno.get("role") != "user" or turno.get("auto"):
            continue
        texto = str(turno.get("texto_original") or turno.get("texto") or "").strip()
        if not texto or texto.lower() == "confirmar" or texto.startswith(
                "A resposta anterior não era JSON válido"):
            continue
        out.append(texto)
    return out


def _carregar_json(p: Path) -> dict | None:
    try:
        from modules import cofre_sessao
        return json.loads(cofre_sessao.le(p))       # a prévia original da sessão sob sigilo está cifrada
    except Exception:  # noqa: BLE001 — ausente, ilegível ou de cálculo encerrado
        return None


@_anonimo.na_sessao
def aprender_da_revisao(sessao_id: str, db, orchestrator=None,
                        original: dict | None = None,
                        confirmada: dict | None = None,
                        estado_extracao: dict | None = None) -> dict:
    """Gera/reconfirma regras a partir da revisão humana desta sessão.
    Retorna {"regras_novas", "regras_reconfirmadas", "conflitos_abertos",
    "linhas", "resumo"} (+ "erro"). Nunca levanta."""
    out: dict[str, Any] = {"regras_novas": 0, "regras_reconfirmadas": 0,
                           "conflitos_abertos": 0, "linhas": 0, "resumo": ""}
    try:
        if original is None or confirmada is None:
            from modules.webapp_v2 import _STORE_DIR, _load_previa
            if original is None:
                original = _carregar_json(_STORE_DIR / "originais" / f"{sessao_id}.json")
            if confirmada is None:
                confirmada = _load_previa(sessao_id)
        if estado_extracao is None:
            try:
                from modules.webapp_extracao import _load_estado
                estado_extracao = _load_estado(sessao_id)
            except Exception:
                estado_extracao = None

        edicoes = (diff_previa(original, confirmada)
                   if original and confirmada else [])
        correcoes = correcoes_do_resumo(estado_extracao)
        # o que o assistente do conector registrou (motivo das correções; no
        # modo A, as correções ao resumo feitas na conversa)
        from learning.conector_aprendizado import bloco_para_analise, linhas as _obs_linhas
        registros = _obs_linhas(sessao_id, ("extracao", "previa"))
        out["linhas"] = len(edicoes) + len(correcoes) + len(registros)
        if not edicoes and not correcoes and not registros:
            out["resumo"] = "Prévia confirmada sem alteração — nada a aprender."
            return out

        # idempotência: confirmar de novo a mesma revisão não reanalisa
        marca = hashlib.sha1(json.dumps([edicoes, correcoes] + ([registros] if registros else []),
                                        ensure_ascii=False)
                             .encode("utf-8")).hexdigest()
        _REVISOES_DIR.mkdir(parents=True, exist_ok=True)
        arq = _REVISOES_DIR / f"{sessao_id}.json"
        anterior = _carregar_json(arq) or {}
        if anterior.get("marca") == marca and not anterior.get("resultado", {}).get("erro"):
            return {**anterior.get("resultado", out), "repetida": True}

        if orchestrator is None:
            from core.llm_orchestrator import LLMOrchestrator
            from infrastructure.config import get_settings
            orchestrator = LLMOrchestrator(settings=get_settings())
        from core.llm_orchestrator import TaskType
        from learning.pjc_aprendizado import (
            _auditar_novas, _chamar_llm, _contexto_da_previa, _persistir_regras)

        contexto = _contexto_da_previa(sessao_id)
        prompt = "## Contexto do caso (prévia confirmada)\n" + contexto
        if correcoes:
            prompt += ("\n\n## Correções que o calculista escreveu ao RESUMO da IA (Etapa 1)\n"
                       + "\n".join(f"- {c}" for c in correcoes))
        if edicoes:
            extra = len(edicoes) - _MAX_LINHAS
            prompt += ("\n\n## Campos que o calculista alterou na PRÉVIA (IA → confirmado)\n"
                       + "\n".join(f"- {l}" for l in edicoes[:_MAX_LINHAS])
                       + (f"\n- (… mais {extra} linha(s) omitida(s))" if extra > 0 else ""))
        prompt += bloco_para_analise(sessao_id, ("extracao", "previa"))
        prompt += ("\n\n## Tarefa\nGere as regras conforme o formato. "
                   "Responda APENAS com JSON válido.")

        result, erro, bruta = _chamar_llm(orchestrator, TaskType.LEARNING_ANALYSIS,
                                          prompt, system=_SYSTEM_REVISAO)
        if erro:
            out["erro"], out["resposta_bruta"] = erro, bruta
        regras = result.get("regras", []) if isinstance(result, dict) else []
        out["resumo"] = str(result.get("resumo") or "") if isinstance(result, dict) else ""
        novas_objs: list = []
        novas, reconf, conflitos = _persistir_regras(
            db, sessao_id, regras, contexto=contexto,
            origem="revisao_previa", novas_objs=novas_objs)
        conflitos += _auditar_novas(db, novas_objs, orchestrator)
        out.update(regras_novas=novas, regras_reconfirmadas=reconf,
                   conflitos_abertos=conflitos)
        from modules import cofre_sessao as _cofre
        _cofre.grava(arq, sessao_id, json.dumps(_anonimo.limpa_obj(sessao_id, {
            "sessao_id": sessao_id, "marca": marca,
            "em": datetime.utcnow().isoformat() + "Z",
            "edicoes_previa": edicoes, "correcoes_resumo": correcoes,
            "registros_conector": registros,
            "resultado": out,
        }), ensure_ascii=False, indent=2))
        logger.info("Aprendizado da revisão (%s): %d linha(s) → %d regra(s) nova(s), "
                    "%d reconfirmada(s), %d contradição(ões)",
                    sessao_id, out["linhas"], novas, reconf, conflitos)
    except Exception as e:
        out["erro"] = f"{type(e).__name__}: {e}"
        logger.warning("aprender_da_revisao(%s): %s", sessao_id, e, exc_info=True)
    return out


def aprender_da_revisao_em_background(sessao_id: str) -> None:
    """Entry-point p/ thread/BackgroundTasks — sessão de DB própria."""
    try:
        from infrastructure.database import SessionLocal
        db = SessionLocal()
        try:
            aprender_da_revisao(sessao_id, db)
        finally:
            db.close()
    except Exception as e:
        logger.warning("aprender_da_revisao_em_background(%s): %s", sessao_id, e)
