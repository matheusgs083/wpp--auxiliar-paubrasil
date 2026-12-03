from __future__ import annotations

import unittest

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bot_api.routes.admin_colaboradores import create_admin_colaboradores_router


class _Cadastro:
    def __init__(self) -> None:
        self.linha = {
            "id": 1, "filial": "3", "nome": "GILMAR TESTE", "funcao": "AJUDANTE", "codigo_promax": "7484",
            "matricula_ponto": None, "cpf": "01234567890", "status_promax": "ATIVO", "recebe_alimentacao": True,
            "funcao_a_confirmar": False, "ativo": True, "atualizado_por": "x", "atualizado_em": None,
        }
        self.alteracoes: list[dict] = []

    def listar(self, *, filiais=None, busca="", somente_ativos=False):
        return [dict(self.linha)]

    def atualizar(self, colaborador_id, campos, *, actor):
        if int(colaborador_id) != 1:
            return None
        if campos.get("matricula_ponto") == "7484":
            raise ValueError("A matrícula do ponto 7484 já é de OUTRA PESSOA.")
        self.alteracoes.append(campos)
        self.linha.update(campos)
        return dict(self.linha)

    def criar(self, *, filial, nome, funcao, matricula_ponto, recebe_alimentacao, actor):
        if matricula_ponto == "7484":
            raise ValueError("A matrícula do ponto 7484 já é de OUTRA PESSOA.")
        return {**self.linha, "id": 2, "filial": filial, "nome": nome, "funcao": funcao, "matricula_ponto": matricula_ponto, "cpf": None}


def _app(is_admin: bool = True) -> tuple[TestClient, _Cadastro]:
    cadastro = _Cadastro()

    def auth(**_kwargs):
        if is_admin is None:
            raise HTTPException(status_code=401, detail="login")
        return {"is_admin": is_admin, "username": "admin"}

    app = FastAPI()
    pendencias = lambda: [{"filial": "3", "operacao": "Patos", "matricula": "7499", "nome": "FULANO", "dias_com_batida": 18, "competencia": "2026-11"}]  # noqa: E731
    app.include_router(create_admin_colaboradores_router(service=cadastro, require_admin_panel_auth=auth, pendencias_do_ponto=pendencias))
    return TestClient(app), cadastro


class AdminColaboradoresRoutesTests(unittest.TestCase):
    def test_lista_com_cpf_formatado_e_filial(self) -> None:
        client, _ = _app()
        resposta = client.get("/api/admin/colaboradores?filial=3")
        self.assertEqual(resposta.status_code, 200)
        ficha = resposta.json()["colaboradores"][0]
        self.assertEqual(ficha["cpf"], "012.345.678-90")
        self.assertEqual(ficha["filial_nome"], "Patos")

    def test_quem_nao_e_admin_nao_ve(self) -> None:
        client, _ = _app(is_admin=False)
        self.assertEqual(client.get("/api/admin/colaboradores").status_code, 403)

    def test_edita_funcao_e_matricula(self) -> None:
        client, cadastro = _app()
        resposta = client.put("/api/admin/colaboradores/1", json={"funcao": "MOTORISTA", "matricula_ponto": "7483"})
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(cadastro.alteracoes, [{"funcao": "MOTORISTA", "matricula_ponto": "7483"}])

    def test_matricula_de_outra_pessoa_volta_422(self) -> None:
        client, _ = _app()
        self.assertEqual(client.put("/api/admin/colaboradores/1", json={"matricula_ponto": "7484"}).status_code, 422)

    def test_pendencias_do_ponto_e_cadastro_novo(self) -> None:
        client, _ = _app()
        self.assertEqual(client.get("/api/admin/colaboradores/pendencias").json()["pendencias"][0]["matricula"], "7499")
        novo = {"filial": "3", "nome": "FULANO", "funcao": "AJUDANTE", "matricula_ponto": "7499"}
        resposta = client.post("/api/admin/colaboradores", json=novo)
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.json()["colaborador"]["matricula_ponto"], "7499")
        self.assertEqual(client.post("/api/admin/colaboradores", json={**novo, "matricula_ponto": "7484"}).status_code, 422)
        self.assertEqual(client.post("/api/admin/colaboradores", json={**novo, "filial": "99"}).status_code, 422)
        client, _ = _app(is_admin=False)
        self.assertEqual(client.post("/api/admin/colaboradores", json=novo).status_code, 403)

    def test_exporta_csv(self) -> None:
        client, _ = _app()
        resposta = client.get("/api/admin/colaboradores/exportar?filial=4")
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("colaboradores_sume.csv", resposta.headers["content-disposition"])
        self.assertIn("GILMAR TESTE", resposta.content.decode("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
