#include <Wire.h>
#include <LiquidCrystal_I2C.h>
#include <Adafruit_NeoPixel.h>
#include <driver/gpio.h>
#include <esp_intr_alloc.h>
#include <esp_timer.h>
#include <soc/gpio_struct.h>
#include "PulsoMoeda.h"
#include "RedeOverPag.h"

const char* VERSAO_SOFTWARE = "v3-painel";

// ============================================================================
// CONFIGURAÇÕES DE PINOS
// ============================================================================
const int PINO_RELAY_BOMBA = 19;
const int PINO_LUZ_CORTESIA = 18;
const int PINO_RGB = 15;
const int PINO_LED_STATUS = 2;
const int PINO_BUZZER = 5;
constexpr gpio_num_t PINO_MOEDEIRO = GPIO_NUM_23;
const int PINO_BOTAO_BOOT = 0; // PINO DO BOTÃO DA ESP

// Configuração do Anel de LED
#define NUM_LEDS 16
Adafruit_NeoPixel ledRing(NUM_LEDS, PINO_RGB, NEO_GRB + NEO_KHZ800);

const int LEDC_FREQ = 5000;
const int LEDC_RESOLUTION = 8;

// ============================================================================
// CONFIGURAÇÕES DE TEMPO E VALOR
// ============================================================================
float precoPixAtual = 2.00;
unsigned long tempoBaseSegundos = 240;
const long TEMPO_LUZ_MS = 360000;
const long INTERVALO_TELA = 3000;

// ============================================================================
// VARIÁVEIS GLOBAIS
// ============================================================================
static_assert(PINO_MOEDEIRO < GPIO_NUM_32, "A leitura direta usa GPIO.in");
PulsoMoeda pulsoMoeda;
portMUX_TYPE travaMoeda = portMUX_INITIALIZER_UNLOCKED;
uint32_t pulsosPendentes = 0;
uint32_t pulsosInvalidos = 0;

bool avisoFimAtivo = false;
uint32_t inicioAvisoFim = 0;
int ultimaFaseAvisoFim = -1;

int saldoPendente = 0;
unsigned long inicioLuz = 0;
unsigned long duracaoLuz = 0;
bool luzLigada = false;

// Controle do Botão BOOT
unsigned long tempoBotaoPressionado = 0;
bool botaoEstaPressionado = false;
bool portalSolicitado = false;

// Controle de bip das moedas
bool bipMoedaAtivo = false;
unsigned long tempoMoedaBip = 0;

// CONTROLE DE SALVAMENTO INTELIGENTE
bool pendenteSalvarMemoria = false;
unsigned long tempoUltimaAcaoMemoria = 0;

Preferences preferencias;
unsigned int contadorTotal = 0;
unsigned long tempoUltimaTrocaTela = 0;
int estadoTela = 0; // 0 = Valor, 1 = Contador, 2 = Versão
bool mostrouSinalWifi = false;

LiquidCrystal_I2C lcd(0x27, 16, 2);

// ============================================================================
// FUNÇÕES AUXILIARES
// ============================================================================
void escreverCentralizado(String texto, int linha) {
  int paddingEsq = (16 - texto.length()) / 2;
  if (paddingEsq < 0) paddingEsq = 0;

  String textoLimpo = "";
  for (int i = 0; i < paddingEsq; i++) textoLimpo += " ";
  textoLimpo += texto;
  while (textoLimpo.length() < 16) {
    textoLimpo += " ";
  }
  lcd.setCursor(0, linha);
  lcd.print(textoLimpo);
}

void IRAM_ATTR contarMoeda(void*) {
  const uint64_t agoraUs = esp_timer_get_time();
  const bool nivelBaixo = (GPIO.in & (1UL << PINO_MOEDEIRO)) == 0;
  const auto resultado = pulsoMoeda.registrarBorda(nivelBaixo, agoraUs);
  if (resultado == PulsoMoeda::Resultado::Aguardando) return;

  portENTER_CRITICAL_ISR(&travaMoeda);
  if (resultado == PulsoMoeda::Resultado::Valido) {
    pulsosPendentes++;
  } else {
    pulsosInvalidos++;
  }
  portEXIT_CRITICAL_ISR(&travaMoeda);
}

void configurarMoedeiro() {
  pinMode(PINO_MOEDEIRO, INPUT_PULLUP);
  esp_err_t servico = gpio_install_isr_service(ESP_INTR_FLAG_IRAM);
  if (servico == ESP_ERR_INVALID_STATE) {
    Serial.println("Moedeiro: serviço GPIO já existe; IRAM depende da configuração existente");
  } else if (servico != ESP_OK) {
    Serial.printf("Moedeiro: falha no serviço GPIO (%s)\n", esp_err_to_name(servico));
    return;
  }

  esp_err_t resultado = gpio_set_intr_type(PINO_MOEDEIRO, GPIO_INTR_ANYEDGE);
  if (resultado == ESP_OK) resultado = gpio_isr_handler_add(PINO_MOEDEIRO, contarMoeda, nullptr);
  if (resultado != ESP_OK) {
    Serial.printf("Moedeiro: falha ao registrar interrupção (%s)\n", esp_err_to_name(resultado));
  }
}

