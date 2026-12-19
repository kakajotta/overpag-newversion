#pragma once

#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <WiFiClientSecure.h>
#include <WiFiManager.h>
#include <esp_heap_caps.h>
#include <esp_random.h>
#include <time.h>

#include "overpag_config.h"
#include "ManutencaoOTA.h"

static_assert(sizeof(OVERPAG_PORTAL_PASSWORD) >= 9 &&
              sizeof(OVERPAG_PORTAL_PASSWORD) <= 64,
              "Configure OVERPAG_PORTAL_PASSWORD com 8 a 63 bytes em overpag_config.h");

bool salvarSaldoParaReiniciar();

namespace RedeOverPag {

struct Comando {
  char id[37];
  uint16_t segundos;
};

struct Configuracao {
  float preco;
  uint16_t segundos;
};

enum class Fase : uint8_t { Preparado = 1, Despachado, Concluido, Incerto };

struct Entrega {
  Comando comando;
  char execucao[37];
  Fase fase;
};

struct Moeda {
  char id[37];
  uint16_t centavos;
};

struct FilaPersistida {
  uint8_t inicio;
  uint8_t tamanho;
  Moeda eventos[32];
};

static SemaphoreHandle_t travaCiclo;
static QueueHandle_t comandos;
static QueueHandle_t configuracoes;
static QueueHandle_t resultados;
static QueueHandle_t moedas;
static QueueHandle_t resetWifi;

static bool uuidValido(const char* valor) {
  if (strlen(valor) != 36) return false;
  for (size_t i = 0; i < 36; i++) {
    if (i == 8 || i == 13 || i == 18 || i == 23) {
      if (valor[i] != '-') return false;
    } else if (!isxdigit(static_cast<unsigned char>(valor[i]))) {
      return false;
    }
  }
  return true;
}

static void gerarUuid(char (&saida)[37]) {
  uint8_t bytes[16];
  esp_fill_random(bytes, sizeof(bytes));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  snprintf(saida, sizeof(saida),
      "%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
      bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
      bytes[8], bytes[9], bytes[10], bytes[11], bytes[12], bytes[13], bytes[14], bytes[15]);
}

class CorpoPolling : public Stream {
 public:
  static constexpr size_t limite = 1024;

  size_t write(uint8_t byte) override { return write(&byte, 1); }

  size_t write(const uint8_t* dados, size_t tamanho) override {
    if (tamanho > limite - usado) return 0;
    memcpy(bytes + usado, dados, tamanho);
    usado += tamanho;
    return tamanho;
  }

  const char* dados() const { return bytes; }
  size_t tamanho() const { return usado; }

  int available() override { return 0; }
  int read() override { return -1; }
  int peek() override { return -1; }

