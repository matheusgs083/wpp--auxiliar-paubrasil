from __future__ import annotations

import io
import os
import unittest
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pypdf import PdfReader

from bot_api.routes.admin_diaristas import create_admin_diaristas_router
from bot_api.services.diaristas_pdf import recibos_pdf, valor_por_extenso
from bot_api.services.diaristas_service import DiaristasService

BANCO = os.getenv("TEST_DATABASE_URL", "")
ADMIN = {"is_admin": True, "username": "chefe"}
PATOS = {"is_admin": False, "username": "patos", "filiais": ["3"], "features": ["entrega"]}


class Recibo(unittest.TestCase):
    def test_valor_por_extenso(self) -> None:
        esperado = {
            80: "OITENTA REAIS", 100: "CEM REAIS", 1: "UM REAL", 121: "CENTO E VINTE E UM REAIS", "85.50": "OITENTA E CINCO REAIS E CINQUENTA CENTAVOS",
            1000: "MIL REAIS", 1250: "MIL E DUZENTOS E CINQUENTA REAIS", 0: "ZERO REAIS", "0.01": "UM CENTAVO", 2100: "DOIS MIL E CEM REAIS",
        }
        self.assertEqual({valor: valor_por_extenso(valor) for valor in esperado}, esperado)

    def test_dois_recibos_por_folha(self) -> None:
        itens = [{"nome": f"José da Silva {n}", "valor": 80, "data": "2026-12-28", "setor": "301", "conta": "4110706"} for n in range(3)]
        paginas = PdfReader(io.BytesIO(recibos_pdf(itens, cidade="PATOS", uf="PB"))).pages
        self.assertEqual([pagina.extract_text().count("RECIBO PAGAMENTO DE CHAPA") for pagina in paginas], [2, 1])
        texto = paginas[0].extract_text()
        for trecho in ("R$80,00 (OITENTA REAIS)", "PATOS (PB), 28/12/2026", "JOSÉ DA SILVA 0", "SETOR: 301", "Conta: 4110706"):
            self.assertIn(trecho, texto)


