from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from bot_api.routes.admin_monitoramento import create_admin_monitoramento_router
from bot_api.services.bees_rotas import hora_local, normalizar_rota
from bot_api.services.clientes_escopo import telefones_contato
from bot_api.services.monitoramento_avisos import MOTIVOS, AvisosService, avisos_em_excel, medir
from bot_api.services.monitoramento_service import (
    MonitoramentoIndisponivel,
    MonitoramentoService,
    _resumo_devolucoes,
    agrupar_relacao,
    escolher_cobranca,
    juntar_cobrancas,
    juntar_bees,
    ler_portaria,
    montar_relacao,
)

HOJE = date(2026, 12, 29)
RESUMO_BEES = {
    "displayId": "99103", "driverName": "Leonardo", "driverId": "segredo", "vehicle": {"licensePlate": "SLB3J86"}, "status": "IN_ROUTE",
    "actualStartTimestamp": "2026-12-29T10:16:22.283Z", "visitsAmount": {"concluded": 1, "total": 2, "unfulfilled": 0},
    "radiusAdherencePercentage": 77, "documentPendencies": {"totalAmount": 100.5, "volumeHectoliters": 2},
}
DETALHE_BEES = {
    "deviceInformation": {"batteryLevel": 23, "gpsEnabled": True}, "driver": {"phone": "83999"},
    "trips": [{"visits": [
        {"accountExternalId": "17645", "accountName": "ARENA", "status": "CONCLUDED", "arrivedAt": "2026-12-29T11:25:00Z", "actualDeliveryTime": 24, "expectedDeliveryTime": 18, "tags": {"outOfRadius": True}},
        {"accountExternalId": "015369", "accountName": "ZE", "status": "NOT_STARTED", "arrivesAt": "2026-12-30T07:53:00Z", "totalPending": 91.54, "tags": {"outOfRadius": False}},
    ]}],
}


def _fase(mapa: str, fase: str, dia: str, hora: str = "07:00", arquivo: str = "03.11.20_PATOS_DEZ.csv") -> dict[str, Any]:
    return {"filename": arquivo, "payload": {"Mapa": mapa, "Fase": fase, "Placa": "ABC1D23", "Motorista": "07410", "DtOper": dia, "HrOper": hora}}


def _linha(**campos: str) -> dict[str, str]:
    return {"Status": "E", "Cliente": " 12786", "Nome": "CONV DA GRACA", "Nota": "  1", "Serie": "003", "Produto": "    503", "Descricao": "SUKITA PET", "Unidade": "cx ", "Qtde": "      1", "Total": "10,00", "Mapa": " 99.103", **campos}


DOCS_BEES = {"trips": [{"visits": [{
    "account": {"accountExternalId": "17645", "displayName": "Arena", "owner": {"firstName": "Ana", "lastName": "Lima", "phone": "83 98888-0000"}, "salesRepresentative": {"name": "Raimundo"}},
    "documents": [
        {"externalId": "0747530-000254766-003", "accessKey": "2526", "type": "VENDA", "status": "CONCLUDED", "total": 160.0, "paymentType": "CASH", "paymentCollected": True,
         "updates": [{"status": "CONCLUDED", "reason": "Não informado", "reasonId": "NOT_DEFINED"}],
         "items": [{"sku": "0000503", "itemName": "Sukita Pet 2l", "quantity": 2, "total": 63.36, "package": {"name": "Caixa Com 6 Unidades."}}, {"sku": "0000900", "itemName": "Garrafeira", "quantity": 1, "total": 91.64, "package": {"name": "Caixa Com 1 Unidade."}}]},
        {"externalId": "0747530-000254767-003", "status": "CANCELLED", "total": 5, "items": [{"sku": "503", "quantity": 9}]},
    ],
}]}]}


class FakeRaw:
    def __init__(self, linhas: dict[str, list[dict[str, Any]]], marca: Any = "x") -> None:
        self.linhas, self.marca, self.leituras = linhas, marca, 0

    def latest_import_marker(self, *, routines: Any, competencia: str) -> Any:
        return None if self.marca is None else (("031120_BOT", "2026-12-29T10:44:00+00:00"),)

    def rows_for_routine(self, *, routine: str, competencia: str, period: str) -> list[dict[str, Any]]:
        self.leituras += 1
        return self.linhas.get(competencia, [])


