"""Exclusão do cálculo de dentro do PJE-Calc: só o que a sessão criou, conferido antes e depois."""
import http.server
import json
import threading
import time
import urllib.parse

import pytest

from modules import encerramento as E
from modules import exclusao_pjecalc as X
from tests.test_cofre_sessao import loja  # noqa: F401
from tests.test_encerramento import _monta
from tests.test_partes_pje import NUM, cen  # noqa: F401
from tests.test_webapp_mcp import amb  # noqa: F401

OUTRO = "0000007-77.2026.5.07.0003"

_PRINCIPAL = """<html><body><ul style="display:none"><li id="li_calculo_buscar"><a href="/pjecalc/pages/buscar.jsf">Buscar</a></li></ul></body></html>"""
_BUSCAR = """<html><body><form id="formulario" onsubmit="return false">
<input id="formulario:numeroProcessoBusca"><input id="formulario:digitoProcessoBusca"><input id="formulario:anoProcessoBusca">
<input id="formulario:regiaoBusca"><input id="formulario:varaProcessoBusca">
<input type="button" id="formulario:buscar" value="Buscar" onclick="busca()">
<table id="formulario:listagem"><thead><tr><th>Ações</th><th>Processo</th><th>Cálculo</th></tr></thead><tbody id="formulario:listagem:tb"></tbody></table>
</form><script>
async function busca() {
  const n = document.getElementById('formulario:numeroProcessoBusca').value;
  const l = await (await fetch('/estado')).json();
  document.getElementById('formulario:listagem:tb').innerHTML = l.filter(c => c.processo.startsWith(n)).map(c =>
    `<tr><td><a class="linkSelecionar" href="/pjecalc/pages/calculo.jsf?conversationId=5&id=${c.id}"></a><a class="linkCopy" href="#"></a></td><td>${c.processo}</td><td>${c.id}</td></tr>`).join('');
}
</script></body></html>"""
_CALCULO = """<html><body><form id="formulario">
<input id="formulario:numero" value="%(numero)s"><input id="formulario:digito" value="%(digito)s"><input id="formulario:ano" value="%(ano)s">
</form><ul style="display:none"><li id="li_operacoes_excluir"><a href="#" onclick="document.getElementById('popup_ok').style.display='block';return false">Excluir</a></li></ul>
<input type="button" id="popup_ok" value="OK" style="display:none" onclick="fetch('/excluir?id=%(id)s').then(() => location.href='/pjecalc/pages/principal.jsf')">
</body></html>"""


class _Site:
    def __init__(self, calculos, mostra=None):
        self.calculos, self.mostra = calculos, mostra or {}
        site = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                if u.path == "/estado":
                    corpo, tipo = json.dumps(site.calculos), "application/json"
                elif u.path == "/excluir":
                    site.calculos[:] = [c for c in site.calculos if c["id"] != q["id"][0]]
                    corpo, tipo = "ok", "text/plain"
                elif u.path.endswith("principal.jsf"):
                    corpo, tipo = _PRINCIPAL, "text/html"
                elif u.path.endswith("buscar.jsf"):
                    corpo, tipo = _BUSCAR, "text/html"
                else:
                    i = q["id"][0]
                    proc = site.mostra.get(i) or next(c["processo"] for c in site.calculos if c["id"] == i)
                    p = proc.replace("-", ".").split(".")
                    corpo, tipo = _CALCULO % {"numero": p[0], "digito": p[1], "ano": p[2], "id": i}, "text/html"
                b = corpo.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", tipo + "; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/pjecalc"

    def ids(self):
        return [c["id"] for c in self.calculos]


@pytest.fixture
def site():
    sites = []

    def faz(calculos, mostra=None):
        s = _Site(calculos, mostra)
        sites.append(s)
        return s
    yield faz
    for s in sites:
        s.srv.shutdown()


def test_numeros_do_registro():
    t = "x\n  ✓ NÚMERO DO CÁLCULO: 976\nCálculo: 12\n  ✓ NÚMERO DO CÁLCULO: 980\n  ✓ NÚMERO DO CÁLCULO: 976\n"
    assert X.numeros_do_registro(t) == ["976", "980"]
    assert X.numeros_do_registro("") == []


def test_exclui_so_o_calculo_da_sessao(site):
    s = site([{"id": "41", "processo": NUM}, {"id": "42", "processo": NUM}, {"id": "43", "processo": OUTRO}])
    r = X.excluir(NUM, ["42", "99"], pjecalc_url=s.url)
    assert r == {"excluidos": ["42"], "ausentes": ["99"], "falhas": {}}
    assert s.ids() == ["41", "43"]                       # o outro cálculo do mesmo processo ficou


def test_processo_diferente_ao_abrir_nao_exclui(site):
    s = site([{"id": "42", "processo": NUM}], mostra={"42": OUTRO})
    r = X.excluir(NUM, ["42"], pjecalc_url=s.url)
    assert "outro processo" in r["falhas"]["42"] and s.ids() == ["42"]


