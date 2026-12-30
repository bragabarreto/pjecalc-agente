# learning/pjc_aprendizado.py — Plano 3 do Learning Engine (FATIAS 2 e 3)
#
# FATIA 2 — análise LLM do diff PJC gerado ↔ PJC definitivo (learning/pjc_diff):
#   cada correção manual detectada vira uma REGRA candidata em RegrasAprendidas
#   (tipo_regra='pjc_definitivo'), com a unidade de aprendizado (verba, campo,
#   contexto) — nunca "tipo de processo" (cálculos são misturas de verbas).
#
# FATIA 3 — injeção + ciclo de confiança:
#   • montar_bloco_pjc_definitivo(db) devolve o bloco markdown p/ a extração
#     (Etapa 2), no MESMO canal do Plano 2 (montar_bloco_aprendizado).
#   • ciclo_confianca_pjc(): a cada novo PJC definitivo, regras cuja correção
#     NÃO se repetiu (a automação acertou) ganham confiança; a reincidência da
#     MESMA correção reconfirma a regra (dedup +0.1); confiança < 0.2 arquiva.
#
# Regras nascem com confiança 0.6 quando o LLM as classifica GENERALIZÁVEIS
# (injetáveis de imediato) e 0.4 quando específicas do caso (só entram no
# prompt se reincidirem). A sentença do caso e os invariantes do prompt SEMPRE
# prevalecem sobre regra aprendida.
#
# Invariante: TODO o fluxo é best-effort — falha de aprendizado NUNCA pode
# quebrar upload/automação. Exceções são engolidas e logadas.

from __future__ import annotations
from learning import anonimo as _anonimo

import json
import logging
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_APRENDIZADO_DIR = Path("data/calculations/aprendizado_pjc")

# Confiança inicial e ciclo
_CONF_GENERALIZAVEL = 0.6   # injetável de imediato
_CONF_CASO = 0.4            # só injeta se reincidir
_CONF_REINCIDENCIA = 0.1    # mesma correção em novo PJC definitivo
_CONF_ACERTO = 0.05         # regra aplicada e correção NÃO se repetiu
_CONF_PISO_ARQUIVO = 0.2    # abaixo disso, ativa=False
_CONF_TETO = 0.95

LIMIAR_INJECAO = 0.6

# #80-DP: teto de saída da análise. O default do orquestrador (4096) TRUNCAVA
# a resposta em diffs grandes (0001156-86: 68 campos + 12 entidades → JSON
# cortado → parse falhava → 0 regras, resumo vazio, sem erro registrado).
MAX_TOKENS_ANALISE = 16000
_MAX_RESPOSTA_BRUTA = 3000


def _norm(s: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(s or ""))
    sem = "".join(c for c in nfkd if not unicodedata.combining(c))
    return " ".join(sem.lower().split())


# ── Relevância da regra para o caso (auditoria 06/12/2026) ───────────────────
# O bloco injetado era o MESMO para qualquer sentença: top-25 por confiança,
# com 245 regras empatadas no teto — nenhuma regra criada desde 09/2026 chegou
# à extração. A seleção passa a ser pela VERBA da regra estar presente no caso.
_STOP_VERBA = {
    "de", "do", "da", "dos", "das", "e", "a", "o", "em", "por", "com", "sobre",
    "reflexo", "reflexos", "artigo", "art", "clt", "global",
}


def _secoes_globais_norm() -> set[str]:
    try:
        from learning.pjc_diff import _SECOES_GLOBAIS
        return {_norm(x) for x in _SECOES_GLOBAIS}
    except Exception:
        return set()


def _tokens(texto: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", _norm(texto))
            if w not in _STOP_VERBA and (len(w) >= 3 or w.isdigit())]


def relevancia_regra(verba: str, tokens_caso: set[str]) -> int:
    """2 = a verba da regra está no caso; 1 = regra geral (GLOBAL ou seção do
    cálculo — FGTS, honorários, IRPF…); 0 = verba ausente (não se aplica)."""
    if _norm(verba) in _secoes_globais_norm():
        return 1
    toks = _tokens(verba)
    if not toks:
        return 1
    presentes = sum(1 for t in toks if t in tokens_caso)
    return 2 if presentes / len(toks) >= 0.6 else 0


def _verba_da_regra(r) -> tuple[str, int]:
    """(verba do 1º exemplo, nº de cálculos distintos que evidenciam a regra)."""
    try:
        exs = json.loads(r.exemplos_json or "[]")
    except (json.JSONDecodeError, TypeError):
        return "", 0
    if not exs:
        return "", 0
    return str(exs[0].get("verba") or ""), len({e.get("sessao_id") for e in exs})


