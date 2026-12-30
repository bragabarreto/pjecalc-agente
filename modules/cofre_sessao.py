"""Cifra em repouso dos dados do cálculo sob sigilo (fase 3, item 3.2).

Decisão do magistrado (30/12/2026): a chave fica no servidor, cifrada com um
segredo do próprio servidor — os cálculos reabrem sozinhos depois de um
reinício e não dependem de outra máquina.

  segredo do servidor  →  env SIGILO_CHAVE_MESTRA, ou o arquivo `.chave_sigilo`
                          ao lado dos dados (criado na primeira vez, modo 600)
  chave da sessão      →  uma por cálculo marcado, guardada cifrada pelo segredo
                          em `sessao_sigilo.chave`

O que isto protege: cópia do disco de dados ou do banco, sozinha, não se lê; e
apagar a chave da sessão (`esquecer`) torna irrecuperável tudo o que foi
cifrado com ela, onde quer que tenha ficado cópia. O que NÃO protege: quem
administra o servidor tem o segredo e abre os dados.

O dado cifrado traz a sessão no cabeçalho, de modo que a leitura não precisa
saber de quem é o arquivo, e o que não está cifrado é devolvido como está.
"""
from __future__ import annotations

import contextlib
import os
import tempfile
import threading
from pathlib import Path

MAGIA = b"SIGILO1:"
_MAGIA_TXT = MAGIA.decode()
_trava = threading.RLock()        # reentrante: criar a chave da sessão pede o segredo do servidor
_chaves: dict[str, bytes] = {}
_mestra_cache: list = []


class SemChave(RuntimeError):
    """O dado está cifrado e a chave da sessão não existe mais (cálculo encerrado)."""


def _arquivo_mestra() -> Path:
    from modules.webapp_v2 import _STORE_DIR
    return Path(os.environ.get("SIGILO_CHAVE_ARQUIVO") or (_STORE_DIR.parent / ".chave_sigilo"))


def _mestra():
    from cryptography.fernet import Fernet
    if _mestra_cache:
        return _mestra_cache[0]
    with _trava:
        if not _mestra_cache:
            k = (os.environ.get("SIGILO_CHAVE_MESTRA") or "").strip().encode()
            if not k:
                f = _arquivo_mestra()
                if not f.exists():
                    f.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(fd, "wb") as h:
                            h.write(Fernet.generate_key())
                    except FileExistsError:      # outro processo criou primeiro
                        pass
                k = f.read_bytes().strip()
            _mestra_cache.append(Fernet(k))
    return _mestra_cache[0]


def ativa(sessao_id: str) -> bool:
    if not sessao_id:
        return False
    # Sem engolir erro: se o banco falhar, é melhor a gravação falhar do que sair em claro
    # o dado de um cálculo marcado.
    from modules import sigilo_sessao
    try:
        return bool(sigilo_sessao.nivel(sessao_id))
    except Exception as e:  # noqa: BLE001
        # banco sem a tabela (script avulso, teste sem banco): não há sessão marcada
        if "no such table" in str(e) or "does not exist" in str(e):
            return False
        raise


def _chave(sessao_id: str, criar: bool):
    from cryptography.fernet import Fernet
    if sessao_id in _chaves:
        return Fernet(_chaves[sessao_id])
    from infrastructure.database import SessaoSigilo, SessionLocal
    with _trava:
        db = SessionLocal()
        try:
            r = db.query(SessaoSigilo).filter_by(sessao_id=sessao_id).first()
            if r is None or (not r.chave and not criar):
                raise SemChave(sessao_id)
            if not r.chave:
                r.chave = _mestra().encrypt(Fernet.generate_key()).decode()
                db.commit()
            k = _mestra().decrypt(r.chave.encode())
        finally:
            db.close()
        _chaves[sessao_id] = k
    return Fernet(k)


def fecha(sessao_id: str, dados: bytes) -> bytes:
    """Cifra se a sessão é marcada; senão devolve como veio."""
    if not ativa(sessao_id):
        return dados
    return MAGIA + sessao_id.encode() + b":" + _chave(sessao_id, True).encrypt(dados)


def abre(dados: bytes) -> bytes:
    if not dados.startswith(MAGIA):
        return dados
    sid, _, corpo = dados[len(MAGIA):].partition(b":")
    return _chave(sid.decode(), False).decrypt(corpo)


