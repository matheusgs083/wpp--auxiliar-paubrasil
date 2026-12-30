from __future__ import annotations

import unittest
from datetime import date, datetime, time
from io import BytesIO
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from bot_api.routes.admin_bees_excecoes import create_admin_bees_excecoes_router
from bot_api.services.bees_excecoes_service import ExcecaoRepetida, conferir_datas
from bot_api.services.bees_rotas import FUSO_LOCAL

AGORA = datetime(2026, 12, 30, 10, 0, tzinfo=FUSO_LOCAL)
BASE = "/api/admin/monitoramento/excecoes"
PATOS = {"is_admin": False, "username": "maria", "features": ("monitoramento", "monitoramento_excecoes"), "filiais": ("3", "1")}
NOVA = {"clientes": [{"filial": "3", "cliente": "011633"}, {"filial": "3", "cliente": "11633"}], "data_entrega": "2026-12-31", "prazo_data": "2026-12-30", "prazo_hora": "17:00"}


def _item(identificador: int, status: str, por: str, **muda: Any) -> dict[str, Any]:
    return {
        "id": identificador, "filial": "3", "operacao": "Patos", "cliente": "11633", "nome": "RC", "tipo": "inclusao", "dias_fixos": [], "data_entrega": "2026-12-31", "prazo": "2026-12-30T17:00", "por": por, "status": status,
        "mensagem": "", "protocolo": "", "criado_em": "2026-12-30T09:00:00", "fim_em": "", "tentativas": 0, "robo": "PC", **muda,
    }


class FakeService:
    def __init__(self) -> None:
        self.pedidos: list[Any] = []
        self.repetida = False
        self.conta = ["3", "4"]
        self.documento = "91056551453"

    def robo(self) -> dict[str, Any]:
        return {"situacao": "ligado", "filiais": self.conta, "erro": "", "nota": ""}

    def recentes(self, filiais: Any) -> list[Any]:
        self.filiais = filiais
        return []

    def pedir(self, clientes: list[dict[str, str]], **dados: Any) -> list[Any]:
        if self.repetida:
            raise ExcecaoRepetida("Já está na fila.")
        self.pedidos.append((clientes, dados))
        return []

    def clientes(self, pares: Any) -> dict[Any, Any]:
        return {par: {"filial": par[0], "cliente": par[1], "nome": "RC CHOPEIRA", "cidade": "", "documento": self.documento} for par in pares if par[1] != "404"}

    def buscar_clientes(self, filiais: Any, texto: str, *, limite: int) -> list[Any]:
        return [self.clientes([(f, texto)])[(f, texto)] for f in sorted(filiais) if f in ("1", "3", "4")]

    def filial_de(self, identificador: int) -> str:
        return {1: "3", 2: "4"}.get(identificador, "")

    def cancelar(self, identificador: int, por: str) -> bool:
        self.cancelada_por = por
        return True

    def historico(self, identificador: int) -> list[Any]:
        return [{"acao": "enviada", "por": "maria", "detalhe": "", "em": "2026-12-30T09:00:00"}]

    def do_periodo(self, filiais: Any, **filtros: Any) -> list[Any]:
        self.pedido = (filiais, filtros)
        return [
            _item(1, "salva", "maria", fim_em="2026-12-30T09:02:00", protocolo="abc"), _item(2, "salva", "maria", fim_em="2026-12-30T11:00:00", tentativas=1),
            _item(3, "recusada", "ana", mensagem="Já existe no BEES One para esta data, com prazo 30/12 às 12:00. Para mudar, edite.", fim_em="2026-12-30T09:01:00"),
            _item(4, "falhou", "ana", mensagem="=1+1", cliente="9", tipo="fixo", data_entrega="", prazo="", dias_fixos=["quarta"], fim_em="2026-12-30T09:01:00"),
        ]

    def proximas(self, robo: str, centros: list[str], *, ligou: bool, nota: str, fixo: bool) -> list[Any]:
        return [{"id": 1, "robo": robo, "centros": centros, "ligou": ligou}]