_SYSTEM_PROMPT = """Você é um especialista em Direito do Trabalho e no PJE-Calc.

Um cálculo foi gerado automaticamente (a partir da sentença) e o CALCULISTA fez
correções manuais no PJE-Calc antes de incorporar o cálculo ao processo. Você
recebe o DIFF de parâmetros (gerado → definitivo) e o contexto do caso.

Sua tarefa: para cada correção, decidir se ela revela uma REGRA GENERALIZÁVEL
(algo que a automação deveria fazer diferente em casos semelhantes) ou um
ajuste específico deste caso (valor particular, preferência pontual).

Formato obrigatório da resposta (JSON válido, sem markdown):
{
  "regras": [
    {
      "verba": "NOME DA VERBA/REFLEXO/SEÇÃO afetada (ou 'GLOBAL')",
      "campo": "caminho do campo no diff (copiar exatamente)",
      "de": "valor gerado", "para": "valor corrigido",
      "condicao": "QUANDO aplicar (sinais na sentença/contexto, ex.: 'quando houver jornada 12x36')",
      "acao": "o que a automação deve fazer (ex.: 'usar divisor 180 na verba X')",
      "generalizavel": true,
      "decorre_de_mudanca_da_sentenca": false,
      "justificativa": "fundamento jurídico/operacional em 1 frase"
    }
  ],
  "resumo": "1-2 frases sobre o que este PJC definitivo ensinou"
}

Diretrizes:
- NÃO crie regra para ajustes de valor específicos do caso sem padrão
  (generalizavel=false nesses casos, ou omita se irrelevante).
- A condição deve citar SINAIS OBSERVÁVEIS na sentença/contexto — nunca
  "sempre" sem qualificação, exceto para constantes legais.
- PARTICULARIDADES DO CASO: leia a sentença fornecida e identifique VOCÊ o que
  este caso tem de próprio e explica a correção (norma coletiva, tipo de
  empregado, jornada reconhecida, critério fixado pelo juiz, modalidade da
  rescisão). Nem toda correção serve para todos os casos: muitas valem só em
  condições específicas — escreva essas condições em `condicao`. O que o
  usuário informar como particularidade (nos registros) complementa a sua
  leitura; não a substitui.
- Uma regra por correção raiz; não desdobre a mesma causa em várias regras.
- COMENTÁRIOS/OBSERVAÇÕES removidos ou esvaziados no PJC definitivo NÃO são
  correções: o calculista USA os comentários gerados como checklist de revisão
  e os apaga verba a verba conforme revisa. NUNCA gere regra para suprimir,
  reduzir ou deixar de emitir comentários (campos comentario/observacao/
  comentarios_jg e afins) — a automação deve continuar gerando-os.
- ⚠️ SENTENÇA DEFINITIVA (quando fornecida): o calculista pode ter ALTERADO o
  texto da sentença durante a revisão (corrigindo/esclarecendo um parâmetro
  contraditório — excepcionalmente mudando o julgamento). Nesse caso o PJC
  definitivo reflete o texto NOVO, e o cálculo gerado refletia o ANTIGO.
  Então:
  • correção que decorre APENAS da mudança do texto NÃO é erro da automação —
    marque `decorre_de_mudanca_da_sentenca: true` e `generalizavel: false`
    (a automação teria acertado se tivesse recebido o texto definitivo);
  • correção que a sentença definitiva JÁ determinava (o texto novo não mudou
    aquele ponto, ou o antigo já dizia o mesmo) É aprendizado legítimo sobre
    como traduzir o texto em parâmetros — gere a regra normalmente, com a
    condição citando o trecho/sinal da sentença DEFINITIVA;
  • sempre avalie o PJC definitivo contra a SENTENÇA DEFINITIVA (é o título
    executivo real), nunca contra a versão antiga."""


# ── FATIA 2 — análise LLM do diff ────────────────────────────────────────────

def _parametros_da_verba(v: dict) -> str:
    """Como a verba foi lançada na prévia — o que a IA precisa ver para dizer se
    a condição de uma regra ('saldo calculado', 'base maior remuneração',
    'divisor 30') está presente no caso. Sem isto ela supunha (0001713-73:
    afirmou saldo INFORMADO com a prévia em CALCULADO)."""
    p = v.get("parametros") or {}
    partes = [f"valor={p.get('valor')}", f"periodo={p.get('periodo_inicio')}→{p.get('periodo_fim')}",
              f"ocorrencia={p.get('ocorrencia_pagamento')}"]
    f = p.get("formula_calculado") or {}
    if str(p.get("valor")) == "CALCULADO" and f:
        bc, dv, q = f.get("base_calculo") or {}, f.get("divisor") or {}, f.get("quantidade") or {}
        base = str(bc.get("tipo")) + (f"/{bc['historico_nome']}" if bc.get("historico_nome") else "")
        comp = [str(x.get("verba")) for x in bc.get("bases_compostas") or [] if isinstance(x, dict)]
        partes += [f"base={base}" + (f"+{'+'.join(comp)}" if comp else "")
                   + f" (proporcionaliza={bc.get('proporcionaliza')})",
                   f"divisor={dv.get('tipo')}" + (f"={dv['valor']}" if dv.get("valor") is not None else ""),
                   f"multiplicador={f.get('multiplicador')}",
                   f"quantidade={q.get('tipo')}" + (f"={q['valor']}" if q.get("valor") is not None else "")]
    else:
        partes.append(f"valor_informado={(p.get('valor_devido') or {}).get('valor_informado_brl')}")
    vp = p.get("valor_pago") or {}
    if vp.get("tipo") == "CALCULADO" or vp.get("valor_brl"):
        partes.append(f"valor_pago={vp.get('tipo')}" + (f"={vp['valor_brl']}" if vp.get("valor_brl") else ""))
    inc = p.get("incidencias") or {}
    partes.append("incidencias=" + ("+".join(k for k in ("fgts", "cs_inss", "irpf") if inc.get(k)) or "nenhuma"))
    if str(p.get("gerar_reflexa")) != "DEVIDO" or str(p.get("gerar_principal")) != "DEVIDO":
        partes.append(f"gerar_reflexa={p.get('gerar_reflexa')}, gerar_principal={p.get('gerar_principal')}")
    if (v.get("ocorrencias_override") or {}).get("valores_mensais"):
        partes.append("devido/pago por competência")
    refl = [str(r.get("nome") or r.get("expresso_reflex_alvo")) for r in v.get("reflexos") or [] if isinstance(r, dict)]
    if refl:
        partes.append("reflexos: " + "; ".join(refl[:12]))
    return ", ".join(partes)


