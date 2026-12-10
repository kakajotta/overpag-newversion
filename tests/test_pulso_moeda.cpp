#include <cassert>

#include "../firmware/V5_1_6/PulsoMoeda.h"

int main() {
  using Resultado = PulsoMoeda::Resultado;
  PulsoMoeda pulso;

  assert(pulso.registrarBorda(false, 0) == Resultado::Aguardando);
  pulso.registrarBorda(true, 0);
  assert(pulso.registrarBorda(false, 15000) == Resultado::Valido);

  pulso.registrarBorda(true, 20000);
  assert(pulso.registrarBorda(false, 22000) == Resultado::ForaDaFaixa);
  pulso.registrarBorda(true, 525000);
  assert(pulso.registrarBorda(false, 540000) == Resultado::Valido);
  assert(pulso.registrarBorda(false, 560000) == Resultado::Aguardando);

  pulso.registrarBorda(true, 600000);
  pulso.registrarBorda(true, 604000);
  assert(pulso.registrarBorda(false, 615000) == Resultado::Valido);

  pulso.registrarBorda(true, 700000);
  assert(pulso.registrarBorda(false, 1200000) == Resultado::Valido);
  pulso.registrarBorda(true, 1500000);
  assert(pulso.registrarBorda(false, 2000001) == Resultado::ForaDaFaixa);

  // Duas quedas curtas separadas nunca formam um pulso válido.
  pulso.registrarBorda(true, 2100000);
  assert(pulso.registrarBorda(false, 2102000) == Resultado::ForaDaFaixa);
  pulso.registrarBorda(true, 2120000);
  assert(pulso.registrarBorda(false, 2123000) == Resultado::ForaDaFaixa);

  // Um sinal baixo por mais de 71 minutos também é descartado.
  pulso.registrarBorda(true, 2200000);
  assert(pulso.registrarBorda(false, 2200000 + (1ULL << 32) + 20000) == Resultado::ForaDaFaixa);
}
