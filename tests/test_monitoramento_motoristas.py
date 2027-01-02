from __future__ import annotations

import unittest
from datetime import date
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from bot_api.integrations.payip_api_client import PayipApiClient, PayipApiConfig, PayipApiError
from bot_api.routes.admin_monitoramento_motoristas import create_admin_monitoramento_motoristas_router
from bot_api.services.monitoramento_motoristas import FINALIZADO, SEM_CONFIRMACAO, MotoristasPayipService, codigo_do_nome, ler_resposta, montar_lista, motoristas_da_escala

EMPRESA = "6f1c2b8e-4a3d-4f7a-9c1e-2b3d4e5f6a7b"
NOMES = {"3": {"7410": "ADRIANO GOMES DA SILVA", "7343": "ANTONIO LIMA", "7443": "ANTONIO SOUSA"}}


def mapa(numero: str = "332038", **campos: Any) -> dict[str, Any]:
    return {"filial": "3", "operacao": "Patos", "mapa": numero, "placa": "RLU6A66", "motorista_codigo": "", "motorista": "", "no_bees": "", "situacao": "nao_saiu", "situacao_texto": "", **campos}


def envio(codigo: str, ok: bool = True, erro: str = "") -> dict[str, Any]:
    dados = {"ok": ok, "codigo": codigo, "nome": NOMES["3"].get(codigo, ""), "erro": erro, "por": "Ari", "em": "2027-01-02T08:00", "id": 1}
    return {"ultimo": dados, "certo": dados if ok else None}


class ListaTest(unittest.TestCase):
    def _linha(self, escala: Any = None, envios: Any = None, **campos: Any) -> dict[str, Any]:
        return montar_lista([mapa(**campos)], NOMES, {"3": escala or {}}, {("3", "332038"): envios} if envios else {})[0]

    def test_promax_depois_bees_depois_escala(self) -> None:
        escala = {"RLU6A66": {"codigo": "7443", "dia": "04/01", "duvida": ""}}
        casos = [({"motorista_codigo": "7410"}, "7410", "Promax"), ({"no_bees": "Adriano Silva"}, "7410", "BEES"), ({}, "7443", "Escala de 04/01")]
        for campos, codigo, origem in casos:
            linha = self._linha(escala, **campos)
            self.assertEqual((linha["codigo"], linha["origem"], linha["marcar"]), (codigo, origem, True))

    def test_duvida_nao_vem_marcada(self) -> None:
        diferente = self._linha(motorista_codigo="7410", no_bees="ANTONIO LIMA")
        self.assertEqual((diferente["codigo"], diferente["marcar"]), ("7410", False))
        self.assertIn("no BEES, ANTONIO LIMA", diferente["duvida"])
        self.assertFalse(self._linha(no_bees="ANTONIO")["marcar"])

    def test_ja_enviado_nao_volta_marcado_nem_e_desfeito(self) -> None:
        self.assertFalse(self._linha(envios=envio("7410"), motorista_codigo="7410")["marcar"])
        trocado = self._linha(envios=envio("7343"), motorista_codigo="7410")
        self.assertEqual((trocado["codigo"], trocado["marcar"]), ("7343", False))
        self.assertIn("Promax diz ADRIANO", trocado["duvida"])

    def test_erro_volta_marcado_menos_finalizado(self) -> None:
        self.assertTrue(self._linha(envios=envio("7410", False, SEM_CONFIRMACAO), motorista_codigo="7410")["marcar"])
        self.assertFalse(self._linha(envios=envio("7410", False, FINALIZADO), motorista_codigo="7410")["marcar"])

    def test_nome_que_serve_para_dois_nao_vira_codigo(self) -> None:
        self.assertEqual(codigo_do_nome("ANTONIO", NOMES["3"]), "")
        self.assertEqual(codigo_do_nome("Antônio Lima", NOMES["3"]), "7343")

    def test_mesmo_carro_com_dois_motoristas_na_escala(self) -> None:
        pessoas = [{"apelido": n, "ativo": True, "codigo": c, "tambem": []} for n, c in (("ADRIANO", "07410"), ("LIMA", "7343"))]
        dias = [(date(2027, 1, 4), [{"placa": "RLU-6A66", "motorista": "ADRIANO"}]), (date(2027, 1, 5), [{"placa": "RLU6A66", "motorista": "LIMA"}])]
        achado = motoristas_da_escala(pessoas, dias)["RLU6A66"]
        self.assertEqual(achado["codigo"], "7410")
        self.assertIn("LIMA em 05/01", achado["duvida"])


class RespostaTest(unittest.TestCase):
    def test_200_com_item_recusado(self) -> None:
        erros = ler_resposta({"1": "456", "2": "7410"}, {"totalProcessed": 2, "totalErrors": 1, "rowsError": [{"driverCode": "456", "mapCode": "1", "error": "Motorista não encontrado para o código: 456"}]})
        self.assertEqual(list(erros), ["1"])
        self.assertIn("código 456", erros["1"])

    def test_resposta_que_nao_fecha_a_conta_nao_vira_sucesso(self) -> None:
        for resposta in ({}, {"totalProcessed": 2, "totalErrors": 1, "rowsError": []}, {"totalProcessed": 1, "totalErrors": 0, "rowsError": []}):
            self.assertEqual(ler_resposta({"1": "7", "2": "7"}, resposta), {"1": SEM_CONFIRMACAO, "2": SEM_CONFIRMACAO})


