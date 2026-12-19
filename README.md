# OverPag

Consulte o [manual de instalação e operação](docs/manual-overpag.md) para cadastrar, instalar e acompanhar as máquinas.

Para cadastrar cliente e máquina em um único assistente no computador, execute
`.venv/bin/python -m scripts.cadastrar_cliente`. Ele também verifica a cobrança
Pix e instala os tokens e a CA no sketch, guardando backup do arquivo anterior.
A API inclui o processamento de rearme por padrão; um worker separado é opcional
com `OVERPAG_RUN_REARME=0` no serviço web.

O [painel de máquinas](docs/painel.md) fica em `/painel` e reúne comunicação, rótulos, liberação manual, renovação Pix, reinício e atualização de firmware.

## Estrutura do projeto

```text
backend/              API FastAPI, simulador e worker de rearme
firmware/V5_1_6/      Sketch Arduino e configuração local do ESP32
scripts/              Cadastro de máquinas e geração de QR Code
migrations/           SQL do Supabase, na ordem numérica
tests/                Testes da API, provisionamento, banco e pulsos
docs/                 Guias de publicação e configuração
provisionados/        Arquivos privados gerados localmente (fora do Git)
main.py               Compatibilidade com o comando antigo do Render
render.yaml           Configuração de publicação no Render
```

Execute os comandos Python na raiz do projeto. A API usa `backend.main:app`;
o comando anterior `main:app` continua funcionando no serviço já configurado.
O worker usa `python -m backend.rearmar_pix`, o simulador usa
`uvicorn backend.simulador:app` e o provisionamento usa
`python -m scripts.provisionar_maquina --help`.

Para cadastrar uma máquina, criar o caixa/primeiro pedido no Mercado Pago e gerar
o QR Code e a configuração do ESP32, veja [o script de provisionamento](docs/provisionamento.md).

Use uma API, um projeto Supabase, caixas e terminais de homologação dedicados. Configure o webhook em uma conta de teste do Mercado Pago. Na versão paralela, execute o worker de rearme só com credenciais de caixas de teste. Um rearme atualiza o pedido ativo do caixa no Mercado Pago.

## Produção

O [guia de publicação](docs/producao.md) cobre as duas contas GitHub, o Supabase novo, o Blueprint do Render e o teste de um caixa antes da migração.

## Banco e API em homologação

1. Em um projeto vazio, aplique [a base mínima do banco](migrations/000_schema_base.sql). Para um banco de homologação com as tabelas existentes, confira IDs textuais de posto e cliente, `id_pix` compatível com `bigint` e códigos de voucher únicos por cliente. Cadastre postos de teste dedicados.
2. Aplique [a migração de entrega](migrations/001_entrega_de_servico.sql) e [a migração de credenciais de webhook](migrations/002_credenciais_webhook.sql) com um usuário administrador. Cadastre em `overpag_maquinas` uma linha por `postos.id_posto`, com o SHA-256 hexadecimal de um token aleatório exclusivo de pelo menos 32 caracteres. Guarde o token original para provisionar o ESP32. O rearme fica desabilitado por padrão. Habilite `rearmar_pix` somente no caixa de teste que usa esse fluxo.
3. Configure `SUPABASE_URL` e `SUPABASE_KEY` no ambiente da API. Use uma chave secreta `sb_secret_…` do projeto de homologação. Configure `/readyz` como rota de saúde para checar o acesso ao banco. Use Python 3.12 e execute:

```sh
python -m pip install -r requirements.txt
uvicorn backend.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
```

