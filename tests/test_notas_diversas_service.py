from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from bot_api.services import notas_diversas_service as notas


TOKEN_A = "a" * 40
TOKEN_B = "b" * 40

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
    """Imita o ON CONFLICT (idempotency_key) da fila Promax."""

    def __init__(self) -> None:
        self.by_key: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    def enqueue_job(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        key = kwargs["idempotency_key"]
        if key not in self.by_key:
            self.by_key[key] = {
                "id": f"00000000-0000-4000-8000-{len(self.by_key) + 1:012d}",
                "job_type": kwargs["job_type"],
                "payload": dict(kwargs["payload"]),
                "status": "pending",
                "idempotency_key": key,
                "created_at": datetime.now(UTC).isoformat(),
            }
        return dict(self.by_key[key])

    def list_jobs(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(job) for job in self.by_key.values()]


def job_com_resultado(status: str, metadata: dict[str, Any] | None, **extra: Any) -> dict[str, Any]:
    return {
        "id": "00000000-0000-4000-8000-000000000001",
        "job_type": notas.JOB_TYPE,
        "status": status,
        "payload": {"nota": dict(PEDIDO), "external_client": "erp"},
        "result": {"message": "msg do worker", "metadata": metadata} if metadata is not None else None,
        "started_at": "2026-12-08T14:00:05+00:00",
        **extra,
    }


SUCESSO = {
    "evento": "nota_fiscal_diversas_resultado",
    "status": "SUCESSO",
    "sucesso": True,
    "mensagem": "Nota Fiscal gerada eletronicamente.",
    "nota_fiscal": "244601/003",
    "numero": "244601",
    "serie": "003",
    "mapa": "097760",
    "valor_total": "440,00",
    "rastro": "C:/logs/nf",
    "opcao_50_enviada": True,
    "revisao_humana": False,
}


class PayloadTests(unittest.TestCase):
    def test_perfil_de_um_digito_vira_dois(self) -> None:
        self.assertEqual(notas.NotaDiversasRequest.model_validate({**PEDIDO, "perfil_vendas": "5"}).perfil_vendas, "05")
        self.assertEqual(notas.NotaDiversasRequest.model_validate({**PEDIDO, "perfil_vendas": "05"}).perfil_vendas, "05")

    def test_aceita_pedido_valido_e_normaliza_quantidade(self) -> None:
        for quantidade, esperado in (("20,00", "20,00"), ("20", "20,00"), (20.5, "20,50"), ("7.25", "7,25")):
            with self.subTest(quantidade=quantidade):
                pedido = notas.NotaDiversasRequest.model_validate({**PEDIDO, "quantidade": quantidade})
                self.assertEqual(pedido.quantidade, esperado)

    def test_recusa_dados_invalidos_antes_de_criar_job(self) -> None:
        invalidos = {
            "quantidade zero": {"quantidade": "0"},
            "quantidade negativa": {"quantidade": "-1"},
            "tres casas": {"quantidade": "1,234"},
            "milhar": {"quantidade": "1.000,00"},
            "booleano": {"quantidade": True},
            "finalidade": {"finalidade_emissao": "2"},
            "confirmacao": {"confirmacao": "emitir"},
            "cliente texto": {"cliente": "30A7"},
            "item longo": {"item": "12345678"},
            "unidade fora da lista": {"unidade": "9999999"},
            "campo extra": {"observacao": "x"},
        }
        for nome, alteracao in invalidos.items():
            with self.subTest(nome), self.assertRaises(ValidationError):
                notas.NotaDiversasRequest.model_validate({**PEDIDO, **alteracao})
        with self.assertRaises(ValidationError):
            notas.NotaDiversasRequest.model_validate({k: v for k, v in PEDIDO.items() if k != "confirmacao"})

    def test_varios_itens_na_mesma_nota(self) -> None:
        base = {k: v for k, v in PEDIDO.items() if k not in ("item", "quantidade")}
        pedido = notas.NotaDiversasRequest.model_validate(
            {**base, "itens": [{"item": "104195", "quantidade": "20"}, {"item": "9092", "quantidade": 5.5}]}
        )
        self.assertEqual(
            [(linha.item, linha.quantidade) for linha in pedido.itens], [("104195", "20,00"), ("9092", "5,50")]
        )
        nota = pedido.nota()
        # Driver antigo não pode emitir só o primeiro item: item/quantidade ficam de fora.
        self.assertNotIn("item", nota)
        self.assertNotIn("quantidade", nota)
        self.assertEqual(len(nota["itens"]), 2)

    def test_um_item_na_lista_equivale_ao_formato_antigo(self) -> None:
        base = {k: v for k, v in PEDIDO.items() if k not in ("item", "quantidade")}
        lista = notas.NotaDiversasRequest.model_validate({**base, "itens": [{"item": "104195", "quantidade": "20"}]})
        antigo = notas.NotaDiversasRequest.model_validate(PEDIDO)
        self.assertEqual(lista.nota(), antigo.nota())
        self.assertNotIn("itens", antigo.nota())
        self.assertEqual(notas.request_fingerprint(lista), notas.request_fingerprint(antigo))

    def test_lista_de_itens_invalida(self) -> None:
        base = {k: v for k, v in PEDIDO.items() if k not in ("item", "quantidade")}
        invalidos = {
            "vazia": {"itens": []},
            "repetido": {"itens": [{"item": "1", "quantidade": "1"}, {"item": "1", "quantidade": "2"}]},
            "item e itens": {"itens": [{"item": "1", "quantidade": "1"}], "item": "2", "quantidade": "1"},
            "sem mercadoria": {},
            "quantidade zero": {"itens": [{"item": "1", "quantidade": "0"}]},
            "campo extra": {"itens": [{"item": "1", "quantidade": "1", "preco": "9"}]},
            "acima do limite": {"itens": [{"item": str(n), "quantidade": "1"} for n in range(1, notas.MAX_ITENS + 2)]},
        }
        for nome, alteracao in invalidos.items():
            with self.subTest(nome), self.assertRaises(ValidationError):
                notas.NotaDiversasRequest.model_validate({**base, **alteracao})

    def test_consulta_lista_itens_inclusive_de_job_antigo(self) -> None:
        antigo = notas.public_view(job_com_resultado("pending", None))
        self.assertEqual(antigo["solicitacao"]["itens"], [{"item": "104195", "quantidade": "20,00"}])
        nota = {k: v for k, v in PEDIDO.items() if k not in ("item", "quantidade")}
        nota["itens"] = [{"item": "104195", "quantidade": "20,00"}, {"item": "9092", "quantidade": "5,00"}]
        job = {**job_com_resultado("pending", None), "payload": {"nota": nota, "external_client": "erp"}}
        visto = notas.public_view(job)["solicitacao"]
        self.assertEqual(len(visto["itens"]), 2)
        self.assertIsNone(visto["item"])

    def test_placa_e_referencia_entram_na_trava_de_duplicidade(self) -> None:
        sem = notas.NotaDiversasRequest.model_validate(PEDIDO)
        carreta_1 = notas.NotaDiversasRequest.model_validate({**PEDIDO, "placa": "rlr-0b95", "referencia": " Patos nº 84 ·  remessa 12 v1 "})
        carreta_2 = notas.NotaDiversasRequest.model_validate({**PEDIDO, "placa": "ABC1234", "referencia": "Patos nº 85 · remessa 13 v1"})
        self.assertEqual((carreta_1.placa, carreta_1.referencia), ("RLR0B95", "Patos nº 84 · remessa 12 v1"))
        # Sem os campos novos o conteúdo (e a impressão digital) não muda.
        self.assertNotIn("placa", sem.nota())
        self.assertNotIn("referencia", sem.nota())
        impressoes = {notas.request_fingerprint(p) for p in (sem, carreta_1, carreta_2)}
        self.assertEqual(len(impressoes), 3)

    def test_placa_e_referencia_invalidas(self) -> None:
        for nome, alteracao in {
            "placa curta": {"placa": "ABC123"},
            "placa com simbolo": {"placa": "ABC*234"},
            "referencia vazia": {"referencia": "   "},
            "referencia longa": {"referencia": "x" * (notas.REFERENCIA_MAX + 1)},
            "referencia com controle": {"referencia": "remessa\x0012"},
        }.items():
            with self.subTest(nome), self.assertRaises(ValidationError):
                notas.NotaDiversasRequest.model_validate({**PEDIDO, **alteracao})

    def test_consulta_mostra_placa_e_referencia(self) -> None:
        nota = {**PEDIDO, "placa": "RLR0B95", "referencia": "Patos nº 84 · remessa 12 v1"}
        job = {**job_com_resultado("pending", None), "payload": {"nota": nota, "external_client": "portal"}}
        visto = notas.public_view(job)["solicitacao"]
        self.assertEqual((visto["placa"], visto["referencia"]), ("RLR0B95", "Patos nº 84 · remessa 12 v1"))

    def test_corpo_grande_ou_nao_objeto_e_recusado(self) -> None:
        with self.assertRaises(notas.NotaDiversasError) as grande:
            notas.parse_request_body(b"{" + b" " * 5000 + b"}")
        self.assertEqual(grande.exception.status_code, 413)
        with self.assertRaises(notas.NotaDiversasError) as lista:
            notas.parse_request_body(b"[]")
        self.assertEqual(lista.exception.status_code, 400)


class AuthTests(unittest.TestCase):
    def test_le_chaves_por_consumidor_e_ignora_chave_fraca(self) -> None:
        chaves = notas.parse_api_keys(f"erp={TOKEN_A}, wms={TOKEN_B}, fraca=curta, {'c' * 40}")
        self.assertEqual(chaves, {TOKEN_A: "erp", TOKEN_B: "wms", "c" * 40: "padrao"})

    def test_bearer_identifica_consumidor(self) -> None:
        chaves = notas.parse_api_keys(f"erp={TOKEN_A}")
        self.assertEqual(notas.consumer_for_token(notas.bearer_token(f"Bearer {TOKEN_A}"), chaves), "erp")
        self.assertIsNone(notas.consumer_for_token(notas.bearer_token(f"Basic {TOKEN_A}"), chaves))
        self.assertIsNone(notas.consumer_for_token(notas.bearer_token("Bearer errado"), chaves))
        self.assertIsNone(notas.consumer_for_token("", chaves))


class IdempotencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fila = FakeQueue()
        self.pedido = notas.NotaDiversasRequest.model_validate(PEDIDO)

    def test_cria_job_com_contrato_da_fila(self) -> None:
        job, reenvio = notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-123")

        self.assertFalse(reenvio)
        chamada = self.fila.calls[0]
        self.assertEqual(chamada["job_type"], "emissao_nota_fiscal_diversas")
        self.assertEqual(chamada["created_by"], "api_externa_notas")
        self.assertEqual(chamada["concurrency_key"], "promax")
        self.assertEqual(chamada["idempotency_key"], "nfd:erp:pedido-123")
        self.assertEqual(chamada["payload"]["site"], "promax")
        self.assertEqual(chamada["payload"]["operation"], "emissao_nota_fiscal_diversas")
        self.assertEqual(chamada["payload"]["nota"]["confirmacao"], "EMITIR")
        self.assertEqual(job["payload"]["external_client"], "erp")

    def test_reenvio_identico_devolve_o_mesmo_job(self) -> None:
        primeiro, _ = notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-123")
        segundo, reenvio = notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-123")

        self.assertTrue(reenvio)
        self.assertEqual(primeiro["id"], segundo["id"])
        self.assertEqual(len(self.fila.by_key), 1)

    def test_mesma_chave_com_conteudo_diferente_e_conflito(self) -> None:
        notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-123")
        outro = notas.NotaDiversasRequest.model_validate({**PEDIDO, "quantidade": "21"})

        with self.assertRaises(notas.NotaDiversasError) as erro:
            notas.enqueue_nota(self.fila, request=outro, consumer="erp", idempotency_header="pedido-123")
        self.assertEqual(erro.exception.status_code, 409)

    def test_chaves_iguais_de_consumidores_diferentes_nao_colidem(self) -> None:
        a, _ = notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-123")
        b, reenvio = notas.enqueue_nota(self.fila, request=self.pedido, consumer="wms", idempotency_header="pedido-123")

        self.assertFalse(reenvio)
        self.assertNotEqual(a["id"], b["id"])

    def test_pedido_leva_validade_para_o_robo(self) -> None:
        antes = datetime.now(UTC)
        job, _ = notas.enqueue_nota(
            self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-123",
            limites=notas.NotasLimites(validade_minutos=90),
        )

        expira = datetime.fromisoformat(job["payload"]["nota"]["expira_em"])
        self.assertTrue(antes + timedelta(minutes=89) < expira < antes + timedelta(minutes=91))
        self.assertEqual(notas.public_view(job)["expira_em"], job["payload"]["nota"]["expira_em"])

    def test_mesmo_conteudo_com_outra_chave_na_janela_e_recusado(self) -> None:
        primeiro, _ = notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-123")

        with self.assertRaises(notas.NotaDiversasError) as erro:
            notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-124")
        self.assertEqual(erro.exception.status_code, 409)
        self.assertIn(primeiro["id"], str(erro.exception))
        self.assertEqual(len(self.fila.by_key), 1)

    def test_mesmo_conteudo_liberado_depois_de_falha_sem_revisao(self) -> None:
        primeiro, _ = notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-123")
        self.fila.by_key["nfd:erp:pedido-123"].update(
            {
                "status": "failed",
                "started_at": "2026-12-08T14:00:05+00:00",
                "result": {"metadata": {"evento": "nota_fiscal_diversas_resultado", "sucesso": False, "status": "FALHA_NEGOCIO", "opcao_50_enviada": False, "revisao_humana": False}},
            }
        )

        segundo, reenvio = notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-124")

        self.assertFalse(reenvio)
        self.assertNotEqual(primeiro["id"], segundo["id"])

    def test_limite_por_hora_devolve_429(self) -> None:
        limites = notas.NotasLimites(por_hora=2, janela_duplicado_minutos=0)
        for numero in range(2):
            notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header=f"pedido-{numero:04d}", limites=limites)

        with self.assertRaises(notas.NotaDiversasError) as erro:
            notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-9999", limites=limites)
        self.assertEqual(erro.exception.status_code, 429)
        self.assertEqual(erro.exception.headers, {"Retry-After": "600"})
        # Reenvio de um pedido já aceito continua passando mesmo no limite.
        _, reenvio = notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header="pedido-0000", limites=limites)
        self.assertTrue(reenvio)

    def test_limites_lidos_da_configuracao_com_teto(self) -> None:
        from types import SimpleNamespace

        limites = notas.NotasLimites.from_settings(
            SimpleNamespace(promax_notas_por_hora="5", promax_notas_por_dia=9999, promax_notas_validade_minutos="x")
        )

        self.assertEqual((limites.por_hora, limites.por_dia, limites.validade_minutos), (5, 499, 120))

    def test_idempotency_key_obrigatoria_e_validada(self) -> None:
        for valor in (None, "", "curta", "tem espaço no meio", "x" * 200):
            with self.subTest(valor=valor), self.assertRaises(notas.NotaDiversasError) as erro:
                notas.enqueue_nota(self.fila, request=self.pedido, consumer="erp", idempotency_header=valor)
            self.assertEqual(erro.exception.status_code, 400)
        self.assertEqual(self.fila.calls, [])


