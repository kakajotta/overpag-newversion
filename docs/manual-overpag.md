# Manual de instalação e operação do OverPag

Este manual acompanha o trabalho de quem cadastra o estabelecimento, configura o ESP32 e atende o posto quando uma cobrança ou máquina precisa de acompanhamento. A rotina é preparar a API e o banco, cadastrar um caixa, gravar o terminal, testar a liberação e entregar ao posto o QR Code daquele caixa.

## 1. Como o OverPag funciona

Cada máquina tem um ESP32, um identificador próprio e um caixa correspondente no Mercado Pago. Várias máquinas podem usar a mesma conta Mercado Pago. Dentro do OverPag, cada uma mantém seu identificador, seu QR Code e sua credencial de terminal.

| Componente | Função |
| --- | --- |
| ESP32 | Lê o moedeiro, controla o relé, consulta comandos pela internet e confirma a execução. |
| Mercado Pago | Recebe o PIX e envia a notificação da transação. |
| API no Render | Confirma o pagamento no Mercado Pago, entrega comandos ao ESP32 e processa o rearme do QR. |
| Supabase | Mantém máquinas, credenciais, pagamentos, comandos, telemetria e histórico de rearme. |
| Assistente de cadastro | Cadastra loja e caixa, gera a configuração do ESP32 e salva o QR Code e os arquivos locais. |

Por moedas, o controle físico acontece na placa. O firmware converte cada par de pulsos aceitos em um crédito de R$ 2,00. A duração é proporcional ao preço e ao tempo configurados, com referência inicial de R$ 2,00 e 240 segundos. A máquina pode continuar aceitando moedas quando a conexão cai. A telemetria aguarda na fila até o retorno da rede.

Por PIX, a API consulta o Mercado Pago e cria um comando para o caixa correto quando o pagamento está aprovado, em reais e atende ao preço daquela máquina. O ESP32 reserva o comando, aciona o relé pelo tempo recebido e confirma depois de desligá-lo. O rearme prepara o pedido que receberá a próxima cobrança. A API também oferece emissão PontuaX e resgate de vouchers. A leitura GM65, o acesso VIP/Master e o OTA remoto dependem de implementação no firmware atual.

## 2. Preparar o ambiente

### API e banco

Em um ambiente novo, siga a ordem do [guia de produção](producao.md). Use um repositório GitHub, um serviço Render e um projeto Supabase destinados àquele ambiente. Para homologação, use também caixas de teste separados dos caixas em campo.

Execute no SQL Editor do Supabase somente as migrações que ainda faltam, em ordem:

1. [000 Schema base](../migrations/000_schema_base.sql) cria postos, pagamentos e vouchers.
2. [001 Entrega de serviço](../migrations/001_entrega_de_servico.sql) instala a fila de comandos, as funções do PIX e as permissões.
3. [002 Credenciais de webhook](../migrations/002_credenciais_webhook.sql) habilita o cadastro das credenciais das notificações.
4. [003 Provisionamento](../migrations/003_provisionamento.sql) concede ao assistente as permissões de inserção que ele usa.

Para publicar, use o [Blueprint do Render](../render.yaml). Quando a API estiver no ar, teste `/healthz` e `/readyz` na URL publicada. A primeira rota indica que a API responde. A segunda testa o acesso do backend ao Supabase.

### Computador de cadastro

