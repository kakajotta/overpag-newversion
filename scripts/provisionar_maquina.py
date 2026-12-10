"""Provisionamento local para o fluxo QR híbrido legado do OverPag.

Não execute em um caixa em operação. Use --help e docs/provisionamento.md.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from getpass import getpass
from pathlib import Path
from urllib.parse import quote, urlparse
from uuid import uuid4

import httpx
import qrcode
import qrcode.image.svg
from dotenv import load_dotenv


def sha(token):
    return hashlib.sha256(token.encode()).hexdigest()


def salvar(path, texto):
    """Escrita atômica e privada inclusive para tokens e configuração do ESP32."""
    temporario = path.with_name(path.name + '.tmp')
    fd = os.open(temporario, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as arquivo:
        arquivo.write(texto)
    os.replace(temporario, path)


def chamar(client, metodo, caminho, **kwargs):
    resposta = client.request(metodo, caminho, **kwargs)
    if not resposta.is_success:
        # Não exibe corpo/URL: podem conter tokens, webhook ou dados privados.
        raise RuntimeError(f'{client.base_url.host}: HTTP {resposta.status_code}. '
                           'Confira credenciais, permissões e compatibilidade da API.')
    return resposta.json() if resposta.content else None


def garantir(banco, tabela, chave, valor, dados):
    linhas = chamar(banco, 'GET', tabela, params={chave: f'eq.{valor}', 'select': '*'})
    if linhas:
        atual = linhas[0]
        for campo, esperado in dados.items():
            recebido = atual.get(campo)
            igual = (Decimal(str(recebido)) == Decimal(str(esperado))
                     if campo == 'preco_pix' else recebido == esperado)
            if not igual:
                raise RuntimeError(f'{tabela}: cadastro existente diverge no campo {campo}. '
                                   'Nenhum registro existente será sobrescrito.')
        return
    chamar(banco, 'POST', tabela, json=dados)


def argumentos():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--maquina', required=True, help='ID único, letras/números, até 40 caracteres')
    p.add_argument('--cliente', required=True, help='Mesmo id_cliente usado no webhook')
    p.add_argument('--loja', required=True, help='ID numérico da loja já criada no Mercado Pago')
    p.add_argument('--nome', default='Calibrador')
    p.add_argument('--preco', default='2.00')
    p.add_argument('--segundos', type=int, default=240)
    p.add_argument('--servico', default='calibrador')
    p.add_argument('--api', default='https://overpag-newversion.onrender.com')
    p.add_argument('--ca', type=Path, required=True, help='CA PEM da API HTTPS, verificada pelo operador')
    p.add_argument('--rearme', action='store_true', help='Exige python -m backend.rearmar_pix rodando no Render')
    p.add_argument('--aceitar-legado', action='store_true', required=True,
                   help='Confirma uso da API híbrida legada compatível com este backend')
    return p.parse_args()


def executar(a):
    if not re.fullmatch(r'[A-Za-z0-9]{1,40}', a.maquina):
        raise ValueError('Use somente letras/números no ID da máquina (até 40).')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', a.cliente) or not a.loja.isdecimal():
        raise ValueError('Cliente ou ID da loja inválido.')
    preco = Decimal(a.preco.replace(',', '.'))
    if not preco.is_finite() or not 0 < preco < Decimal('10000000000') or preco.as_tuple().exponent < -2:
        raise ValueError('Preço positivo, com até duas casas decimais.')
    if not 1 <= a.segundos <= 3600 or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', a.servico):
        raise ValueError('Duração entre 1 e 3600 segundos; serviço inválido.')
    if not re.fullmatch(r'[A-Za-z0-9 _-]{1,45}', a.nome) or a.nome != a.nome.strip():
        raise ValueError('Nome: até 45 letras/números, espaços internos, _ ou -.')
    for url in (a.api, os.environ['SUPABASE_URL']):
        parsed = urlparse(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
            raise ValueError('URLs devem ser HTTPS, sem caminho, credenciais ou parâmetros.')
    ca = a.ca.read_text().strip()
    if not ca.startswith('-----BEGIN CERTIFICATE-----') or not ca.endswith('-----END CERTIFICATE-----'):
        raise ValueError('CA deve ser um certificado PEM completo.')
    chave = os.environ['SUPABASE_KEY']
    if not chave or chave.startswith('sb_publishable_'):
        raise ValueError('SUPABASE_KEY precisa ser secreta/service_role.')
    mp_token = os.environ.get('MP_ACCESS_TOKEN') or getpass('Access token do Mercado Pago: ')
    if not mp_token:
        raise ValueError('Informe o access token do Mercado Pago.')
    pasta = Path('provisionados') / a.cliente / a.maquina
    pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
    estado_path = pasta / 'segredos.json'
    identidade = dict(maquina=a.maquina, cliente=a.cliente, loja=a.loja,
                      preco=str(preco), segundos=a.segundos, api=a.api.rstrip('/'),
                      servico=a.servico, nome=a.nome, rearme=a.rearme)
    if estado_path.exists():
        estado = json.loads(estado_path.read_text())
        if estado['config'] != identidade:
            raise ValueError('Os parâmetros diferem do provisionamento salvo nesta pasta.')
    else:
        estado = {'config': identidade,
                  'token_maquina': os.environ.get('OVERPAG_TOKEN_MAQUINA') or secrets.token_hex(32),
                  'token_webhook': os.environ.get('OVERPAG_TOKEN_WEBHOOK') or getpass(
                      'Token ORIGINAL do webhook existente (Enter para criar um novo): ') or secrets.token_hex(32),
                  'senha_portal': secrets.token_hex(8), 'pedido': str(uuid4())}
        for campo in ('token_maquina', 'token_webhook'):
            if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', estado[campo]):
                raise ValueError('Tokens precisam ter de 32 a 128 caracteres seguros para URL.')
        salvar(estado_path, json.dumps(estado, indent=2))
    headers = {'apikey': chave}
    if not chave.startswith('sb_secret_'):
        headers['Authorization'] = f'Bearer {chave}'
    with httpx.Client(base_url=os.environ['SUPABASE_URL'].rstrip('/')+'/rest/v1/',
                      headers=headers, timeout=30) as banco, httpx.Client(
                          base_url='https://api.mercadopago.com',
                          headers={'Authorization': f'Bearer {mp_token}'}, timeout=30) as mp:
        usuario = chamar(mp, 'GET', '/users/me')
        coletor = str(usuario['id'])
        # Uma pasta de estado nunca pode ser reutilizada para outra conta MP.
        if estado.get('coletor', coletor) != coletor:
            raise ValueError('O access token pertence a outra conta Mercado Pago.')
        estado['coletor'] = coletor
        salvar(estado_path, json.dumps(estado, indent=2))
        # Valida o schema antes de criar recursos no Mercado Pago.
        for tabela in ('postos', 'overpag_maquinas', 'overpag_webhooks'):
            chamar(banco, 'GET', tabela, params={'select': '*', 'limit': 0})
        garantir(banco, 'overpag_webhooks', 'id_cliente', a.cliente,
                 {'id_cliente': a.cliente, 'token_sha256': sha(estado['token_webhook'])})
        garantir(banco, 'postos', 'id_posto', a.maquina,
                 {'id_posto': a.maquina, 'id_cliente': a.cliente, 'tipo_servico': a.servico,
                  'preco_pix': str(preco), 'tempo_segundos': a.segundos, 'access_token': mp_token})
        garantir(banco, 'overpag_maquinas', 'id_maquina', a.maquina,
                 {'id_maquina': a.maquina, 'token_sha256': sha(estado['token_maquina']),
                  'habilitada': True, 'rearmar_pix': a.rearme})
        loja = chamar(mp, 'GET', f'/stores/{quote(a.loja, safe="")}')
        if str(loja.get('user_id')) != coletor:
            raise ValueError('A loja não pertence à conta informada.')
        if 'caixa' not in estado:
            encontrados = chamar(mp, 'GET', '/pos', params={'external_id': a.maquina})
            caixas = [x for x in encontrados.get('results', []) if x.get('external_id') == a.maquina]
            if caixas:
                # Não substitui pedido de um caixa que já existia antes deste script.
                raise ValueError('Caixa já existe no Mercado Pago. Não foi alterado. '
                                 'Use outro ID para um caixa novo.')
            estado['caixa'] = chamar(mp, 'POST', '/pos', json={
                'name': a.nome, 'fixed_amount': True, 'store_id': int(a.loja),
                'external_id': a.maquina}, headers={'X-Idempotency-Key': estado['pedido']})
            salvar(estado_path, json.dumps(estado, indent=2))
        webhook = f"{a.api.rstrip('/')}/webhook/{a.cliente}/{estado['token_webhook']}"
        if not estado.get('pedido_criado'):
            valor = float(preco)
            chamar(mp, 'PUT', f'/instore/orders/qr/seller/collectors/{coletor}/pos/{a.maquina}/qrs',
                   json={'external_reference': a.maquina+'_'+estado['pedido'],
                         'title': a.nome, 'description': 'Tempo de calibrador',
                         'notification_url': webhook, 'total_amount': valor,
                         'expiration_date': (datetime.now(timezone.utc)+timedelta(days=30)).isoformat(timespec='milliseconds'),
                         'items': [{'title': a.nome, 'unit_price': valor, 'quantity': 1,
                                    'unit_measure': 'unit', 'total_amount': valor}]})
            estado['pedido_criado'] = True
            salvar(estado_path, json.dumps(estado, indent=2))
        qr = estado['caixa'].get('qr', {})
        codigo = qr.get('code') or qr.get('qr_code')
        if not codigo:
            raise RuntimeError('Caixa criado, mas a resposta não trouxe qr.code. '
                               'Consulte o caixa no painel; estado preservado em segredos.json.')
        imagem = qrcode.make(codigo, image_factory=qrcode.image.svg.SvgPathImage)
        salvar(pasta/'qrcode.svg', imagem.to_string().decode())
        salvar(pasta/'webhook.txt', webhook+'\n')
        config = ('#pragma once\n' + '\n'.join(
            f'constexpr char {campo}[] = {json.dumps(valor)};' for campo, valor in (
                ('OVERPAG_API', a.api.rstrip('/')), ('OVERPAG_MAQUINA', a.maquina),
                ('OVERPAG_TOKEN', estado['token_maquina']),
                ('OVERPAG_PORTAL_PASSWORD', estado['senha_portal']))) +
            '\nconstexpr char OVERPAG_CA[] = R"PEM(\n'+ca+'\n)PEM";\n')
        salvar(pasta/'overpag_config.h', config)
    print(f'Cadastro e pedido criados. Arquivos privados: {pasta.resolve()}')
    print('Copie overpag_config.h para a pasta do sketch e grave o ESP32.')
    print('Configure notificações payment no painel MP usando webhook.txt.')
    print('Valide /readyz e o polling da máquina antes de receber pagamentos.')
    print('Rearme: execute python -m backend.rearmar_pix em processo separado.' if a.rearme else
          'Pedido inicial pronto; sem rearme automático após o pagamento.')


if __name__ == '__main__':
    load_dotenv()
    try:
        executar(argumentos())
    except (ValueError, InvalidOperation, KeyError, OSError, httpx.HTTPError, RuntimeError) as exc:
        if isinstance(exc, httpx.HTTPError):
            print('Falha de comunicação; estado local preservado. Execute novamente com os mesmos parâmetros.', file=sys.stderr)
        else:
            print(f'Erro: {exc}', file=sys.stderr)
        sys.exit(1)
