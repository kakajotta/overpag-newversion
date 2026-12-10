import asyncio
import hashlib
import logging
import os
import re
import secrets
import string
from contextlib import asynccontextmanager, suppress
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

load_dotenv()
logger = logging.getLogger("uvicorn.error")

Valor = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]


class MoedaPayload(BaseModel):
    evento: UUID
    valor: Valor


class PedidoVoucherPayload(BaseModel):
    tipo_servico: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class LeituraGM65Payload(BaseModel):
    codigo: Annotated[str, Field(min_length=1, max_length=128)]
    tentativa: UUID


class ReservaPayload(BaseModel):
    execucao: UUID


class ConfirmacaoPayload(ReservaPayload):
    estado: Literal["concluido", "incerto"]


class PagamentoMP(BaseModel):
    id: Annotated[int, Field(gt=0, le=9223372036854775807)]
    status: str
    payment_method_id: str
    currency_id: str
    transaction_amount: Valor
    external_reference: Annotated[str, Field(max_length=256)] | None = None


class Banco:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def linhas(self, tabela, colunas, *, limite=1, **filtros):
        params = {"select": colunas, "limit": limite}
        params.update((campo, f"eq.{valor}") for campo, valor in filtros.items())
        resposta = await self.client.get(tabela, params=params)
        resposta.raise_for_status()
        return resposta.json()

    async def rpc(self, nome, **parametros):
        resposta = await self.client.post(f"rpc/overpag_{nome}", json=parametros)
        resposta.raise_for_status()
        return resposta.json() if resposta.content else None


def clientes_http():
    chave = os.environ["SUPABASE_KEY"]
    if not chave or chave.startswith("sb_publishable_"):
        raise RuntimeError("Configure a chave secreta do Supabase em SUPABASE_KEY")
    headers = {"apikey": chave}
    if not chave.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {chave}"
    banco = httpx.AsyncClient(
        base_url=f'{os.environ["SUPABASE_URL"].rstrip("/")}/rest/v1/',
        headers=headers,
        timeout=httpx.Timeout(5.0, connect=3.0, pool=0.5),
        limits=httpx.Limits(max_connections=24, max_keepalive_connections=12, keepalive_expiry=10),
        http2=False,
    )
    mercado_pago = httpx.AsyncClient(
        base_url="https://api.mercadopago.com",
        timeout=httpx.Timeout(8.0, connect=3.0, pool=0.5),
        limits=httpx.Limits(max_connections=12, max_keepalive_connections=6),
    )
    return banco, mercado_pago


@asynccontextmanager
async def lifespan(app: FastAPI):
    banco, mercado_pago = clientes_http()
    async with banco, mercado_pago:
        app.state.banco = Banco(banco)
        app.state.mercado_pago = mercado_pago
        tarefa_rearme = None
        if os.environ.get('OVERPAG_RUN_REARME', '1') == '1':
            from backend.rearmar_pix import executar
            tarefa_rearme = asyncio.create_task(executar(), name='overpag-rearme')
        try:
            yield
        finally:
            if tarefa_rearme:
                tarefa_rearme.cancel()
                with suppress(asyncio.CancelledError):
                    await tarefa_rearme


app = FastAPI(lifespan=lifespan)


def bearer(authorization: str | None):
    partes = (authorization or "").split()
    if len(partes) != 2 or partes[0].lower() != "bearer" or len(partes[1]) > 512:
        raise HTTPException(401, "Credencial ausente ou inválida", headers={"WWW-Authenticate": "Bearer"})
    return partes[1]


def hash_terminal(request: Request):
    return hashlib.sha256(bearer(request.headers.get("authorization")).encode()).hexdigest()


async def autenticar_maquina(request: Request, id_maquina: str):
    maquinas = await request.app.state.banco.linhas(
        "overpag_maquinas", "id_maquina", id_maquina=id_maquina,
        token_sha256=hash_terminal(request), habilitada="true",
    )
    if not maquinas:
        raise HTTPException(403, "Credencial inválida para esta máquina")


