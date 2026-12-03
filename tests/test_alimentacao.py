from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from bot_api.services.alimentacao_calculo import Ajuste, Parametros, acerto, ler_puxadores, refeicoes_da_pessoa, separar_jornadas
from bot_api.services.alimentacao_espelhos import EspelhosDePonto
from bot_api.services.alimentacao_exportar import planilha_caju
from bot_api.services.alimentacao_service import AlimentacaoService
from bot_api.services.alimentacao_store import MesFechado
from bot_api.services.ponto_espelho import DiaPonto, ler_espelho

LABELS = {"3": "Patos", "4": "Sume"}

ESPELHO_PATOS = """Relatório de Jornada
Por FULANO em 30/11/2026 às 08:53
De 01/11/2026 até 30/11/2026

Colaborador,ANA TESTE
Data,Nome,1ª Entrada,1ª Saída,2ª Entrada,2ª Saída,Crédito,Débito,H. intervalo,Horas normais,Matrícula,Saldo
"Ter, 03/11/2026",ANA TESTE,06:45,13:01,14:01,20:47,05:02,00:00,01:00,08:00,07001,70:49
"Qua, 04/11/2026",ANA TESTE,06:46,13:03,14:03,17:45,03:59,00:00,01:00,08:00,07001,73:48
"Qui, 05/11/2026",ANA TESTE,,,,,00:00,08:00,00:00,00:00,07001,65:48
TOTAIS,,,,,,,,,,,
Colaborador,BRUNO SEM CADASTRO
Data,Nome,1ª Entrada,1ª Saída,2ª Entrada,2ª Saída,3ª Entrada,3ª Saída,4ª Entrada,4ª Saída,H. faltantes,Débito,H. intervalo,Horas normais,Matrícula,Saldo
"Ter, 03/11/2026",BRUNO SEM CADASTRO,06:00,11:00,12:00,15:00,,,,,00:00,00:00,01:00,08:00,7002,00:00
"""


def _dia(texto: str, *batidas: str) -> DiaPonto:
    return DiaPonto(data=date.fromisoformat(texto), batidas=tuple(batidas), credito="", debito="", saldo="")


class EspelhoTests(unittest.TestCase):
    def test_le_blocos_periodo_e_matricula(self) -> None:
        espelho = ler_espelho(ESPELHO_PATOS.encode("utf-8"))
        self.assertEqual((espelho.inicio, espelho.fim), (date(2026, 11, 1), date(2026, 11, 30)))
        self.assertEqual(espelho.competencia, "2026-11")
        self.assertEqual(sorted(espelho.pessoas), ["7001", "7002"])
        ana = espelho.pessoas["7001"]
        self.assertEqual(len(ana.dias), 3)
        self.assertEqual(ana.dias[0].batidas, ("06:45", "13:01", "14:01", "20:47"))
        self.assertEqual(ana.dias[2].batidas, ())
        self.assertEqual(espelho.pessoas["7002"].dias[0].batidas, ("06:00", "11:00", "12:00", "15:00"))

    def test_sem_bloco_de_colaborador_nem_periodo(self) -> None:
        linhas = [l for l in ESPELHO_PATOS.splitlines() if not l.startswith(("Colaborador", "De ", "Por ", "Relat"))]
        espelho = ler_espelho("\n".join(linhas).encode("utf-8"))
        self.assertEqual(espelho.competencia, "2026-11")
        self.assertEqual(espelho.pessoas["7001"].nome, "ANA TESTE")
        self.assertEqual(espelho.pessoas["7002"].dias[0].batidas, ("06:00", "11:00", "12:00", "15:00"))

    def test_aceita_cp1252(self) -> None:
        espelho = ler_espelho(ESPELHO_PATOS.replace("ANA TESTE", "JOÃO").encode("cp1252"))
        self.assertEqual(espelho.pessoas["7001"].nome, "JOÃO")


class CalculoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Parametros()

    def test_puxada_que_vira_a_noite_e_uma_jornada(self) -> None:
        jornadas = separar_jornadas(["21:04", "06:15"])
        self.assertEqual(len(jornadas), 1)
        self.assertEqual(jornadas[0].duracao_min, 9 * 60 + 11)

    def test_volta_depois_de_8h_abre_outra_jornada(self) -> None:
        jornadas = separar_jornadas(["06:00", "11:00", "12:00", "14:00", "22:30", "05:00"])
        self.assertEqual([len(j.batidas) for j in jornadas], [4, 2])

    def test_regras_da_janta(self) -> None:
        dias = [
            _dia("2026-11-03", "06:45", "13:01", "14:01", "20:47"),  # saiu depois do corte
            _dia("2026-11-04", "05:30", "11:00", "12:00", "17:40"),  # 12h10 de jornada
            _dia("2026-11-05", "07:00", "12:00", "13:00", "17:00"),  # só almoço
            _dia("2026-11-06", "07:00", "21:00"),  # sem 2ª saída: só almoço
        ]
        resultado = refeicoes_da_pessoa(dias, matricula="1", parametros=self.p)
        self.assertEqual((resultado.almocos, resultado.jantas), (4, 2))
        self.assertIn("depois do corte", resultado.dias[0].motivo)
        self.assertIn("12h10", resultado.dias[1].motivo)

    def test_puxador_so_janta_e_respeita_periodo(self) -> None:
        p = Parametros(puxadores="9, 8 10/11-30/11")
        dias = [_dia("2026-11-03", "21:00", "06:00"), _dia("2026-11-12", "21:00", "06:00")]
        self.assertEqual(refeicoes_da_pessoa(dias, matricula="9", parametros=p).jantas, 2)
        oito = refeicoes_da_pessoa(dias, matricula="8", parametros=p)
        self.assertEqual((oito.almocos, oito.jantas, oito.puxadas), (1, 1, 1))
        self.assertEqual([x.matricula for x in ler_puxadores("007016; 7404")], ["7016", "7404"])

    def test_acerto_e_ajustes(self) -> None:
        # Mês seguinte: 21 × 22 + ceil(21 × 0,35) × 22 = 462 + 176 = 638.
        normal = acerto(almocos=20, jantas=10, parametros=self.p, ajuste=Ajuste())
        self.assertEqual((normal["custo"], normal["diferenca"], normal["a_receber"]), (660.0, -20.0, 658.0))
        self.assertEqual(acerto(almocos=20, jantas=10, parametros=self.p, ajuste=Ajuste(janta=True))["custo"], 682.0)
        self.assertEqual(acerto(almocos=5, jantas=0, parametros=self.p, ajuste=Ajuste(primeiro_mes=True))["a_receber"], 638.0)
        self.assertEqual(acerto(almocos=0, jantas=0, parametros=self.p, ajuste=Ajuste(ferias=True))["a_receber"], 638.0)
        sai = acerto(almocos=20, jantas=10, parametros=self.p, ajuste=Ajuste(sai_ferias=True))
        self.assertEqual(sai["a_receber"], 20.0)
        self.assertEqual(acerto(almocos=10, jantas=0, parametros=self.p, ajuste=Ajuste(sai_ferias=True))["a_receber"], 0.0)


class _ReportStore:
    def __init__(self, arquivos: list[tuple[str, Path, str]]) -> None:
        self.arquivos = arquivos

    def list_manifests(self, routine, competencia=None):
        return [{"stored_at": enviado, "files": [{"filename": nome, "path": str(caminho)}]} for nome, caminho, enviado in self.arquivos]


class _Store:
    def __init__(self) -> None:
        self.params: dict[str, dict] = {}
        self.ajustes_salvos: dict[tuple[str, int], dict] = {}
        self.fechados: dict[tuple[str, str], dict] = {}

    def parametros(self, filial):
        return self.params.get(filial, {})

    def salvar_parametros(self, filial, dados, *, actor):
        self.params[filial] = dados

    def ajustes(self, competencia, ids):
        return {i: a for (c, i), a in self.ajustes_salvos.items() if c == competencia and i in ids}

    def salvar_ajuste(self, competencia, colaborador_id, marcados, *, actor):
        self.ajustes_salvos[(competencia, int(colaborador_id))] = marcados

    def fechamento(self, competencia, filial):
        dados = self.fechados.get((competencia, filial))
        return {"resultado": json.loads(json.dumps(dados)), "fechado_por": "admin", "fechado_em": "2026-12-01"} if dados else None

    def fechar(self, competencia, filial, resultado, *, actor):
        if (competencia, filial) in self.fechados:
            raise MesFechado("fechado")
        self.fechados[(competencia, filial)] = resultado


class _Cadastro:
    def listar(self, *, filiais=None, busca="", somente_ativos=False):
        return [
            {"id": 1, "filial": "3", "nome": "ANA TESTE", "funcao": "AJUDANTE", "matricula_ponto": "7001", "cpf": "01234567890", "ativo": True, "recebe_alimentacao": True},
            {"id": 2, "filial": "3", "nome": "CARLA FERIAS", "funcao": "MOTORISTA", "matricula_ponto": "7003", "cpf": None, "ativo": True, "recebe_alimentacao": True},
            {"id": 3, "filial": "3", "nome": "DIEGO NAO RECEBE", "funcao": "MOTORISTA", "matricula_ponto": "7004", "cpf": None, "ativo": True, "recebe_alimentacao": False},
        ]


class ServicoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pasta = tempfile.TemporaryDirectory()
        antigo = Path(self.pasta.name) / "a.csv"
        antigo.write_text(ESPELHO_PATOS.replace("20:47", "17:00"), encoding="utf-8")
        novo = Path(self.pasta.name) / "b.csv"
        novo.write_text(ESPELHO_PATOS, encoding="utf-8")
        relatorios = _ReportStore([("Espelho_NOV_PATOS.csv", antigo, "2026-12-01T08:00:00"), ("Espelho_NOV_PATOS.csv", novo, "2026-12-01T09:00:00")])
        self.store = _Store()
        self.servico = AlimentacaoService(self.store, _Cadastro(), EspelhosDePonto(relatorios, LABELS), LABELS)

    def tearDown(self) -> None:
        self.pasta.cleanup()

    def test_conta_quem_recebe_e_aponta_pendencias(self) -> None:
        self.assertEqual(self.servico.competencias(), ["2026-11"])
        resultado = self.servico.calcular("2026-11", "3")
        self.assertEqual(resultado["espelho"]["enviado_em"], "2026-12-01T09:00:00")  # vale o envio mais novo
        nomes = [l["nome"] for l in resultado["linhas"]]
        self.assertEqual(nomes, ["ANA TESTE", "CARLA FERIAS"])
        ana = resultado["linhas"][0]
        self.assertEqual((ana["almocos"], ana["jantas"]), (2, 1))
        self.assertTrue(resultado["linhas"][1]["sem_ponto"])
        self.assertEqual([p["matricula"] for p in resultado["pendencias"]], ["7002"])
        self.assertEqual(self.servico.pendencias()[0]["operacao"], "Patos")

    def test_ajuste_e_mes_fechado_travado(self) -> None:
        self.servico.salvar_ajuste("2026-11", "3", 2, {"ferias": True}, actor="x")
        self.assertEqual(self.servico.calcular("2026-11", "3")["linhas"][1]["a_receber"], 638.0)
        self.servico.fechar("2026-11", "3", actor="admin")
        self.servico.salvar_parametros("3", {"valor_almoco": 30}, actor="x")
        fechado = self.servico.calcular("2026-11", "3")
        self.assertTrue(fechado["fechado"])
        self.assertEqual(fechado["parametros"]["valor_almoco"], 22.0)  # guardou o valor usado
        with self.assertRaises(MesFechado):
            self.servico.salvar_ajuste("2026-11", "3", 1, {"almoco": True}, actor="x")
        with self.assertRaises(MesFechado):
            self.servico.fechar("2026-11", "3", actor="admin")

    def test_pendencia_de_quem_ja_esta_no_cadastro_sem_matricula(self) -> None:
        from bot_api.services.alimentacao_service import _sem_cadastro

        espelho = ler_espelho(ESPELHO_PATOS.encode("utf-8"))
        cadastro = [
            {"id": 9, "nome": "BRUNO SEM CADAS", "codigo_promax": "7002", "funcao": "AJUDANTE", "matricula_ponto": None},  # nome cortado pelo Promax
            {"id": 10, "nome": "OUTRA PESSOA", "codigo_promax": "", "funcao": "AJUDANTE", "matricula_ponto": None},
        ]
        pendencias = _sem_cadastro(espelho.pessoas, {"7001": {}}, cadastro)
        self.assertEqual([(p["matricula"], p["ja_cadastrado"]["id"]) for p in pendencias], [("7002", 9)])
        self.assertNotIn("ja_cadastrado", _sem_cadastro(espelho.pessoas, {"7001": {}}, cadastro[1:])[0])

    def test_sem_espelho_nao_fecha(self) -> None:
        with self.assertRaises(ValueError):
            self.servico.fechar("2026-10", "3", actor="admin")

    def test_planilha_da_caju(self) -> None:
        resultado = self.servico.calcular("2026-11", "3")
        livro = load_workbook(io.BytesIO(planilha_caju([resultado])))
        self.assertEqual(livro.sheetnames, ["Patos"])
        linhas = list(livro["Patos"].iter_rows(values_only=True))
        self.assertEqual(linhas[0], ("Matrícula", "CPF", "Colaborador", "Valor"))
        self.assertEqual(linhas[1][:3], ("7001", "012.345.678-90", "ANA TESTE"))


if __name__ == "__main__":
    unittest.main()
