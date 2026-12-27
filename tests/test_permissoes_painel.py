"""Permissões específicas: cada recurso sem precisar de administrador, e só nas operações da pessoa."""
from __future__ import annotations

import os
import unittest
import uuid
from inspect import Parameter, signature
from typing import Any
from unittest.mock import MagicMock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bot_api.routes.admin_colaboradores import create_admin_colaboradores_router
from bot_api.routes.admin_estoque import create_admin_estoque_router
from bot_api.routes.admin_liga_entrega import create_admin_liga_entrega_router
from bot_api.routes.admin_pedidos import _bloqueio_payload, create_admin_pedidos_router
from bot_api.routes.admin_pedidos_liberacoes import create_admin_pedidos_liberacoes_router
from bot_api.routes.admin_promax import create_admin_promax_router
from bot_api.services.admin_broadcast_service import _panel_context_allowed_broadcast_filiais
from bot_api.services.admin_panel_user_service import PANEL_FEATURES, AdminPanelUserService
from bot_api.services.panel_escopo import completar_permissoes, filiais_liberadas, tem_permissao

ADMIN = {"is_admin": True, "username": "chefe"}


def usuario(*features: str, filiais=("3",), setores=(), gvs=()) -> dict[str, Any]:
    return {"auth_type": "user", "mode": "usuario", "is_admin": False, "username": "apr", "features": features, "filiais": filiais, "seller_scopes": setores, "gv_scopes": gvs}


def _feature(context, nome):
    if not context.get("is_admin") and nome not in context.get("features", ()):
        raise HTTPException(status_code=403, detail="Acesso nao permitido para este perfil.")


def cliente(fabrica, contexto, **deps) -> TestClient:
    kwargs = {}
    for nome, parametro in signature(fabrica).parameters.items():
        if nome == "require_admin_panel_auth":
            kwargs[nome] = lambda **_: contexto
        elif nome == "require_admin_panel_feature":
            kwargs[nome] = _feature
        elif nome in deps:
            kwargs[nome] = deps[nome]
        elif parametro.default is Parameter.empty:
            kwargs[nome] = MagicMock()
    app = FastAPI()
    app.include_router(fabrica(**kwargs))
    return TestClient(app)


def pedido(numero: int, unidade: str, gv: str = "4", vendedor: str = "401") -> dict[str, Any]:
    return {"id": f"job{numero}", "job_type": "digitacao_030104", "created_by": "rn", "status": "success", "created_at": "2026-12-24T18:00:00+00:00",
            "payload": {"digitacao": {"unidade": unidade, "pedidos": [{"ref": "r", "cliente": "1", "gv": gv, "vendedor": vendedor, "operacao": "1", "itens": []}]}}, "result": {}}


class PedidosTest(unittest.TestCase):
    jobs = [pedido(1, "2210003"), pedido(2, "0640001"), pedido(3, "2210003", gv="2", vendedor="201")]

    def ver(self, contexto):
        fila = MagicMock()
        fila.list_jobs.return_value = self.jobs
        fila.get_job.side_effect = lambda job_id: next(job for job in self.jobs if job["id"] == job_id)
        gerentes, produtos = MagicMock(), MagicMock()
        gerentes.nomes.return_value = {}
        produtos.lookup_fatores_hecto.return_value = {}
        return cliente(create_admin_pedidos_router, contexto, promax_jobs_service=fila, gerentes_vendas_service=gerentes, dprodutos_import_service=produtos)

    def linhas(self, contexto):
        resposta = self.ver(contexto).get("/api/admin/pedidos/gerencial/auditoria")
        self.assertEqual(resposta.status_code, 200, resposta.text)
        return sorted(item["job_id"] for item in resposta.json()["rows"])

    def test_gerencial_abre_sem_admin_e_so_mostra_o_escopo(self):
        self.assertEqual(self.ver(usuario("pedidos")).get("/api/admin/pedidos/gerencial/auditoria").status_code, 403)
        base = ("pedidos", "pedidos_gerencial")
        self.assertEqual(self.linhas(ADMIN), ["job1", "job2", "job3"])
        self.assertEqual(self.linhas(usuario(*base)), ["job1", "job3"])
        self.assertEqual(self.linhas(usuario(*base, filiais=("*",))), ["job1", "job2", "job3"])
        self.assertEqual(self.linhas(usuario(*base, filiais=(), gvs=("3-4",))), ["job1"])
        self.assertEqual(self.linhas(usuario(*base, filiais=(), setores=("3-201",))), ["job3"])

    def test_filtro_de_filial_e_detalhe_nao_furam_o_escopo(self):
        client = self.ver(usuario("pedidos", "pedidos_gerencial"))
        self.assertEqual(client.get("/api/admin/pedidos/gerencial/auditoria?filial=1").json()["rows"], [])
        self.assertEqual(client.get("/api/admin/pedidos/gerencial/auditoria/job1").status_code, 200)
        self.assertEqual(client.get("/api/admin/pedidos/gerencial/auditoria/job2").status_code, 404)

    def test_ver_o_gerencial_nao_da_direito_de_mudar_regras(self):
        self.assertEqual(self.ver(usuario("pedidos", "pedidos_gerencial")).get("/api/admin/pedidos/gerencial/config").status_code, 403)
        self.assertNotEqual(self.ver(usuario("pedidos", "pedidos_regras")).get("/api/admin/pedidos/gerencial/produtos?filial=3&busca=abc").status_code, 403)


