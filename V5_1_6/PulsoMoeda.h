#pragma once

#include <stdint.h>

class PulsoMoeda {
 public:
  enum class Resultado : uint8_t { Aguardando, Valido, ForaDaFaixa };

  __attribute__((always_inline)) inline Resultado registrarBorda(bool nivelBaixo, uint64_t agoraUs) {
    if (nivelBaixo) {
      if (!emPulso) {
        inicioUs = agoraUs;
        emPulso = true;
      }
      return Resultado::Aguardando;
    }
    if (!emPulso) return Resultado::Aguardando;

    emPulso = false;
    const uint64_t larguraUs = agoraUs - inicioUs;
    return larguraUs >= 15000 && larguraUs <= 500000
        ? Resultado::Valido : Resultado::ForaDaFaixa;
  }

 private:
  uint64_t inicioUs = 0;
  bool emPulso = false;
};