class MapasAbertosTest(unittest.TestCase):
    def _mapas(self, linhas: list[dict[str, Any]], filiais: set[str] | None = None, anteriores: list[dict[str, Any]] | None = None) -> dict[str, str]:
        service = MonitoramentoService(database_url="", raw_sql=FakeRaw({"2026-12": linhas, "2026-11": anteriores or []}))
        return {m["mapa"]: m["situacao"] for m in service.mapas_abertos(filiais, hoje=HOJE)["mapas"]}

    def test_situacoes_e_fechado_fora(self) -> None:
        linhas = [
            _fase("1", "Saida CDD/Fab", "29/12/2026"),
            _fase("2", "Saida CDD/Fab", "28/12/2026"), _fase("2", "Entrada CDD/Fab", "28/12/2026", "18:00"),
            _fase("3", "Gerado", "29/12/2026"),
            _fase("4", "Saida CDD/Fab", "28/12/2026"), _fase("4", "PC_Financeira", "28/12/2026", "19:00"),
            _fase("5", "Gerado", "05/12/2026"),
        ]
        self.assertEqual(self._mapas(linhas), {"1": "na_rua", "2": "falta_fechar", "3": "nao_saiu", "5": "parado"})

    def test_mapa_que_fecha_no_mes_seguinte_nao_fica_aberto(self) -> None:
        self.assertEqual(self._mapas([_fase("9", "PC_Financeira", "01/12/2026")], anteriores=[_fase("9", "Saida CDD/Fab", "30/11/2026")]), {})

    def test_so_as_operacoes_liberadas(self) -> None:
        linhas = [_fase("1", "Saida CDD/Fab", "29/12/2026"), _fase("7", "Saida CDD/Fab", "29/12/2026", arquivo="03.11.20_SUME_DEZ.csv")]
        self.assertEqual(self._mapas(linhas, {"4"}), {"7": "na_rua"})
        self.assertEqual(self._mapas(linhas, set()), {})

    def test_banco_fora_do_ar_nao_vira_lista_vazia(self) -> None:
        with self.assertRaises(MonitoramentoIndisponivel):
            MonitoramentoService(database_url="", raw_sql=FakeRaw({}, marca=None)).mapas_abertos(None, hoje=HOJE)

    def test_cache_nao_mistura_meses_importados_juntos(self) -> None:
        raw = FakeRaw({"2026-12": [_fase("1", "Saida CDD/Fab", "29/12/2026")]})
        service = MonitoramentoService(database_url="", raw_sql=raw)
        service.mapas_abertos(None, hoje=HOJE)
        service.mapas_abertos(None, hoje=HOJE)
        self.assertEqual(raw.leituras, 2)
        self.assertEqual(service.mapas_abertos(None, hoje=date(2026, 10, 7))["mapas"], [])


class RelacaoTest(unittest.TestCase):
    def test_cliente_repetido_soma_e_conta_lancamentos(self) -> None:
        item = montar_relacao([_linha(), _linha(Nota="  2")])["itens"][0]
        self.assertEqual((item["qtde"], item["lancamentos"], item["notas"]), (2, 2, ["1", "2"]))

    def test_unidades_diferentes_nao_se_somam(self) -> None:
        itens = montar_relacao([_linha(Qtde="15"), _linha(Unidade="Un ", Qtde="5")])["itens"]
        self.assertEqual(agrupar_relacao(itens, por="produto", codigo="503")["total"], "15 cx + 5 un")

    def test_cancelada_e_devolvida_ficam_fora(self) -> None:
        self.assertEqual(montar_relacao([_linha(Status="C"), _linha(Status="D")])["itens"], [])

    def test_milhar_com_ponto(self) -> None:
        self.assertEqual(montar_relacao([_linha(Qtde=" 20.700")])["itens"][0]["qtde"], 20700)

    def test_relatorio_sem_itens_avisa(self) -> None:
        self.assertTrue(montar_relacao([_linha(Produto="")])["sem_produto"])

    def test_ordem_da_maior_para_a_menor_nos_dois_sentidos(self) -> None:
        itens = montar_relacao([_linha(), _linha(Cliente="9914", Nome="MINI-BOX", Qtde="11"), _linha(Produto="9", Descricao="BRAHMA", Qtde="3")])["itens"]
        self.assertEqual([l["codigo"] for l in agrupar_relacao(itens, por="produto", codigo="503")["linhas"]], ["9914", "12786"])
        self.assertEqual([l["codigo"] for l in agrupar_relacao(itens, por="cliente", codigo="12786")["linhas"]], ["9", "503"])


class CobrancaTest(unittest.TestCase):
    NOTA = {"cliente": "10", "nota": "1"}
    BANCO = [{"cliente": "10", "nosso_numero": "55", "vencimento": "", "valor": 1.0}]

    def _payip(self, **extra: Any) -> dict[str, Any]:
        return {"payment_id": "p", "nota_fiscal": "1", "cliente_codigo": "10", "pago": False, "so_pix": False, **extra}

    def test_boleto_da_numus_dispensa_o_do_banco(self) -> None:
        r = escolher_cobranca(self.NOTA, [self._payip()], self.BANCO)
        self.assertEqual((len(r["numus"]), r["promax"]), (1, []))

    def test_so_pix_mostra_tambem_o_boleto_do_banco(self) -> None:
        r = escolher_cobranca(self.NOTA, [self._payip(so_pix=True)], self.BANCO)
        self.assertEqual((len(r["numus"]), len(r["promax"])), (1, 1))

    def test_sem_numus_usa_o_banco(self) -> None:
        self.assertEqual(escolher_cobranca(self.NOTA, [], self.BANCO)["promax"], self.BANCO)

    def test_paga_nao_mostra_cobranca(self) -> None:
        r = escolher_cobranca(self.NOTA, [self._payip(pago=True, pago_em="29/12/2026")], self.BANCO)
        self.assertEqual((r["paga"], r["numus"], r["promax"]), (True, [], []))

    def test_cobranca_ou_boleto_de_outro_cliente_nao_aparece(self) -> None:
        r = escolher_cobranca(self.NOTA, [self._payip(cliente_codigo="99")], [{**self.BANCO[0], "cliente": "99"}])
        self.assertEqual((r["paga"], r["numus"], r["promax"]), (False, [], []))


