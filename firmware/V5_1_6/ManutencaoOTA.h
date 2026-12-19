#pragma once

#include <SHA2Builder.h>
#include <esp_app_desc.h>
#include <esp_ota_ops.h>

namespace RedeOverPag {

// A IDE exporta um binário por máquina porque a configuração é individual.
static constexpr auto assinaturaOTA() {
  constexpr char prefixo[] = "OverPag/OTA:";
  struct Destino { char texto[sizeof(prefixo) - 1 + sizeof(OVERPAG_MAQUINA)]; };
  Destino destino{};
  for (size_t i = 0; i < sizeof(prefixo) - 1; ++i) destino.texto[i] = prefixo[i];
  for (size_t i = 0; i < sizeof(OVERPAG_MAQUINA); ++i) destino.texto[sizeof(prefixo) - 1 + i] = OVERPAG_MAQUINA[i];
  return destino;
}

static const char* gravarOTA(HTTPClient& http, const char* esperado, const esp_partition_t* particao) {
  if (!particao) return "Placa sem partição OTA disponível";
  if (http.GET() != 200) return "Falha ao baixar a imagem";
  const int tamanho = http.getSize();
  if (tamanho <= 0 || static_cast<size_t>(tamanho) > particao->size) return "Imagem incompatível com a partição";

  esp_ota_handle_t gravacao;
  if (esp_ota_begin(particao, tamanho, &gravacao) != ESP_OK) return "Falha ao preparar a partição";
  SHA256Builder hash;
  hash.begin();
  uint8_t bloco[1024];
  int restante = tamanho;
  const uint32_t inicio = millis();
  Stream& stream = http.getStream();
  stream.setTimeout(5000);
  while (restante > 0 && millis() - inicio < 90000U) {
    const size_t lido = stream.readBytes(bloco, min<size_t>(restante, sizeof(bloco)));
    if (!lido || esp_ota_write(gravacao, bloco, lido) != ESP_OK) break;
    hash.add(bloco, lido);
    restante -= lido;
  }
  hash.calculate();
  if (restante || hash.toString() != esperado) {
    esp_ota_abort(gravacao);
    return "Download incompleto ou integridade inválida";
  }
  if (esp_ota_end(gravacao) != ESP_OK) return "Imagem recusada pelo ESP32";
  return nullptr;
}
}
