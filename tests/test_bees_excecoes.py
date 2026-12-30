from __future__ import annotations

import unittest
from datetime import date, datetime, time
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bot_api.routes.admin_bees_excecoes import create_admin_bees_excecoes_router
from bot_api.services.bees_excecoes_service import ExcecaoRepetida, conferir_datas
from bot_api.services.bees_rotas import FUSO_LOCAL

AGORA = datetime(2026, 12, 30, 10, 0, tzinfo=FUSO_LOCAL)
BASE = "/api/admin/monitoramento/excecoes"
PATOS = {"is_admin": False, "username": "maria", "features": ("monitoramento", "monitoramento_excecoes"), "filiais": ("3", "1")}
NOVA = {"clientes": [{"filial": "3", "cliente": "011633"}, {"filial": "3", "cliente": "11633"}], "data_entrega": "2026-12-31", "prazo_data": "2026-12-30", "prazo_hora": "17:00"}


class FakeService:
    def __init__(self) -> None:
        self.pedidos: list[Any] = []
        self.repetida = False

    def robo(self) -> dict[str, Any]:
        return {"situacao": "ligado", "filiais": ["3", "4"], "erro": ""}

    def recentes(self, filiais: Any) -> list[Any]:
        self.filiais = filiais
        return []

    def pedir(self, clientes: list[dict[str, str]], **dados: Any) -> list[Any]:
        if self.repetida:
            raise ExcecaoRepetida("Já está na fila.")
        self.pedidos.append((clientes, dados))
        return []

    def filial_de(self, identificador: int) -> str:
        return {1: "3", 2: "4"}.get(identificador, "")

    def cancelar(self, identificador: int) -> bool:
        return True

    def proximas(self, robo: str, centros: list[str], *, ligou: bool) -> list[Any]:
        return [{"id": 1, "robo": robo, "centros": centros, "ligou": ligou}]


def _app(contexto: dict[str, Any] = PATOS, service: Any = None, documento: str = "91056551453") -> TestClient:
    def exigir(context: dict[str, Any], feature: str) -> None:
        if not context.get("is_admin") and feature not in context.get("features", ()):
            raise HTTPException(status_code=403)

    def buscar(filial: str, cliente: str, **_: Any) -> list[Any]:
        return [SimpleNamespace(filial=filial, cod_pdv=cliente, documento=documento, nome_fantasia="RC CHOPEIRA", razao_social="", cidade="")]

    app = FastAPI()
    app.include_router(create_admin_bees_excecoes_router(
        service=service or FakeService(), dclientes_query_service=SimpleNamespace(search_by_registration=buscar), require_admin_panel_auth=lambda **_: contexto,
        require_admin_panel_feature=exigir, record_security_event=lambda *a, **k: None, worker_token="segredo", agora=lambda: AGORA,
    ))
    return TestClient(app)


class DatasTest(unittest.TestCase):
    def _conferir(self, tipo: str = "inclusao", entrega: int = 31, dia: int | None = 30, hora: time | None = time(17)) -> Any:
        return conferir_datas(tipo, date(2026, 12, entrega), date(2026, 12, dia) if dia else None, hora, agora=AGORA)

    def test_prazo(self) -> None:
        self.assertEqual(self._conferir(), datetime(2026, 12, 30, 17))
        self.assertIsNone(self._conferir(dia=None, hora=None))
        self.assertIsNone(self._conferir("exclusao"))
        for ruim in ({"hora": None}, {"entrega": 29}, {"entrega": 30, "dia": 31}, {"hora": time(9)}):
            with self.assertRaises(ValueError, msg=str(ruim)):
                self._conferir(**ruim)


class RotasTest(unittest.TestCase):
    def test_envia_com_documento_e_sem_repetir_o_nb(self) -> None:
        servico = FakeService()
        self.assertEqual(_app(service=servico).post(BASE, json=NOVA).status_code, 202)
        clientes, dados = servico.pedidos[0]
        self.assertEqual(clientes, [{"filial": "3", "cliente": "11633", "documento": "91056551453", "nome": "RC CHOPEIRA"}])
        self.assertEqual((dados["prazo"], dados["por"]), (datetime(2026, 12, 30, 17), "maria"))

    def test_recusas(self) -> None:
        self.assertEqual(_app().post(BASE, json={**NOVA, "clientes": [*NOVA["clientes"], {"filial": "4", "cliente": "1"}]}).status_code, 403)  # fora do acesso da pessoa
        self.assertEqual(_app().post(BASE, json={**NOVA, "clientes": [{"filial": "1", "cliente": "1"}]}).status_code, 409)  # fora da conta do robô
        self.assertEqual(_app(documento="").post(BASE, json=NOVA).status_code, 422)
        self.assertEqual(_app().post(BASE, json={**NOVA, "data_entrega": "2026-12-29"}).status_code, 422)
        servico = FakeService()
        servico.repetida = True
        self.assertEqual(_app(service=servico).post(BASE, json=NOVA).status_code, 409)

    def test_precisa_da_permissao_propria(self) -> None:
        sem = {**PATOS, "features": ("monitoramento",)}
        self.assertEqual((_app(sem).get(BASE).status_code, _app(sem).post(BASE, json=NOVA).status_code), (403, 403))

    def test_lista_so_as_operacoes_da_pessoa(self) -> None:
        servico = FakeService()
        corpo = _app(service=servico).get(BASE).json()
        self.assertEqual((servico.filiais, corpo["operacoes"]), ({"1", "3"}, ["Patos"]))
        self.assertEqual([_app().post(f"{BASE}/{i}/cancelar").status_code for i in (1, 2, 9)], [200, 403, 404])

    def test_nb_repetido_volta_um_resultado_por_operacao(self) -> None:
        todas = {**PATOS, "filiais": ("*",)}
        achar = lambda contexto: [(c["filial"], c["cliente"]) for c in _app(contexto).get(f"{BASE}/clientes?busca=11633").json()["clientes"]]
        self.assertEqual(achar(todas), [("3", "11633"), ("4", "11633")])
        self.assertEqual(achar(PATOS), [("3", "11633")])

    def test_robo_precisa_do_token(self) -> None:
        url, corpo = "/api/internal/bees/excecoes/proximas", {"worker": "PC", "centros": ["747530"], "ligou": True}
        self.assertEqual(_app().post(url, json=corpo).status_code, 401)
        self.assertTrue(_app().post(url, json=corpo, headers={"x-promax-worker-token": "segredo"}).json()["excecoes"][0]["ligou"])


if __name__ == "__main__":
    unittest.main()
