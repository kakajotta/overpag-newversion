# Cadastrar uma máquina

## Assistente único

Execute na raiz do projeto:

```sh
.venv/bin/python -m scripts.cadastrar_cliente
```

O assistente pergunta cliente, máquina e dados da loja. Reutiliza o webhook salvo
para o mesmo cliente, gera os tokens, cadastra no Supabase, cria loja/caixa/pedido,
consulta o endereço Pix e verifica estado ATIVA e valor. Copia automaticamente
`overpag_config.h` para `firmware/V5_1_6/`, guardando backup da configuração anterior.
O Arduino IDE usará esse arquivo na próxima compilação; a gravação depende da
placa conectada e da porta selecionada.

Na primeira configuração da loja, informe o CEP. O assistente consulta a BrasilAPI
para sugerir rua, cidade, estado e, quando disponíveis, latitude e longitude.
O bairro aparece para conferência. Preencha o número e confirme a localização do
estabelecimento, pois as coordenadas do CEP podem ser aproximadas. Se a consulta
falhar ou não retornar coordenadas, você pode informar os dados manualmente.
O assistente reutiliza o endereço já salvo nas próximas máquinas do cliente.

Para retomar a máquina atual sem preencher tudo:

```sh
.venv/bin/python -m scripts.cadastrar_cliente --cliente postokkj --maquina maquinaxy
```

Para substituir explicitamente o pedido ativo no caixa de homologação, acrescente
`--renovar-pix`. Um pedido pago não pode ser revalidado apenas pela flag local.
O assistente verifica a cobrança publicada a cada retomada e para se estiver inativa.
A consulta de cobrança via HTTPS não equivale a confirmar que um banco liquidará o Pix.

A API agora inicia o processador da fila de rearme no próprio serviço web por
padrão (`OVERPAG_RUN_REARME=1`). É necessário publicar a versão atualizada no Render.
Para operar apenas com worker separado, defina `OVERPAG_RUN_REARME=0` na API.
Com o serviço gratuito suspenso, o worker interno também fica suspenso; ele volta
quando o serviço acorda. O processamento usa leases no banco para evitar duas
aquisições concorrentes da mesma tarefa.

`scripts/provisionar_maquina.py` cria ou reutiliza uma loja Mercado Pago e cria um caixa nela,
registra a máquina e o webhook no Supabase e cria o primeiro pedido de QR híbrido.
O ID da loja não é o ID do cliente nem o ID da conta: consulte suas lojas no Mercado Pago.
O script usa o mesmo fluxo **legado** de `backend/rearmar_pix.py`. O Mercado Pago marcou esses
endpoints para descontinuação; não é uma implementação da nova Orders API.
Se sua conta só aceitar Orders, será necessário migrar também o webhook e o worker.

## Criar a loja automaticamente

Em vez de `--loja`, use `--dados-loja CAMINHO_DO_JSON`. Copie o modelo
[loja.example.json](loja.example.json) para `provisionados/loja.json` e preencha
nome, identificador externo estável, endereço e coordenadas reais. Crie a pasta
`provisionados/` se necessário. Substitua `null` de latitude/longitude por números
com ponto decimal. Não use um endereço fictício em uma conta real.

```sh
python -m scripts.provisionar_maquina \
  --maquina maquina01 --cliente SEU_ID_CLIENTE \
  --dados-loja provisionados/loja.json \
  --preco 2.00 --segundos 240 \
  --ca /etc/ssl/certs/GTS_Root_R4.pem --aceitar-legado
```

O access token identifica o vendedor por `/users/me`. O script procura o
`external_id` da loja na conta; se não encontrar, cria via
`POST /users/{user_id}/stores`. Se encontrar uma loja com esse identificador,
valida nome e coordenadas antes de reutilizar, sem alterar a loja.
O ID retornado é usado para criar o caixa e fica salvo em `segredos.json`.
Nas próximas máquinas do mesmo estabelecimento, reutilize o mesmo JSON.
Não forneça `--loja` junto com `--dados-loja`.

