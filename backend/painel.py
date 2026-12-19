"""Operação da frota. Credenciais de operador e de terminal têm escopos distintos."""
import base64
import hashlib
import os
import secrets
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints

from backend.autenticacao import autenticar_maquina, bearer, hash_terminal

router = APIRouter()
STATIC = Path(__file__).parent / "static" / "painel"
MAX_IMAGEM = 4 * 1024 * 1024
Maquina = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
PRIVADO = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def operador(request: Request):
    chave = os.getenv("OVERPAG_PAINEL_TOKEN", "")
    if len(chave) < 32:
        raise HTTPException(503, "Configure OVERPAG_PAINEL_TOKEN no servidor (mínimo de 32 caracteres).")
    if not secrets.compare_digest(chave.encode(), bearer(request.headers.get("authorization")).encode()):
        raise HTTPException(401, "Chave de operador inválida.")


admin = APIRouter(prefix="/api/painel", dependencies=[Depends(operador)])


@router.get("/painel", include_in_schema=False)
async def pagina():
    return FileResponse(STATIC / "index.html", headers={
        **PRIVADO, "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    })


@router.get("/painel/assets/{arquivo}", include_in_schema=False)
async def asset(arquivo: Literal["painel.css", "painel.js"]):
    return FileResponse(STATIC / arquivo, headers=PRIVADO)


@admin.get("/maquinas")
async def maquinas(request: Request, response: Response):
    response.headers.update(PRIVADO)
    return await request.app.state.banco.rpc("painel_lista")


@admin.get("/faturamento")
async def faturamento(inicio: date, fim: date, request: Request, response: Response):
    if not 0 <= (fim - inicio).days <= 365 or fim == date.max:
        raise HTTPException(422, "Selecione um período válido de até 366 dias.")
    response.headers.update(PRIVADO)
    return await request.app.state.banco.rpc("painel_faturamento", p_inicio=inicio.isoformat(), p_fim=fim.isoformat())


class Rotulos(BaseModel):
    rotulos: Annotated[list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]], Field(max_length=12)]


@admin.put("/{maquina}/rotulos", status_code=204)
async def rotulos(maquina: Maquina, dados: Rotulos, request: Request):
    if not await request.app.state.banco.rpc("painel_rotulos", p_maquina=maquina,
                                            p_rotulos=list(dict.fromkeys(dados.rotulos))):
        raise HTTPException(404, "Máquina não encontrada.")


def conferir_imagem(imagem: bytes, maquina: str):
    # Imagem de aplicação ESP32 com esp_app_desc_t no primeiro segmento.
    if (len(imagem) < 288 or imagem[0] != 0xE9 or imagem[12:14] != b"\0\0"
            or imagem[32:36] != bytes.fromhex("3254cdab") or imagem[23] != 1
            or hashlib.sha256(imagem[:-32]).digest() != imagem[-32:]):
        raise HTTPException(422, "Selecione o .ino.bin de aplicação ESP32 exportado pela IDE.")
    if b"OverPag/OTA:" + maquina.encode() + b"\0" not in imagem:
        raise HTTPException(422, "Firmware incompatível com a máquina selecionada.")
    return imagem[176:208].hex()


@admin.put("/{maquina}/acoes/{tipo}/{pedido}", status_code=202)
async def acao(maquina: Maquina, tipo: Literal["liberar", "renovar", "reiniciar", "atualizar"],
               pedido: UUID, request: Request):
    params = {}
    if tipo == "atualizar":
        imagem = bytearray()
        async for bloco in request.stream():
            if len(imagem) + len(bloco) > MAX_IMAGEM:
                raise HTTPException(413, "A imagem excede 4 MiB.")
            imagem.extend(bloco)
        params = dict(p_destino=conferir_imagem(imagem, maquina), p_sha=hashlib.sha256(imagem).hexdigest(),
                      p_imagem=base64.b64encode(imagem).decode())
    estado = await request.app.state.banco.rpc("painel_acao", p_maquina=maquina, p_tipo=tipo, p_id=str(pedido), **params)
    if estado != "ok":
        mensagens = {"ausente": "Máquina sem cadastro completo.", "ocupada": "Já existe uma operação na fila.",
                     "offline": "A máquina está sem comunicação.", "desabilitada": "Máquina desabilitada.",
                     "legado": "Grave primeiro o firmware com suporte ao painel via USB.",
                     "mesma_versao": "Esta compilação já está instalada."}
        raise HTTPException(404 if estado == "ausente" else 409, mensagens.get(estado, "Ação indisponível."))
    return {"pedido": pedido}


@admin.put("/{maquina}/reinicios/{pedido}/cancelamento", status_code=204)
async def cancelar_reinicio(maquina: Maquina, pedido: UUID, request: Request):
    if not await request.app.state.banco.rpc("cancelar_reinicio", p_maquina=maquina, p_id=str(pedido)):
        raise HTTPException(409, "Só é possível cancelar um reinício que ainda está na fila.")


class Boot(BaseModel):
    boot: UUID


class Presenca(Boot):
    firmware: Digest


@router.post("/maquinas/{maquina}/presenca")
async def presenca(maquina: Maquina, dados: Presenca, request: Request):
    resultado = await request.app.state.banco.rpc("presenca", p_maquina=maquina, p_token_sha256=hash_terminal(request),
                                                 p_boot=str(dados.boot), p_firmware=dados.firmware)
    if resultado is None:
        raise HTTPException(403, "Credencial inválida para esta máquina")
    return resultado


@router.put("/maquinas/{maquina}/manutencao/{pedido}/reserva", status_code=204)
async def reservar(maquina: Maquina, pedido: UUID, dados: Boot, request: Request):
    await autenticar_maquina(request, maquina)
    if not await request.app.state.banco.rpc("assumir_manutencao", p_maquina=maquina, p_id=str(pedido), p_boot=str(dados.boot)):
        raise HTTPException(409, "Operação indisponível.")


class Falha(Boot):
    detalhe: Annotated[str, Field(min_length=1, max_length=100)]


@router.put("/maquinas/{maquina}/manutencao/{pedido}/falha", status_code=204)
async def falha(maquina: Maquina, pedido: UUID, dados: Falha, request: Request):
    await autenticar_maquina(request, maquina)
    if not await request.app.state.banco.rpc("falha_manutencao", p_maquina=maquina, p_id=str(pedido),
                                            p_boot=str(dados.boot), p_detalhe=dados.detalhe):
        raise HTTPException(409, "Operação indisponível.")


@router.get("/maquinas/{maquina}/manutencao/{pedido}/imagem")
async def imagem(maquina: Maquina, pedido: UUID, request: Request):
    await autenticar_maquina(request, maquina)
    linhas = await request.app.state.banco.linhas("overpag_manutencao", "imagem", id_maquina=maquina,
                                                  id=str(pedido), tipo="atualizar", estado="executando")
    if not linhas or not linhas[0]["imagem"]:
        raise HTTPException(404, "Imagem indisponível.")
    return Response(bytes.fromhex(linhas[0]["imagem"].removeprefix("\\x")), media_type="application/octet-stream",
                    headers=PRIVADO)


router.include_router(admin)
