import os
import time
import asyncio 
import requests
import mercadopago
import secrets # Gerador criptográfico seguro (substitui o random)
import string
from fastapi import FastAPI, Request, Header
from supabase import create_client, Client
from dotenv import load_dotenv
from pydantic import BaseModel, Field

load_dotenv()
app = FastAPI()

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# =====================================================================
# FUNÇÕES AUXILIARES
# =====================================================================
def gerar_token_seguro(tamanho=8):
    caracteres = string.ascii_uppercase + string.digits
    # 🟢 CORREÇÃO 3: Usando 'secrets' no lugar de 'random' para segurança total
    return ''.join(secrets.choice(caracteres) for _ in range(tamanho))

# =====================================================================
# MODELOS DE DADOS E CACHE (MEMÓRIA RAM)
# =====================================================================
class MoedaPayload(BaseModel):
    valor: float

class PedidoVoucherPayload(BaseModel):
    tipo_servico: str = Field(..., example="banho", description="Use 'banho' ou 'calibrador'")

class LeituraGM65Payload(BaseModel):
    codigo: str

cache_maquinas = {}

# =====================================================================
# ROTA 1: WEBHOOK MULTI-CLIENTES + CACHE
# =====================================================================
@app.post("/webhook/{id_conta_principal}")
async def receber_webhook(id_conta_principal: str, request: Request):

    print(f"🚪 1. Webhook acionado! Cliente: {id_conta_principal}")

    id_pagamento = request.query_params.get("id")
    if not id_pagamento:
        try:
            dados = await request.json()
            id_pagamento = dados.get("data", {}).get("id") or dados.get("id")
        except:
            pass

    print(f"📦 2. ID do PIX extraído: {id_pagamento}")

    if id_pagamento:
        resposta_cliente = supabase.table("postos").select("access_token").eq("id_cliente", id_conta_principal).limit(1).execute()

        if not resposta_cliente.data:
            print(f"❌ 3. ERRO: Cliente '{id_conta_principal}' não encontrado no banco ou sem token!")
            return {"status": "erro", "mensagem": "Token não encontrado"}

        token_do_cliente = resposta_cliente.data[0]["access_token"]
        print(f"🔑 3. Token do cliente {id_conta_principal} encontrado!")

        sdk_cliente = mercadopago.SDK(token_do_cliente)
        resposta = sdk_cliente.payment().get(id_pagamento)
        pagamento = resposta.get("response", {})

        status_pix = pagamento.get("status")
        print(f"🔍 4. Status do PIX no Mercado Pago: {status_pix}")

        if status_pix == "approved":
            valor = pagamento.get("transaction_amount")
            id_bruto = pagamento.get("external_reference")

            if not id_bruto:
                print("⚠️ 5. PIX aprovado, mas não veio de um Adesivo nosso. Ignorando.")
                return {"status": "ok"}

            id_maquina_real = id_bruto.split("_")[0] 
            print(f"🎯 5. PIX destinado para a máquina: {id_maquina_real}")

            try:
                # 1. Salva no banco (Segurança Contábil)
                supabase.table("pagamentos").insert({
                    "id_pix": int(id_pagamento),
                    "valor": float(valor),
                    "status": "approved",
                    "processado": False,
                    "id_maquina": id_maquina_real
                }).execute()
                print(f"✅ 6. PIX salvo no banco de dados!")

                # 2. 🔥 INJETA NO CACHE 🔥
                if id_maquina_real not in cache_maquinas:
                    cache_maquinas[id_maquina_real] = {"pagamento_pendente": None, "config": {}, "ultima_atualizacao": 0}
                
                cache_maquinas[id_maquina_real]["pagamento_pendente"] = {
                    "id_pix": int(id_pagamento),
                    "valor": float(valor)
                }

                # ==========================================================
                # O REARME AUTOMÁTICO (Dinâmico e Anti-Bugs)
                # ==========================================================
                resp_user = requests.get("https://api.mercadopago.com/users/me", headers={"Authorization": f"Bearer {token_do_cliente}"})
                user_id = resp_user.json().get("id")

                if user_id:
                    url_rearme = f"https://api.mercadopago.com/instore/orders/qr/seller/collectors/{user_id}/pos/{id_maquina_real}/qrs"
                    id_unico_pedido = f"{id_maquina_real}_{int(time.time())}"

                    pedido_rearme = {
                        "external_reference": id_unico_pedido, 
                        "title": "Calibrador Automotivo",
                        "description": f"Ficha de R$ {valor}",
                        "expiration_date": "2035-12-31T23:59:59.000-03:00",
                        "total_amount": float(valor),
                        "items": [
                            {
                                "title": "Tempo de Calibrador",
                                "unit_price": float(valor),
                                "quantity": 1,
                                "unit_measure": "unit",
                                "total_amount": float(valor)
                            }
                        ]
                    }
                    
                    
                    await asyncio.sleep(1.5) 
                    
                    resposta_rearme = requests.put(url_rearme, json=pedido_rearme, headers={"Authorization": f"Bearer {token_do_cliente}"})
                    if resposta_rearme.status_code not in [200, 201]:
                        print(f"❌ Erro no Rearme: {resposta_rearme.text}")
                    else:
                        print(f"🔄 7. Rearme concluído com sucesso!")
                # ==========================================================

            except Exception as e:
                print(f"❌ ERRO CRÍTICO no banco de dados: {e}")

    return {"status": "ok"}

