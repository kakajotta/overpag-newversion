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
        self.lojas = []
        self.erro_busca = None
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
            if req.url.path == '/users/7/stores/search':
                if self.erro_busca:
                    status, codigo = self.erro_busca
                    return httpx.Response(status, json={'error': codigo})
                return httpx.Response(200, json={'results': self.lojas})
            if req.url.path == '/users/7/stores':
                loja = {**dados, 'id': 123}
                self.lojas.append(loja)
                return httpx.Response(201, json=loja)
            if req.url.path == '/stores/123':
                return httpx.Response(200, json={'user_id': 7})
            if req.url.path == '/pos':
                return httpx.Response(200, json={'results': []} if req.method == 'GET'
                    else {'id': 42, 'qr': {'image': 'https://imagem.test/qr.png'},
                          'qr_code': 'qr-ficticio'})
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

    def dados_loja(self):
        return {'name': 'Loja de teste', 'external_id': 'LOJA01', 'location': {
            'street_number': '10', 'street_name': 'Rua Teste', 'city_name': 'São Paulo',
            'state_name': 'São Paulo', 'latitude': -23.55, 'longitude': -46.63}}

    def preparar_loja(self):
        self.args.loja = None
        self.args.dados_loja = Path('loja.json')
        self.args.dados_loja.write_text(json.dumps(self.dados_loja()))

    def test_cria_loja_caixa_pedido_e_retoma_sem_duplicar(self):
        self.preparar_loja()
        self.executar()
        self.executar()
        self.assertEqual([x[0] for x in self.mutacoes], [
            '/users/7/stores', '/pos',
            '/instore/orders/qr/seller/collectors/7/pos/maquina01/qrs'])
        self.assertEqual(self.mutacoes[1][1]['store_id'], 123)

    def test_reutiliza_loja_existente_da_conta(self):
        self.preparar_loja()
        self.lojas = [{**self.dados_loja(), 'id': 123}]
        self.executar()
        self.assertEqual(len(self.lojas), 1)
        self.assertEqual(self.mutacoes[0][0], '/pos')

    def test_store_not_found_cria_loja_e_conclui_fluxo(self):
        self.preparar_loja()
        self.erro_busca = (404, 'store_not_found')
        self.executar()
        self.assertEqual(len(self.lojas), 1)
        self.assertEqual(self.mutacoes[0][0], '/users/7/stores')
        self.assertTrue(Path('provisionados/cliente/maquina01/qrcode.svg').is_file())

    def test_outros_erros_de_busca_nao_criam_loja(self):
        self.preparar_loja()
        for erro in ((404, 'route_not_found'), (403, 'forbidden'), (500, 'store_not_found')):
            with self.subTest(erro=erro):
                self.erro_busca = erro
                with self.assertRaises(RuntimeError):
                    self.executar()
                self.assertEqual(self.mutacoes, [])

    def test_endereco_invalido_nao_cria_recursos(self):
        self.preparar_loja()
        dados = self.dados_loja()
        dados['location']['latitude'] = None
        self.args.dados_loja.write_text(json.dumps(dados))
        with self.assertRaisesRegex(ValueError, 'latitude'):
            self.executar()
        self.assertEqual(self.tabelas, {})
        self.assertEqual(self.mutacoes, [])

    def test_loja_divergente_nao_e_modificada(self):
        self.preparar_loja()
        self.lojas = [{**self.dados_loja(), 'id': 123, 'name': 'Outra loja'}]
        with self.assertRaisesRegex(ValueError, 'diverge'):
            self.executar()
        self.assertEqual(self.mutacoes, [])

    def test_403_informa_permissao_sem_expor_corpo_secreto(self):
        # Testa diretamente a chamada com o Client real sob o mock já instalado.
        class BancoRecusado:
            base_url = httpx.URL('https://banco.test')

            def request(self, *args, **kwargs):
                return httpx.Response(403, json={'code': '42501', 'message': 'segredo-nao-exibir'})

        with self.assertRaises(RuntimeError) as erro:
            script.chamar(BancoRecusado(), 'POST', 'overpag_webhooks', json={})
        self.assertIn('003_provisionamento.sql', str(erro.exception))
        self.assertIn('42501', str(erro.exception))
        self.assertNotIn('segredo-nao-exibir', str(erro.exception))

    def test_timeout_identifica_operacao_sem_expor_token(self):
        class SemResposta:
            base_url = httpx.URL('https://api.mercadopago.com')

            def request(self, *args, **kwargs):
                raise httpx.ReadTimeout('segredo-nao-exibir')

        with self.assertRaises(RuntimeError) as erro:
            script.chamar(SemResposta(), 'GET', '/users/7/stores/search')
        self.assertIn('ReadTimeout', str(erro.exception))
        self.assertIn('/users/7/stores/search', str(erro.exception))
        self.assertNotIn('segredo-nao-exibir', str(erro.exception))

    def test_exportacao_local_aceita_formatos_qr_sem_chamadas_externas(self):
        self.executar()
        pasta = Path('provisionados/cliente/maquina01')
        estado = json.loads((pasta/'segredos.json').read_text())
        mutacoes = len(self.mutacoes)
        for caixa in ({'qr_code': 'qr-raiz', 'qr': {'image': 'imagem'}},
                      {'qr_response': {'qr_code': 'qr-v2'}},
                      {'qr': {'code': 'qr-legado'}}):
            estado['caixa'] = caixa
            script.exportar_arquivos(pasta, estado, self.ca.read_text())
            self.assertIn('<svg', (pasta/'qrcode.svg').read_text())
        self.assertEqual(len(self.mutacoes), mutacoes)