O serviço web processa o rearme quando `OVERPAG_RUN_REARME=1`. Para usar `python -m backend.rearmar_pix` como processo separado, defina `OVERPAG_RUN_REARME=0` na API. O worker usa a modalidade legada de QR híbrido já usada pelo projeto. Uma tentativa que perde a resposta repete a mesma referência. Valide o comportamento do gateway com a conta de teste. Tarefas pendentes e falhas ficam em `overpag_rearmes`. O webhook de pagamento usa o token daquela conta para verificar o PIX na API do Mercado Pago. Com `OVERPAG_REQUIRE_TOKEN_WEBHOOK=1`, a URL usa uma credencial por conta. Veja [o cadastro do webhook](docs/producao.md#cadastrar-uma-máquina-de-bancada).

## Terminal de homologação

Copie [o arquivo de exemplo](firmware/V5_1_6/overpag_config.example.h) para `firmware/V5_1_6/overpag_config.h` e preencha URL HTTPS, caixa, token, certificado CA em PEM e senha exclusiva do portal Wi-Fi. Se a placa não tiver uma rede salva, ela abre a rede **OverPag** automaticamente. Para reabrir o portal, segure BOOT por quatro segundos com o terminal ocioso. Conecte-se ao ponto de acesso e use o endereço exibido no Monitor Serial a 115200 baud. A compilação exige uma senha de portal com 8 a 63 bytes.

A placa de referência é a DOIT ESP32 DEVKIT V1 com Arduino-ESP32 3.3.7 e as bibliotecas ArduinoJson, LiquidCrystal I2C, WiFiManager e Adafruit NeoPixel. Para compilar no Arduino CLI com essas dependências instaladas:

```sh
arduino-cli compile --fqbn esp32:esp32:esp32doit-devkit-v1 firmware/V5_1_6
```

A API retorna `id_pix` como texto e um `command_id` persistente. Só a tentativa que reserva o comando pode executá-lo. Depois de desligar o relé o ESP32 confirma `concluido`. Se reiniciar após despachar a autorização sem um resultado persistido, o ESP32 reporta `incerto` e não repete o acionamento. Um comando reservado cujo terminal perdeu a NVS requer reconciliação. Examine os comandos em `overpag_comandos` antes de decidir sobre nova prestação do serviço ou estorno.

A telemetria de moedas tem uma fila de 32 eventos persistidos e até 16 aguardando gravação em RAM. O serviço físico continua quando essa capacidade se esgota, com descarte do excedente sinalizado na serial. O piloto não instala OTA remoto nem traz a leitura GM65 e a lógica VIP/Master, ausentes no sketch de origem. A rota de vouchers pode ser testada com um leitor/cliente de homologação: envie um UUID `tentativa` estável por leitura e aguarde o comando no polling. Na emissão PontuaX, mantenha o mesmo UUID no header `Idempotency-Key` em cada retry.

## Verificação

```sh
python -m unittest discover -s tests -p 'test_api.py' -v
```

Para testar o banco, aponte `OVERPAG_TEST_DSN` para **um cluster PostgreSQL temporário e vazio**. A suíte cria tabelas e roles de teste. Ela não deve rodar no banco operacional.

```sh
python -m unittest discover -s tests -p 'test_postgres.py' -v
```

Antes do piloto, teste os quatro caixas da mesma conta e um de outra conta. Corte a rede depois da reserva e depois do resultado, desligue o ESP32 antes e durante a liberação e verifique os estados no banco. Rode o ensaio de concorrência com dois workers em homologação após concluir o teste com um worker.

## Simulador HTTPS para um ESP32

O simulador replica polling, reserva, confirmação e registro de moedas. Ele roda em memória, com um worker, e começa ocioso a cada reinício. Use um ESP32 de bancada. A liberação simulada aciona o relé do terminal que receber o comando.

### Na rede local

Instale os pacotes de `requirements.txt`. No terminal do computador, informe o IPv4 da interface acessível pelo ESP32 na mesma rede. Ele também precisa alcançar um servidor NTP para validar a data dos certificados.

```bash
read -r -p 'IPv4 do computador na rede local: ' ip_overpag
export OVERPAG_SIM_MAQUINA=bancada
export OVERPAG_SIM_TOKEN="$(openssl rand -hex 24)"
export OVERPAG_SIM_OPERADOR_TOKEN="$(openssl rand -hex 24)"
tls_overpag="$(mktemp -d)"

openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj '/CN=OverPag Bancada CA' \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout "$tls_overpag/ca.key" -out "$tls_overpag/ca.crt"
openssl req -new -newkey rsa:2048 -nodes -subj '/CN=OverPag Bancada' \
  -keyout "$tls_overpag/servidor.key" -out "$tls_overpag/servidor.csr"
printf 'subjectAltName=IP:%s\nextendedKeyUsage=serverAuth\n' "$ip_overpag" > "$tls_overpag/servidor.ext"
openssl x509 -req -days 30 -in "$tls_overpag/servidor.csr" -CA "$tls_overpag/ca.crt" \
  -CAkey "$tls_overpag/ca.key" -extfile "$tls_overpag/servidor.ext" -out "$tls_overpag/servidor.crt"

printf 'API: https://%s:8443\nCA pública: %s/ca.crt\nToken de bancada: %s\n' \
  "$ip_overpag" "$tls_overpag" "$OVERPAG_SIM_TOKEN"
python -m uvicorn backend.simulador:app --host "$ip_overpag" --port 8443 --workers 1 \
  --ssl-certfile "$tls_overpag/servidor.crt" --ssl-keyfile "$tls_overpag/servidor.key" &
pid_sim_overpag=$!
```

No `overpag_config.h`, use a URL e o token de bancada mostrados acima e `OVERPAG_MAQUINA = "bancada"`. Cole o conteúdo de `ca.crt` em `OVERPAG_CA` como um literal C++ multilinha `R"PEM(... )PEM"`, mantendo as linhas BEGIN e END do PEM. Grave a placa e conecte-a ao Wi‑Fi. Guarde a chave privada e o token de operador no computador.

Neste mesmo terminal, gere uma liberação de cinco segundos e consulte o resultado:

```bash
curl --fail-with-body --cacert "$tls_overpag/ca.crt" \
  -H "Authorization: Bearer $OVERPAG_SIM_OPERADOR_TOKEN" -X POST \
  "https://$ip_overpag:8443/simulador/liberacao?segundos=5"
curl --fail-with-body --cacert "$tls_overpag/ca.crt" \
  -H "Authorization: Bearer $OVERPAG_SIM_OPERADOR_TOKEN" \
  "https://$ip_overpag:8443/simulador/status"
```

A saída esperada é `concluido` depois que o ESP32 confirma o ciclo. Encerre o processo de bancada com `kill "$pid_sim_overpag"`.

### No Render

Use um serviço novo conectado apenas ao repositório de teste. Para usar uma segunda conta GitHub enquanto a conta Render atual continua vinculada ao GitHub de produção, crie outra conta Render de homologação e autorize nela só o repositório de teste. Configure as três variáveis `OVERPAG_SIM_*` acima e o health check `/healthz`. O Build Command é `pip install -r requirements.txt` e o Start Command é `uvicorn backend.simulador:app --host 0.0.0.0 --port $PORT --workers 1`. Use a URL HTTPS do serviço no ESP32 e a CA pública correspondente ao certificado apresentado pelo serviço.