@unittest.skipUnless(BANCO, "defina TEST_DATABASE_URL para testar com o Postgres")
class Diaristas(unittest.TestCase):
    def setUp(self) -> None:
        self.contexto: dict[str, Any] = dict(ADMIN)
        self.acoes: list[str] = []

        def exigir(contexto: dict[str, Any], recurso: str) -> None:
            if not contexto.get("is_admin") and recurso not in contexto.get("features", ()):
                raise HTTPException(status_code=403)

        self.schema = f"teste_{uuid.uuid4().hex[:10]}"
        self.service = DiaristasService(BANCO, self.schema)
        app = FastAPI()
        app.include_router(create_admin_diaristas_router(
            service=self.service, require_admin_panel_auth=lambda **k: self.contexto, require_admin_panel_feature=exigir,
            record_admin_panel_action=lambda **k: self.acoes.append(k["action"]),
        ))
        self.http = TestClient(app)

    def tearDown(self) -> None:
        with self.service._cursor() as cur:
            cur.execute(f"DROP SCHEMA {self.schema} CASCADE")

    def ver(self, filial: str = "3", mes: str = "2026-12") -> dict[str, Any]:
        resposta = self.http.get(f"/api/admin/diaristas?filial={filial}&competencia={mes}")
        self.assertEqual(resposta.status_code, 200, resposta.text)
        return resposta.json()

    def lancar(self, *nomes: str, filial: str = "3", data: str = "2026-12-28", funcao: str = "ajudante", **extra: Any) -> Any:
        return self.http.post("/api/admin/diaristas/lancamentos", json={
            "filial": filial, "data": data, "setor": "201", "conta": "4110704", "pessoas": [{"nome": nome, "funcao_id": funcao} for nome in nomes], **extra,
        })

    def test_lanca_com_o_valor_da_configuracao(self) -> None:
        self.assertEqual(self.lancar("  Ana   Lima ", "", "Beto").json()["lancados"], 2)
        dados = self.ver()
        self.assertEqual([(l["nome"], l["funcao"], l["valor"], l["data"]) for l in dados["lancamentos"]], [("Ana Lima", "Ajudante", 80.0, "2026-12-28"), ("Beto", "Ajudante", 80.0, "2026-12-28")])
        self.assertEqual([p["nome"] for p in dados["pessoas"]], ["Ana Lima", "Beto"])
        self.assertEqual(self.ver(mes="2026-11")["lancamentos"], [])
        self.assertEqual(self.lancar("").status_code, 422)
        self.assertEqual(self.lancar("Ana", funcao="nao-existe").status_code, 422)

    def test_virada_do_ano(self) -> None:
        self.lancar("Ana", data="2026-12-31")
        self.lancar("Ana", data="2027-01-01")
        self.assertEqual([len(self.ver(mes=mes)["lancamentos"]) for mes in ("2026-12", "2027-01")], [1, 1])

    def test_pessoa_repetida_no_dia_pede_confirmacao(self) -> None:
        self.lancar("Ana Lima")
        repetido = self.lancar("ANA LIMA", "Beto")
        self.assertEqual((repetido.status_code, repetido.json()["detail"]), (409, "Já tem diária nesta data: Ana Lima."))
        self.assertEqual(len(self.ver()["lancamentos"]), 1, "nada pode ter sido gravado")
        self.assertEqual(self.lancar("ANA LIMA", "Beto", confirmar_repetidos=True).status_code, 200)
        self.assertEqual(self.lancar("Ana Lima", data="2026-12-29").status_code, 200)

    def test_nome_sem_acento_tambem_conta_como_repetido(self) -> None:
        self.assertEqual(self.lancar("José Conceição").status_code, 200)
        self.assertEqual(self.lancar("jose conceicao").status_code, 409)

    def cadastrar(self, nome: str, telefone: str = "", funcao_id: str = "", filial: str = "3") -> Any:
        return self.http.post("/api/admin/diaristas/pessoas", json={"filial": filial, "nome": nome, "telefone": telefone, "funcao_id": funcao_id})

    def test_cadastro_guarda_contato_e_funcao(self) -> None:
        ana = self.cadastrar("  José   da Silva ", "+55 (83) 99999-1234", "motorista").json()["pessoa"]
        self.assertEqual((ana["nome"], ana["telefone"], ana["funcao_id"], ana["diarias"]), ("José da Silva", "83999991234", "motorista", 0))
        self.assertEqual(self.cadastrar("Fixo", "083 3421-1234").json()["pessoa"]["telefone"], "8334211234")
        self.assertEqual(self.cadastrar("Beto", "9999-1234").status_code, 422)
        self.assertEqual(self.cadastrar("Beto", "", "nao-existe").status_code, 422)
        self.assertEqual(self.cadastrar("jose da silva").status_code, 409)
        self.assertEqual(self.cadastrar("José da Silva", filial="5").status_code, 200, "cada operação tem o seu cadastro")

    def test_observacao_fica_no_cadastro_e_a_tabela_antiga_ganha_a_coluna(self) -> None:
        pessoa = self.cadastrar("Ana").json()["pessoa"]
        self.assertEqual(pessoa["observacao"], "")
        with self.service._cursor() as cur:
            cur.execute(f"ALTER TABLE {self.schema}.diaristas_pessoas DROP COLUMN observacao")
        self.service._tabelas_ok = False
        url = f"/api/admin/diaristas/pessoas/{pessoa['id']}"
        self.assertEqual(self.http.put(url, json={"nome": "Ana", "observacao": " Só de manhã.\nTem CNH D. "}).json()["pessoa"]["observacao"], "Só de manhã.\nTem CNH D.")
        self.assertEqual(self.ver()["pessoas"][0]["observacao"], "Só de manhã.\nTem CNH D.")
        self.assertEqual(self.http.put(url, json={"nome": "Ana", "observacao": "x" * 501}).status_code, 422)

    def test_lancar_usa_o_nome_do_cadastro_e_poe_os_novos_la(self) -> None:
        self.cadastrar("José da Silva", "83999991234")
        self.assertEqual(self.lancar("jose da silva", "Beto").json(), {"ok": True, "lancados": 2, "novos_no_cadastro": 1})
        dados = self.ver()
        self.assertEqual([item["nome"] for item in dados["lancamentos"]], ["José da Silva", "Beto"])
        self.assertEqual([(p["nome"], p["telefone"], p["funcao_id"], p["diarias"]) for p in dados["pessoas"]], [("Beto", "", "ajudante", 1), ("José da Silva", "83999991234", "", 1)])

    def test_corrigir_o_nome_mantem_a_pessoa_e_o_recibo_antigo(self) -> None:
        self.lancar("Jose Sliva")
        pessoa = self.ver()["pessoas"][0]
        nova = self.http.put(f"/api/admin/diaristas/pessoas/{pessoa['id']}", json={"nome": "José Silva", "telefone": "83999991234"}).json()["pessoa"]
        self.assertEqual((nova["nome"], nova["diarias"], nova["ultima"]), ("José Silva", 1, "2026-12-28"))
        self.assertEqual(self.ver()["lancamentos"][0]["nome"], "Jose Sliva")
        self.assertEqual(self.lancar("José Silva").status_code, 409)

    def test_sair_do_cadastro_nao_apaga_diaria_e_voltar_liga_de_novo(self) -> None:
        self.lancar("Ana")
        url = f"/api/admin/diaristas/pessoas/{self.ver()['pessoas'][0]['id']}"
        self.contexto = {**PATOS, "filiais": ["5"]}
        self.assertEqual((self.http.delete(url).status_code, self.http.put(url, json={"nome": "X"}).status_code, self.cadastrar("Y").status_code), (404, 404, 403))
        self.contexto = dict(PATOS)
        self.assertEqual(self.http.delete(url).status_code, 200)
        self.assertEqual((self.ver()["pessoas"], len(self.ver()["lancamentos"])), ([], 1))
        self.assertEqual(self.lancar("ana").status_code, 409)
        self.assertEqual(self.cadastrar("Ana").json()["pessoa"]["diarias"], 1)

    def test_banco_da_versao_sem_cadastro_e_atualizado_sozinho(self) -> None:
        self.lancar("Ana")
        self.lancar("Beto", filial="5")
        with self.service._cursor() as cur:
            cur.execute(f"ALTER TABLE {self.schema}.diaristas_lancamentos DROP COLUMN pessoa_id")
            cur.execute(f"DROP TABLE {self.schema}.diaristas_pessoas")
        self.service._tabelas_ok = False
        self.assertEqual([[(p["nome"], p["diarias"]) for p in self.ver(f)["pessoas"]] for f in ("3", "5")], [[("Ana", 1)], [("Beto", 1)]])

    def test_metas_por_mes(self) -> None:
        def salvar(mes: str, diarias: float, filial: str = "3") -> int:
            return self.http.put("/api/admin/diaristas/metas", json={"filial": filial, "competencia": mes, "limite_diarias": diarias, "limite_alimentacao": 500}).status_code

        self.assertEqual(self.ver()["metas"], [])
        self.assertEqual([salvar("2027-02", 4000), salvar("2026-12", 2500), salvar("2027-02", 4500.5), salvar("2027-01", 1, "5")], [200] * 4)
        self.assertEqual([(m["competencia"], m["limite_diarias"], m["limite_alimentacao"]) for m in self.ver()["metas"]], [("2026-12", 2500.0, 500.0), ("2027-02", 4500.5, 500.0)])
        self.assertEqual((salvar("2026-13", 1), salvar("2026-12", -1)), (422, 422))
        url = "/api/admin/diaristas/metas?filial=3&competencia=2027-02"
        self.contexto = dict(PATOS)
        self.assertEqual((salvar("2026-12", 1), self.http.delete(url).status_code, len(self.ver()["metas"])), (403, 403, 2))
        self.contexto = dict(ADMIN)
        self.assertEqual([self.http.delete(url).status_code for _ in range(2)], [200, 404])
        self.assertEqual([m["competencia"] for m in self.ver()["metas"]], ["2026-12"])

    def test_mudar_o_preco_nao_altera_o_que_ja_foi_lancado(self) -> None:
        self.lancar("Ana")
        item = self.ver()["lancamentos"][0]
        url = f"/api/admin/diaristas/lancamentos/{item['id']}/refeicoes"
        self.http.put(url, json={"almoco": True, "jantar": False})
        config = {k: v for k, v in self.ver()["config"].items() if k != "salva"}
        config["funcoes"][1]["valor"] = 95
        self.assertEqual(self.http.put("/api/admin/diaristas/config", json={"filial": "3", **config, "valor_almoco": 30, "valor_jantar": 25}).status_code, 200)
        depois = self.http.put(url, json={"almoco": True, "jantar": True}).json()["lancamento"]
        self.assertEqual((depois["valor"], depois["valor_almoco"], depois["valor_jantar"]), (80.0, 22.0, 25.0))
        desmarcado = self.http.put(url, json={"almoco": False, "jantar": False}).json()["lancamento"]
        self.assertEqual((desmarcado["valor_almoco"], desmarcado["valor_jantar"]), (0.0, 0.0))
        self.assertEqual(self.ver("5")["config"]["valor_almoco"], 22.0, "cada operação tem a sua configuração")

    def test_excluir_tira_das_contas_e_guarda_quem_foi(self) -> None:
        self.lancar("Ana")
        item = self.ver()["lancamentos"][0]
        self.assertEqual(self.http.delete(f"/api/admin/diaristas/lancamentos/{item['id']}").status_code, 200)
        self.assertEqual(self.ver()["lancamentos"], [])
        self.assertEqual(self.http.delete(f"/api/admin/diaristas/lancamentos/{item['id']}").status_code, 404)
        with self.service._cursor() as cur:
            cur.execute(f"SELECT excluido_por FROM {self.schema}.diaristas_lancamentos")
            self.assertEqual(cur.fetchone()["excluido_por"], "chefe")
        self.assertEqual(self.acoes, ["lancar", "excluir"])

    def test_usuario_so_mexe_na_operacao_dele(self) -> None:
        self.lancar("Ana", filial="5")
        alheio = self.ver("5")["lancamentos"][0]["id"]
        self.contexto = dict(PATOS)
        self.assertEqual([f["codigo"] for f in self.ver()["filiais"]], ["3"])
        self.assertEqual(self.http.get("/api/admin/diaristas?filial=5&competencia=2026-12").status_code, 403)
        self.assertEqual(self.lancar("Beto", filial="5").status_code, 403)
        self.assertEqual(self.http.delete(f"/api/admin/diaristas/lancamentos/{alheio}").status_code, 404)
        self.assertEqual(self.http.put(f"/api/admin/diaristas/lancamentos/{alheio}/refeicoes", json={"almoco": True, "jantar": True}).status_code, 404)
        self.assertEqual(self.http.get("/api/admin/diaristas/recibos?filial=5&data=2026-12-28").status_code, 403)
        self.assertEqual(self.http.post("/api/admin/diaristas/importar", json={"filial": "3", "dados": {}}).status_code, 403)
        self.contexto["features"] = []
        self.assertEqual(self.http.get("/api/admin/diaristas?filial=3&competencia=2026-12").status_code, 403)

    def test_recibos_do_dia_e_individual(self) -> None:
        self.lancar("João Conceição", "Beto")
        item = self.ver()["lancamentos"][0]
        base = "/api/admin/diaristas/recibos?filial=3&data=2026-12-28"
        dia, um = self.http.get(base), self.http.get(f"{base}&lancamento_id={item['id']}")
        self.assertEqual([PdfReader(io.BytesIO(r.content)).pages[0].extract_text().count("RECIBO") for r in (dia, um)], [2, 1])
        self.assertIn('filename="recibo-joao-conceicao-2026-12-28.pdf"', um.headers["content-disposition"])
        self.assertEqual(self.http.get("/api/admin/diaristas/recibos?filial=3&data=2026-12-01").status_code, 404)

    def test_importa_o_backup_do_html_sem_duplicar(self) -> None:
        backup = {
            "pb-diaristas-settings": {"roles": [{"id": "x", "name": "Chapa", "price": 90}], "diaristBudget": 5000, "foodBudget": 800, "lunchPrice": 20, "dinnerPrice": 18, "city": "Patos", "state": "pb"},
            "pb-diaristas-entries": [
                {"id": "a", "date": "2026-12-10", "name": "Ana", "roleName": "Chapa", "amount": 90, "sector": "301", "accountNumber": "4110709"},
                {"id": "b", "date": "2026-12-11", "name": "Beto", "roleName": "Chapa", "amount": 90},
                {"id": "c", "date": "sem data", "name": "Erro", "amount": 1},
            ],
            "pb-diaristas-meals": [{"entryId": "a", "date": "2026-12-10", "lunch": True, "dinner": True}],
        }
        enviar = lambda: self.http.post("/api/admin/diaristas/importar", json={"filial": "3", "dados": backup}).json()
        primeira = enviar()
        self.assertEqual((primeira["novos"], primeira["invalidos"], primeira["configuracao"], primeira["ultimo_dia"]), (2, 1, True, "2026-12-11"))
        dados = self.ver()
        ana, beto = dados["lancamentos"]
        self.assertEqual((ana["setor"], ana["conta"], ana["valor_almoco"], ana["valor_jantar"]), ("301", "4110709", 20.0, 18.0))
        self.assertEqual((beto["setor"], beto["conta"], beto["almoco"]), ("201", "4110704", False))
        self.assertEqual((dados["config"]["limite_diarias"], dados["config"]["cidade"], dados["config"]["uf"]), (5000.0, "PATOS", "PB"))
        self.assertEqual([(p["nome"], p["funcao_id"], p["diarias"], p["ultima"]) for p in dados["pessoas"]], [("Ana", "x", 1, "2026-12-10"), ("Beto", "x", 1, "2026-12-11")])
        segunda = enviar()
        self.assertEqual((segunda["novos"], segunda["repetidos"], segunda["configuracao"]), (0, 2, False))
        self.assertEqual(self.http.post("/api/admin/diaristas/importar", json={"filial": "3", "dados": {"x": 1}}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
