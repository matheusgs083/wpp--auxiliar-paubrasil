"""Aba Pesos do Monitoramento: leitura da crítica, filtros e acesso por operação."""

from __future__ import annotations

import sys
import unittest
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot_api.routes.admin_monitoramento import create_admin_monitoramento_router
from bot_api.services.monitoramento_medias import calcular_medias, nomes_da_critica
from bot_api.services.monitoramento_pesos import achar_colunas, ler_item, nome_cidade, numero_br, pesos_em_excel, somar_por_cliente

CAMPOS = {"peso": "1.234,50", "hl": "0,0474", "quantidade": "2", "unidade": "cx", "cidade": " Santa  Luzia ", "entrega": "31/12/2026", "operacao": "VENDA", "tipo_pedido": "VENDA", "situacao_pedido": "AGUARDANDO", "situacao_item": "ATENDIDO"}


def _item(pedido: str, peso: float, **extra: Any) -> dict[str, Any]:
    return {"filial": "3", "cliente": "10", "nome": "BAR", "cidade": "PATOS", "entrega": "2026-12-31", "pedido": pedido, "peso": peso, "hl": peso / 100, "reposicao": False, **extra}


class FakePesos:
    def __init__(self) -> None:
        self.linhas = [{**l, "operacao": {"3": "Patos", "4": "Sumé"}[l["filial"]]} for l in somar_por_cliente([_item("1", 5), _item("2", 2, reposicao=True), _item("3", 9, filial="4", cidade="SUMÉ", cliente="20")])]

    def pesos(self, filiais: set[str] | None) -> dict[str, Any]:
        return {"criticas": [{"filial": f, "data": "2026-12-31"} for f in "34"], "linhas": [l for l in self.linhas if filiais is None or l["filial"] in filiais]}

    def anteriores(self, filiais: set[str] | None, lotes: Any) -> list[dict[str, Any]]:
        velhas = [{**self.linhas[0], "lote": 7, "data": "2026-12-30", "entrega": "2026-12-30", "peso": 4.0}, {**self.linhas[0], "lote": 7, "data": "2026-12-30", "cliente": "99", "nome": "SAIU", "peso": 3.0}]
        return [l for l in velhas if l["lote"] in lotes and (filiais is None or l["filial"] in filiais)]

    def produtos(self, filial: str, cliente: str) -> list[dict[str, Any]]:
        return [{"pedido": f"{filial}-{cliente}"}]


def _app(operacoes: list[str]) -> TestClient:
    app = FastAPI()
    app.include_router(create_admin_monitoramento_router(
        service=None, pesos=FakePesos(), require_admin_panel_auth=lambda **_: {"username": "t", "is_admin": False, "filiais": operacoes},
        require_admin_panel_feature=lambda *_: None, record_security_event=lambda *_, **__: None,
    ))
    return TestClient(app)


class LeituraTest(unittest.TestCase):
    def test_colunas_sem_depender_de_acento(self) -> None:
        colunas = achar_colunas(["Peso item", "Desc. município", "Situação atend. item"])
        self.assertEqual((colunas["peso"], colunas["cidade"], colunas["situacao_item"], colunas["entrega"]), ("Peso item", "Desc. município", "Situação atend. item", ""))

    def test_ponto_e_milhar(self) -> None:
        self.assertEqual([numero_br(x) for x in ("1.234,50", "1.234", "3,5", "", "x")], [1234.5, 1234.0, 3.5, 0.0, 0.0])

    def test_so_entra_o_que_vai_no_caminhao(self) -> None:
        item = ler_item(CAMPOS)
        self.assertEqual(item["hl"], 0.0474)
        self.assertEqual((item["peso"], item["cidade"], item["entrega"], item["reposicao"]), (1234.5, "SANTA LUZIA", "2026-12-31", False))
        self.assertTrue(ler_item({**CAMPOS, "tipo_pedido": "REPOSIÇÃO"})["reposicao"])
        for fora in ({"operacao": "VENDA PROD CONSIGNADO"}, {"situacao_pedido": "ANULADO"}, {"situacao_item": "FALTA"}, {"situacao_item": "Anulado parcial"}):
            self.assertIsNone(ler_item({**CAMPOS, **fora}))

    def test_cidade_com_e_sem_acento_e_a_mesma(self) -> None:
        self.assertEqual({nome_cidade(x) for x in ("CONCEIÇÃO", " Conceicao ")}, {"CONCEICAO"})
        self.assertEqual(nome_cidade("OLHO D' AGUA"), "OLHO D'AGUA")

    def test_soma_e_conta_pedidos_uma_vez(self) -> None:
        linha = somar_por_cliente([_item("1", 5), _item("1", 3), _item("2", 2, reposicao=True)])[0]
        self.assertEqual((linha["peso"], linha["pedidos"], linha["peso_reposicao"], linha["reposicoes"]), (10, 2, 2, 1))


