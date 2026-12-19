import json
import os
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

DSN = os.environ.get("OVERPAG_TEST_DSN")
RAIZ = Path(__file__).resolve().parents[1]


@unittest.skipUnless(DSN, "requer OVERPAG_TEST_DSN apontando para cluster PostgreSQL vazio e descartável")
class EntregaPostgresTest(unittest.TestCase):
    @staticmethod
    def psql(*args):
        resultado = subprocess.run(
            ["psql", DSN, "-X", "-qAt", "-v", "ON_ERROR_STOP=1", *args],
            text=True, capture_output=True,
        )
        if resultado.returncode:
            raise RuntimeError(resultado.stderr)
        return resultado.stdout.strip()

    @classmethod
    def setUpClass(cls):
        cls.psql("-c", "create role anon; create role authenticated; create role service_role bypassrls")
        for migracao in sorted((RAIZ / "migrations").glob("*.sql")):
            cls.psql("-f", str(migracao))
        cls.psql("-f", str(RAIZ / "tests/postgres_fixture.sql"))
        cls.psql("-c", """
            insert into public.overpag_maquinas (id_maquina, token_sha256, rearmar_pix)
            select id_posto, encode(sha256(convert_to(id_posto, 'UTF8')), 'hex'), id_posto = 'caixa_d'
            from public.postos
        """)

    def consulta(self, sql):
        return self.psql("-c", f"set role service_role; {sql}")

    def poll(self, caixa):
        resultado = self.consulta(
            f"select overpag_poll('{caixa}', encode(sha256(convert_to('{caixa}', 'UTF8')), 'hex'))"
        )
        return json.loads(resultado)

    def concorrente(self, sqls):
        with ThreadPoolExecutor(max_workers=len(sqls)) as executor:
            return list(executor.map(self.consulta, sqls))

    def test_projeto_novo_restringe_dados_e_rpc_ao_backend(self):
        self.assertEqual(self.psql("-c", """
            select
                not has_table_privilege('anon', 'public.postos', 'SELECT'),
                not has_table_privilege('authenticated', 'public.pagamentos', 'SELECT'),
                not has_table_privilege('anon', 'public.overpag_webhooks', 'SELECT'),
                not has_function_privilege('anon', 'public.overpag_receber_pix(text,text,bigint,numeric)', 'EXECUTE'),
                has_table_privilege('service_role', 'public.overpag_webhooks', 'SELECT')
        """), "t|t|t|t|t")

    def test_faturamento_separa_caixas_e_respeita_dia_de_brasilia(self):
        self.consulta("""
            insert into public.pagamentos (id_maquina, id_pix, valor, tipo_pagamento, status, created_at) values
                ('caixa_a', 80001, 5.25, 'pix', 'approved', '2010-07-01 03:00+00'),
                ('caixa_a', null, 2, 'moeda', 'approved', '2010-07-02 02:59:59+00'),
                ('caixa_a', 80002, 80, 'pix', 'approved', '2010-07-01 02:59:59+00'),
                ('caixa_a', 80003, 80, 'pix', 'approved', '2010-07-02 03:00+00'),
                ('caixa_a', 80004, 80, 'pix', 'rejected', '2010-07-01 20:00+00'),
                ('caixa_a_lavadora', 80005, 9.75, 'pix', 'approved', '2010-07-01 20:00+00');
        """)
        linhas = json.loads(self.consulta("select overpag_painel_faturamento('2010-07-01','2010-07-01')"))
        caixas = {item["id_maquina"]: item for item in linhas}
        self.assertEqual(caixas["caixa_a"], {"id_maquina": "caixa_a", "id_posto": "posto", "pix_centavos": 525,
                                            "moeda_centavos": 200, "registros": 2})
        self.assertEqual(caixas["caixa_a_lavadora"]["pix_centavos"], 975)
        self.assertEqual(caixas["caixa_d"]["registros"], 0)
        self.assertEqual(self.psql("-c", """
            select has_function_privilege('authenticated', 'public.overpag_painel_faturamento(date,date)', 'EXECUTE')
        """), "f")

    def test_pix_conta_caixa_retry_reserva_e_ack(self):
        evento = "select overpag_receber_pix('posto','caixa_a_lavadora_2026',123,2)"
        self.assertCountEqual(self.concorrente([evento, evento]), ["registrado", "duplicado"])
        self.assertEqual(self.consulta(
            "select overpag_receber_pix('outro','caixa_a_lavadora_2026',124,2)"
        ), "ignorado")
        self.assertEqual(self.consulta("select count(*) from pagamentos where id_pix = 123"), "1")
        self.assertEqual(self.poll("caixa_a")["status"], "pendente")
        comando = self.poll("caixa_a_lavadora")
        self.assertEqual(comando["id_pix"], "123")
        self.assertEqual(comando["tempo_liberado"], 120)
        self.assertEqual(self.poll("caixa_a_lavadora"), comando)
        self.assertEqual(self.consulta("select overpag_poll('caixa_a_lavadora', repeat('a', 64))"), "")

        comando_id = comando["command_id"]
        tentativas = [uuid4(), uuid4()]
        reservas = [
            f"select overpag_reservar('caixa_a_lavadora','{comando_id}','{execucao}')"
            for execucao in tentativas
        ]
        resultados = self.concorrente(reservas)
        self.assertCountEqual(resultados, ["t", "f"])
        ganhadora = resultados.index("t")
        self.assertEqual(self.consulta(reservas[ganhadora]), "t")
        self.assertEqual(self.consulta("select processado from pagamentos where id_pix = 123"), "f")
        ack = f"select overpag_finalizar('caixa_a_lavadora','{comando_id}','{tentativas[ganhadora]}','concluido')"
        self.assertEqual(self.consulta(ack), "t")
        self.assertEqual(self.consulta(ack), "t")
        self.assertEqual(self.consulta("select processado from pagamentos where id_pix = 123"), "t")
        self.assertEqual(self.poll("caixa_a_lavadora")["status"], "pendente")

    def test_voucher_so_um_resgate_e_retry_preserva_comando(self):
        pedidos = [
            f"select overpag_resgatar_voucher('{caixa}', 'VOUCHER1', '{uuid4()}')"
            for caixa in ["caixa_a", "caixa_c"]
        ]
        respostas = [json.loads(resposta) for resposta in self.concorrente(pedidos)]
        estados = [resposta["status"] for resposta in respostas]
        self.assertCountEqual(estados, ["enfileirado", "negado"])
        vencedor = estados.index("enfileirado")
        self.assertEqual(json.loads(self.consulta(pedidos[vencedor])), respostas[vencedor])

    def test_rearme_tem_lease_e_valor_independente_do_pagamento(self):
        self.assertEqual(self.consulta(
            "select overpag_receber_pix('posto','caixa_d',155,1)"
        ), "sem_liberacao")
        self.assertEqual(self.consulta(
            "select overpag_receber_pix('posto','caixa_d',156,2)"
        ), "registrado")
        self.consulta("update overpag_rearmes set disponivel_em = now()")
        leases = [uuid4(), uuid4()]
        resultados = self.concorrente([
            f"select to_jsonb(r) from overpag_pegar_rearme('{lease}') r" for lease in leases
        ])
        tarefas = [json.loads(resultado) for resultado in resultados if resultado]
        self.assertEqual(len(tarefas), 1)
        tarefa = tarefas[0]
        self.assertEqual((tarefa["id_pix"], tarefa["valor"]), (155, 2.0))
        self.consulta(f"select overpag_finalizar_rearme('{tarefa['id']}','{tarefa['lease']}',null)")
        self.assertEqual(self.consulta(
            f"select id_pix from overpag_pegar_rearme('{uuid4()}')"
        ), "156")

    def test_incerto_nao_reentrega_nem_confirma_servico(self):
        self.assertEqual(self.consulta(
            "select overpag_receber_pix('posto','caixa_c',157,3)"
        ), "registrado")
        comando = self.poll("caixa_c")["command_id"]
        execucao = uuid4()
        args = f"'caixa_c','{comando}','{execucao}'"
        self.assertEqual(self.consulta(f"select overpag_reservar({args})"), "t")
        self.assertEqual(self.consulta(f"select overpag_finalizar({args},'incerto')"), "t")
        self.assertEqual(self.consulta(f"select overpag_finalizar({args},'incerto')"), "t")
        self.assertEqual(self.consulta(f"select overpag_reservar({args})"), "f")
        self.assertEqual(self.consulta(f"select overpag_finalizar({args},'concluido')"), "f")
        self.assertEqual(self.poll("caixa_c")["status"], "pendente")
        self.assertEqual(self.consulta("select processado from pagamentos where id_pix = 157"), "f")

    def test_emissao_repetida_preserva_codigo(self):
        pedido = uuid4()
        sql = f"select overpag_emitir_voucher('posto','{pedido}','calibrador','CUPOM123')"
        respostas = [json.loads(resposta) for resposta in self.concorrente([sql, sql])]
        self.assertEqual(respostas, [{"status": "sucesso", "codigo_barras": "CUPOM123"}] * 2)
        self.assertEqual(self.consulta("select count(*) from vouchers where codigo_barras = 'CUPOM123'"), "1")
        with self.assertRaisesRegex(RuntimeError, "Código de voucher já registrado"):
            self.consulta(f"select overpag_emitir_voucher('posto','{uuid4()}','calibrador','CUPOM123')")

    def test_moeda_repetida_grava_uma_unica_vez(self):
        evento = uuid4()
        sql = f"select overpag_registrar_moeda('caixa_c','{evento}',2)"
        self.assertEqual(self.concorrente([sql, sql]), ["t", "t"])
        self.assertEqual(self.consulta(
            "select count(*) from pagamentos where id_maquina = 'caixa_c' and tipo_pagamento = 'moeda'"
        ), "1")
        self.assertEqual(self.consulta(
            f"select overpag_registrar_moeda('caixa_c','{evento}',3)"
        ), "f")

    def nova_maquina(self):
        caixa = "painel_" + uuid4().hex
        self.psql("-c", f"""
            insert into postos(id_posto,id_cliente,preco_pix,tempo_segundos,tipo_servico)
            values('{caixa}','cliente_painel',2,240,'calibrador');
            insert into overpag_maquinas(id_maquina,token_sha256)
            values('{caixa}',encode(sha256(convert_to('{caixa}','UTF8')),'hex'))
        """)
        return caixa

    def test_painel_contato_rotulos_comando_e_expiracao(self):
        caixa = self.nova_maquina()
        pedido = uuid4()
        sql = f"select overpag_painel_acao('{caixa}','{pedido}','liberar')"
        self.assertEqual(self.consulta(sql), "offline")
        self.assertEqual(self.consulta(f"select overpag_poll('{caixa}',repeat('0',64))"), "")
        self.poll(caixa)
        self.assertEqual(self.concorrente([sql, sql]), ["ok", "ok"])
        self.assertEqual(self.poll(caixa)["command_id"], str(pedido))
        self.consulta(f"update overpag_comandos set criado_em=now()-interval '2 minutes' where id='{pedido}'")
        self.assertEqual(self.consulta(f"select overpag_reservar('{caixa}','{pedido}','{uuid4()}')"), "f")
        self.assertEqual(self.poll(caixa)["status"], "pendente")
        self.consulta(f"select overpag_painel_rotulos('{caixa}',array['Manutenção'])")
        self.consulta(f"update overpag_maquinas set ultimo_contato=now()-interval '2 minutes' where id_maquina='{caixa}'")
        lista = json.loads(self.consulta("select overpag_painel_lista()"))
        m = next(item for item in lista if item["id_maquina"] == caixa)
        self.assertFalse(m["online"])
        self.assertEqual(m["rotulos"], ["Manutenção"])
        self.assertEqual(m["historico"][0]["estado"], "expirado")
        self.assertNotIn("token_sha256", m)
        self.poll(caixa)
        self.assertTrue(next(m["online"] for m in json.loads(self.consulta("select overpag_painel_lista()"))
                             if m["id_maquina"] == caixa))
        novo, execucao = uuid4(), uuid4()
        self.assertEqual(self.consulta(f"select overpag_painel_acao('{caixa}','{novo}','liberar')"), "ok")
        self.assertEqual(self.poll(caixa)["tempo_liberado"], 240)
        self.assertEqual(self.consulta(f"select overpag_reservar('{caixa}','{novo}','{execucao}')"), "t")
        self.assertEqual(self.consulta(f"select overpag_finalizar('{caixa}','{novo}','{execucao}','concluido')"), "t")

    def test_painel_cancelar_reinicio_desbloqueia_fila_sem_cancelar_reserva(self):
        caixa, pedido, boot = self.nova_maquina(), uuid4(), uuid4()
        self.consulta(f"""
            select overpag_presenca('{caixa}', encode(sha256(convert_to('{caixa}','UTF8')),'hex'),
                '{boot}', repeat('a',64))
        """)
        self.assertEqual(self.consulta(f"select overpag_painel_acao('{caixa}','{pedido}','reiniciar')"), "ok")
        self.assertEqual(self.consulta(f"select overpag_painel_acao('{caixa}','{uuid4()}','liberar')"), "ocupada")
        self.assertEqual(self.consulta(f"select overpag_cancelar_reinicio('{caixa}','{pedido}')"), "t")
        self.assertEqual(self.consulta(f"select overpag_cancelar_reinicio('{caixa}','{pedido}')"), "t")
        self.assertEqual(self.consulta(f"select overpag_assumir_manutencao('{caixa}','{pedido}','{boot}')"), "f")
        self.assertEqual(self.consulta(f"select overpag_painel_acao('{caixa}','{uuid4()}','liberar')"), "ok")

        outra, reservado = self.nova_maquina(), uuid4()
        self.consulta(f"""
            select overpag_presenca('{outra}', encode(sha256(convert_to('{outra}','UTF8')),'hex'),
                '{boot}', repeat('a',64))
        """)
        self.assertEqual(self.consulta(f"select overpag_painel_acao('{outra}','{reservado}','reiniciar')"), "ok")
        self.assertEqual(self.consulta(f"select overpag_assumir_manutencao('{outra}','{reservado}','{boot}')"), "t")
        self.assertEqual(self.consulta(f"select overpag_cancelar_reinicio('{outra}','{reservado}')"), "f")

    def test_painel_ota_so_confirma_apos_boot_da_compilacao_e_descarta_imagem(self):
        caixa = self.nova_maquina()
        boot, pedido = uuid4(), uuid4()
        def presenca(b, firmware):
            return json.loads(self.consulta(f"select overpag_presenca('{caixa}',"
                f"encode(sha256(convert_to('{caixa}','UTF8')),'hex'),'{b}',repeat('{firmware}',64))"))
        self.assertEqual(presenca(boot, "a"), {})
        self.assertEqual(self.consulta(f"select overpag_painel_acao('{caixa}','{pedido}','atualizar',"
                                      "repeat('c',64),repeat('b',64),'YWJj')"), "ok")
        self.assertEqual(presenca(boot, "a")["tipo"], "atualizar")
        self.assertEqual(self.consulta(f"select overpag_assumir_manutencao('{caixa}','{pedido}','{uuid4()}')"), "f")
        self.assertEqual(self.consulta(f"select overpag_assumir_manutencao('{caixa}','{pedido}','{boot}')"), "t")
        self.assertEqual(presenca(boot, "a")["id"], str(pedido))
        self.assertEqual(presenca(uuid4(), "b"), {})
        self.assertEqual(self.consulta(f"select estado,imagem is null from overpag_manutencao where id='{pedido}'"), "concluido|t")

    def test_painel_renovacao_offline_sem_pagamento_ficticio(self):
        pedido = uuid4()
        caixa = self.nova_maquina()
        sql = f"select overpag_painel_acao('{caixa}','{pedido}','renovar')"
        self.assertEqual(self.concorrente([sql,sql]), ["ok","ok"])
        self.assertEqual(self.consulta(f"select count(*) from overpag_rearmes where id='{pedido}' and id_pix is null"), "1")
        lease = uuid4()
        self.assertEqual(self.consulta(f"select id from overpag_pegar_rearme('{lease}')"), str(pedido))
        self.consulta(f"select overpag_finalizar_rearme('{pedido}','{lease}',null)")


if __name__ == "__main__":
    unittest.main()
