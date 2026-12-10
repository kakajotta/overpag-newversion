import unittest
from unittest.mock import patch

import httpx

from scripts.cadastrar_cliente import cadastrar_dados_da_loja, consultar_cep


CEP_PRACA_DA_SE = {
    'street': 'Praça da Sé',
    'neighborhood': 'Sé',
    'city': 'São Paulo',
    'state': 'SP',
    'location': {'coordinates': {'latitude': '-23.5505', 'longitude': '-46.6333'}},
}


class CepTest(unittest.TestCase):
    def test_consulta_cep_normaliza_hifen(self):
        resposta = httpx.Response(
            200, json=CEP_PRACA_DA_SE, request=httpx.Request('GET', 'https://brasilapi.com.br'),
        )
        with patch('scripts.cadastrar_cliente.httpx.get', return_value=resposta) as consultar:
            self.assertEqual(consultar_cep('01001-000'), CEP_PRACA_DA_SE)
        consultar.assert_called_once_with('https://brasilapi.com.br/api/cep/v2/01001000', timeout=8)

    def test_aceita_endereco_e_coordenadas_sugeridas(self):
        entradas = ['Loja teste', 'LOJA01', '01001000', '', '12', '', '', '', '', 's']
        with patch('builtins.input', side_effect=entradas), patch(
            'scripts.cadastrar_cliente.consultar_cep', return_value=CEP_PRACA_DA_SE
        ):
            local = cadastrar_dados_da_loja()['location']
        self.assertEqual(local, {
            'street_name': 'Praça da Sé', 'street_number': '12', 'city_name': 'São Paulo',
            'state_name': 'São Paulo', 'latitude': -23.5505, 'longitude': -46.6333,
        })

    def test_cep_sem_coordenadas_permite_informar_o_ponto(self):
        entradas = ['Loja teste', 'LOJA01', '01001000', '', '12', '', '', '-23,55', '-46,63', 's']
        with patch('builtins.input', side_effect=entradas), patch(
            'scripts.cadastrar_cliente.consultar_cep', return_value={**CEP_PRACA_DA_SE, 'location': {}}
        ):
            local = cadastrar_dados_da_loja()['location']
        self.assertEqual((local['latitude'], local['longitude']), (-23.55, -46.63))

    def test_editar_endereco_remove_a_sugestao_de_coordenadas(self):
        entradas = ['Loja teste', 'LOJA01', '01001000', 'Outra rua', '12', '', '', '']
        with patch('builtins.input', side_effect=entradas), patch(
            'scripts.cadastrar_cliente.consultar_cep', return_value=CEP_PRACA_DA_SE
        ):
            with self.assertRaisesRegex(ValueError, 'Campo obrigatório: Latitude'):
                cadastrar_dados_da_loja()

    def test_falha_na_consulta_permita_preencher_manualmente(self):
        entradas = [
            'Loja teste', 'LOJA01', '01001000', '', 'Rua Teste', '12', 'São Paulo', 'SP',
            '-23.55', '-46.63', 'n',
        ]
        with patch('builtins.input', side_effect=entradas), patch(
            'scripts.cadastrar_cliente.consultar_cep', side_effect=ValueError('CEP não encontrado')
        ):
            with self.assertRaisesRegex(ValueError, 'Endereço recusado'):
                cadastrar_dados_da_loja()