void encerrarAvisoFim() {
  if (!avisoFimAtivo) return;
  avisoFimAtivo = false;
  noTone(PINO_BUZZER);
  ledRing.clear();
  ledRing.show();
  lcd.clear();
}

bool atualizarEntradaMoedas(unsigned int tom) {
  portENTER_CRITICAL(&travaMoeda);
  const uint32_t novosPulsos = pulsosPendentes;
  const uint32_t descartados = pulsosInvalidos;
  pulsosPendentes = 0;
  pulsosInvalidos = 0;
  portEXIT_CRITICAL(&travaMoeda);

#ifdef OVERPAG_DIAGNOSTICO_MOEDAS
  if (novosPulsos || descartados) {
    Serial.printf("Moedeiro: +%lu válidos, +%lu fora da faixa\n",
        static_cast<unsigned long>(novosPulsos), static_cast<unsigned long>(descartados));
  }
#else
  (void)descartados;
#endif
  if (!novosPulsos) return false;

  encerrarAvisoFim();
  saldoPendente += novosPulsos;
  pendenteSalvarMemoria = true;
  tempoUltimaAcaoMemoria = millis();
  tone(PINO_BUZZER, tom);
  bipMoedaAtivo = true;
  tempoMoedaBip = millis();
  return true;
}

void atualizarAvisoFim() {
  if (!avisoFimAtivo) return;
  const uint32_t decorrido = millis() - inicioAvisoFim;
  if (decorrido >= 4800) {
    encerrarAvisoFim();
    tempoUltimaTrocaTela = millis() - INTERVALO_TELA;
    return;
  }

  const int fase = min<uint32_t>(decorrido / 300, 6);
  if (fase == ultimaFaseAvisoFim) return;
  ultimaFaseAvisoFim = fase;
  if (fase % 2 == 0 && fase < 6) {
    ledRing.fill(ledRing.Color(255, 0, 0));
    tone(PINO_BUZZER, 1000, 300);
  } else {
    ledRing.clear();
  }
  ledRing.show();
}

void gerenciarMemoriaSegura() {
  if (pendenteSalvarMemoria && (millis() - tempoUltimaAcaoMemoria > 5000)) {
    preferencias.putInt("saldo_pend", saldoPendente);
    preferencias.putUInt("total", contadorTotal);
    pendenteSalvarMemoria = false;
  }
}

void avisarServidorMoedasFisicas(uint16_t centavos) {
  if (!RedeOverPag::enfileirarMoeda(centavos)) {
    Serial.println("Fila de telemetria cheia ou indisponível");
  }
}

