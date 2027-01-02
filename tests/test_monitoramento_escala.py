import sys
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot_api.routes.admin_monitoramento_escala import create_admin_monitoramento_escala_router
from bot_api.services.monitoramento_escala import CAMPOS, EscalaMudou, escala_em_excel, ler_peso, limpar_linhas, montar_pessoas, nomes_curtos, situacao_do_dia


def linha(**campos: str) -> dict[str, str]:
    return {campo: campos.get(campo, "") for campo in CAMPOS}


def semana() -> dict:
    cadastro = [{"id": i, "nome": n, "funcao": f} for i, n, f in ((1, "CICERO LIMA", "MOTORISTA"), (2, "TULIO DIAS", "MOTORISTA"), (3, "CARLOS ALBERTO MELO", "AJUDANTE"), (4, "CARLOS SOUSA", "MOTORISTA"), (5, "RUAN ALVES", "AJUDANTE"))]
    return {
        "semana": [f"2026-12-{d}" for d in range(28, 32)], "pessoas": montar_pessoas(cadastro, []),
        "carros": [{"placa": p, "ativo": True} for p in ("RLU6B06", "TOT4F19")],
        "ausencias": [{"id": 1, "pessoa": "c5", "tipo": "ferias", "de": "2026-12-29", "ate": "2027-01-10"}],
        "dias": {
            "2026-12-28": {"linhas": [linha(placa="RLU6B06", rota="BARRA", pernoite="OK", peso="=27890-11500-7500", motorista="CÍCERO", ajudante1="CARLOS ALBERTO", ajudante2="*")]},
            "2026-12-29": {"linhas": [linha(placa="TOT4F19", rota="PATOS", pernoite="NOK", motorista="TULIO")]},
        },
    }


class RegrasTest(unittest.TestCase):
    def test_quem_dormiu_fora_nao_esta_livre_no_dia_seguinte(self) -> None:
        dados = semana()
        terca = situacao_do_dia(dados, date(2026, 12, 29))
        # "CARLOS ALBERTO" é o CARLOS A da equipe; o outro Carlos continua livre.
        self.assertEqual(terca["pessoas"], {"c1": "fora", "c2": "escalado", "c3": "fora", "c4": "livre", "c5": "Férias"})
        self.assertEqual(terca["carros"], {"RLU6B06": "fora", "TOT4F19": "escalado"})
        quarta = situacao_do_dia(dados, date(2026, 12, 30))
        self.assertEqual((quarta["pessoas"]["c1"], quarta["carros"]["RLU6B06"]), ("livre", "livre"))

    def test_peso_aceita_a_conta_da_planilha(self) -> None:
        self.assertEqual([ler_peso(x) for x in ("=27890-11500-7500", "8.500", "7,5", "8000 kg", "=2*1.000+3")], [8890, 8500, 7.5, 8000, 2003])
        self.assertEqual([ler_peso(x) for x in ("", "PATOS", "=1+", "=SUM(A1)", "__import__")], [None] * 5)

    def test_nome_curto_so_cresce_quando_repete(self) -> None:
        self.assertEqual(nomes_curtos({1: "JACKSON DA SILVA", 2: "PEDRO LIMA", 3: "PEDRO SOUSA"}), {1: "JACKSON", 2: "PEDRO L", 3: "PEDRO S"})

    def test_ajuste_do_nome_vale_e_diarista_entra(self) -> None:
        pessoas = montar_pessoas([{"id": 1, "nome": "ANTONIO MARCIO", "funcao": "AJUDANTE"}], [(9, 1, "A. MARCIO", "AJUDANTE", True), (10, None, "GLEYDSON", "AJUDANTE", True)])
        self.assertEqual([(p["id"], p["apelido"]) for p in pessoas], [("c1", "A. MARCIO"), ("x10", "GLEYDSON")])

    def test_linhas_em_branco_do_fim_saem_e_as_do_meio_ficam(self) -> None:
        self.assertEqual([l["rota"] for l in limpar_linhas([{"rota": " PATOS  MAIORES "}, {}, {"rota": "EMAS"}, {}, {}])], ["PATOS MAIORES", "", "EMAS"])

    def test_rota_em_vermelho_fica_guardada_e_vai_para_o_excel(self) -> None:
        dados = semana()
        dados["dias"]["2026-12-28"]["linhas"] = limpar_linhas([{"rota": "PATOS", "destaque": "1"}, {"rota": "EMAS"}, {"destaque": "1"}])
        self.assertEqual([l.get("destaque", "") for l in dados["dias"]["2026-12-28"]["linhas"]], ["1", ""])
        folha = load_workbook(BytesIO(escala_em_excel(dados, "Patos")))["Segunda 28-12"]
        self.assertEqual([folha[c].font.color.rgb[-6:] for c in ("B3", "B4")], ["C00000", "000000"])

    def test_excel_tem_um_dia_por_aba_e_a_semana(self) -> None:
        livro = load_workbook(BytesIO(escala_em_excel(semana(), "Patos")))
        self.assertEqual(livro.sheetnames, ["Segunda 28-12", "Terça 29-12", "Semana"])
        self.assertEqual([c.value for c in livro["Segunda 28-12"][3]][:5], ["RLU6B06", "BARRA", "OK", 8890, "CÍCERO"])
        carlos = next(l for l in livro["Semana"].iter_rows(min_row=2, values_only=True) if l[0] == "CARLOS S")
        self.assertEqual(carlos, ("CARLOS S", "Motorista", "Folga", "Folga", 2))

    def test_texto_com_formula_nao_vira_formula(self) -> None:
        dados = semana()
        dados["dias"]["2026-12-28"]["linhas"][0]["rota"] = "=HYPERLINK(1)"
        self.assertEqual(load_workbook(BytesIO(escala_em_excel(dados, "Patos")))["Segunda 28-12"]["B3"].data_type, "s")


