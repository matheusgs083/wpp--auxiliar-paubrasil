from __future__ import annotations

import unittest

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bot_api.routes.admin_panel_vendedores_lote import create_admin_panel_vendedores_lote_router
from bot_api.services.vendedores_lote_service import TELAS_DO_VENDEDOR, VendedoresLoteService, montar_setores

LINHAS_DSETORES = [
    {"filial": "3", "setor": "402", "gv": "4", "payload": {}},
    {"filial": "03", "setor": "0400", "gv": "4", "payload": {"Filial": "3", "Setor": "400", "Nome Vendedor": "JOAO  SILVA"}},
    {"filial": "3", "setor": "401", "gv": "4", "payload": {"Filial": "3", "Setor": "401"}},
    {"filial": "4", "setor": "500", "gv": "2", "payload": {}},
    {"filial": "4", "setor": "0", "gv": "2", "payload": {}},  # setor zero não é vendedor
    {"filial": "3", "setor": "400", "gv": "4", "payload": {}},  # repetido
]


class _Usuarios:
    def __init__(self) -> None:
        self.lista = [{"id": 41, "username": "maria.vend", "seller_scopes": ["3-401"], "is_admin": False}]
        self.criados: list[dict] = []
        self.redefinidos: list[dict] = []

    def list_users(self):
        return list(self.lista)

    def create_user(self, **dados):
        if dados["username"] == "v4-500" and dados.get("falhar"):
            raise ValueError("erro")
        self.criados.append(dados)
        self.lista.append({"id": len(self.lista) + 40, "username": dados["username"], "seller_scopes": dados["seller_scopes"], "is_admin": False})
        return {"user": {"username": dados["username"]}, "temporary_password": "senha123"}

    def reset_password_to(self, **dados):
        self.redefinidos.append(dados)
        usuario = next(item for item in self.lista if item["id"] == dados["user_id"])
        return {"user": {"username": usuario["username"]}, "temporary_password": dados["temporary_password"]}


class _Servico(VendedoresLoteService):
    def setores(self):
        return montar_setores(LINHAS_DSETORES)


class VendedoresLoteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.usuarios = _Usuarios()
        self.servico = _Servico("x", "reports", self.usuarios)

    def test_setores_do_dsetores(self) -> None:
        setores = montar_setores(LINHAS_DSETORES)
        self.assertEqual([s.carteira for s in setores], ["3-400", "3-401", "3-402", "4-500"])
        self.assertEqual(setores[0].login, "v3-400")
        self.assertEqual(setores[0].nome_usuario, "JOAO SILVA")
        self.assertEqual(setores[1].nome_usuario, "Setor 3-401")

    def test_previa_marca_quem_ja_tem_usuario(self) -> None:
        previa = {s["carteira"]: s for s in self.servico.previa()}
        self.assertEqual(previa["3-401"]["ja_tem_usuario"], "maria.vend")
        self.assertEqual(previa["3-400"]["ja_tem_usuario"], "")
        self.assertEqual(previa["4-500"]["operacao"], "Sume")

    def test_cria_so_quem_nao_tem_e_com_as_telas_do_vendedor(self) -> None:
        resultado = self.servico.criar(["3-400", "3-401", "9-999"])
        self.assertEqual([c["login"] for c in resultado["criados"]], ["v3-400"])
        self.assertEqual(resultado["criados"][0]["senha_temporaria"], "senha123")
        criado = self.usuarios.criados[0]
        self.assertEqual((criado["filiais"], criado["seller_scopes"], criado["is_admin"]), (["3"], ["3-400"], False))
        self.assertEqual(tuple(criado["features"]), TELAS_DO_VENDEDOR)
        motivos = {i["carteira"]: i["motivo"] for i in resultado["ignorados"]}
        self.assertIn("maria.vend", motivos["3-401"])
        self.assertIn("dSetores", motivos["9-999"])
        self.assertIsNone(criado["temporary_password"])  # sem senha padrão: sorteada
        # rodar de novo não duplica
        self.assertEqual(self.servico.criar(["3-400"])["criados"], [])


def _client(contexto: dict) -> tuple[TestClient, _Usuarios]:
    usuarios = _Usuarios()

    def auth(**_kwargs):
        return contexto

    app = FastAPI()
    app.include_router(create_admin_panel_vendedores_lote_router(service=_Servico("x", "reports", usuarios), require_admin_panel_auth=auth))
    return TestClient(app), usuarios


class SenhaRevendaTests(unittest.TestCase):
    def test_nome_da_revenda_mais_setor(self) -> None:
        usuarios = _Usuarios()
        _Servico("x", "reports", usuarios).criar(["3-400", "4-500"], senha_revenda=True)
        self.assertEqual([c["temporary_password"] for c in usuarios.criados], ["patos400", "sume500"])
        self.assertEqual([c["exigir_troca"] for c in usuarios.criados], [False, False])

    def test_senha_sorteada_continua_temporaria(self) -> None:
        usuarios = _Usuarios()
        _Servico("x", "reports", usuarios).criar(["3-400"])
        self.assertTrue(usuarios.criados[0]["exigir_troca"])

    def test_previa_mostra_a_senha_inicial(self) -> None:
        previa = {s["carteira"]: s for s in _Servico("x", "reports", _Usuarios()).previa()}
        self.assertEqual(previa["4-500"]["senha_revenda"], "sume500")

    def test_redefine_usuario_existente_para_senha_da_revenda(self) -> None:
        usuarios = _Usuarios()
        resultado = _Servico("x", "reports", usuarios).criar(["3-401"], resetar_existentes=True)
        self.assertEqual(resultado["criados"], [])
        self.assertEqual(resultado["resetados"][0]["senha_temporaria"], "patos401")
        self.assertEqual(usuarios.redefinidos, [{"user_id": 41, "temporary_password": "patos401", "exigir_troca": False}])


class VendedoresLoteRotasTests(unittest.TestCase):
    def test_so_admin(self) -> None:
        client, _ = _client({"is_admin": False})
        self.assertEqual(client.get("/api/admin/panel/users/vendedores-lote").status_code, 403)
        self.assertEqual(client.post("/api/admin/panel/users/vendedores-lote", json={"carteiras": ["3-400"]}).status_code, 403)

    def test_previa_e_criacao(self) -> None:
        client, usuarios = _client({"is_admin": True, "username": "admin"})
        self.assertEqual(len(client.get("/api/admin/panel/users/vendedores-lote").json()["setores"]), 4)
        resposta = client.post("/api/admin/panel/users/vendedores-lote", json={"carteiras": ["3-400", "4-500"]})
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual([c["login"] for c in resposta.json()["criados"]], ["v3-400", "v4-500"])
        self.assertEqual(client.post("/api/admin/panel/users/vendedores-lote", json={"carteiras": []}).status_code, 422)
        resposta = client.post("/api/admin/panel/users/vendedores-lote", json={"carteiras": ["3-402"], "senha_revenda": True})
        self.assertEqual(resposta.status_code, 200)


if __name__ == "__main__":
    unittest.main()
