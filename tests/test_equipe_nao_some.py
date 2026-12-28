"""Servidor, banco ou relatório com problema não pode tirar ninguém da equipe da Liga."""
from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock

from psycopg.rows import dict_row

from bot_api.db import get_connection_pool
from bot_api.services import liga_entrega_dashboard_service as liga
from bot_api.services import liga_entrega_roster
from bot_api.services.arquivo_json import ArquivoIlegivel
from bot_api.services.colaboradores_import_service import ColaboradoresPromaxImportService, importar_arquivos
from bot_api.services.colaboradores_service import ColaboradoresService
from bot_api.services.entrega_frota_service import EntregaFrotaService
from bot_api.services.liga_entrega_dashboard_snapshot_store import LigaEntregaDashboardSnapshotStore, SnapshotIndisponivel
from bot_api.services.liga_entrega_expurgo_service import LigaEntregaExpurgoService
from bot_api.services.liga_entrega_rules_service import DEFAULT_LIGA_RULES, LigaEntregaRulesService
from bot_api.services.liga_entrega_status_service import LigaEntregaStatusService

MES = "2026-12"
CADASTRO = [
    {"filial": filial, "codigo_promax": str(codigo), "nome": f"PESSOA {filial}{codigo}", "funcao": funcao, "ativo": True}
    for filial in "12345678" for codigo, funcao in ((1, "MOTORISTA"), (2, "AJUDANTE"))
]


def fora_do_ar():
    raise RuntimeError("banco fora")


