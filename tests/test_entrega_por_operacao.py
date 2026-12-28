"""As subabas da Entrega mostram e alteram só as operações da pessoa; regra e remuneração passam de um mês para o outro."""
from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock, patch

from bot_api.routes.admin_liga_entrega import create_admin_liga_entrega_router
from bot_api.services import jornada_mapas_indicadores_service as jornada
from bot_api.services.devolucoes_justificativas_service import DevolucoesJustificativasService, devolucao_id
from bot_api.services.devolucoes_operacionais_service import DevolucoesCadastrosService
from bot_api.services.entrega_frota_service import EntregaFrotaService
from bot_api.services.jornada_mapas_justificativas_service import JornadaMapasJustificativasService, jornada_mapa_id
from bot_api.services.liga_entrega_rules_service import DEFAULT_LIGA_RULES, DEFAULT_REMUNERACAO, LigaEntregaRulesService
from bot_api.tests.test_permissoes_painel import ADMIN, cliente, usuario

ROTA = "/api/admin/liga-entrega/"
MES = "2026-12"
CATALOGO = {"setores": [{"filial": "3", "codigo": "301"}, {"filial": "1", "codigo": "101"}], "gerentes": [], "operacoes": [{"codigo": "1", "nome": "SOUSA"}, {"codigo": "3", "nome": "PATOS"}]}


def mapa(filial, numero):
    return {"competencia": MES, "data": "2026-12-01", "filial": filial, "mapa": numero, "placa": f"AAA000{numero}", "motorista": numero, "ajudantes": [], "tem_030805": True, "devolucao_caixas": 1, "pallets": 5, "capacidade_pallets": None}


def devolucao(filial, nota):
    return {"filial": filial, "cliente_cod": "9", "nota": nota, "serie": "1", "data_devolucao": "2026-12-01", "setor": "1", "gv": "1"}


def portaria(filial, numero):
    base = {"Mapa": numero, "Placa": "AAA0001", "DtOper": "01/12/2026"}
    linhas = [{**base, "Fase": "SAIDA CDD", "HrOper": "07:00"}, {**base, "Fase": "ENTRADA CDD", "HrOper": "17:00"}]
    return [{"source_key": filial, "filename": f"03.11.20_{filial}.csv", "payload": linha} for linha in linhas]


class EntregaPorOperacaoTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.frota = EntregaFrotaService(self.pasta / "frota.json")
        self.cadastros = DevolucoesCadastrosService(self.pasta / "cadastros.json")
        self.just_devol = DevolucoesJustificativasService(self.pasta / "jd.json")
        self.just_mapa = JornadaMapasJustificativasService(self.pasta / "jm.json")
        self.linhas = [mapa("PATOS", "1"), mapa("SOUSA", "2")]
        self.devols = [devolucao("PATOS", "10"), devolucao("SOUSA", "20")]
        self.sql, self.snapshot = MagicMock(), MagicMock()
        self.sql.rows_for_routine.side_effect = lambda *, routine, **_: (
            [*portaria("PATOS", "1"), *portaria("SOUSA", "2"), *portaria("SOUSA", "3")] if routine == "031120_BOT"
            else [{"source_key": op, "filename": f"mapas_{op}.csv", "payload": {"Mapa": n, "Cidade": op}} for op, n in (("PATOS", "1"), ("SOUSA", "2"))]
        )
        self.sql.fetch_rows.side_effect = lambda **_: [{"Puxada": p, "Base": "0649", "Ano": "2026", "Mes": "12", "Valor Mes": "80,0"} for p in ("00747530", "00487570")]
        base = {"entregas_hl": 10, "entregas_pdvs": 2, "entregas_nfs": 3}
        self.snapshot.get_latest.return_value = ("x", {"competencia": MES, "devolucoes_auxiliares": self.devols, "operacao": {"entregas_hl": 30, "filiais": {"PATOS": base, "SOUSA": {**base, "entregas_hl": 20}}}})
        for alvo, retorno in (
            ("bot_api.routes.admin_liga_entrega.list_dsetores_catalog", deepcopy(CATALOGO)),
            ("bot_api.services.jornada_mapas_indicadores_service.JornadaMapasIndicadoresService._base_pronta", (self.linhas, [])),
            ("bot_api.services.liga_entrega_dashboard_service.equipe_da_liga", ({"1": ("Ana", "PATOS"), "1000002": ("Beto", "SOUSA")}, {})),
        ):
            remendo = patch(alvo, return_value=retorno)
            remendo.start()
            self.addCleanup(remendo.stop)

    def ver(self, contexto):
        return cliente(
            create_admin_liga_entrega_router, contexto, entrega_frota_service=self.frota, devolucoes_cadastros_service=self.cadastros, devolucoes_justificativas_service=self.just_devol,
            jornada_mapas_justificativas_service=self.just_mapa, liga_entrega_snapshot_store=self.snapshot, liga_entrega_raw_sql_import_service=self.sql, liga_entrega_report_store=MagicMock(),
        )

    def ler(self, contexto, rota):
        resposta = self.ver(contexto).get(ROTA + rota)
        self.assertEqual(resposta.status_code, 200, resposta.text)
        return resposta.json()

    patos = usuario("entrega", filiais=("3",))

    def test_leituras_so_da_propria_operacao(self):
        filiais = lambda itens: sorted(str(item["filial"]).upper() for item in itens)
        for contexto, esperado in ((ADMIN, ["PATOS", "SOUSA"]), (self.patos, ["PATOS"]), (usuario("entrega", filiais=()), [])):
            quantos = len(esperado)
            tabela = self.ler(contexto, f"indicadores/jornada-mapas?competencia={MES}")
            self.assertEqual((filiais(tabela["rows"]), tabela["summary"]["mapas"], tabela["summary"]["devolucao_caixas"]), (esperado, quantos, quantos))
            self.assertEqual([aviso.split()[0] for aviso in tabela["ocupacao_avisos"]], [str(quantos)] if quantos else [])
            bi = self.ler(contexto, f"indicadores?competencia={MES}")
            self.assertEqual((filiais(bi["branches"]), bi["summary"]["branches"]), (esperado, quantos))
            mensal = self.ler(contexto, f"mapas-mensais?competencia={MES}")
            self.assertEqual((filiais(mensal["rows"]), mensal["summary"]["mapas"], mensal["summary"]["cidades"]), (esperado, quantos, quantos))
            devols = self.ler(contexto, f"devolucoes?competencia={MES}")
            self.assertEqual((filiais(devols["rows"]), sorted(devols["bases_entrega"]["filiais"])), (esperado, esperado))
            if not quantos:
                for payload in (tabela, bi, mensal):
                    self.assertIn("sem operação marcada", payload["warnings"][0])
        self.assertEqual(self.ler(self.patos, f"devolucoes?competencia={MES}")["bases_entrega"]["geral"], {"entregas_hl": 10, "entregas_pdvs": 2, "entregas_nfs": 3})
        # O que uma pessoa vê não pode sobrar no cache das outras.
        self.assertEqual(len(self.linhas), 2)

    def test_fechamento_refaz_a_soma_do_dia(self):
        geral, meu = (self.ler(contexto, f"mapas-operacionais?competencia={MES}") for contexto in (ADMIN, self.patos))
        self.assertEqual((geral["summary"]["mapas"], meu["summary"]["mapas"], meu["days"][0]["summary"]["mapas"], meu["summary"]["dias"]), (3, 1, 1, 1))
        self.assertEqual({item["filial"] for item in meu["days"][0]["maps"]}, {"PATOS"})

    def test_acompanhamento_nao_acha_gente_de_outra_operacao(self):
        self.assertEqual(self.ler(ADMIN, f"acompanhamento?competencia={MES}&colaborador=Beto")["total_encontrados"], 1)
        self.assertEqual(self.ler(self.patos, f"acompanhamento?competencia={MES}&colaborador=Beto")["total_encontrados"], 0)
        self.assertEqual(self.ler(self.patos, f"acompanhamento?competencia={MES}&colaborador=Ana")["total_encontrados"], 1)

    def test_justificativas_de_outra_operacao(self):
        corpo = {"competencia": MES, "texto": "motivo"}
        def salvar(contexto, linha, tipo):
            if tipo == "mapa":
                return self.ver(contexto).put(ROTA + f"indicadores/jornada-mapas/{jornada_mapa_id(linha)}/justificativa", json=corpo).status_code
            return self.ver(contexto).put(ROTA + f"devolucoes/justificativas/{devolucao_id(linha)}", json=corpo).status_code
        for tipo, (minha, alheia), recusa in (("mapa", self.linhas, 404), ("devolucao", self.devols, 403)):
            self.assertEqual((salvar(self.patos, minha, tipo), salvar(self.patos, alheia, tipo), salvar(ADMIN, alheia, tipo)), (200, recusa, 200), tipo)
            # Já justificada por outra pessoa: também não pode ser reescrita por quem é de fora.
            self.assertEqual(salvar(self.patos, alheia, tipo), 403, tipo)
        lista = lambda contexto: self.ler(contexto, "devolucoes/justificativas")
        self.assertEqual((lista(ADMIN)["total"], lista(self.patos)["total"], lista(self.patos)["items"][0]["devolucao"]["filial"]), (2, 1, "PATOS"))

    def test_caminhoes_e_metas_das_outras_operacoes_continuam_salvos(self):
        caminhao = lambda filial, placa, capacidade=10: {"filial": filial, "placa": placa, "capacidade_pallets": capacidade}
        self.frota.replace({"caminhoes": [caminhao("SOUSA", "AAA1111"), caminhao("PATOS", "BBB2222"), caminhao("PATOS", "CCC3333")], "metas": [{"filial": "SOUSA", "ocupacao_meta_pct": 80}]})
        visto = self.ler(self.patos, "frota")
        self.assertEqual(([item["placa"] for item in visto["caminhoes"]], visto["metas"], visto["operacoes"]), (["BBB2222", "CCC3333"], [], ["PATOS"]))
        salvo = self.ver(self.patos).put(ROTA + "frota", json={"caminhoes": [caminhao("PATOS", "BBB2222", 12)], "metas": [{"filial": "PATOS", "ocupacao_meta_pct": 90}]})
        self.assertEqual((salvo.status_code, [item["placa"] for item in salvo.json()["caminhoes"]]), (200, ["BBB2222"]))
        self.assertEqual({(item["placa"], item["capacidade_pallets"]) for item in self.frota.list()["caminhoes"]}, {("AAA1111", 10), ("BBB2222", 12)})
        self.assertEqual([item["filial"] for item in self.frota.list()["metas"]], ["PATOS", "SOUSA"])
        for corpo in ({"caminhoes": [caminhao("SOUSA", "AAA1111", 99)]}, {"metas": [{"filial": "SOUSA", "ocupacao_meta_pct": 1}]}):
            self.assertEqual(self.ver(self.patos).put(ROTA + "frota", json=corpo).status_code, 403)
        self.assertEqual(self.ver(ADMIN).put(ROTA + "frota", json={"caminhoes": [], "metas": []}).json()["caminhoes"], [])

    def test_nomes_de_setor_e_gerente(self):
        nome = lambda filial, codigo, texto: {"filial": filial, "codigo": codigo, "nome": texto}
        self.cadastros.replace({"setores": [nome("", "1", "Geral"), nome("1", "101", "Sousa A"), nome("3", "301", "Patos A")], "gerentes": [nome("SOUSA", "4", "Zé")]})
        visto = self.ler(self.patos, "devolucoes/cadastros")
        self.assertEqual(([item["nome"] for item in visto["setores"]], visto["gerentes"], [item["codigo"] for item in visto["catalogo"]["setores"]], [item["nome"] for item in visto["catalogo"]["operacoes"]]), (["Patos A"], [], ["301"], ["PATOS"]))
        self.assertEqual(self.ler(self.patos, f"devolucoes?competencia={MES}")["rows"][0]["setor_nome"], "Geral")
        salvar = lambda item: self.ver(self.patos).put(ROTA + "devolucoes/cadastros", json={"setores": [item], "gerentes": []}).status_code
        self.assertEqual((salvar(nome("3", "301", "Patos B")), salvar(nome("1", "101", "X")), salvar(nome("", "1", "X"))), (200, 403, 403))
        self.assertEqual({item["nome"] for item in self.cadastros.list()["setores"]}, {"Geral", "Sousa A", "Patos B"})
        self.assertEqual(self.cadastros.list()["gerentes"][0]["nome"], "Zé")


class ViradaDoMesTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.arquivo = Path(pasta.name) / "regras.json"
        self.servico = LigaEntregaRulesService(self.arquivo)

    def regra(self, mes, operacao, devol):
        regras = deepcopy(DEFAULT_LIGA_RULES)
        regras["metas"]["devol"] = devol
        self.servico.set_rules(competencia=mes, operation=operacao, payload=regras)

    def valores(self, mes, operacao, valor, pessoas=None):
        remuneracao = deepcopy(DEFAULT_REMUNERACAO)
        remuneracao["motorista"]["nivel_1"] = valor
        self.servico.set_remuneracao(competencia=mes, operation=operacao, payload=remuneracao, pessoas=pessoas)

    def test_regras_passam_por_operacao_e_nao_mexem_no_passado(self):
        self.regra("2026-10", "PATOS", 2)
        self.regra("2026-12", "PATOS", 3)
        self.regra("2026-10", "SUME", 4)
        devol = lambda mes, op: self.servico.all_rules(competencia=mes)[op]["metas"]["devol"]
        self.assertEqual([devol(mes, "PATOS") for mes in ("2026-09", "2026-10", "2026-11", "2026-12", "2027-01", "2027-06")], [1.4, 2, 1.4, 3, 3, 3])
        self.assertEqual((devol("2027-01", "SUME"), devol("2027-01", "SOUSA")), (4, 1.4))
        self.assertEqual({op: mes for op, mes in self.servico.origem_das_regras(competencia="2027-01").items() if mes}, {"PATOS": "2026-12", "SUME": "2026-10"})
        self.regra("2027-02", "PATOS", 5)
        self.assertEqual([devol(mes, "PATOS") for mes in ("2027-01", "2027-02", "2027-03")], [3, 5, 5])

    def test_remuneracao_e_niveis_passam(self):
        self.valores("2026-11", "", 10, {"1": {"nivel": 2}, "2": {"nivel": 3}})
        self.valores("2026-12", "PATOS", 20, {"1": {"nivel": 3}})
        nivel_1 = lambda mes, op: self.servico.remuneracao_for(competencia=mes, operation=op)["motorista"]["nivel_1"]
        self.assertEqual((nivel_1("2027-01", "PATOS"), nivel_1("2027-01", "SUME"), nivel_1("2026-12", "SUME"), nivel_1("2026-11", "PATOS")), (20, 10, 0, 10))
        self.assertEqual((self.servico.origem_da_remuneracao(competencia="2027-01", operation="PATOS"), self.servico.origem_da_remuneracao(competencia="2027-01", operation="SUME")), ("2026-12", "2026-11"))
        niveis = lambda mes: {cod: dados["nivel"] for cod, dados in self.servico.remuneracao_pessoas_for(competencia=mes).items()}
        self.assertEqual((niveis("2026-12"), niveis("2027-01")), ({"1": 3}, {"1": 3, "2": 3}))
        # Salvar janeiro de uma operação não apaga os níveis das outras.
        self.valores("2027-01", "PATOS", 30, {"1": {"nivel": 1}})
        self.assertEqual((niveis("2027-01"), niveis("2027-02"), nivel_1("2027-02", "PATOS")), ({"1": 1, "2": 3}, {"1": 1, "2": 3}, 30))

    def test_arquivo_vazio_ou_antigo_continua_no_padrao(self):
        self.assertEqual(self.servico.all_rules(competencia="2027-01")["PATOS"], DEFAULT_LIGA_RULES)
        self.arquivo.write_text(json.dumps({"competencias": {"2026-12": None}, "remuneracao": {}}), encoding="utf-8")
        self.assertEqual(self.servico.all_rules(competencia="2027-01")["PATOS"], DEFAULT_LIGA_RULES)
        self.assertEqual((self.servico.remuneracao_for(competencia="2027-01"), self.servico.remuneracao_pessoas_for(competencia="2027-01")), (DEFAULT_REMUNERACAO, {}))


if __name__ == "__main__":
    unittest.main()