class CobrancaConjuntaTest(unittest.TestCase):
    NOTAS = [{"cliente": "18641", "nota": "255810", "total": 107.8}, {"cliente": "18641", "nota": "255811", "total": 369.0}]

    def _juntar(self, *conjunta: dict[str, Any], notas: Any = None) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, Any]]:
        notas = notas or self.NOTAS
        payip = {"255810": [{"payment_id": "a", "valor": "107,80", "so_pix": True}, *conjunta], "255811": [{"payment_id": "b", "valor": "369,00", "so_pix": True}]}
        escolhidas = {(n["cliente"], n["nota"]): escolher_cobranca(n, payip.get(n["nota"], []), []) for n in notas}
        return escolhidas, juntar_cobrancas(notas, payip, escolhidas)

    def test_pix_da_soma_sai_da_nota_e_vira_do_cliente(self) -> None:
        escolhidas, conjuntas = self._juntar({"payment_id": "c", "valor": "476,80", "so_pix": True})
        self.assertEqual([c["payment_id"] for c in escolhidas[("18641", "255810")]["numus"]], ["a"])
        self.assertEqual([(c["payment_id"], c["notas"]) for c in conjuntas["18641"]], [("c", ["255810", "255811"])])

    def test_soma_paga_quita_as_duas_notas(self) -> None:
        escolhidas, conjuntas = self._juntar({"payment_id": "c", "valor": "476,80", "pago": True, "pago_em": "30/12/2026"})
        self.assertEqual(([e["paga"] for e in escolhidas.values()], conjuntas), ([True, True], {}))

    def test_valor_que_nao_e_soma_continua_na_nota(self) -> None:
        escolhidas, conjuntas = self._juntar({"payment_id": "c", "valor": "500,00", "so_pix": True})
        self.assertEqual((len(escolhidas[("18641", "255810")]["numus"]), conjuntas), (2, {}))

    def test_nota_ja_paga_tira_o_pix_da_soma(self) -> None:
        notas = [*self.NOTAS]
        payip = {"255810": [{"payment_id": "a", "valor": "107,80", "pago": True}, {"payment_id": "c", "valor": "476,80"}], "255811": [{"payment_id": "b", "valor": "369,00"}]}
        escolhidas = {(n["cliente"], n["nota"]): escolher_cobranca(n, payip[n["nota"]], []) for n in notas}
        self.assertEqual((juntar_cobrancas(notas, payip, escolhidas), [e["paga"] for e in escolhidas.values()]), ({}, [True, False]))

    def test_duas_somas_possiveis_nao_adivinha(self) -> None:
        notas = [*self.NOTAS, {"cliente": "18641", "nota": "3", "total": 369.0}]
        self.assertEqual(self._juntar({"payment_id": "c", "valor": "476,80"}, notas=notas)[1], {})


class DevolucoesTest(unittest.TestCase):
    def test_seguidas_param_na_primeira_entrega_boa(self) -> None:
        dia = lambda n: date(2026, 12, n)  # noqa: E731
        linhas = [("3", "10", dia(n), str(n), "3", 10) for n in (5, 20, 27)]
        r = _resumo_devolucoes(("3", "10"), linhas, {dia(10)}, {}, "", dia(1), 29)
        self.assertEqual((r["dias_com_devolucao"], r["seguidas"], r["valor"]), (3, 2, 30))
        self.assertEqual((r["faixa"][4], r["faixa"][9], r["faixa"][0], len(r["faixa"])), ("x", "o", "-", 29))

    def test_entrega_e_devolucao_no_mesmo_dia_conta_como_devolucao(self) -> None:
        d = date(2026, 12, 5)
        self.assertEqual(_resumo_devolucoes(("3", "1"), [("3", "1", d, "1", "", 1)], {d}, {}, "", d, 1)["faixa"], "x")


class BeesTest(unittest.TestCase):
    def test_normaliza_mapa_nb_raio_e_horario_local(self) -> None:
        rota = normalizar_rota(RESUMO_BEES, DETALHE_BEES)
        self.assertEqual((rota["mapa"], rota["inicio"], rota["raio_percentual"]), ("99103", "2026-12-29T07:16", 77))
        feita, pendente = rota["clientes"]["17645"], rota["clientes"]["15369"]
        self.assertEqual((feita["status_texto"], feita["chegada"], feita["dentro_do_raio"]), ("Concluída", "2026-12-29T08:25", False))
        self.assertEqual((pendente["status_texto"], pendente["dentro_do_raio"], pendente["previsao"]), ("Pendente", None, "2026-12-30T04:53"))

    def test_nao_guarda_telefone_nem_ids(self) -> None:
        texto = str(normalizar_rota(RESUMO_BEES, DETALHE_BEES))
        self.assertNotIn("83999", texto)
        self.assertNotIn("segredo", texto)

    def test_status_novo_do_portal_aparece_em_vez_de_sumir(self) -> None:
        rota = normalizar_rota(RESUMO_BEES, {"trips": [{"visits": [{"accountExternalId": "1", "status": "NEW_THING"}]}]})
        self.assertEqual(rota["clientes"]["1"]["status_texto"], "New thing")

    def test_sem_mapa_ou_detalhe(self) -> None:
        self.assertIsNone(normalizar_rota({}, None))
        self.assertFalse(normalizar_rota(RESUMO_BEES, None)["detalhada"])
        self.assertEqual(hora_local("lixo"), "")


class NotasDoBeesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rota = {**normalizar_rota(RESUMO_BEES, DETALHE_BEES, DOCS_BEES), "data": "2026-12-29"}

    def test_notas_e_produtos_saem_do_bees_sem_a_030237(self) -> None:
        servico = MonitoramentoService(database_url="")  # sem banco: provaria que não consultou o Promax
        relacao = servico.relacao_do_mapa("3", "99103", rota=self.rota, hoje=HOJE)
        self.assertEqual([(n["nota"], n["serie"], n["total"], n["bees"]["recebido"]) for n in relacao["notas"]], [("254766", "003", 160.0, True)])
        self.assertEqual([(i["produto"], i["qtde"], i["unidade"]) for i in relacao["itens"]], [("503", 2.0, "cx"), ("900", 1.0, "un")])

    def test_motivo_so_quando_foi_informado(self) -> None:
        self.assertEqual(self.rota["clientes"]["17645"]["notas"][0]["motivo"], "")

    def test_ficha_junta_telefone_e_vendedor_do_bees(self) -> None:
        dclientes = SimpleNamespace(search_by_registration=lambda filial, cod_pdv, allowed_sectors=None, allowed_gv_vdes=None: [SimpleNamespace(nome_fantasia="ARENA", telefone="83 99999-0000")], get_payip_profile_by_registration=lambda *a: None)
        ficha = AvisosService(monitoramento=MonitoramentoService(database_url=""), dclientes=dclientes).ficha("3", "17645", hoje=HOJE, visita=self.rota["clientes"]["17645"])
        self.assertEqual((ficha["vendedor"], ficha["razao_social"], len(ficha["telefones"])), ("Raimundo", "Ana Lima", 2))

    def _juntar(self, conhecidos: set[tuple[str, str]], abertos: list[dict[str, Any]], **rota: Any) -> list[tuple[str, str]]:
        return [(m["mapa"], m["situacao"]) for m in juntar_bees({"mapas": abertos, "conhecidos": conhecidos}, {("3", "99103"): {**self.rota, **rota}}, HOJE)]

    def test_mapa_do_dia_aparece_antes_do_promax(self) -> None:
        self.assertEqual(self._juntar(set(), []), [("99103", "na_rua")])
        self.assertEqual(self._juntar(set(), [], data="2026-12-20"), [])

    def test_bees_nao_reabre_mapa_fechado_e_so_adianta_a_situacao(self) -> None:
        chave = {("3", "99103")}
        self.assertEqual(self._juntar(chave, []), [])
        aberto = {"filial": "3", "mapa": "99103", "situacao": "nao_saiu", "motorista": "", "motorista_codigo": "7001"}
        self.assertEqual(self._juntar(chave, [aberto]), [("99103", "na_rua")])
        self.assertEqual(self._juntar(chave, [{**aberto, "situacao": "falta_fechar"}]), [("99103", "falta_fechar")])

    def test_nome_do_bees_vale_para_os_outros_mapas_do_mesmo_codigo(self) -> None:
        base = {"filial": "3", "situacao": "nao_saiu", "motorista": "", "motorista_codigo": "7001"}
        abertos = [{**base, "mapa": "99103"}, {**base, "mapa": "99104"}, {**base, "mapa": "99105", "filial": "4"}]
        mapas = juntar_bees({"mapas": abertos, "conhecidos": {(m["filial"], m["mapa"]) for m in abertos}}, {("3", "99103"): self.rota}, HOJE)
        self.assertEqual({m["mapa"]: m["motorista"] for m in mapas}, {"99103": "Leonardo", "99104": "Leonardo", "99105": ""})

    def test_localiza_por_nb_ou_nome_no_bees_e_no_promax(self) -> None:
        servico = MonitoramentoService(database_url="")
        abertos = [{"filial": "3", "mapa": "99103", "situacao": "na_rua", "motorista": "", "motorista_codigo": ""}, {"filial": "3", "mapa": "88", "situacao": "na_rua", "motorista": "", "motorista_codigo": ""}]
        with patch.object(servico, "mapas_abertos", lambda f, hoje: {"mapas": abertos, "conhecidos": {("3", "99103"), ("3", "88")}}), patch.object(
            servico, "bees", lambda f, so_nb: {"rotas": {("3", "99103"): self.rota}}
        ), patch.object(servico, "_clientes_promax", lambda chaves, comp: [("3", "88", "176", "BAR DO ZÉ"), ("3", "99103", "17645", "ARENA")]), patch.object(servico, "_cadastro", lambda chaves: {}):
            achar = lambda busca: [(c["mapa"], c["cliente"]) for c in servico.localizar_cliente(None, busca, hoje=HOJE)]
            self.assertEqual(achar("17645"), [("99103", "17645")])
            self.assertEqual(achar("bar do ze"), [("88", "176")])
            self.assertEqual(achar("176"), [("88", "176")])
            self.assertEqual(achar("1764"), [("99103", "17645")])
            self.assertEqual(achar("nada"), [])


