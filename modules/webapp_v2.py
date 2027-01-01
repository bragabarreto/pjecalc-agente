"""Endpoints webapp para Schema v2.0 da prévia.

Estes endpoints complementam os existentes em webapp.py sem quebrá-los.
Para ativar, adicionar no `webapp.py`:

    from modules.webapp_v2 import router_v2
    app.include_router(router_v2)

Endpoints adicionados:
- POST  /processar/v2              recebe JSON v2 do Projeto Claude externo
- GET   /previa/v2/{sessao_id}     renderiza template previa_v2.html
- PATCH /api/previa/v2/{sessao_id}/salvar   auto-save de campos editados
- GET   /api/previa/v2/{sessao_id}/validar  roda validação Pydantic e retorna erros
- POST  /api/previa/v2/{sessao_id}/confirmar  marca prévia como confirmada e libera automação
"""
from __future__ import annotations

import json
import logging
import sys
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

# Importar models v2 via importlib (arquivo começa com número)
_SCHEMA_PATH = Path(__file__).parent.parent / "docs" / "schema-v2"
if str(_SCHEMA_PATH) not in sys.path:
    sys.path.insert(0, str(_SCHEMA_PATH))

import importlib.util as _il_util

_spec = _il_util.spec_from_file_location(
    "pydantic_models_v2", _SCHEMA_PATH / "99-pydantic-models.py"
)
_pm = _il_util.module_from_spec(_spec)
_spec.loader.exec_module(_pm)

PreviaCalculoV2 = _pm.PreviaCalculoV2

logger = logging.getLogger(__name__)

router_v2 = APIRouter(tags=["v2"])

# Templates
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))


# ─── Storage simplificado (in-memory por agora) ────────────────────────────
# Em produção, isso deve ser persistido no banco. Por enquanto usa um dict
# em memória + arquivo JSON em /tmp para retomar sessões interrompidas.

_PREVIA_STORE: dict[str, dict] = {}
# Persistência: usa volume Docker permanente em produção, fallback /tmp em dev.
# /app/data/calculations e mapeado para /opt/pjecalc-data/calculations no host
# via docker-compose, sobrevivendo a restart de container (deploy).
import os as _os_v2
import time as _time_v2

_CANDIDATOS = [
    _os_v2.environ.get("PREVIA_V2_DIR"),
    "/app/data/calculations/previa_v2",   # volume Docker em producao
    "data/calculations/previa_v2",         # path relativo (dev local)
    "/tmp/pjecalc_previa_v2",              # fallback efêmero
]
_STORE_DIR = None
for _c in _CANDIDATOS:
    if not _c:
        continue
    try:
        _p = Path(_c)
        _p.mkdir(parents=True, exist_ok=True)
        # Teste de escrita
        _t = _p / ".write_test"
        _t.write_text("ok")
        _t.unlink()
        _STORE_DIR = _p
        break
    except Exception:
        continue
if _STORE_DIR is None:
    _STORE_DIR = Path("/tmp/pjecalc_previa_v2")
    _STORE_DIR.mkdir(parents=True, exist_ok=True)
logging.getLogger(__name__).info(f"webapp_v2: _STORE_DIR = {_STORE_DIR}")


def _cofre_bytes(caminho) -> bytes:
    """Conteúdo de arquivo do cálculo (.PJC, PDF), decifrado se for de sessão sob sigilo."""
    from modules import cofre_sessao
    return cofre_sessao.bytes_de(caminho)


def _save_previa(sessao_id: str, data: dict) -> None:
    _PREVIA_STORE[sessao_id] = data
    from modules import cofre_sessao
    cofre_sessao.grava(_STORE_DIR / f"{sessao_id}.json", sessao_id,
                       json.dumps(data, ensure_ascii=False, indent=2))