class LiberacaoTest(unittest.TestCase):
    def test_lista_e_libera_so_na_operacao_da_pessoa(self):
        inadimplencia, liberacoes = MagicMock(), MagicMock()
        inadimplencia.count_clients_in_scope.return_value = 0
        inadimplencia.list_client_summaries_in_scope.return_value = []
        liberacoes.listar.return_value = {"3_1": {"filial": "3", "cliente": "1"}, "1_9": {"filial": "1", "cliente": "9"}}
        liberacoes.liberar.return_value = {"filial": "3", "cliente": "1", "motivo": "x", "valida_ate": "2026-12-30"}
        deps = dict(inadimplencia_query_service=inadimplencia, pedido_liberacoes_service=liberacoes)
        rota = "/api/admin/pedidos/gerencial/"
        self.assertEqual(cliente(create_admin_pedidos_liberacoes_router, usuario("pedidos"), **deps).get(rota + "bloqueados").status_code, 403)
        client = cliente(create_admin_pedidos_liberacoes_router, usuario("pedidos", "pedidos_liberar"), **deps)
        dados = client.get(rota + "bloqueados").json()
        self.assertEqual(([item["filial"] for item in dados["liberacoes"]], [item["codigo"] for item in dados["filiais"]]), (["3"], ["3"]))
        self.assertEqual(inadimplencia.count_clients_in_scope.call_args.kwargs["allowed_sectors"], ["filial:3"])
        self.assertEqual(client.get(rota + "bloqueados?filial=1").status_code, 403)
        corpo = {"filial": "3", "cliente": "1", "nome": "A", "motivo": "Acordo de pagamento", "dias": 1}
        self.assertEqual(client.post(rota + "liberacoes", json=corpo).status_code, 201)
        self.assertEqual(client.post(rota + "liberacoes", json={**corpo, "filial": "1"}).status_code, 403)
        self.assertEqual(client.delete(rota + "liberacoes/1/9").status_code, 403)


class EstoqueTest(unittest.TestCase):
    def ver(self, contexto):
        consulta, self.fila = MagicMock(), MagicMock()
        consulta.dashboard.return_value = {"ready": True}
        self.fila.enqueue_job.return_value = {"id": "1"}
        return cliente(create_admin_estoque_router, contexto, estoque_query_service=consulta, promax_jobs_service=self.fila)

    def test_todas_as_operacoes_e_carteira_abrem_o_estoque(self):
        abre = lambda contexto, filial="3": self.ver(contexto).get(f"/api/admin/estoque?filial={filial}").status_code
        self.assertEqual((abre(usuario("estoque", filiais=("*",))), abre(usuario("estoque", filiais=(), setores=("3-107",)))), (200, 200))
        self.assertEqual((abre(usuario("estoque"), "1"), abre(usuario("estoque", filiais=()))), (403, 403))

    def test_atualizar_pede_permissao_e_respeita_a_operacao(self):
        rota = "/api/admin/estoque/atualizar"
        self.assertEqual(self.ver(usuario("estoque")).post(rota, json={}).status_code, 403)
        client = self.ver(usuario("estoque", "estoque_atualizar"))
        self.assertEqual(client.post(rota, json={}).json()["filiais"], ["3"])
        self.assertEqual(client.post(rota, json={"filiais": ["1"]}).status_code, 403)


