"""Provisionamento local para o fluxo QR híbrido legado do OverPag.

Não execute em um caixa em operação. Use --help e docs/provisionamento.md.
"""
import argparse
import base64
import binascii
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


def chamar(client, metodo, caminho, *, vazio_quando=None, **kwargs):
    print(f'API: {client.base_url.host} {metodo} {caminho}', flush=True)
    try:
        resposta = client.request(metodo, caminho, **kwargs)
    except httpx.RequestError as exc:
        motivo = ('tempo de resposta esgotado' if isinstance(exc, httpx.TimeoutException)
                  else 'falha de conexão/DNS/TLS' if isinstance(exc, httpx.ConnectError)
                  else 'conexão interrompida ou resposta HTTP inválida')
        raise RuntimeError(
            f'{client.base_url.host}: {metodo} {caminho}: {type(exc).__name__} '
            f'({motivo}). Estado local preservado; não apague a pasta provisionados.'
        ) from None
    if not resposta.is_success:
        # Exibe operação e códigos, nunca corpo bruto, headers ou query com tokens.
        codigos = []
        try:
            erro = resposta.json()
            if isinstance(erro, dict):
                for valor in (erro.get('code'), erro.get('error')):
                    if isinstance(valor, str) and re.fullmatch(r'[A-Za-z0-9_]{1,80}', valor):
                        codigos.append(valor)
        except ValueError:
            pass
        if resposta.status_code == 404 and vazio_quando is not None and vazio_quando in codigos:
            return {'results': []}
        detalhe = f' Código: {", ".join(codigos)}.' if codigos else ''
        dica = ' Confira credenciais e compatibilidade da API.'
        if resposta.status_code == 403 and caminho in ('postos', 'overpag_webhooks') and metodo == 'POST':
            dica = (' Inserção recusada pelo Supabase. Execute migrations/003_provisionamento.sql '
                    'no SQL Editor do mesmo projeto e use uma chave secreta/service_role.')
        raise RuntimeError(f'{client.base_url.host}: {metodo} {caminho}: '
                           f'HTTP {resposta.status_code}.{detalhe}{dica}')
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


def validar_loja(dados):
    if not isinstance(dados, dict) or not isinstance(dados.get('location'), dict):
        raise ValueError('Dados da loja precisam conter location com o endereço real.')
    if not isinstance(dados.get('name'), str) or not dados['name'].strip():
        raise ValueError('Informe o nome da loja.')
    if not isinstance(dados.get('external_id'), str) or not re.fullmatch(r'[A-Za-z0-9]{1,60}', dados['external_id']):
        raise ValueError('external_id da loja: de 1 a 60 letras/números.')
    local = dados['location']
    for campo in ('street_number', 'street_name', 'city_name', 'state_name'):
        if not isinstance(local.get(campo), str) or not local[campo].strip():
            raise ValueError(f'Informe location.{campo} como texto.')
    for campo, limite in (('latitude', 90), ('longitude', 180)):
        valor = local.get(campo)
        if isinstance(valor, bool) or not isinstance(valor, (float, int)) or not -limite <= valor <= limite:
            raise ValueError(f'Informe location.{campo} como coordenada numérica válida.')


def criar_ou_buscar_loja(mp, coletor, dados):
    caminho = f'/users/{coletor}/stores'
    resposta = chamar(mp, 'GET', caminho+'/search',
                      params={'external_id': dados['external_id']},
                      vazio_quando='store_not_found')
    lojas = [x for x in resposta.get('results', []) if x.get('external_id') == dados['external_id']]
    if len(lojas) > 1:
        raise ValueError('Mais de uma loja com o mesmo external_id; revise no Mercado Pago.')
    if lojas:
        loja = lojas[0]
        if (loja.get('name') != dados['name'] or any(
                loja.get('location', {}).get(campo) != dados['location'][campo]
                for campo in ('latitude', 'longitude'))):
            raise ValueError('Loja existente diverge do nome/localização informados; não foi alterada.')
        return loja
    return chamar(mp, 'POST', caminho, json=dados)


