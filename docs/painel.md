# Painel de máquinas

O painel roda no mesmo serviço FastAPI da máquina. Em produção, abra `https://overpag-newversion.onrender.com/painel`. A chave de operador dá acesso à frota inteira. As credenciais do Supabase e do Mercado Pago ficam no backend.

## Ativar

1. No SQL Editor do Supabase, aplique [004_painel.sql](../migrations/004_painel.sql) e [005_painel_faturamento.sql](../migrations/005_painel_faturamento.sql) na ordem, depois das migrações 000 a 003. Em um projeto com o painel já ativo, aplique somente a 005 antes de publicar a nova versão.
2. Gere uma chave com `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. Em **Environment** do Web Service do Render, salve o resultado em `OVERPAG_PAINEL_TOKEN`. Guarde essa chave para entrar no painel por HTTPS.
3. Publique a versão do backend que contém o painel. A renovação de QR usa o worker de rearme já existente. Mantenha o worker integrado ou o processo separado ativo e a notificação de pagamentos da conta configurada no Mercado Pago. O worker usa a URL pública do Render em `RENDER_EXTERNAL_URL` ou o endereço HTTPS definido em `OVERPAG_PUBLIC_URL` para receber a notificação do pedido renovado.
4. Na Arduino IDE, abra [V5_1_6.ino](../firmware/V5_1_6/V5_1_6.ino), confira o `overpag_config.h` privado do terminal e grave a primeira versão com suporte ao painel por USB. Use a placa ESP32 correspondente, o core Espressif 4.0.0 e um esquema de partições com dois slots de aplicação OTA. A versão desta alteração foi compilada para DOIT ESP32 DEVKIT V1.

## Acompanhar e operar

O painel consulta a frota a cada 10 minutos enquanto está visível. Use **Sincronizar** para consultar na hora. O botão **Tema escuro** alterna a aparência e salva a preferência neste navegador. O ponto fica cinza quando o servidor passa 90 segundos sem contato autenticado e volta a verde na consulta seguinte ao retorno da máquina. Uma máquina recém-cadastrada mostra “Aguardando o primeiro contato autenticado”. Se o navegador perder o servidor, o painel informa a hora da última consulta e desativa os comandos até recuperar a conexão.

Enquanto a tela de disponibilidade mostra um reinício ou uma atualização na fila ou em andamento, ela consulta o servidor a cada cinco segundos. A placa recebe o pedido na próxima comunicação de presença e aguarda ficar ociosa antes de executar.

Com a migração [006_cancelar_reinicio.sql](../migrations/006_cancelar_reinicio.sql) aplicada, use **Cancelar reinício** no histórico para retirar da fila um pedido que a placa ainda não reservou.

O firmware atualizado envia presença também durante um atendimento. O firmware anterior só permite inferir presença pelas consultas de pagamento e pode aparecer sem comunicação durante um ciclo longo.

| Ação | Efeito |
|---|---|
| Editar rótulos | Salva anotações por máquina, inclusive offline. “Somente moedas” é uma anotação de operação. Os meios de pagamento continuam sob controle do terminal. |
| Liberar serviço | Enfileira um ciclo com a duração cadastrada. A placa reserva a entrega e confirma o resultado depois de desligar o relé. O comando manual pendente expira após 90 segundos. |
| Renovar QR Pix | Solicita ao worker um novo pedido no caixa existente, pelo preço cadastrado. O QR híbrido do caixa pode continuar impresso. Funciona mesmo com o ESP32 offline. “Concluído” indica que o Mercado Pago aceitou a renovação. |
| Reiniciar ESP32 | A placa precisa estar comunicando com o firmware atualizado e ociosa. O painel confirma após receber um novo identificador de inicialização. |
| Atualizar firmware | No computador com a configuração da máquina de destino, use **Sketch → Exportar binário compilado** na Arduino IDE. No painel, selecione o arquivo de aplicação `.ino.bin`. O servidor confere o destino e a integridade. A placa baixa a imagem pela API autenticada e grava a partição OTA. A confirmação exige novo boot com a compilação esperada. |

O histórico discrimina pedidos na fila, em execução, concluídos, expirados, falhos e sem confirmação. Reinício e OTA expiram se a máquina não reservar o pedido em 90 segundos. Um atendimento em curso pode ocupar toda essa janela. Se o resultado ficar sem confirmação, confira a máquina antes de repetir a operação.

O binário exportado contém as credenciais compiladas do terminal. Guarde-o em local privado. O Supabase armazena a imagem na tabela com RLS enquanto ela está pendente ou em execução. O servidor descarta o conteúdo quando a placa confirma, informa falha ou a rotina expira o pedido ao processar novo contato ou ação. O histórico mantém os metadados.

## Faturamento

Entre com a mesma chave de operador e abra **Faturamento**. O painel começa no primeiro dia do mês atual e inclui a data final no fuso de Brasília. Escolha o período e clique em **Consultar**. Os filtros de posto e máquina atualizam os totais e as duas tabelas. O posto aparece com o identificador do cliente cadastrado no Supabase. Selecione **Todos os postos** e **Todas as máquinas** para ver a frota inteira, incluindo caixas com valor zero no período.

O relatório soma os Pix aprovados e as moedas registradas pela API. Apresenta valores brutos sem dedução de taxas ou estornos. A data é a do registro no banco. Moedas enviadas depois de uma queda de rede aparecem no dia em que a API as recebeu. Liberações manuais e vouchers ficam fora do faturamento.
