from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from workers.promax_client import PromaxApiUnavailable, PromaxClient, normalize_status
from workers.promax_runner import (
    PromaxRunResult,
    PromaxRunner,
    PromaxRunnerConfig,
    terminate_process_tree,
)
from workers.promax_worker import (
    PromaxVisualAutomationLock,
    PromaxWorker,
    WorkerConfig,
    _control_flag,
    _current_reference_date,
    redact_log_message,
)
from workers.promax_worker import _promax_030206_publication_dir


class _FakeVisualLock:
    def __init__(self, acquire_result: bool = True) -> None:
        self.acquire_result = acquire_result
        self.acquire_calls: list[dict[str, object]] = []
        self.release_calls = 0

    def acquire(self, metadata: object = None) -> bool:
        self.acquire_calls.append(dict(metadata or {}))
        return self.acquire_result

    def release(self) -> None:
        self.release_calls += 1


class _FakeResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload
        self.closed = False

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def close(self) -> None:
        self.closed = True


class _FakeProcess:
    def __init__(self, *, pid: int = 4321, return_code: int = 0) -> None:
        self.pid = pid
        self.return_code = return_code
        self.stdout = io.StringIO("linha stdout\n")
        self.stderr = io.StringIO("linha stderr\n")
        self._polls = 0

    def poll(self) -> int | None:
        self._polls += 1
        if self._polls < 2:
            return None
        return self.return_code

    def wait(self, timeout: float | None = None) -> int:
        return self.return_code