 private:
  char bytes[limite];
  size_t usado = 0;
};

class Rede {
 public:
  void executar() {
    static constexpr auto destino = assinaturaOTA();
    Serial.println(destino.texto);
    gerarUuid(boot);
    HEXBuilder::bytes2hex(firmware, sizeof(firmware), esp_app_get_description()->app_elf_sha256, 32);
    nvsAberta = nvs.begin("overpag_v2", false);
    if (nvsAberta) {
      size_t tamanhoEntrega = nvs.getBytesLength("entrega");
      if (tamanhoEntrega != 0) {
        memoriaEntregaValida = carregarEntrega(tamanhoEntrega);
      }
      if (nvs.getBytesLength("moedas") == sizeof(filaMoedas)) {
        nvs.getBytes("moedas", &filaMoedas, sizeof(filaMoedas));
      }
      if (filaMoedas.inicio >= capacidadeMoedas || filaMoedas.tamanho > capacidadeMoedas) {
        filaMoedas = {};
      }
    }

    wifiManager.setDebugOutput(false);
    wifiManager.setConfigPortalBlocking(false);
    wifiManager.setConfigPortalTimeout(180);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    if (wifiManager.getWiFiIsSaved()) {
      Serial.println("Wi-Fi: conectando à rede salva");
      WiFi.begin();
    } else {
      abrirPortalWifi();
    }
    configTime(0, 0, "pool.ntp.org", "time.cloudflare.com");
    tls.setCACert(OVERPAG_CA);
    tls.setHandshakeTimeout(5);
    http.setConnectTimeout(4000);
    http.setTimeout(5000);
    http.setReuse(true);

    uint32_t inicio = millis();
    uint32_t proximaAcao = inicio + esp_random() % 3000;
    uint32_t proximaMoeda = inicio;
    uint32_t proximaPresenca = inicio;
    uint32_t proximaTentativaWifi = inicio + 30000;
    uint32_t ultimoDiagnostico = inicio;
    uint32_t ultimoDiagnosticoRede = inicio - 15000U;

    for (;;) {
      const bool portalAtivo = gerenciarWifi(proximaTentativaWifi);
      if (millis() - ultimoDiagnosticoRede >= 15000U) {
        ultimoDiagnosticoRede = millis();
        Serial.printf("Rede: wifi=%d ip=%s hora_ok=%d config_ok=%d portal=%d nvs=%d entrega_ok=%d aguardando_rele=%d\n",
            static_cast<int>(WiFi.status()), WiFi.localIP().toString().c_str(),
            time(nullptr) >= 1700000000, digitalConfigurado(), portalAtivo,
            nvsAberta, memoriaEntregaValida, aguardandoRele);
      }
      if (millis() - ultimoDiagnostico >= 60000) {
        ultimoDiagnostico = millis();
        Serial.printf("Heap livre=%u minimo=%u maior_bloco=%u fila_moedas=%u\n",
            ESP.getFreeHeap(), ESP.getMinFreeHeap(),
            static_cast<unsigned>(heap_caps_get_largest_free_block(MALLOC_CAP_8BIT)),
            static_cast<unsigned>(filaMoedas.tamanho));
      }
      guardarMoeda();
      registrarResultadoLocal();

      if (!portalAtivo && WiFi.status() == WL_CONNECTED &&
          time(nullptr) >= 1700000000 && digitalConfigurado()) {
        if (static_cast<int32_t>(millis() - proximaPresenca) >= 0) {
          uint32_t intervaloPresenca = 25000U;
          comunicarPresenca(intervaloPresenca);
          proximaPresenca = millis() + intervaloPresenca + esp_random() % 1500;
        }
        if (static_cast<int32_t>(millis() - proximaAcao) >= 0) {
          bool sucesso = atenderEntrega();
          if (sucesso) {
            falhas = 0;
          } else if (falhas < 4) {
            falhas++;
          }
          proximaAcao = millis() + (falhas ? (2000U << falhas) : 7000U) + esp_random() % 800;
        }
        if (static_cast<int32_t>(millis() - proximaMoeda) >= 0) {
          proximaMoeda = millis() + (enviarMoeda() ? 500U : 12000U);
        }
      } else if (tls.connected()) {
        tls.stop();
      }

      vTaskDelay(pdMS_TO_TICKS(75));
    }
  }

 private:
  static constexpr uint8_t capacidadeMoedas = 32;
  Preferences nvs;
  WiFiManager wifiManager;
  WiFiClientSecure tls;
  HTTPClient http;
  Entrega entrega{};
  FilaPersistida filaMoedas{};
  bool nvsAberta = false;
  bool memoriaEntregaValida = true;
  bool aguardandoRele = false;
  uint8_t falhas = 0;
  char boot[37]{};
  char firmware[65]{};
  String idFalha;
  String motivoFalha;

  bool digitalConfigurado() const {
    return strncmp(OVERPAG_API, "https://", 8) == 0 && OVERPAG_MAQUINA[0] &&
        strlen(OVERPAG_TOKEN) >= 32 && OVERPAG_CA[0];
  }

  bool carregarEntrega(size_t tamanho) {
    if (tamanho != sizeof(entrega) || nvs.getBytes("entrega", &entrega, sizeof(entrega)) != tamanho) {
      return false;
    }
    if (!memchr(entrega.comando.id, '\0', sizeof(entrega.comando.id)) ||
        !memchr(entrega.execucao, '\0', sizeof(entrega.execucao)) ||
        !uuidValido(entrega.comando.id) || !uuidValido(entrega.execucao) ||
        entrega.comando.segundos < 1 || entrega.comando.segundos > 3600 ||
        entrega.fase < Fase::Preparado || entrega.fase > Fase::Incerto) {
      return false;
    }
    // O estado despachado após reboot deixa o resultado físico indeterminado.
    if (entrega.fase == Fase::Despachado && !gravarFase(Fase::Incerto)) return false;
    return true;
  }

  bool gravarFase(Fase fase) {
    Entrega proxima = entrega;
    proxima.fase = fase;
    if (nvs.putBytes("entrega", &proxima, sizeof(proxima)) != sizeof(proxima)) return false;
    entrega = proxima;
    return true;
  }

  bool apagarEntrega() {
    if (!nvs.remove("entrega")) return false;
    entrega = {};
    return true;
  }