def exportar_arquivos(pasta, estado, ca):
    """Recupera os arquivos locais sem chamadas ao MP ou ao banco."""
    caixa = estado['caixa']
    qr = caixa.get('qr') or {}
    qr_response = caixa.get('qr_response') or {}
    codigo = caixa.get('qr_code') or qr_response.get('qr_code') or qr.get('code') or qr.get('qr_code')
    if not isinstance(codigo, str) or not codigo.strip():
        raise RuntimeError('Caixa criado, mas a resposta não trouxe qr_code. '
                           'Estado preservado em segredos.json; não recrie o caixa.')
    config = estado['config']
    webhook = f"{config['api']}/webhook/{config['cliente']}/{estado['token_webhook']}"
    imagem = qrcode.make(codigo, image_factory=qrcode.image.svg.SvgPathImage)
    salvar(pasta/'qrcode.svg', imagem.to_string().decode())
    salvar(pasta/'webhook.txt', webhook+'\n')
    cabecalho = ('#pragma once\n' + '\n'.join(
        f'constexpr char {campo}[] = {json.dumps(valor)};' for campo, valor in (
            ('OVERPAG_API', config['api']), ('OVERPAG_MAQUINA', config['maquina']),
            ('OVERPAG_TOKEN', estado['token_maquina']),
            ('OVERPAG_PORTAL_PASSWORD', estado['senha_portal']))) +
        '\nconstexpr char OVERPAG_CA[] = R"PEM(\n'+ca.strip()+'\n)PEM";\n')
    salvar(pasta/'overpag_config.h', cabecalho)


def verificar_pix(client, codigo, preco):
    if codigo[-8:-4] != '6304' or f'{binascii.crc_hqx(codigo[:-4].encode(), 0xffff):04X}' != codigo[-4:].upper():
        raise ValueError('CRC do QR Pix inválido.')
    i = 0
    url = None
    while i < len(codigo):
        tag, n = codigo[i:i+2], int(codigo[i+2:i+4])
        valor = codigo[i+4:i+4+n]
        i += 4+n
        if tag == '26':
            j = 0
            while j < len(valor):
                campo, tamanho = valor[j:j+2], int(valor[j+2:j+4])
                if campo == '25':
                    url = 'https://' + valor[j+4:j+4+tamanho]
                j += 4+tamanho
    if not url or urlparse(url).hostname not in ('pix-qr.mercadopago.com', 'pix-qr-h.mercadopago.com'):
        raise ValueError('QR não contém URL Pix reconhecida do Mercado Pago.')
    # Cliente independente sem bearer. A URL pública não recebe credenciais MP.
    resposta = client.get(url)
    resposta.raise_for_status()
    dados = json.loads(base64.urlsafe_b64decode(resposta.text.split('.')[1]+'==='))
    # A consulta HTTPS confirma os dados publicados; não valida assinatura JWS offline.
    if dados.get('status') != 'ATIVA' or Decimal(dados['valor']['original']) != Decimal(str(preco)) or not dados.get('chave'):
        raise ValueError('Cobrança Pix não está ativa, sem chave ou com valor divergente.')
    return {'status': dados['status'], 'valor': dados['valor']['original'],
            'expiracao_segundos': dados.get('calendario', {}).get('expiracao')}


def instalar_arduino(pasta, destino):
    destino = Path(destino)
    if not (destino/'V5_1_6.ino').is_file():
        raise ValueError('Pasta do Arduino não contém V5_1_6.ino.')
    arquivo = destino/'overpag_config.h'
    novo = (pasta/'overpag_config.h').read_text()
    if arquivo.exists() and arquivo.read_text() != novo:
        backup = pasta/f'overpag_config.anterior.{uuid4().hex}.h'
        salvar(backup, arquivo.read_text())
    salvar(arquivo, novo)
    print(f'Configuração instalada no sketch: {destino.resolve()}')