# =====================================================================
# ROTA 2: ESP32 PERGUNTA AO SERVIDOR (COM SUPER CACHE)
# =====================================================================
@app.get("/verificar_pagamento/{id_maquina}")
def verificar_pagamento(id_maquina: str):
    try:
        tempo_atual = time.time()
        
        if id_maquina not in cache_maquinas:
            cache_maquinas[id_maquina] = {"pagamento_pendente": None, "config": {}, "ultima_atualizacao": 0}
            
        maquina = cache_maquinas[id_maquina]

        if tempo_atual - maquina["ultima_atualizacao"] > 60:
            resposta_posto = supabase.table("postos").select("preco_pix, tempo_segundos, url_ota").eq("id_posto", id_maquina).execute()
            
            if resposta_posto.data:
                maquina["config"] = resposta_posto.data[0]
                
                if maquina["pagamento_pendente"] is None:
                    resp_pix_perdido = supabase.table("pagamentos").select("*").eq("processado", False).eq("id_maquina", id_maquina).limit(1).execute()
                    if resp_pix_perdido.data and len(resp_pix_perdido.data) > 0:
                        maquina["pagamento_pendente"] = {
                            "id_pix": resp_pix_perdido.data[0]["id_pix"],
                            "valor": resp_pix_perdido.data[0]["valor"]
                        }
                        
                maquina["ultima_atualizacao"] = tempo_atual
            else:
                return {"status": "erro", "mensagem": "Máquina não configurada no banco"}

        config = maquina["config"]
        pagamento = maquina["pagamento_pendente"]
        
        preco_esperado = config.get("preco_pix", 2.0)
        tempo_liberado = config.get("tempo_segundos", 240)
        link_atualizacao = config.get("url_ota")

        resposta_esp = {
            "status": "pendente",
            "preco_pix": preco_esperado,
            "tempo_segundos": tempo_liberado
        }

        if link_atualizacao and len(link_atualizacao) > 10:
            resposta_esp["url_ota"] = link_atualizacao

        if pagamento:
            valor_pago = pagamento["valor"]
            id_pix = pagamento["id_pix"]

            if valor_pago >= preco_esperado:
                supabase.table("pagamentos").update({"processado": True}).eq("id_pix", id_pix).execute()
                maquina["pagamento_pendente"] = None 
                
                print(f"🚀 BOMBA LIBERADA VIA CACHE! Máquina: {id_maquina} | Pagou: R${valor_pago}")
                resposta_esp["status"] = "aprovado"
                resposta_esp["tempo_liberado"] = tempo_liberado
                return resposta_esp
            else:
                supabase.table("pagamentos").update({"processado": True}).eq("id_pix", id_pix).execute()
                maquina["pagamento_pendente"] = None 
                
                print(f"⚠️ GOLPE BLOQUEADO! Máquina: {id_maquina} | Pagou R${valor_pago} (Esperado R${preco_esperado})")
                return resposta_esp

        return resposta_esp

    except Exception as e:
        print(f"Erro ao verificar máquina {id_maquina}: {e}")
        return {"status": "erro", "mensagem": str(e)}