def salvar_previa_original(sessao_id: str, data: dict) -> None:
    """Guarda a prévia COMO NASCEU (saída da IA já normalizada), uma única vez.

    Sem esta cópia não há como medir quanto o revisor edita antes de confirmar
    — `<sessao>.json` é sobrescrito a cada edição (auditoria 06/12/2026).
    Best-effort: nunca interfere na geração da prévia."""
    try:
        # subpasta própria: a listagem de pendentes varre `*.json` da raiz
        d = _STORE_DIR / "originais"
        d.mkdir(exist_ok=True)
        p = d / f"{sessao_id}.json"
        if not p.exists():
            from modules import cofre_sessao
            cofre_sessao.grava(p, sessao_id, json.dumps(data, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning(f"prévia original não gravada: {e}")


def texto_sentenca_da_sessao(sessao_id: str, texto: str | None = None) -> str | None:
    """Texto da sentença do cálculo, guardado JUNTO da prévia.

    O normalizer decide vários pontos pelo texto da sentença (FGTS do
    histórico, Súmula 340 expressa, marco prescricional, escopo do
    dispositivo). A prévia nasce com o texto (Etapa 2), mas a confirmação e a
    execução re-normalizavam SEM ele — e desfaziam em silêncio o que o revisor
    viu (0001484-16, 06/12/2026: FGTS do histórico COMISSÕES true → false).
    A sessão de extração expira em 7 dias; por isso o texto é copiado para
    `sentencas/<sessao>.txt` na primeira vez. Com `texto`, grava; sem, lê.
    Best-effort: qualquer falha devolve None (comportamento anterior)."""
    try:
        from modules import cofre_sessao
        d = _STORE_DIR / "sentencas"
        f = d / f"{sessao_id}.txt"
        if texto and texto.strip():
            d.mkdir(exist_ok=True)
            cofre_sessao.grava(f, sessao_id, texto)
            return texto
        if f.exists():
            return cofre_sessao.le(f) or None
        from modules import webapp_extracao as _we
        estado = _we._load_estado(sessao_id)
        texto = _we._texto_sentenca_para_normalizer(estado) if estado else None
        if texto:
            d.mkdir(exist_ok=True)
            cofre_sessao.grava(f, sessao_id, texto)
        return texto
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning(f"texto da sentença da sessão: {e}")
        return None


def registrar_calculo_db(sessao_id: str, data: dict, status: str = "previa_gerada",
                         confirmar: bool = False) -> bool:
    """#80-AI — registra a prévia na LISTA PRINCIPAL desde a GERAÇÃO.

    Requisito do usuário (02/07/2026, caso proc. 0000905-05): "as
    prévias geradas devem estar sempre disponíveis para posterior automação,
    a partir da geração da prévia" — antes, o Processo/Calculo só era criado
    na CONFIRMAÇÃO, e prévias recém-geradas ficavam apenas na seção "Prévias
    pendentes" (fora da tabela principal de processos).

    Chamado em: (a) fim da Etapa 2 da extração IA e (b) /processar/v2, ambos
    com status="previa_gerada" (badge "Prévia" na home); (c) confirmação, com
    confirmar=True (atualiza dados_json + status + confirmado_em).
    Best-effort: nunca levanta.
    """
    try:
        from datetime import datetime
        from infrastructure.database import SessionLocal, Processo, Calculo
        proc = data.get("processo") if isinstance(data.get("processo"), dict) else {}
        numero = proc.get("numero_processo")
        if not numero:
            return False

        def _nome(v):
            if isinstance(v, dict):
                return v.get("nome") or ""
            return str(v or "")
        reclamante = _nome(proc.get("reclamante"))
        reclamado = _nome(proc.get("reclamado"))
        from modules import cofre_sessao, sigilo_sessao
        if sigilo_sessao.nivel(sessao_id) == "segredo":
            # a lista de processos é comum às contas: em segredo de justiça não leva as partes
            reclamante = reclamado = "(segredo de justiça)"
        _dados = cofre_sessao.fecha_txt(sessao_id, json.dumps(data))

        from modules.acesso import ip_atual
        db = SessionLocal()
        try:
            proc_db = db.query(Processo).filter(Processo.numero_processo == numero).first()
            if not proc_db:
                proc_db = Processo(numero_processo=numero, reclamante=reclamante,
                                   reclamado=reclamado)
                db.add(proc_db)
                db.flush()
            calc = db.query(Calculo).filter(Calculo.sessao_id == sessao_id).first()
            if not calc:
                calc = Calculo(
                    sessao_id=sessao_id,
                    processo_id=proc_db.id,
                    status=status,
                    dados_json=_dados,
                    confirmado_em=datetime.utcnow() if confirmar else None,
                    origem_ip=ip_atual(),
                    iniciado_em=_inicio_da_sessao(sessao_id),
                )
                db.add(calc)
            else:
                calc.dados_json = _dados
                if not calc.iniciado_em:
                    calc.iniciado_em = _inicio_da_sessao(sessao_id) or calc.criado_em
                if confirmar:
                    calc.status = status
                    if not calc.confirmado_em:
                        calc.confirmado_em = datetime.utcnow()
                # sem confirmar: não rebaixar status já avançado
            db.commit()
            return True
        finally:
            db.close()
    except Exception as _e:
        logger.warning("registrar_calculo_db(%s, status=%s): %s", sessao_id, status, _e)
        return False


def _inicio_da_sessao(sessao_id: str):
    """1ª solicitação do usuário (UTC naive): na extração IA, o instante do envio
    da sentença (estado.criado_ts); nos demais caminhos, agora (criação do registro)."""
    from datetime import datetime
    try:
        from modules.webapp_extracao import _load_estado
        ts = (_load_estado(sessao_id) or {}).get("criado_ts")
        if ts:
            return datetime.utcfromtimestamp(float(ts))
    except Exception:
        pass
    return datetime.utcnow()


def listar_previas_pendentes(sessao_ids_confirmados: set | None = None,
                             limit: int = 30) -> list[dict]:
    """Lista prévias v2 SALVAS mas AINDA NÃO CONFIRMADAS (sem registro no banco).

    Fluxo de extração IA (/novo/ia): a prévia é gravada como arquivo
    `<sessao>.json` no _STORE_DIR ANTES de ser confirmada. Só ao confirmar é
    criado um `Calculo` no banco (que passa a aparecer na home). Prévias geradas
    e não confirmadas ficavam "invisíveis" — o usuário só as reencontrava se
    tivesse guardado a URL. Esta função enumera esses rascunhos para exibi-los
    numa seção "Prévias pendentes" da home.

    `sessao_ids_confirmados`: conjunto de sessao_ids que JÁ têm Calculo no banco
    (passado pela home) — usados para EXCLUIR da lista de pendentes.
    """
    confirmados = sessao_ids_confirmados or set()
    pend: list[dict] = []
    # conta comum só vê as próprias prévias (administrador vê todas)
    minhas = None
    try:
        from modules.acesso import eh_admin, sessoes_do_usuario, usuario_atual
        if not eh_admin():
            minhas = sessoes_do_usuario(usuario_atual()["id"])
    except Exception:
        minhas = None
    try:
        arquivos = sorted(
            [p for p in _STORE_DIR.glob("*.json")
             if not p.name.endswith(".extracao.json")],
            key=lambda p: p.stat().st_mtime, reverse=True,
        )
    except Exception:
        return []
    for p in arquivos:
        sid = p.stem
        if sid in confirmados or (minhas is not None and sid not in minhas):
            continue
        try:
            from modules import cofre_sessao
            d = json.loads(cofre_sessao.le(p))
        except Exception:
            continue
        proc = d.get("processo") if isinstance(d.get("processo"), dict) else {}
        numero = proc.get("numero_processo") or "—"

        def _nome(v):
            if isinstance(v, dict):
                return v.get("nome") or "—"
            return str(v or "—")
        from datetime import datetime as _dt
        try:
            mtime = _dt.utcfromtimestamp(p.stat().st_mtime)
        except Exception:
            mtime = None
        pend.append({
            "sessao_id": sid,
            "numero_processo": numero,
            "reclamante": _nome(proc.get("reclamante")),
            "reclamado": _nome(proc.get("reclamado")),
            "atualizado_em": mtime,  # naive UTC
            "url_previa": f"/previa/v2/{sid}",
        })
        if len(pend) >= limit:
            break
    return pend


def _save_snapshot_extracao(sessao_id: str, previa: dict) -> None:
    """Aprendizado FATIA 3 — grava as assinaturas das verbas EXTRAÍDAS (Etapa 2,
    antes da edição do usuário), para comparar com a prévia confirmada na
    captura. Best-effort: nunca levanta."""
    try:
        from learning.estrategia_parametrizacao import snapshot_assinaturas
        snap = snapshot_assinaturas(previa)
        from modules import cofre_sessao
        cofre_sessao.grava(_STORE_DIR / f"{sessao_id}.extracao.json", sessao_id,
                           json.dumps(snap, ensure_ascii=False))
    except Exception:
        pass


def _load_snapshot_extracao(sessao_id: str) -> dict | None:
    """Lê o snapshot de assinaturas da extração (FATIA 3). None se ausente."""
    try:
        p = _STORE_DIR / f"{sessao_id}.extracao.json"
        if p.exists():
            from modules import cofre_sessao
            return json.loads(cofre_sessao.le(p))
    except Exception:
        pass
    return None


def _load_previa(sessao_id: str) -> dict | None:
    """Carrega prévia v2 priorizando memória → arquivo → DB (fallback).

    O fallback ao DB existe porque o volume de arquivos (_STORE_DIR) pode
    ser perdido em rebuilds/restarts, enquanto Calculo.dados_json no DB
    persiste no PostgreSQL/SQLite. Sem isso, processos antigos retornavam
    404 ao clicar em "Ver Prévia".
    """
    if sessao_id in _PREVIA_STORE:
        return _PREVIA_STORE[sessao_id]
    fp = _STORE_DIR / f"{sessao_id}.json"
    from modules import cofre_sessao
    if fp.exists():
        data = json.loads(cofre_sessao.le(fp))
        _PREVIA_STORE[sessao_id] = data
        return data
    # Fallback: tentar recuperar do DB (Calculo.dados_json)
    try:
        from infrastructure.database import SessionLocal, Calculo as _Calc
        db = SessionLocal()
        try:
            calc = db.query(_Calc).filter_by(sessao_id=sessao_id).first()
            if calc and calc.dados_json:
                data = json.loads(cofre_sessao.abre_txt(calc.dados_json))
                # Reidrata cache em memória e arquivo (best-effort)
                _PREVIA_STORE[sessao_id] = data
                try:
                    cofre_sessao.grava(fp, sessao_id, json.dumps(data, ensure_ascii=False, indent=2))
                except Exception:
                    pass  # se filesystem read-only, ignorar
                return data
        finally:
            db.close()
    except Exception as _e:
        logging.getLogger(__name__).warning(
            f"_load_previa: falha no fallback DB para {sessao_id}: {_e}"
        )
    return None


# ─── POST /processar/v2 ────────────────────────────────────────────────────


@router_v2.post("/processar/v2")
async def processar_v2(payload: dict):
    """Recebe JSON v2 do Projeto Claude externo + cria sessão.

    Body esperado: o JSON da prévia conforme schema v2.0
    Retorna: {sessao_id, redirect_url}
    """
    try:
        # Normalizar legacy → canônico antes de validar
        from modules.json_normalizer import normalize_v2_json
        payload = normalize_v2_json(payload)
        # Validar via Pydantic (sanity check inicial)
        previa = PreviaCalculoV2.model_validate(payload)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Schema v2 inválido: {e}")

    sessao_id = str(uuid.uuid4())
    _dump = previa.model_dump()
    _save_previa(sessao_id, _dump)
    salvar_previa_original(sessao_id, _dump)
    # #80-AI: entrar na lista principal de processos DESDE a geração
    registrar_calculo_db(sessao_id, _dump, status="previa_gerada")

    return JSONResponse({
        "sessao_id": sessao_id,
        "redirect_url": f"/previa/v2/{sessao_id}",
        "completude": previa.meta.validacao.completude,
        "campos_faltantes": previa.meta.validacao.campos_faltantes,
        "avisos": previa.meta.validacao.avisos,
    })


# ─── GET /previa/v2/{sessao_id} ────────────────────────────────────────────


@router_v2.get("/instrucoes/v2/{sessao_id}", response_class=HTMLResponse)
async def instrucoes_v2(sessao_id: str, request: Request, rerun: bool = False):
    """Página que acompanha a automação v2 via SSE.

    Conecta-se a /api/executar/v2/{sessao_id} e exibe os logs em tempo real.

    #80-BB: se o PJC já existe, o botão de download é renderizado
    SERVER-SIDE (antes, só nascia do evento SSE ao vivo — quem voltava à
    página depois não via botão nenhum) e o EventSource conecta sem rerun
    (o endpoint devolve o link e encerra, sem re-executar). Re-execução
    real só pelo botão ▶ Re-executar (?rerun=1).
    """
    # Estado do cálculo (server-side) — botão de download imediato se já há PJC
    _download_html = ""
    _tem_pjc = False
    try:
        from database import SessionLocal as _SL
        from database import RepositorioCalculo as _RC
        from pathlib import Path as _P
        _db = _SL()
        try:
            _calc = _RC(_db).buscar_sessao(sessao_id)
            if _calc and _calc.arquivo_pjc and _P(_calc.arquivo_pjc).exists():
                _tem_pjc = True
                _download_html = (
                    f'<a class="download-pjc" href="/download/{sessao_id}/pjc">'
                    f'⬇ Baixar .PJC</a> '
                    f'<span style="color:#6c757d;font-size:0.85rem;">'
                    f'({_P(_calc.arquivo_pjc).name})</span>'
                )
                _pdf = _P(_calc.arquivo_pjc).with_suffix(".pdf")
                if _pdf.exists():
                    _download_html += (
                        f' <a class="download-pjc" href="/download/{sessao_id}/relatorio">'
                        f'⬇ Relatório (PDF)</a>'
                    )
                _download_html = f'<span id="pjc-anterior">{_download_html}</span>'
        finally:
            _db.close()
    except Exception:
        pass
    # Cálculos retificados (função Retificar cálculo): 2º .PJC e 2º relatório, sem prazo.
    _ret_html = ""
    try:
        from html import escape as _esc_ret
        from modules import retificacao as _R_ret
        for _a in _R_ret.arquivos_retificados(sessao_id):
            _ret_html += (
                f'<div style="margin-top:8px;">Cálculo retificado em {_esc_ret(str(_a["concluida_em"] or "?"))} '
                f'({_a["ordem"]}º arquivo): '
                f'<a class="download-pjc" href="/download/{sessao_id}/retificado/{_a["id"]}/pjc">⬇ Baixar .PJC retificado</a>'
                + (f' <a class="download-pjc" href="/download/{sessao_id}/retificado/{_a["id"]}/pdf">⬇ Relatório retificado (PDF)</a>'
                   if _a["pdf"] else "")
                + f' <span style="color:#6c757d;font-size:0.85rem;">({_esc_ret(_a["nome_pjc"])})</span></div>')
    except Exception:
        pass
    # #80-CB: painel de FIDELIDADE prévia↔PJC (server-side) — guia da correção
    # manual: lista exatamente o que falta p/ 100% quando a automação não
    # alcançou fidelidade total.
    _fid_html = ""
    _lim_html = ""
    _cv_html = ""
    try:
        import json as _json_fid
        _fid_file = _STORE_DIR / f"{sessao_id}.fidelidade.json"
        if _fid_file.exists():
            from modules import cofre_sessao as _cofre_fid
            _fid = _json_fid.loads(_cofre_fid.le(_fid_file))
            _cv = _fid.get("conferencia_valores") or {}
            if _cv:
                from html import escape as _esc
                _pds = _cv.get("pendencias") or []
                if _pds:
                    _lin_cv = "".join(
                        f"<tr><td>{_esc(str(_x['item']))}</td><td>{_esc(str(_x.get('competencia') or ''))}</td>"
                        f"<td>{_esc(str(_x['campo']))}</td><td style='text-align:right'>{_esc(str(_x['esperado']))}</td>"
                        f"<td style='text-align:right'>{_esc(str(_x['encontrado']))}</td></tr>" for _x in _pds[:80])
                    _cv_html = (
                        '<div style="background:#fff3cd;padding:10px 14px;border-radius:6px;margin:0.8rem 0;'
                        f'font-size:0.88rem;">⚠ <b>Conferência de valores prévia × PJC</b> — {len(_pds)} divergência(s)'
                        '<table style="margin-top:6px;border-collapse:collapse;width:100%"><tr>'
                        '<th style="text-align:left">Item</th><th style="text-align:left">Competência</th>'
                        '<th style="text-align:left">Campo</th><th style="text-align:right">Esperado (prévia)</th>'
                        f'<th style="text-align:right">Encontrado (PJC)</th></tr>{_lin_cv}</table></div>')
                else:
                    _fg = (_cv.get("numeros") or {}).get("fgts") or {}
                    _bt = (_fg.get("base_encontrada") or {}).get("total")
                    _cv_html = (
                        '<div style="background:#d4edda;padding:10px 14px;border-radius:6px;margin:0.8rem 0;'
                        'font-size:0.88rem;">✅ <b>Conferência de valores prévia × PJC</b> — sem divergência '
                        '(devido e pago por competência, incidências, base do FGTS, honorários, multas e custas)'
                        + (f" · base do FGTS R$ {_bt:,.2f}" if isinstance(_bt, (int, float)) else "") + "</div>")
            _lim = _fid.get("limitacao_inicial") or {}
            if _lim.get("linhas"):
                def _brl(x):
                    return "—" if x is None else f"R$ {x:,.2f}"
                _lin = "".join(
                    f"<tr><td>{_l['parcela']}</td><td style='text-align:right'>{_brl(_l.get('inicial'))}</td>"
                    f"<td style='text-align:right'>{_brl(_l['apurado'])}</td>"
                    f"<td style='text-align:right'>{_l['fator']:.6f}</td></tr>" for _l in _lim["linhas"])
                _av = "".join(f"<li>{_a}</li>" for _a in _lim.get("avisos", []))
                _cab = ("🛑 <b>Limitação aos valores da inicial</b> — há parcela acima do valor pedido. "
                        "A prévia já foi ajustada com o fator; <b>reexecute</b> para lançar a redução."
                        if _lim.get("reducoes") else
                        "✅ <b>Limitação aos valores da inicial</b> — nenhuma parcela passa do valor pedido.")
                _lim_html = (
                    f'<div style="background:{"#fff3cd" if _lim.get("reducoes") else "#d4edda"};padding:10px 14px;'
                    'border-radius:6px;margin:0.8rem 0;font-size:0.88rem;">' + _cab +
                    '<table style="margin-top:6px;border-collapse:collapse;width:100%"><tr><th style="text-align:left">Parcela</th>'
                    '<th style="text-align:right">Inicial</th><th style="text-align:right">Apurado (nominal)</th>'
                    f'<th style="text-align:right">Fator</th></tr>{_lin}</table>'
                    + (f"<ul>{_av}</ul>" if _av else "") + "</div>")
            _hsm = _fid.get("honorarios_sem_multa") or {}
            if _hsm.get("linhas") or _hsm.get("avisos"):
                _lh = "".join(
                    f"<tr><td>{_l['devedor'].capitalize()}</td><td style='text-align:right'>{_l['aliquota_sentenca_pct']:g}%</td>"
                    f"<td style='text-align:right'>R$ {_l['base_bruto']:,.2f}</td>"
                    f"<td style='text-align:right'>R$ {_l['multas_na_base']:,.2f}</td>"
                    f"<td style='text-align:right'>{_l['aliquota_a_lancar_pct']:.2f}%</td>"
                    f"<td style='text-align:right'>R$ {_l['valor_exato']:,.2f}</td>"
                    f"<td style='text-align:right'>R$ {_l['diferenca']:,.2f}</td></tr>" for _l in _hsm.get("linhas", []))
                _ah = "".join(f"<li>{_a}</li>" for _a in _hsm.get("avisos", []))
                _cabh = ("🛑 <b>Honorários sem as multas na base</b> — a alíquota foi ajustada na prévia; "
                         "<b>reexecute</b> para lançá-la." if _hsm.get("ajustes") else
                         "✅ <b>Honorários sem as multas na base</b> — alíquota lançada confere.")
                _lim_html += (
                    f'<div style="background:{"#fff3cd" if _hsm.get("ajustes") or _ah else "#d4edda"};padding:10px 14px;'
                    'border-radius:6px;margin:0.8rem 0;font-size:0.88rem;">' + _cabh +
                    '<table style="margin-top:6px;border-collapse:collapse;width:100%"><tr><th style="text-align:left">Devedor</th>'
                    '<th style="text-align:right">Alíquota da sentença</th><th style="text-align:right">Bruto (base do PJE-Calc)</th>'
                    '<th style="text-align:right">Multas na base</th><th style="text-align:right">Alíquota a lançar</th>'
                    '<th style="text-align:right">Valor exato</th><th style="text-align:right">Diferença (2 casas)</th>'
                    f'</tr>{_lh}</table>' + (f"<ul>{_ah}</ul>" if _ah else "") + "</div>")
            _tx = _fid.get("indices") or {}
            if _tx.get("desatualizado"):
                _lim_html += ('<div style="background:#fff3cd;padding:10px 14px;border-radius:6px;margin:0.8rem 0;'
                              f'font-size:0.88rem;">⚠ <b>Índices</b> — {_tx.get("aviso", "")}</div>')
            # #80-CG: bloco do ESCOPO DEFERIDO (13º/férias proporcionais).
            # Renderizado À PARTE porque um PJC pode ter fidelidade 100% (todas
            # as verbas presentes) e AINDA ASSIM pagar competências não
            # condenadas — foi exatamente o que passou despercebido em 13 de 13
            # cálculos com janela. Sem isto o painel diria "✅ 100%" por cima do
            # excesso.
            _esc = _fid.get("escopo_deferido") or {}
            _esc_html = ""
            if _esc and not _esc.get("ok"):
                _eb = []
                for _e in _esc.get("excessos_13", []):
                    _ocs = "".join(
                        f"<li>{_o['data']} — {_o['avos']} avos — "
                        f"R$ {_o['valor']:,.2f}</li>" for _o in _e["ocorrencias"])
                    _eb.append(
                        f"<p><b>{_e['verba']}</b> — deferido apenas "
                        f"{_e['janela']}; o PJC traz {len(_e['ocorrencias'])} "
                        f"competência(s) a maior "
                        f"(<b>R$ {_e['total_excesso']:,.2f}</b>). Zere o valor "
                        f"devido destas ocorrências no PJE-Calc:</p>"
                        f"<ul>{_ocs}</ul>")
                for _f in _esc.get("ferias_suspeitas", []):
                    _ocs = "".join(
                        f"<li>{_o['data']} — {_o['avos']} avos — "
                        f"R$ {_o['valor']:,.2f}</li>" for _o in _f["ocorrencias"])
                    _eb.append(
                        f"<p><b>{_f['verba']}</b> — "
                        f"{_f['ocorrencias_valoradas']} ocorrência(s) valoradas "
                        f"para {_f['periodos_aquisitivos_deferidos']} período(s) "
                        f"aquisitivo(s) deferido(s). Confira quais correspondem "
                        f"à condenação e zere as demais:</p><ul>{_ocs}</ul>")
                for _pv2 in _esc.get("periodos_divergentes", []):
                    _eb.append(
                        f"<p><b>{_pv2['verba']}</b> — período da prévia "
                        f"<b>{_pv2['previa']}</b> não chegou ao PJC (lá está "
                        f"{_pv2['pjc']}). O save de parâmetros dessa verba não "
                        f"persistiu: corrija o período no PJE-Calc e Regerar "
                        f"Ocorrências (Sobrescrever).</p>")
                for _od in _esc.get("ocorrencias_divergentes", []):
                    _eb.append(
                        f"<p><b>{_od['verba']}</b> — ocorrência de <b>{_od['competencia']}</b>: "
                        f"{_od['campo']} da prévia = {_od['previa']}, no PJC = {_od['pjc']}. "
                        f"Ajuste na página de Ocorrências da verba no PJE-Calc.</p>")
                for _ca in _esc.get("competencias_ativas_divergentes", []):
                    if _ca.get("indevidas"):
                        _eb.append(
                            f"<p><b>{_ca['verba']}</b> — parcela periódica: {len(_ca['indevidas'])} "
                            f"ocorrência(s) fora dos meses de pagamento ficaram com valor no PJC "
                            f"(R$ {_ca['valor_indevido']:.2f}): {', '.join(_ca['indevidas'][:12])}. "
                            f"Desmarque-as na página de Ocorrências da verba no PJE-Calc.</p>")
                    if _ca.get("faltantes"):
                        _eb.append(
                            f"<p><b>{_ca['verba']}</b> — parcela periódica: sem valor no PJC nas "
                            f"competências devidas {', '.join(_ca['faltantes'][:12])}.</p>")
                for _on in _esc.get("ocorrencias_nao_aplicadas", []):
                    if _on.get("tipo") == "periodo":
                        _eb.append(f"<p><b>{_on['verba']}</b> — {_on['competencia']}: {_on['motivo']}.</p>")
                        continue
                    _eb.append(
                        f"<p><b>{_on['verba']}</b> — ocorrência {_on['competencia']}: a automação "
                        f"não lançou o devido/pago por competência ({_on['motivo']}).</p>")
                for _pd in _esc.get("pendencias_aplicacao", []):
                    _eb.append(
                        f"<p><b>{_pd['verba']}</b> — a automação não conseguiu "
                        f"aplicar o escopo deferido ({_pd['janela']}): "
                        f"{_pd['motivo']}</p>")
                # #80-DN: cartão de ponto sem apuração → verbas IMPORTADA_DO_CARTAO
                # (HE, intervalos) liquidam a MENOR nesses meses.
                _dpl = _esc.get("planilha_cartao_divergente", [])
                if _dpl:
                    _eb.append(
                        "<p><b>Planilha do Cartão de Ponto</b> — o PJC está diferente da prévia: "
                        + "; ".join(f"{_d['coluna']} {_d['competencia']} (prévia {_d['previa']}, PJC {_d['pjc']})"
                                    for _d in _dpl[:12]) + ".</p>")
                for _cz in _esc.get("cartao_meses_zerados", []):
                    _eb.append(
                        f"<p><b>Cartão de Ponto {_cz['cartao']}</b> — meses SEM "
                        f"apuração no PJC (todas as colunas zeradas): "
                        f"<b>{', '.join(_cz['meses'])}</b>. As verbas apuradas pelo "
                        f"cartão (HE, intervalos) liquidaram a MENOR nesses meses. "
                        f"No PJE-Calc: Cartão de Ponto → Visualizar Cartão → Apurar "
                        f"Cartão de Ponto, depois Regerar Ocorrências das verbas.</p>")
                for _pc in _esc.get("cartoes_nao_apurados", []):
                    _eb.append(
                        f"<p><b>Cartão de Ponto {_pc['cartao']}</b> ({_pc['periodo']}) — "
                        f"a automação NÃO conseguiu apurar: {_pc['motivo']}</p>")
                # #80-DO: FGTS gravado diferente da prévia (destino/multa/…).
                _fd_ = _esc.get("fgts_divergente", [])
                if _fd_:
                    _itens = "".join(
                        f"<li>{_d['campo']}: PJC={_d['pjc']} × prévia={_d['previa']}</li>"
                        for _d in _fd_)
                    _eb.append(
                        f"<p><b>FGTS</b> — parâmetros do PJC diferentes da prévia "
                        f"(corrija na seção FGTS do PJE-Calc e re-Liquidar):</p>"
                        f"<ul>{_itens}</ul>")
                for _pf in _esc.get("fgts_nao_aplicado", []):
                    _eb.append(f"<p><b>FGTS</b> — a automação não aplicou: {_pf}</p>")
                for _pf in _esc.get("contribuicao_social_nao_aplicada", []):
                    _eb.append(f"<p><b>Contribuição social</b> — a automação não aplicou: {_pf}</p>")
                for _pf in _esc.get("faltas_nao_lancadas", []):
                    _eb.append(f"<p><b>Faltas</b> — não lançada no PJE-Calc: {_pf}. Férias e verbas "
                               f"saem sem o desconto dela.</p>")
                _esc_html = (
                    '<div style="background:#f8d7da;color:#842029;padding:10px 14px;'
                    'border-radius:6px;margin:0.8rem 0;font-size:0.88rem;">'
                    "🛑 <b>PJC diverge do deferido</b> — competências de 13º/férias "
                    "além da condenação, verba cujo período da prévia não "
                    "chegou ao PJC, cartão de ponto sem apuração, falta não lançada ou FGTS "
                    "diferente da prévia. A liquidação fecha sem erro, mas o "
                    "cálculo não obedece ao título executivo:" + "".join(_eb) +
                    '<span style="color:#6c757d;">Após zerar, Regerar '
                    "Ocorrências (Manter) e re-Liquidar.</span></div>"
                )
            if _fid.get("ok") and (not _esc or _esc.get("ok")):
                _fid_html = (
                    '<div style="background:#d4edda;color:#155724;padding:10px 14px;'
                    'border-radius:6px;margin:0.8rem 0;font-size:0.9rem;">'
                    "✅ <b>Fidelidade 100%</b> — todas as verbas e reflexos da prévia "
                    "estão no PJC, sem duplicados nem extras"
                    + (" e sem competências fora da condenação (13º/férias)."
                       if _esc else ".")
                    + f'<span style="color:#6c757d;"> ({_fid.get("quando", "")})</span></div>'
                )
            else:
                def _li(itens):
                    return "".join(f"<li>{i}</li>" for i in itens)
                _blocos = []
                if _fid.get("verbas_faltantes"):
                    _blocos.append(
                        f"<p><b>Verbas FALTANTES no PJC ({len(_fid['verbas_faltantes'])})</b> "
                        f"— lançar manualmente no PJE-Calc:</p><ul>{_li(_fid['verbas_faltantes'])}</ul>")
                if _fid.get("reflexos_faltantes"):
                    _blocos.append(
                        f"<p><b>Reflexos FALTANTES ({len(_fid['reflexos_faltantes'])})</b> "
                        f"— ativar no painel Exibir da verba principal (ou criar como "
                        f"verba Manual Tipo=REFLEXO se não houver checkbox):</p>"
                        f"<ul>{_li(_fid['reflexos_faltantes'])}</ul>")
                if _fid.get("reflexos_duplicados"):
                    _blocos.append(
                        f"<p><b>Reflexos DUPLICADOS ({len(_fid['reflexos_duplicados'])})</b> "
                        f"— dupla contagem de valor; excluir a cópia excedente:</p>"
                        f"<ul>{_li(_fid['reflexos_duplicados'])}</ul>")
                if _fid.get("reflexos_extras"):
                    _blocos.append(
                        f"<p><b>Reflexos EXTRAS ({len(_fid['reflexos_extras'])})</b> "
                        f"— ativos no PJC mas fora da prévia; desmarcar se a sentença "
                        f"não os determina:</p><ul>{_li(_fid['reflexos_extras'])}</ul>")
                _fid_html = (
                    '<div style="background:#fff3cd;color:#664d03;padding:10px 14px;'
                    'border-radius:6px;margin:0.8rem 0;font-size:0.88rem;">'
                    "⚠️ <b>PJC sem fidelidade 100% à prévia</b> — itens para "
                    "correção manual no PJE-Calc (após importar o .PJC), ou "
                    "re-execute a automação:"
                    + "".join(_blocos)
                    + f'<span style="color:#6c757d;">Aferido em {_fid.get("quando", "")}. '
                    "Após corrigir, Regerar Ocorrências e re-Liquidar.</span></div>"
                ) if _blocos else ""
            # #80-CG: o bloco do escopo deferido vale nos DOIS ramos.
            _fid_html += _esc_html
    except Exception:
        _fid_html = ""
    _rerun_qs = "?rerun=1" if rerun else ""
    html = f"""<!doctype html>
<html lang="pt-BR"><head>
<meta charset="utf-8"><title>Automação v2 — {sessao_id[:8]}</title>
<style>
body {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; max-width: 1100px; margin: 1.5rem auto; padding: 0 1rem; }}
h1 {{ font-size: 1.1rem; }}
.status {{ display: inline-block; padding: 4px 10px; border-radius: 4px; font-size: 0.85rem; font-weight: 600; }}
.status.running {{ background: #fff3cd; color: #856404; }}
.status.done {{ background: #d4edda; color: #155724; }}
.status.error {{ background: #f8d7da; color: #721c24; }}
#logs {{ background: #1e1e1e; color: #d4d4d4; padding: 12px; border-radius: 6px; height: 60vh; overflow-y: auto; font-size: 0.82rem; line-height: 1.4; }}
.log-line {{ white-space: pre-wrap; word-break: break-word; }}
.log-line.warn {{ color: #ffd166; }}
.log-line.err {{ color: #ef476f; }}
.log-line.ok {{ color: #06d6a0; }}
button {{ padding: 6px 12px; font-size: 0.9rem; cursor: pointer; }}
#andamento {{ margin: 0.8rem 0; font-family: system-ui, sans-serif; }}
#andamento .trilho {{ background: #e9ecef; border-radius: 8px; height: 22px; overflow: hidden; }}
#andamento .barra {{ background: #198754; height: 100%; width: 0%; transition: width 0.6s ease; }}
#andamento.erro .barra {{ background: #dc3545; }}
#andamento .legenda {{ display: flex; justify-content: space-between; font-size: 0.9rem; margin-top: 4px; color: #495057; }}
.download-pjc {{ display:inline-block; margin-top:1rem; padding:10px 20px; background:#198754; color:#fff; text-decoration:none; border-radius:6px; font-weight:600; font-size:1rem; }}
.download-pjc:hover {{ background:#157347; }}
</style></head><body>
<h1>Automação v2 <span id="status" class="status running">⏳ iniciando…</span></h1>
<p>Sessão: <code>{sessao_id}</code> · <a href="/previa/v2/{sessao_id}">← voltar à prévia</a></p>
<div id="resultado-anterior">{_fid_html}{_cv_html}{_lim_html}</div>
<div id="andamento">
  <div class="trilho" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" id="andamento-trilho"><div class="barra" id="andamento-barra"></div></div>
  <div class="legenda"><span id="andamento-etapa">Consultando o andamento…</span><b id="andamento-pct">0%</b></div>
</div>
<div id="painel-area"></div>
<div id="logs"></div>
<div id="download-area">{_download_html}</div>
<div id="retificados-area">{_ret_html}</div>
<p style="margin-top:1rem;">
  <button onclick="window.location.reload()">↻ Reconectar</button>
  <button onclick="if(confirm('Re-executar a automação DO ZERO? O cálculo será refeito (~25 min).')) window.location='/instrucoes/v2/{sessao_id}?rerun=1'">▶ Re-executar</button>
  <button onclick="fetch('/api/parar/{sessao_id}', {{method:'POST'}}).then(r=>r.json()).then(d=>alert(d.msg))">⏹ Parar</button>
  <a href="/api/erros-mapping/{sessao_id}" target="_blank"><button type="button">📋 Erros de mapping</button></a>
</p>
<script>
const logs = document.getElementById('logs');
const status = document.getElementById('status');
const downloadArea = document.getElementById('download-area');
// #80-DW: o EventSource NUNCA reconecta sozinho com ?rerun=1 — o rerun é
// consumido UMA vez (a URL da página perde o parâmetro) e toda reconexão
// vai para a URL plana, que apenas SEGUE um run em andamento ou informa que
// a execução anterior foi interrompida (nunca reinicia por conta própria).
const SSE_URL = '/api/executar/v2/{sessao_id}';
let es = new EventSource(SSE_URL + '{_rerun_qs}');
if ('{_rerun_qs}') {{ try {{ history.replaceState(null, '', '/instrucoes/v2/{sessao_id}'); }} catch(_) {{}} }}
let reconexoes = 0;
function ligarSSE(es) {{
es.onmessage = (e) => {{
  let txt = e.data;
  try {{ const j = JSON.parse(txt); txt = j.msg || txt; }} catch(_) {{}}

  if (txt.startsWith('DOWNLOAD_LINK_CALC:')) {{
    const url = txt.split('DOWNLOAD_LINK_CALC:')[1].trim();
    downloadArea.innerHTML = '<a class="download-pjc" href="' + url + '">⬇ Baixar .PJC</a>';
    return;
  }}

  if (txt.startsWith('[MANUAL_EDIT_REQUIRED]')) {{
    try {{
      const payload = JSON.parse(txt.slice('[MANUAL_EDIT_REQUIRED]'.length).trim());
      exibirPainelEdicaoManual(payload);
    }} catch(e) {{ console.error('parse MANUAL_EDIT_REQUIRED', e); }}
    return;
  }}

  const div = document.createElement('div');
  div.className = 'log-line';
  if (/✗|ERRO|FALHA|Traceback/.test(txt)) {{ div.classList.add('err'); }}
  else if (/⚠|⏳/.test(txt)) {{ div.classList.add('warn'); }}
  else if (/✓|PJC_GERADO|concluí/i.test(txt)) {{ div.classList.add('ok'); }}
  div.textContent = txt;
  logs.appendChild(div);
  logs.scrollTop = logs.scrollHeight;
  if (txt.includes('[FIM DA EXECUÇÃO')) {{
    status.textContent = txt.includes('ERRO') ? '❌ erro' : '✓ concluído';
    status.className = 'status ' + (txt.includes('ERRO') ? 'error' : 'done');
    es.close();
  }}
}};
es.onerror = () => {{
  es.close();  // desliga a reconexão nativa (ela repetiria a URL original, inclusive ?rerun=1)
  if (reconexoes++ >= 20) {{ status.textContent = '⚠ desconectado — clique ↻ Reconectar'; status.className = 'status error'; return; }}
  status.textContent = '⚠ desconectado — reconectando…'; status.className = 'status error';
  setTimeout(() => {{ es = new EventSource(SSE_URL); ligarSSE(es); }}, 3000);
}};
}}
ligarSSE(es);

// Barra de andamento: consulta o percentual calculado no servidor (mesma
// fonte do conector). Independe do SSE — segue valendo se ele cair.
// Durante uma nova execução, a conferência e o arquivo da execução ANTERIOR
// saem da tela (não são deste run); ao concluir, um link recarrega a página.
let andamentoTimer = null, viuExecucao = false;
const ROTULO_ESTADO = {{aguardando_reexecucao: '▶ aguardando Re-executar', fila: '⏳ na fila', executando: '⏳ executando', concluido: '✓ concluído', erro: '❌ parou', interrompido: '⚠ interrompida'}};
function atualizarAndamento() {{
  fetch('/api/progresso/v2/{sessao_id}').then(r => r.ok ? r.json() : null).then(d => {{
    if (!d) return;
    const emCurso = d.estado === 'fila' || d.estado === 'executando';
    const anterior = document.getElementById('resultado-anterior');
    const pjcAnterior = document.getElementById('pjc-anterior');
    if (emCurso) {{
      viuExecucao = true;
      anterior.style.display = 'none';
      if (pjcAnterior) pjcAnterior.style.display = 'none';
    }} else if (viuExecucao && d.estado === 'concluido') {{
      viuExecucao = false;
      anterior.innerHTML = '<p>Execução concluída. <a href="/instrucoes/v2/{sessao_id}">Ver a conferência de fidelidade</a></p>';
      anterior.style.display = '';
    }}
    // Parada ou erro prevalece sobre o "concluído" que o fim do registro escreve.
    const parou = d.estado === 'erro' || d.estado === 'interrompido';
    if (ROTULO_ESTADO[d.estado] && (parou || status.classList.contains('running'))) {{
      status.textContent = ROTULO_ESTADO[d.estado];
      if (!emCurso) status.className = 'status ' + (parou ? 'error' : 'done');
    }}
    document.getElementById('andamento-barra').style.width = d.pct + '%';
    document.getElementById('andamento-trilho').setAttribute('aria-valuenow', d.pct);
    document.getElementById('andamento-pct').textContent = d.pct + '%';
    document.getElementById('andamento-etapa').textContent = d.etapa;
    document.getElementById('andamento').className = (d.estado === 'erro' || d.estado === 'interrompido') ? 'erro' : '';
    if (['concluido', 'erro', 'interrompido'].includes(d.estado) && andamentoTimer) {{ clearInterval(andamentoTimer); andamentoTimer = null; }}
  }}).catch(() => {{}});
}}
atualizarAndamento();
andamentoTimer = setInterval(atualizarAndamento, 5000);

function escapeHtml(s) {{ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }}
function escapeAttr(s) {{ return escapeHtml(s).replace(/"/g,'&quot;'); }}

function exibirPainelEdicaoManual(payload) {{
  if (document.getElementById('painel-edicao-manual')) return;
  const url = payload.url || '#';
  const pendencias = payload.pendencias || [];
  const detalhes = payload.detalhes || [];
  const SESSAO_ID = '{sessao_id}';
  const painel = document.createElement('div');
  painel.id = 'painel-edicao-manual';
  painel.style = 'margin:16px 0; padding:16px; border:2px solid #d97706; background:#fffbeb; border-radius:8px; font-family:system-ui,sans-serif;';
  painel.innerHTML =
    '<h3 style="margin-top:0; color:#92400e;">⚠ Liquidação bloqueada — edição manual necessária</h3>' +
    '<p style="margin:8px 0;">A automação preencheu todos os campos do cálculo, mas a liquidação não pôde ser concluída após 2 tentativas. <strong>Esta é a última alternativa</strong>: abra o link abaixo para corrigir <em>apenas os parâmetros pendentes</em> diretamente no PJE-Calc Cidadão. Todos os demais dados já estão salvos.</p>' +
    '<div style="margin:12px 0;"><strong>Pendências reportadas pelo PJE-Calc:</strong><ul style="margin:6px 0 0 24px;">' +
    pendencias.map(p => '<li><code>' + escapeHtml(p) + '</code></li>').join('') +
    (detalhes.length ? '<li><details><summary>Detalhes (' + detalhes.length + ')</summary><ul>' + detalhes.map(d => '<li><small>' + escapeHtml(d) + '</small></li>').join('') + '</ul></details></li>' : '') +
    '</ul></div>' +
    '<a href="' + escapeAttr(url) + '" target="_blank" rel="noopener" style="display:inline-block; padding:10px 16px; background:#d97706; color:#fff; text-decoration:none; border-radius:6px; font-weight:700; margin:8px 0;">🔗 Abrir PJE-Calc para edição manual (nova aba)</a>' +
    '<hr style="margin:16px 0; border-color:#fde68a;">' +
    '<h4 style="margin-bottom:8px;">Após editar e liquidar manualmente:</h4>' +
    '<p style="font-size:0.92em; color:#57534e;">Descreva em linguagem natural quais campos você alterou no PJE-Calc para que a liquidação fosse possível. Essa descrição alimenta o aprendizado do sistema e evita que o mesmo erro ocorra em cálculos futuros.</p>' +
    '<textarea id="textarea-correcao-manual" rows="5" style="width:100%; padding:8px; border:1px solid #d4d4d8; border-radius:4px; font-family:inherit;" placeholder="Ex.: Mudei a alíquota do honorário sucumbencial de vazio para 10%. Marquei FGTS Multa 40%. Preenchi a data de vencimento como 26/11/2025."></textarea>' +
    '<div style="margin-top:8px; display:flex; gap:8px; align-items:center; flex-wrap:wrap;">' +
    (payload.snapshot_capturado ? '<button id="btn-capturar-diff" type="button" style="padding:8px 16px; background:#15803d; color:#fff; border:0; border-radius:6px; font-weight:600; cursor:pointer;">🔄 Capturar mudanças do PJE-Calc (automático)</button>' : '') +
    '<button id="btn-salvar-correcao-manual" type="button" style="padding:8px 16px; background:#2563eb; color:#fff; border:0; border-radius:6px; font-weight:600; cursor:pointer;">Salvar descrição (texto livre)</button>' +
    '<span id="status-correcao-manual" style="color:#57534e; font-size:0.92em;"></span>' +
    '</div>' +
    '<div id="diff-resultado" style="margin-top:10px; font-size:0.9em;"></div>' +
    '<hr style="margin:16px 0; border-color:#fde68a;">' +
    '<h4 style="margin-bottom:8px;">📎 Anexar .PJC liquidado (após exportar do PJE-Calc)</h4>' +
    '<p style="font-size:0.92em; color:#57534e; margin:6px 0;">Quando você corrigir + liquidar + exportar o .PJC no PJE-Calc, faça upload aqui. ' +
    'O sistema valida automaticamente se o arquivo pertence a este processo e marca o cálculo como concluído.</p>' +
    '<form id="form-upload-pjc" style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">' +
    '  <input type="file" id="input-pjc" accept=".PJC,.pjc,application/zip" style="padding:6px; border:1px solid #d4d4d8; border-radius:4px;">' +
    '  <button id="btn-upload-pjc" type="button" style="padding:8px 16px; background:#7c3aed; color:#fff; border:0; border-radius:6px; font-weight:600; cursor:pointer;">⬆ Enviar .PJC</button>' +
    '  <span id="status-upload-pjc" style="color:#57534e; font-size:0.92em;"></span>' +
    '</form>';
  document.getElementById('painel-area').appendChild(painel);
  painel.scrollIntoView({{behavior:'smooth', block:'start'}});
  const btnDiff = document.getElementById('btn-capturar-diff');
  if (btnDiff) {{
    btnDiff.addEventListener('click', async () => {{
      const st = document.getElementById('status-correcao-manual');
      const out = document.getElementById('diff-resultado');
      btnDiff.disabled = true;
      st.style.color = '#57534e';
      st.textContent = '🔄 Capturando estado do PJE-Calc (~15s)…';
      try {{
        const r = await fetch('/api/correcao_manual_diff/' + SESSAO_ID, {{method:'POST'}});
        const d = await r.json();
        if (r.ok) {{
          const diff = d.diff || {{}};
          const parts = [];
          if (diff.verbas_adicionadas?.length) parts.push('<strong>Verbas adicionadas (' + diff.verbas_adicionadas.length + '):</strong><ul>' + diff.verbas_adicionadas.map(x => '<li><code>' + escapeHtml(x) + '</code></li>').join('') + '</ul>');
          if (diff.verbas_removidas?.length) parts.push('<strong>Verbas removidas (' + diff.verbas_removidas.length + '):</strong><ul>' + diff.verbas_removidas.map(x => '<li><code>' + escapeHtml(x) + '</code></li>').join('') + '</ul>');
          if (diff.reflexos_adicionados?.length) parts.push('<strong>Reflexos ativados (' + diff.reflexos_adicionados.length + '):</strong> ' + diff.reflexos_adicionados.map(escapeHtml).join(', '));
          if (diff.reflexos_removidos?.length) parts.push('<strong>Reflexos desativados (' + diff.reflexos_removidos.length + '):</strong> ' + diff.reflexos_removidos.map(escapeHtml).join(', '));
          if (diff.valor_total_antes !== diff.valor_total_depois) parts.push('<strong>Total:</strong> ' + escapeHtml(diff.valor_total_antes||'-') + ' → ' + escapeHtml(diff.valor_total_depois||'-'));
          out.innerHTML = parts.length ? parts.join('<br>') : '<em>Nenhuma alteração detectada na listagem.</em>';
          st.textContent = '✓ ' + (d.msg || 'Capturado.');
          st.style.color = '#15803d';
        }} else {{
          st.textContent = 'Erro: ' + (d.detail || r.status);
          st.style.color = '#b91c1c';
          btnDiff.disabled = false;
        }}
      }} catch (e) {{
        st.textContent = 'Erro de rede: ' + e.message;
        st.style.color = '#b91c1c';
        btnDiff.disabled = false;
      }}
    }});
  }}
  document.getElementById('btn-salvar-correcao-manual').addEventListener('click', async () => {{
    const ta = document.getElementById('textarea-correcao-manual');
    const st = document.getElementById('status-correcao-manual');
    const btn = document.getElementById('btn-salvar-correcao-manual');
    const desc = (ta.value||'').trim();
    if (desc.length < 10) {{ st.textContent='Descrição muito curta (mínimo 10 caracteres).'; st.style.color='#b91c1c'; return; }}
    btn.disabled=true; st.style.color='#57534e'; st.textContent='Enviando ao Learning Engine…';
    try {{
      const r = await fetch('/api/correcao_manual/' + SESSAO_ID, {{method:'POST', headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{descricao: desc}})}});
      const d = await r.json();
      if (r.ok) {{ st.textContent = '✓ ' + (d.msg || 'Correções registradas.'); st.style.color='#15803d'; ta.disabled=true; }}
      else {{ st.textContent = 'Erro: ' + (d.detail || r.status); st.style.color='#b91c1c'; btn.disabled=false; }}
    }} catch(e) {{ st.textContent='Erro de rede: '+e.message; st.style.color='#b91c1c'; btn.disabled=false; }}
  }});

  // ─── Upload manual de PJC (após correção manual no PJE-Calc) ────────
  const btnUpload = document.getElementById('btn-upload-pjc');
  btnUpload.addEventListener('click', async () => {{
    const inp = document.getElementById('input-pjc');
    const st = document.getElementById('status-upload-pjc');
    if (!inp.files || inp.files.length === 0) {{
      st.textContent = 'Selecione um arquivo .PJC primeiro.';
      st.style.color = '#b91c1c';
      return;
    }}
    const file = inp.files[0];
    if (file.size > 50 * 1024 * 1024) {{
      st.textContent = 'Arquivo muito grande (>50MB).';
      st.style.color = '#b91c1c';
      return;
    }}
    btnUpload.disabled = true;
    st.style.color = '#57534e';
    st.textContent = '⬆ Enviando ' + file.name + ' (' + Math.round(file.size/1024) + ' KB)…';
    try {{
      const fd = new FormData();
      fd.append('pjc', file);
      const r = await fetch('/api/upload-pjc/' + SESSAO_ID, {{method:'POST', body: fd}});
      const d = await r.json();
      if (r.ok) {{
        st.innerHTML = '✓ PJC anexado e validado. <a href="' + d.download + '">Baixar</a> · ' +
                       (d.tamanho_bytes ? Math.round(d.tamanho_bytes/1024) + ' KB' : '');
        st.style.color = '#15803d';
        inp.disabled = true;
        // Atualizar área de download principal
        if (downloadArea) {{
          downloadArea.innerHTML = '<a class="download-pjc" href="' + d.download + '">⬇ Baixar .PJC (anexado manualmente)</a>';
        }}
      }} else {{
        let msg = '';
        if (typeof d.detail === 'string') msg = d.detail;
        else if (d.detail && d.detail.msg) msg = d.detail.msg;
        else msg = JSON.stringify(d.detail || d).slice(0, 200);
        st.textContent = '❌ ' + msg;
        st.style.color = '#b91c1c';
        btnUpload.disabled = false;
      }}
    }} catch (e) {{
      st.textContent = 'Erro de rede: ' + e.message;
      st.style.color = '#b91c1c';
      btnUpload.disabled = false;
    }}
  }});
}}
</script>
</body></html>"""
    return HTMLResponse(html)


@router_v2.get("/previa/v2/{sessao_id}", response_class=HTMLResponse)
async def previa_v2_view(sessao_id: str, request: Request):
    """Renderiza template previa_v2.html com os dados da sessão."""
    data = _load_previa(sessao_id)
    if not data:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")

    # Starlette ≥ 0.27: assinatura nova (request, name, context).
    # A antiga (name, {"request": ...}) causa "unhashable type: 'dict'".
    return templates.TemplateResponse(
        request,
        "previa_v2.html",
        {
            "sessao_id": sessao_id,
            "previa_json": data,
        },
    )


# ─── PATCH /api/previa/v2/{sessao_id}/salvar ───────────────────────────────


@router_v2.patch("/api/previa/v2/{sessao_id}/salvar")
async def salvar_campos(sessao_id: str, payload: dict):
    """Auto-save de campos editados na UI da prévia.

    Body: prévia completa atualizada (substitui no storage).
    """
    if not _load_previa(sessao_id):
        raise HTTPException(status_code=404, detail="Sessão não encontrada")

    _save_previa(sessao_id, payload)
    return {"status": "saved"}


# ─── GET /api/previa/v2/{sessao_id}/validar ────────────────────────────────


@router_v2.get("/api/atividades-economicas")
async def atividades_economicas():
    """Descrições da tabela de atividades do PJE-Calc (opções do campo
    "Atividade Econômica" da prévia)."""
    from modules.consulta_reclamada import _atividades
    return sorted({item["descricao"] for itens in _atividades().values() for item in itens})


@router_v2.get("/api/progresso/v2/{sessao_id}")
async def progresso_automacao_v2(sessao_id: str):
    """Andamento da automação: {pct 0–100, etapa, estado}. Alimenta a barra da
    página do cálculo; o conector usa a mesma função (pjecalc_acompanhar)."""
    if not _load_previa(sessao_id):
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    from modules.progresso_automacao import progresso_da_sessao
    return progresso_da_sessao(sessao_id)


@router_v2.get("/api/previa/v2/{sessao_id}/validar")
async def validar_previa(sessao_id: str):
    """Roda validação Pydantic e retorna erros estruturados."""
    data = _load_previa(sessao_id)
    if not data:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")

    try:
        previa = PreviaCalculoV2.model_validate(data)
        return {
            "valida": previa.meta.validacao.completude == "OK",
            "completude": previa.meta.validacao.completude,
            "campos_faltantes": previa.meta.validacao.campos_faltantes,
            "avisos": previa.meta.validacao.avisos,
        }
    except Exception as e:
        return {
            "valida": False,
            "completude": "ERRO",
            "erro_pydantic": str(e),
            "campos_faltantes": [],
            "avisos": [],
        }


# ─── POST /api/previa/v2/{sessao_id}/confirmar ────────────────────────────


def _limpar_cartao_ponto_vazio(payload: dict) -> dict:
    """Se cartao_de_ponto for um dict sem dados úteis (sem datas, sem jornada,
    sem escala e sem overrides), descarta para None.

    Causa raiz: a UI da prévia v2 inicializa cartao_de_ponto como
    {preenchimento: 'LIVRE'} no boot, mesmo quando o JSON original tinha null.
    Ao confirmar, Pydantic exige data_inicial/data_final → erro 422.
    Esta limpeza idempotente desfaz o objeto vazio antes de validar.
    """
    cp = payload.get("cartao_de_ponto")
    if not isinstance(cp, dict):
        return payload
    # Indicadores de que o usuário realmente preencheu cartão de ponto
    tem_datas = bool(cp.get("data_inicial")) or bool(cp.get("data_final"))
    prog = cp.get("programacao_semanal") or {}
    tem_programacao = isinstance(prog, dict) and any(
        (d or {}).get("turnos") for d in prog.values() if isinstance(d, dict)
    )
    esc = cp.get("escala")
    tem_escala = isinstance(esc, dict) and (
        bool(esc.get("inicio")) or bool(esc.get("jornadas"))
    )
    tem_overrides = bool(cp.get("ocorrencias_override"))
    if not (tem_datas or tem_programacao or tem_escala or tem_overrides):
        payload["cartao_de_ponto"] = None
    return payload


@router_v2.post("/api/previa/v2/{sessao_id}/confirmar")
async def confirmar_previa(sessao_id: str, payload: dict):
    """Confirma prévia + valida + libera para automação.

    Em sucesso, salva e marca como pronta para automação.
    Em erro, retorna 422 com lista de pendências.
    """
    return confirmar_previa_dados(sessao_id, payload)


def confirmar_previa_dados(sessao_id: str, payload: dict) -> dict:
    """Confirmação da prévia — a mesma para o botão do site e para o conector
    MCP (pjecalc_confirmar_previa). Levanta HTTPException 422 se inválida."""
    # CRÍTICO (22/05/2026): aplicar normalize_v2_json AQUI também — não só em
    # /processar/v2. Sem isso, edições do usuário ou re-submissões podem
    # introduzir inconsistências que o JSF rejeita (ex.: prescricao_quinquenal
    # marcada quando período <5 anos, causando erro de save Fase 2 e
    # propagando falhas para todas as fases subsequentes).
    from modules.json_normalizer import normalize_v2_json
    payload = normalize_v2_json(payload, sentenca_texto=texto_sentenca_da_sessao(sessao_id))
    payload = _limpar_cartao_ponto_vazio(payload)
    try:
        previa = PreviaCalculoV2.model_validate(payload)
    except Exception as e:
        # #80-AE: erro humanizado — o que deu errado + como corrigir (por verba).
        from modules.erro_previa_humanizer import humanizar_validation_error
        raise HTTPException(
            status_code=422,
            detail={"humanizado": humanizar_validation_error(e, payload),
                    "mensagem": f"Validação Pydantic falhou: {e}"},
        )

    if previa.meta.validacao.completude != "OK":
        from modules.erro_previa_humanizer import humanizar_incompleta
        raise HTTPException(
            status_code=422,
            detail={
                "completude": previa.meta.validacao.completude,
                "campos_faltantes": previa.meta.validacao.campos_faltantes,
                "avisos": previa.meta.validacao.avisos,
                "humanizado": humanizar_incompleta(
                    previa.meta.validacao.campos_faltantes,
                    previa.meta.validacao.avisos),
            },
        )

    # Salvar como confirmada
    data = previa.model_dump()
    data["meta"]["confirmada"] = True
    # hora da confirmação: o andamento compara com o fim da última execução
    data["meta"]["confirmada_ts"] = _time_v2.time()
    _save_previa(sessao_id, data)

    # Criar/atualizar registro no DB para que marcar_exportado funcione ao final
    # da automação. Com o registro na GERAÇÃO (#80-AI), aqui geralmente já
    # existe — atualiza status/dados/confirmado_em.
    registrar_calculo_db(sessao_id, data, status="confirmado", confirmar=True)

    # Aprendizado em todas as etapas: o que o revisor corrigiu no resumo e
    # editou na prévia vira regra (background, best-effort; não roda em teste
    # — faria chamada real à API).
    if not _os_v2.environ.get("PYTEST_CURRENT_TEST"):
        try:
            import threading
            from learning.revisao_aprendizado import aprender_da_revisao_em_background
            threading.Thread(target=aprender_da_revisao_em_background,
                             args=(sessao_id,), daemon=True).start()
        except Exception as _e_apr:  # noqa: BLE001
            logger.warning("aprendizado da revisão não iniciado: %s", _e_apr)

    return {
        "status": "confirmada",
        "sessao_id": sessao_id,
        "redirect_url": f"/instrucoes/v2/{sessao_id}",
        "sse_url": f"/api/executar/v2/{sessao_id}",
    }


# ─── Generator que roda PlaywrightAutomatorV2 e yields logs ───────────────


def ja_houve_execucao_v2(sessao_id: str) -> bool:
    """#80-DW: já existe log persistido de automação desta sessão?

    O arquivo <store>/logs/<sessao>_automation.log nasce na PRIMEIRA linha de
    cada run (ver executar_v2_como_generator). Sem runner em memória e sem PJC
    no DB, a existência do log significa execução INTERROMPIDA — o endpoint
    SSE não a retoma sozinho; exige ▶ Re-executar (?rerun=1).
    """
    try:
        if _STORE_DIR is None:
            return False
        return (Path(_STORE_DIR) / "logs" / f"{sessao_id}_automation.log").exists()
    except Exception:
        return False


class AutomacaoInterrompida(BaseException):
    """Parada pedida pelo usuário. Herda de BaseException de propósito: os
    `except Exception` do bot (retries, recoveries) não a engolem."""


# sessao_id → evento de parada da execução em curso
_PARADAS: dict = {}


def solicitar_parada(sessao_id: str) -> bool:
    """Pede a parada da execução v2 em curso. O bot encerra (e fecha o
    navegador) na próxima linha de log. Devolve False se não há execução."""
    ev = _PARADAS.get(sessao_id)
    if ev is None:
        return False
    ev.set()
    return True


def executar_v2_como_generator(sessao_id: str):
    """Generator que roda a automação v2 e yields cada linha de log.

    Compatível com a infra `_AutomacaoRunner` do webapp.py: cada `yield`
    produz uma linha de log que vai para SSE.
    """
    import queue
    import threading
    import traceback

    data = _load_previa(sessao_id)
    if not data:
        yield f"ERRO: sessão {sessao_id} não encontrada"
        return
    _previa_gravada = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)

    # #80-X (proc. 0001876-87, 30/06/2026): a re-execução validava o JSON
    # CRU, sem o normalize/limpeza que a confirmação aplica (linhas 518-519).
    # Se o JSON salvo tiver cartao_de_ponto = {ocorrencias_override: []} (objeto
    # vazio que a UI da prévia inicializa no boot), Pydantic exige
    # data_inicial/data_final → "validação Pydantic falhou" e a automação nem
    # inicia. Aplicar a MESMA limpeza/normalização aqui garante que a execução
    # valide exatamente como a confirmação — re-execuções sempre coerentes.
    try:
        from modules.json_normalizer import normalize_v2_json
        data = normalize_v2_json(data, sentenca_texto=texto_sentenca_da_sessao(sessao_id))
    except Exception as _e:
        yield f"  ⚠ normalize_v2_json (não-fatal): {_e}"
    data = _limpar_cartao_ponto_vazio(data)

    # Validar antes de iniciar
    try:
        previa = PreviaCalculoV2.model_validate(data)
    except Exception as e:
        # #80-AE: explicitar o que deu errado + como corrigir (por verba), em
        # vez de despejar o erro Pydantic cru no log SSE.
        from modules.erro_previa_humanizer import humanizar_validation_error
        h = humanizar_validation_error(e, data)
        yield f"❌ {h['titulo']}:"
        for it in h["erros"]:
            _ent = it.get("entidade") or "Prévia"
            yield f"  • {_ent}: {it.get('o_que', '')}"
            yield f"    → Como corrigir: {it.get('como_corrigir', '')}"
        yield "  ℹ Abra a prévia, corrija os itens acima e confirme novamente."
        return

    # A prévia GRAVADA acompanha o que a execução aplica (19/12/2026, 0001713-73):
    # regra nova do normalizer valia só em memória — a tela e a análise do
    # aprendizado seguiam mostrando o histórico e o multiplicador antigos.
    try:
        if json.dumps(data, ensure_ascii=False, sort_keys=True, default=str) != _previa_gravada:
            _save_previa(sessao_id, data)
            yield "  ℹ Prévia gravada atualizada com as regras atuais do sistema (é o que esta execução aplica)."
    except Exception as _e:  # noqa: BLE001
        yield f"  ⚠ prévia gravada não atualizada (não-fatal): {_e}"

    if previa.meta.validacao.completude != "OK":
        from modules.erro_previa_humanizer import humanizar_incompleta
        h = humanizar_incompleta(previa.meta.validacao.campos_faltantes,
                                 previa.meta.validacao.avisos)
        yield f"❌ {h['titulo']}:"
        for it in h["erros"][:20]:
            yield f"  • {it.get('o_que', '')}"
            yield f"    → {it.get('como_corrigir', '')}"
        yield "  ℹ Abra a prévia, preencha as pendências acima e confirme novamente."
        return

    # Importar o automator v2
    try:
        from modules.playwright_v2 import PlaywrightAutomatorV2
    except Exception as e:
        yield f"ERRO: PlaywrightAutomatorV2 indisponível: {e}"
        return

    # Queue para passar logs do thread do bot para o generator
    log_q: queue.Queue = queue.Queue()
    SENTINEL = object()
    pjc_path_holder: dict = {}

    # "Parar" (07/12/2026): fechar o generator não alcança a thread do bot —
    # ela seguia viva e mexia no mesmo cálculo junto com a reexecução. O bot
    # é interrompido de dentro, na própria thread, pela função de log.
    parar = threading.Event()
    _PARADAS[sessao_id] = parar

    def log_fn(msg: str) -> None:
        if parar.is_set():
            raise AutomacaoInterrompida()
        log_q.put(msg)

    def _executar_bot() -> None:
        try:
            if parar.is_set():
                raise AutomacaoInterrompida()
            with PlaywrightAutomatorV2(previa, log_fn=log_fn, sessao_id=sessao_id) as bot:
                pjc = bot.run()
                pjc_path_holder["pjc"] = pjc
                if pjc:
                    log_q.put(f"PJC_GERADO:{pjc}")
                # #80-CB: persistir o relatório de fidelidade prévia↔PJC p/ a
                # página do processo exibir o que falta p/ 100% (guia da
                # correção manual do usuário).
                try:
                    _fid = getattr(bot, "_fidelidade_resultado", None)
                    if isinstance(_fid, dict):
                        import json as _json_fid
                        from datetime import datetime as _dt_fid
                        _fid_out = dict(_fid)
                        # Conferência prévia × PJC COM VALORES (11/12/2026):
                        # devido/pago por competência, incidências, base do
                        # FGTS, honorários e custas — esperado × encontrado.
                        # READ-ONLY; lê o .PJC gravado, não toca o bot.
                        try:
                            from modules import pjc_leitura as _pl
                            if pjc:
                                _cv = _pl.conferir_valores(
                                    _load_previa(sessao_id) or {}, _pl.resumo(_cofre_bytes(pjc)))
                                _fid_out["conferencia_valores"] = _cv
                                if _cv["pendencias"]:
                                    log_q.put(f"  ⚠ CONFERÊNCIA DE VALORES prévia × PJC: "
                                              f"{len(_cv['pendencias'])} divergência(s)")
                                    for _pd in _cv["pendencias"][:25]:
                                        log_q.put(
                                            f"    • {_pd['item']}"
                                            + (f" {_pd['competencia']}" if _pd.get("competencia") else "")
                                            + f" — {_pd['campo']}: esperado {_pd['esperado']} × "
                                            f"encontrado {_pd['encontrado']}")
                                else:
                                    log_q.put("  ✓ Conferência de valores prévia × PJC: sem divergência")
                        except Exception as _e_cv:
                            log_q.put(f"  ⚠ Conferência de valores não realizada: {_e_cv}")
                        # Limitação aos valores da inicial: o fator só existe
                        # depois da liquidação; a redução é gravada na PRÉVIA e
                        # a reexecução (clique do usuário) a lança.
                        try:
                            from modules import limitacao_inicial as _lim
                            _pv = _load_previa(sessao_id) or {}
                            _res = _lim.calcular(_pv, _cofre_bytes(pjc)) if pjc else None
                            if _res:
                                _feitas = _lim.aplicar_na_previa(_pv, _res)
                                if _feitas:
                                    _save_previa(sessao_id, _pv)
                                    log_q.put("  🛑 LIMITAÇÃO À INICIAL: " + "; ".join(_feitas)
                                              + " — a prévia foi ajustada; REEXECUTE para lançar a redução")
                                else:
                                    log_q.put("  ✓ Limitação à inicial conferida: nenhuma parcela passa do valor pedido")
                                for _av in _res.get("avisos", []):
                                    log_q.put(f"  ⚠ Limitação à inicial: {_av}")
                                _res["reducoes"] = _feitas
                                _fid_out["limitacao_inicial"] = _res
                        except Exception as _e_lim:
                            log_q.put(f"  ⚠ Limitação à inicial não conferida: {_e_lim}")
                        # Honorários sem as multas na base (20/12/2026): o
                        # PJE-Calc soma as multas devidas ao reclamante na base
                        # "Bruto"; a alíquota que as neutraliza só existe
                        # depois da liquidação — vai para a PRÉVIA e a
                        # reexecução a lança.
                        try:
                            from modules import honorarios_sem_multa as _hsm
                            from modules import pjc_leitura as _pl2
                            _pv = _load_previa(sessao_id) or {}
                            _rh = _hsm.calcular(_pv, _pl2.resumo(_cofre_bytes(pjc))) if pjc else None
                            if _rh:
                                _fh = _hsm.aplicar_na_previa(_pv, _rh)
                                if _fh:
                                    _save_previa(sessao_id, _pv)
                                    log_q.put("  🛑 HONORÁRIOS SEM AS MULTAS NA BASE: " + "; ".join(_fh)
                                              + " — a prévia foi ajustada; REEXECUTE para lançar a alíquota")
                                else:
                                    for _l in _rh.get("linhas", []):
                                        log_q.put(f"  ✓ Honorário do {_l['devedor'].lower()} sem as multas na base: "
                                                  f"alíquota {_l['aliquota_no_pjc_pct']}% = R$ {_l['valor_com_aliquota_arredondada']:.2f} "
                                                  f"(exato R$ {_l['valor_exato']:.2f}; diferença R$ {_l['diferenca']:.2f}, "
                                                  f"a alíquota do PJE-Calc tem 2 casas)")
                                for _av in _rh.get("avisos", []):
                                    log_q.put(f"  ⚠ Honorários sem as multas na base: {_av}")
                                _rh["ajustes"] = _fh
                                _fid_out["honorarios_sem_multa"] = _rh
                        except Exception as _e_hsm:
                            log_q.put(f"  ⚠ Honorários sem as multas na base não conferidos: {_e_hsm}")
                        # Tabelas de índices paradas (20/12/2026): o relatório
                        # diz a última taxa de cada índice; se ficou para trás
                        # da liquidação, a correção e os juros saem a menor.
                        try:
                            _pdf = Path(pjc).with_suffix(".pdf") if pjc else None
                            if _pdf is not None and _pdf.exists():
                                from modules import pjc_leitura as _pl3
                                _tx = _pl3.taxas_do_relatorio(_pl3.texto_do_pdf(_pdf))
                                if _tx:
                                    _fid_out["indices"] = _tx
                                    if _tx.get("desatualizado"):
                                        log_q.put("  ⚠ ÍNDICES: " + _tx["aviso"])
                        except Exception as _e_tx:
                            log_q.put(f"  ⚠ Conferência das tabelas de índices não realizada: {_e_tx}")
                        _fid_out["pjc"] = str(pjc) if pjc else None
                        _fid_out["quando"] = _dt_fid.now().isoformat(timespec="seconds")
                        from modules import cofre_sessao as _cofre_fid
                        _cofre_fid.grava(_STORE_DIR / f"{sessao_id}.fidelidade.json", sessao_id,
                                         _json_fid.dumps(_fid_out, ensure_ascii=False, indent=1))
                except Exception as _e_fid:
                    log_q.put(f"  ⚠ #80-CB persistência da fidelidade: {_e_fid}")
        except AutomacaoInterrompida:
            log_q.put("⏹ Automação interrompida pelo usuário.")
        except Exception as e:
            log_q.put(f"ERRO na automação v2: {e}")
            log_q.put(traceback.format_exc())
        finally:
            log_q.put(SENTINEL)

    t = threading.Thread(target=_executar_bot, daemon=True)
    t.start()

    # ⚠ Log persistido (fix proc. 0000183-68.2025 10/06/2026): sem arquivo, o diagnóstico
    # pós-falha fica inferencial (o SSE só existe no stream do browser).
    # Grava cada linha em <store>/logs/<sessao_id>_automation.log.
    _log_file = None
    try:
        _logs_dir = _STORE_DIR / "logs"
        _logs_dir.mkdir(parents=True, exist_ok=True)
        _log_file = open(_logs_dir / f"{sessao_id}_automation.log", "a", encoding="utf-8")
        from datetime import datetime as _dt_log
        from modules import cofre_sessao as _cofre_log
        # cálculo sob sigilo: o registro traz partes, verbas e valores; cada linha vai cifrada
        _cifra_log = _cofre_log.ativa(sessao_id)
        _log_file.write("\n" + (_cofre_log.fecha_linha(sessao_id, f"===== RUN {_dt_log.now().isoformat()} =====")
                                if _cifra_log else f"===== RUN {_dt_log.now().isoformat()} =====") + "\n")
    except Exception:
        _log_file = None

    def _persist(linha: str) -> None:
        if _log_file is not None:
            try:
                if _cifra_log:
                    linha = "\n".join(_cofre_log.fecha_linha(sessao_id, l) for l in linha.split("\n"))
                _log_file.write(linha + "\n")
                _log_file.flush()
            except Exception:
                pass

    try:
        for _hdr in (
            f"══ Automação v2 iniciada para sessão {sessao_id} ══",
            f"  Processo: {previa.processo.numero_processo}",
            f"  Reclamante: {previa.processo.reclamante.nome}",
            f"  Verbas: {len(previa.verbas_principais)} principais + "
            f"{sum(len(v.reflexos) for v in previa.verbas_principais)} reflexos",
        ):
            _persist(_hdr)
            yield _hdr

        # Drenar a queue
        while True:
            try:
                item = log_q.get(timeout=15)
            except queue.Empty:
                yield "⏳ Processando…"
                continue
            if item is SENTINEL:
                break
            _persist(str(item))
            yield item

        _persist("[FIM DA EXECUÇÃO]")
        yield "[FIM DA EXECUÇÃO]"
    finally:
        # generator abandonado antes do fim: o bot não pode seguir sozinho
        parar.set()
        if _PARADAS.get(sessao_id) is parar:
            _PARADAS.pop(sessao_id, None)
        if _log_file is not None:
            try:
                _log_file.close()
            except Exception:
                pass


# ─── Helper: converter prévia v2 → v1 (compat com automação atual) ────────


def previa_v2_para_v1(previa_v2_dict: dict) -> dict:
    """Conversão lossy de schema v2 para v1 (legado).

    Útil enquanto a automação (módulo playwright_pjecalc.py) ainda consome
    formato v1. Após Fase 5, esta função será removida.
    """
    p = previa_v2_dict
    pc = p.get("parametros_calculo", {})
    proc = p.get("processo", {})

    return {
        "processo": {
            "numero": proc.get("numero_processo"),
            "reclamante": proc.get("reclamante", {}).get("nome"),
            "reclamado": proc.get("reclamado", {}).get("nome"),
            "estado": pc.get("estado_uf"),
            "municipio": pc.get("municipio"),
        },
        "contrato": {
            "admissao": pc.get("data_admissao"),
            "demissao": pc.get("data_demissao"),
            "ajuizamento": pc.get("data_ajuizamento"),
            "data_inicio_calculo": pc.get("data_inicio_calculo"),
            "data_termino_calculo": pc.get("data_termino_calculo"),
            "maior_remuneracao": pc.get("valor_maior_remuneracao_brl"),
            "ultima_remuneracao": pc.get("valor_ultima_remuneracao_brl"),
        },
        "verbas": p.get("verbas_principais", []),
        "historico_salarial": p.get("historico_salarial", []),
        "fgts": p.get("fgts", {}),
        "contribuicao_social": p.get("contribuicao_social", {}),
        "imposto_renda": p.get("imposto_de_renda", {}),
        "honorarios": p.get("honorarios", []),
        "custas_judiciais": p.get("custas_judiciais", {}),
        "correcao_juros": p.get("correcao_juros_multa", {}),
        # ... adapte conforme necessidade
    }
