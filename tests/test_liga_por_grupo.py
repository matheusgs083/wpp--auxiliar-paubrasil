"""A Liga separada por grupo, e cada pessoa só com as operações dela."""
from __future__ import annotations

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from bot_api.routes.admin_liga_entrega import create_admin_liga_entrega_router
from bot_api.services import liga_entrega_dashboard_service as liga
from bot_api.services.liga_entrega_expurgo_service import LigaEntregaExpurgoService
from bot_api.services.liga_entrega_pdf_service import build_liga_entrega_dashboard_pdf
from bot_api.services.liga_entrega_rules_service import LigaEntregaRulesService
from bot_api.services.liga_entrega_status_service import LigaEntregaStatusService
from bot_api.tests.test_permissoes_painel import ADMIN, cliente, usuario

ROTA = "/api/admin/liga-entrega/"
# código, operação, entregas, devoluções
EQUIPE = [("10", "PATOS", 100, 0), ("11", "PATOS", 90, 1), ("20", "SUME", 95, 0), ("5000010", "GUARABIRA", 80, 0), ("5000011", "GUARABIRA", 70, 1), ("1000010", "SOUSA", 60, 0)]


def dashboard() -> dict[str, Any]:
    rotas = [
        {"data": f"2026-12-0{dia}", "filial": op, "mapa": f"{cod}{dia}", "mot": cod, "aju": [], "entregas": entregas // 5, "hr_sai": "07:00", "km_real": 10, "km_prev": 10, "tem_030805": True}
        for cod, op, entregas, _ in EQUIPE for dia in range(1, 6)
    ]
    devols = [{"filial": op, "cod": cod, "cliente_cod": "9", "data": "2026-12-01", "aju": [], "nota": cod} for cod, op, _, dev in EQUIPE if dev]
    return {
        "ok": True, "competencia": "2026-12", "summary": {"ready": True, "rotas": len(rotas)}, "rotas": rotas,
        "devolucoes": devols, "devolucoes_auxiliares": devols, "operacao": {"filiais": {"PATOS": {}, "SOUSA": {}}}, "cobertura": liga.build_cobertura(rotas),
        "equipe": [{"cod": cod, "nome": f"Pessoa {cod}", "filial": op, "funcao": "MOTORISTA", "status": "ativo"} for cod, op, *_ in EQUIPE],
        "expurgos": {"counts": {}, "items": [{"id": "a", "tipo": "km", "filial": "SOUSA"}, {"id": "b", "tipo": "km", "filial": "PATOS"}]},
        "_liga_facts": {"ent_m": {cod: entregas for cod, _, entregas, _ in EQUIPE}},
    }


class LigaPorGrupoTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.regras = LigaEntregaRulesService(self.pasta / "regras.json")
        self.expurgos = LigaEntregaExpurgoService(self.pasta / "expurgos.json")
        self.original = dashboard()
        remendo = patch("bot_api.routes.admin_liga_entrega.LigaEntregaDashboardService.build_dashboard", side_effect=lambda **_: self.original)
        remendo.start()
        self.addCleanup(remendo.stop)
        equipe = patch("bot_api.routes.admin_liga_entrega.equipe_da_liga", return_value=({cod: (cod, op) for cod, op, *_ in EQUIPE}, {}))
        equipe.start()
        self.addCleanup(equipe.stop)

    def ver(self, contexto):
        return cliente(
            create_admin_liga_entrega_router, contexto, liga_entrega_rules_service=self.regras, liga_entrega_expurgo_service=self.expurgos,
            liga_entrega_status_service=LigaEntregaStatusService(self.pasta / "status.json"), liga_entrega_report_store=MagicMock(), liga_entrega_route_team_service=MagicMock(),
        )

    def posicoes(self, contexto):
        payload = self.ver(contexto).get(ROTA + "dashboard").json()
        return payload, {row["cod"]: (row["grupo"], row["pos"]) for row in payload["rankings"]["motoristas"]}

    def test_cada_grupo_tem_o_proprio_primeiro_lugar(self):
        payload, posicoes = self.posicoes(ADMIN)
        self.assertEqual(posicoes, {
            "1000010": ("SOUSA_ITAPORANGA", 1), "10": ("PATOS_SUME", 1), "20": ("PATOS_SUME", 2), "11": ("PATOS_SUME", 3),
            "5000010": ("BREJO", 1), "5000011": ("BREJO", 2),
        })
        resumos = payload["resumos"]
        self.assertEqual((resumos["total"]["entregas"], resumos["grupos"]["PATOS_SUME"]["entregas"], resumos["operacoes"]["SUME"]["entregas"]), (495, 285, 95))
        self.assertEqual(sum(item["rotas"] for item in resumos["grupos"].values()), resumos["total"]["rotas"])

    def test_pessoa_ve_so_as_operacoes_dela_com_a_posicao_do_grupo(self):
        payload, posicoes = self.posicoes(usuario("entrega", filiais=("4",)))
        self.assertEqual(posicoes, {"20": ("PATOS_SUME", 2)})
        for campo in ("rotas", "devolucoes_auxiliares", "equipe"):
            self.assertLessEqual({item["filial"] for item in payload[campo]}, {"SUME"}, campo)
        self.assertEqual(list(payload["regras_operacao"]), ["SUME"])
        self.assertEqual((payload["summary"]["rotas"], payload["operacao"]["entregas"], payload["expurgos"]["items"]), (5, 95, []))
        self.assertNotIn("_liga_facts", payload)
        self.assertEqual(sum(dia["rotas"] for dia in payload["cobertura"]), 5)
        # O recorte de uma pessoa não pode sobrar no cache que atende as outras.
        self.assertEqual(len(self.original["rotas"]), 30)
        self.assertEqual(len(self.posicoes(ADMIN)[1]), 6)
        vazio, nada = self.posicoes(usuario("entrega", filiais=()))
        self.assertEqual(nada, {})
        self.assertIn("sem operação marcada", vazio["warnings"][0])

    def test_regras_so_da_propria_operacao(self):
        client = self.ver(usuario("entrega", "liga_regras", filiais=("3", "4")))
        novas = deepcopy(self.regras.all_rules(competencia="2026-12")["PATOS"])
        novas["metas"]["devol"] = 2.5
        def salvar(op):
            return client.put(ROTA + f"regras/{op}", json={"competencia": "2026-12", "operation": op, "rules": novas})
        self.assertEqual(set(client.get(ROTA + "regras?competencia=2026-12").json()["operations"]), {"PATOS", "SUME"})
        self.assertEqual(salvar("PATOS").status_code, 200)
        self.assertEqual(salvar("GUARABIRA").status_code, 403)
        regras = self.regras.all_rules(competencia="2026-12")
        self.assertEqual((regras["PATOS"]["metas"]["devol"], regras["SUME"]["metas"]["devol"], regras["GUARABIRA"]["metas"]["devol"]), (2.5, 1.4, 1.4))

    def test_remuneracao_tem_valores_por_operacao(self):
        gerais = self.regras.remuneracao_for(competencia="2026-12")
        gerais["motorista"]["nivel_1"] = 40
        self.regras.set_remuneracao(competencia="2026-12", payload=gerais, pessoas={"5000010": {"nivel": 3}})
        client = self.ver(usuario("entrega", "liga_regras", filiais=("3", "4")))
        gerais["motorista"]["nivel_1"] = 90
        def salvar(operacao, pessoas):
            return client.put(ROTA + "remuneracao", json={"competencia": "2026-12", "operacao": operacao, "remuneracao": gerais, "pessoas": pessoas}).status_code
        self.assertEqual(salvar("PATOS", {"10": {"nivel": 1}}), 200)
        self.assertEqual(salvar("GUARABIRA", {}), 403)
        self.assertEqual(salvar("", {}), 403)
        self.assertEqual(salvar("PATOS", {"5000010": {"nivel": 1}}), 403)
        payload = client.get(ROTA + "remuneracao?competencia=2026-12").json()
        self.assertEqual({op: valor["motorista"]["nivel_1"] for op, valor in payload["configuracoes"].items()}, {"PATOS": 90, "SUME": 40})
        self.assertEqual({item["codigo"]: item["premio_meta"] for item in payload["itens"]}, {"10": 90, "11": 90, "20": 40})
        self.assertNotIn("5000010", payload["pessoas"])
        # O nível de quem é de outra operação continua gravado.
        self.assertEqual(self.regras.remuneracao_pessoas_for(competencia="2026-12")["5000010"]["nivel"], 3)

    def test_equipe_e_expurgo_de_outra_operacao_sao_recusados(self):
        client = self.ver(usuario("entrega", filiais=("3",)))
        fora = self.expurgos.upsert_expurgo({"tipo": "km", "escopo": "individual", "competencia": "2026-12", "filial": "SOUSA", "data": "2026-12-01", "mapa": "1"})
        base = {"tipo": "km", "competencia": "2026-12", "data": "2026-12-01", "mapa": "7"}
        with patch("bot_api.routes.admin_liga_entrega.refresh_snapshot_from_sql"):
            self.assertEqual(client.post(ROTA + "expurgos", json={**base, "filial": "SOUSA"}).status_code, 403)
            self.assertEqual(client.post(ROTA + "expurgos", json=base).status_code, 403)
            self.assertEqual(client.post(ROTA + "expurgos", json={**base, "filial": "PATOS"}).status_code, 200)
            self.assertEqual([item["filial"] for item in client.get(ROTA + "expurgos").json()["items"]], ["PATOS"])
            self.assertEqual(client.delete(ROTA + f"expurgos/{fora['id']}").status_code, 403)
            for cod, esperado in (("10", 200), ("20", 403), ("5000010", 403), ("999", 403)):
                self.assertEqual(client.put(ROTA + f"equipe/{cod}", json={"competencia": "2026-12", "status": "ferias"}).status_code, esperado, cod)
        self.assertEqual(client.get(ROTA + "rotas/detalhe", params={"competencia": "2026-12", "data": "2026-12-01", "filial": "SOUSA", "mapa": "1"}).status_code, 403)
        self.assertEqual(client.put(ROTA + "rotas/equipe", json={"competencia": "2026-12", "data": "2026-12-01", "filial": "SOUSA", "mapa": "1", "motorista": "1"}).status_code, 403)

    def test_premios_por_grupo_e_por_mes(self):
        def salvar(contexto, grupo, competencia="2026-12", **tabela):
            corpo = {"competencia": competencia, "motoristas": [1000, "BRINDE"], "ajudantes": [80], **tabela}
            return self.ver(contexto).put(ROTA + f"premios/{grupo}", json=corpo).status_code
        distribuicao = usuario("entrega", "liga_regras", filiais=("3", "4"))
        self.assertEqual(salvar(distribuicao, "PATOS_SUME"), 200)
        self.assertEqual(salvar(distribuicao, "BREJO"), 403)
        self.assertEqual(salvar(usuario("entrega", "liga_regras"), "PATOS_SUME"), 403)
        self.assertEqual(salvar(usuario("entrega", filiais=("3", "4")), "PATOS_SUME"), 403)
        self.assertEqual(salvar(ADMIN, "NADA"), 404)
        self.assertEqual(salvar(ADMIN, "BREJO", motoristas=[-1]), 400)
        self.assertEqual(salvar(ADMIN, "BREJO", motoristas=["OUTRO"]), 422)
        premios = self.ver(ADMIN).get(ROTA + "dashboard").json()["premios"]
        self.assertEqual(premios["PATOS_SUME"], {"motoristas": [1000, "BRINDE"], "ajudantes": [80], "origem": "2026-12"})
        self.assertEqual((premios["BREJO"]["motoristas"][0], premios["BREJO"]["origem"]), (700, ""))
        self.assertEqual(list(self.ver(distribuicao).get(ROTA + "dashboard").json()["premios"]), ["PATOS_SUME"])
        # Vale dali para a frente e não mexe no mês que já passou.
        primeiro = lambda mes: self.regras.premios_for("PATOS_SUME", competencia=mes)["motoristas"][0]
        self.assertEqual((primeiro("2026-11"), primeiro("2027-01")), (700, 1000))

    def test_pdf_segue_o_filtro_da_tela(self):
        client = self.ver(ADMIN)
        with patch("bot_api.routes.admin_liga_entrega.build_liga_entrega_dashboard_pdf", side_effect=build_liga_entrega_dashboard_pdf) as pdf:
            self.assertEqual(client.get(ROTA + "dashboard/pdf?view=motoristas&grupo=BREJO").status_code, 200)
        self.assertEqual([row["cod"] for row in pdf.call_args.args[0]["rankings"]["motoristas"]], ["5000010", "5000011"])


if __name__ == "__main__":
    unittest.main()