def _contexto_da_previa(sessao_id: str, detalhado: bool = False) -> str:
    """Resumo do contexto do caso (prévia v2) p/ ancorar o gatilho das regras.
    `detalhado` (análises da IA): acrescenta os parâmetros de cada verba, os
    históricos, o FGTS e os honorários."""
    try:
        from modules.webapp_v2 import _load_previa
        previa = _load_previa(sessao_id)
    except Exception:
        previa = None
    if not isinstance(previa, dict):
        return "(contexto da prévia indisponível)"
    linhas = []
    pc = previa.get("parametros_calculo") or {}
    for k in ("data_admissao", "data_demissao", "data_ajuizamento", "motivo_rescisao"):
        if pc.get(k):
            linhas.append(f"- {k}: {pc[k]}")
    if detalhado:
        try:
            for k in ("modalidade_rescisao", "data_inicio_calculo", "data_termino_calculo",
                      "prescricao_quinquenal", "projeta_aviso_indenizado"):
                if pc.get(k) is not None:
                    linhas.append(f"- {k}: {pc[k]}")
            for h in previa.get("historico_salarial") or []:
                if isinstance(h, dict):
                    inc = h.get("incidencias") or {}
                    linhas.append(f"- histórico: {h.get('nome')} ({h.get('tipo_valor')}, parcela={h.get('parcela')}, "
                                  f"{h.get('competencia_inicial')}→{h.get('competencia_final')}, "
                                  f"fgts={inc.get('fgts')}, cs_inss={inc.get('cs_inss')}, "
                                  f"evolução={len(h.get('evolucao') or [])} degrau(s))")
            for v in (previa.get("verbas_principais") or [])[:40]:
                if isinstance(v, dict):
                    linhas.append(f"- verba: {v.get('nome_pjecalc') or v.get('nome_sentenca') or '?'} "
                                  f"(estrategia={v.get('estrategia_preenchimento')}, "
                                  f"nome_sentenca={v.get('nome_sentenca')!r}) — {_parametros_da_verba(v)}")
            fg = previa.get("fgts") or {}
            if fg:
                m = fg.get("multa") or {}
                linhas.append(f"- fgts: {fg.get('tipo_verba')}, multa={m.get('percentual') if m.get('ativa') else 'não'}, "
                              f"base_multa={fg.get('incidencia')}, excluir_aviso={m.get('excluir_aviso_da_multa')}, "
                              f"multa_467={fg.get('multa_artigo_467')}, deduzir={fg.get('deduzir_do_fgts')}, "
                              f"saldos={len(fg.get('saldos_a_deduzir') or [])}")
            for h in previa.get("honorarios") or []:
                if isinstance(h, dict):
                    linhas.append(f"- honorário: {h.get('tipo_honorario')} devedor={h.get('tipo_devedor')} "
                                  f"{h.get('tipo_valor')} {h.get('aliquota_pct')}% base={h.get('base_para_apuracao')}")
            cj = previa.get("correcao_juros_multa") or {}
            if cj:
                linhas.append(f"- correção/juros: {cj.get('indice_trabalhista')}"
                              + (f"+{cj.get('indice_combinado')}@{cj.get('data_inicio_combinacao')}"
                                 if cj.get("combinar_outro_indice") else "")
                              + f", juros={cj.get('juros')}, combinações="
                              + "; ".join(f"{c.get('tabela')}@{c.get('data_inicio')}"
                                          for c in cj.get("juros_combinacoes") or [] if isinstance(c, dict)))
        except Exception as e:  # noqa: BLE001
            logger.warning("_contexto_da_previa(%s): detalhe falhou: %s", sessao_id, e)
    for v in ([] if detalhado else (previa.get("verbas_principais") or [])[:15]):
        if isinstance(v, dict):
            nome = v.get("nome_pjecalc") or v.get("nome_sentenca") or "?"
            refl = [r.get("nome") for r in (v.get("reflexos") or []) if isinstance(r, dict)]
            linhas.append(
                f"- verba: {nome} (estrategia={v.get('estrategia_preenchimento')}, "
                f"reflexos={len(refl)}, nome_sentenca={v.get('nome_sentenca')!r})"
            )
    cp = previa.get("cartoes_de_ponto") or ([previa.get("cartao_de_ponto")] if previa.get("cartao_de_ponto") else [])
    if cp:
        linhas.append(f"- cartao_de_ponto: {len(cp)} período(s) de jornada apurada")
    return "\n".join(linhas) or "(prévia vazia)"


_MAX_SENT_DEF = 60000  # ~15k tokens — sentenças trabalhistas cabem folgado


def _sentenca_definitiva_txt(sessao_id: str, rel: dict) -> str:
    """#80-CF — bloco da SENTENÇA DEFINITIVA p/ o prompt, quando o calculista
    marcou que alterou o texto durante a revisão manual. Vazio quando não
    houve alteração (o contexto da prévia original basta)."""
    meta = (rel or {}).get("sentenca_definitiva") or {}
    if not meta.get("alterada"):
        return ""
    txt = ""
    try:
        p = Path(meta.get("arquivo") or (_APRENDIZADO_DIR / f"{sessao_id}.sentenca_definitiva.txt"))
        if p.exists():
            txt = p.read_text(encoding="utf-8", errors="replace").strip()
    except Exception as e:
        logger.warning("pjc_aprendizado: sentença definitiva ilegível (%s): %s", sessao_id, e)
    if not txt:
        return ("\n\n## ⚠️ SENTENÇA ALTERADA (texto indisponível)\n"
                "O calculista informou que o texto da sentença mudou, mas o texto "
                "definitivo não pôde ser lido. Trate as correções com cautela: "
                "podem decorrer da mudança do título, não de erro da automação "
                "(prefira generalizavel=false quando houver dúvida).")
    return ("\n\n## SENTENÇA DEFINITIVA (texto alterado pelo calculista durante a revisão)\n"
            "Este é o título executivo REAL — avalie o PJC definitivo contra ele.\n"
            "O cálculo automático foi gerado a partir da versão ANTERIOR do texto.\n\n"
            + txt[:_MAX_SENT_DEF])


def _sentenca_original_txt(sessao_id: str) -> str:
    """Bloco da sentença submetida ao cálculo (guardada junto da prévia). É dela
    que a IA tira as PARTICULARIDADES do caso — norma coletiva, tipo de
    empregado, jornada reconhecida, critério fixado pelo juiz — para delimitar
    em que condições cada regra vale. Vazio em prévia vinda de JSON colado."""
    try:
        from modules.webapp_v2 import texto_sentenca_da_sessao
        txt = (texto_sentenca_da_sessao(sessao_id) or "").strip()
    except Exception as e:  # noqa: BLE001
        logger.warning("pjc_aprendizado: sentença original ilegível (%s): %s", sessao_id, e)
        return ""
    if not txt:
        return ""
    return ("\n\n## SENTENÇA SUBMETIDA AO CÁLCULO (texto original)\n"
            "O cálculo automático foi gerado a partir deste texto. Identifique nele as "
            "particularidades do caso.\n\n" + txt[:_MAX_SENT_DEF])


def _registros_do_conector(sessao_id: str) -> str:
    """Registros do assistente (todas as etapas) + pendências da execução —
    separam falha da automação de erro de leitura da sentença. Best-effort."""
    try:
        from learning.conector_aprendizado import bloco_para_analise
        return bloco_para_analise(sessao_id, com_sinais=True)
    except Exception:  # noqa: BLE001
        return ""


def _diff_em_linhas(rel: dict) -> str:
    try:
        from learning.pjc_diff import resumo_legivel
        return "\n".join(resumo_legivel(rel))
    except Exception as e:
        logger.warning("pjc_aprendizado: resumo_legivel falhou (%s) — enviando JSON bruto", e)
        return json.dumps(rel, ensure_ascii=False)[:4000]


_REEMISSAO = (
    "\n\n⚠️ A resposta anterior NÃO era um objeto JSON válido com a chave "
    "\"regras\" (veio truncada ou com texto fora do JSON). Reemita SOMENTE o "
    "objeto JSON, compacto (sem espaços supérfluos), sem markdown e sem "
    "comentários — uma regra por correção raiz."
)


