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


if __name__ == "__main__":
    unittest.main()