def argumentos():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--retomar', type=Path, help='Pasta privada de uma máquina já cadastrada')
    p.add_argument('--renovar-pix', action='store_true', help='Substitui o pedido ativo do caixa de teste')
    p.add_argument('--instalar-arduino', action='store_true', help='Copia configuração com backup para o sketch')
    p.add_argument('--sketch', type=Path, default=Path(__file__).resolve().parents[1]/'firmware/V5_1_6')
    p.add_argument('--verificar-pix', action='store_true', help='Consulta cobrança Pix pública e valida estado/valor')
    p.add_argument('--maquina', help='ID único, letras/números, até 40 caracteres')
    p.add_argument('--cliente', help='Mesmo id_cliente usado no webhook')
    loja = p.add_mutually_exclusive_group()
    loja.add_argument('--loja', help='ID numérico da loja já criada no Mercado Pago')
    loja.add_argument('--dados-loja', type=Path, help='JSON com nome, external_id e endereço para criar/reutilizar loja')
    p.add_argument('--nome', default='Calibrador')
    p.add_argument('--preco', default='2.00')
    p.add_argument('--segundos', type=int, default=240)
    p.add_argument('--servico', default='calibrador')
    p.add_argument('--api', default='https://overpag-newversion.onrender.com')
    p.add_argument('--ca', type=Path, default=Path('/etc/ssl/certs/GTS_Root_R4.pem'), help='CA PEM da API HTTPS')
    p.add_argument('--rearme', action='store_true', help='Exige python -m backend.rearmar_pix rodando no Render')
    p.add_argument('--ativar-rearme', action='store_true', help='Habilita rearme da máquina cadastrada')
    p.add_argument('--aceitar-legado', action='store_true',
                   help='Confirma uso da API híbrida legada compatível com este backend')
    a = p.parse_args()
    if a.retomar:
        estado = json.loads((a.retomar/'segredos.json').read_text())
        for campo, valor in estado['config'].items():
            if campo != 'dados_loja':
                setattr(a, campo, valor)
        if 'dados_loja' in estado['config']:
            a.dados_loja = a.retomar/'loja.json'
            salvar(a.dados_loja, json.dumps(estado['config']['dados_loja']))
    if not a.maquina or not a.cliente or not (a.loja or a.dados_loja):
        p.error('Informe máquina, cliente e loja/dados-loja, ou use --retomar PASTA.')
    if not a.aceitar_legado:
        p.error('Informe --aceitar-legado para o backend atual.')
    return a