class TelefonesTest(unittest.TestCase):
    def test_todos_os_numeros_e_whatsapp_so_no_celular(self) -> None:
        contatos = telefones_contato("83 99889-1242 | 83 98166-6618 | 83 3421-0000 | 83 99889-1242")
        self.assertEqual([c["numero"] for c in contatos], ["(83) 99889-1242", "(83) 98166-6618", "(83) 3421-0000"])
        self.assertEqual([c["whatsapp"] for c in contatos], ["5583998891242", "5583981666618", ""])


class FakeService:
    def __init__(self) -> None:
        self.gravado: Any = None

    def mapas_abertos(self, filiais: Any, *, hoje: date) -> dict[str, Any]:
        mapas = [{"filial": "3", "mapa": "99103", "motorista": "", "motorista_codigo": "", "situacao": "na_rua"}, {"filial": "4", "mapa": "7", "motorista": "", "motorista_codigo": "", "situacao": "na_rua"}]
        return {"mapas": [m for m in mapas if filiais is None or m["filial"] in filiais], "atualizado_em": "", "sem_importacao": False, "conhecidos": {(m["filial"], m["mapa"]) for m in mapas}}

    def bees(self, filiais: Any, *, mapa: str | None = None) -> dict[str, Any]:
        rota = {**normalizar_rota(RESUMO_BEES, DETALHE_BEES), "data": "2026-12-29"}
        return {"rotas": {("3", "99103"): rota}, "leituras": {}, "falha": False}

    def relacao_do_mapa(self, filial: str, mapa: str, *, rota: Any, hoje: date) -> dict[str, Any]:
        return montar_relacao(self.linhas_do_mapa(filial, mapa, hoje=hoje))

    def linhas_do_mapa(self, filial: str, mapa: str, *, hoje: date) -> list[dict[str, str]]:
        return [_linha(Cliente="17645", Nome="ARENA")]

    def clientes_em_rota(self, filiais: Any, *, hoje: date) -> dict[str, dict[str, str]]:
        return {}

    pedidos_do_cliente = MonitoramentoService.pedidos_do_cliente

    def boletos_do_mapa(self, filial: str, notas: Any) -> dict[str, Any]:
        return {"1": [{"cliente": "17645", "nosso_numero": "55", "vencimento": "", "valor": 1.0}]}

    def localizar_cliente(self, filiais: Any, busca: str, *, hoje: date) -> list[dict[str, str]]:
        return [{"filial": f, "mapa": "1", "cliente": "17645", "nome": busca} for f in ("3", "4") if filiais is None or f in filiais]

    def gravar_bees(self, filial: str, dia: date, rotas: Any, lido_em: datetime) -> int:
        self.gravado = (filial, dia, rotas, lido_em)
        return len(rotas)


class FakePayip:
    def __init__(self, falha: bool = False) -> None:
        self.falha, self.chamadas = falha, []

    def listar(self, filial: str, filtros: dict[str, Any], *, max_itens: int) -> list[dict[str, Any]]:
        self.chamadas.append(filtros)
        if self.falha:
            raise RuntimeError("fora do ar")
        return [{"payment_id": "p", "nota_fiscal": "1", "cliente_codigo": "17645", "pago": False, "so_pix": False}]


class MedidasTest(unittest.TestCase):
    CADASTRO = {"503": {"hl": 0.12, "kg": 10.0, "por_caixa": 12}, "9": {"hl": 0.0, "kg": 0.0, "por_caixa": 0}}

    def test_caixa_e_avulso(self) -> None:
        itens = [{"produto": "503", "unidade": "cx", "qtde": 2}, {"produto": "503", "unidade": "un", "qtde": 6}]
        self.assertEqual(medir(itens, self.CADASTRO), {"hl": 0.3, "kg": 25.0, "parcial": False})

    def test_sem_cadastro_ou_sem_peso_fica_parcial(self) -> None:
        for item in ({"produto": "77", "unidade": "cx", "qtde": 1}, {"produto": "9", "unidade": "cx", "qtde": 1}, {"produto": "9", "unidade": "un", "qtde": 1}):
            self.assertTrue(medir([item], self.CADASTRO)["parcial"])

    def test_separa_por_nota_e_so_do_cliente(self) -> None:
        linha = {"Status": "E", "Cliente": "17645", "Nome": "A", "Nota": "1", "Serie": "3", "Produto": "503", "Unidade": "cx", "Qtde": "2,000", "Total": "10,00"}
        base = type("Base", (), {"linhas_do_mapa": lambda *_a, **_k: [linha, {**linha, "Nota": "2", "Qtde": "1,000"}, {**linha, "Cliente": "8", "Nota": "3"}]})()
        avisos = AvisosService(monitoramento=base, dclientes=None, medidas_produtos=lambda _codigos: self.CADASTRO)
        medidas = avisos.medidas("3", "99103", "17645", hoje=HOJE)
        self.assertEqual({n: m["kg"] for n, m in medidas.items()}, {"1": 20.0, "2": 10.0})

    def test_cadastro_fora_do_ar_nao_impede_o_aviso(self) -> None:
        def cair(_codigos: set[str]) -> dict[str, Any]:
            raise RuntimeError

        base = type("Base", (), {"linhas_do_mapa": lambda *_a, **_k: [{"Status": "E", "Cliente": "1", "Nota": "1", "Produto": "503", "Qtde": "1", "Total": "1"}]})()
        self.assertEqual(AvisosService(monitoramento=base, dclientes=None, medidas_produtos=cair).medidas("3", "9", "1", hoje=HOJE), {})


