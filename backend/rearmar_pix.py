"""Worker do rearme de QR híbrido para uma instância paralela do OverPag."""
import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx

from backend.main import Banco, clientes_http, referencia_rearme

logger = logging.getLogger(__name__)


async def rearmar(banco, mercado_pago, tarefa):
    url = os.environ.get("OVERPAG_PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")
    base = urlsplit(url)
    if (
        base.scheme != "https" or not base.hostname or base.username
        or base.path not in ("", "/") or base.query or base.fragment
    ):
        return "Configure a URL HTTPS pública da API em OVERPAG_PUBLIC_URL"

    postos = await banco.linhas(
        "postos", "access_token", id_cliente=tarefa["id_cliente"], id_posto=tarefa["id_maquina"],
    )
    if not postos or not postos[0]["access_token"]:
        return "Conta ou caixa sem credencial"

    headers = {"Authorization": f'Bearer {postos[0]["access_token"]}'}
    webhooks = await banco.linhas('overpag_webhooks', 'id_cliente', id_cliente=tarefa['id_cliente'])
    if not webhooks:
        return 'Conta sem webhook cadastrado'
    usuario = await mercado_pago.get("/users/me", headers=headers)
    usuario.raise_for_status()
    coletor = usuario.json().get("id")
    if not str(coletor).isdecimal():
        return "Identificador de coletor inválido"

    caixa = quote(tarefa["id_maquina"], safe="")
    valor = float(tarefa["valor"])
    pedido = {
        "external_reference": referencia_rearme(tarefa["id_maquina"], tarefa["id"]),
        "notification_url": f'{url.rstrip("/")}/webhooks/mercado-pago/rearme/{tarefa["id"]}',
        "title": "Calibrador Automotivo",
        "description": f"Ficha de R$ {valor:.2f}",
        "expiration_date": (datetime.now(timezone.utc)+timedelta(days=1)).isoformat(timespec='milliseconds'),
        "total_amount": valor,
        "items": [
            {
                "title": "Tempo de Calibrador",
                "unit_price": valor,
                "quantity": 1,
                "unit_measure": "unit",
                "total_amount": valor,
            }
        ],
    }
    resposta = await mercado_pago.put(
        f"/instore/orders/qr/seller/collectors/{coletor}/pos/{caixa}/qrs",
        headers=headers, json=pedido,
    )
    resposta.raise_for_status()
    return None


async def executar():
    client, mercado_pago = clientes_http()
    async with client, mercado_pago:
        banco = Banco(client)
        while True:
            try:
                lease = str(uuid4())
                tarefas = await banco.rpc("pegar_rearme", p_lease=lease)
                if not tarefas:
                    await asyncio.sleep(2)
                    continue

                tarefa = tarefas[0]
                try:
                    erro = await asyncio.wait_for(rearmar(banco, mercado_pago, tarefa), timeout=25)
                except httpx.HTTPStatusError as exc:
                    erro = f"Dependência retornou HTTP {exc.response.status_code}"
                except (httpx.RequestError, TimeoutError, ValueError) as exc:
                    erro = type(exc).__name__

                await banco.rpc("finalizar_rearme", p_id=tarefa["id"], p_lease=lease, p_erro=erro)
                if erro:
                    logger.warning("Rearme adiado caixa=%s erro=%s", tarefa["id_maquina"], erro)
            except httpx.HTTPError as exc:
                logger.warning("Fila de rearme indisponível classe=%s", type(exc).__name__)
                await asyncio.sleep(5)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(executar())
