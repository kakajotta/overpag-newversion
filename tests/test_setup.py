import asyncio
import base64
import binascii
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from uuid import uuid4
from backend.main import lifespan
from backend.rearmar_pix import rearmar
from scripts.provisionar_maquina import instalar_arduino, verificar_pix


class ConfiguracaoTest(unittest.TestCase):
    def test_backup_antes_de_instalar_configuracao(self):
        with tempfile.TemporaryDirectory() as temp:
            pasta = Path(temp)/'estado'
            sketch = Path(temp)/'sketch'
            pasta.mkdir()
            sketch.mkdir()
            (sketch/'V5_1_6.ino').write_text('// bancada')
            (sketch/'overpag_config.h').write_text('antigo')
            (pasta/'overpag_config.h').write_text('novo')
            instalar_arduino(pasta, sketch)
            self.assertEqual((sketch/'overpag_config.h').read_text(), 'novo')
            backup = list(pasta.glob('overpag_config.anterior.*.h'))
            self.assertEqual(len(backup), 1)
            self.assertEqual(backup[0].read_text(), 'antigo')

    def test_confere_cobranca_pix_e_recusa_valor_divergente(self):
        url = 'pix-qr.mercadopago.com/teste'
        valor = '0014BR.GOV.BCB.PIX25'+f'{len(url):02d}'+url
        qr = '00020126'+f'{len(valor):02d}'+valor+'6304'
        qr += f'{binascii.crc_hqx(qr.encode(), 0xffff):04X}'
        dados = {'status':'ATIVA', 'valor':{'original':'2.00'}, 'chave':'ficticia'}
        payload = base64.urlsafe_b64encode(json.dumps(dados).encode()).decode().rstrip('=')

        def handler(req):
            self.assertNotIn('Authorization', req.headers)
            return httpx.Response(200, text='header.'+payload+'.assinatura')

        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            self.assertEqual(verificar_pix(c, qr, '2.00')['status'], 'ATIVA')
            with self.assertRaisesRegex(ValueError, 'divergente'):
                verificar_pix(c, qr, '3.00')


class RearmeIntegradoTest(unittest.IsolatedAsyncioTestCase):
    async def test_worker_envia_url_de_notificacao_do_rearme(self):
        id_rearme = str(uuid4())
        tarefa = {"id": id_rearme, "id_cliente": "cliente", "id_maquina": "caixa", "valor": 2}
        banco = AsyncMock()
        banco.linhas.side_effect = [
            [{"access_token": "credencial-ficticia"}],
            [{"id_cliente": "cliente"}],
        ]
        pedidos = []

        def mercado_pago(req):
            if req.url.path == "/users/me":
                return httpx.Response(200, json={"id": 77})
            pedidos.append(json.loads(req.content))
            self.assertEqual(req.method, "PUT")
            self.assertEqual(req.url.path, "/instore/orders/qr/seller/collectors/77/pos/caixa/qrs")
            return httpx.Response(204)

        with patch.dict(os.environ, {
            "OVERPAG_PUBLIC_URL": "", "RENDER_EXTERNAL_URL": "https://api-teste.onrender.com",
        }):
            async with httpx.AsyncClient(
                base_url="https://mp.test", transport=httpx.MockTransport(mercado_pago),
            ) as mp:
                self.assertIsNone(await rearmar(banco, mp, tarefa))

        pedido, = pedidos
        self.assertEqual(pedido["external_reference"], f"caixa_rearme_{id_rearme}")
        self.assertEqual(
            pedido["notification_url"], f"https://api-teste.onrender.com/webhooks/mercado-pago/rearme/{id_rearme}",
        )

    async def test_worker_inicia_e_encerra_com_api(self):
        iniciou = asyncio.Event()
        encerrou = asyncio.Event()

        async def worker():
            iniciou.set()
            try:
                await asyncio.Event().wait()
            finally:
                encerrou.set()

        clientes = (httpx.AsyncClient(), httpx.AsyncClient())
        with patch.dict(os.environ, {'OVERPAG_RUN_REARME':'1'}), patch(
                'backend.main.clientes_http', return_value=clientes), patch(
                'backend.rearmar_pix.executar', side_effect=worker):
            async with lifespan(FastAPI()):
                await asyncio.wait_for(iniciou.wait(), timeout=2)
            self.assertTrue(encerrou.is_set())