class PromaxClientTests(unittest.TestCase):
    def test_client_uses_worker_token_and_claim_contract(self) -> None:
        requests: list[object] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            requests.append(request)
            return _FakeResponse({"ok": True, "job": None})

        client = PromaxClient(
            base_url="http://127.0.0.1:8080/",
            token="secret-token",
            worker_id="worker-1",
            pid=123,
            opener=opener,
        )

        self.assertIsNone(client.claim())
        request = requests[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:8080/api/internal/promax/next-job/claim")
        self.assertEqual(request.get_header("X-promax-worker-token"), "secret-token")
        self.assertEqual(
            json.loads(request.data),
            {"worker_id": "worker-1", "pid": 123, "lease_seconds": 120},
        )

    def test_worker_requests_use_final_namespace_and_normalize_status(self) -> None:
        captured: list[tuple[str, dict[str, object]]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append(
                (
                    request.full_url,
                    json.loads(request.data) if request.data is not None else {},
                )
            )
            return _FakeResponse({"ok": True})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            opener=opener,
        )

        client.finish(
            "job-1",
            "lease-token",
            status="completed",
            result={"return_code": 0, "message": "Publicacao concluida."},
        )
        client.heartbeat_job("job-1", "lease-token")
        client.log(
            "job-1",
            "lease-token",
            "erro",
            level="error",
            data={"stream": "stderr"},
        )
        client.control("job-1")

        self.assertEqual(captured[0][1]["status"], "success")
        self.assertEqual(captured[0][1]["result"]["exit_code"], 0)
        self.assertEqual(captured[0][1]["result"]["message"], "Publicacao concluida.")
        self.assertEqual(captured[0][1]["lease_token"], "lease-token")
        self.assertEqual(captured[1][1]["lease_token"], "lease-token")
        self.assertEqual(captured[2][1]["data"]["stream"], "stderr")
        self.assertIn("/api/internal/promax/jobs/job-1/finish", captured[0][0])
        self.assertIn("/api/internal/promax/jobs/job-1/heartbeat", captured[1][0])
        self.assertIn("/api/internal/promax/jobs/job-1/log", captured[2][0])
        self.assertIn(
            "/api/internal/promax/control?worker_id=worker&job_id=job-1",
            captured[3][0],
        )

    def test_client_rejects_whitespace_only_log_message(self) -> None:
        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
        )

        with self.assertRaisesRegex(ValueError, "must not be empty"):
            client.log("job-1", "lease-token", " \r\n")

    def test_client_uploads_boleto_pdf_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"imported": 1}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            timeout_seconds=10,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_boleto_pdf(
            job_id="job-1",
            lease_token="lease-token",
            filial="3",
            filename="03,02,06_2210003.pdf",
            pdf_bytes=b"%PDF-1.4\nconteudo",
            reference_date="2026-07-20",
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/boletos/import")
        payload = captured[0][1]
        self.assertEqual(captured[0][2], 120)
        self.assertEqual(payload["worker_id"], "worker")
        self.assertEqual(payload["job_id"], "job-1")
        self.assertEqual(payload["lease_token"], "lease-token")
        self.assertEqual(payload["filial"], "3")
        self.assertEqual(payload["filename"], "03,02,06_2210003.pdf")
        self.assertEqual(base64.b64decode(payload["file_base64"]), b"%PDF-1.4\nconteudo")

    def test_client_uploads_liga_entrega_files_with_period(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"file_count": 1}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_liga_entrega_files(
            job_id="job-1",
            lease_token="lease-token",
            routine="030805_LIGA",
            files={"PATOS_06_10.csv": b"Mapa;Data\n1;06/10/2026\n"},
            reference_date="2026-10-06",
            period="fechado",
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/liga-entrega/import")
        payload = captured[0][1]
        self.assertEqual(captured[0][2], 120)
        self.assertEqual(payload["period"], "fechado")
        self.assertEqual(payload["reference_date"], "2026-10-06")
        self.assertEqual(payload["routine"], "030805_LIGA")

    def test_client_uploads_inadimplencia_csvs_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"file_count": 2}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            timeout_seconds=10,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_inadimplencia_csvs(
            job_id="job-1",
            lease_token="lease-token",
            files={
                "2026-07 Sousa.csv": b"Cliente;Valor\n1;10\n",
                "2026-07 Patos.csv": b"Cliente;Valor\n2;20\n",
            },
            reference_date="2026-07-20",
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/inadimplencia/import")
        payload = captured[0][1]
        self.assertEqual(captured[0][2], 120)
        self.assertEqual(payload["worker_id"], "worker")
        self.assertEqual(payload["job_id"], "job-1")
        self.assertEqual(payload["lease_token"], "lease-token")
        self.assertEqual(payload["reference_date"], "2026-07-20")
        self.assertEqual([item["filename"] for item in payload["files"]], ["2026-07 Sousa.csv", "2026-07 Patos.csv"])
        self.assertEqual(base64.b64decode(payload["files"][0]["file_base64"]), b"Cliente;Valor\n1;10\n")

    def test_client_uploads_comodatos_csvs_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"file_count": 1}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_comodatos_csvs(
            job_id="job-1",
            lease_token="lease-token",
            files={"020220 bot - Sousa.csv": b"Cliente;Valor\n1;10\n"},
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/comodatos/import")
        self.assertEqual(captured[0][2], 120)
        self.assertEqual(captured[0][1]["files"][0]["filename"], "020220 bot - Sousa.csv")

    def test_client_uploads_dclientes_csv_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"rows": 10}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_dclientes_csv(
            job_id="job-1",
            lease_token="lease-token",
            filename="0105070402 bot - dClientes.csv",
            csv_bytes=b"Cliente;Valor\n1;10\n",
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/dclientes/import")
        self.assertEqual(captured[0][2], 120)
        self.assertEqual(captured[0][1]["files"][0]["filename"], "0105070402 bot - dClientes.csv")

    def test_client_uploads_documentacao_csvs_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"file_count": 1}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_documentacao_csvs(
            job_id="job-1",
            lease_token="lease-token",
            files={"031702 bot - nomeUnidade031702_0640001.csv": b"Cliente;Valor\n1;10\n"},
            reference_date="2026-07-27",
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/documentacao/import")
        self.assertEqual(captured[0][2], 120)
        payload = captured[0][1]
        self.assertEqual(payload["reference_date"], "2026-07-27")
        self.assertEqual(payload["files"][0]["filename"], "031702 bot - nomeUnidade031702_0640001.csv")

    def test_client_uploads_colaboradores_csvs_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"rows": 1}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )
        client.import_colaboradores_csvs(
            job_id="job-1",
            lease_token="lease-token",
            files={"Motoristas_PATOS.csv": b"Codigo;Nome\n"},
        )
        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/colaboradores/import")
        self.assertEqual(captured[0][1]["files"][0]["filename"], "Motoristas_PATOS.csv")

    def test_client_uploads_critica_csvs_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"file_count": 1, "rows": 2}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_critica_csvs(
            job_id="job-1",
            lease_token="lease-token",
            files={"030111 bot - Patos.csv": b"Filial Origem;Valor\n3;10\n"},
            reference_date="2026-07-20",
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/critica/import")
        self.assertEqual(captured[0][2], 120)
        payload = captured[0][1]
        self.assertEqual(payload["worker_id"], "worker")
        self.assertEqual(payload["job_id"], "job-1")
        self.assertEqual(payload["lease_token"], "lease-token")
        self.assertEqual(payload["reference_date"], "2026-07-20")
        self.assertEqual(payload["files"][0]["filename"], "030111 bot - Patos.csv")
        self.assertEqual(base64.b64decode(payload["files"][0]["file_base64"]), b"Filial Origem;Valor\n3;10\n")

    def test_client_uploads_020304_csv_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"rows": 2, "pdf_bytes": 100}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_estoque_020304_csv(
            job_id="job-1",
            lease_token="lease-token",
            filial="3",
            filename="02,03,04_2210003.csv",
            csv_bytes=b"Grade;Cod;Descricao\n1;2;Produto\n",
            reference_date="2026-07-23",
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/estoque/import")
        self.assertEqual(captured[0][2], 120)
        payload = captured[0][1]
        self.assertEqual(payload["filial"], "3")
        self.assertEqual(payload["filename"], "02,03,04_2210003.csv")
        self.assertEqual(payload["reference_date"], "2026-07-23")
        self.assertEqual(base64.b64decode(payload["file_base64"]), b"Grade;Cod;Descricao\n1;2;Produto\n")

    def test_client_uploads_031120_csv_to_internal_import_route(self) -> None:
        captured: list[tuple[str, dict[str, object], float]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append((request.full_url, json.loads(request.data), timeout))
            return _FakeResponse({"ok": True, "result": {"rows": 12}})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            boleto_import_timeout_seconds=120,
            opener=opener,
        )

        client.import_relatorio_031120_csv(
            job_id="job-1",
            lease_token="lease-token",
            filial="3",
            filename="031120 bot - nomeUnidade031120_2210003.csv",
            csv_bytes=b"Mapa;Data\n1;24/08/2026\n",
            reference_date="2026-08-24",
        )

        self.assertEqual(captured[0][0], "http://localhost:8080/api/internal/promax/031120/import")
        self.assertEqual(captured[0][2], 120)
        payload = captured[0][1]
        self.assertEqual(payload["filial"], "3")
        self.assertEqual(payload["filename"], "031120 bot - nomeUnidade031120_2210003.csv")
        self.assertEqual(payload["reference_date"], "2026-08-24")
        self.assertEqual(base64.b64decode(payload["file_base64"]), b"Mapa;Data\n1;24/08/2026\n")

    def test_control_flag_accepts_stop_job_ids_contract(self) -> None:
        payload = {
            "control": {
                "stop_job_ids": ["job-1", "job-2"],
                "cancel_requested": False,
            }
        }

        self.assertTrue(
            _control_flag(payload, key="cancel_requested", job_id="job-2")
        )
        self.assertFalse(
            _control_flag(payload, key="cancel_requested", job_id="job-3")
        )

    def test_worker_heartbeat_forwards_dynamic_catalog(self) -> None:
        captured: list[dict[str, object]] = []

        def opener(request: object, *, timeout: float) -> _FakeResponse:
            captured.append(json.loads(request.data))
            return _FakeResponse({"ok": True})

        client = PromaxClient(
            base_url="http://localhost:8080",
            token="token",
            worker_id="worker",
            pid=321,
            opener=opener,
        )

        client.heartbeat(
            details={
                "catalog": {
                    "categories": {
                        "obz": {
                            "name": "OBZ",
                            "routines": [{"id": "0512", "name": "Rotina 0512"}],
                        }
                    }
                }
            }
        )

        self.assertIn("obz", captured[0]["details"]["catalog"]["categories"])

    def test_worker_does_not_claim_job_when_visual_lock_is_busy(self) -> None:
        lock = _FakeVisualLock(acquire_result=False)
        client = Mock()
        worker = PromaxWorker(
            config=WorkerConfig(
                api_url="http://localhost:8080",
                token="token",
                worker_id="worker",
                driver_dir="C:/driver",
                python_executable="C:/driver/venv/Scripts/python.exe",
                lease_seconds=960,
            ),
            client=client,
            runner=Mock(),
            visual_lock=lock,
        )

        self.assertFalse(worker.run_once())
        client.claim.assert_not_called()
        client.heartbeat.assert_called_once()
        heartbeat_details = client.heartbeat.call_args.kwargs["details"]
        self.assertEqual(heartbeat_details["visual_lock"]["state"], "busy")
        self.assertEqual(lock.release_calls, 0)

    def test_worker_releases_visual_lock_after_claimed_job(self) -> None:
        lock = _FakeVisualLock(acquire_result=True)
        client = Mock()
        client.claim.return_value = {
            "id": "job-1",
            "lease_token": "lease-token",
            "job_type": "fluxo_caixa",
            "payload": {"category": "fluxo_caixa", "routines": ["140506"]},
        }
        runner = Mock()
        runner.run.return_value = PromaxRunResult(status="success", return_code=0, child_pid=123)
        worker = PromaxWorker(
            config=WorkerConfig(
                api_url="http://localhost:8080",
                token="token",
                worker_id="worker",
                driver_dir="C:/driver",
                python_executable="C:/driver/venv/Scripts/python.exe",
                lease_seconds=960,
            ),
            client=client,
            runner=runner,
            visual_lock=lock,
        )

        self.assertTrue(worker.run_once())
        self.assertEqual(lock.release_calls, 1)
        runner.run.assert_called_once()
        client.finish.assert_called_once()

    def test_visual_automation_lock_blocks_second_holder_until_release(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            lock_path = str(Path(temp_dir) / "promax_visual.lock")
            first = PromaxVisualAutomationLock(path=lock_path)
            second = PromaxVisualAutomationLock(path=lock_path)

            self.assertTrue(first.acquire({"worker_id": "worker-1"}))
            self.assertFalse(second.acquire({"worker_id": "worker-2"}))
            first.release()
            self.assertTrue(second.acquire({"worker_id": "worker-2"}))
            second.release()

    def test_030206_import_gate_handles_completed_status(self) -> None:
        worker = object.__new__(PromaxWorker)
        result = PromaxRunResult(status="completed", return_code=0, child_pid=123)

        worker._import_030206_boletos_if_needed(
            {"payload": {"routines": ["120601_BOT"]}},
            "job-1",
            "lease-token",
            result,
        )

    def test_030206_publication_dir_prefers_driver_metadata(self) -> None:
        source_dir = _promax_030206_publication_dir(
            {
                "metadata": {
                    "publication_mapping": {
                        r"C:\Relatorios\030206 bot": r"\\servidor\financeiro\Bot Zap\030206",
                    }
                }
            }
        )

        self.assertEqual(str(source_dir), r"\\servidor\financeiro\Bot Zap\030206")

    def test_030206_publication_dir_has_no_project_fallback(self) -> None:
        self.assertIsNone(_promax_030206_publication_dir({}))

    def test_worker_config_extends_lease_for_boleto_import_timeout(self) -> None:
        with patch.dict(
            os.environ,
            {
                "PROMAX_WORKER_TOKEN": "token",
                "PROMAX_WORKER_LEASE_SECONDS": "120",
                "PROMAX_WORKER_BOLETO_IMPORT_TIMEOUT_SECONDS": "300",
            },
        ):
            config = WorkerConfig.from_env()

        self.assertEqual(config.boleto_import_timeout_seconds, 900)
        self.assertEqual(config.lease_seconds, 960)

    def test_030206_import_renews_job_lease_around_each_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            for unit in ("0640001", "0640002"):
                (source_dir / f"03,02,06_{unit}.pdf").write_bytes(f"%PDF-1.4\nconteudo {unit}".encode("ascii"))
                os.utime(source_dir / f"03,02,06_{unit}.pdf", (1785157200, 1785157200))
            client = Mock()
            client.import_boleto_pdf.return_value = {"ok": True, "result": {"imported": 1}}
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_030206_boletos_if_needed(
                {
                    "payload": {
                        "routines": ["030206_BOT"],
                        "units": ["0640001", "0640002"],
                        "end_date": "2026-07-21",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {
                                str(source_dir.parent / "030206 bot"): str(source_dir),
                            }
                        }
                    },
                ),
            )

        self.assertEqual(client.import_boleto_pdf.call_count, 2)
        self.assertEqual(client.heartbeat_job.call_count, 4)
        self.assertEqual(
            [call.kwargs["filial"] for call in client.import_boleto_pdf.call_args_list],
            ["1", "2"],
        )
        self.assertEqual(client.import_boleto_pdf.call_args_list[0].kwargs["reference_date"], _current_reference_date())

    def test_030206_import_blocks_duplicate_pdf_for_different_units(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            duplicate_pdf = b"%PDF-1.4\nmesmo boleto"
            for unit in ("2210004", "3480005"):
                (source_dir / f"03,02,06_{unit}.pdf").write_bytes(duplicate_pdf)
            client = Mock()
            client.import_boleto_pdf.return_value = {"ok": True, "result": {"imported": 1}}
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_030206_boletos_if_needed(
                {
                    "payload": {
                        "routines": ["030206_BOT"],
                        "units": ["2210004", "3480005"],
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {
                                str(source_dir.parent / "030206 bot"): str(source_dir),
                            }
                        }
                    },
                ),
            )

        client.import_boleto_pdf.assert_called_once()
        self.assertEqual(client.import_boleto_pdf.call_args.kwargs["filial"], "4")
        duplicate_log = [
            call for call in client.log.call_args_list
            if call.kwargs.get("data", {}).get("event") == "promax_030206_auto_import_duplicate_pdf"
        ]
        self.assertEqual(len(duplicate_log), 1)
        self.assertEqual(duplicate_log[0].kwargs["data"]["unit"], "3480005")

    def test_120601_bot_imports_all_csvs_in_one_batch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "2026-07 Sousa.csv").write_bytes(b"Cliente;Valor\n1;10\n")
            (source_dir / "2026-07 Patos.csv").write_bytes(b"Cliente;Valor\n2;20\n")
            client = Mock()
            client.import_inadimplencia_csvs.return_value = {
                "ok": True,
                "result": {"file_count": 2, "rows": 2, "batch_id": 42},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_120601_inadimplencia_if_needed(
                {
                    "payload": {
                        "routines": ["120601_BOT"],
                        "units": ["0640001", "2210003"],
                        "end_date": "2026-07-21",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {
                                str(source_dir.parent / "120601 bot"): str(source_dir),
                            }
                        }
                    },
                ),
            )

        client.import_inadimplencia_csvs.assert_called_once()
        call_kwargs = client.import_inadimplencia_csvs.call_args.kwargs
        self.assertEqual(call_kwargs["reference_date"], _current_reference_date())
        self.assertEqual(sorted(call_kwargs["files"]), ["2026-07 Patos.csv", "2026-07 Sousa.csv"])
        self.assertEqual(client.heartbeat_job.call_count, 2)

    def test_020304_bot_imports_stock_csvs_by_unit(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "02,03,04_2210003.csv").write_bytes(b"Grade;Cod;Descricao\n1;2;Produto\n")
            (source_dir / "02,03,04_2210004.csv").write_bytes(b"Grade;Cod;Descricao\n1;3;Produto\n")
            client = Mock()
            client.import_estoque_020304_csv.return_value = {
                "ok": True,
                "result": {"rows": 2, "pdf_bytes": 100, "batch_id": 46},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_020304_estoque_if_needed(
                {
                    "payload": {
                        "routines": ["020304_BOT"],
                        "units": ["2210003", "2210004"],
                        "end_date": "2026-07-23",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "020304 bot"): str(source_dir)}
                        }
                    },
                ),
            )

        self.assertEqual(client.import_estoque_020304_csv.call_count, 2)
        call_kwargs = client.import_estoque_020304_csv.call_args_list[0].kwargs
        self.assertEqual(call_kwargs["filial"], "3")
        self.assertEqual(call_kwargs["reference_date"], _current_reference_date())
        self.assertEqual(client.heartbeat_job.call_count, 4)

    def test_020304_bot_import_accepts_base_routine_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "02,03,04_2210003.csv").write_bytes(b"Grade;Cod;Descricao\n1;2;Produto\n")
            client = Mock()
            client.import_estoque_020304_csv.return_value = {
                "ok": True,
                "result": {"rows": 2, "batch_id": 46},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_020304_estoque_if_needed(
                {
                    "payload": {
                        "routines": ["020304"],
                        "units": ["2210003"],
                        "end_date": "2026-07-23",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "020304 bot"): str(source_dir)}
                        }
                    },
                ),
            )

        client.import_estoque_020304_csv.assert_called_once()
        self.assertEqual(client.import_estoque_020304_csv.call_args.kwargs["filial"], "3")

    def test_020304_bot_imports_when_publication_mapping_identifies_stock_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "020304 bot - nomeUnidade020304_2210003.csv").write_bytes(
                b"Grade;Cod;Descricao\n1;2;Produto\n"
            )
            client = Mock()
            client.import_estoque_020304_csv.return_value = {
                "ok": True,
                "result": {"rows": 2, "batch_id": 46},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_020304_estoque_if_needed(
                {
                    "payload": {
                        "category": "bot_zap",
                        "units": ["2210003"],
                        "end_date": "2026-07-23",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "020304 bot"): str(source_dir)}
                        }
                    },
                ),
            )

        client.import_estoque_020304_csv.assert_called_once()
        self.assertEqual(client.import_estoque_020304_csv.call_args.kwargs["filial"], "3")

    def test_031120_bot_imports_csvs_by_unit(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "031120 bot - nomeUnidade031120_2210003.csv").write_bytes(
                b"Mapa;Data\n1;24/08/2026\n"
            )
            (source_dir / "031120 bot - nomeUnidade031120_2210004.csv").write_bytes(
                b"Mapa;Data\n2;24/08/2026\n"
            )
            client = Mock()
            client.import_relatorio_031120_csv.return_value = {
                "ok": True,
                "result": {"rows": 12, "batch_id": 48},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_031120_relatorio_if_needed(
                {
                    "payload": {
                        "routines": ["031120_BOT"],
                        "units": ["2210003", "2210004"],
                        "end_date": "2026-08-24",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "031120 bot"): str(source_dir)}
                        }
                    },
                ),
            )

        self.assertEqual(client.import_relatorio_031120_csv.call_count, 2)
        call_kwargs = client.import_relatorio_031120_csv.call_args_list[0].kwargs
        self.assertEqual(call_kwargs["filial"], "3")
        self.assertEqual(call_kwargs["reference_date"], _current_reference_date())
        self.assertEqual(client.heartbeat_job.call_count, 4)

    def test_liga_entrega_upload_uses_reports_root_fallback_without_publication_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "RELATORIOS"
            source_dir = reports_root / "03.08.05"
            source_dir.mkdir(parents=True)
            (source_dir / "PATOS_21_09.csv").write_bytes(b"rota;valor\n1;10\n")

            client = Mock()
            client.import_liga_entrega_files.return_value = {
                "ok": True,
                "result": {"routine": "030805_LIGA", "file_count": 1},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            with patch.dict(os.environ, {"PROMAX_LIGA_ENTREGA_REPORTS_ROOT": str(reports_root)}):
                worker._upload_liga_entrega_reports_if_needed(
                    {"payload": {"routines": ["030805_LIGA"], "publish": True}},
                    "job-1",
                    "lease-token",
                    PromaxRunResult(
                        status="success",
                        return_code=0,
                        child_pid=123,
                        details={"run_started_at_epoch": 1.0},
                    ),
                )

        client.import_liga_entrega_files.assert_called_once()
        call_kwargs = client.import_liga_entrega_files.call_args.kwargs
        self.assertEqual(call_kwargs["routine"], "030805_LIGA")
        self.assertEqual(call_kwargs["period"], "atual")
        self.assertEqual(list(call_kwargs["files"].keys()), ["PATOS_21_09.csv"])
        self.assertEqual(client.heartbeat_job.call_count, 2)

    def test_liga_bi_upload_normalizes_promax_inf_exports_to_csv(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "RELATORIOS"
            source_dir = reports_root / "17.06"
            source_dir.mkdir(parents=True)
            (source_dir / "17.06_PATOS_2026_10.inf").write_bytes(
                b"Puxada;Base;Ano;Mes;Valor Mes\n00747530;0649;2026;10;72\n"
            )

            client = Mock()
            client.import_liga_entrega_files.return_value = {
                "ok": True,
                "result": {"routine": "1706_BI_INDICADORES", "file_count": 1},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            with patch.dict(os.environ, {"PROMAX_LIGA_ENTREGA_REPORTS_ROOT": str(reports_root)}):
                worker._upload_liga_entrega_reports_if_needed(
                    {"payload": {"routines": ["1706_BI_INDICADORES"], "publish": True}},
                    "job-1",
                    "lease-token",
                    PromaxRunResult(
                        status="success",
                        return_code=0,
                        child_pid=123,
                        details={"run_started_at_epoch": 1.0},
                    ),
                )

        client.import_liga_entrega_files.assert_called_once()
        call_kwargs = client.import_liga_entrega_files.call_args.kwargs
        self.assertEqual(call_kwargs["routine"], "1706_BI_INDICADORES")
        self.assertEqual(list(call_kwargs["files"].keys()), ["PATOS_2026_10.csv"])

    def test_liga_bi_upload_reads_hygienized_month_folder_for_all_operations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "RELATORIOS"
            source_dir = reports_root / "17.06" / "17.06 - BI - MES"
            source_dir.mkdir(parents=True)
            for name in ("PATOS_DEZ.csv", "CACULE_DEZ.csv"):
                (source_dir / name).write_bytes(b"Puxada;Base;Ano;Mes;Valor Mes\n00747530;0649;2026;12;72\n")

            client = Mock()
            client.import_liga_entrega_files.return_value = {"ok": True, "result": {"routine": "1706_BI_INDICADORES", "file_count": 2}}
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            with patch.dict(os.environ, {"PROMAX_LIGA_ENTREGA_REPORTS_ROOT": str(reports_root)}):
                worker._upload_liga_entrega_reports_if_needed(
                    {"payload": {"routines": ["1706_BI_INDICADORES"], "publish": True}},
                    "job-1",
                    "lease-token",
                    PromaxRunResult(status="success", return_code=0, child_pid=123, details={"run_started_at_epoch": 1.0}),
                )

        client.import_liga_entrega_files.assert_called_once()
        call_kwargs = client.import_liga_entrega_files.call_args.kwargs
        self.assertEqual(call_kwargs["routine"], "1706_BI_INDICADORES")
        self.assertEqual(sorted(call_kwargs["files"].keys()), ["CACULE_DEZ.csv", "PATOS_DEZ.csv"])

    def test_liga_entrega_upload_resolves_031149_alias_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "RELATORIOS"
            source_dir = reports_root / "031149"
            source_dir.mkdir(parents=True)
            (source_dir / "03.11.49.02_PATOS_SET.csv").write_bytes(b"Mapa;Cidade\n1;Patos\n")

            client = Mock()
            client.import_liga_entrega_files.return_value = {
                "ok": True,
                "result": {"routine": "03114902_BOT", "file_count": 1},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            with patch.dict(os.environ, {"PROMAX_LIGA_ENTREGA_REPORTS_ROOT": str(reports_root)}):
                worker._upload_liga_entrega_reports_if_needed(
                    {"payload": {"routines": ["03114902_BOT"], "publish": True}},
                    "job-1",
                    "lease-token",
                    PromaxRunResult(
                        status="success",
                        return_code=0,
                        child_pid=123,
                        details={"run_started_at_epoch": 1.0},
                    ),
                )

        client.import_liga_entrega_files.assert_called_once()
        call_kwargs = client.import_liga_entrega_files.call_args.kwargs
        self.assertEqual(call_kwargs["routine"], "03114902_BOT")
        self.assertEqual(list(call_kwargs["files"].keys()), ["03.11.49.02_PATOS_SET.csv"])

    def test_liga_entrega_uploads_resumo_030224(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports_root = Path(temp_dir) / "RELATORIOS"
            source_dir = reports_root / "03.02.24" / "Resumo"
            source_dir.mkdir(parents=True)
            (source_dir / "03.02.24_PATOS_OUT.csv").write_bytes(b"Data;Volume\n06/10/2026;10\n")

            client = Mock()
            client.import_liga_entrega_files.return_value = {
                "ok": True,
                "result": {"routine": "030224_RESUMO_LIGA", "file_count": 1},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            with patch.dict(os.environ, {"PROMAX_LIGA_ENTREGA_REPORTS_ROOT": str(reports_root)}):
                worker._upload_liga_entrega_reports_if_needed(
                    {"payload": {"routines": ["030224_RESUMO_LIGA"], "publish": True}},
                    "job-1",
                    "lease-token",
                    PromaxRunResult(status="success", return_code=0, child_pid=123, details={"run_started_at_epoch": 1.0}),
                )

        call_kwargs = client.import_liga_entrega_files.call_args.kwargs
        self.assertEqual(call_kwargs["routine"], "030224_RESUMO_LIGA")
        self.assertEqual(list(call_kwargs["files"].keys()), ["03.02.24_PATOS_OUT.csv"])


    def test_020220_bot_imports_comodatos_csvs_in_one_batch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "020220 bot - Sousa.csv").write_bytes(b"Cliente;Valor\n1;10\n")
            client = Mock()
            client.import_comodatos_csvs.return_value = {
                "ok": True,
                "result": {"file_count": 1, "rows": 5, "batch_id": 43},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_020220_comodatos_if_needed(
                {"payload": {"routines": ["020220_BOT"], "end_date": "2026-07-21"}},
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {"publication_mapping": {str(source_dir.parent / "020220 bot"): str(source_dir)}},
                    },
                ),
            )

        client.import_comodatos_csvs.assert_called_once()
        self.assertEqual(client.heartbeat_job.call_count, 2)

    def test_030237_giro_importa_um_csv_por_chamada(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "01-2026 Sume.csv").write_bytes(b"Filial;Cliente;Produto\n4;1;2\n")
            (source_dir / "01-2026 Patos.csv").write_bytes(b"Filial;Cliente;Produto\n3;1;2\n")
            client = Mock()
            client.import_030237_csvs.return_value = {"ok": True, "result": {"arquivos": 1, "ignorados": 0, "rows": 1}}
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_030237_giro_if_needed(
                {
                    "payload": {
                        "category": "bot_zap",
                        "groups": [{"category": "bot_zap", "routines": ["030237_GIRO"]}],
                        "end_date": "2026-01-31",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {"publication_mapping": {str(source_dir.parent / "030237 bot"): str(source_dir)}},
                    },
                ),
            )

        self.assertEqual(client.import_030237_csvs.call_count, 2)
        enviados = [len(chamada.kwargs["files"]) for chamada in client.import_030237_csvs.call_args_list]
        self.assertEqual(enviados, [1, 1])

    def test_020220_bot_imports_only_csvs_created_by_current_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            old_path = source_dir / "020220 bot - antigo.csv"
            current_path = source_dir / "020220 bot - atual.csv"
            old_path.write_bytes(b"Cliente;Valor\n1;10\n")
            current_path.write_bytes(b"Cliente;Valor\n2;20\n")
            os.utime(old_path, (100, 100))
            os.utime(current_path, (300, 300))
            client = Mock()
            client.import_comodatos_csvs.return_value = {"ok": True, "result": {"rows": 1}}
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_020220_comodatos_if_needed(
                {"payload": {"routines": ["020220_BOT"]}},
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 200.0,
                        "metadata": {"publication_mapping": {str(source_dir.parent / "020220 bot"): str(source_dir)}},
                    },
                ),
            )

        client.import_comodatos_csvs.assert_called_once()
        self.assertEqual(
            list(client.import_comodatos_csvs.call_args.kwargs["files"]),
            ["020220 bot - atual.csv"],
        )

    def test_0105070402_bot_imports_latest_dclientes_csv(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            old_path = source_dir / "0105070402 bot - velho.csv"
            new_path = source_dir / "0105070402 bot - novo.csv"
            old_path.write_bytes(b"Cliente;Valor\n1;10\n")
            new_path.write_bytes(b"Cliente;Valor\n2;20\n")
            os.utime(old_path, (1, 1))
            os.utime(new_path, (2, 2))
            client = Mock()
            client.import_dclientes_csv.return_value = {
                "ok": True,
                "result": {"rows": 500, "batch_id": 44},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_0105070402_dclientes_if_needed(
                {"payload": {"routines": ["0105070402_BOT"], "end_date": "2026-07-21"}},
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "0105070402 bot"): str(source_dir)}
                        }
                    },
                ),
            )

        client.import_dclientes_csv.assert_called_once()
        self.assertEqual(client.import_dclientes_csv.call_args.kwargs["filename"], "0105070402 bot - novo.csv")
        self.assertEqual(client.heartbeat_job.call_count, 2)

    def test_031702_bot_imports_documentacao_csvs_in_one_batch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "031702 bot - nomeUnidade031702_0640001.csv").write_bytes(b"Cliente;Valor\n1;10\n")
            client = Mock()
            client.import_documentacao_csvs.return_value = {
                "ok": True,
                "result": {"file_count": 1, "rows": 6, "batch_id": 47},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_031702_documentacao_if_needed(
                {"payload": {"routines": ["031702_BOT"], "end_date": "2026-07-27"}},
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {"publication_mapping": {str(source_dir.parent / "031702 bot"): str(source_dir)}},
                    },
                ),
            )

        client.import_documentacao_csvs.assert_called_once()
        self.assertEqual(
            sorted(client.import_documentacao_csvs.call_args.kwargs["files"]),
            ["031702 bot - nomeUnidade031702_0640001.csv"],
        )
        self.assertEqual(client.import_documentacao_csvs.call_args.kwargs["reference_date"], _current_reference_date())
        self.assertEqual(client.heartbeat_job.call_count, 2)

    def test_0120_bot_imports_motoristas_e_ajudantes_no_cadastro(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            motoristas = root / "01200147 bot"
            ajudantes = root / "01200148 bot"
            motoristas.mkdir()
            ajudantes.mkdir()
            (motoristas / "Motoristas_PATOS.csv").write_bytes(b"Codigo;Nome;Habilitacao;CPF;Status\n")
            (ajudantes / "Ajudantes_PATOS.csv").write_bytes(b"Codigo;Nome Ajudante;CPF;Status\n")
            client = Mock()
            client.import_colaboradores_csvs.return_value = {"ok": True, "result": {"rows": 2}}
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(root),
                    python_executable=str(root / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_0120_colaboradores_if_needed(
                {"payload": {"routines": ["01200147_BOT", "01200148_BOT"]}},
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {
                                str(root / "x" / "01200147 bot"): str(motoristas),
                                str(root / "x" / "01200148 bot"): str(ajudantes),
                            }
                        },
                    },
                ),
            )

        enviados = [sorted(call.kwargs["files"]) for call in client.import_colaboradores_csvs.call_args_list]
        self.assertEqual(enviados, [["Motoristas_PATOS.csv"], ["Ajudantes_PATOS.csv"]])

    def test_0120_bot_ignora_rotina_nao_selecionada(self) -> None:
        client = Mock()
        worker = PromaxWorker(
            config=WorkerConfig(
                api_url="http://localhost:8080",
                token="token",
                worker_id="worker",
                driver_dir="/tmp",
                python_executable="/tmp/python.exe",
                lease_seconds=360,
                boleto_import_timeout_seconds=300,
            ),
            client=client,
            runner=Mock(),
            catalog_provider=None,
        )
        worker._import_0120_colaboradores_if_needed(
            {"payload": {"routines": ["031702_BOT"]}},
            "job-1",
            "lease-token",
            PromaxRunResult(status="success", return_code=0, child_pid=1, details={}),
        )
        client.import_colaboradores_csvs.assert_not_called()

    def test_030111_bot_imports_critica_csvs_by_unit(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "030111 bot - nomeUnidade030111_2210003.csv").write_bytes(b"Filial Origem;Valor\n3;10\n")
            (source_dir / "030111 bot - nomeUnidade030111_2210004.csv").write_bytes(b"Filial Origem;Valor\n4;20\n")
            (source_dir / "030111 bot - nomeUnidade030111_0640001.csv").write_bytes(b"Filial Origem;Valor\n1;30\n")
            for csv_path in source_dir.glob("*.csv"):
                os.utime(csv_path, (1785157200, 1785157200))
            client = Mock()
            client.import_critica_csvs.return_value = {
                "ok": True,
                "result": {"file_count": 1, "rows": 2, "batch_id": 45},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_030111_critica_if_needed(
                {
                    "payload": {
                        "routines": ["030111_BOT"],
                        "units": ["2210003", "2210004"],
                        "end_date": "2026-07-21",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "030111 bot"): str(source_dir)}
                        }
                    },
                ),
            )

        self.assertEqual(client.import_critica_csvs.call_count, 2)
        uploaded_files = [
            next(iter(call.kwargs["files"]))
            for call in client.import_critica_csvs.call_args_list
        ]
        self.assertEqual(
            uploaded_files,
            [
                "030111 bot - nomeUnidade030111_2210003.csv",
                "030111 bot - nomeUnidade030111_2210004.csv",
            ],
        )
        self.assertEqual(client.import_critica_csvs.call_args_list[0].kwargs["reference_date"], _current_reference_date())
        self.assertEqual(client.heartbeat_job.call_count, 4)

    def test_030111_bot_import_accepts_grouped_base_routine_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "030111 bot - nomeUnidade030111_0640001.csv").write_bytes(b"Filial Origem;Valor\n1;30\n")
            client = Mock()
            client.import_critica_csvs.return_value = {
                "ok": True,
                "result": {"file_count": 1, "rows": 2, "batch_id": 45},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_030111_critica_if_needed(
                {
                    "payload": {
                        "groups": [{"category": "bot_zap", "routines": ["030111"]}],
                        "units": ["0640001"],
                        "end_date": "2026-07-21",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "030111 bot"): str(source_dir)}
                        }
                    },
                ),
            )

        client.import_critica_csvs.assert_called_once()
        self.assertEqual(next(iter(client.import_critica_csvs.call_args.kwargs["files"])), "030111 bot - nomeUnidade030111_0640001.csv")

    def test_030111_bot_imports_when_publication_mapping_identifies_critica_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            (source_dir / "030111 bot - nomeUnidade030111_2210003.csv").write_bytes(b"Filial Origem;Valor\n3;10\n")
            client = Mock()
            client.import_critica_csvs.return_value = {
                "ok": True,
                "result": {"file_count": 1, "rows": 2, "batch_id": 45},
            }
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_030111_critica_if_needed(
                {
                    "payload": {
                        "category": "bot_zap",
                        "units": ["2210003"],
                        "end_date": "2026-07-21",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "030111 bot"): str(source_dir)}
                        }
                    },
                ),
            )

        client.import_critica_csvs.assert_called_once()
        self.assertEqual(next(iter(client.import_critica_csvs.call_args.kwargs["files"])), "030111 bot - nomeUnidade030111_2210003.csv")

    def test_030111_bot_skips_unit_marked_as_no_content_even_if_old_csv_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            stale_csv = source_dir / "030111 bot - nomeUnidade030111_2210003.csv"
            stale_csv.write_bytes(b"Filial Origem;Valor\n3;10\n")
            client = Mock()
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_030111_critica_if_needed(
                {
                    "payload": {
                        "routines": ["030111_BOT"],
                        "units": ["2210003"],
                        "end_date": "2026-08-29",
                    }
                },
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="partial_success",
                    return_code=10,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 1.0,
                        "no_content_units": ["2210003"],
                        "metadata": {
                            "publication_mapping": {str(source_dir.parent / "030111 bot"): str(source_dir)}
                        },
                    },
                ),
            )

        client.import_critica_csvs.assert_not_called()

    def test_030111_bot_does_not_import_csv_older_than_current_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            stale_csv = source_dir / "030111 bot - nomeUnidade030111_2210003.csv"
            stale_csv.write_bytes(b"Filial Origem;Valor\n3;10\n")
            os.utime(stale_csv, (100, 100))
            client = Mock()
            worker = PromaxWorker(
                config=WorkerConfig(
                    api_url="http://localhost:8080",
                    token="token",
                    worker_id="worker",
                    driver_dir=str(source_dir),
                    python_executable=str(source_dir / "python.exe"),
                    lease_seconds=360,
                    boleto_import_timeout_seconds=300,
                ),
                client=client,
                runner=Mock(),
                catalog_provider=None,
            )

            worker._import_030111_critica_if_needed(
                {"payload": {"routines": ["030111_BOT"], "units": ["2210003"]}},
                "job-1",
                "lease-token",
                PromaxRunResult(
                    status="success",
                    return_code=0,
                    child_pid=123,
                    details={
                        "run_started_at_epoch": 200.0,
                        "metadata": {"publication_mapping": {str(source_dir.parent / "030111 bot"): str(source_dir)}},
                    },
                ),
            )

        client.import_critica_csvs.assert_not_called()