def executar(a):
    if not re.fullmatch(r'[A-Za-z0-9]{1,40}', a.maquina):
        raise ValueError('Use somente letras/números no ID da máquina (até 40).')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', a.cliente) or (a.loja is not None and not a.loja.isdecimal()):
        raise ValueError('Cliente ou ID da loja inválido.')
    dados_loja = None
    if not a.loja:
        dados_loja = json.loads(a.dados_loja.read_text())
        validar_loja(dados_loja)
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
    mp_token = os.environ.get('MP_ACCESS_TOKEN')
    if not mp_token:
        headers_token = {'apikey': chave}
        if not chave.startswith('sb_secret_'):
            headers_token['Authorization'] = 'Bearer '+chave
        with httpx.Client(base_url=os.environ['SUPABASE_URL'].rstrip('/')+'/rest/v1/', headers=headers_token, timeout=30) as b:
            filtros = {'id_cliente':'eq.'+a.cliente, 'select':'access_token',
                       'access_token':'not.is.null', 'limit':1}
            if getattr(a, 'retomar', None):
                filtros['id_posto'] = 'eq.'+a.maquina
            linhas = chamar(b, 'GET', 'postos', params=filtros)
            mp_token = linhas[0].get('access_token') if linhas else None
    mp_token = mp_token or getpass('Access token do Mercado Pago: ')
    if not mp_token:
        raise ValueError('Informe o access token do Mercado Pago.')
    pasta = Path('provisionados') / a.cliente / a.maquina
    pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
    estado_path = pasta / 'segredos.json'
    identidade = dict(maquina=a.maquina, cliente=a.cliente, loja=a.loja,
                      preco=str(preco), segundos=a.segundos, api=a.api.rstrip('/'),
                      servico=a.servico, nome=a.nome, rearme=a.rearme)
    if dados_loja is not None:
        identidade['dados_loja'] = dados_loja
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
        existentes = chamar(banco, 'GET', 'overpag_maquinas', params={'id_maquina':'eq.'+a.maquina,'select':'*'})
        if existentes and existentes[0].get('token_sha256') == sha(estado['token_maquina']):
            if existentes[0].get('rearmar_pix') or getattr(a, 'ativar_rearme', False):
                if not existentes[0].get('rearmar_pix'):
                    chamar(banco, 'PATCH', 'overpag_maquinas', params={'id_maquina':'eq.'+a.maquina}, json={'rearmar_pix':True})
                a.rearme = True
                estado['config']['rearme'] = True
                salvar(estado_path, json.dumps(estado, indent=2))
        elif not existentes and getattr(a, 'ativar_rearme', False):
            a.rearme = True
            estado['config']['rearme'] = True
            salvar(estado_path, json.dumps(estado, indent=2))
        garantir(banco, 'overpag_maquinas', 'id_maquina', a.maquina,
                 {'id_maquina': a.maquina, 'token_sha256': sha(estado['token_maquina']),
                  'habilitada': True, 'rearmar_pix': a.rearme})
        if dados_loja is not None:
            if 'loja_criada' not in estado:
                estado['loja_criada'] = criar_ou_buscar_loja(mp, coletor, dados_loja)
                salvar(estado_path, json.dumps(estado, indent=2))
            loja_id = str(estado['loja_criada']['id'])
        else:
            loja = chamar(mp, 'GET', f'/stores/{quote(a.loja, safe="")}')
            if str(loja.get('user_id')) != coletor:
                raise ValueError('A loja não pertence à conta informada.')
            loja_id = a.loja
        if 'caixa' not in estado:
            encontrados = chamar(mp, 'GET', '/pos', params={'external_id': a.maquina})
            caixas = [x for x in encontrados.get('results', []) if x.get('external_id') == a.maquina]
            if caixas:
                # Não substitui pedido de um caixa que já existia antes deste script.
                raise ValueError('Caixa já existe no Mercado Pago. Não foi alterado. '
                                 'Use outro ID para um caixa novo.')
            estado['caixa'] = chamar(mp, 'POST', '/pos', json={
                'name': a.nome, 'fixed_amount': True, 'store_id': int(loja_id),
                'external_id': a.maquina}, headers={'X-Idempotency-Key': estado['pedido']})
            salvar(estado_path, json.dumps(estado, indent=2))
        webhook = f"{a.api.rstrip('/')}/webhook/{a.cliente}/{estado['token_webhook']}"
        if getattr(a, 'renovar_pix', False) and estado.get('pedido_criado'):
            estado.setdefault('historico_pedidos', []).append(estado['pedido'])
            estado['pedido'] = str(uuid4())
            estado['pedido_criado'] = False
            salvar(estado_path, json.dumps(estado, indent=2))
        if not estado.get('pedido_criado'):
            valor = float(preco)
            estado['resposta_pedido'] = chamar(mp, 'PUT', f'/instore/orders/qr/seller/collectors/{coletor}/pos/{a.maquina}/qrs',
                   json={'external_reference': a.maquina+'_'+estado['pedido'],
                         'title': a.nome, 'description': 'Tempo de calibrador',
                         'notification_url': webhook, 'total_amount': valor,
                         'expiration_date': (datetime.now(timezone.utc)+timedelta(days=1)).isoformat(timespec='milliseconds'),
                         'items': [{'title': a.nome, 'unit_price': valor, 'quantity': 1,
                                    'unit_measure': 'unit', 'total_amount': valor}]})
            estado['pedido_criado'] = True
            salvar(estado_path, json.dumps(estado, indent=2))
        if getattr(a, 'verificar_pix', False):
            atual = chamar(mp, 'GET', f"/pos/{estado['caixa']['id']}")
            estado['caixa'] = atual
            with httpx.Client(timeout=30) as publico:
                resultado = verificar_pix(publico, atual['qr_code'], preco)
            salvar(pasta/'verificacao_pix.json', json.dumps(resultado, indent=2))
            salvar(estado_path, json.dumps(estado, indent=2))
            print('Pix publicado: ATIVA; valor conferido. Liquidação bancária ainda requer pagamento.')
        exportar_arquivos(pasta, estado, ca)
        if getattr(a, 'instalar_arduino', False):
            instalar_arduino(pasta, a.sketch)
    print(f'Cadastro e pedido criados. Arquivos privados: {pasta.resolve()}')
    print(f'Loja Mercado Pago: {loja_id}')
    print('Grave o sketch no ESP32 pelo Arduino IDE.' if getattr(a, 'instalar_arduino', False) else
          'Copie overpag_config.h para a pasta do sketch e grave o ESP32.')
    print('Configure notificações payment no painel MP usando webhook.txt.')
    print('Valide /readyz e o polling da máquina antes de receber pagamentos.')
    print('Rearme habilitado: requer API atualizada com OVERPAG_RUN_REARME=1 (ou worker separado).' if a.rearme else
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