class FakeEscala:
    def __init__(self) -> None:
        self.gravado: list = []

    def semana(self, filial: str, dia: date) -> dict:
        return semana()

    def historico(self, filial: str, antes_de: date, semanas: int) -> dict:
        return {}

    def gravar(self, filial, dia, linhas, *, versao, por):
        if versao != 0:
            raise EscalaMudou("Outra pessoa mudou esta escala enquanto você editava.")
        self.gravado.append((filial, dia, linhas, por))
        return {"versao": 1, "por": por, "em": "2026-12-30T08:00:00-03:00"}


class RotasTest(unittest.TestCase):
    def setUp(self) -> None:
        self.contexto = {"username": "ari", "features": ["monitoramento", "monitoramento_escala"], "filiais": ["3"]}
        self.servico = FakeEscala()
        app = FastAPI()
        app.include_router(create_admin_monitoramento_escala_router(service=self.servico, require_admin_panel_auth=lambda **_: self.contexto, require_admin_panel_feature=lambda *_: None))
        self.cliente = TestClient(app)

    def test_grava_so_na_operacao_do_usuario(self) -> None:
        corpo = {"linhas": [{"placa": "RLU6B06"}], "versao": 0}
        self.assertEqual(self.cliente.put("/api/admin/monitoramento/escala/3/2026-12-30", json=corpo).status_code, 200)
        self.assertEqual(self.cliente.put("/api/admin/monitoramento/escala/5/2026-12-30", json=corpo).status_code, 403)
        self.assertEqual(len(self.servico.gravado), 1)

    def test_escala_mudada_por_outra_pessoa_nao_e_sobrescrita(self) -> None:
        self.assertEqual(self.cliente.put("/api/admin/monitoramento/escala/3/2026-12-30", json={"linhas": [], "versao": 4}).status_code, 409)

    def test_sem_a_permissao_so_ve(self) -> None:
        self.contexto["features"] = ["monitoramento"]
        resposta = self.cliente.get("/api/admin/monitoramento/escala", params={"filial": "3", "dia": "2026-12-30"})
        self.assertEqual((resposta.status_code, resposta.json()["pode_montar"]), (200, False))
        self.assertEqual(self.cliente.put("/api/admin/monitoramento/escala/3/2026-12-30", json={"linhas": [], "versao": 0}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