class PromaxPartialSyncTests(unittest.TestCase):
    def test_partial_result_is_retained_and_retried_after_temporary_api_failure(self) -> None:
        client = Mock()
        client.sync_financeiro_fechamento_mapa.side_effect = PromaxApiUnavailable("temporariamente fora")
        worker = PromaxWorker(
            config=WorkerConfig(
                api_url="http://localhost:8080",
                token="token",
                worker_id="worker",
                driver_dir="C:/driver",
                python_executable="C:/driver/python.exe",
                lease_seconds=960,
            ),
            client=client,
            runner=Mock(),
            visual_lock=_FakeVisualLock(),
        )
        job = {
            "id": "job-fechamento",
            "lease_token": "lease",
            "job_type": "fechamento_mapa",
            "payload": {
                "operation": "fechamento-mapa",
                "mapa": "94041",
                "filial": "3",
                "data": "2026-09-05",
            },
        }
        worker._pending_partial_results["job-fechamento"] = []

        worker._handle_partial_result_event(
            job,
            "job-fechamento",
            "lease",
            {
                "event": "promax_partial_result",
                "sync_scope": "030302",
                "routine": "030302",
                "metadata": {"resultado_fisico": {"status": "SUCESSO"}},
            },
        )

        self.assertEqual(len(worker._pending_partial_results["job-fechamento"]), 1)
        client.sync_financeiro_fechamento_mapa.side_effect = None
        client.sync_financeiro_fechamento_mapa.return_value = {
            "ok": True,
            "conferencia": {"itens": 3, "itens_gravados": 3},
        }
        worker._sync_pending_partial_results(job, "job-fechamento", "lease")
        self.assertEqual(worker._pending_partial_results["job-fechamento"], [])