class ColaboradoresTest(unittest.TestCase):
    def test_cadastro_fica_na_operacao(self):
        cadastro = MagicMock()
        cadastro.listar.return_value = []
        client = cliente(create_admin_colaboradores_router, usuario("entrega", "colaboradores"), service=cadastro)
        self.assertEqual(client.get("/api/admin/colaboradores").status_code, 200)
        self.assertEqual(cadastro.listar.call_args.kwargs["filiais"], ["3"])
        self.assertEqual(client.get("/api/admin/colaboradores?filial=1").status_code, 403)
        self.assertEqual(client.get("/api/admin/colaboradores/exportar?filial=1").status_code, 403)
        self.assertEqual(client.put("/api/admin/colaboradores/99", json={"ativo": False}).status_code, 404)
        self.assertEqual(client.post("/api/admin/colaboradores", json={"filial": "1", "nome": "Fulano", "funcao": "AJUDANTE", "matricula_ponto": "1", "recebe_alimentacao": True}).status_code, 403)
        cadastro.atualizar.assert_not_called()
        cadastro.criar.assert_not_called()
        self.assertEqual(cliente(create_admin_colaboradores_router, usuario("entrega"), service=cadastro).get("/api/admin/colaboradores").status_code, 403)


class BonificacaoTest(unittest.TestCase):
    def test_bonificacao_e_fora_do_horario_sao_permissoes_separadas(self):
        for permissao, esperado in (("pedidos_bonificacao", (True, False)), ("pedidos_fora_horario", (False, True)), ("pedidos_gerencial", (False, False))):
            situacao = _bloqueio_payload({}, usuario("pedidos", permissao))
            self.assertEqual((situacao["pode_bonificar"], situacao["pode_ignorar_bloqueio"]), esperado, permissao)


class LigaTest(unittest.TestCase):
    def test_regras_e_remuneracao_tem_permissao_propria(self):
        for permissoes, bloqueado in ((("entrega",), True), (("entrega", "liga_regras"), False)):
            client = cliente(create_admin_liga_entrega_router, usuario(*permissoes), liga_entrega_rules_service=None)
            for metodo, rota, corpo in (("GET", "remuneracao?competencia=2026-12", None), ("PUT", "regras/PATOS", {"competencia": "2026-12"})):
                resposta = client.request(metodo, "/api/admin/liga-entrega/" + rota, json=corpo)
                if resposta.status_code != 422:
                    self.assertEqual(resposta.status_code == 403, bloqueado, (permissoes, rota, resposta.text))


class PromaxTest(unittest.TestCase):
    catalogo = {"units": ["2210003", "0640001"], "categories": {"giro": {"routines": ["030237"]}}}

    def job(self, unidades, tipo="giro", situacao="failed"):
        return {"id": "j", "job_type": tipo, "status": situacao, "payload": {"category": tipo, "routines": ["030237"], "units": unidades}}

    def ver(self, contexto, job=None):
        self.fila = MagicMock()
        self.fila.get_job.return_value = job
        self.fila.get_schedule.return_value = job
        self.fila.list_jobs.return_value = [self.job(["2210003"]), self.job(["0640001"]), self.job(["2210003"], "digitacao_030104"), self.job([])]
        self.fila.enqueue_job.return_value = {"id": "novo"}
        self.fila.enqueue_jobs.return_value = []
        return cliente(create_admin_promax_router, contexto, service=self.fila, catalog=self.catalogo)

    def test_roda_e_acompanha_so_relatorio_da_operacao(self):
        client = self.ver(usuario("promax"))
        self.assertEqual(client.get("/api/admin/promax/catalog").status_code, 200)
        self.assertEqual(len(client.get("/api/admin/promax/jobs").json()["jobs"]), 1)
        corpo = {"category": "giro", "routines": ["030237"], "units": ["2210003"], "start_date": "2026-12-01", "end_date": "2026-12-02", "send_dates": False, "publish": False}
        self.assertEqual(client.post("/api/admin/promax/jobs", json=corpo).status_code, 202)
        self.assertEqual(client.post("/api/admin/promax/jobs", json={**corpo, "units": ["0640001"]}).status_code, 403)
        for alheio in (self.job(["0640001"]), self.job(["2210003"], "digitacao_030104"), self.job(["2210003"], "emissao_nota_fiscal_diversas"), None):
            client = self.ver(usuario("promax"), alheio)
            for metodo, rota in (("GET", "jobs/j"), ("GET", "jobs/j/logs"), ("POST", "jobs/j/retry"), ("POST", "jobs/j/cancel"), ("POST", "jobs/j/stop"), ("GET", "schedules/j"), ("POST", "schedules/j/run-now")):
                self.assertEqual(client.request(metodo, "/api/admin/promax/" + rota).status_code, 404, (alheio, rota))
            self.fila.cancel_job.assert_not_called()
            self.fila.enqueue_job.assert_not_called()
            self.fila.enqueue_schedule_now.assert_not_called()

    def test_senhas_workers_fila_e_agendas_continuam_do_admin(self):
        client = self.ver(usuario("promax", filiais=("*",)))
        for metodo, rota in (("GET", "worker-credentials"), ("PUT", "worker-credentials"), ("GET", "worker-assignments"), ("PUT", "worker-assignments"), ("POST", "queue/pause"), ("POST", "queue/resume"), ("DELETE", "queue/pending"), ("POST", "publications/reprocess"), ("POST", "schedules"), ("POST", "schedule-chains"), ("PATCH", "schedules/x"), ("DELETE", "schedules/x")):
            self.assertEqual(client.request(metodo, "/api/admin/promax/" + rota, json={}).status_code, 403, rota)

    def test_acesso_por_token_nao_ganha_permissao_especifica(self):
        token = {"mode": "financeiro", "is_admin": False, "filiais": ("3",)}
        self.assertFalse(any(tem_permissao(token, nome) for nome in ("promax", "pedidos_gerencial", "liga_regras")))