class RotasTest(unittest.TestCase):
    BASE = "/api/admin/monitoramento/pesos"

    def test_so_as_operacoes_da_pessoa(self) -> None:
        cliente = _app(["3"])
        self.assertEqual({l["filial"] for l in cliente.get(self.BASE).json()["linhas"]}, {"3"})
        self.assertEqual(cliente.get(f"{self.BASE}/4/20").status_code, 403)
        self.assertEqual(cliente.get(f"{self.BASE}.xlsx?filial=3,4").status_code, 403)
        self.assertEqual(cliente.get(f"{self.BASE}/3/0010").json()["pedidos"], [{"pedido": "3-10"}])

    def test_excel_segue_os_filtros(self) -> None:
        def linhas(consulta: str) -> list[tuple[Any, ...]]:
            return list(load_workbook(BytesIO(_app(["3", "4"]).get(f"{self.BASE}.xlsx?{consulta}").content)).active.iter_rows(min_row=2, values_only=True))

        self.assertEqual([l[:4] for l in linhas("por=cidade")], [("Sumé", "SUMÉ", 9, 0.09), ("Patos", "PATOS", 7, 0.07)])
        self.assertEqual([l[2] for l in linhas("por=cidade&filial=3&sem_reposicao=true")], [5])
        self.assertEqual([l[1] for l in linhas("por=cliente&cidade=4|SUMÉ")], ["20"])
        self.assertEqual([l[1] for l in linhas("por=cliente&cidade=4|SUMÉ&cidade=3|PATOS")], ["20", "10"])

    def test_excel_compara_com_a_anterior(self) -> None:
        def linhas(consulta: str, operacoes: list[str]) -> list[tuple[Any, ...]]:
            return list(load_workbook(BytesIO(_app(operacoes).get(f"{self.BASE}.xlsx?{consulta}").content)).active.iter_rows(min_row=2, values_only=True))

        # Peso, antes e diferença; quem saiu fica com peso zero e a operação sem anterior fica em branco.
        cliente = {l[1]: (l[4], *l[6:8]) for l in linhas("por=cliente&antes=7&entrega=2026-12-31", ["3", "4"])}
        self.assertEqual(cliente, {"10": (7, 4, 3), "99": (0, 3, -3), "20": (9, None, None)})
        self.assertEqual([l[1] for l in linhas("por=cliente&antes=7&so_mudou=true", ["3", "4"])], ["10", "99"])
        # Em hectolitros a comparação acompanha: a linha antiga pesava 4 kg, mas tinha o mesmo volume.
        self.assertEqual({l[1]: l[6:8] for l in linhas("por=cliente&antes=7&unidade=hl", ["3"])}, {"10": (0.07, 0), "99": (0.07, -0.07)})

    def test_anteriores_so_das_operacoes_da_pessoa(self) -> None:
        self.assertEqual(len(_app(["3"]).get(f"{self.BASE}/anteriores?lotes=7,8").json()["linhas"]), 2)
        self.assertEqual(_app(["4"]).get(f"{self.BASE}/anteriores?lotes=7").json()["linhas"], [])
        self.assertEqual(_app(["3"]).get(f"{self.BASE}/anteriores?lotes=7;drop").status_code, 422)

    def test_nome_com_igual_nao_vira_formula(self) -> None:
        linha = {**FakePesos().linhas[0], "nome": "=1+1"}
        self.assertEqual(load_workbook(BytesIO(pesos_em_excel([linha], por="cliente"))).active["C2"].data_type, "s")


class MediasTest(unittest.TestCase):
    QUINTA = date(2026, 12, 31)

    def _dias(self, *semanas: int, peso: float = 100.0, desvio: int = 0) -> list[tuple[str, str, date, float, float]]:
        return [("3", "PATOS", self.QUINTA - timedelta(weeks=s, days=desvio), peso, peso / 100) for s in semanas]

    def test_compara_quinta_com_quinta(self) -> None:
        # Dois clientes no mesmo dia somam; a segunda-feira, a própria entrega e o que passou de 8 semanas ficam fora.
        dias = [*self._dias(1, 2, 3), *self._dias(1, peso=60), *self._dias(1, 2, 3, peso=900, desvio=3), *self._dias(0, 9, peso=5000)]
        (media,) = calcular_medias(dias, {"3": self.QUINTA})
        self.assertEqual((media["peso"], media["hl"], media["dias"], media["mesmo_dia"]), (120, 1.2, 3, True))

    def test_poucas_quintas_usa_todos_os_dias(self) -> None:
        (media,) = calcular_medias([*self._dias(1, 2), *self._dias(1, 2, peso=200, desvio=1)], {"3": self.QUINTA})
        self.assertEqual((media["peso"], media["dias"], media["mesmo_dia"]), (150, 4, False))
        self.assertEqual(calcular_medias(self._dias(1, 2), {"3": self.QUINTA}), [])

    def test_cidade_com_o_nome_da_critica(self) -> None:
        linhas = [{"filial": "3", "cliente": "1", "cidade": "SAO JOSE DO BONFIM"}]
        self.assertEqual(nomes_da_critica(linhas, {("3", "1"): {"cidade": "S. José Bonfim"}}), {("3", "S. JOSE BONFIM"): "SAO JOSE DO BONFIM"})

    def test_excel_traz_a_media(self) -> None:
        folha = load_workbook(BytesIO(pesos_em_excel(FakePesos().linhas, por="cidade", medias={("Patos", "PATOS"): {"peso": 14, "hl": 1}}))).active
        self.assertEqual([[c.value for c in l][-2:] for l in folha.iter_rows()], [["Média da cidade (kg)", "Contra a média"], [None, None], [14, -0.5]])


if __name__ == "__main__":
    unittest.main()
