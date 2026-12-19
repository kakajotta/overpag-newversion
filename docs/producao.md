# Publicação do OverPag

A ordem de publicação é GitHub privado, Supabase novo, API no Render e teste com um ESP32 de bancada. O serviço Render sobe `backend.main:app`. O simulador continua disponível como `backend.simulador:app`.

## Duas contas GitHub no mesmo computador

Use uma chave SSH por conta e um alias para a conta nova. A configuração existente da outra conta pode continuar como está.

```sh
ssh-keygen -t ed25519 -C "EMAIL_DA_NOVA_CONTA" -f ~/.ssh/id_ed25519_overpag
```

Cadastre o conteúdo de `~/.ssh/id_ed25519_overpag.pub` em **SSH and GPG keys** da conta nova. Acrescente este bloco ao seu `~/.ssh/config`:

```sshconfig
Host github-overpag
    HostName github.com
    User git
    IdentityFile ~/.ssh/id_ed25519_overpag
    IdentitiesOnly yes
```

```sh
ssh -T git@github-overpag
git clone git@github-overpag:NOVA_CONTA/overpag.git overpag-novo
cd overpag-novo
git config user.name "SEU NOME"
git config user.email "EMAIL_VERIFICADO_NA_NOVA_CONTA"
git remote -v
```

Confira se o teste SSH cumprimenta a conta nova. A chave SSH controla quem pode fazer push. O e-mail configurado no repositório define a autoria dos commits. Transfira para o clone novo os arquivos revisados deste checkout. Revise a lista do próximo commit antes de publicar e mantenha o `overpag_config.h`, arquivos `.env` e binários gerados fora do repositório.

## Criar o Supabase

Crie um projeto vazio, mantenha a Data API habilitada e execute os arquivos abaixo no SQL Editor, em ordem, com a conta administradora:

1. [000_schema_base.sql](../migrations/000_schema_base.sql) cria postos, pagamentos e vouchers.
2. [001_entrega_de_servico.sql](../migrations/001_entrega_de_servico.sql) cria o protocolo de entrega, os índices e as funções transacionais.
3. [002_credenciais_webhook.sql](../migrations/002_credenciais_webhook.sql) cria o registro de credenciais do webhook.
4. [003_provisionamento.sql](../migrations/003_provisionamento.sql) concede ao backend as permissões de cadastro.
5. [004_painel.sql](../migrations/004_painel.sql) adiciona presença, rótulos e operações remotas.

A configuração da chave de operador e a primeira gravação por USB estão no [guia do painel](painel.md).

Essa base cobre os campos usados por esta API. Para levar dados históricos ou integrar o painel existente, confira o schema e os relatórios do ambiente anterior antes de importar. Pendências de pagamentos e vouchers precisam ser reconciliadas antes de transferir um caixa.

No projeto novo, use a URL do projeto em `SUPABASE_URL` e uma **secret key** `sb_secret_…` em `SUPABASE_KEY`. O Render guarda essa chave no ambiente do backend. Os ESP32 recebem credenciais próprias.

## Criar o serviço no Render

Na conta nova do Render, conecte as credenciais Git da nova conta GitHub e autorize o repositório privado. Crie um **Blueprint** nesse repositório. O [render.yaml](../render.yaml) configura o serviço web, um worker ASGI, health check `/readyz` e deploys manuais. Confira o plano apresentado pelo Render antes de confirmar a criação.

Informe as duas variáveis do Supabase no formulário do Blueprint. Após o deploy, consulte `GET /healthz` para confirmar que a API está no ar e `GET /readyz` para confirmar que o acesso ao Supabase novo funciona.

O serviço web inclui o rearme do QR híbrido legado quando `OVERPAG_RUN_REARME=1`.
Se preferir um Background Worker separado, execute `python -m backend.rearmar_pix`
com as mesmas variáveis do Supabase e defina `OVERPAG_RUN_REARME=0` na API.
Valide o rearme com o Mercado Pago antes de ativar `rearmar_pix` na máquina.

O worker informa uma URL de notificação própria no pedido de cada rearme. No serviço
web do Render, essa URL é montada a partir de `RENDER_EXTERNAL_URL`. Para worker
separado ou domínio próprio, defina `OVERPAG_PUBLIC_URL` com a URL HTTPS da API,
sem caminho. A notificação só vira liberação se o Mercado Pago confirmar um PIX
aprovado com a referência exata do pedido rearmado.

## Cadastrar uma máquina de bancada

1. Cadastre uma linha em `postos` com o `id_posto` correspondente ao `external_id` do caixa, o `id_cliente` da conta, o tipo de serviço, o preço e a duração. Se for testar PIX, configure o access token da conta no campo `access_token` pelo painel do Supabase. Use um caixa de teste separado dos caixas em campo.
2. Para cada terminal, gere um token aleatório. Use os comandos abaixo no próprio computador. Cadastre o SHA-256 em `overpag_maquinas.token_sha256`, com o `id_maquina` igual a `postos.id_posto`. Use o valor original no campo `OVERPAG_TOKEN` do ESP32.

```sh
token_overpag="$(openssl rand -hex 24)"
printf 'Token original: %s\n' "$token_overpag"
printf '%s' "$token_overpag" | sha256sum
```

3. Gere um **segundo token**, independente, para cada conta Mercado Pago. Cadastre o SHA-256 em `overpag_webhooks.token_sha256`, com o mesmo `id_cliente` usado em `postos`. Configure a URL de notificação da conta como `https://SEU-SERVICO.onrender.com/webhook/ID_CLIENTE/TOKEN_ORIGINAL_DO_WEBHOOK`. A URL completa é uma credencial. Restrinja quem consegue vê-la e rotacione o token caso ela seja compartilhada. A API usa esse token para autorizar o caminho e consulta o pagamento com a credencial do cliente no Mercado Pago.
4. No [arquivo de configuração do ESP32](../firmware/V5_1_6/overpag_config.example.h), informe a nova URL HTTPS, o ID da máquina, o token original do terminal, a CA pública em PEM da cadeia HTTPS e a senha do portal Wi-Fi. Use um arquivo local `overpag_config.h` junto ao sketch.

## Validar antes de migrar caixas em campo

- Passe por moeda, PIX aprovado, notificação repetida, perda de rede depois da reserva e reinício durante um ciclo. Verifique no banco se cada pagamento gerou um único comando.
- Confirme o roteamento entre quatro caixas na mesma conta e a separação de caixas em contas distintas. Faça o teste do rearme se ele for necessário para o QR do posto.
- Revise comandos em estado `reservado` e `incerto`, além de rearme com erro. Faça a troca de um caixa por vez, reconciliando os pagamentos pendentes e mantendo um destino de webhook ativo por caixa durante a transição.
- Confirme os recursos usados em cada modelo de máquina. Este sketch já cobre moedas e a entrega digital pelo polling. GM65/VIP e OTA remoto continuam pendentes para os modelos que dependem deles.