Abra um terminal na raiz do repositório. Crie o ambiente virtual se a pasta `.venv` ainda não existir e instale as dependências:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-provisionamento.txt
```

Preencha o arquivo local `.env` na raiz do projeto. Use o mesmo projeto Supabase que o Render usa.

| Variável | Valor |
| --- | --- |
| `SUPABASE_URL` | URL do projeto Supabase. |
| `SUPABASE_KEY` | Chave secreta do Supabase, normalmente `sb_secret_…`. |
| `MP_ACCESS_TOKEN` | Opcional. Credencial da conta Mercado Pago. O assistente tenta reutilizar a credencial cadastrada para o cliente e pede o token quando necessário. |

A credencial do ESP32 é diferente da chave do Supabase e do token do Mercado Pago. O script gera o token do terminal, guarda o original no cabeçalho privado e registra o SHA-256 no banco. A URL do webhook carrega uma credencial própria. Cadastros devem usar a CA pública correta da URL HTTPS da API. Se for preciso indicar outro arquivo PEM, use `--ca CAMINHO_DO_PEM`.

## 3. Cadastrar loja e máquina

Execute na raiz:

```bash
.venv/bin/python -m scripts.cadastrar_cliente
```

Você também pode informar os identificadores na linha de comando:

```bash
.venv/bin/python -m scripts.cadastrar_cliente \
  --cliente postoexemplo --maquina maquina01
```

1. Digite o ID do cliente e um ID único para a máquina. O ID da máquina usa letras e números e será o `external_id` do caixa no Mercado Pago.
2. No primeiro cadastro do estabelecimento, informe o nome da loja, um ID externo estável e o CEP. O assistente consulta rua, bairro, cidade, estado e, quando disponíveis, latitude e longitude. Informe o número e confira o ponto no mapa. As coordenadas do CEP podem ser aproximadas. Se a consulta falhar ou não oferecer coordenadas, preencha os dados solicitados manualmente.
3. Informe o nome do caixa, o preço e a duração em segundos. O assistente usa R$ 2,00 e 240 segundos como valores iniciais.
4. Confirme a credencial da conta Mercado Pago quando o assistente pedir. Ele cadastra as referências no Supabase, cria ou reutiliza a loja e prepara o caixa e o pedido inicial.
5. Procure pela mensagem `Pix publicado: ATIVA; valor conferido`. Ela confirma o estado e o valor da cobrança consultada. Teste uma transação de ponta a ponta para confirmar a liquidação, a entrega do comando e o acionamento.

Para adicionar outra máquina no mesmo estabelecimento, use o mesmo ID de cliente e um novo ID de máquina. O assistente reutiliza os dados da loja e, quando disponível na pasta local, a credencial de webhook desse cliente.

## 4. Onde ficam o QR Code e os arquivos do cadastro

Os arquivos ficam no computador que rodou o assistente. A pasta `provisionados/` está na raiz do projeto e é ignorada pelo Git. Cada cliente tem sua pasta e cada máquina tem uma subpasta própria.

```text
provisionados/
└── postoexemplo/
    ├── loja.json
    └── maquina01/
        ├── qrcode.svg
        ├── overpag_config.h
        ├── webhook.txt
        ├── segredos.json
        ├── verificacao_pix.json
        ├── loja.json
        └── overpag_config.anterior.<id>.h