def _app(contexto: dict[str, Any] = PATOS, service: Any = None) -> TestClient:
    def exigir(context: dict[str, Any], feature: str) -> None:
        if not context.get("is_admin") and feature not in context.get("features", ()):
            raise HTTPException(status_code=403)

    app = FastAPI()
    app.include_router(create_admin_bees_excecoes_router(
        service=service or FakeService(), require_admin_panel_auth=lambda **_: contexto,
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
        self.assertEqual(clientes, [{"filial": "3", "cliente": "11633", "nome": "RC CHOPEIRA", "cidade": "", "documento": "91056551453"}])
        self.assertEqual((dados["prazo"], dados["por"]), (datetime(2026, 12, 30, 17), "maria"))

    def test_recusas(self) -> None:
        self.assertEqual(_app().post(BASE, json={**NOVA, "clientes": [*NOVA["clientes"], {"filial": "4", "cliente": "1"}]}).status_code, 403)  # fora do acesso da pessoa
        self.assertEqual(_app().post(BASE, json={**NOVA, "clientes": [{"filial": "1", "cliente": "1"}]}).status_code, 409)  # fora da conta do robô
        self.assertEqual(_app().post(BASE, json={**NOVA, "clientes": [{"filial": "3", "cliente": "404"}]}).status_code, 422)
        servico = FakeService()
        servico.documento = ""
        self.assertEqual(_app(service=servico).post(BASE, json=NOVA).status_code, 422)
        self.assertEqual(_app().post(BASE, json={**NOVA, "data_entrega": "2026-12-29"}).status_code, 422)
        servico = FakeService()
        servico.repetida = True
        self.assertEqual(_app(service=servico).post(BASE, json=NOVA).status_code, 409)

    def test_fixo_vai_sem_data_e_exige_um_dia(self) -> None:
        servico = FakeService()
        fixo = {"clientes": NOVA["clientes"], "tipo": "fixo", "dias_fixos": ["WEDNESDAY"], "data_entrega": "2020-01-01"}
        self.assertEqual(_app(service=servico).post(BASE, json=fixo).status_code, 202)
        dados = servico.pedidos[0][1]
        self.assertEqual((dados["tipo"], dados["dias_fixos"], dados["data_entrega"], dados["prazo"]), ("fixo", ["WEDNESDAY"], None, None))
        for ruim in ({**fixo, "dias_fixos": []}, {**fixo, "dias_fixos": ["quarta"]}, {**NOVA, "data_entrega": None}):
            self.assertEqual(_app().post(BASE, json=ruim).status_code, 422)

    def test_precisa_da_permissao_propria(self) -> None:
        sem = {**PATOS, "features": ("monitoramento",)}
        self.assertEqual((_app(sem).get(BASE).status_code, _app(sem).post(BASE, json=NOVA).status_code), (403, 403))

    def test_lista_so_as_operacoes_da_pessoa(self) -> None:
        servico = FakeService()
        self.assertEqual((_app(service=servico).get(BASE).json()["robo"]["operacoes"][0], servico.filiais), ("Patos", {"1", "3"}))
        self.assertEqual([_app().post(f"{BASE}/{i}/cancelar").status_code for i in (1, 2, 9)], [200, 403, 404])

    def test_busca_em_todas_ou_na_operacao_escolhida(self) -> None:
        achar = lambda extra="", contexto=PATOS: [(c["filial"], c["alcanca"]) for c in _app(contexto).get(f"{BASE}/clientes?busca=11633{extra}").json()["clientes"]]
        self.assertEqual(achar(), [("1", False), ("3", True)])
        self.assertEqual(achar("&filial=3"), [("3", True)])
        self.assertEqual(achar(contexto={**PATOS, "filiais": ("*",)}), [("1", False), ("3", True), ("4", True)])
        self.assertEqual(_app().get(f"{BASE}/clientes?busca=11633&filial=4").status_code, 403)

    def test_antes_de_o_robo_entrar_ja_da_para_buscar_e_enviar(self) -> None:
        servico = FakeService()
        servico.conta = []
        app = _app(service=servico)
        self.assertTrue(all(c["alcanca"] for c in app.get(f"{BASE}/clientes?busca=11633").json()["clientes"]))
        self.assertEqual(app.post(BASE, json=NOVA).status_code, 202)

    def test_gerencial_tem_permissao_propria(self) -> None:
        chefe = {**PATOS, "features": ("monitoramento", "monitoramento_excecoes_gerencial")}
        self.assertEqual([_app(c).get(f"{BASE}{r}").status_code for c in (PATOS, chefe) for r in ("", "/gerencial", "/gerencial.xlsx", "/1/historico")], [200, 403, 403, 200, 403, 200, 200, 200])
        self.assertEqual(_app(chefe).post(BASE, json=NOVA).status_code, 403)
        self.assertEqual(_app(chefe).get(f"{BASE}/2/historico").status_code, 403)

    def test_gerencial_resume_e_a_situacao_so_filtra_a_auditoria(self) -> None:
        servico = FakeService()
        app = _app({"is_admin": True, "username": "x"}, service=servico)
        corpo = app.get(f"{BASE}/gerencial?desde=2026-12-29&ate=2026-12-30&situacao=falharam&filial=3").json()
        r = corpo["resumo"]
        self.assertEqual((r["total"], r["confirmadas"], r["falharam"], r["taxa"], r["clientes"], r["minutos"]), (4, 2, 2, 50, 2, 2.0))
        self.assertEqual([(p["por"], p["enviadas"], p["confirmadas"]) for p in r["ranking"]], [("maria", 2, 2), ("ana", 2, 0)])
        self.assertEqual([m["label"] for m in r["motivos"]], ["=1+1", "Já existia com outro prazo"])
        self.assertEqual(([d["value"] for d in r["dias"]], r["repetidos"][0]["total"], corpo["total"], len(corpo["excecoes"])), ([0, 4], 3, 2, 2))
        self.assertEqual(servico.pedido[0], {"3"})
        for ruim in ("situacao=x", "desde=2026-12-31&ate=2026-12-30", "desde=2025-01-01&ate=2026-12-30"):
            self.assertEqual(app.get(f"{BASE}/gerencial?{ruim}").status_code, 422)

    def test_planilha_do_gerencial(self) -> None:
        resposta = _app({"is_admin": True}).get(f"{BASE}/gerencial.xlsx?desde=2026-12-30&ate=2026-12-30")
        folha = load_workbook(BytesIO(resposta.content)).active
        self.assertEqual((folha.max_row, folha["K2"].value, folha["M2"].value, folha["P2"].value), (5, "No BEES", 2, "abc"))
        self.assertEqual((folha["O5"].value, folha["O5"].data_type, folha["G5"].value, folha["H5"].value, folha["I5"].value), ("=1+1", "s", "Fixo", None, "quarta"))

    def test_robo_precisa_do_token(self) -> None:
        url, corpo = "/api/internal/bees/excecoes/proximas", {"worker": "PC", "centros": ["747530"], "ligou": True}
        self.assertEqual(_app().post(url, json=corpo).status_code, 401)
        self.assertTrue(_app().post(url, json=corpo, headers={"x-promax-worker-token": "segredo"}).json()["excecoes"][0]["ligou"])


if __name__ == "__main__":
    unittest.main()