// ============================================================================
// LÓGICA DA BOMBA
// ============================================================================
void ligarBombaComTimer(unsigned long tempoTotalMillis, bool registrarMoeda, bool comandoDigital) {
  encerrarAvisoFim();
  luzLigada = true;
  inicioLuz = millis();
  duracaoLuz = TEMPO_LUZ_MS;
  digitalWrite(PINO_LUZ_CORTESIA, HIGH);
  digitalWrite(PINO_RELAY_BOMBA, HIGH);

  const unsigned long tempoInicio = millis();
  tone(PINO_BUZZER, 2400, 150);

  lcd.clear();
  escreverCentralizado("AR LIGADO!", 0);

  if (registrarMoeda) {
    avisarServidorMoedasFisicas(200);
  }

  unsigned long ultimaAtualizacaoLCD = 0;
  unsigned long ultimoGiroLED = 0;
  int ledAtual = 0;

  while ((millis() - tempoInicio) < tempoTotalMillis) {
    atualizarEntradaMoedas(1200);

    if (saldoPendente >= 2) {
      saldoPendente -= 2;

      float valorInserido = 2.00;
      unsigned long tempoExtraMillis = ((tempoBaseSegundos / precoPixAtual) * valorInserido) * 1000UL;
      tempoTotalMillis += tempoExtraMillis;
      contadorTotal += 2;

      pendenteSalvarMemoria = true;
      tempoUltimaAcaoMemoria = millis();

      avisarServidorMoedasFisicas(200);
    }

    if (bipMoedaAtivo && (millis() - tempoMoedaBip >= 150)) {
      noTone(PINO_BUZZER);
      bipMoedaAtivo = false;
    }

    gerenciarMemoriaSegura();

    unsigned long tempoPassado = millis() - tempoInicio;
    unsigned long tempoRestante = tempoPassado < tempoTotalMillis ? tempoTotalMillis - tempoPassado : 0;

    float pctTempo = (float)tempoRestante / tempoTotalMillis;
    if (pctTempo > 1.0) pctTempo = 1.0;
    if (pctTempo < 0.0) pctTempo = 0.0;

    uint8_t r = 255 * (1.0 - pctTempo);
    uint8_t g = 255 * pctTempo;
    uint8_t b = 0;

    unsigned long intervaloGiro = 50;
    if (tempoRestante < 15000) {
      intervaloGiro = map(tempoRestante, 0, 15000, 15, 50);
    }

    if (millis() - ultimoGiroLED >= intervaloGiro) {
      ultimoGiroLED = millis();
      ledRing.clear();
      int tamanhoCobrinha = 6;
      for(int i = 0; i < tamanhoCobrinha; i++) {
        int indiceLED = (ledAtual + NUM_LEDS - i) % NUM_LEDS;
        float intensidade = 1.0 - ((float)i / tamanhoCobrinha);
        ledRing.setPixelColor(indiceLED, ledRing.Color(r * intensidade, g * intensidade, b * intensidade));
      }
      ledRing.show();
      ledAtual = (ledAtual + 1) % NUM_LEDS;
    }

    float angulo = (float)millis() / 500.0;
    int brilho = 128 + 127 * sin(angulo);
    ledcWrite(PINO_LED_STATUS, brilho);

    if (millis() - ultimaAtualizacaoLCD >= 1000) {
      ultimaAtualizacaoLCD = millis();
      int minutos = (tempoRestante / 1000) / 60;
      int segundos = (tempoRestante / 1000) % 60;
      char buf[17];
      snprintf(buf, sizeof(buf), "Tempo: %02d:%02d", minutos, segundos);
      escreverCentralizado(String(buf), 1);
    }
    delay(10);
  }

  digitalWrite(PINO_RELAY_BOMBA, LOW);
  if (comandoDigital) {
    bool concluido = true;
    xQueueOverwrite(RedeOverPag::resultados, &concluido);
  }

  ledcWrite(PINO_LED_STATUS, 0);
  noTone(PINO_BUZZER);
  bipMoedaAtivo = false;
  ledRing.clear();
  ledRing.show();
  lcd.clear();
  escreverCentralizado("TEMPO ACABOU!", 0);
  avisoFimAtivo = true;
  inicioAvisoFim = millis();
  ultimaFaseAvisoFim = -1;
}

// ============================================================================
// SETUP
// ============================================================================
void setup() {
  Serial.begin(115200);
  Serial.printf("OverPag %s\n", VERSAO_SOFTWARE);

  pinMode(PINO_RELAY_BOMBA, OUTPUT);
  pinMode(PINO_LUZ_CORTESIA, OUTPUT);
  pinMode(PINO_BUZZER, OUTPUT);
  pinMode(PINO_BOTAO_BOOT, INPUT_PULLUP);

  configurarMoedeiro();

  ledRing.begin();
  ledRing.show();

  ledcAttach(PINO_LED_STATUS, LEDC_FREQ, LEDC_RESOLUTION);
  ledcWrite(PINO_LED_STATUS, 0);

  digitalWrite(PINO_RELAY_BOMBA, LOW);
  digitalWrite(PINO_LUZ_CORTESIA, LOW);
  noTone(PINO_BUZZER);

  preferencias.begin("maquina", false);
  contadorTotal = preferencias.getUInt("total", 0);
  saldoPendente = preferencias.getInt("saldo_pend", 0);

  lcd.init();
  lcd.backlight();
  escreverCentralizado("Iniciando...", 0);
  delay(1000);

  if (!RedeOverPag::iniciar()) {
    Serial.println("Tarefa de rede indisponível");
  }
  lcd.clear();
}