```

| Arquivo | Quando aparece e como usar |
| --- | --- |
| `CLIENTE/loja.json` | Endereço e identificação da loja compartilhados pelas máquinas desse cliente. É gravado quando o assistente coleta os dados da loja. |
| `qrcode.svg` | QR Code do caixa para abrir, imprimir e instalar na máquina correspondente. Confira o ID do caixa antes de enviar à gráfica ou ao posto. |
| `overpag_config.h` | URL da API, ID da máquina, token do ESP32, senha do portal Wi‑Fi e CA pública. O assistente também instala uma cópia na pasta do sketch. |
| `webhook.txt` | Endereço de notificações do cliente para configurar no Mercado Pago. A URL completa é uma credencial privada. |
| `segredos.json` | Tokens originais e progresso do cadastro. Permite retomar sem criar um caixa duplicado. |
| `verificacao_pix.json` | Resultado da consulta feita pelo assistente, com estado, valor e prazo quando informado. Registra o resultado daquela verificação. |
| `MAQUINA/loja.json` | Cópia dos dados da loja usada pelo provisionador ao retomar o cadastro salvo. |
| `overpag_config.anterior.<id>.h` | Backup criado se a configuração instalada no sketch era diferente. Pode conter a credencial de outro terminal que foi preparado anteriormente no mesmo computador. |

Para conferir os arquivos no terminal:

```bash
ls -1 provisionados/postoexemplo/maquina01/
```

Guarde uma cópia privada de `provisionados/` e do `.env` ao trocar de computador. O banco conserva o hash da credencial; o token original necessário para gravar o ESP32 está nos arquivos locais protegidos. Compartilhe com o posto o `qrcode.svg` da máquina. Reserve os demais arquivos aos responsáveis pelo suporte e pela instalação. Ao encaminhar logs, oculte o token que aparece na URL do webhook. Se ele for exposto, troque a credencial e atualize a URL configurada no Mercado Pago.

### Configurar o webhook no Mercado Pago

O token do OverPag **vai no final da URL**. O assistente já monta o endereço completo no arquivo `provisionados/CLIENTE/MAQUINA/webhook.txt`. Abra o arquivo no seu computador e copie a linha inteira. O formato é:

```text
https://SEU-SERVICO.onrender.com/webhook/ID_DO_CLIENTE/TOKEN_ORIGINAL_DO_WEBHOOK
```

1. Entre no [painel de desenvolvedores do Mercado Pago](https://www.mercadopago.com.br/developers/panel/app) com a conta que recebe o PIX. Em **Suas integrações**, abra a aplicação que corresponde ao access token usado para cadastrar o caixa.
2. No menu lateral, abra **Webhooks → Configurar notificações**.
3. Selecione **Modo de produção**, para cobranças reais, e cole a linha completa de `webhook.txt` no campo **URL de produção** ou **URL HTTPS**.
4. Marque **Pagamentos (`payment`)** e clique em **Salvar configuração**. O fluxo QR legado do OverPag usa esse evento. Se o painel oferecer apenas **Order (Mercado Pago)**, confira se você abriu a aplicação do fluxo legado antes de alterar a configuração.
5. No teste de bancada, confirme que o evento chegou à rota do cliente e que o PIX aprovado aparece em `pagamentos` com um comando para a máquina correta. O HTTP `200` do webhook confirma o recebimento da requisição.

O assistente usa o **token original do webhook** na URL e salva o SHA-256 no Supabase. A **assinatura secreta** que aparece no painel é uma credencial gerada pelo próprio Mercado Pago. Para este passo, preencha apenas a URL com o conteúdo de `webhook.txt`. [Configuração no painel do Mercado Pago](https://www.mercadopago.com.br/developers/pt/docs/checkout-pro-preferences/payment-notifications)

Se a mesma aplicação atende mais de um ID de cliente do OverPag, a URL do painel é compartilhada. Preserve a configuração dos caixas em operação. O assistente informa a URL do cliente no pedido inicial, e o backend atualizado informa a URL própria de cada rearme. [URL de notificação por pedido](https://www.mercadopago.com.br/developers/pt/reference/qr-dynamic/_instore_orders_qr_seller_collectors_user_id_pos_external_pos_id_qrs/put)

## 5. Gravar o ESP32 e conectar o Wi-Fi

1. Abra [firmware/V5_1_6/V5_1_6.ino](../firmware/V5_1_6/V5_1_6.ino) no Arduino IDE. O `overpag_config.h` deve estar na mesma pasta. Antes de gravar, confira `OVERPAG_MAQUINA` e a URL da API.
2. Para a placa de referência, selecione **DOIT ESP32 DEVKIT V1**, o core Arduino-ESP32 3.3.7 e a porta USB da placa. As dependências são ArduinoJson, LiquidCrystal I2C, WiFiManager e Adafruit NeoPixel.
3. Envie o firmware. Se o upload ficar em `Connecting...`, feche o Monitor Serial e tente **BOOT** pressionado enquanto aperta e solta **EN/RST**. Solte BOOT quando a gravação começar. Uma velocidade de upload de 115200 ajuda no diagnóstico.
4. Sem rede salva, o firmware abre a rede **OverPag**. Com a placa ligada e ociosa, segure **BOOT** por quatro segundos para reabrir o portal.
5. Entre na rede temporária com a senha de `OVERPAG_PORTAL_PASSWORD`. No portal, selecione o Wi‑Fi do posto e digite a senha desse Wi‑Fi. Se a página não abrir automaticamente, use o endereço mostrado na serial.
6. No Monitor Serial a 115200 baud, confira a versão impressa no boot e o polling com `HTTP=200`.

Na primeira conexão Wi-Fi após ligar a máquina, o LCD mostra a intensidade estimada em porcentagem por três segundos, quando o equipamento estiver ocioso. O firmware classifica o sinal como ideal a partir de −67 dBm, regular de −75 a −68 dBm e fraco abaixo disso. O Monitor Serial também mostra a leitura em dBm. Para confirmar que a conexão chega à API, confira o retorno do polling.

Faça o primeiro teste com o equipamento em condição segura de acionamento. Pode existir um comando pago aguardando a máquina voltar à rede. Para os detalhes de configuração e teste local por HTTPS, consulte o [simulador](../README.md#simulador-https-para-um-esp32).

## 6. Testar e entregar ao posto

1. Verifique no Monitor Serial se a máquina consulta a API e confirme o ID do caixa no QR que vai para a impressão.
2. Teste moeda em repouso e durante o aviso de fim de ciclo. Em bancada, confirme a resposta também com Wi‑Fi instável. A opção `OVERPAG_DIAGNOSTICO_MOEDAS` mostra pulsos aceitos e fora da faixa na serial.
3. Faça um PIX controlado do valor configurado. Confira a entrada em `pagamentos` e a criação de um único comando em `overpag_comandos`.
4. Confira a reserva `API reserva: HTTP=204`, o acionamento físico e o estado final `concluido`. O aceite do resultado também retorna HTTP 204.
5. Confirme que o QR rearmado voltou a aceitar cobrança. Teste um segundo PIX de bancada e verifique se a notificação do rearme ficou vinculada à mesma máquina.
6. Em um posto com vários caixas, confira se cada QR libera somente a máquina correspondente antes de colocar as demais em operação.

Em espera e sem falhas, o ESP32 agenda a próxima consulta entre 3 e 3,8 segundos
após terminar a anterior. Para medir a entrega em bancada, compare
`overpag_comandos.criado_em` com o horário do acionamento indicado por
`API: rele digital acionado unix_ms=...` no Monitor Serial. No SQL Editor, use
`extract(epoch from criado_em) * 1000` para obter a marca do banco em milissegundos.
Essa diferença mede o trecho desde o comando disponível na API até o acionamento.
Para incluir o tempo do Mercado Pago, compare também com o horário de aprovação
da transação.

O pedido híbrido gerado nesse fluxo tem validade de um dia. O rearme automático cria o próximo pedido após um pagamento aceito. Se um caixa ficar parado e a cobrança expirar, use a renovação manual.

## 7. Retomar um cadastro ou renovar um QR

### Retomar com os mesmos arquivos

Se o cadastro parou por erro de rede, consulte a mensagem e rode de novo com os mesmos IDs. O assistente usa o `segredos.json` existente para recuperar o caixa, o pedido e os tokens já salvos.

```bash
.venv/bin/python -m scripts.cadastrar_cliente \
  --cliente postoexemplo --maquina maquina01