def _resposta_valida(result) -> bool:
    return isinstance(result, dict) and isinstance(result.get("regras"), list)


def _chamar_llm(orchestrator, task_type, prompt: str,
                system: str | None = None) -> tuple[Any, str | None, str | None]:
    """Chama o LLM com teto de saída ampliado e UMA reemissão estrita se a
    resposta não for JSON com "regras". Retorna (result, erro, resposta_bruta):
    `erro`/`resposta_bruta` preenchidos APENAS quando a resposta final é
    inválida — vão para o relatório, para o diagnóstico nunca ser inferencial."""
    kw = dict(system_override=system or _SYSTEM_PROMPT, inject_knowledge=False,
              inject_learned_rules=False, timeout=180, max_tokens=MAX_TOKENS_ANALISE)
    result = orchestrator.complete(task_type, prompt, **kw)
    if _resposta_valida(result):
        return result, None, None
    logger.warning("pjc_aprendizado: resposta do LLM não é JSON com 'regras' "
                   "(tipo=%s, %d chars) — reemissão estrita",
                   type(result).__name__, len(str(result)))
    result2 = orchestrator.complete(task_type, prompt + _REEMISSAO, **kw)
    if _resposta_valida(result2):
        return result2, None, None
    bruta = str(result2 if result2 not in (None, "", {}) else result)
    erro = (f"resposta do LLM não é JSON com a chave 'regras' mesmo após reemissão "
            f"(tipo={type(result2).__name__}, {len(bruta)} chars"
            + ("; provável truncamento — JSON sem fechamento" if bruta.strip()
               and not bruta.strip().endswith("}") else "") + ")")
    return result2, erro, bruta[:_MAX_RESPOSTA_BRUTA]


@_anonimo.na_sessao
def analisar_diff(sessao_id: str, db, orchestrator=None,
                  reexecucao: bool = False) -> dict:
    """FATIA 2 — analisa o diff persistido e gera/atualiza RegrasAprendidas.

    Retorna {"regras_novas": n, "regras_reconfirmadas": n, "acertos": n,
    "resumo": str} (+ "erro"/"resposta_bruta" quando a resposta do LLM não
    pôde ser aproveitada — #80-DP). Best-effort: nunca levanta.

    `reexecucao=True` (reanálise do MESMO diff): o ciclo de confiança NÃO roda
    de novo — já bonificou as regras ativas na 1ª execução e não é idempotente
    (+0.05 a cada passagem)."""
    out = {"regras_novas": 0, "regras_reconfirmadas": 0, "acertos": 0,
           "conflitos_abertos": 0, "resumo": ""}
    try:
        from learning.pjc_diff import carregar_relatorio
        rel = carregar_relatorio(sessao_id, _APRENDIZADO_DIR)
        if rel is None:
            logger.warning("pjc_aprendizado: relatório de diff ausente p/ %s", sessao_id)
            return out

        # FATIA 3 — ciclo de confiança roda SEMPRE (inclusive diff vazio:
        # PJC idêntico = a automação acertou tudo → acertos p/ regras ativas)
        ja_analisado = bool((rel.get("aprendizado") or {}).get("analisado_em"))
        if reexecucao and ja_analisado:
            out["acertos"] = int((rel.get("aprendizado") or {}).get("acertos") or 0)
            logger.info("pjc_aprendizado(%s): reexecução — ciclo de confiança "
                        "já rodou (%d acerto(s)); pulando", sessao_id, out["acertos"])
        else:
            sc = rel.get("sem_correcao")

            # o acerto só vale nas condições de cada regra — cálculo usado sem
            # correção (conector) e PJC definitivo enviado pelo site ou conector
            def filtro(cands):
                mapa, det = regras_aplicaveis_ao_caso(sessao_id, rel, cands, orchestrator)
                out["candidatas"] = len(cands)
                out["condicoes"] = det
                if not det:
                    out["aviso"] = ("as condições das regras não puderam ser conferidas pela "
                                    "IA; valeu o critério da verba presente no cálculo")
                return mapa
            out["acertos"] = ciclo_confianca_pjc(db, sessao_id, rel, filtro=filtro)
            try:   # cálculo aceito que fez diferente de regra aplicável → alerta ao usuário
                from learning.pjc_conflito import abrir_aceito_diferente
                out["aceito_diferente"] = abrir_aceito_diferente(
                    db, sessao_id, out.get("condicoes") or [], _contexto_da_previa(sessao_id))
            except Exception as e:  # noqa: BLE001
                logger.warning("pjc_aprendizado(%s): alerta de cálculo aceito: %s", sessao_id, e)
            try:   # ponto NÃO corrigido neste definitivo = evidência a favor da regra vigente
                from learning.pjc_conflito import evidencias_sem_correcao
                part = rel.get("particularidades") or (sc or {}).get("particularidades")
                evidencias_sem_correcao(sessao_id, _entidades_do_caso(sessao_id),
                                        _campos_corrigidos(rel),
                                        (f"Particularidades (usuário): {part}\n" if part else "")
                                        + _contexto_da_previa(sessao_id))
            except Exception:  # noqa: BLE001
                pass

        if rel.get("resumo", {}).get("identicos"):
            out["resumo"] = "PJC definitivo idêntico ao gerado — nada a aprender; regras ativas reconfirmadas."
            _persistir_aprendizado_no_relatorio(sessao_id, out)
            return out

        # LLM
        if orchestrator is None:
            from core.llm_orchestrator import LLMOrchestrator
            from infrastructure.config import get_settings
            orchestrator = LLMOrchestrator(settings=get_settings())
        from core.llm_orchestrator import TaskType

        contexto = _contexto_da_previa(sessao_id, detalhado=True)
        # #80-CF: sentença DEFINITIVA (quando o calculista alterou o texto
        # durante a revisão) — sem ela o LLM compararia o PJC corrigido com o
        # título ANTIGO e aprenderia correções que decorrem da mudança do
        # texto, não de erro da automação.
        _sent_def = _sentenca_definitiva_txt(sessao_id, rel)
        prompt = (
            "## Contexto do caso (prévia confirmada)\n"
            + contexto
            + _sentenca_original_txt(sessao_id)
            + _sent_def
            + "\n\n## Correções manuais detectadas (PJC gerado → PJC definitivo)\n"
            + _diff_em_linhas(rel)
            + _registros_do_conector(sessao_id)
            + "\n\n## Tarefa\nGere as regras conforme o formato. "
              "Responda APENAS com JSON válido."
        )
        try:
            result, erro, bruta = _chamar_llm(orchestrator, TaskType.LEARNING_ANALYSIS, prompt)
        except Exception as e_llm:
            # #80-DP: a falha da chamada TEM de ficar no relatório — antes o
            # except externo engolia e o relatório ficava sem `aprendizado`.
            out["erro"] = f"chamada LLM falhou: {type(e_llm).__name__}: {e_llm}"
            logger.warning("pjc_aprendizado.analisar_diff(%s): %s", sessao_id, out["erro"],
                           exc_info=True)
            _persistir_aprendizado_no_relatorio(sessao_id, out)
            return out
        if erro:
            out["erro"] = erro
            out["resposta_bruta"] = bruta
            logger.warning("pjc_aprendizado.analisar_diff(%s): %s | início da resposta: %.200s",
                           sessao_id, erro, bruta)
        regras = result.get("regras", []) if isinstance(result, dict) else []
        out["resumo"] = (str(result.get("resumo") or "") if isinstance(result, dict) else "")

        _novas_objs: list = []
        novas, reconf, conflitos = _persistir_regras(db, sessao_id, regras,
                                                     contexto=_contexto_da_previa(sessao_id),
                                                     novas_objs=_novas_objs)
        conflitos += _auditar_novas(db, _novas_objs, orchestrator)
        out["regras_novas"], out["regras_reconfirmadas"] = novas, reconf
        out["conflitos_abertos"] = conflitos
        if conflitos:
            out["resumo"] = (out["resumo"] + " " if out["resumo"] else "") + (
                f"⚠️ {conflitos} conflito(s) com aprendizado consolidado — "
                "explicação solicitada na página inicial."
            )
        _persistir_aprendizado_no_relatorio(sessao_id, out)
        logger.info(
            "Plano 3 FATIA 2 (%s): %d regra(s) nova(s), %d reconfirmada(s), "
            "%d acerto(s), %d conflito(s)",
            sessao_id, novas, reconf, out["acertos"], conflitos,
        )
    except Exception as e:
        out["erro"] = f"{type(e).__name__}: {e}"
        logger.warning("pjc_aprendizado.analisar_diff(%s): %s", sessao_id, e, exc_info=True)
        _persistir_aprendizado_no_relatorio(sessao_id, out)
    return out


