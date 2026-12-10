"""Assistente único de cadastro. Execute na raiz: python -m scripts.cadastrar_cliente."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv
from scripts.provisionar_maquina import salvar


def perguntar(texto, padrao=None):
    resposta = input(texto + (f' [{padrao}]' if padrao is not None else '') + ': ').strip()
    if resposta:
        return resposta
    if padrao is not None:
        return str(padrao)
    raise ValueError(f'Campo obrigatório: {texto}')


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
    import re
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
            dados = {'name': perguntar('Nome da loja'),
                     'external_id': perguntar('ID externo da loja (letras e números)'),
                     'location': {'street_name': perguntar('Rua'),
                                  'street_number': perguntar('Número'),
                                  'city_name': perguntar('Cidade'), 'state_name': perguntar('Estado'),
                                  'latitude': float(perguntar('Latitude').replace(',', '.')),
                                  'longitude': float(perguntar('Longitude').replace(',', '.'))}}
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