O access token sozinho não fornece o endereço do estabelecimento. Esses campos
são exigidos pela [API de criação de loja](https://www.mercadopago.com.br/developers/pt/reference/in-person-payments/point/stores/create-store/post).

## Preparação

1. Execute `migrations/003_provisionamento.sql` no SQL Editor, depois das três migrações iniciais.
2. Instale `python -m pip install -r requirements-provisionamento.txt` no computador.
3. Configure `SUPABASE_URL` e `SUPABASE_KEY` no `.env` local (chave secreta do projeto).
   As variáveis do Render não são automaticamente disponíveis no computador.
4. Tenha o certificado raiz PEM da API. Para o domínio atual, foi verificada a
   GTS Root R4; em Linux ela pode estar em `/etc/ssl/certs/GTS_Root_R4.pem`.
5. Tenha o access token do vendedor. O programa pede o token sem exibir a digitação,
   ou usa `MP_ACCESS_TOKEN` do ambiente. Escolha conscientemente a conta de teste.

Exemplo de primeiro cadastro:

```sh
python -m scripts.provisionar_maquina \
  --maquina maquina01 --cliente SEU_ID_CLIENTE --loja ID_NUMERICO_DA_LOJA \
  --nome "Calibrador 01" --preco 2.00 --segundos 240 \
  --ca /etc/ssl/certs/GTS_Root_R4.pem --aceitar-legado
```

Se o cliente já possui webhook, informe o **token original existente** quando
solicitado; o hash não pode substituir o original. O script não troca tokens ou
configurações existentes. Para uma máquina já cadastrada no Supabase, forneça
também seu token original em `OVERPAG_TOKEN_MAQUINA`; preço, tempo e demais campos
devem coincidir. Um caixa que já existia no Mercado Pago antes deste script é
recusado para evitar substituir pedidos em operação.

## Arquivos e próximos passos

Em `provisionados/CLIENTE/MAQUINA/`:

- `qrcode.svg`: QR estático do caixa retornado pelo Mercado Pago, para impressão.
- `overpag_config.h`: URL, ID, token, senha do portal e CA para o ESP32.
- `webhook.txt`: URL privada de notificações, para o painel Mercado Pago (evento payment).
- `segredos.json`: tokens originais e progresso para retomar uma falha.

Guarde essa pasta com segurança: ela é ignorada pelo Git e os arquivos são criados
com permissão 0600. O script não grava o access token MP ou a chave Supabase nos
arquivos gerados, mas cadastra o access token MP na tabela `postos`.
Não compartilhe `segredos.json`, `overpag_config.h` ou a URL completa do webhook.

Copie o `.h` para o sketch e grave a placa. Verifique `HTTP=200` no polling e
teste um pagamento PIX, confirmando um único comando e seu resultado no banco.
A API atual só libera pagamentos `pix`, aprovados e em BRL: pagamentos por outros
métodos eventualmente oferecidos pelo QR não liberam a máquina.

Sem `--rearme` ou `--ativar-rearme`, fica pronto apenas o primeiro pedido, válido por 24 horas.
O assistente único habilita o rearme automaticamente. No script avançado, use
`--ativar-rearme` para habilitar uma máquina existente. Publique a API com
`OVERPAG_RUN_REARME=1`, ou mantenha `python -m backend.rearmar_pix` separado.
Siga o [passo a passo do painel Mercado Pago](manual-overpag.md#configurar-o-webhook-no-mercado-pago) para configurar a URL de `webhook.txt`. O backend atualizado envia uma URL própria nos pedidos de rearme.

O script realiza chamadas externas e grava cadastros quando executado. Operações
entre Supabase e MP não são uma única transação: em uma falha, registros parciais
podem permanecer. Execute novamente com os mesmos parâmetros e a mesma pasta;
um pedido já confirmado não será recriado. Se a criação do caixa perder a resposta,
o script interrompe ao encontrar esse caixa na próxima tentativa para revisão manual.

Documentação MP:
https://www.mercadopago.com.br/developers/pt/reference/qr-dynamic/_instore_orders_qr_seller_collectors_user_id_pos_external_pos_id_qrs/put