class EquipeDaLigaTest(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.status = LigaEntregaStatusService(Path(pasta.name) / "status.json")
        self.addCleanup(liga_entrega_roster.definir_fonte, None)

    def equipe(self, fonte, mes=MES):
        """Como se o painel tivesse acabado de reiniciar com esta fonte."""
        liga_entrega_roster.definir_fonte(fonte)
        motoristas, ajudantes = liga.equipe_da_liga(mes, self.status)
        return set(motoristas) | set(ajudantes)

    def test_banco_fora_mantem_a_equipe_gravada(self):
        inteira = self.equipe(lambda: CADASTRO)
        gravada = self.status.roster(MES)
        for fonte in (fora_do_ar, lambda: []):
            self.assertEqual(self.equipe(fonte), inteira)
            self.assertEqual(self.status.roster(MES), gravada)
            # Mês novo, aberto com o banco fora: usa a do mês anterior e não grava nada.
            self.assertEqual(self.equipe(fonte, "2027-01"), inteira)
            self.assertEqual(self.status.roster("2027-01"), {})

    def test_queda_com_o_painel_ligado_mantem_a_ultima_equipe(self):
        linhas = [CADASTRO]
        def fonte():
            return linhas[0] if linhas[0] is not None else fora_do_ar()
        inteira = self.equipe(fonte)
        linhas[0] = None
        liga_entrega_roster.esquecer()
        self.assertEqual({codigo for pessoas in liga.equipe_da_liga() for codigo in pessoas}, inteira)
        linhas[0] = CADASTRO[:4]
        liga_entrega_roster.esquecer()
        self.assertEqual(len({codigo for pessoas in liga.equipe_da_liga(MES, self.status) for codigo in pessoas}), 4)

    def test_expurgo_salvo_com_o_cadastro_fora_nao_troca_a_equipe_do_snapshot(self):
        payload = {"competencia": MES, "summary": {}, "rotas": [], "devolucoes_auxiliares": [], "equipe": [{"cod": "5000020", "nome": "BETO", "filial": "GUARABIRA", "funcao": "MOTORISTA", "status": "ativo"}]}
        store, expurgos = MagicMock(), MagicMock()
        store.get_latest.return_value = (MES, payload)
        expurgos.list_expurgos.return_value = {"items": []}
        liga_entrega_roster.definir_fonte(fora_do_ar)
        for status in (None, self.status):
            self.assertTrue(liga.refresh_snapshot_from_sql(store, expurgos, MES, status_service=status))
            self.assertEqual([item["nome"] for item in store.put.call_args.kwargs["payload"]["equipe"]], ["BETO"])

    def test_painel_avisa_que_o_banco_nao_respondeu(self):
        store = LigaEntregaDashboardSnapshotStore(database_url="postgresql://x@127.0.0.1:1/x", connect_timeout_seconds=1)
        with self.assertRaises(SnapshotIndisponivel):
            store.get_latest(competencia=MES, period="atual")
        liga_entrega_roster.definir_fonte(lambda: CADASTRO)
        dashboard = liga.LigaEntregaDashboardService(report_store=MagicMock(), expurgo_service=MagicMock(), snapshot_store=store).build_dashboard(competencia=MES)
        self.assertEqual((dashboard["ok"], dashboard["indisponivel"]), (False, True))


class ArquivoIlegivelTest(unittest.TestCase):
    def test_nao_grava_por_cima_do_que_nao_conseguiu_ler(self):
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / "dados.json"
            gravacoes = (
                lambda: LigaEntregaStatusService(arquivo).set_status(competencia=MES, cod="1", status="ferias"),
                lambda: LigaEntregaRulesService(arquivo).set_rules(competencia=MES, operation="PATOS", payload=DEFAULT_LIGA_RULES),
                lambda: EntregaFrotaService(arquivo).replace({"caminhoes": [], "metas": []}),
                lambda: LigaEntregaExpurgoService(arquivo).upsert_expurgo({"tipo": "km", "escopo": "individual", "competencia": MES, "filial": "PATOS", "data": "2026-12-01", "mapa": "1"}),
            )
            for gravar in gravacoes:
                arquivo.write_text('{"items": {"2026-12": {"7": "fer', encoding="utf-8")
                with self.assertRaises(ArquivoIlegivel):
                    gravar()
                self.assertIn('"7": "fer', arquivo.read_text(encoding="utf-8"))
                arquivo.unlink()
                gravar()  # sem arquivo é instalação nova: grava normalmente
                self.assertTrue(arquivo.exists())
                arquivo.unlink()


def lista(codigos, *, status="ATIVO", cabecalho="Codigo;Nome;Habilitacao;CPF;Status") -> bytes:
    return "\n".join([cabecalho, *(f"{codigo};PESSOA {codigo};X;;{status}" for codigo in codigos)]).encode()


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "precisa de TEST_DATABASE_URL")
class ListaDoPromaxTest(unittest.TestCase):
    def setUp(self):
        self.servico = ColaboradoresService(os.environ["TEST_DATABASE_URL"], f"teste_{uuid.uuid4().hex[:8]}")
        self.importar({"Motoristas_PATOS.csv": lista(range(1, 11)), "Motoristas_SOUSA.csv": lista(range(1, 11))})

    def importar(self, arquivos, **opcoes):
        return importar_arquivos(self.servico, arquivos, rotulos={"1": "Sousa", "3": "Patos"}, **opcoes)

    def ativos(self, filial="3"):
        na_liga = {item["codigo_promax"] for item in self.servico.listar_para_liga() if item["filial"] == filial}
        self.assertEqual(na_liga, {item["codigo_promax"] for item in self.servico.listar(filiais=[filial], somente_ativos=True)} & na_liga)
        return len(na_liga)

    def test_lista_com_problema_nao_derruba_ninguem(self):
        ruins = {
            "cortada": lista([1, 2]), "sem ativos": lista(range(1, 11), status="INATIVO"), "status em branco": lista(range(1, 11), status=""),
            "sem status": lista(range(1, 11), cabecalho="Codigo;Nome;Habilitacao;CPF;Outra"), "outra operação": lista(range(50, 60)), "só cabeçalho": lista([]),
        }
        for nome, conteudo in ruins.items():
            with self.subTest(nome), self.assertRaisesRegex(ValueError, "lista anterior foi preservada"):
                self.importar({"Motoristas_PATOS.csv": conteudo})
            self.assertEqual(self.ativos(), 10, nome)

    def test_cartao_da_aba_relatorios_mostra_a_base_real(self):
        def cartao(servico, tipo="MOTORISTA"):
            return ColaboradoresPromaxImportService(service=servico, dataset_name="x", label="x", tipo=tipo, rotulos=lambda: {"1": "Sousa", "3": "Patos", "4": "Sumé"}).latest_status()
        status = cartao(self.servico)
        self.assertEqual((status["ativos"], [(item["nome"], item["ativos"]) for item in status["operacoes"]], status["sem_lista"]), (20, [("Sousa", 10), ("Patos", 10)], ["Sumé"]))
        self.assertIsNone(cartao(self.servico, "AJUDANTE"))
        self.assertEqual(cartao(ColaboradoresService("", "x")), {"indisponivel": True})

    def test_conexao_usada_por_outra_tela_nao_troca_dado_por_nome_de_coluna(self):
        """A tela de usuários e várias consultas pedem linhas em dicionário na conexão compartilhada."""
        pool = get_connection_pool(self.servico.database_url, connect_timeout_seconds=self.servico.connect_timeout_seconds)
        def sujar():
            with pool.connection() as conexao:
                conexao.row_factory = dict_row
        liga_entrega_roster.definir_fonte(self.servico.listar_para_liga)
        self.addCleanup(liga_entrega_roster.definir_fonte, None)
        sujar()
        self.assertEqual(self.ativos(), 10)
        sujar()
        self.assertEqual(sum(map(len, liga_entrega_roster.do_cadastro())), 20)
        sujar()
        self.importar({"Motoristas_PATOS.csv": lista(range(1, 12))})
        self.assertEqual(self.ativos(), 11)

    def test_operacao_com_problema_nao_impede_as_outras(self):
        with self.assertRaisesRegex(ValueError, "Motoristas_PATOS.csv.*Os outros 1 arquivo"):
            self.importar({"Motoristas_PATOS.csv": lista([1]), "Motoristas_SOUSA.csv": lista(range(1, 13))})
        self.assertEqual((self.ativos("3"), self.ativos("1")), (10, 12))

    def test_mudanca_normal_e_importacao_pela_tela_passam(self):
        self.importar({"Motoristas_PATOS.csv": lista(range(4, 13))})
        self.assertEqual(self.ativos(), 9)
        self.importar({"Motoristas_PATOS.csv": lista([4, 5])}, aceitar_queda=True)
        self.assertEqual(self.ativos(), 2)
        with self.assertRaises(ValueError):
            self.importar({"Motoristas_PATOS.csv": lista([4, 5], status="INATIVO")}, aceitar_queda=True)


if __name__ == "__main__":
    unittest.main()
