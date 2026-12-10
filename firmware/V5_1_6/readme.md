# OverPag - Sistema Automático de Pagamento 🚀
**Versão:** v5.1.7
**Hardware:** ESP32 + Display LCD I2C + Moedeiro + Relay

## 📝 Sobre a Atualização (v5.1.7)
Esta versão foca fortemente em **estabilidade de hardware e otimização de processamento (CPU)**. Foram corrigidos gargalos críticos de comunicação I2C e falhas de leitura do moedeiro que ocorriam especificamente quando a máquina estava sem conexão com a internet ou em transições de telas.

---

## 🐛 Correções Críticas (Bugfixes)

### 1. Prevenção de Gargalo I2C na Tela de Saldo Pendente
* **Problema:** Quando o usuário inseria 1 moeda, o loop enviava o texto `"SALDO: 1 MOEDA"` para o display LCD a cada 10 milissegundos. Como o barramento I2C é lento, isso estrangulava a CPU, atrasando interrupções e fazendo a máquina "engolir" a segunda moeda.
* **Solução:** Implementado um timer de 1 segundo para a atualização da tela de saldo. Além disso, adicionado um gatilho (`tempoUltimaTrocaTela = 0`) para forçar a tela a atualizar imediatamente no exato milissegundo em que uma nova moeda cai, garantindo fluidez sem travar a CPU.

### 2. Prevenção de Gargalo I2C em Modo Offline (Sem Wi-Fi)
* **Problema:** Semelhante ao problema do saldo, quando a placa perdia a conexão Wi-Fi, a mensagem `"PIX INDISPONIVEL"` era enviada ao LCD sem controle de tempo, sobrecarregando o processador e ignorando os pulsos do moedeiro.
* **Solução:** Aplicada a trava de tempo `INTERVALO_TELA` (3 segundos) no bloco `else` (Offline), deixando a CPU 99.9% do tempo livre para monitorar os pinos físicos.

### 3. Fim da Perda de Moedas no Fim do Ciclo
* **Problema:** Ao encerrar o tempo de ar/bomba, a rotina visual de luzes vermelhas e bipes finais desligava a interrupção do moedeiro (`detachInterrupt`) e forçava o zeramento da variável (`contadorMoedas = 0`). Qualquer moeda inserida nessa janela de ~2 segundos era perdida.
* **Solução:** O desligamento da interrupção foi removido do código. A leitura física das moedas agora ocorre contínua e isoladamente em background. Qualquer moeda jogada durante bipes finais ou reinícios de tela é salva na memória com sucesso.

---

## ⚙️ Melhorias de Desempenho e Lógica

### 1. Filtro Anti-Ruído Inteligente (Moedeiro)
* A interrupção `contarMoeda()` (modo `CHANGE`) foi reescrita. Agora ela ignora micro-cortes (< 15ms) causados por engasgos de CPU (como tentativas de conexão Wi-Fi) ou ruídos elétricos.
* O cronômetro do pulso só zera se a leitura for concluída com sucesso (entre 15ms e 500ms) ou se estourar o limite de ruído contínuo (> 500ms), garantindo 100% de precisão na leitura das moedas independentemente do que a CPU esteja fazendo.

### 2. Reconexão Wi-Fi Inteligente e Econômica
* O sistema agora lê a memória da ESP32 antes de tentar se reconectar (`WiFi.SSID().length() > 0`).
* **Máquinas Novas (Sem Wi-Fi salvo):** O sistema não tenta reconectar, mantendo a CPU leve para o modo Access Point e Moedas.
* **Máquinas Configuradas (Wi-Fi caiu):** O intervalo de tentativa de reconexão foi estendido de 10 segundos para **5 minutos**, reduzindo drasticamente os picos de travamento que a função `WiFi.reconnect()` gera no processador.

---

## 🛠️ Notas para o Desenvolvedor
* **Não utilize o pino de sinal do moedeiro com LEDs físicos em série**, pois isso pode causar queda de tensão (*Voltage Drop*), impedindo a ESP32 de ler os 3.3V necessários para registrar o estado `LOW`.
* Ao utilizar o **OTA (Over The Air)**, verifique se a versão no topo do código (`VERSAO_SOFTWARE = "v5.1.7"`) bate com o nome do arquivo binário no seu servidor.