AVISO = {
    "mapa": "99103", "cliente": "17645", "tipo": "devolucao", "motivo": "PDV fechado", "detalhe": "=1+1", "por": "maria", "em": "2026-12-28T10:30",
    "filial": "3", "operacao": "Patos", "notas": ["1", "2"], "valor": 10.5, "nome": "Bar Exemplo",
}


class FakeAvisos:
    def __init__(self) -> None:
        self.feitos: list[dict[str, Any]] = []

    def do_mapa(self, filial: str, mapa: str) -> dict[str, Any]:
        return {"17645": {"motivo": "PDV fechado"}}

    def ficha(self, filial: str, cliente: str, *, hoje: date, visita: Any) -> dict[str, Any]:
        return {"cliente": cliente}

    def medidas(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"1": {"hl": 1.0, "kg": 2.0, "parcial": False}}

    def registrar(self, **dados: Any) -> dict[str, Any]:
        if dados["motivo"] not in MOTIVOS[dados["tipo"]]:
            raise ValueError("Escolha um motivo da lista.")
        self.feitos.append(dados)
        return {"motivo": dados["motivo"]}

    def historico(self, filiais: Any, **filtros: Any) -> list[dict[str, Any]]:
        self.pedido = (filiais, filtros)
        return [AVISO]


def _app(contexto: dict[str, Any], payip: Any = None, service: Any = None, avisos: Any = None, controle: Any = None) -> TestClient:
    def exigir(context: dict[str, Any], feature: str) -> None:
        if not context.get("is_admin") and feature not in context.get("features", ()):
            raise HTTPException(status_code=403)

    app = FastAPI()
    app.include_router(create_admin_monitoramento_router(
        service=service or FakeService(), require_admin_panel_auth=lambda **_: contexto, require_admin_panel_feature=exigir,
        record_security_event=lambda *a, **k: None, payip_cobrancas_service=payip, avisos=avisos, bees_controle=controle, worker_token="segredo", hoje=lambda: HOJE,
    ))
    return TestClient(app)


PATOS = {"is_admin": False, "features": ("monitoramento",), "filiais": ("3",)}
BASE = "/api/admin/monitoramento"