  void abrirPortalWifi() {
    if (wifiManager.getConfigPortalActive()) return;
    const size_t tamanhoSenha = strlen(OVERPAG_PORTAL_PASSWORD);
    if (tamanhoSenha < 8 || tamanhoSenha > 63) {
      Serial.println("Wi-Fi: configure a senha do portal (8 a 63 bytes) em overpag_config.h");
      return;
    }

    tls.stop();
    WiFi.setAutoReconnect(false);
    // Em modo não bloqueante, startConfigPortal retorna antes de o usuário salvar a rede.
    wifiManager.startConfigPortal("OverPag", OVERPAG_PORTAL_PASSWORD);
    const IPAddress ip = WiFi.softAPIP();
    if (wifiManager.getConfigPortalActive() && ip != IPAddress(0, 0, 0, 0)) {
      Serial.printf("Wi-Fi: rede OverPag ativa; abra http://%s\n", ip.toString().c_str());
      return;
    }

    if (wifiManager.getConfigPortalActive()) wifiManager.stopConfigPortal();
    WiFi.setAutoReconnect(true);
    Serial.println("Wi-Fi: falha ao abrir a rede OverPag; segure BOOT para tentar novamente");
  }

  bool gerenciarWifi(uint32_t& proximaTentativa) {
    uint8_t pedido;
    if (xQueueReceive(resetWifi, &pedido, 0) == pdTRUE) {
      abrirPortalWifi();
    }
    if (wifiManager.getConfigPortalActive()) {
      wifiManager.process();
      if (wifiManager.getConfigPortalActive()) return true;

      WiFi.setAutoReconnect(true);
      proximaTentativa = millis();
      Serial.println(WiFi.status() == WL_CONNECTED
          ? "Wi-Fi: conectado" : "Wi-Fi: portal encerrado sem conexão");
    }
    if (WiFi.status() != WL_CONNECTED && static_cast<int32_t>(millis() - proximaTentativa) >= 0) {
      if (wifiManager.getWiFiIsSaved()) WiFi.reconnect();
      proximaTentativa = millis() + 30000 + esp_random() % 5000;
    }
    return false;
  }

  bool iniciarHttp(const String& caminho) {
    String url(OVERPAG_API);
    if (url.endsWith("/")) url.remove(url.length() - 1);
    url += caminho;
    if (!http.begin(tls, url)) {
      tls.stop();
      return false;
    }
    http.addHeader("Authorization", String("Bearer ") + OVERPAG_TOKEN);
    http.addHeader("Content-Type", "application/json");
    return true;
  }

  int enviarJson(const String& caminho, const char* metodo, JsonDocument& dados) {
    if (!iniciarHttp(caminho)) return -1;
    String corpo;
    serializeJson(dados, corpo);
    int codigo = http.sendRequest(metodo, corpo);
    // As respostas JSON são pequenas. Consumir o corpo permite reutilizar o socket.
    if (codigo > 0 && codigo != 204 && http.getSize() > 0 && http.getSize() <= 1024) {
      http.getString();
    } else if (codigo != 204) {
      tls.stop();
    }
    http.end();
    return codigo;
  }

