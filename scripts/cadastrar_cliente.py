"""Assistente único de cadastro. Execute na raiz: python -m scripts.cadastrar_cliente."""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

from scripts.provisionar_maquina import salvar, validar_loja


ESTADOS = {
    'AC': 'Acre', 'AL': 'Alagoas', 'AP': 'Amapá', 'AM': 'Amazonas',
    'BA': 'Bahia', 'CE': 'Ceará', 'DF': 'Distrito Federal', 'ES': 'Espírito Santo',
    'GO': 'Goiás', 'MA': 'Maranhão', 'MT': 'Mato Grosso', 'MS': 'Mato Grosso do Sul',
    'MG': 'Minas Gerais', 'PA': 'Pará', 'PB': 'Paraíba', 'PR': 'Paraná',
    'PE': 'Pernambuco', 'PI': 'Piauí', 'RJ': 'Rio de Janeiro', 'RN': 'Rio Grande do Norte',
    'RS': 'Rio Grande do Sul', 'RO': 'Rondônia', 'RR': 'Roraima', 'SC': 'Santa Catarina',
    'SP': 'São Paulo', 'SE': 'Sergipe', 'TO': 'Tocantins',
}


def perguntar(texto, padrao=None):
    resposta = input(texto + (f' [{padrao}]' if padrao is not None else '') + ': ').strip()
    if resposta:
        return resposta
    if padrao is not None:
        return str(padrao)
    raise ValueError(f'Campo obrigatório: {texto}')


def consultar_cep(cep):
    if not re.fullmatch(r'[0-9]{5}-?[0-9]{3}', cep):
        raise ValueError('CEP inválido. Use oito dígitos, com ou sem hífen.')

    try:
        resposta = httpx.get(f"https://brasilapi.com.br/api/cep/v2/{cep.replace('-', '')}", timeout=8)
        if resposta.status_code == 404:
            raise ValueError('CEP não encontrado na BrasilAPI.')
        resposta.raise_for_status()
    except httpx.HTTPError:
        raise ValueError('Não foi possível consultar o CEP na BrasilAPI.') from None
    try:
        dados = resposta.json()
    except ValueError:
        raise ValueError('A BrasilAPI retornou uma resposta inválida para o CEP.') from None
    if not isinstance(dados, dict):
        raise ValueError('A BrasilAPI retornou uma resposta inválida para o CEP.')
    return dados


def coordenadas_do_cep(dados):
    local = dados.get('location')
    coordenadas = local.get('coordinates') if isinstance(local, dict) else None
    if not isinstance(coordenadas, dict):
        return None, None

    lat = coordenadas.get('latitude')
    lon = coordenadas.get('longitude')
    if isinstance(lat, bool) or isinstance(lon, bool):
        return None, None
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError, OverflowError):
        return None, None
    if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat != 0 or lon != 0):
        return lat, lon
    return None, None


def cadastrar_dados_da_loja():
    nome = perguntar('Nome da loja')
    external_id = perguntar('ID externo da loja (letras e números)')

    dados = {}
    while cep := perguntar('CEP da loja (Enter para preencher manualmente)', ''):
        try:
            dados = consultar_cep(cep)
            break
        except ValueError as erro:
            print(erro)

    rua_cep = dados.get('street') or None
    cidade_cep = dados.get('city') or None
    estado_cep = ESTADOS.get(dados.get('state'))
    if dados.get('neighborhood'):
        print(f"Bairro encontrado pelo CEP: {dados['neighborhood']}")

    rua = perguntar('Rua', rua_cep)
    numero = perguntar('Número')
    cidade = perguntar('Cidade', cidade_cep)
    estado_informado = perguntar('Estado', estado_cep)
    estado = ESTADOS.get(estado_informado.upper(), estado_informado)
    lat, lon = (None, None)
    if (rua, cidade, estado) == (rua_cep, cidade_cep, estado_cep):
        lat, lon = coordenadas_do_cep(dados)
    if lat is not None:
        print('Coordenadas aproximadas do CEP. Confira no mapa e corrija se necessário.')
    else:
        print('Informe a latitude e a longitude do estabelecimento.')

    loja = {'name': nome, 'external_id': external_id, 'location': {
        'street_name': rua,
        'street_number': numero,
        'city_name': cidade,
        'state_name': estado,
        'latitude': float(perguntar('Latitude', lat).replace(',', '.')),
        'longitude': float(perguntar('Longitude', lon).replace(',', '.')),
    }}
    validar_loja(loja)

    local = loja['location']
    print(f"Endereço: {rua}, {numero} — {cidade}/{estado}")
    print(f"Coordenadas: {local['latitude']}, {local['longitude']}")
    confirmacao = perguntar('Confirmar endereço e coordenadas? (s/n)').casefold()
    if confirmacao not in ('s', 'sim'):
        raise ValueError('Endereço recusado. Nenhum cadastro foi enviado.')
    return loja


def executar():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cliente')
    p.add_argument('--maquina')
    p.add_argument('--dados-loja', type=Path)
    p.add_argument('--renovar-pix', action='store_true')
    p.add_argument('--ca', type=Path, default=Path('/etc/ssl/certs/GTS_Root_R4.pem'))
    a = p.parse_args()
    cliente = a.cliente or perguntar('ID do cliente')
    maquina = a.maquina or perguntar('ID da máquina (somente letras e números)')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', cliente) or not re.fullmatch(r'[A-Za-z0-9]{1,40}', maquina):
        raise ValueError('IDs inválidos.')
    pasta = Path('provisionados')/cliente/maquina
    cmd = [sys.executable, '-m', 'scripts.provisionar_maquina', '--aceitar-legado',
           '--ca', str(a.ca), '--verificar-pix', '--instalar-arduino', '--ativar-rearme']
    if (pasta/'segredos.json').exists():
        cmd += ['--retomar', str(pasta)]
    else:
        pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
        loja_path = a.dados_loja or Path('provisionados')/cliente/'loja.json'
        if not loja_path.exists():
            print('Endereço real para produção; endereço fictício somente em conta de teste.')
            dados = cadastrar_dados_da_loja()
            loja_path.parent.mkdir(parents=True, exist_ok=True)
            salvar(loja_path, json.dumps(dados, ensure_ascii=False, indent=2))
        # Reutiliza a credencial original do webhook do mesmo cliente.
        if not os.environ.get('OVERPAG_TOKEN_WEBHOOK'):
            for estado in (Path('provisionados')/cliente).glob('*/segredos.json'):
                dados = json.loads(estado.read_text())
                if dados['config']['cliente'] == cliente:
                    os.environ['OVERPAG_TOKEN_WEBHOOK'] = dados['token_webhook']
                    break
        cmd += ['--cliente', cliente, '--maquina', maquina, '--dados-loja', str(loja_path),
                '--nome', perguntar('Nome do caixa', 'Calibrador'),
                '--preco', perguntar('Preço', '2.00'), '--segundos', perguntar('Segundos', '240')]
    if a.renovar_pix:
        cmd += ['--renovar-pix']
    return subprocess.run(cmd, check=False).returncode


if __name__ == '__main__':
    load_dotenv()
    try:
        sys.exit(executar())
    except (ValueError, OSError, EOFError) as exc:
        print(f'Erro: {exc}', file=sys.stderr)
        sys.exit(1)