class RotasHttpTest(unittest.TestCase):
    def test_sem_permissao(self) -> None:
        self.assertEqual(_app({"is_admin": False, "features": ("entrega",), "filiais": ("3",)}).get(f"{BASE}/rotas").status_code, 403)

    def test_so_as_operacoes_da_pessoa_em_todos_os_enderecos(self) -> None:
        app = _app(PATOS, FakePayip())
        corpo = app.get(f"{BASE}/rotas").json()
        self.assertEqual([m["filial"] for m in corpo["mapas"]], ["3"])
        self.assertEqual([o["filial"] for o in corpo["operacoes"]], ["3"])
        for fim in ("rotas?filial=4", "devolucoes?filial=4", "devolucoes/4/10", "clientes-em-rota?filial=4", "mapas/4/7", "mapas/4/7/cobrancas", "mapas/4/7/relacao", "mapas/4/7/relacao.pdf?codigo=503"):
            self.assertEqual(app.get(f"{BASE}/{fim}").status_code, 403, fim)
        self.assertEqual(app.post(f"{BASE}/mapas/4/7/documentos").status_code, 403)

    def test_rotas_com_bees_e_detalhe_junta_nota_e_visita(self) -> None:
        app = _app(PATOS)
        mapa = app.get(f"{BASE}/rotas").json()["mapas"][0]
        self.assertEqual((mapa["motorista"], mapa["bees"]["visitas_total"]), ("Leonardo", 2))
        self.assertNotIn("clientes", mapa["bees"])
        clientes = app.get(f"{BASE}/mapas/3/99103").json()["clientes"]
        self.assertEqual([(c["cliente"], len(c["notas"])) for c in clientes], [("17645", 1), ("15369", 0)])

    def test_localizar_so_nas_operacoes_da_pessoa(self) -> None:
        app = _app(PATOS)
        self.assertEqual([c["filial"] for c in app.get(f"{BASE}/localizar?busca=arena").json()["clientes"]], ["3"])
        self.assertEqual(app.get(f"{BASE}/localizar?busca=ab").status_code, 422)

    def test_cobrancas_uma_consulta_por_mapa_e_com_cache(self) -> None:
        payip = FakePayip()
        app = _app(PATOS, payip)
        for _ in range(2):
            nota = app.get(f"{BASE}/mapas/3/99103/cobrancas").json()["notas"]["17645-1"]
        self.assertEqual((len(nota["numus"]), nota["promax"]), (1, []))
        self.assertEqual(payip.chamadas, [{"map": "99103"}])

    def test_numus_fora_do_ar_avisa_e_mostra_o_banco(self) -> None:
        corpo = _app(PATOS, FakePayip(falha=True)).get(f"{BASE}/mapas/3/99103/cobrancas").json()
        self.assertIn("indisponível", corpo["aviso"])
        self.assertEqual(len(corpo["notas"]["17645-1"]["promax"]), 1)

    def test_pdf_da_relacao(self) -> None:
        resposta = _app(PATOS).get(f"{BASE}/mapas/3/99103/relacao.pdf?codigo=503")
        self.assertTrue(resposta.content.startswith(b"%PDF"))
        self.assertEqual(_app(PATOS).get(f"{BASE}/mapas/3/99103/relacao.pdf?codigo=1").status_code, 404)

    def test_robo_precisa_do_token_e_relogio_adiantado_e_corrigido(self) -> None:
        service = FakeService()
        app = _app(PATOS, service=service)
        corpo = {"filial": "3", "data": "2026-12-29", "lido_em": "2099-01-01T00:00:00Z", "rotas": [{"resumo": RESUMO_BEES, "detalhe": DETALHE_BEES}]}
        self.assertEqual(app.post("/api/internal/bees/rotas", json=corpo).status_code, 401)
        resposta = app.post("/api/internal/bees/rotas", json=corpo, headers={"x-promax-worker-token": "segredo"})
        self.assertEqual(resposta.json(), {"ok": True, "gravadas": 1, "sem_detalhe": 0})
        self.assertLess(service.gravado[3], datetime.now(timezone.utc) + timedelta(minutes=2))

    def test_aviso_registra_com_quem_avisou_e_respeita_a_operacao(self) -> None:
        avisos = FakeAvisos()
        app = _app({**PATOS, "username": "maria"}, avisos=avisos)
        url = f"{BASE}/mapas/3/99103/clientes/17645/aviso"
        self.assertEqual(app.get(f"{BASE}/mapas/3/99103").json()["clientes"][0]["aviso"]["motivo"], "PDV fechado")
        self.assertEqual(app.get(url).json()["ficha"], {"cliente": "17645"})
        self.assertEqual(app.post(url, json={"tipo": "devolucao", "motivo": "PDV fechado", "notas": ["1"], "valor": 10}).status_code, 201)
        self.assertEqual((avisos.feitos[0]["por"], avisos.feitos[0]["cliente"]), ("maria", "17645"))
        self.assertEqual(app.post(url, json={"tipo": "devolucao", "motivo": "inventado"}).status_code, 422)
        fora = url.replace("/3/", "/4/")
        self.assertEqual((app.get(fora).status_code, app.post(fora, json={"tipo": "problema", "motivo": "Outro"}).status_code), (403, 403))

    def test_historico_respeita_a_operacao_e_o_periodo(self) -> None:
        avisos = FakeAvisos()
        app = _app(PATOS, avisos=avisos)
        corpo = app.get(f"{BASE}/avisos?tipo=devolucao&busca=bar").json()
        self.assertEqual((corpo["total"], corpo["devolucoes"], corpo["clientes"], corpo["avisos"][0]["nome"]), (1, 1, 1, "Bar Exemplo"))
        filiais, filtros = avisos.pedido
        self.assertEqual((filiais, filtros["desde"], filtros["ate"], filtros["tipo"]), ({"3"}, HOJE - timedelta(days=6), HOJE, "devolucao"))
        for ruim, codigo in (("filial=4", 403), ("filial=3,4", 403), ("desde=2026-12-30", 422), ("desde=2025-01-01", 422), ("tipo=x", 422)):
            for rota in ("avisos", "avisos.xlsx"):
                self.assertEqual(app.get(f"{BASE}/{rota}?{ruim}").status_code, codigo, (rota, ruim))
        self.assertEqual(app.get(f"{BASE}/clientes/3/17645/pedidos").json()["avisos"][0]["motivo"], "PDV fechado")
        self.assertEqual(_app({**PATOS, "features": ()}, avisos=avisos).get(f"{BASE}/avisos").status_code, 403)

    def test_historico_em_excel_nao_vira_formula(self) -> None:
        resposta = _app(PATOS, avisos=FakeAvisos()).get(f"{BASE}/avisos.xlsx?desde=2026-12-01&ate=2026-12-29")
        self.assertIn("avisos-2026-12-01-a-2026-12-29.xlsx", resposta.headers["content-disposition"])
        folha = load_workbook(BytesIO(resposta.content)).active
        self.assertEqual((folha["C2"].value, folha["G2"].value, folha["J2"].value, folha["K2"].value), ("Patos", "Devolução", "1, 2", 10.5))
        self.assertEqual((folha["I2"].value, folha["I2"].data_type), ("=1+1", "s"))
        self.assertEqual(load_workbook(BytesIO(avisos_em_excel([]))).active.max_row, 1)

    def test_pedidos_do_cliente_na_rota(self) -> None:
        app = _app(PATOS)
        corpo = app.get(f"{BASE}/clientes/3/17645/pedidos?mapa=99103").json()
        self.assertEqual((corpo["mapa"], [(n["nota"], n["itens"][0]["produto"], n["itens"][0]["total"]) for n in corpo["notas"]]), ("99103", [("1", "503", 10.0)]))
        self.assertEqual(app.get(f"{BASE}/mapas/3/99103").json()["clientes"][0]["notas"][0]["itens"], 1)
        self.assertEqual(app.get(f"{BASE}/clientes/3/17645/pedidos").json()["mapa"], "")
        self.assertEqual(app.get(f"{BASE}/clientes/4/17645/pedidos?mapa=99103").status_code, 403)

    def test_agenda_do_bees_so_para_administrador(self) -> None:
        class Controle:
            def estado(self) -> dict[str, Any]:
                return {"situacao": "ligado"}

            def pedir(self) -> dict[str, Any]:
                return {"situacao": "pedido"}

            def agendar(self, **agenda: Any) -> dict[str, Any]:
                return {"situacao": "ligado", "minutos": agenda["intervalo_minutos"]}

            def vez(self, worker: str) -> bool:
                return worker == "pc"

        corpo = {"ligado": True, "intervalo_minutos": 5, "hora_inicio": "05:00", "hora_fim": "20:00"}
        app = _app(PATOS, controle=Controle())
        self.assertEqual(app.get(f"{BASE}/rotas").json()["bees"]["robo"], {"situacao": "ligado"})
        self.assertEqual(app.post(f"{BASE}/bees/atualizar").json()["robo"]["situacao"], "pedido")
        self.assertEqual(app.put(f"{BASE}/bees/agenda", json=corpo).status_code, 403)
        admin = _app({**PATOS, "is_admin": True}, controle=Controle())
        self.assertEqual(admin.put(f"{BASE}/bees/agenda", json=corpo).json()["robo"]["minutos"], 5)
        self.assertEqual(admin.put(f"{BASE}/bees/agenda", json={**corpo, "intervalo_minutos": 1}).status_code, 422)
        self.assertEqual(app.post("/api/internal/bees/vez", json={"worker": "pc"}).status_code, 401)
        self.assertTrue(app.post("/api/internal/bees/vez", json={"worker": "pc"}, headers={"x-promax-worker-token": "segredo"}).json()["ler"])