// ============================================================================
// LOOP PRINCIPAL
// ============================================================================
void cicloMaquina() {
  RedeOverPag::Configuracao config;
  if (RedeOverPag::configuracoes && xQueueReceive(RedeOverPag::configuracoes, &config, 0) == pdTRUE) {
    precoPixAtual = config.preco;
    tempoBaseSegundos = config.segundos;
  }

  if (digitalRead(PINO_BOTAO_BOOT) == LOW) {
    if (!botaoEstaPressionado) {
      botaoEstaPressionado = true;
      tempoBotaoPressionado = millis();
    } else if (!portalSolicitado && millis() - tempoBotaoPressionado > 4000) {
      RedeOverPag::solicitarWifi();
      // Um pedido por acionamento, mesmo se o botão continuar pressionado.
      portalSolicitado = true;
    }
  } else {
    botaoEstaPressionado = false;
    portalSolicitado = false;
  }

  if (luzLigada) {
    if (millis() - inicioLuz >= duracaoLuz) {
      luzLigada = false;
      digitalWrite(PINO_LUZ_CORTESIA, LOW);
      duracaoLuz = 0;
    }
  }

  if (bipMoedaAtivo && (millis() - tempoMoedaBip >= 150)) {
    noTone(PINO_BUZZER);
    bipMoedaAtivo = false;
  }

  if (saldoPendente > 0 && avisoFimAtivo) {
    encerrarAvisoFim();
    tempoUltimaTrocaTela = millis() - INTERVALO_TELA;
  }
  if (atualizarEntradaMoedas(800)) {
    tempoUltimaTrocaTela = millis() - INTERVALO_TELA;
  }

  if (saldoPendente >= 2) {
    saldoPendente -= 2;

    float valorInserido = 2.00;
    unsigned long tempoProporcionalSegundos = (tempoBaseSegundos / precoPixAtual) * valorInserido;
    contadorTotal += 2;

    pendenteSalvarMemoria = true;
    tempoUltimaAcaoMemoria = millis();

    ligarBombaComTimer(tempoProporcionalSegundos * 1000UL, true, false);

  }

  gerenciarMemoriaSegura();

  RedeOverPag::Comando comando;
  if (RedeOverPag::comandos && xQueueReceive(RedeOverPag::comandos, &comando, 0) == pdTRUE) {
    ligarBombaComTimer(comando.segundos * 1000UL, false, true);
  }

  atualizarAvisoFim();
  if (avisoFimAtivo) return;

  if (!mostrouSinalWifi && saldoPendente == 0 && WiFi.status() == WL_CONNECTED) {
    const int32_t rssi = WiFi.RSSI();
    if (rssi < 0) {
      // Escala aproximada: -100 dBm = 0%, -50 dBm = 100%.
      const int percentual = 2 * (constrain(rssi, -100, -50) + 100);
      const char* qualidade = rssi >= -67 ? "Sinal ideal" : (rssi >= -75 ? "Sinal regular" : "Sinal fraco");
      escreverCentralizado("Wi-Fi: " + String(percentual) + "%", 0);
      escreverCentralizado(qualidade, 1);
      Serial.printf("Wi-Fi: %d%% (%ld dBm) - %s\n", percentual, static_cast<long>(rssi), qualidade);
      mostrouSinalWifi = true;
      tempoUltimaTrocaTela = millis();
    }
  }

  if (saldoPendente > 0 && millis() - tempoUltimaTrocaTela > 1000) {
    escreverCentralizado("SALDO: " + String(saldoPendente) + " MOEDA", 0);
    escreverCentralizado("INSIRA MAIS 1", 1);
    tempoUltimaTrocaTela = millis();
  }
  if (saldoPendente == 0 && millis() - tempoUltimaTrocaTela > INTERVALO_TELA) {
    tempoUltimaTrocaTela = millis();
    if (WiFi.getMode() & WIFI_AP) {
      escreverCentralizado("CONFIGURAR WIFI", 0);
      escreverCentralizado("Rede: OverPag", 1);
    } else if (WiFi.status() != WL_CONNECTED) {
      escreverCentralizado("PIX INDISPONIVEL", 0);
      escreverCentralizado("SO ACEITA MOEDAS", 1);
    } else {
      estadoTela = (estadoTela + 1) % 3;
      escreverCentralizado("POSTO FACIL", 0);
      char bufTela[24];
      if (estadoTela == 0) {
        snprintf(bufTela, sizeof(bufTela), "Valor: R$ %.2f", precoPixAtual);
      } else if (estadoTela == 1) {
        snprintf(bufTela, sizeof(bufTela), "Cont: %05u", contadorTotal);
      } else {
        snprintf(bufTela, sizeof(bufTela), "%s", VERSAO_SOFTWARE);
      }
      escreverCentralizado(String(bufTela), 1);
    }
  }
}

// A tarefa de rede chama esta função com o ciclo da máquina travado.
bool salvarSaldoParaReiniciar() {
  atualizarEntradaMoedas(800);
  return preferencias.putInt("saldo_pend", saldoPendente) == sizeof(int32_t) &&
      preferencias.putUInt("total", contadorTotal) == sizeof(uint32_t);
}

void loop() {
  if (RedeOverPag::travaCiclo) xSemaphoreTake(RedeOverPag::travaCiclo, portMAX_DELAY);
  cicloMaquina();
  if (RedeOverPag::travaCiclo) xSemaphoreGive(RedeOverPag::travaCiclo);
  delay(10);
}
