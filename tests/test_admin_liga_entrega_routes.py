
from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from bot_api.routes.admin_liga_entrega import create_admin_liga_entrega_router
from bot_api.services.liga_entrega_expurgo_service import LigaEntregaExpurgoService
from bot_api.services.liga_entrega_report_store import LigaEntregaReportStore
from bot_api.services.liga_entrega_status_service import LigaEntregaStatusService
from bot_api.services.liga_entrega_rules_service import LigaEntregaRulesService


class AdminLigaEntregaRoutesTest(unittest.TestCase):
    def make_client(self) -> tuple[TestClient, list[dict[str, Any]]]:
        self.tmp = TemporaryDirectory()
        events: list[dict[str, Any]] = []

        def record_security_event(_request: Any, **kwargs: Any) -> None:
            events.append(kwargs)

        app = FastAPI()
        app.include_router(
            create_admin_liga_entrega_router(
                require_admin_panel_auth=lambda **_kwargs: {"mode": "admin", "is_admin": True},
                require_admin_panel_feature=lambda _context, _feature: None,
                liga_entrega_expurgo_service=LigaEntregaExpurgoService(Path(self.tmp.name) / "expurgos.json"),
                liga_entrega_status_service=LigaEntregaStatusService(Path(self.tmp.name) / "status.json"),
                liga_entrega_rules_service=LigaEntregaRulesService(Path(self.tmp.name) / "rules.json"),
                liga_entrega_report_store=LigaEntregaReportStore(Path(self.tmp.name) / "reports"),
                record_security_event=record_security_event,
                record_admin_panel_action=lambda **_kwargs: None,
            )
        )
        return TestClient(app), events

    def tearDown(self) -> None:
        tmp = getattr(self, "tmp", None)
        if tmp is not None:
            tmp.cleanup()

    def test_remuneracao_persists_monthly_ranges_without_creating_payment(self) -> None:
        client, _events = self.make_client()
        response = client.put(
            "/api/admin/liga-entrega/remuneracao",
            json={
                "competencia": "2026-09",
                "remuneracao": {
                    "motorista": {"nivel_1": 0, "nivel_2": 130, "nivel_3": 180},
                    "ajudante": {"nivel_1": 0, "nivel_2": 80, "nivel_3": 130},
                    "funcao_extra": {"nivel_1": 100, "nivel_2": 200, "nivel_3": 280},
                },
                "pessoas": {"7077": {"nivel": 3, "funcao_extra_nivel": 3}},
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["remuneracao"]["motorista"]["nivel_3"], 180.0)
        self.assertEqual(response.json()["pessoas"]["7077"], {"nivel": 3, "funcao_extra_nivel": 3})
        listed = client.get("/api/admin/liga-entrega/remuneracao", params={"competencia": "2026-09"})
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["configuracao"]["ajudante"]["nivel_2"], 80.0)
        self.assertEqual(listed.json()["pessoas"]["7077"], {"nivel": 3, "funcao_extra_nivel": 3})

    def test_remuneracao_pays_each_goal_and_extra_separately(self) -> None:
        client, _events = self.make_client()
        client.put(
            "/api/admin/liga-entrega/remuneracao",
            json={
                "competencia": "2026-09",
                "remuneracao": {
                    "motorista": {"nivel_1": 0, "nivel_2": 125, "nivel_3": 175},
                    "ajudante": {"nivel_1": 0, "nivel_2": 75, "nivel_3": 125},
                    "funcao_extra": {"nivel_1": 100, "nivel_2": 200, "nivel_3": 280},
                },
                "pessoas": {"M1": {"nivel": 2, "funcao_extra_nivel": 0}, "A1": {"nivel": 3, "funcao_extra_nivel": 3}},
            },
        )
        dashboard = {
            "regras_operacao": {"PATOS": {"metas": {"devol": 1.4, "km": 10, "min_rotas": 3, "min_clientes": 30}}},
            "rankings": {
                "motoristas": [{"cod": "M1", "nome": "Motorista", "filial": "PATOS", "status": "ativo", "rotas_validas": 3, "entregas": 30, "pdev": 1.0, "km_desv": 12.0, "expurgos": {}}],
                "ajudantes": [{"cod": "A1", "nome": "Ajudante", "filial": "PATOS", "status": "ativo", "rotas_validas": 3, "entregas": 30, "pdev": 1.0, "km_desv": 5.0, "expurgos": {}}],
            },
        }
        with patch("bot_api.routes.admin_liga_entrega.LigaEntregaDashboardService.build_dashboard", return_value=dashboard):
            response = client.get("/api/admin/liga-entrega/remuneracao", params={"competencia": "2026-09"})
        self.assertEqual(response.status_code, 200, response.text)
        motorista, ajudante = response.json()["itens"]
        self.assertEqual((motorista["metas_batidas"], motorista["premio"], motorista["adicional"], motorista["valor"]), (1, 125.0, 0.0, 125.0))
        self.assertEqual((ajudante["metas_batidas"], ajudante["premio"], ajudante["adicional"], ajudante["valor"]), (2, 250.0, 280.0, 530.0))


    def test_list_relatorios_reports_latest_stored_batches(self) -> None:
        client, events = self.make_client()
        store = LigaEntregaReportStore(Path(self.tmp.name) / "reports")
        store.store_batch(
            routine="030805_LIGA",
            files={"PATOS_21_09.csv": b"rota;valor\n1;10\n"},
            reference_date="2026-09-22",
        )

        response = client.get("/api/admin/liga-entrega/relatorios")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["summary"]["loaded"], 1)
        item = next(item for item in payload["items"] if item["routine"] == "030805_LIGA")
        self.assertTrue(item["loaded"])
        self.assertEqual(item["manifest"]["file_count"], 1)
        missing = next(item for item in payload["items"] if item["routine"] == "031120_BOT")
        self.assertFalse(missing["loaded"])
        self.assertFalse(payload["summary"]["ready"])
        self.assertEqual(payload["summary"]["total_files"], 1)
        self.assertEqual(payload["summary"]["latest_reference_date"], "2026-09-22")
        self.assertEqual(events[-1]["event_type"], "admin_liga_relatorios_list")

    def test_list_relatorios_uses_manual_upload_routine_names(self) -> None:
        client, _events = self.make_client()
        store = LigaEntregaReportStore(Path(self.tmp.name) / "reports")
        store.store_batch(
            routine="PONTOMAIS_ESPELHO",
            files={"Espelho_SET_PATOS.csv": b"matricula;nome\n1;A\n"},
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="CHECKLIST_FROTA",
            files={"Checklist Setembro.xlsx": b"xlsx"},
            reference_date="2026-09-22",
        )

        response = client.get("/api/admin/liga-entrega/relatorios")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        espelho = next(item for item in payload["items"] if item["routine"] == "PONTOMAIS_ESPELHO")
        checklist = next(item for item in payload["items"] if item["routine"] == "CHECKLIST_FROTA")
        self.assertTrue(espelho["loaded"])
        self.assertTrue(checklist["loaded"])

    def test_dashboard_pdf_preserves_selected_period(self) -> None:
        client, _events = self.make_client()
        with patch("bot_api.routes.admin_liga_entrega.LigaEntregaDashboardService") as service_cls, patch(
            "bot_api.routes.admin_liga_entrega.build_liga_entrega_dashboard_pdf",
            return_value=(b"pdf", "liga.pdf"),
        ):
            service_cls.return_value.build_dashboard.return_value = {"summary": {}}
            response = client.get("/api/admin/liga-entrega/dashboard/pdf", params={"period": "fechado", "competencia": "2026-09"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(service_cls.return_value.build_dashboard.call_args.kwargs["period"], "fechado")


    def test_dashboard_calculates_rankings_and_applies_expurgos(self) -> None:
        client, events = self.make_client()
        store = LigaEntregaReportStore(Path(self.tmp.name) / "reports")
        store.store_batch(
            routine="030805_LIGA",
            files={
                "PATOS_22_09.csv": (
                    "Data;Mapa;CdMot;CdAju1;CdAju2;KmEntr;KmSai;KmPrev;TempoPrev;HrSai;HrEntr;Entregas;CxCarreg;CxEntreg\n"
                    "22092026;123;7302;7218;9999;150;100;50;10:00;07:10;17:10;10;1;1\n"
                    "22092026;124;7302;7218;0;340;200;120;10:00;07:20;17:20;10;1;1\n"
                    "22092026;125;7302;7218;0;430;340;90;10:00;07:40;17:40;10;1;1\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="031120_BOT",
            files={
                "03.11.20_PATOS_SET.csv": (
                    "Fase;Mapa;DtOper;HrOper;Motorista\n"
                    "Saida;123;22/09/2026;07:10;7302\nEntrada;123;22/09/2026;17:10;7302\n"
                    "Saida;124;22/09/2026;07:20;7302\nEntrada;124;22/09/2026;17:20;7302\n"
                    "Saida;125;22/09/2026;08:00;7302\nEntrada;125;22/09/2026;18:00;7302\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="031129_LIGA",
            files={
                "03.11.29_PATOS_SET.csv": (
                    "Data;Mapa;Motorista;Nome Motorista;Ajudante 1;Nome Ajudante 1;Ajudante 2;Nome Ajudante 2;Nome Superv. Rota;Placa\n"
                    "22/09/2026;123;7302;ADRIANO DINIZ PAULO;7218;MARCIO NUNES ALVES;9999;Fora da Liga;Sup;AAA1A11\n"
                    "22/09/2026;124;7302;ADRIANO DINIZ PAULO;7218;MARCIO NUNES ALVES;0;;Sup;AAA1A11\n"
                    "22/09/2026;125;7302;ADRIANO DINIZ PAULO;7218;MARCIO NUNES ALVES;0;;Sup;AAA1A11\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="030237",
            files={
                "03.02.37_PATOS_SET.csv": (
                    "Status;Cliente;Dt. Operacao;Motorista;ajudante-1;ajudante-2\n"
                    "N;501;22/09/2026;7302;7218;0\nN;502;22/09/2026;7302;7218;0\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="030224_RESUMO_LIGA",
            files={"03.02.24_PATOS_SET.csv": b"Responsabilidade;Notas;Valor;Volume\nTOTAL GERAL FATURADO; ;1000;250\n"},
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="030224_AJUDANTE_LIGA",
            files={"03.02.24_PATOS_SET.csv": b"Nota;Serie;Data;Ajudante 1;Ajudante 2\n1;A;22/09/2026;7218;0\n"},
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="030224_MOTORISTA_LIGA",
            files={"03.02.24_PATOS_SET.csv": b"Nota;Serie;Data;Motorista;Cod. Cliente;Nome Cliente;Valor;Desc. Motivo;Cod. Motivo\n1;A;22/09/2026;7302;501;Cliente Um;10;Motivo;1\n"},
            reference_date="2026-09-22",
        )
        exp = client.post(
            "/api/admin/liga-entrega/expurgos",
            json={"tipo": "devolucao", "competencia": "2026-09", "filial": "PATOS", "data": "2026-09-22", "cliente": "000501", "motivo": "teste"},
        )
        self.assertEqual(exp.status_code, 200, exp.text)

        response = client.get("/api/admin/liga-entrega/dashboard", params={"competencia": "2026-09"})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["summary"]["rotas"], 3)
        first_route = next(item for item in payload["rotas"] if item["mapa"] == "123")
        self.assertEqual(first_route["hr_sai"], "07:10")
        self.assertEqual(first_route["hr_ent"], "17:10")
        self.assertEqual(payload["summary"]["devolucoes"], 0)
        self.assertEqual(payload["summary"]["devolucoes_expurgadas"], 1)
        self.assertEqual(payload["expurgos"]["items"][0]["aplicados"], 1)
        motorista = payload["rankings"]["motoristas"][0]
        self.assertEqual(motorista["cod"], "7302")
        self.assertEqual(motorista["pos"], 1)
        self.assertEqual(motorista["devol"], 0)
        self.assertEqual(motorista["expurgos"]["devolucao"], 1)
        self.assertNotIn("check_pct", motorista)
        self.assertGreaterEqual(payload["summary"]["motoristas_ativos"], 1)
        self.assertGreaterEqual(payload["summary"]["motoristas_elegiveis"], 1)
        self.assertEqual(payload["operacao"]["rotas"], 3)
        self.assertEqual(payload["operacao"]["entregas_hl"], 250.0)
        self.assertEqual(events[-1]["event_type"], "admin_liga_dashboard")

        km_exp = client.post(
            "/api/admin/liga-entrega/expurgos",
            json={"tipo": "km", "escopo": "equipe", "competencia": "2026-09", "filial": "PATOS", "data": "2026-09-22", "mapa": "124", "motivo": "km incorreto"},
        )
        self.assertEqual(km_exp.status_code, 200, km_exp.text)
        recalculated = client.get("/api/admin/liga-entrega/dashboard", params={"competencia": "2026-09"}).json()
        recalculated_driver = next(row for row in recalculated["rankings"]["motoristas"] if row["cod"] == "7302")
        recalculated_helper = next(row for row in recalculated["rankings"]["ajudantes"] if row["cod"] == "7218")
        self.assertEqual(recalculated_driver["km_desv"], 0.0)
        self.assertEqual(recalculated_driver["expurgos"]["km"], 1)
        self.assertEqual(recalculated_helper["km_desv"], 0.0)
        self.assertEqual(recalculated_helper["expurgos"]["km"], 1)
        self.assertFalse(any(row["cod"] == "9999" for row in recalculated["rankings"]["ajudantes"]))

    def test_dashboard_uses_resumo_pdv_totals_across_filiais(self) -> None:
        client, _events = self.make_client()
        store = LigaEntregaReportStore(Path(self.tmp.name) / "reports")
        store.store_batch(
            routine="030224_RESUMO_LIGA",
            files={
                "03.02.24_PATOS_SET.csv": (
                    "Responsabilidade;PDVs;Valor;Volume\n"
                    "TOTAL GERAL DEVOLUCOES;125;85477,03;109,09\n"
                    "TOTAL GERAL DEVOLUCOES AGEND.;0;0;0\n"
                    "TOTAL GERAL FATURADO;7072;10110068,92;13084,45\n"
                    "TOTAL GERAL FATURADO AGENDADOS;1723;0;0\n"
                ).encode("utf-8"),
                "03.02.24_SUME_SET.csv": (
                    "Responsabilidade;PDVs;Valor;Volume\n"
                    "TOTAL GERAL DEVOLUCOES;34;36514,02;64,18\n"
                    "TOTAL GERAL DEVOLUCOES AGEND.;0;0;0\n"
                    "TOTAL GERAL FATURADO;2058;3086067,28;4198,04\n"
                    "TOTAL GERAL FATURADO AGENDADOS;610;0;0\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="030224_MOTORISTA_LIGA",
            files={
                "03.02.24_PATOS_SET.csv": b"Nota;Serie;Data;Motorista;Cod. Cliente;Valor\n1;A;22/09/2026;7302;501;10\n",
                "03.02.24_SUME_SET.csv": b"Nota;Serie;Data;Motorista;Cod. Cliente;Valor\n2;A;22/09/2026;9085;601;20\n",
            },
            reference_date="2026-09-22",
        )
        store.store_batch(
            routine="030237",
            files={
                "03.02.37_PATOS_SET.csv": b"Status;Cliente\nN;501\n",
                "03.02.37_SUME_SET.csv": b"Status;Cliente\nN;601\n",
            },
            reference_date="2026-09-22",
        )

        response = client.get("/api/admin/liga-entrega/dashboard", params={"competencia": "2026-09"})
        self.assertEqual(response.status_code, 200, response.text)
        operacao = response.json()["operacao"]
        self.assertEqual(operacao["devolucoes_pdvs"], 159)
        self.assertEqual(operacao["entregas_pdvs"], 9130)
        self.assertEqual(operacao["devolucao_pdv_pct"], 1.74)
        self.assertEqual(operacao["devolucoes_volume_hl"], 173.27)
        self.assertEqual(operacao["devolucao_hl_pct"], 1.0)
        self.assertEqual(operacao["devolucoes_valor"], 121991.05)
        self.assertEqual(operacao["filiais"]["PATOS"]["devolucoes_pdvs"], 125)
        self.assertEqual(operacao["filiais"]["SUME"]["devolucoes_pdvs"], 34)

    def test_dashboard_applies_irismark_auxiliary_sume_assignment(self) -> None:
        client, _events = self.make_client()
        store = LigaEntregaReportStore(Path(self.tmp.name) / "reports")
        store.store_batch(
            routine="030805_LIGA",
            files={
                "SUME_23_09.csv": (
                    "Data;Mapa;CdMot;CdAju1;CdAju2;KmEntr;KmSai;KmPrev;TempoPrev;HrSai;HrEntr;Entregas\n"
                    "23092026;123;9085;9062;9070;110;100;100;10:00;07:00;17:00;12\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-23",
        )
        store.store_batch(
            routine="031129_LIGA",
            files={
                "03.11.29_SUME_SET.csv": (
                    "Data;Mapa;Motorista;Nome Motorista;Ajudante 1;Nome Ajudante 1;Ajudante 2;Nome Ajudante 2;Placa\n"
                    "23/09/2026;123;9085;VALDECI SOARES DE LIMA;9062;GENILSON JOSE DE SOUSA;9070;LEONALDO NUNES DA SILVA;AAA5824\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-23",
        )

        response = client.get("/api/admin/liga-entrega/dashboard", params={"competencia": "2026-09"})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertIn("9076", payload["rotas"][0]["aju"])
        irismark = next(row for row in payload["rankings"]["ajudantes"] if row["cod"] == "9076")
        self.assertEqual(irismark["rotas"], 1)

    def test_irismark_auxiliary_does_not_apply_to_other_filial_or_driver(self) -> None:
        client, _events = self.make_client()
        store = LigaEntregaReportStore(Path(self.tmp.name) / "reports")
        store.store_batch(
            routine="030805_LIGA",
            files={
                "PATOS_23_09.csv": (
                    "Data;Mapa;CdMot;CdAju1;CdAju2;KmEntr;KmSai;KmPrev\n"
                    "23092026;123;9085;9062;9070;110;100;100\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-23",
        )

        payload = client.get("/api/admin/liga-entrega/dashboard", params={"competencia": "2026-09"}).json()
        self.assertNotIn("9076", payload["rotas"][0]["aju"])

    def test_irismark_auxiliary_uses_plate_when_030805_route_is_missing(self) -> None:
        client, _events = self.make_client()
        store = LigaEntregaReportStore(Path(self.tmp.name) / "reports")
        store.store_batch(
            routine="031129_LIGA",
            files={
                "03.11.29_SUME_SET.csv": (
                    "Data;Mapa;Motorista;Nome Motorista;Ajudante 1;Nome Ajudante 1;Ajudante 2;Nome Ajudante 2;Placa\n"
                    "17/09/2026;28626;9087;JOSE ROBSON RIBEIRO DO NASCIMENTO;9070;LEONALDO NUNES DA SILVA;0;;SKZ8I57\n"
                ).encode("utf-8"),
            },
            reference_date="2026-09-17",
        )

        payload = client.get("/api/admin/liga-entrega/dashboard", params={"competencia": "2026-09"}).json()
        route = next(item for item in payload["rotas"] if item["mapa"] == "28626")
        self.assertIn("9076", route["aju"])
        self.assertEqual(route["data"], "2026-09-17")

    def test_irismark_auxiliary_covers_all_scale_dates(self) -> None:
        from bot_api.services.liga_entrega_irismark_aux import IRISMARK_AUXILIARY_PLATES

        expected = {
            ("2026-09-01", "SKZ8I57"), ("2026-09-01", "SKZ7H38"),
            ("2026-09-02", "SKZ8I17"), ("2026-09-02", "RLS8A29"),
            ("2026-09-03", "SKZ7H38"), ("2026-09-04", "RLR8F99"),
            ("2026-09-15", "SKZ8I57"), ("2026-09-17", "SKZ8I57"),
            ("2026-09-21", "SKZ8I57"), ("2026-09-22", "SKZ7H38"),
            ("2026-09-23", "SKZ7H38"), ("2026-09-24", "SKZ7H38"),
        }
        actual = {(data, plate) for comp, data, filial, plate in IRISMARK_AUXILIARY_PLATES if comp == "2026-09" and filial == "SUME"}
        self.assertEqual(actual, expected)

    def test_upsert_list_and_delete_expurgo(self) -> None:
        client, events = self.make_client()

        response = client.post(
            "/api/admin/liga-entrega/expurgos",
            json={
                "tipo": "km",
                "competencia": "2026-09",
                "filial": "PATOS",
                "data": "2026-09-22",
                "mapa": "12345",
                "motivo": "km digitado errado",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        item_id = response.json()["item"]["id"]

        listed = client.get("/api/admin/liga-entrega/expurgos", params={"competencia": "2026-09"})
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["total"], 1)

        deleted = client.delete(f"/api/admin/liga-entrega/expurgos/{item_id}")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse(deleted.json()["item"]["active"])
        self.assertEqual([event["event_type"] for event in events], ["admin_liga_expurgo_upsert", "admin_liga_expurgos_list", "admin_liga_expurgo_delete"])

    def test_persists_monthly_team_status(self) -> None:
        client, events = self.make_client()
        response = client.put(
            "/api/admin/liga-entrega/equipe/100",
            json={"competencia": "2026-09", "status": "ferias"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["item"]["status"], "ferias")
        self.assertEqual(events[-1]["event_type"], "admin_liga_equipe_status")

    def test_persists_monthly_out_of_league_status(self) -> None:
        client, _events = self.make_client()
        response = client.put(
            "/api/admin/liga-entrega/equipe/100",
            json={"competencia": "2026-09", "status": "fora_liga"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["item"]["status"], "fora_liga")

    def test_dashboard_pdf_exports_the_selected_ranking(self) -> None:
        client, events = self.make_client()

        response = client.get(
            "/api/admin/liga-entrega/dashboard/pdf",
            params={"view": "motoristas", "competencia": "2026-09"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn("liga-entrega-motoristas-2026-09.pdf", response.headers["content-disposition"])
        self.assertEqual(events[-1]["event_type"], "admin_liga_dashboard_pdf")

        helper_response = client.get(
            "/api/admin/liga-entrega/dashboard/pdf",
            params={"view": "ajudantes", "competencia": "2026-09"},
        )
        self.assertEqual(helper_response.status_code, 200, helper_response.text)
        self.assertTrue(helper_response.content.startswith(b"%PDF"))
        self.assertIn("liga-entrega-ajudantes-2026-09.pdf", helper_response.headers["content-disposition"])


if __name__ == "__main__":
    unittest.main()
