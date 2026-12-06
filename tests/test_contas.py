"""Fase 0 do conector MCP — contas, liberação pelo administrador e dados por dono."""
import importlib
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

SENHA_ADMIN = "senha-do-admin-123"
EXT = {"x-forwarded-for": "9.9.9.9"}   # força o caminho "externo" do middleware


@pytest.fixture
def amb(monkeypatch, tmp_path):
    monkeypatch.setenv("ACESSO_DIR", str(tmp_path))
    monkeypatch.delenv("APP_AUTH", raising=False)
    monkeypatch.setenv("APP_PASSWORD", SENHA_ADMIN)
    from infrastructure import database as D
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    D.Base.metadata.create_all(eng)
    monkeypatch.setattr(D.SessionLocal, "kw", {**D.SessionLocal.kw, "bind": eng})
    import modules.acesso as A
    A._falhas.clear(); A._dono_cache.clear()
    A._gravar(SENHA_ADMIN, provisoria=False)

    app = FastAPI()
    app.add_middleware(A.AcessoMiddleware)
    app.include_router(A.router_acesso)

    @app.get("/previa/v2/{sid}")
    def previa(sid: str):
        return {"sid": sid, "eu": A.usuario_atual()["id"]}

    @app.get("/api/logs/java")
    def logs():
        return {"ok": True}

    @app.get("/calculos")
    def calculos():
        db = D.SessionLocal()
        try:
            return [c.sessao_id for c in db.query(D.Calculo).all()]
        finally:
            db.close()

    return A, D, app


def _cliente(app):
    return TestClient(app, headers=EXT, follow_redirects=False)


def _cadastrar(app, email, senha="uma-senha-longa-1"):
    c = _cliente(app)
    r = c.post("/cadastro", data={"nome": "Fulano", "email": email,
                                  "senha": senha, "confirmar": senha})
    assert r.status_code == 200 and "Pedido registrado" in r.text
    return c, senha


def _entrar(c, email, senha):
    return c.post("/login", data={"usuario": email, "senha": senha})


def _admin(app):
    c = _cliente(app)
    assert c.post("/login", data={"senha": SENHA_ADMIN}).status_code == 303
    return c


def test_conta_nova_nasce_pendente_e_so_entra_depois_de_liberada(amb):
    A, D, app = amb
    c, senha = _cadastrar(app, "a@vara.jus.br")
    r = _entrar(c, "a@vara.jus.br", senha)
    assert r.status_code == 403 and "ainda não foi liberada" in r.text
    assert c.get("/previa/v2/" + str(uuid.uuid4())).status_code == 401

    adm = _admin(app)
    assert "a@vara.jus.br" in adm.get("/admin/usuarios").text
    assert A.contas_pendentes() == 1
    assert adm.post("/admin/usuarios/1/liberar").status_code == 303

    assert _entrar(c, "a@vara.jus.br", senha).status_code == 303
    assert c.get("/previa/v2/" + str(uuid.uuid4())).json()["eu"] == 1
    # bloquear derruba o acesso na hora
    adm.post("/admin/usuarios/1/bloquear")
    assert c.get("/previa/v2/" + str(uuid.uuid4())).status_code == 401


def test_senha_errada_e_conta_inexistente_dao_a_mesma_resposta(amb):
    A, D, app = amb
    c, _ = _cadastrar(app, "a@vara.jus.br")
    r1 = _entrar(c, "a@vara.jus.br", "errada-errada-1")
    r2 = _entrar(c, "ninguem@x.com", "errada-errada-1")
    assert r1.status_code == r2.status_code == 401
    # cadastro repetido não revela que o e-mail já existe
    r = c.post("/cadastro", data={"nome": "Outro", "email": "a@vara.jus.br",
                                  "senha": "outra-senha-longa", "confirmar": "outra-senha-longa"})
    assert "Pedido registrado" in r.text
    db = D.SessionLocal()
    assert db.query(D.Usuario).count() == 1 and db.query(D.Usuario).first().nome == "Fulano"
    db.close()