def fecha_txt(sessao_id: str, texto: str) -> str:
    """Para coluna de texto do banco."""
    return fecha(sessao_id, texto.encode("utf-8")).decode("ascii") if ativa(sessao_id) else texto


def abre_txt(texto):
    if not isinstance(texto, str) or not texto.startswith(_MAGIA_TXT):
        return texto
    return abre(texto.encode("ascii")).decode("utf-8")


def grava(caminho, sessao_id: str, texto: str) -> None:
    Path(caminho).write_bytes(fecha(sessao_id, texto.encode("utf-8")))


def le(caminho) -> str:
    return abre(Path(caminho).read_bytes()).decode("utf-8")


def fecha_linha(sessao_id: str, linha: str) -> str:
    """Para registro gravado linha a linha (o da execução): cada linha é cifrada sozinha."""
    return fecha(sessao_id, linha.encode("utf-8")).decode("ascii")


def texto_de_linhas(caminho) -> str:
    """Registro gravado linha a linha, com as linhas cifradas abertas e as demais como estão.
    Linha de cálculo encerrado (chave apagada) fica de fora."""
    out = []
    for linha in Path(caminho).read_text(encoding="utf-8", errors="replace").splitlines():
        if linha.startswith(_MAGIA_TXT):
            try:
                linha = abre(linha.encode("ascii")).decode("utf-8")
            except Exception:  # noqa: BLE001
                continue
        out.append(linha)
    return "\n".join(out)


def bytes_de(caminho) -> bytes:
    """Conteúdo do arquivo, decifrado se for de cálculo sob sigilo."""
    return abre(Path(caminho).read_bytes())


def resposta(caminho, filename: str, media_type: str):
    """Entrega o arquivo para download: o próprio arquivo se está em claro, os bytes decifrados se não."""
    from fastapi.responses import FileResponse, Response
    caminho = Path(caminho)
    with open(caminho, "rb") as h:
        cifrado = h.read(len(MAGIA)) == MAGIA
    if not cifrado:
        return FileResponse(path=str(caminho), filename=filename, media_type=media_type)
    from urllib.parse import quote
    return Response(content=bytes_de(caminho), media_type=media_type,
                    headers={"Content-Disposition": "attachment; filename*=utf-8''" + quote(filename),
                             "Cache-Control": "no-store"})


@contextlib.contextmanager
def aberto(caminho):
    """Caminho de uma cópia legível do arquivo, para o que só sabe ler pelo caminho
    (pdfplumber, python-docx, openpyxl, OCR). Arquivo que não está cifrado: o próprio
    caminho. Cifrado: cópia temporária em memória (/dev/shm) ou no diretório temporário,
    modo 600, apagada ao sair."""
    caminho = Path(caminho)
    with open(caminho, "rb") as h:
        cifrado = h.read(len(MAGIA)) == MAGIA
    if not cifrado:
        yield caminho
        return
    base = "/dev/shm" if os.path.isdir("/dev/shm") else None
    fd, nome = tempfile.mkstemp(suffix=caminho.suffix, dir=base)      # mkstemp já cria com modo 600
    try:
        with os.fdopen(fd, "wb") as h:
            h.write(abre(caminho.read_bytes()))
        yield Path(nome)
    finally:
        try:
            os.unlink(nome)
        except OSError:
            pass


def cifra_no_lugar(caminho, sessao_id: str) -> None:
    """Para arquivo que chegou em claro (download do PJE-Calc, envio do conector)."""
    caminho = Path(caminho)
    if ativa(sessao_id):
        dados = caminho.read_bytes()
        if not dados.startswith(MAGIA):
            caminho.write_bytes(fecha(sessao_id, dados))


def esquecer(sessao_id: str) -> None:
    """Apaga a chave da sessão: o que foi cifrado com ela não se recupera mais."""
    from infrastructure.database import SessaoSigilo, SessionLocal
    with _trava:
        db = SessionLocal()
        try:
            r = db.query(SessaoSigilo).filter_by(sessao_id=sessao_id).first()
            if r is not None:
                r.chave = None
                db.commit()
        finally:
            db.close()
        _chaves.pop(sessao_id, None)
