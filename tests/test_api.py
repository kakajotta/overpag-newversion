import hashlib
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from backend.main import app, clientes_http


class ApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.chamadas = []
        self.status_mp = 200
        self.metodo_mp = "pix"
        self.referencia_mp = "caixa_b_2026"
        self.id_rearme = uuid4()
        self.filtros_posto = {}
        self.retorno_poll = {"status": "pendente"}
        self.reservado = True
        self.id_comando = uuid4()
        self.id_execucao = uuid4()

        self.token_webhook = "credencial-ficticia-de-webhook-para-teste"
        self.enterContext(patch.dict(os.environ, {"OVERPAG_REQUIRE_TOKEN_WEBHOOK": "0", "OVERPAG_RUN_REARME": "0"}))

        def banco(request):
            dados = json.loads(request.content) if request.content else None
            self.chamadas.append((request.url.path, dados))
            if request.url.path == "/rest/v1/overpag_webhooks":
                esperado = hashlib.sha256(self.token_webhook.encode()).hexdigest()
                fornecido = request.url.params.get("token_sha256")
                contas = [{"id_cliente": "posto"}] if fornecido == f"eq.{esperado}" else []
                return httpx.Response(200, json=contas)
            if request.url.path == "/rest/v1/overpag_rearmes":
                filtros = request.url.params
                tarefas = [{
                    "id": str(self.id_rearme), "id_cliente": "posto_rearmado", "id_maquina": "caixa_b",
                }] if filtros.get("id") == f"eq.{self.id_rearme}" else []
                return httpx.Response(200, json=tarefas)
            if request.url.path == "/rest/v1/postos":
                self.filtros_posto = dict(request.url.params)
            respostas = {
                "/rest/v1/postos": [{"access_token": "credencial-ficticia", "id_cliente": "posto"}],
                "/rest/v1/overpag_maquinas": [{"id_maquina": "caixa_a"}],
                "/rest/v1/rpc/overpag_receber_pix": "registrado",
                "/rest/v1/rpc/overpag_poll": self.retorno_poll,
                "/rest/v1/rpc/overpag_reservar": self.reservado,
                "/rest/v1/rpc/overpag_finalizar": True,
                "/rest/v1/rpc/overpag_cliente_pontuax": "posto",
                "/rest/v1/rpc/overpag_emitir_voucher": {"status": "sucesso", "codigo_barras": "CUPOM123"},
                "/rest/v1/rpc/overpag_resgatar_voucher": {
                    "status": "enfileirado", "command_id": str(self.id_comando),
                },
            }
            valor = respostas[request.url.path]
            if valor is None:
                return httpx.Response(200, content=b"null")
            return httpx.Response(200, json=valor)

        def mercado_pago(request):
            self.chamadas.append((request.url.path, None))
            self.assertEqual(request.headers["Authorization"], "Bearer credencial-ficticia")
            return httpx.Response(self.status_mp, json={
                "id": 123, "status": "approved", "payment_method_id": self.metodo_mp,
                "currency_id": "BRL", "external_reference": self.referencia_mp, "transaction_amount": "2.00",
            })

        clientes = (
            httpx.AsyncClient(base_url="https://banco.test/rest/v1/", transport=httpx.MockTransport(banco)),
            httpx.AsyncClient(base_url="https://mp.test/", transport=httpx.MockTransport(mercado_pago)),
        )
        self.enterContext(patch("backend.main.clientes_http", return_value=clientes))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://overpag.test", transport=httpx.ASGITransport(app=app),
        ))
        self.auth = {"Authorization": "Bearer terminal-ficticio"}

    async def test_webhook_confirma_no_gateway_e_envia_conta_e_referencia_ao_banco(self):
        resposta = await self.client.post("/webhook/posto?data.id=123&type=payment")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(self.chamadas[-1], ("/rest/v1/rpc/overpag_receber_pix", {
            "p_cliente": "posto", "p_referencia": "caixa_b_2026", "p_pix": 123, "p_valor": "2.00",
        }))

    async def test_producao_exige_credencial_webhook_antes_de_consultar_gateway(self):
        with patch.dict(os.environ, {"OVERPAG_REQUIRE_TOKEN_WEBHOOK": "1"}):
            legado = await self.client.post("/webhook/posto?id=123")
            self.assertEqual(legado.status_code, 404)
            self.assertEqual(self.chamadas, [])

            incorreto = await self.client.post(f"/webhook/posto/{'x' * 32}?id=123")
            self.assertEqual(incorreto.status_code, 404)
            self.assertEqual([rota for rota, _ in self.chamadas], ["/rest/v1/overpag_webhooks"])

            certo = await self.client.post(f"/webhook/posto/{self.token_webhook}?id=123")
            self.assertEqual(certo.json(), {"status": "registrado"})

    async def test_webhook_rearmado_usa_cliente_e_caixa_do_pedido(self):
        self.referencia_mp = f"caixa_b_rearme_{self.id_rearme}"
        url = f"/webhooks/mercado-pago/rearme/{self.id_rearme}"
        with patch.dict(os.environ, {"OVERPAG_REQUIRE_TOKEN_WEBHOOK": "1"}):
            resposta = await self.client.post(url + "?id=123&topic=payment")
        self.assertEqual(resposta.json(), {"status": "registrado"})
        self.assertEqual(self.filtros_posto["id_posto"], "eq.caixa_b")
        self.assertEqual(self.filtros_posto["id_cliente"], "eq.posto_rearmado")
        self.assertEqual(self.chamadas[-1], ("/rest/v1/rpc/overpag_receber_pix", {
            "p_cliente": "posto_rearmado", "p_referencia": "caixa_b", "p_pix": 123, "p_valor": "2.00",
        }))

    async def test_webhook_rearmado_ignora_pagamento_com_outra_referencia(self):
        resposta = await self.client.post(f"/webhooks/mercado-pago/rearme/{self.id_rearme}?id=123")
        self.assertEqual(resposta.json(), {"status": "ignorado"})
        self.assertEqual(self.chamadas[-1][0], "/v1/payments/123")

    async def test_webhook_rearmado_desconhecido_nao_consulta_pagamento(self):
        resposta = await self.client.post(f"/webhooks/mercado-pago/rearme/{uuid4()}?id=123")
        self.assertEqual(resposta.status_code, 404)
        self.assertEqual(self.chamadas, [("/rest/v1/overpag_rearmes", None)])

    async def test_readyz_verifica_o_banco(self):
        self.assertEqual((await self.client.get("/readyz")).json(), {"status": "ok"})
        self.assertEqual(self.chamadas, [("/rest/v1/overpag_webhooks", None)])

    async def test_chave_secreta_supabase_vai_apenas_no_apikey(self):
        with patch.dict(os.environ, {
            "SUPABASE_URL": "https://banco.test", "SUPABASE_KEY": "sb_secret_exemplo",
        }):
            banco, mercado_pago = clientes_http()
        async with banco, mercado_pago:
            self.assertEqual(banco.headers["apikey"], "sb_secret_exemplo")
            self.assertNotIn("Authorization", banco.headers)

    async def test_gateway_indisponivel_retorna_503_para_retry(self):
        self.status_mp = 500
        resposta = await self.client.post("/webhook/posto", json={"data": {"id": "123"}})
        self.assertEqual(resposta.status_code, 503)
        self.assertEqual(self.chamadas[-1][0], "/v1/payments/123")

    async def test_webhook_ignora_pagamento_que_nao_e_pix(self):
        self.metodo_mp = "visa"
        resposta = await self.client.post("/webhook/posto?id=123")
        self.assertEqual(resposta.json(), {"status": "ignorado"})
        self.assertEqual(self.chamadas[-1][0], "/v1/payments/123")

    async def test_poll_exige_credencial_e_preserva_identificadores(self):
        self.assertEqual((await self.client.get("/verificar_pagamento/caixa_a")).status_code, 401)
        self.assertEqual(self.chamadas, [])
        self.retorno_poll = {
            "status": "aprovado", "command_id": str(self.id_comando),
            "id_pix": "987654321012345678", "tempo_liberado": 240,
        }
        resposta = await self.client.get("/verificar_pagamento/caixa_a", headers=self.auth)
        self.assertEqual(resposta.headers["Cache-Control"], "no-store")
        self.assertEqual(resposta.json(), self.retorno_poll)

    async def test_poll_rejeita_credencial_de_outra_maquina(self):
        self.retorno_poll = None
        self.assertEqual(
            (await self.client.get("/verificar_pagamento/caixa_a", headers=self.auth)).status_code, 403,
        )

    async def test_reserva_e_resultado_sem_corpo_e_conflito_explicito(self):
        url = f"/maquinas/caixa_a/comandos/{self.id_comando}"
        dados = {"execucao": str(self.id_execucao)}
        resposta = await self.client.put(url + "/reserva", headers=self.auth, json=dados)
        self.assertEqual((resposta.status_code, resposta.content), (204, b""))
        resposta = await self.client.put(
            url + "/resultado", headers=self.auth, json={**dados, "estado": "concluido"},
        )
        self.assertEqual((resposta.status_code, resposta.content), (204, b""))
        self.reservado = False
        self.assertEqual((await self.client.put(url + "/reserva", headers=self.auth, json=dados)).status_code, 409)

    async def test_emissao_pontuax_encaminha_chave_de_idempotencia(self):
        pedido = uuid4()
        resposta = await self.client.post(
            "/api/pontuax/gerar_voucher", headers={**self.auth, "Idempotency-Key": str(pedido)},
            json={"tipo_servico": "calibrador"},
        )
        self.assertEqual(resposta.json()["codigo_barras"], "CUPOM123")
        self.assertEqual(self.chamadas[-1][1]["p_pedido"], str(pedido))
        self.assertEqual(self.chamadas[-1][1]["p_cliente"], "posto")

    async def test_voucher_entra_na_mesma_fila_de_comandos(self):
        resposta = await self.client.post(
            "/validar_qr/caixa_a", headers=self.auth,
            json={"codigo": "VOUCHER1", "tentativa": str(uuid4())},
        )
        self.assertEqual(resposta.json(), {"status": "enfileirado", "command_id": str(self.id_comando)})


if __name__ == "__main__":
    unittest.main()
