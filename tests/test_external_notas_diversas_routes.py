from __future__ import annotations

import unittest
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from bot_api.routes.external_notas_diversas import create_external_notas_diversas_router
from bot_api.services.notas_diversas_service import NotasLimites, parse_api_keys


TOKEN_ERP = "e" * 40
TOKEN_WMS = "w" * 40
URL = "/api/external/promax/notas-diversas"
PEDIDO = {
    "unidade": "2210003",
    "operacao": "9",
    "finalidade_emissao": "1",
    "cliente": "3007",
    "perfil_vendas": "05",
    "item": "104195",
    "quantidade": "20,00",
    "impressora": "302",
    "confirmacao": "EMITIR",
}


class FakeQueue:
    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.by_key: dict[str, str] = {}
        self.enqueue_calls: list[dict[str, Any]] = []
        self.list_calls: list[dict[str, Any]] = []

    def enqueue_job(self, **kwargs: Any) -> dict[str, Any]:
        self.enqueue_calls.append(kwargs)
        key = kwargs["idempotency_key"]
        if key not in self.by_key:
            job_id = f"00000000-0000-4000-8000-{len(self.jobs) + 1:012d}"
            self.jobs[job_id] = {
                "id": job_id,
                "job_type": kwargs["job_type"],
                "payload": dict(kwargs["payload"]),
                "status": "pending",
                "idempotency_key": key,
                "created_at": datetime.now(UTC).isoformat(),
            }
            self.by_key[key] = job_id
        return dict(self.jobs[self.by_key[key]])

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return dict(job) if job else None

    def list_jobs(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.list_calls.append(kwargs)
        return [dict(job) for job in self.jobs.values()]


class ExternalNotasDiversasRoutesTest(unittest.TestCase):
    def make_client(
        self,
        *,
        keys: str = f"erp={TOKEN_ERP},wms={TOKEN_WMS}",
        panel_features: set[str] | None = None,
        limites: NotasLimites | None = None,
    ) -> TestClient:
        self.queue = FakeQueue()
        self.events: list[dict[str, Any]] = []
        features = {"armazem"} if panel_features is None else panel_features

        def require_feature(_context: Any, feature: str) -> None:
            if feature not in features:
                raise HTTPException(status_code=403, detail="feature denied")

        app = FastAPI()
        app.include_router(
            create_external_notas_diversas_router(
                service=self.queue,
                api_keys=parse_api_keys(keys),
                record_security_event=lambda _request, **kwargs: self.events.append(kwargs),
                require_admin_panel_auth=lambda **_kwargs: {"is_admin": False, "username": "armazem"},
                require_admin_panel_feature=require_feature,
                limites=limites,
            )
        )
        return TestClient(app)

    @staticmethod
    def headers(token: str = TOKEN_ERP, key: str | None = "pedido-erp-0001") -> dict[str, str]:
        headers = {"Authorization": f"Bearer {token}"}
        if key is not None:
            headers["Idempotency-Key"] = key
        return headers

    def test_post_cria_job_assincrono(self) -> None:
        client = self.make_client()

        response = client.post(URL, json=PEDIDO, headers=self.headers())

        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        self.assertEqual(body["status"], "aguardando")
        self.assertFalse(body["reenvio"])
        self.assertEqual(body["consulta"], f"{URL}/{body['job_id']}")
        call = self.queue.enqueue_calls[0]
        self.assertEqual(call["job_type"], "emissao_nota_fiscal_diversas")
        self.assertEqual(call["created_by"], "api_externa_notas")
        self.assertEqual(call["idempotency_key"], "nfd:erp:pedido-erp-0001")

    def test_sem_bearer_valido_nao_le_corpo_nem_cria_job(self) -> None:
        client = self.make_client()

        for headers in ({}, {"Authorization": "Bearer errado"}, {"Authorization": f"Basic {TOKEN_ERP}"}):
            with self.subTest(headers=headers):
                response = client.post(URL, content=b"nao e json", headers={**headers, "Idempotency-Key": "pedido-erp-0001"})
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        self.assertEqual(self.queue.enqueue_calls, [])

    def test_api_fechada_sem_chaves_configuradas(self) -> None:
        client = self.make_client(keys="")

        response = client.post(URL, json=PEDIDO, headers=self.headers())

        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.queue.enqueue_calls, [])

    def test_payload_invalido_nao_cria_job_nem_ecoa_valor(self) -> None:
        client = self.make_client()

        response = client.post(URL, json={**PEDIDO, "quantidade": "-5", "confirmacao": "sim"}, headers=self.headers())

        self.assertEqual(response.status_code, 422)
        self.assertNotIn("-5", response.text)
        campos = {erro["campo"] for erro in response.json()["detail"]}
        self.assertEqual(campos, {"quantidade", "confirmacao"})
        self.assertEqual(self.queue.enqueue_calls, [])

    def test_idempotency_key_obrigatoria(self) -> None:
        client = self.make_client()

        response = client.post(URL, json=PEDIDO, headers=self.headers(key=None))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.queue.enqueue_calls, [])

    def test_reenvio_identico_devolve_mesmo_job_e_conteudo_diferente_e_409(self) -> None:
        client = self.make_client()
        primeiro = client.post(URL, json=PEDIDO, headers=self.headers()).json()

        reenvio = client.post(URL, json=PEDIDO, headers=self.headers())
        conflito = client.post(URL, json={**PEDIDO, "quantidade": "30"}, headers=self.headers())

        self.assertEqual(reenvio.status_code, 200, reenvio.text)
        self.assertTrue(reenvio.json()["reenvio"])
        self.assertEqual(reenvio.json()["job_id"], primeiro["job_id"])
        self.assertEqual(conflito.status_code, 409)
        self.assertEqual(len(self.queue.jobs), 1)

    def test_get_devolve_nf_serie_mapa_quando_emitida(self) -> None:
        client = self.make_client()
        job_id = client.post(URL, json=PEDIDO, headers=self.headers()).json()["job_id"]
        self.queue.jobs[job_id].update(
            {
                "status": "success",
                "started_at": "2026-12-08T14:00:05+00:00",
                "finished_at": "2026-12-08T14:00:40+00:00",
                "result": {
                    "message": "Nota Fiscal 244601/003 emitida. Mapa 097760.",
                    "metadata": {
                        "evento": "nota_fiscal_diversas_resultado",
                        "sucesso": True,
                        "nota_fiscal": "244601/003",
                        "numero": "244601",
                        "serie": "003",
                        "mapa": "097760",
                        "valor_total": "440,00",
                        "rastro": "C:/Users/bot/logs/promax_http/x",
                    },
                },
            }
        )

        response = client.get(f"{URL}/{job_id}", headers={"Authorization": f"Bearer {TOKEN_ERP}"})

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "emitida")
        self.assertEqual(body["nota_fiscal"]["serie"], "003")
        self.assertEqual(body["nota_fiscal"]["mapa"], "097760")
        self.assertNotIn("C:/Users", response.text)

    def test_get_de_outro_consumidor_responde_404(self) -> None:
        client = self.make_client()
        job_id = client.post(URL, json=PEDIDO, headers=self.headers()).json()["job_id"]

        outro = client.get(f"{URL}/{job_id}", headers={"Authorization": f"Bearer {TOKEN_WMS}"})
        inexistente = client.get(f"{URL}/nao-e-uuid", headers={"Authorization": f"Bearer {TOKEN_ERP}"})

        self.assertEqual(outro.status_code, 404)
        self.assertEqual(inexistente.status_code, 404)

    def test_auditoria_nao_registra_token(self) -> None:
        client = self.make_client()

        client.post(URL, json=PEDIDO, headers=self.headers())
        client.post(URL, json=PEDIDO, headers=self.headers(token="x" * 40))

        self.assertNotIn(TOKEN_ERP, repr(self.events))
        self.assertNotIn("x" * 40, repr(self.events))
        decisoes = [(evento["event_type"], evento["decision"]) for evento in self.events]
        self.assertIn(("notas_diversas_solicitacao", "allowed"), decisoes)
        self.assertIn(("notas_diversas_auth", "denied"), decisoes)

    def test_painel_lista_somente_jobs_de_nota_para_armazem(self) -> None:
        client = self.make_client()
        client.post(URL, json=PEDIDO, headers=self.headers())

        response = client.get("/api/admin/promax/notas-diversas")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.queue.list_calls[0]["job_types"], ["emissao_nota_fiscal_diversas"])
        self.assertEqual(response.json()["notas"][0]["consumidor"], "erp")

    def test_corpo_grande_recusado_pelo_content_length(self) -> None:
        client = self.make_client()

        response = client.post(URL, content=b"{" + b" " * 6000 + b"}", headers={**self.headers(), "Content-Type": "application/json"})

        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.queue.enqueue_calls, [])

    def test_limite_por_hora_responde_429_com_retry_after(self) -> None:
        client = self.make_client(limites=NotasLimites(por_hora=1, janela_duplicado_minutos=0))
        client.post(URL, json=PEDIDO, headers=self.headers(key="pedido-erp-0001"))

        response = client.post(URL, json={**PEDIDO, "item": "104196"}, headers=self.headers(key="pedido-erp-0002"))

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers.get("retry-after"), "600")
        self.assertEqual(len(self.queue.jobs), 1)

    def test_mesmo_conteudo_com_outra_chave_responde_409(self) -> None:
        client = self.make_client()
        client.post(URL, json=PEDIDO, headers=self.headers(key="pedido-erp-0001"))

        response = client.post(URL, json=PEDIDO, headers=self.headers(key="pedido-erp-0002"))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(len(self.queue.jobs), 1)

    def test_falha_do_banco_responde_503(self) -> None:
        client = self.make_client()

        def quebra(**_kwargs: Any) -> list[dict[str, Any]]:
            raise RuntimeError("connection refused at 10.0.0.5:5432")

        self.queue.list_jobs = quebra  # type: ignore[method-assign]
        response = client.post(URL, json=PEDIDO, headers=self.headers())

        self.assertEqual(response.status_code, 503)
        self.assertNotIn("10.0.0.5", response.text)
        self.assertEqual(response.headers.get("retry-after"), "60")

    def test_falha_tecnica_nao_mostra_detalhe_interno_ao_parceiro(self) -> None:
        client = self.make_client()
        job_id = client.post(URL, json=PEDIDO, headers=self.headers()).json()["job_id"]
        self.queue.jobs[job_id].update(
            {
                "status": "failed",
                "started_at": "2026-12-08T14:00:05+00:00",
                "error": "Traceback: C:\\Users\\bot\\promax-web-driver\\cli.py",
                "result": {
                    "message": "Nota não emitida: C:\\Users\\bot\\x",
                    "metadata": {
                        "evento": "nota_fiscal_diversas_resultado",
                        "sucesso": False,
                        "status": "FALHA_TECNICA",
                        "mensagem": "C:\\Users\\bot\\x",
                        "opcao_50_enviada": False,
                        "revisao_humana": False,
                    },
                },
            }
        )

        response = client.get(f"{URL}/{job_id}", headers={"Authorization": f"Bearer {TOKEN_ERP}"})

        self.assertEqual(response.json()["status"], "falha")
        self.assertNotIn("Users", response.text)
        self.assertIn("Falha técnica antes da emissão", response.json()["mensagem"])

    def test_painel_exige_armazem_ou_promax(self) -> None:
        client = self.make_client(panel_features=set())

        response = client.get("/api/admin/promax/notas-diversas")

        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
