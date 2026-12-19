import hashlib
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi import HTTPException

from backend.main import app
from backend.painel import conferir_imagem


class PainelTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.banco = AsyncMock()
        self.enterContext(patch.object(app.state, "banco", self.banco, create=True))
        self.token = "operador-exclusivo-de-teste-" + str(uuid4())
        self.enterContext(patch.dict(os.environ, {"OVERPAG_PAINEL_TOKEN": self.token}))
        self.auth = {"Authorization": "Bearer " + self.token}
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://painel.test"))
        self.base = "/api/painel/caixa_a"
        self.id = str(uuid4())

    async def test_cancelar_reinicio_requer_operador_e_trata_conflito(self):
        url = self.base + "/reinicios/" + self.id + "/cancelamento"
        self.assertEqual((await self.client.put(url)).status_code, 401)
        self.banco.rpc.assert_not_awaited()
        self.banco.rpc.side_effect = [True, False]
        self.assertEqual((await self.client.put(url, headers=self.auth)).status_code, 204)
        self.banco.rpc.assert_awaited_with("cancelar_reinicio", p_maquina="caixa_a", p_id=self.id)
        self.assertEqual((await self.client.put(url, headers=self.auth)).status_code, 409)

    async def test_acesso_e_rotulos(self):
        for rota in ["/painel", "/painel/assets/painel.css", "/painel/assets/painel.js"]:
            self.assertEqual((await self.client.get(rota)).status_code, 200)
        for headers in [{}, {"Authorization": "Bearer token-da-maquina"}]:
            self.assertEqual((await self.client.put(self.base + "/acoes/liberar/" + self.id, headers=headers)).status_code, 401)
        with patch.dict(os.environ, {"OVERPAG_PAINEL_TOKEN": ""}):
            self.assertEqual((await self.client.get("/api/painel/maquinas", headers=self.auth)).status_code, 503)
        self.banco.rpc.assert_not_awaited()
        self.banco.rpc.return_value = True
        r = await self.client.put(self.base + "/rotulos", headers=self.auth, json={"rotulos": [" Manutenção ", "Manutenção"]})
        self.assertEqual(r.status_code, 204)
        self.banco.rpc.assert_awaited_once_with("painel_rotulos", p_maquina="caixa_a", p_rotulos=["Manutenção"])

    async def test_acao_offline_e_imagem_protegida(self):
        self.banco.rpc.return_value = "offline"
        r = await self.client.put(self.base + "/acoes/liberar/" + self.id, headers=self.auth)
        self.assertEqual(r.status_code, 409)
        self.banco.rpc.return_value = "ok"
        self.assertEqual((await self.client.put(self.base + "/acoes/renovar/" + self.id, headers=self.auth)).status_code, 202)
        url = "/maquinas/caixa_a/manutencao/" + self.id + "/imagem"
        self.assertEqual((await self.client.get(url)).status_code, 401)
        self.banco.linhas.return_value = []
        self.assertEqual((await self.client.get(url, headers=self.auth)).status_code, 403)
        self.banco.linhas.side_effect = [[{"id_maquina": "caixa_a"}], [{"imagem": r"\x657370"}]]
        r = await self.client.get(url, headers={"Authorization":"Bearer terminal"})
        self.assertEqual(r.content, b"esp")
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.banco.linhas.assert_awaited_with("overpag_manutencao", "imagem", id_maquina="caixa_a",
                                              id=self.id, tipo="atualizar", estado="executando")

    async def test_faturamento_requer_operador_e_periodo_valido(self):
        rota = "/api/painel/faturamento"
        params = {"inicio": "2026-12-01", "fim": "2026-12-31"}
        for headers in [{}, {"Authorization": "Bearer token-da-maquina"}]:
            self.assertEqual((await self.client.get(rota, params=params, headers=headers)).status_code, 401)
        for fim in ["2026-11-30", "2028-12-31", "9999-12-31", "inválido"]:
            self.assertEqual((await self.client.get(rota, params={**params, "fim": fim}, headers=self.auth)).status_code, 422)
        self.banco.rpc.assert_not_awaited()

        dados = [{"id_posto": "posto_a", "id_maquina": "caixa_a", "pix_centavos": 520,
                  "moeda_centavos": 200, "registros": 2}]
        self.banco.rpc.return_value = dados
        resposta = await self.client.get(rota, params=params, headers=self.auth)
        self.assertEqual(resposta.json(), dados)
        self.assertEqual(resposta.headers["cache-control"], "no-store")
        self.banco.rpc.assert_awaited_once_with("painel_faturamento", p_inicio=params["inicio"], p_fim=params["fim"])

    def test_rejeita_imagem_corrompida_ou_de_outra_maquina(self):
        dados = bytearray(288)
        dados[0], dados[23] = 0xe9, 1
        dados[32:36] = bytes.fromhex("3254cdab")
        dados.extend(b"OverPag/OTA:caixa_a\0")
        imagem = dados + hashlib.sha256(dados).digest()
        self.assertEqual(conferir_imagem(imagem, "caixa_a"), bytes(dados[176:208]).hex())
        for img, maquina in [(imagem, "caixa"), (imagem[:-1], "caixa_a")]:
            with self.assertRaises(HTTPException):
                conferir_imagem(img, maquina)
