import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from scripts import provisionar_maquina as script


class ProvisionamentoTest(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(self.temp))
        self.enterContext(patch.dict(os.environ, {
            'SUPABASE_URL': 'https://banco.test', 'SUPABASE_KEY': 'sb_secret_teste',
            'MP_ACCESS_TOKEN': 'mp_teste', 'OVERPAG_TOKEN_WEBHOOK': 'w'*64,
            'OVERPAG_TOKEN_MAQUINA': 'm'*64,
        }))
        self.ca = Path('ca.pem')
        self.ca.write_text('-----BEGIN CERTIFICATE-----\nteste\n-----END CERTIFICATE-----')
        self.args = SimpleNamespace(maquina='maquina01', cliente='cliente', loja='123',
            nome='Calibrador 01', preco='2.00', segundos=240, servico='calibrador',
            api='https://api.test', ca=self.ca, rearme=False)
        self.tabelas = {}
        self.mutacoes = []
        original = httpx.Client

        def handler(req):
            dados = json.loads(req.content) if req.content else None
            if req.url.host == 'banco.test':
                tabela = req.url.path.rsplit('/', 1)[-1]
                if req.method == 'POST':
                    self.tabelas[tabela] = dados
                    return httpx.Response(201)
                return httpx.Response(200, json=[] if req.url.params.get('limit') == '0'
                    else ([self.tabelas[tabela]] if tabela in self.tabelas else []))
            if req.method != 'GET':
                self.mutacoes.append((req.url.path, dados))
            if req.url.path == '/users/me':
                return httpx.Response(200, json={'id': 7})
            if req.url.path == '/stores/123':
                return httpx.Response(200, json={'user_id': 7})
            if req.url.path == '/pos':
                return httpx.Response(200, json={'results': []} if req.method == 'GET'
                    else {'id': 42, 'qr': {'code': 'qr-ficticio'}})
            return httpx.Response(201)

        self.enterContext(patch.object(script.httpx, 'Client',
            side_effect=lambda **kw: original(**kw, transport=httpx.MockTransport(handler))))

    def executar(self):
        with contextlib.redirect_stdout(io.StringIO()):
            script.executar(self.args)

    def test_fluxo_e_reexecucao_nao_recriam_pedido(self):
        self.executar()
        self.executar()
        self.assertEqual(len(self.mutacoes), 2)
        pedido = self.mutacoes[-1][1]
        self.assertTrue(pedido['external_reference'].startswith('maquina01_'))
        self.assertIn('/webhook/cliente/', pedido['notification_url'])
        self.assertEqual(self.tabelas['overpag_maquinas']['token_sha256'], script.sha('m'*64))
        pasta = Path('provisionados/cliente/maquina01')
        config = (pasta/'overpag_config.h').read_text()
        self.assertIn('R"PEM(', config)
        self.assertNotIn('mp_teste', config)
        self.assertTrue((pasta/'qrcode.svg').is_file())
        self.assertEqual((pasta/'segredos.json').stat().st_mode & 0o777, 0o600)

    def test_webhook_existente_diferente_nao_e_sobrescrito(self):
        self.tabelas['overpag_webhooks'] = {'id_cliente': 'cliente', 'token_sha256': 'outro'}
        with self.assertRaisesRegex(RuntimeError, 'token_sha256'):
            self.executar()
        self.assertEqual(self.mutacoes, [])

    def test_id_invalido_falha_antes_das_chamadas(self):
        self.args.maquina = '../outra'
        with self.assertRaises(ValueError):
            self.executar()
        self.assertEqual(self.mutacoes, [])