  void comunicarPresenca(uint32_t& intervaloPresenca) {
    if (!iniciarHttp(String("/maquinas/") + OVERPAG_MAQUINA + "/presenca")) return;
    StaticJsonDocument<192> dados;
    dados["boot"] = boot;
    dados["firmware"] = firmware;
    String corpo;
    serializeJson(dados, corpo);
    int codigo = http.POST(corpo);
    StaticJsonDocument<384> acao;
    CorpoPolling resposta;
    const int tamanho = http.getSize();
    const int lidos = codigo == 200 && tamanho != 0 && tamanho <= static_cast<int>(CorpoPolling::limite)
        ? http.writeToStream(&resposta) : -1;
    bool ok = lidos > 0 && static_cast<size_t>(lidos) == resposta.tamanho() &&
        !deserializeJson(acao, resposta.dados(), resposta.tamanho());
    if (!ok) tls.stop();
    http.end();
    if (!ok) return;
    const char* id = acao["id"] | "";
    if (!uuidValido(id)) return;
    intervaloPresenca = 3000U;
    String caminho = String("/maquinas/") + OVERPAG_MAQUINA + "/manutencao/" + id;
    dados.clear();
    dados["boot"] = boot;
    if (idFalha == id) {
      dados["detalhe"] = motivoFalha;
      enviarJson(caminho + "/falha", "PUT", dados);
      return;
    }
    const char* tipo = acao["tipo"] | "";
    bool atualizar = strcmp(tipo, "atualizar") == 0;
    const char* hash = acao["sha256"] | "";
    if (atualizar ? strlen(hash) != 64 : strcmp(tipo, "reiniciar") != 0) return;
    if (!nvsAberta || !memoriaEntregaValida || entrega.comando.id[0] ||
        xSemaphoreTake(travaCiclo, pdMS_TO_TICKS(150)) != pdTRUE) {
      Serial.println("Manutencao: aguardando ciclo livre e estado local valido");
      return;
    }

    // O loop mantém a trava durante todo atendimento, inclusive quando pago com moedas.
    if (!uxQueueMessagesWaiting(moedas)) {
      const int reserva = enviarJson(caminho + "/reserva", "PUT", dados);
      Serial.printf("Manutencao: reserva HTTP=%d\n", reserva);
      if (reserva != 204) {
        xSemaphoreGive(travaCiclo);
        return;
      }
      const esp_partition_t* particao = esp_ota_get_next_update_partition(nullptr);
      const char* erro = nullptr;
      if (atualizar) {
        erro = "Falha ao iniciar o download";
        if (iniciarHttp(caminho + "/imagem")) {
          erro = gravarOTA(http, hash, particao);
          tls.stop();
          http.end();
        }
      }
      if (!erro && !salvarSaldoParaReiniciar()) erro = "Falha ao salvar o saldo local";
      if (!erro && atualizar && esp_ota_set_boot_partition(particao) != ESP_OK) erro = "Falha ao ativar a nova partição";
      if (erro) {
        idFalha = id;
        motivoFalha = erro;
        dados["detalhe"] = erro;
        enviarJson(caminho + "/falha", "PUT", dados);
      } else {
        Serial.println("Manutencao: reiniciando ESP32");
        ESP.restart();
      }
    }
    xSemaphoreGive(travaCiclo);
  }

  void guardarMoeda() {
    if (!nvsAberta || filaMoedas.tamanho >= capacidadeMoedas) return;

    Moeda moeda;
    if (xQueuePeek(moedas, &moeda, 0) != pdTRUE) return;
    FilaPersistida proxima = filaMoedas;
    proxima.eventos[(proxima.inicio + proxima.tamanho) % capacidadeMoedas] = moeda;
    proxima.tamanho++;
    if (nvs.putBytes("moedas", &proxima, sizeof(proxima)) == sizeof(proxima)) {
      filaMoedas = proxima;
      xQueueReceive(moedas, &moeda, 0);
    }
  }

  bool enviarMoeda() {
    if (!filaMoedas.tamanho) return true;
    const Moeda& moeda = filaMoedas.eventos[filaMoedas.inicio];
    StaticJsonDocument<128> dados;
    dados["evento"] = moeda.id;
    dados["valor"] = moeda.centavos / 100.0;
    if (enviarJson(String("/registrar_moeda/") + OVERPAG_MAQUINA, "POST", dados) != 200) return false;
    FilaPersistida proxima = filaMoedas;
    proxima.inicio = (proxima.inicio + 1) % capacidadeMoedas;
    proxima.tamanho--;
    if (nvs.putBytes("moedas", &proxima, sizeof(proxima)) != sizeof(proxima)) return false;
    filaMoedas = proxima;
    return true;
  }

  void registrarResultadoLocal() {
    if (!aguardandoRele) return;
    bool concluido;
    if (xQueuePeek(resultados, &concluido, 0) == pdTRUE &&
        gravarFase(concluido ? Fase::Concluido : Fase::Incerto)) {
      aguardandoRele = false;
      xQueueReceive(resultados, &concluido, 0);
    }
  }

  bool atenderEntrega() {
    if (!nvsAberta || !memoriaEntregaValida || aguardandoRele) return true;
    if (!entrega.comando.id[0] && !consultar()) return false;
    if (!entrega.comando.id[0]) return true;

    String caminho = String("/maquinas/") + OVERPAG_MAQUINA + "/comandos/" + entrega.comando.id;
    StaticJsonDocument<128> dados;
    dados["execucao"] = entrega.execucao;
    switch (entrega.fase) {
      case Fase::Preparado: {
        int codigo = enviarJson(caminho + "/reserva", "PUT", dados);
        Serial.printf("API reserva: HTTP=%d\n", codigo);
        if (codigo == 409) return apagarEntrega();
        if (codigo != 204 || !gravarFase(Fase::Despachado)) return false;
        aguardandoRele = xQueueSend(comandos, &entrega.comando, 0) == pdTRUE;
        return aguardandoRele || gravarFase(Fase::Incerto);
      }
      case Fase::Despachado:
        return gravarFase(Fase::Incerto);
      case Fase::Concluido:
      case Fase::Incerto:
        dados["estado"] = entrega.fase == Fase::Concluido ? "concluido" : "incerto";
        return enviarJson(caminho + "/resultado", "PUT", dados) == 204 && apagarEntrega();
    }
    return false;
  }