class RegraTest(unittest.TestCase):
    def test_operacoes_liberadas(self):
        self.assertIsNone(filiais_liberadas(ADMIN))
        self.assertIsNone(filiais_liberadas(usuario(filiais=("*",))))
        self.assertEqual(filiais_liberadas(usuario(filiais=("03",), gvs=("5-2",))), {"3", "5"})
        self.assertEqual(filiais_liberadas(usuario(filiais=())), set())
        self.assertIsNone(_panel_context_allowed_broadcast_filiais(usuario("operations", filiais=("*",))))

    def test_permissao_especifica_traz_o_bloco(self):
        self.assertEqual(completar_permissoes(["pedidos_gerencial"]), ["pedidos_gerencial", "pedidos"])
        self.assertEqual(completar_permissoes(["alimentacao", "entrega_valores"]), ["alimentacao", "entrega_valores"])
        self.assertEqual(AdminPanelUserService._normalize_features(["colaboradores", "inexistente"]), ["colaboradores", "entrega"])
        self.assertIn("liga_regras", PANEL_FEATURES)


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "TEST_DATABASE_URL não definido")
class MigracaoTest(unittest.TestCase):
    def test_quem_tinha_entrega_recebe_a_liga_uma_vez_so(self):
        import psycopg

        url, schema = os.environ["TEST_DATABASE_URL"], "perm_" + uuid.uuid4().hex[:8]
        novo = lambda: AdminPanelUserService(database_url=url, schema=schema, connect_timeout_seconds=3)
        with psycopg.connect(url, autocommit=True) as conn:
            try:
                novo().ensure_schema()
                # Volta ao estado de antes da mudança.
                conn.execute(f"ALTER TABLE {schema}.panel_users DROP COLUMN permissoes_versao")
                for nome, features in (("a", ["entrega", "estoque"]), ("b", ["pedidos"])):
                    conn.execute(f"INSERT INTO {schema}.panel_users (username, password_hash, feature_permissions) VALUES (%s, 'x', %s)", (nome, features))
                service = novo()
                service.ensure_schema()
                antes = {item["username"]: item for item in service.list_users()}
                self.assertEqual((antes["a"]["features"], antes["b"]["features"]), (["entrega", "estoque", "liga_regras"], ["pedidos"]))
                service.update_user(user_id=antes["a"]["id"], display_name="", is_admin=False, features=["entrega"], filiais=["3"], is_active=True)
                service.create_user(username="novo", display_name="", is_admin=False, features=["entrega"], filiais=["3"])
                novo().ensure_schema()
                depois = {item["username"]: item["features"] for item in service.list_users()}
                self.assertEqual((depois["a"], depois["novo"]), (["entrega"], ["entrega"]))
            finally:
                conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