@app.exception_handler(httpx.HTTPError)
async def erro_dependencia(request: Request, exc: httpx.HTTPError):
    origem = getattr(exc, "request", None)
    logger.warning(
        "Falha de dependência rota=%s serviço=%s classe=%s status=%s",
        getattr(request.scope.get("route"), "path", ""),
        origem.url.host if origem is not None else "desconhecido",
        type(exc).__name__, getattr(getattr(exc, "response", None), "status_code", None),
    )
    return JSONResponse(
        {"detail": "Dependência temporariamente indisponível"}, status_code=503,
        headers={"Retry-After": "3"},
    )


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "rearme_integrado": os.environ.get('OVERPAG_RUN_REARME', '1') == '1'}


@app.get("/readyz")
async def readyz(request: Request):
    await request.app.state.banco.linhas("overpag_webhooks", "id_cliente")
    return {"status": "ok"}


@app.post("/webhook/{id_conta_principal}")
async def receber_webhook_legado(id_conta_principal: str, request: Request):
    if os.environ.get("OVERPAG_REQUIRE_TOKEN_WEBHOOK") == "1":
        raise HTTPException(404, "Webhook desconhecido")
    return await processar_webhook(id_conta_principal, request)


@app.post("/webhook/{id_conta_principal}/{token_webhook}")
async def receber_webhook(id_conta_principal: str, token_webhook: str, request: Request):
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token_webhook):
        raise HTTPException(404, "Webhook desconhecido")
    hash_token = hashlib.sha256(token_webhook.encode()).hexdigest()
    contas_webhook = await request.app.state.banco.linhas(
        "overpag_webhooks", "id_cliente", id_cliente=id_conta_principal, token_sha256=hash_token,
    )
    if not contas_webhook:
        raise HTTPException(404, "Webhook desconhecido")
    return await processar_webhook(id_conta_principal, request)


def referencia_rearme(id_maquina: str, id_rearme: str) -> str:
    return f"{id_maquina}_rearme_{id_rearme}"


@app.post("/webhooks/mercado-pago/rearme/{id_rearme}")
async def receber_webhook_rearme(id_rearme: UUID, request: Request):
    rearmes = await request.app.state.banco.linhas(
        "overpag_rearmes", "id,id_cliente,id_maquina", id=str(id_rearme),
    )
    if not rearmes:
        raise HTTPException(404, "Rearme desconhecido")
    rearme = rearmes[0]
    return await processar_webhook(rearme["id_cliente"], request, rearme=rearme)


async def processar_webhook(id_conta_principal: str, request: Request, *, rearme: dict | None = None):
    banco = request.app.state.banco
    try:
        dados = await request.json()
    except (ValueError, UnicodeDecodeError):
        dados = {}
    if not isinstance(dados, dict):
        dados = {}

    tipo = request.query_params.get("type") or request.query_params.get("topic") or dados.get("type")
    if tipo and tipo != "payment":
        return {"status": "ignorado"}

    data = dados.get("data")
    id_pagamento = (
        request.query_params.get("data.id") or request.query_params.get("id")
        or (data.get("id") if isinstance(data, dict) else None) or dados.get("id")
    )
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(id_pagamento)):
        raise HTTPException(400, "Identificador de pagamento inválido")

    filtros = {"id_cliente": id_conta_principal}
    if rearme is not None:
        filtros["id_posto"] = rearme["id_maquina"]
    contas = await banco.linhas("postos", "access_token", **filtros)
    if not contas or not contas[0]["access_token"]:
        raise HTTPException(404, "Conta desconhecida")

    resposta = await request.app.state.mercado_pago.get(
        f"/v1/payments/{id_pagamento}",
        headers={"Authorization": f'Bearer {contas[0]["access_token"]}'},
    )
    if resposta.status_code == 404:
        return {"status": "ignorado"}
    resposta.raise_for_status()
    try:
        pagamento = PagamentoMP.model_validate_json(resposta.content)
    except ValidationError:
        raise HTTPException(502, "Resposta inválida do Mercado Pago") from None
    if (
        str(pagamento.id) != str(id_pagamento) or pagamento.status != "approved"
        or pagamento.payment_method_id != "pix" or pagamento.currency_id != "BRL"
        or not pagamento.external_reference
    ):
        return {"status": "ignorado"}

    referencia = pagamento.external_reference
    if rearme is not None:
        maquina = rearme["id_maquina"]
        if referencia != referencia_rearme(maquina, rearme["id"]):
            return {"status": "ignorado"}
        # O rearme já identifica o caixa exato, sem depender da busca por prefixo.
        referencia = maquina

    estado = await banco.rpc(
        "receber_pix", p_cliente=id_conta_principal, p_referencia=referencia,
        p_pix=pagamento.id, p_valor=str(pagamento.transaction_amount),
    )
    return {"status": estado}