  bool consultar() {
    if (!iniciarHttp(String("/verificar_pagamento/") + OVERPAG_MAQUINA)) return false;
    int codigo = http.GET();
    Serial.printf("API polling: HTTP=%d tamanho=%d\n", codigo, http.getSize());
    if (codigo < 0) {
      Serial.printf("API polling: %s\n", HTTPClient::errorToString(codigo).c_str());
      char erroTls[256] = {};
      int codigoTls = tls.lastError(erroTls, sizeof(erroTls));
      Serial.printf("API TLS: codigo=%d detalhe=%s\n", codigoTls, erroTls);
    }
    const int tamanhoAnunciado = http.getSize();
    if (codigo != 200 || tamanhoAnunciado == 0 ||
        tamanhoAnunciado > static_cast<int>(CorpoPolling::limite)) {
      tls.stop();
      http.end();
      return false;
    }

    // O proxy pode enviar Transfer-Encoding: chunked, sem Content-Length.
    // HTTPClient remove o enquadramento dos blocos antes de escrever no buffer.
    CorpoPolling corpo;
    const int lidos = http.writeToStream(&corpo);
    if (lidos <= 0 || static_cast<size_t>(lidos) != corpo.tamanho()) {
      Serial.printf("API polling: falha ao ler corpo (%d)\n", lidos);
      tls.stop();
      http.end();
      return false;
    }
    http.end();

    StaticJsonDocument<512> dados;
    const auto erro = deserializeJson(dados, corpo.dados(), corpo.tamanho());
    if (erro) {
      Serial.printf("API polling: JSON inválido (%s)\n", erro.c_str());
      return false;
    }

    Configuracao configuracao{};
    configuracao.preco = dados["preco_pix"].as<float>();
    int segundos = dados["tempo_segundos"].as<int>();
    if (isfinite(configuracao.preco) && configuracao.preco >= 0.01f && segundos >= 1 && segundos <= 3600) {
      configuracao.segundos = segundos;
      xQueueOverwrite(configuracoes, &configuracao);
    }

    const char* id = dados["command_id"] | "";
    int duracao = dados["tempo_liberado"].as<int>();
    if (strcmp(dados["status"] | "", "pendente") == 0) return true;
    if (strcmp(dados["status"] | "", "aprovado") != 0 ||
        !uuidValido(id) || duracao < 1 || duracao > 3600) return false;

    Entrega anterior = entrega;
    memcpy(entrega.comando.id, id, sizeof(entrega.comando.id));
    entrega.comando.segundos = duracao;
    gerarUuid(entrega.execucao);
    if (gravarFase(Fase::Preparado)) {
      Serial.println("API polling: comando pronto para reserva");
      return true;
    }
    Serial.println("API polling: falha ao gravar comando na NVS");
    entrega = anterior;
    return false;
  }
};

static void rodar(void*) {
  Rede rede;
  rede.executar();
}

static bool iniciar() {
  travaCiclo = xSemaphoreCreateMutex();
  comandos = xQueueCreate(1, sizeof(Comando));
  configuracoes = xQueueCreate(1, sizeof(Configuracao));
  resultados = xQueueCreate(1, sizeof(bool));
  moedas = xQueueCreate(16, sizeof(Moeda));
  resetWifi = xQueueCreate(1, sizeof(uint8_t));
  if (travaCiclo && comandos && configuracoes && resultados && moedas && resetWifi &&
      xTaskCreatePinnedToCore(rodar, "RedeOverPag", 12288, nullptr, 1, nullptr, 0) == pdPASS) {
    return true;
  }

  for (QueueHandle_t fila : {comandos, configuracoes, resultados, moedas, resetWifi}) {
    if (fila) vQueueDelete(fila);
  }
  if (travaCiclo) vSemaphoreDelete(travaCiclo);
  travaCiclo = nullptr;
  comandos = configuracoes = resultados = moedas = resetWifi = nullptr;
  return false;
}

static bool enfileirarMoeda(uint16_t centavos) {
  if (!moedas) return false;
  Moeda evento{};
  gerarUuid(evento.id);
  evento.centavos = centavos;
  return xQueueSend(moedas, &evento, 0) == pdTRUE;
}

static void solicitarWifi() {
  uint8_t pedido = 1;
  if (resetWifi) xQueueOverwrite(resetWifi, &pedido);
}

}  // namespace RedeOverPag