class ResultViewTests(unittest.TestCase):
    def test_emitida_somente_com_nf_serie_e_mapa(self) -> None:
        view = notas.public_view(job_com_resultado("success", SUCESSO, finished_at="2026-12-08T14:01:00+00:00"))

        self.assertEqual(view["status"], "emitida")
        self.assertTrue(view["concluida"])
        self.assertFalse(view["revisao_humana"])
        self.assertEqual(
            view["nota_fiscal"],
            {"nota_fiscal": "244601/003", "numero": "244601", "serie": "003", "mapa": "097760", "valor_total": "440,00"},
        )
        self.assertNotIn("rastro", view)

    def test_success_sem_mapa_nao_conta_como_emitida(self) -> None:
        view = notas.public_view(job_com_resultado("success", {**SUCESSO, "mapa": ""}))

        self.assertEqual(view["status"], "falha")
        self.assertFalse(view["concluida"])
        self.assertIsNone(view["nota_fiscal"])
        self.assertTrue(view["revisao_humana"])

    def test_falha_apos_opcao_50_pede_revisao(self) -> None:
        metadata = {**SUCESSO, "sucesso": False, "status": "FALHA_NEGOCIO", "numero": "", "serie": "", "mapa": "", "revisao_humana": True}
        job = job_com_resultado("failed", metadata, error="sem confirmação")
        view = notas.public_view(job)

        self.assertEqual(view["status"], "falha")
        self.assertTrue(view["revisao_humana"])
        self.assertIn("Não reenvie", view["mensagem"])
        self.assertEqual(notas.panel_view(job)["mensagem"], "msg do worker")

    def test_aviso_do_promax_chega_ao_solicitante(self) -> None:
        metadata = {
            "evento": "nota_fiscal_diversas_resultado", "sucesso": False, "status": "FALHA_NEGOCIO",
            "mensagem": "Emissão não enviada ao Promax: cliente: Cliente bloqueado", "opcao_50_enviada": False, "revisao_humana": False,
        }

        view = notas.public_view(job_com_resultado("failed", metadata))

        self.assertEqual(view["mensagem"], "Emissão não enviada ao Promax: cliente: Cliente bloqueado")

    def test_erro_tecnico_nao_vaza_caminho_nem_log(self) -> None:
        metadata = {
            "evento": "nota_fiscal_diversas_resultado", "sucesso": False, "status": "FALHA_TECNICA",
            "mensagem": "[Errno 2] C:\\Users\\bot\\promax-web-driver\\logs\\x", "opcao_50_enviada": False, "revisao_humana": False,
        }
        job = job_com_resultado("failed", metadata, error="Traceback (most recent call last)")

        view = notas.public_view(job)

        self.assertIn("Falha técnica antes da emissão", view["mensagem"])
        self.assertNotIn("Users", view["mensagem"])
        self.assertIn("Users", notas.panel_view(job)["mensagem"] + metadata["mensagem"])

    def test_falha_antes_da_opcao_50_nao_pede_revisao(self) -> None:
        metadata = {"evento": "nota_fiscal_diversas_resultado", "sucesso": False, "opcao_50_enviada": False, "revisao_humana": False}
        view = notas.public_view(job_com_resultado("failed", metadata))

        self.assertFalse(view["revisao_humana"])

    def test_falha_sem_retorno_do_driver_pede_revisao(self) -> None:
        job = job_com_resultado("failed", None, error="Lease expirado")
        view = notas.public_view(job)

        self.assertTrue(view["revisao_humana"])
        self.assertIn("pode ter sido enviada", view["mensagem"])
        self.assertEqual(notas.panel_view(job)["mensagem"], "Lease expirado")

    def test_pendente_nao_pede_revisao(self) -> None:
        job = job_com_resultado("pending", None)
        job["started_at"] = None

        view = notas.public_view(job)

        self.assertEqual(view["status"], "aguardando")
        self.assertFalse(view["revisao_humana"])

    def test_painel_inclui_consumidor_e_rastro(self) -> None:
        view = notas.panel_view(job_com_resultado("success", SUCESSO, leased_by=None, attempt_count=1))

        self.assertEqual(view["consumidor"], "erp")
        self.assertEqual(view["rastro"], "C:/logs/nf")
        self.assertEqual(view["valor_total"], "440,00")


if __name__ == "__main__":
    unittest.main()