```

Se o Mercado Pago indicar caixa já existente e a pasta de estado estiver ausente, recupere o backup antes de qualquer tentativa de recriação. Um caixa já cadastrado no Supabase precisa do token original correspondente ao hash armazenado para reaproveitar o cadastro.

### Renovar pedido expirado

Use o cadastro salvo do caixa certo. Este comando substitui o pedido ativo no Mercado Pago:

```bash
.venv/bin/python -m scripts.cadastrar_cliente \
  --cliente postoexemplo --maquina maquina01 --renovar-pix
```

Verifique a mensagem `Pix publicado: ATIVA; valor conferido`. A renovação prepara a próxima cobrança daquele caixa. Um PIX que já foi pago deve ser localizado e reconciliado pelo identificador da transação.

Para operar o rearme automático, o backend publicado deve estar atualizado. No Render, o serviço web o executa com `OVERPAG_RUN_REARME=1`. Para um worker separado, siga o [guia de produção](producao.md#criar-o-serviço-no-render). O pedido rearmado contém uma URL que vincula a notificação ao próprio rearme.

## 8. Acompanhar pagamentos e resolver falhas

### Leitura dos estados

| Estado do comando | Significado |
| --- | --- |
| `pendente` | A API criou a liberação. O terminal ainda não fez a reserva. |
| `reservado` | O terminal reservou a execução. A confirmação física ainda não chegou. |
| `concluido` | O terminal informou a conclusão do ciclo. |
| `incerto` | O terminal não conseguiu confirmar a execução física, por exemplo após reiniciar com um ciclo em aberto. Verifique o equipamento e reconcilie o pagamento antes de nova liberação. |

Para localizar um PIX no SQL Editor do Supabase, substitua o ID de exemplo pelo identificador da transação. A consulta é somente de leitura.

```sql
select p.id_pix, p.id_maquina, p.valor, p.status, p.processado,
       c.estado as estado_do_comando, c.tempo_liberado