def test_cada_conta_so_alcanca_as_proprias_sessoes(amb):
    A, D, app = amb
    adm = _admin(app)
    ca, sa = _cadastrar(app, "a@vara.jus.br")
    cb, sb = _cadastrar(app, "b@vara.jus.br")
    adm.post("/admin/usuarios/1/liberar"); adm.post("/admin/usuarios/2/liberar")
    _entrar(ca, "a@vara.jus.br", sa); _entrar(cb, "b@vara.jus.br", sb)

    sid_a, sid_adm = str(uuid.uuid4()), str(uuid.uuid4())
    assert ca.get(f"/previa/v2/{sid_a}").status_code == 200      # quem abre primeiro é o dono
    assert cb.get(f"/previa/v2/{sid_a}").status_code == 404
    assert adm.get(f"/previa/v2/{sid_a}").status_code == 200     # administrador vê tudo
    assert adm.get(f"/previa/v2/{sid_adm}").status_code == 200
    assert ca.get(f"/previa/v2/{sid_adm}").status_code == 404
    assert A.sessoes_do_usuario(1) == {sid_a}
    # diagnósticos e aprendizado: só administrador
    assert ca.get("/api/logs/java").status_code == 403
    assert adm.get("/api/logs/java").status_code == 200
    assert ca.get("/admin/usuarios").status_code == 403
    # administrador promovido passa a ver
    adm.post("/admin/usuarios/2/admin")
    assert cb.get(f"/previa/v2/{sid_a}").status_code == 200


def test_consulta_de_calculos_e_filtrada_pelo_dono(amb):
    A, D, app = amb
    adm = _admin(app)
    ca, sa = _cadastrar(app, "a@vara.jus.br")
    adm.post("/admin/usuarios/1/liberar")
    _entrar(ca, "a@vara.jus.br", sa)
    sid_a, sid_adm = str(uuid.uuid4()), str(uuid.uuid4())
    db = D.SessionLocal()
    p = D.Processo(numero_processo="0000001-00.2026.5.07.0003")
    db.add(p); db.flush()
    db.add_all([D.Calculo(processo_id=p.id, sessao_id=sid_a),
                D.Calculo(processo_id=p.id, sessao_id=sid_adm)])
    db.commit(); db.close()
    A.registrar_dono(sid_a, 1); A.registrar_dono(sid_adm, 0)

    assert ca.get("/calculos").json() == [sid_a]
    assert sorted(adm.get("/calculos").json()) == sorted([sid_a, sid_adm])
    # fora de requisição (tarefa em background) não há restrição
    db = D.SessionLocal()
    assert db.query(D.Calculo).count() == 2
    db.close()


def test_migracao_atribui_o_que_existia_a_conta_principal(amb, tmp_path):
    A, D, app = amb
    sid = str(uuid.uuid4())
    db = D.SessionLocal()
    p = D.Processo(numero_processo="0000002-00.2026.5.07.0003")
    db.add(p); db.flush()
    db.add(D.Calculo(processo_id=p.id, sessao_id=sid)); db.commit(); db.close()
    assert A.migrar_donos_iniciais() >= 1
    assert A.dono_da_sessao(sid) == 0
    assert A.migrar_donos_iniciais() == 0          # só uma vez


def test_conta_comum_troca_a_propria_senha(amb):
    A, D, app = amb
    adm = _admin(app)
    c, senha = _cadastrar(app, "a@vara.jus.br")
    adm.post("/admin/usuarios/1/liberar")
    _entrar(c, "a@vara.jus.br", senha)
    r = c.post("/senha", data={"atual": senha, "nova": "nova-senha-longa-2",
                               "confirmar": "nova-senha-longa-2"})
    assert r.status_code == 303
    outro = _cliente(app)
    assert _entrar(outro, "a@vara.jus.br", senha).status_code == 401
    assert _entrar(outro, "a@vara.jus.br", "nova-senha-longa-2").status_code == 303
    # a senha da conta principal não mudou
    assert _cliente(app).post("/login", data={"senha": SENHA_ADMIN}).status_code == 303