def _auditar_novas(db, novas_objs: list, orchestrator=None) -> int:
    """Regra recém-criada é confrontada com as regras do SISTEMA (prompt).
    Contradição → pendência para o usuário decidir. Best-effort."""
    ids = [r.id for r in novas_objs if getattr(r, "id", None)]
    if not ids:
        return 0
    try:   # regra nova já nasce classificada (nível, família, periodicidade)
        from learning.classificacao import classificar_pendentes
        classificar_pendentes(db, orchestrator=orchestrator, ids=ids)
    except Exception as e:
        logger.warning("classificação das regras novas: %s", e)
    try:
        from learning.pjc_conflito import auditar_contra_sistema
        return auditar_contra_sistema(db, orchestrator=orchestrator, ids=ids)
    except Exception as e:
        logger.warning("auditoria de contradição das regras novas: %s", e)
        return 0


def _chave_regra(verba: str, campo: str, para: str) -> str:
    return f"{_norm(verba)}::{_norm(campo)}::{_norm(para)}"


def _persistir_regras(db, sessao_id: str, regras: list,
                      contexto: str = "", origem: str = "pjc_definitivo",
                      novas_objs: Optional[list] = None) -> tuple[int, int, int]:
    """Cria/reconfirma RegrasAprendidas (tipo_regra='pjc_definitivo').

    Dedup por (verba, campo, para) via exemplos_json[0].chave — reincidência da
    MESMA correção em outro cálculo reconfirma a regra (+0.1).

    FATIA 4 — CONFLITO (excepcional): se a candidata atinge a MESMA
    (verba, campo) de uma regra CONSOLIDADA (ativa, confiança ≥ 0.6) com valor
    DIVERGENTE, NÃO cria regra concorrente — abre uma pendência de explicação
    (diálogo com o usuário) e a consolidada permanece intocada até o usuário
    explicar a particularidade. Retorna (novas, reconfirmadas, conflitos)."""
    from infrastructure.database import RegrasAprendidas
    # sessão sob sigilo: a regra fica inteira, sem nome nem dado pessoal
    regras, contexto = _anonimo.limpa_obj(sessao_id, regras), _anonimo.limpa(sessao_id, contexto)
    novas = reconf = conflitos = 0
    existentes = (
        db.query(RegrasAprendidas)
        .filter(RegrasAprendidas.tipo_regra == "pjc_definitivo")
        .all()
    )
    por_chave: dict[str, Any] = {}
    por_campo: dict[str, list] = {}
    for r in existentes:
        try:
            ex = json.loads(r.exemplos_json or "[]")
            if ex and ex[0].get("chave"):
                por_chave[ex[0]["chave"]] = r
                v, c, _p = ex[0]["chave"].split("::", 2)
                por_campo.setdefault(f"{v}::{c}", []).append(r)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue

    for reg in regras:
        if not isinstance(reg, dict) or not reg.get("acao"):
            continue
        # #80-CF: correção que decorre APENAS da mudança do texto da sentença
        # NÃO é erro da automação (ela teria acertado com o texto definitivo)
        # — nunca vira regra generalizável nem abre conflito com consolidada.
        if reg.get("decorre_de_mudanca_da_sentenca"):
            reg["generalizavel"] = False
            logger.info(
                "pjc_aprendizado(%s): regra sobre %r/%r decorre da MUDANÇA da "
                "sentença — registrada como caso-específico (não generalizável)",
                sessao_id, reg.get("verba"), reg.get("campo"),
            )
        verba = str(reg.get("verba") or "GLOBAL")
        campo = str(reg.get("campo") or "")
        para = str(reg.get("para") or "")
        chave = _chave_regra(verba, campo, para)
        # cada correção nova é evidência para as contradições pendentes do
        # mesmo ponto (de que lado ficou este cálculo, e em que contexto)
        try:
            from learning.pjc_conflito import anexar_evidencia
            anexadas = anexar_evidencia(sessao_id, verba, campo, para, contexto=contexto,
                                        condicao=str(reg.get("condicao") or ""), origem=origem)
        except Exception:  # noqa: BLE001
            anexadas = 0
        # FATIA 4 — conflito com regra consolidada (mesma verba::campo, outro para)
        if chave not in por_chave:
            try:
                from learning.pjc_conflito import abrir_conflito, detectar_conflito
                chave_campo = f"{_norm(verba)}::{_norm(campo)}"
                conflitante = next(
                    (r for r in por_campo.get(chave_campo, [])
                     if detectar_conflito(r, {"verba": verba, "campo": campo,
                                              "para": para})),
                    None,
                )
                if conflitante is not None and anexadas:
                    continue  # já há pendência deste ponto: o caso entrou como evidência
                if conflitante is not None:
                    abrir_conflito(sessao_id, conflitante,
                                   {**reg, "verba": verba, "campo": campo,
                                    "para": para},
                                   contexto=contexto)
                    conflitos += 1
                    continue  # não cria regra concorrente — aguarda explicação
            except Exception as e:
                logger.warning("detecção de conflito (%s/%s): %s", verba, campo, e)
        exemplo = {
            "chave": chave, "sessao_id": sessao_id, "verba": verba,
            "campo": campo, "de": reg.get("de"), "para": reg.get("para"),
            "justificativa": reg.get("justificativa"),
            "origem": origem,
        }
        try:
            ja = por_chave.get(chave)
            if ja is not None:
                exs = json.loads(ja.exemplos_json or "[]")
                if not any(e.get("sessao_id") == sessao_id for e in exs):
                    exs.append(exemplo)
                    ja.exemplos_json = json.dumps(exs, ensure_ascii=False)
                    ja.confianca = min(_CONF_TETO, (ja.confianca or 0.5) + _CONF_REINCIDENCIA)
                    ja.ativa = True
                    ja.atualizado_em = datetime.utcnow()
                    reconf += 1
            else:
                nova = RegrasAprendidas(
                    tipo_regra="pjc_definitivo",
                    condicao=str(reg.get("condicao") or f"Verba {verba} presente no cálculo"),
                    acao=str(reg.get("acao")),
                    exemplos_json=json.dumps([exemplo], ensure_ascii=False),
                    confianca=_CONF_GENERALIZAVEL if reg.get("generalizavel") else _CONF_CASO,
                    ativa=True,
                )
                db.add(nova)
                por_chave[chave] = nova
                if novas_objs is not None:
                    novas_objs.append(nova)
                novas += 1
        except Exception as e:
            logger.warning("persistir regra pjc_definitivo: %s", e)
    try:
        db.commit()
    except Exception as e:
        logger.warning("pjc_aprendizado: commit regras falhou (%s)", e)
        try:
            db.rollback()
        except Exception:
            pass
        return 0, 0, conflitos
    return novas, reconf, conflitos