class PromaxRunnerTests(unittest.TestCase):
    def _config(self, root: Path) -> PromaxRunnerConfig:
        driver_dir = root / "driver"
        driver_dir.mkdir()
        (driver_dir / "cli.py").write_text("", encoding="ascii")
        python_executable = root / "python.exe"
        python_executable.write_bytes(b"")
        return PromaxRunnerConfig.from_values(
            driver_dir=driver_dir,
            python_executable=python_executable,
            heartbeat_interval_seconds=1,
            control_interval_seconds=1,
        )

    def test_runner_uses_fixed_command_without_shell(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            process = _FakeProcess()
            popen = Mock(return_value=process)
            ticks = iter([0.0, 0.0, 0.0, 2.0, 2.0, 2.0])
            runner = PromaxRunner(
                config,
                popen_factory=popen,
                monotonic=lambda: next(ticks, 3.0),
                wall_time=lambda: 1234.5,
                platform="nt",
            )
            lines: list[tuple[str, str]] = []

            result = runner.run(
                {
                    "id": "job-1",
                    "job_type": "fluxo_caixa",
                    "payload": {
                        "category": "fluxo_caixa",
                        "routines": ["140506", "120606"],
                        "units": ["030117", "030118"],
                        "start_date": "2026-07-01",
                        "end_date": "2026-07-18",
                        "send_dates": True,
                        "publish": False,
                    },
                },
                on_line=lambda stream, line: lines.append((stream, line)),
                heartbeat=lambda: None,
                cancel_requested=lambda: False,
            )

        command = popen.call_args.args[0]
        self.assertEqual(
            command,
            [
                str(config.python_executable),
                str(config.cli_path),
                "relatorios",
                "--perfil",
                "fluxo_caixa",
                "--data-inicial",
                "2026-07-01",
                "--data-final",
                "2026-07-18",
                "--rotinas",
                "140506",
                "120606",
                "--unidade",
                "030117",
                "--unidade",
                "030118",
                "--somente-baixar",
                "--job-id",
                "job-1",
            ],
        )
        self.assertIs(popen.call_args.kwargs["shell"], False)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.details["run_started_at_epoch"], 1234.5)
        self.assertIn(("stdout", "linha stdout"), lines)
        self.assertIn(("stderr", "linha stderr"), lines)

    def test_runner_terminates_process_after_maximum_runtime(self) -> None:
        class HangingProcess:
            def __init__(self) -> None:
                self.pid = 9876
                self.stdout = io.StringIO("")
                self.stderr = io.StringIO("")
                self.done = False

            def poll(self):
                return 1 if self.done else None

            def wait(self, timeout=None):
                self.done = True
                return 1

            def kill(self):
                self.done = True

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            driver_dir = root / "driver"
            driver_dir.mkdir()
            (driver_dir / "cli.py").write_text("", encoding="ascii")
            python_executable = root / "python.exe"
            python_executable.write_bytes(b"")
            config = PromaxRunnerConfig.from_values(
                driver_dir=driver_dir,
                python_executable=python_executable,
                heartbeat_interval_seconds=1,
                control_interval_seconds=1,
                max_runtime_seconds=1,
            )
            taskkill = Mock()
            ticks = iter([0.0, 2.0, 3.0, 4.0])
            runner = PromaxRunner(
                config,
                popen_factory=Mock(return_value=HangingProcess()),
                monotonic=lambda: next(ticks, 5.0),
                taskkill_runner=taskkill,
                platform="nt",
            )

            result = runner.run(
                {"id": "job-timeout", "payload": {"category": "adf", "routines": ["030237"]}},
                on_line=lambda *_args: None,
                heartbeat=lambda: None,
                cancel_requested=lambda: False,
            )

        self.assertEqual(result.status, "failed")
        self.assertIn("tempo limite", result.error.lower())
        taskkill.assert_called()

    def test_runner_omits_dates_unless_send_dates_is_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-default-dates",
                    "payload": {
                        "category": "adf",
                        "routines": ["030237"],
                        "units": [],
                        "start_date": "2026-07-01",
                        "end_date": "2026-07-18",
                        "send_dates": False,
                        "publish": True,
                    },
                }
            )

        self.assertNotIn("--data-inicial", command)
        self.assertNotIn("--data-final", command)

    def test_runner_writes_grade_input_and_uses_controlled_command(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)
            command = runner.build_command(
                {
                    "id": "grade-job-1",
                    "job_type": "lancamento_grade",
                    "payload": {
                        "operation": "lancamento_grade",
                        "unidade": "6",
                        "lancamento": {"armazem": "01", "deposito": "01", "data_movimento": "08/10/2026", "itens": [{"codigo": "22177", "sku": 2}]},
                    },
                }
            )
            self.assertIn("lancamento-grade", command)
            self.assertIn("--job-id", command)
            payload_path = Path(command[command.index("--arquivo") + 1])
            self.assertTrue(payload_path.is_file())
            self.assertIn('"codigo": "22177"', payload_path.read_text(encoding="utf-8"))

    def test_runner_writes_order_input_and_uses_controlled_command(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "pedido-job-1",
                    "job_type": "digitacao_030104",
                    "payload": {
                        "operation": "digitacao_030104",
                        "unidade": "2210003",
                        "digitacao": {
                            "unidade": "2210003",
                            "pedidos": [
                                {
                                    "vendedor": "107",
                                    "cliente": "12345",
                                    "itens": [{"produto": "988", "quantidade": 2}],
                                }
                            ],
                        },
                    },
                }
            )

            self.assertIn("digitacao-030104", command)
            self.assertEqual(command[command.index("--unidade") + 1], "2210003")
            payload_path = Path(command[command.index("--arquivo") + 1])
            self.assertTrue(payload_path.is_file())
            self.assertIn('"vendedor": "107"', payload_path.read_text(encoding="utf-8"))

    def test_runner_writes_fiscal_note_input_and_uses_controlled_command(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)
            nota = {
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

            command = runner.build_command(
                {
                    "id": "11111111-1111-4111-8111-111111111111",
                    "job_type": "emissao_nota_fiscal_diversas",
                    "payload": {
                        "site": "promax",
                        "operation": "emissao_nota_fiscal_diversas",
                        "unidade": "2210003",
                        "nota": nota,
                    },
                }
            )

            self.assertEqual(command[2], "nota-fiscal-diversas")
            self.assertEqual(command[command.index("--unidade") + 1], "2210003")
            self.assertEqual(command[command.index("--job-id") + 1], "11111111-1111-4111-8111-111111111111")
            # Os dados da nota ficam no arquivo, nunca na linha de comando.
            self.assertNotIn("3007", command)
            payload_path = Path(command[command.index("--arquivo") + 1])
            self.assertEqual(payload_path.parent, config.driver_dir / "data" / "job_inputs")
            self.assertEqual(json.loads(payload_path.read_text(encoding="utf-8")), nota)

    def test_runner_rejects_fiscal_note_with_conflicting_unit_or_missing_data(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runner = PromaxRunner(self._config(Path(temp_dir)))
            base = {
                "id": "11111111-1111-4111-8111-111111111111",
                "job_type": "emissao_nota_fiscal_diversas",
            }

            with self.assertRaisesRegex(ValueError, "conflicting unit"):
                runner.build_command(
                    {
                        **base,
                        "payload": {
                            "operation": "emissao_nota_fiscal_diversas",
                            "unidade": "2210003",
                            "nota": {"unidade": "0640001"},
                        },
                    }
                )
            with self.assertRaisesRegex(ValueError, "payload.nota"):
                runner.build_command({**base, "payload": {"operation": "emissao_nota_fiscal_diversas"}})
            with self.assertRaisesRegex(ValueError, "Invalid Promax fiscal note job"):
                runner.build_command(
                    {**base, "payload": {"operation": "emissao_nota_fiscal_diversas", "nota": {}}, "job_type": "reports"}
                )

    def test_runner_ignores_zero_ponto_apoio_for_fechamento_mapa(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-fechamento",
                    "job_type": "fechamento_mapa",
                    "payload": {
                        "operation": "fechamento-mapa",
                        "mapa": "93709",
                        "unidade": "2210003",
                        "modo": "completo",
                        "ponto_apoio": "0",
                    },
                }
            )

        self.assertNotIn("--ponto-apoio", command)

    def test_runner_uses_km_fallback_as_km_atual_for_fechamento_mapa(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-fechamento",
                    "job_type": "fechamento_mapa",
                    "payload": {
                        "operation": "fechamento-mapa",
                        "mapa": "94154",
                        "unidade": "2210003",
                        "modo": "completo",
                        "km_inicial": "195234",
                        "km_prev": "307",
                        "km_fallback_atual": "195541",
                    },
                }
            )

        self.assertEqual(command[command.index("--km-atual") + 1], "195541")
        self.assertEqual(command[command.index("--km-inicial") + 1], "195234")
        self.assertEqual(command[command.index("--km-prev") + 1], "307")

    def test_runner_closes_browser_on_unattended_closure_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)
            command = runner.build_command(
                {
                    "id": "job-fechamento",
                    "job_type": "fechamento_mapa",
                    "payload": {
                        "operation": "fechamento-mapa",
                        "mapa": "93709",
                        "unidade": "2210003",
                        "modo": "completo",
                        "fechar_ao_falhar": True,
                    },
                }
            )

        self.assertIn("--fechar-ao-falhar", command)

    def test_runner_passes_data_to_fechamento_mapa(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-fechamento",
                    "job_type": "fechamento_mapa",
                    "payload": {
                        "operation": "fechamento-mapa",
                        "mapa": "94041",
                        "unidade": "2210003",
                        "modo": "financeiro",
                        "data": "2026-09-04",
                    },
                }
            )

        self.assertEqual(command[command.index("--data") + 1], "2026-09-04")

    def test_runner_uses_routine_date_for_fechamento_mapa_cli(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-fechamento",
                    "job_type": "fechamento_mapa",
                    "payload": {
                        "operation": "fechamento-mapa",
                        "mapa": "94041",
                        "unidade": "2210003",
                        "modo": "prestacao",
                        "data": "2026-09-04",
                        "data_rotina": "2026-09-01",
                    },
                }
            )

        self.assertEqual(command[command.index("--data") + 1], "2026-09-01")

    def test_runner_allows_prestacao_030322_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-prestacao",
                    "job_type": "fechamento_mapa",
                    "payload": {
                        "operation": "fechamento-mapa",
                        "mapa": "94041",
                        "unidade": "2210003",
                        "modo": "prestacao",
                        "data": "2026-09-04",
                    },
                }
            )

        self.assertEqual(command[command.index("--modo") + 1], "prestacao")
        self.assertEqual(command[command.index("--data") + 1], "2026-09-04")

    def test_runner_allows_030303_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-030303",
                    "job_type": "fechamento_mapa",
                    "payload": {
                        "operation": "fechamento-mapa",
                        "mapa": "94041",
                        "unidade": "2210003",
                        "modo": "030303",
                        "data": "2026-09-04",
                    },
                }
            )

        self.assertEqual(command[command.index("--modo") + 1], "030303")
        self.assertEqual(command[command.index("--data") + 1], "2026-09-04")

    def test_runner_accepts_dynamic_profile_with_safe_identifiers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-obz",
                    "payload": {
                        "category": "obz",
                        "routines": ["0512", "150501"],
                        "units": [],
                        "publish": True,
                    },
                }
            )

        self.assertEqual(command[command.index("--perfil") + 1], "obz")
        routines_index = command.index("--rotinas")
        self.assertEqual(command[routines_index + 1 : routines_index + 3], ["0512", "150501"])

    def test_runner_uses_dedicated_fechamento_entrypoint_for_botzapfechamento(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-botzapfechamento",
                    "job_type": "botzapfechamento",
                    "payload": {
                        "category": "botzapfechamento",
                        "routines": ["150501"],
                        "units": ["2210003"],
                        "publish": True,
                    },
                }
            )

        self.assertIn("fechamento", command)
        self.assertNotIn("relatorios", command)
        self.assertEqual(command[command.index("--perfil") + 1], "botzapfechamento")
        self.assertEqual(command[command.index("--rotinas") + 1], "150501")
        self.assertEqual(command[command.index("--unidade") + 1], "2210003")

    def test_runner_prioritizes_botzapfechamento_category_over_stale_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-botzapfechamento-stale-profile",
                    "job_type": "relatorios",
                    "payload": {
                        "profile": "relatorios",
                        "category": "botzapfechamento",
                        "groups": [{"category": "botzapfechamento", "routines": ["0513"]}],
                        "units": ["0640001"],
                        "publish": True,
                    },
                }
            )

        self.assertIn("fechamento", command)
        self.assertNotIn("relatorios", command)
        self.assertEqual(command[command.index("--perfil") + 1], "botzapfechamento")
        self.assertEqual(command[command.index("--rotinas") + 1], "0513")

    def test_runner_uses_group_routines_for_current_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-grouped",
                    "job_type": "bot_zap",
                    "payload": {
                        "category": "bot_zap",
                        "groups": [
                            {"category": "bot_zap", "routines": ["020304_BOT", "030111_BOT"]},
                            {"category": "adf", "routines": ["030237"]},
                        ],
                        "units": ["2210003"],
                        "publish": True,
                    },
                }
            )

        self.assertIn("--rotinas", command)
        routines_index = command.index("--rotinas")
        self.assertEqual(command[routines_index + 1 : routines_index + 3], ["020304_BOT", "030111_BOT"])
        self.assertNotIn("030237", command)

    def test_runner_builds_publication_reprocessing_command(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            command = runner.build_command(
                {
                    "id": "job-reprocess",
                    "job_type": "reprocess_publication",
                    "payload": {"operation": "reprocess_publication"},
                }
            )

        self.assertEqual(
            command,
            [
                str(config.python_executable),
                str(config.cli_path),
                "reprocessar-publicacao",
                "--job-id",
                "job-reprocess",
            ],
        )

    def test_runner_preserves_structured_partial_result_message(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            process = _FakeProcess(return_code=10)
            process.stdout = io.StringIO(
                json.dumps(
                    {
                        "event": "promax_job_result",
                        "job_id": "job-reprocess",
                        "operation": "reprocessar-publicacao",
                        "status": "SUCESSO_PARCIAL",
                        "message": "2/3 publicadas; 1 permanece pendente.",
                        "failed_units": ["3610008"],
                        "exit_code": 10,
                    }
                )
                + "\n"
            )
            ticks = iter([0.0, 0.0, 0.0, 2.0, 2.0, 2.0])
            lines: list[tuple[str, str]] = []
            runner = PromaxRunner(
                config,
                popen_factory=Mock(return_value=process),
                monotonic=lambda: next(ticks, 3.0),
                platform="nt",
            )

            result = runner.run(
                {
                    "id": "job-reprocess",
                    "job_type": "reprocess_publication",
                    "payload": {"operation": "reprocess_publication"},
                },
                on_line=lambda stream, line: lines.append((stream, line)),
                heartbeat=lambda: None,
                cancel_requested=lambda: False,
            )

        self.assertEqual(result.status, "partial_success")
        self.assertEqual(result.message, "2/3 publicadas; 1 permanece pendente.")
        self.assertEqual(result.details["failed_units"], ["3610008"])
        self.assertIn(
            ("stdout", "Resumo final: 2/3 publicadas; 1 permanece pendente."),
            lines,
        )

    def test_runner_rejects_unsafe_dynamic_profile_identifier(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            with self.assertRaisesRegex(ValueError, "Invalid Promax profile identifier"):
                runner.build_command(
                    {
                        "id": "job-invalid",
                        "payload": {
                            "category": "../obz",
                            "routines": ["0512"],
                            "units": [],
                            "publish": False,
                        },
                    }
                )

    def test_runner_rejects_non_boolean_send_dates(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            runner = PromaxRunner(config)

            with self.assertRaisesRegex(ValueError, "send_dates"):
                runner.build_command(
                    {
                        "id": "job-invalid-send-dates",
                        "payload": {
                            "category": "adf",
                            "routines": ["030237"],
                            "units": [],
                            "send_dates": "true",
                            "publish": False,
                        },
                    }
                )

    def test_cancel_uses_only_the_child_pid_tree(self) -> None:
        taskkill = Mock(return_value=subprocess.CompletedProcess([], 0))

        terminate_process_tree(9876, platform="nt", run=taskkill)

        self.assertEqual(
            taskkill.call_args.args[0],
            ["taskkill", "/PID", "9876", "/T", "/F"],
        )
        self.assertIs(taskkill.call_args.kwargs["shell"], False)
        self.assertNotIn("/IM", taskkill.call_args.args[0])

    def test_cancel_requested_kills_the_running_child_pid(self) -> None:
        class RunningProcess(_FakeProcess):
            def __init__(self) -> None:
                super().__init__(pid=2468, return_code=1)
                self.terminated = False

            def poll(self) -> int | None:
                return self.return_code if self.terminated else None

        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            process = RunningProcess()
            taskkill = Mock(
                side_effect=lambda *_args, **_kwargs: setattr(process, "terminated", True)
            )
            runner = PromaxRunner(
                config,
                popen_factory=Mock(return_value=process),
                monotonic=lambda: 0.0,
                taskkill_runner=taskkill,
                platform="nt",
            )

            result = runner.run(
                {
                    "id": "job-2",
                    "job_type": "fluxo_caixa",
                    "payload": {
                        "category": "fluxo_caixa",
                        "routines": ["140506"],
                        "units": ["030117"],
                        "publish": True,
                    },
                },
                on_line=lambda _stream, _line: None,
                heartbeat=lambda: None,
                cancel_requested=lambda: True,
            )

        self.assertEqual(
            taskkill.call_args.args[0],
            ["taskkill", "/PID", "2468", "/T", "/F"],
        )
        self.assertEqual(result.status, "cancelled")

    def test_cancel_requested_does_not_block_when_child_ignores_kill(self) -> None:
        class StubbornProcess(_FakeProcess):
            def __init__(self) -> None:
                super().__init__(pid=1357, return_code=1)
                self.wait_without_timeout_called = False

            def poll(self) -> int | None:
                return None

            def kill(self) -> None:
                return None

            def wait(self, timeout: float | None = None) -> int:
                if timeout is None:
                    self.wait_without_timeout_called = True
                    raise AssertionError("cancelamento nao deve aguardar indefinidamente")
                raise subprocess.TimeoutExpired(cmd="promax", timeout=timeout)

        with tempfile.TemporaryDirectory() as temp_dir:
            config = self._config(Path(temp_dir))
            process = StubbornProcess()
            taskkill = Mock(return_value=subprocess.CompletedProcess([], 0))
            runner = PromaxRunner(
                config,
                popen_factory=Mock(return_value=process),
                monotonic=lambda: 0.0,
                taskkill_runner=taskkill,
                platform="nt",
            )

            result = runner.run(
                {
                    "id": "job-3",
                    "job_type": "fluxo_caixa",
                    "payload": {
                        "category": "fluxo_caixa",
                        "routines": ["140506"],
                        "units": ["030117"],
                        "publish": True,
                    },
                },
                on_line=lambda _stream, _line: None,
                heartbeat=lambda: None,
                cancel_requested=lambda: True,
            )

        self.assertEqual(
            taskkill.call_args.args[0],
            ["taskkill", "/PID", "1357", "/T", "/F"],
        )
        self.assertFalse(process.wait_without_timeout_called)
        self.assertEqual(result.status, "cancelled")


class StatusNormalizationTests(unittest.TestCase):
    def test_status_aliases_are_normalized(self) -> None:
        cases = {
            "completed": "success",
            "OK": "success",
            "partial": "partial_success",
            "failure": "failed",
            "canceled": "cancelled",
            "cancel_requested": "cancelled",
            "terminated": "stopped",
        }
        for raw_status, expected in cases.items():
            with self.subTest(raw_status=raw_status):
                self.assertEqual(normalize_status(raw_status), expected)

    def test_unknown_status_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            normalize_status("mystery")

    def test_sensitive_values_are_redacted_from_worker_logs(self) -> None:
        message = "senha=abc123 Authorization: Bearer eyJhbGciOi token:xyz"

        redacted = redact_log_message(message)

        self.assertNotIn("abc123", redacted)
        self.assertNotIn("eyJhbGciOi", redacted)
        self.assertNotIn("xyz", redacted)


if __name__ == "__main__":
    unittest.main()
