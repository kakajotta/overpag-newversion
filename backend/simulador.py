"""Servidor de bancada para o protocolo do terminal OverPag."""
import os
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Response

from backend.main import ConfirmacaoPayload, MoedaPayload, ReservaPayload


@dataclass
class Comando:
    id: UUID
    segundos: int
    id_pix: str
    execucao: UUID | None = None
    resultado: Literal["concluido", "incerto"] | None = None


class Bancada:
    def __init__(self):
        self.terminal = os.environ["OVERPAG_SIM_TOKEN"]
        self.operador = os.environ["OVERPAG_SIM_OPERADOR_TOKEN"]
        self.maquina = os.environ.get("OVERPAG_SIM_MAQUINA", "bancada")
        if len(self.terminal) < 32 or len(self.operador) < 32 or self.terminal == self.operador:
            raise RuntimeError("Configure dois tokens de teste distintos, com pelo menos 32 caracteres")
        self.comandos: dict[UUID, Comando] = {}
        self.atual: Comando | None = None
        self.moedas: dict[UUID, Decimal] = {}

    def autorizar_terminal(self, id_maquina, authorization):
        if id_maquina != self.maquina:
            raise HTTPException(403, "Máquina de bancada desconhecida")
        autorizar(authorization, self.terminal)


def autorizar(authorization: str | None, token: str):
    esperado = f"Bearer {token}".encode()
    if not secrets.compare_digest((authorization or "").encode(), esperado):
        raise HTTPException(401, "Credencial de bancada inválida")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.bancada = Bancada()
    yield


app = FastAPI(title="OverPag — bancada", lifespan=lifespan)
Autorizacao = Annotated[str | None, Header()]


@app.get("/healthz")
async def saude():
    return {"status": "ok", "ambiente": "simulador"}


@app.post("/simulador/liberacao", status_code=201)
async def simular_liberacao(
    segundos: Annotated[int, Query(ge=1, le=60)] = 5, authorization: Autorizacao = None,
):
    bancada = app.state.bancada
    autorizar(authorization, bancada.operador)
    if bancada.atual and bancada.atual.resultado is None:
        raise HTTPException(409, "Já existe um comando aguardando resultado")

    comando = Comando(uuid4(), segundos, str(len(bancada.comandos) + 1))
    bancada.comandos[comando.id] = comando
    bancada.atual = comando
    return {"command_id": comando.id, "tempo_liberado": comando.segundos}


@app.get("/simulador/status")
async def status_simulador(authorization: Autorizacao = None):
    bancada = app.state.bancada
    autorizar(authorization, bancada.operador)
    comando = bancada.atual
    estado = "ocioso"
    if comando:
        estado = comando.resultado or ("reservado" if comando.execucao else "pendente")
    return {
        "maquina": bancada.maquina,
        "comando": comando.id if comando else None,
        "status": estado,
        "eventos_moeda": len(bancada.moedas),
    }


@app.get("/verificar_pagamento/{id_maquina}")
async def verificar_pagamento(id_maquina: str, response: Response, authorization: Autorizacao = None):
    bancada = app.state.bancada
    bancada.autorizar_terminal(id_maquina, authorization)
    response.headers["Cache-Control"] = "no-store"
    resposta = {"status": "pendente", "preco_pix": 2, "tempo_segundos": 240}
    comando = bancada.atual
    if comando and comando.resultado is None:
        resposta.update(
            status="aprovado", command_id=comando.id, id_pix=comando.id_pix,
            origem="pix", tempo_liberado=comando.segundos,
        )
    return resposta


@app.put("/maquinas/{id_maquina}/comandos/{comando}/reserva", status_code=204)
async def reservar(
    id_maquina: str, comando: UUID, payload: ReservaPayload, authorization: Autorizacao = None,
):
    bancada = app.state.bancada
    bancada.autorizar_terminal(id_maquina, authorization)
    registro = bancada.comandos.get(comando)
    if (
        registro is None or registro.resultado is not None
        or registro.execucao not in (None, payload.execucao)
    ):
        raise HTTPException(409, "Comando indisponível para esta execução")
    registro.execucao = payload.execucao


@app.put("/maquinas/{id_maquina}/comandos/{comando}/resultado", status_code=204)
async def confirmar(
    id_maquina: str, comando: UUID, payload: ConfirmacaoPayload, authorization: Autorizacao = None,
):
    bancada = app.state.bancada
    bancada.autorizar_terminal(id_maquina, authorization)
    registro = bancada.comandos.get(comando)
    if (
        registro is None or registro.execucao != payload.execucao
        or registro.resultado not in (None, payload.estado)
    ):
        raise HTTPException(409, "Resultado conflita com a execução registrada")
    registro.resultado = payload.estado


@app.post("/registrar_moeda/{id_maquina}")
async def registrar_moeda(id_maquina: str, payload: MoedaPayload, authorization: Autorizacao = None):
    bancada = app.state.bancada
    bancada.autorizar_terminal(id_maquina, authorization)
    valor = bancada.moedas.setdefault(payload.evento, payload.valor)
    if valor != payload.valor:
        raise HTTPException(409, "Evento já registrado com outro valor")
    return {"status": "sucesso"}