def test_mesmo_numero_em_outro_processo_nao_e_tocado(site):
    s = site([{"id": "42", "processo": OUTRO}])
    assert X.excluir(NUM, ["42"], pjecalc_url=s.url)["ausentes"] == ["42"]
    assert s.ids() == ["42"]


def test_dez_linhas_sem_o_calculo_e_falha_nao_ausencia(site):
    s = site([{"id": str(i), "processo": NUM} for i in range(10)])
    assert "primeira página" in X.excluir(NUM, ["42"], pjecalc_url=s.url)["falhas"]["42"]
    with pytest.raises(ValueError):
        X.excluir("123", ["42"], pjecalc_url=s.url)


def _espera_fim(sid):
    for _ in range(100):
        if not X.em_curso(sid):
            return
        time.sleep(0.05)
    raise AssertionError("exclusão não terminou")


def _com_numero(cen, tmp, *nums):
    from modules import cofre_sessao as C
    log = tmp / "previa" / "logs" / f"{cen.sid}_automation.log"
    with log.open("a", encoding="utf-8") as f:
        for n in nums:
            f.write(C.fecha_linha(cen.sid, f"  ✓ NÚMERO DO CÁLCULO: {n}") + "\n")


def test_encerramento_agenda_a_exclusao_e_guarda_o_resultado(cen, loja, monkeypatch):
    W2, WE, tmp = loja
    _monta(cen, W2, WE, tmp)
    _com_numero(cen, tmp, "976", "980")
    pedidos = []

    def falso(processo, numeros, **k):
        pedidos.append((processo, numeros))
        return {"excluidos": ["976"], "ausentes": [], "falhas": {"980": "continua na busca depois de Excluir"}}
    monkeypatch.setattr(X, "excluir", falso)
    txt, erro = cen.usa("pjecalc_encerrar_sigiloso", sessao=cen.sid, baixei_os_arquivos=True, confirmado_pelo_usuario=True)
    assert not erro and "Cálculo encerrado" in txt
    _espera_fim(cen.sid)
    assert pedidos == [(NUM, ["976", "980"])]
    e = X.estado(cen.sid)
    assert e["estado"] == "falhou" and e["excluidos"] == ["976"]
    import webapp
    assert X.SESSAO_FILA not in webapp._fila_exec and not webapp._automacao_global_lock

    # chamada repetida: tenta de novo só o que faltou
    monkeypatch.setattr(X, "excluir", lambda p, n, **k: pedidos.append((p, n)) or {"excluidos": n, "ausentes": [], "falhas": {}})
    txt, erro = cen.usa("pjecalc_encerrar_sigiloso", sessao=cen.sid, baixei_os_arquivos=True, confirmado_pelo_usuario=True)
    assert not erro and "já estava encerrado" in txt
    assert "FALHOU" in txt and "continua na busca depois de Excluir" in txt and "Nova tentativa" in txt
    _espera_fim(cen.sid)
    assert pedidos[-1] == (NUM, ["980"]) and X.estado(cen.sid)["estado"] == "excluido"
    txt, _ = cen.usa("pjecalc_encerrar_sigiloso", sessao=cen.sid, baixei_os_arquivos=True, confirmado_pelo_usuario=True)
    assert "também foi excluído de dentro do PJE-Calc" in txt and len(pedidos) == 2
    # encerrado: as leituras dizem isso, e não que o arquivo "ainda não foi gerado"
    for ferramenta in ("pjecalc_resultado", "pjecalc_ler_pjc"):
        txt, erro = cen.usa(ferramenta, sessao=cen.sid)
        assert erro and "ENCERRADO" in txt, (ferramenta, txt)


def test_sem_numero_registrado_nada_e_excluido(cen, loja, monkeypatch):
    W2, WE, tmp = loja
    _monta(cen, W2, WE, tmp)
    monkeypatch.setattr(X, "excluir", lambda *a, **k: pytest.fail("não devia excluir"))
    E.encerrar(cen.sid)
    assert X.estado(cen.sid)["estado"] == "nada" and not X.em_curso(cen.sid)
    assert "Nada foi excluído" in X.frase(cen.sid)


def test_falha_do_navegador_fica_registrada(cen, loja, monkeypatch):
    W2, WE, tmp = loja
    _monta(cen, W2, WE, tmp)
    _com_numero(cen, tmp, "5")
    monkeypatch.setattr(X, "excluir", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("PJE-Calc fora do ar")))
    E.encerrar(cen.sid)
    _espera_fim(cen.sid)
    assert X.estado(cen.sid)["estado"] == "falhou" and "FALHOU" in X.frase(cen.sid)


def test_calculo_que_ja_nao_existe_e_dito_assim(cen, loja, monkeypatch):
    W2, WE, tmp = loja
    _monta(cen, W2, WE, tmp)
    _com_numero(cen, tmp, "5")
    monkeypatch.setattr(X, "excluir", lambda p, n, **k: {"excluidos": [], "ausentes": n, "falhas": {}})
    E.encerrar(cen.sid)
    _espera_fim(cen.sid)
    assert "já não existia" in X.frase(cen.sid)