class ClienteTest(unittest.TestCase):
    def _cliente(self, *respostas: Any) -> tuple[PayipApiClient, list[tuple[Any, ...]]]:
        fila, chamadas = list(respostas), []

        def transporte(metodo, url, headers, params, data, timeout):
            chamadas.append((metodo, url, dict(headers), params, data, timeout))
            return (200, {}, {"access_token": "t", "expires_in": 300}) if url.endswith("/token") else fila.pop(0)

        return PayipApiClient(PayipApiConfig(client_id="a", client_secret="b", company_ids={"3": EMPRESA}), transporte=transporte), chamadas

    def test_corpo_do_contrato_e_token_renovado(self) -> None:
        cliente, chamadas = self._cliente((401, {}, None), (200, {}, {"totalErrors": 0}))
        cliente.atribuir_motoristas(EMPRESA, {"332038": "7410"})
        metodo, url, headers, params, corpo, _ = chamadas[-1]
        self.assertEqual((metodo, params, headers["Content-Type"]), ("PUT", None, "application/json"))
        self.assertTrue(url.endswith("/v1/integrations/routes/drivers"))
        self.assertEqual(corpo, {"companyId": EMPRESA, "items": [{"driverCode": "7410", "mapCode": "332038"}]})

    def test_sem_permissao_diz_o_que_pedir(self) -> None:
        with self.assertRaisesRegex(PayipApiError, "ROUTES_DRIVER_UPDATE_INTEGRATION"):
            self._cliente((403, {}, None))[0].atribuir_motoristas(EMPRESA, {"1": "7"})


class EnvioTest(unittest.TestCase):
    def setUp(self) -> None:
        self.enviados: list[Any] = []
        teste = self

        class Payip:
            config = PayipApiConfig(client_id="a", client_secret="b", company_ids={"3": EMPRESA})
            falha: PayipApiError | None = None

            def company_id(self, filial: str) -> str:
                return self.config.company_ids.get(filial, "")

            def atribuir_motoristas(self, empresa: str, pares: dict[str, str]) -> dict[str, Any]:
                teste.enviados.append((empresa, pares))
                if self.falha:
                    raise self.falha
                return {"totalProcessed": len(pares), "totalErrors": 0, "rowsError": []}

        class Servico(MotoristasPayipService):
            def _preparar(self) -> None: ...
            def _registrar(self, itens: Any, por: str) -> None: ...
            def _mapas(self, filiais: Any, hoje: Any) -> Any: return [mapa()]
            def _motoristas(self, filiais: Any) -> Any: return {f: NOMES.get(f, {}) for f in filiais}
            def _envios(self, mapas: Any) -> Any: return {}

        self.payip = Payip()
        self.contexto = {"username": "ari", "features": ["monitoramento", "monitoramento_motoristas"], "filiais": ["3", "4"]}
        app = FastAPI()
        app.include_router(create_admin_monitoramento_motoristas_router(service=Servico(None, payip=self.payip), require_admin_panel_auth=lambda **_: self.contexto, require_admin_panel_feature=lambda *_: None))
        self.api = TestClient(app)

    def _enviar(self, **campos: str) -> Any:
        return self.api.post("/api/admin/monitoramento/motoristas", json={"itens": [{"filial": "3", "mapa": "332038", "codigo": "7410", **campos}]})

    def test_envia_e_devolve_por_mapa(self) -> None:
        self.assertEqual(self._enviar(codigo="07410").json()["enviados"], 1)
        self.assertEqual(self.enviados, [(EMPRESA, {"332038": "7410"})])

    def test_recusa_antes_de_chegar_na_payip(self) -> None:
        for campos, status in (({"mapa": "1"}, 409), ({"codigo": "999"}, 409), ({"filial": "4"}, 409), ({"filial": "8"}, 403), ({"codigo": ""}, 422)):
            self.assertEqual(self._enviar(**campos).status_code, status, campos)
        self.assertEqual(self.enviados, [])

    def test_sem_permissao(self) -> None:
        self.contexto["features"] = ["monitoramento"]
        self.assertEqual((self._enviar().status_code, self.api.get("/api/admin/monitoramento/motoristas").status_code), (403, 403))

    def test_queda_no_meio_nao_e_dada_como_enviada(self) -> None:
        self.payip.falha = PayipApiError("sem resposta")
        corpo = self._enviar().json()
        self.assertEqual((corpo["enviados"], corpo["itens"][0]["erro"]), (0, SEM_CONFIRMACAO))

    def test_operacao_sem_empresa_fica_fora(self) -> None:
        self.assertEqual(self.api.get("/api/admin/monitoramento/motoristas").json()["operacoes"], ["3"])


if __name__ == "__main__":
    unittest.main()