class RegistroDaAbaTest(unittest.TestCase):
    def test_usa_o_banco_com_escrita_e_nao_o_de_consulta(self) -> None:
        from bot_api.routes import admin_registry

        criados: list[MonitoramentoService] = []
        original = MonitoramentoService.__init__

        def espiar(service: MonitoramentoService, **k: Any) -> None:
            original(service, **k)
            criados.append(service)

        deps = {
            "settings": SimpleNamespace(reports_database_url="escrita", reports_db_schema="reports", promax_worker_token="t"),
            "dclientes_query_service": SimpleNamespace(database_url="leitura", schema="reports"),
            **{k: (lambda *a, **b: None) for k in ("require_admin_panel_auth", "require_admin_panel_feature", "record_security_event")},
        }
        with patch.object(MonitoramentoService, "__init__", espiar), patch.object(admin_registry, "_payip_cobrancas", lambda d: None), patch.object(admin_registry, "_payip_documentos", lambda d: None):
            admin_registry._register_admin_monitoramento_routes(FastAPI(), deps=deps)
        self.assertEqual(criados[0].database_url, "escrita")


class FichaDoAvisoTest(unittest.TestCase):
    def test_gerente_vendedor_e_telefones_do_cadastro(self) -> None:
        registro = SimpleNamespace(nome_fantasia="GRANJA", razao_social="RAYSSA", telefone="83 99811-6012 | 83 98888-0000", vendedor="3_402", gv="3_1")
        dclientes = SimpleNamespace(search_by_registration=lambda filial, cod_pdv, allowed_sectors=None, allowed_gv_vdes=None: [registro], get_payip_profile_by_registration=lambda *a: SimpleNamespace(endereco="R SOLON", numero="40", bairro="", cidade="PATOS"))
        usuarios = [{"name": "Outro", "roles": ["vendedor"], "sectors": ["4_402"]}, {"name": "Raimundo", "roles": ["vendedor"], "sectors": ["3_402"]}]
        servico = AvisosService(monitoramento=MonitoramentoService(database_url=""), dclientes=dclientes, nomes_gerentes=lambda: {"3_1": "Jonathan"}, usuarios=lambda: usuarios)
        ficha = servico.ficha("3", "12095", hoje=HOJE)
        self.assertEqual((ficha["gerente"], ficha["vendedor"], ficha["setor"], len(ficha["telefones"])), ("Jonathan", "Raimundo", "402", 2))
        self.assertEqual(ficha["endereco"], "R SOLON, 40, PATOS")
        self.assertIsNone(ficha["dias_com_devolucao"])


if __name__ == "__main__":
    unittest.main()