def _persistir_aprendizado_no_relatorio(sessao_id: str, aprendizado: dict) -> None:
    """Anexa o resultado do aprendizado ao relatório de diff (visível no GET)."""
    try:
        p = _APRENDIZADO_DIR / f"{sessao_id}_diff.json"
        rel = json.loads(p.read_text(encoding="utf-8"))
        rel["aprendizado"] = {**aprendizado, "analisado_em": datetime.utcnow().isoformat() + "Z"}
        p.write_text(json.dumps(rel, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning("persistir aprendizado no relatório: %s", e)


def analisar_diff_em_background(sessao_id: str, reexecucao: bool = False) -> None:
    """Entry-point p/ BackgroundTasks do FastAPI — sessão de DB própria."""
    try:
        from infrastructure.database import SessionLocal
        db = SessionLocal()
        try:
            analisar_diff(sessao_id, db, reexecucao=reexecucao)
        finally:
            db.close()
    except Exception as e:
        logger.warning("analisar_diff_em_background(%s): %s", sessao_id, e, exc_info=True)


# ── FATIA 3 — ciclo de confiança ─────────────────────────────────────────────

_SYSTEM_CONDICOES = (
    "Você audita regras aprendidas de liquidação trabalhista (PJE-Calc). O usuário aceitou o "
    "cálculo SEM corrigir os pontos de que tratam as regras candidatas (o cálculo inteiro foi "
    "usado sem correção, ou o PJC definitivo não mexeu nesses pontos). O aceite só é evidência "
    "a favor de uma regra quando DUAS coisas são verdadeiras, e você responde cada uma em "
    "separado:\n"
    "1. `condicao_presente` — a CONDIÇÃO da regra está presente NESTE caso. Regra geral (sem "
    "condição específica) tem a condição presente. Condição que depende de uma particularidade "
    "que o caso não tem, ou que não dá para saber pelo contexto, é false.\n"
    "2. `calculo_seguiu` — o cálculo aceito FEZ o que a regra prescreve naquele ponto. Compare a "
    "AÇÃO da regra com a forma como a verba ou a seção foi LANÇADA na prévia (valor calculado "
    "ou informado, base, divisor, multiplicador, quantidade, período, incidências, FGTS, "
    "honorários). Se o cálculo adotou outro modelo, ainda que correto, é false: o aceite não "
    "confirma uma regra que não foi seguida. Se não der para verificar pelo contexto, é false.\n"
    "3. `verificado` — true quando você LEU na prévia o parâmetro que mostra o que o cálculo "
    "fez naquele ponto (seguiu ou fez diferente); false quando a prévia não traz o dado e você "
    "não pôde verificar.\n"
    "Identifique VOCÊ as particularidades do caso pela sentença fornecida (norma coletiva, tipo "
    "de empregado, jornada reconhecida, critério fixado pelo juiz); o que o usuário informar "
    "complementa a sua leitura. Havendo sentença definitiva (texto alterado), é ela o título "
    "que vale. Os registros da conversa são HISTÓRICO do que se discutiu e alterou; uma "
    "alteração registrada pode ter sido ajustada depois por regra do sistema. O estado FINAL "
    "de cada verba é o do contexto da prévia: havendo divergência entre um registro e a "
    "prévia, vale a prévia. "
    "Como cada verba foi lançada está no contexto da prévia: leia ali, nunca suponha "
    "— no motivo, cite o parâmetro que você leu. Responda só JSON: "
    '{"regras": [{"id": <id>, "condicao_presente": true|false, "calculo_seguiu": true|false, '
    '"verificado": true|false, '
    '"motivo": "<frase curta>"}]}'
)


def regras_aplicaveis_ao_caso(sessao_id: str, rel: dict, candidatas: list,
                              orchestrator=None) -> tuple[dict, list]:
    """Ponto aceito sem correção (cálculo usado como veio, ou PJC definitivo
    que não mexeu nele): separa as regras cuja condição está presente neste caso. Retorna ({id: bool}, detalhe). Falha da IA → ({}, []) — vale o
    critério determinístico (verba no caso), e quem chama registra o aviso."""
    try:
        if orchestrator is None:
            from core.llm_orchestrator import LLMOrchestrator
            from infrastructure.config import get_settings
            orchestrator = LLMOrchestrator(settings=get_settings())
        from core.llm_orchestrator import TaskType
        part = rel.get("particularidades") or (rel.get("sem_correcao") or {}).get("particularidades")
        sent = _sentenca_definitiva_txt(sessao_id, rel)
        prompt = (
            "## Contexto do caso (prévia confirmada — é assim que cada verba foi lançada)\n"
            + _contexto_da_previa(sessao_id, detalhado=True)
            + ("\n\n## Particularidades do caso, nas palavras do usuário\n" + part if part else "")
            + _sentenca_original_txt(sessao_id)
            + sent
            + "\n\n## Registros da conversa\n" + (_registros_do_conector(sessao_id) or "(nenhum)")
            + ("" if (rel.get("resumo") or {}).get("identicos", True) else
               "\n\n## O que o calculista corrigiu neste cálculo (outros pontos)\n"
               + _diff_em_linhas(rel)[:6000])
            + "\n\n## Regras candidatas\n"
            + "\n".join(f"- id {r.id} | CONDIÇÃO: {r.condicao} | AÇÃO: {r.acao}" for r in candidatas))
        result, erro, _ = _chamar_llm(orchestrator, TaskType.LEARNING_ANALYSIS, prompt,
                                      system=_SYSTEM_CONDICOES)
        if erro:
            logger.warning("regras_aplicaveis_ao_caso(%s): %s", sessao_id, erro)
            return {}, []
        ids = {r.id for r in candidatas}
        detalhe = []
        for x in result["regras"]:
            if not (isinstance(x, dict) and str(x.get("id")).isdigit() and int(x["id"]) in ids):
                continue
            # acerto = condição presente E cálculo seguiu a regra (0001713-73: a
            # regra 56 tinha a condição presente, mas o cálculo aceito usou outro
            # modelo — o aceite não a confirma)
            cond = bool(x.get("condicao_presente", x.get("aplicavel")))
            seguiu = bool(x.get("calculo_seguiu", x.get("aplicavel")))
            detalhe.append({"id": int(x["id"]), "condicao_presente": cond, "calculo_seguiu": seguiu,
                            "aplicavel": cond and seguiu, "verificado": bool(x.get("verificado")),
                            "motivo": str(x.get("motivo") or "")[:300]})
        return {d["id"]: d["aplicavel"] for d in detalhe}, detalhe
    except Exception as e:  # noqa: BLE001
        logger.warning("regras_aplicaveis_ao_caso(%s): %s", sessao_id, e)
        return {}, []


def _correcoes_do_diff(rel: dict) -> set[str]:
    """Chaves (verba::campo::para) de TODAS as correções presentes num diff."""
    chaves: set[str] = set()
    for grupo in ("verbas", "reflexos", "historicos"):
        for alt in (rel.get(grupo, {}) or {}).get("alteradas", []):
            for c in alt.get("campos", []):
                chaves.add(_chave_regra(alt.get("nome", ""), c.get("campo", ""),
                                        str(c.get("para") or "")))
    for c in rel.get("parametros_calculo", []) or []:
        chaves.add(_chave_regra("GLOBAL", c.get("campo", ""), str(c.get("para") or "")))
    for sec, campos in (rel.get("secoes", {}) or {}).items():
        for c in campos:
            chaves.add(_chave_regra(sec, c.get("campo", ""), str(c.get("para") or "")))
    return chaves


def _campos_corrigidos(rel: dict) -> set[str]:
    """Chaves (verba::campo) corrigidas — sem o 'para' (p/ detectar reversões)."""
    out: set[str] = set()
    for ch in _correcoes_do_diff(rel):
        v, c, _ = ch.split("::", 2)
        out.add(f"{v}::{c}")
    return out


def _entidades_do_caso(sessao_id: str) -> Optional[str]:
    """Nomes de verbas, reflexos e históricos da prévia do caso (texto único)
    — é contra eles que se decide se uma regra era APLICÁVEL a este cálculo."""
    try:
        from modules.webapp_v2 import _load_previa
        previa = _load_previa(sessao_id)
    except Exception:
        return None
    if not isinstance(previa, dict):
        return None
    nomes: list[str] = []
    for v in previa.get("verbas_principais") or []:
        if not isinstance(v, dict):
            continue
        nomes += [str(v.get("nome_pjecalc") or ""), str(v.get("nome_sentenca") or "")]
        for r in v.get("reflexos") or []:
            if isinstance(r, dict):
                nomes += [str(r.get("nome") or ""), str(r.get("expresso_reflex_alvo") or "")]
    for h in previa.get("historico_salarial") or []:
        if isinstance(h, dict):
            nomes.append(str(h.get("nome") or ""))
    return " ".join(n for n in nomes if n) or None


def ciclo_confianca_pjc(db, sessao_id: str, rel: dict,
                        entidades: Optional[str] = None, filtro=None) -> int:
    """FATIA 3 — a cada novo PJC definitivo, para cada regra pjc_definitivo
    ATIVA: se a correção que a originou NÃO se repetiu neste diff (a automação
    acertou), a regra ganha acerto (+0.05). A reincidência da MESMA correção é
    tratada pelo dedup do _persistir_regras (+0.1). Confiança < 0.2 arquiva.

    Auditoria 06/12/2026 — o acerto só é EVIDÊNCIA quando a regra podia ter
    agido neste cálculo: (a) já foi injetada alguma vez (`aplicacoes > 0`) e
    (b) a verba dela está no caso (`entidades`; default = nomes da prévia).
    Sem isso todo PJC definitivo bonificava TODAS as regras e a confiança
    saturava no teto por idade (245 de 302 regras em 0,95), não por acerto.
    Sem a prévia do caso, nenhuma regra é bonificada.

    `filtro(candidatas) -> {id: bool}` (opcional): decide, pelas CONDIÇÕES de
    cada regra, se ela se aplica às particularidades deste caso; regra fora das
    condições não é bonificada (nada se conclui). Id ausente = aplicável.

    Retorna o nº de regras com acerto registrado. Best-effort."""
    try:
        from infrastructure.database import RegrasAprendidas
    except Exception:
        return 0
    acertos = 0
    candidatas: list = []
    corrigidos = _campos_corrigidos(rel)
    if entidades is None:
        entidades = _entidades_do_caso(sessao_id)
    tokens_caso = set(_tokens(entidades)) if entidades else None
    try:
        regras = (
            db.query(RegrasAprendidas)
            .filter(RegrasAprendidas.tipo_regra == "pjc_definitivo",
                    RegrasAprendidas.ativa == True)  # noqa: E712
            .all()
        )
        for r in regras:
            try:
                exs = json.loads(r.exemplos_json or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            if not exs:
                continue
            if any(e.get("sessao_id") == sessao_id for e in exs):
                continue  # regra nasceu/reconfirmou NESTE diff — não é acerto
            # Piso PRIMEIRO: regra que decaiu abaixo do piso é arquivada e não
            # recebe bonificação (arquivar > bonificar).
            if (r.confianca or 0) < _CONF_PISO_ARQUIVO:
                r.ativa = False
                r.atualizado_em = datetime.utcnow()
                continue
            verba, campo = exs[0].get("verba", ""), exs[0].get("campo", "")
            if tokens_caso is None or not (r.aplicacoes or 0):
                continue  # sem evidência de que a regra agiu neste cálculo
            from learning.classificacao import familias_do_texto, relevancia as _relev
            if not _relev(r, verba, tokens_caso, familias_do_texto(entidades), relevancia_regra):
                continue  # verba (ou família) da regra ausente do caso — nada a concluir
            if f"{_norm(verba)}::{_norm(campo)}" not in corrigidos:
                candidatas.append(r)
        aplicavel = (filtro(candidatas) or {}) if (filtro and candidatas) else {}
        for r in candidatas:
            if aplicavel.get(r.id, True) is False:
                continue  # fora das condições da regra neste caso
            r.acertos = (r.acertos or 0) + 1
            r.confianca = min(_CONF_TETO, (r.confianca or 0.5) + _CONF_ACERTO)
            r.atualizado_em = datetime.utcnow()
            acertos += 1
        db.commit()
    except Exception as e:
        logger.warning("ciclo_confianca_pjc(%s): %s", sessao_id, e)
        try:
            db.rollback()
        except Exception:
            pass
        return 0
    return acertos


# ── FATIA 3 — bloco de injeção p/ a extração (todas as etapas) ───────────────

def _prevalece_sobre_sistema(r) -> bool:
    """Regra que o calculista mandou prevalecer ao decidir uma contradição
    com regra do sistema (learning/pjc_conflito.decidir_conflito)."""
    try:
        exs = json.loads(r.exemplos_json or "[]")
        return bool(exs and exs[0].get("prevalece_sobre_sistema"))
    except (json.JSONDecodeError, TypeError, AttributeError):
        return False


def montar_bloco_pjc_definitivo(db, limiar_conf: float = LIMIAR_INJECAO,
                                top_n: int = 25,
                                contexto: Optional[str] = None,
                                registrar_aplicacao: bool = True) -> Optional[str]:
    """Bloco markdown com as regras aprendidas de PJC definitivo, injetado na
    extração (Etapa 2) no MESMO canal do Plano 2. Retorna None se não há regra
    qualificada (no-op). Best-effort.

    `contexto` (resumo validado da Etapa 1 + correções do usuário): quando
    fornecido, entram SÓ as regras cuja verba está no caso (ou regras gerais),
    ordenadas por relevância → evidência (nº de cálculos) → confiança →
    recência. Sem contexto, mantém a ordenação por confiança."""
    try:
        from infrastructure.database import RegrasAprendidas
        rows = (
            db.query(RegrasAprendidas)
            .filter(RegrasAprendidas.tipo_regra == "pjc_definitivo",
                    RegrasAprendidas.ativa == True,  # noqa: E712
                    RegrasAprendidas.confianca >= limiar_conf)
            .order_by(RegrasAprendidas.confianca.desc())
            .all()
        )
    except Exception as e:
        logger.warning("montar_bloco_pjc_definitivo: %s", e)
        return None
    if not rows:
        return None
    if contexto:
        from learning.classificacao import afinidade, familias_do_texto, relevancia as _relev
        tokens_caso = set(_tokens(contexto))
        familias_caso = familias_do_texto(contexto)
        pontuadas = []
        for r in rows:
            verba, n_ev = _verba_da_regra(r)
            # 3 = verba no caso; 2 = família de verba do caso; 1 = geral
            rel = _relev(r, verba, tokens_caso, familias_caso, relevancia_regra)
            if rel:
                pontuadas.append((rel, afinidade(r.condicao, tokens_caso, _tokens), n_ev,
                                  r.confianca or 0, r.id or 0, r))
        from learning.classificacao import selecionar
        rows = selecionar(pontuadas, familias_caso, top_n)
        if not rows:
            return None
    rows = rows[:top_n]
    linhas = []
    ids = []
    for r in rows:
        linhas.append(f"- QUANDO {r.condicao.strip().rstrip('.')}: {r.acao.strip()} "
                      f"(confiança {r.confianca:.2f})"
                      + (" — DECISÃO EXPRESSA do calculista: prevalece sobre a "
                         "regra geral do sistema" if _prevalece_sobre_sistema(r) else ""))
        ids.append(r.id)
    # registrar aplicação (métrica do ciclo de vida) — só na chamada que gera
    # o JSON do cálculo; resumo e correções leem as regras sem contar.
    if registrar_aplicacao:
        try:
            from infrastructure.database import RegrasAprendidas as _R
            db.query(_R).filter(_R.id.in_(ids)).update(
                {_R.aplicacoes: _R.aplicacoes + 1}, synchronize_session=False)
            db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
    return (
        "# CORREÇÕES APRENDIDAS DE PJCs DEFINITIVOS (revisão do calculista)\n\n"
        "As regras abaixo vêm de correções que o calculista fez manualmente em "
        "cálculos anteriores (comparação PJC gerado × PJC definitivo do processo). "
        "Aplique-as como orientação — MAS:\n"
        "- A **sentença deste caso** SEMPRE prevalece.\n"
        "- Os **invariantes do prompt** SEMPRE prevalecem em conflito.\n"
        "- Nenhuma regra daqui autoriza lançar verba que o DISPOSITIVO não "
        "condenou.\n\n"
        + "\n".join(linhas)
    )