@app.get("/verificar_pagamento/{id_maquina}")
async def verificar_pagamento(id_maquina: str, request: Request, response: Response):
    resultado = await request.app.state.banco.rpc(
        "poll", p_maquina=id_maquina, p_token_sha256=hash_terminal(request),
    )
    if resultado is None:
        raise HTTPException(403, "Credencial inválida para esta máquina")
    response.headers["Cache-Control"] = "no-store"
    return resultado


@app.put("/maquinas/{id_maquina}/comandos/{comando}/reserva", status_code=204)
async def reservar(id_maquina: str, comando: UUID, payload: ReservaPayload, request: Request):
    await autenticar_maquina(request, id_maquina)
    reservado = await request.app.state.banco.rpc(
        "reservar", p_maquina=id_maquina, p_comando=str(comando), p_execucao=str(payload.execucao),
    )
    if not reservado:
        raise HTTPException(409, "Comando indisponível para esta tentativa")


@app.put("/maquinas/{id_maquina}/comandos/{comando}/resultado", status_code=204)
async def finalizar(id_maquina: str, comando: UUID, payload: ConfirmacaoPayload, request: Request):
    await autenticar_maquina(request, id_maquina)
    finalizado = await request.app.state.banco.rpc(
        "finalizar", p_maquina=id_maquina, p_comando=str(comando),
        p_execucao=str(payload.execucao), p_estado=payload.estado,
    )
    if not finalizado:
        raise HTTPException(409, "Resultado conflita com a execução registrada")


@app.post("/registrar_moeda/{id_maquina}")
async def registrar_moeda(id_maquina: str, payload: MoedaPayload, request: Request):
    await autenticar_maquina(request, id_maquina)
    salvo = await request.app.state.banco.rpc(
        "registrar_moeda", p_maquina=id_maquina, p_evento=str(payload.evento), p_valor=str(payload.valor),
    )
    if not salvo:
        raise HTTPException(409, "Evento já registrado com outro valor")
    return {"status": "sucesso"}


@app.post("/api/pontuax/gerar_voucher")
async def gerar_voucher_pontuax(
    payload: PedidoVoucherPayload, request: Request,
    idempotency_key: Annotated[UUID | None, Header()] = None,
):
    token = bearer(request.headers.get("authorization"))
    banco = request.app.state.banco
    cliente = await banco.rpc("cliente_pontuax", p_token=token)
    if cliente is None:
        raise HTTPException(403, "Credencial PontuaX inválida")

    pedido = idempotency_key or uuid4()
    for _ in range(3):
        codigo = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
        try:
            resultado = await banco.rpc(
                "emitir_voucher", p_cliente=cliente, p_pedido=str(pedido),
                p_servico=payload.tipo_servico, p_codigo=codigo,
            )
            break
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 409 or exc.response.json().get("code") != "23505":
                raise
    else:
        raise HTTPException(503, "Não foi possível emitir um código único")

    if resultado["status"] == "conflito":
        raise HTTPException(409, "Pedido já registrado com outro serviço")
    return resultado


@app.post("/validar_qr/{id_maquina}")
async def validar_qr_maquina(id_maquina: str, payload: LeituraGM65Payload, request: Request):
    await autenticar_maquina(request, id_maquina)
    resultado = await request.app.state.banco.rpc(
        "resgatar_voucher", p_maquina=id_maquina, p_codigo=payload.codigo,
        p_tentativa=str(payload.tentativa),
    )
    if resultado["status"] == "conflito":
        raise HTTPException(409, "Tentativa já registrada com outro código")
    if resultado["status"] == "indisponivel":
        raise HTTPException(503, "Serviço indisponível nesta máquina")
    return resultado
