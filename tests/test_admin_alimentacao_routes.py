from __future__ import annotations

import unittest

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bot_api.routes.admin_alimentacao import create_admin_alimentacao_router
from bot_api.services.alimentacao_store import MesFechado


class _Servico:
    def __init__(self) -> None:
        self.ajustes: list[tuple] = []
        self.parametros_salvos: dict = {}
        self.fechado = False

    class espelhos:  # noqa: N801 - imita o atributo do serviço real
        @staticmethod
        def arquivos():
            return {("2026-11", "3"): object(), ("2026-11", "4"): object()}

    def competencias(self):
        return ["2026-11"]

    def calcular(self, competencia, filial):
        return {
            "competencia": competencia, "filial": filial, "operacao": {"3": "Patos", "4": "Sume"}[filial], "fechado": self.fechado,
            "linhas": [{"colaborador_id": 1, "nome": "ANA", "matricula": "7001", "cpf": "01234567890", "a_receber": 600.0}],
            "pendencias": [], "totais": {"a_receber": 600.0},
        }

    def salvar_ajuste(self, competencia, filial, colaborador_id, marcados, *, actor):
        if self.fechado:
            raise MesFechado("Esse mês já está fechado para a operação.")
        self.ajustes.append((competencia, filial, colaborador_id, marcados))

    def parametros(self, filial):
        from bot_api.services.alimentacao_calculo import Parametros

        return Parametros()

    def salvar_parametros(self, filial, dados, *, actor):
        self.parametros_salvos[filial] = dados

    def fechar(self, competencia, filial, *, actor):
        if self.fechado:
            raise MesFechado("Esse mês já está fechado para a operação.")
        self.fechado = True
        return self.calcular(competencia, filial)


def _app(contexto: dict | None) -> tuple[TestClient, _Servico]:
    servico = _Servico()

    def auth(**_kwargs):
        if contexto is None:
            raise HTTPException(status_code=401, detail="login")
        return contexto

    def feature(context, nome):
        if not (context.get("is_admin") or nome in context.get("features", ())):
            raise HTTPException(status_code=403, detail="sem acesso")

    app = FastAPI()
    app.include_router(create_admin_alimentacao_router(service=servico, require_admin_panel_auth=auth, require_admin_panel_feature=feature))
    return TestClient(app), servico


ADMIN = {"is_admin": True, "username": "admin"}
SUME = {"is_admin": False, "username": "gerente", "features": ("alimentacao",), "filiais": ("4",)}


class AdminAlimentacaoRoutesTests(unittest.TestCase):
    def test_admin_ve_cpf_e_mes_mais_recente(self) -> None:
        client, _ = _app(ADMIN)
        dados = client.get("/api/admin/alimentacao?filial=3").json()
        self.assertEqual(dados["resultado"]["competencia"], "2026-11")
        self.assertEqual(dados["resultado"]["linhas"][0]["cpf"], "01234567890")

    def test_abre_na_primeira_operacao_com_espelho(self) -> None:
        client, _ = _app(ADMIN)
        dados = client.get("/api/admin/alimentacao").json()
        self.assertEqual(dados["filial"], "3")
        self.assertEqual(dados["parametros"]["corte_janta"], "18:45")
        self.assertFalse(next(f for f in dados["filiais"] if f["codigo"] == "1")["tem_espelho"])

    def test_permissao_ve_so_a_operacao_dela_sem_cpf(self) -> None:
        client, _ = _app(SUME)
        dados = client.get("/api/admin/alimentacao").json()
        self.assertEqual([f["codigo"] for f in dados["filiais"]], ["4"])
        self.assertEqual(dados["resultado"]["filial"], "4")
        self.assertEqual(dados["resultado"]["linhas"][0]["cpf"], "")
        self.assertEqual(client.get("/api/admin/alimentacao?filial=3").status_code, 403)

    def test_sem_permissao_nao_entra(self) -> None:
        client, _ = _app({"is_admin": False, "features": ("entrega",)})
        self.assertEqual(client.get("/api/admin/alimentacao").status_code, 403)

    def test_ajuste_e_mes_fechado(self) -> None:
        client, servico = _app(SUME)
        corpo = {"competencia": "2026-11", "filial": "4", "colaborador_id": 1, "ferias": True}
        self.assertEqual(client.put("/api/admin/alimentacao/ajustes", json=corpo).status_code, 200)
        self.assertTrue(servico.ajustes[0][3]["ferias"])
        self.assertEqual(client.post("/api/admin/alimentacao/fechar", json={"competencia": "2026-11", "filial": "4"}).status_code, 200)
        self.assertEqual(client.put("/api/admin/alimentacao/ajustes", json=corpo).status_code, 409)
        self.assertEqual(client.post("/api/admin/alimentacao/fechar", json={"competencia": "2026-11", "filial": "4"}).status_code, 409)

    def test_configuracao_e_planilha_so_admin(self) -> None:
        corpo = {"filial": "4", "valor_almoco": 22, "valor_janta": 22, "corte_janta": "18:45", "jornada_janta": "12:00", "puxadores": "", "dias_uteis_mes_seguinte": 21, "adiantamento": 640}
        client, _ = _app(SUME)
        self.assertEqual(client.put("/api/admin/alimentacao/parametros", json=corpo).status_code, 403)
        self.assertEqual(client.get("/api/admin/alimentacao/exportar?competencia=2026-11").status_code, 403)
        client, servico = _app(ADMIN)
        self.assertEqual(client.put("/api/admin/alimentacao/parametros", json=corpo).status_code, 200)
        self.assertEqual(servico.parametros_salvos["4"]["corte_janta"], "18:45")
        self.assertEqual(client.put("/api/admin/alimentacao/parametros", json={**corpo, "corte_janta": "25:00"}).status_code, 422)
        resposta = client.get("/api/admin/alimentacao/exportar?competencia=2026-11")
        self.assertEqual(resposta.status_code, 200)
        self.assertTrue(resposta.content.startswith(b"PK"))

    def test_pdf_da_operacao_e_liberado_para_entrega_sem_cpf(self) -> None:
        client, _ = _app(SUME)
        resposta = client.get("/api/admin/alimentacao/pdf?competencia=2026-11&filial=4")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.headers["content-type"], "application/pdf")
        self.assertTrue(resposta.content.startswith(b"%PDF"))
        self.assertNotIn(b"01234567890", resposta.content)
        self.assertEqual(client.get("/api/admin/alimentacao/pdf?competencia=2026-11&filial=3").status_code, 403)


if __name__ == "__main__":
    unittest.main()