from public.pagamentos p
left join public.overpag_comandos c
  on c.id_pix = p.id_pix and c.id_maquina = p.id_maquina
where p.id_pix = 123456789;
```

Use o estado do comando para confirmar serviço entregue. Um PIX abaixo do preço também pode ter `processado = true`, mas fica sem comando de liberação. Para investigar o próximo QR, consulte `overpag_rearmes` pelo `id_pix` e confira `tentativas`, `erro` e `concluido_em`.

### Falhas frequentes

| Sintoma | O que verificar |
| --- | --- |
| O script retorna `ModuleNotFoundError: No module named 'scripts'`. | Rode o comando com `-m` a partir da raiz do repositório. |
| O cadastro informa `403` ao inserir no Supabase. | Confira a chave secreta e a aplicação da migração 003 no projeto usado pelo Render. |
| O ESP32 recebe `401` no polling. | Verifique se o sketch compilado tem a credencial do terminal. |
| O ESP32 recebe `403` no polling e no envio de moedas. | Confira se a máquina existe em `postos` e em `overpag_maquinas`, está habilitada e se o hash do token corresponde ao cabeçalho gravado. |
| O PIX foi pago, mas não aparece em `pagamentos`. | Consulte a transação no Mercado Pago. Confira a conta, a referência do caixa e a resposta do webhook correspondente. |
| O PIX está no banco, mas a máquina não acionou. | Confira o estado do comando, o Monitor Serial e a reserva. Um HTTP 200 no polling pode ter o corpo `pendente` ou `aprovado`. |
| O polling mostra `HTTP=200 tamanho=-1`. | O servidor pode ter enviado o JSON em blocos. Confirme que a placa está com `v2-pix` ou versão posterior, que aceita esse formato. |
| O primeiro PIX funciona, mas a notificação seguinte vai para outro cliente. | Confira o backend publicado, a URL do pedido rearmado e a relação da conta com o caixa. |
| A máquina aceita moedas, mas o painel não recebe os eventos. | Confira rede, token e fila local. A capacidade é de 32 eventos persistidos na NVS e 16 aguardando gravação em RAM. Evento em excesso pode ser descartado, com aviso na serial. |

Ao atender uma cobrança, anote **ID da transação, máquina, valor e horário**. Confira as três etapas na ordem: aprovação no Mercado Pago, registro no Supabase e confirmação pelo ESP32. Se o PIX já foi aprovado, preserve a transação para reconciliação e evite solicitar outro pagamento para liberar o mesmo serviço. Preserve também a NVS até conferir comandos e moedas pendentes.

## 9. Referências do projeto

- [Publicar a API e criar o Supabase](producao.md)
- [Provisionamento avançado e opções de linha de comando](provisionamento.md)
- [Configuração de exemplo do terminal](../firmware/V5_1_6/overpag_config.example.h)
- [Simulador local por HTTPS](../README.md#simulador-https-para-um-esp32)