# =====================================================================
# ROTA 3: REGISTRAR MOEDAS FÍSICAS
# =====================================================================
@app.post("/registrar_moeda/{id_maquina}")
async def registrar_moeda(id_maquina: str, payload: MoedaPayload):
    try:
        dados_moeda = {
            "id_maquina": id_maquina,
            "valor": payload.valor,
            "tipo_pagamento": "moeda",
            "status": "approved",
            "processado": True 
        }

        supabase.table("pagamentos").insert(dados_moeda).execute()
        print(f"🪙 SUCESSO: Moeda de R$ {payload.valor} salva na máquina {id_maquina}!")
        return {"status": "sucesso", "mensagem": "Moeda gravada com sucesso"}

    except Exception as e:
        print(f"❌ Erro ao salvar moeda: {e}")
        return {"status": "erro", "mensagem": str(e)}


# =====================================================================
# ROTA 4: PONTUAX SOLICITA GERAÇÃO DE VOUCHER
# =====================================================================
@app.post(
    "/api/pontuax/gerar_voucher",
    tags=["Integração PontuaX"],
    summary="Gera voucher de serviço",
    description="Requer Authorization: Bearer {token_do_posto} no Header."
)
async def gerar_voucher_pontuax(
    payload: PedidoVoucherPayload, 
    authorization: str = Header(None)
):
    # 🟢 CORREÇÃO 2: Blindagem contra Header mal formatado
    if not authorization or not authorization.startswith("Bearer "):
        return {"status": "erro", "mensagem": "Token ausente ou mal formatado"}

    partes_token = authorization.split(" ")
    if len(partes_token) < 2:
        return {"status": "erro", "mensagem": "Formato de token inválido"}
        
    token_recebido = partes_token[1]

    try:
        resposta_grupo = supabase.table("postos").select("id_cliente").eq("token_pontuax", token_recebido).limit(1).execute()

        if not resposta_grupo.data:
            return {"status": "erro", "mensagem": "Acesso negado. Token inválido."}

        cliente_dono = resposta_grupo.data[0]["id_cliente"] 
        
        codigo_gerado = gerar_token_seguro()
        
        supabase.table("vouchers").insert({
            "codigo_barras": codigo_gerado,
            "id_cliente": cliente_dono,
            "tipo_servico": payload.tipo_servico.lower(),
            "status": "pendente"
        }).execute()
        
        print(f"✅ Voucher {codigo_gerado} gerado! Serviço: {payload.tipo_servico} | Cliente: {cliente_dono}")
        
        return {
            "status": "sucesso", 
            "codigo_barras": codigo_gerado
        }
        
    except Exception as e:
        print(f"❌ Erro ao gerar voucher: {e}")
        return {"status": "erro", "mensagem": "Falha interna"}


# =====================================================================
# ROTA 5: ESP32 VALIDA A LEITURA DO GM65 (QR CODE / BARCODE)
# =====================================================================
@app.post("/validar_qr/{id_maquina}")
async def validar_qr_maquina(id_maquina: str, payload: LeituraGM65Payload):
    codigo_recebido = payload.codigo
    
    try:
        resposta_maquina = supabase.table("postos").select("id_cliente, tipo_servico, tempo_segundos").eq("id_posto", id_maquina).execute()
        
        if not resposta_maquina.data:
            print(f"❌ Máquina {id_maquina} não encontrada no BD.")
            return {"status": "erro", "mensagem": "Máquina não configurada."}
            
        dados_maquina = resposta_maquina.data[0]
        cliente_da_maquina = dados_maquina["id_cliente"]
        servico_da_maquina = dados_maquina["tipo_servico"]
        tempo_fixo_maquina = dados_maquina["tempo_segundos"]
        
        resposta_voucher = supabase.table("vouchers").select("*")\
            .eq("codigo_barras", codigo_recebido)\
            .eq("id_cliente", cliente_da_maquina)\
            .eq("tipo_servico", servico_da_maquina)\
            .eq("status", "pendente")\
            .execute()
            
        if resposta_voucher.data and len(resposta_voucher.data) > 0:
            voucher_valido = resposta_voucher.data[0]
            
            supabase.table("vouchers").update({"status": "usado"}).eq("id", voucher_valido["id"]).execute()
                
            print(f"🚀 VOUCHER APROVADO! Máquina: {id_maquina} | Tempo: {tempo_fixo_maquina}s.")
            
            return {"status": "aprovado", "tempo_liberado": tempo_fixo_maquina}
            
        else:
            print(f"⚠️ VOUCHER NEGADO! Lida na {id_maquina}. Código: {codigo_recebido}")
            return {"status": "negado"}
            
    except Exception as e:
        print(f"❌ Erro crítico: {e}")
        return {"status": "erro"}