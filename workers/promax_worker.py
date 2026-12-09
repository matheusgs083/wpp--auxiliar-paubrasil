from __future__ import annotations

import hashlib
import logging
import os
import re
import socket
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from .promax_client import PromaxApiError, PromaxApiUnavailable, PromaxClient, PromaxClientError, normalize_status
from .promax_catalog import discover_report_catalog
from .promax_runner import (
    PromaxRunResult,
    PromaxRunner,
    PromaxRunnerConfig,
    PromaxRunnerConfigurationError,
)


LOGGER = logging.getLogger("promax-worker")
PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROMAX_LOCAL_TIMEZONE = timezone(timedelta(hours=-3), name="America/Fortaleza")
# Pasta (dentro de RELATORIOS) onde o driver grava a 17.06 higienizada.
LIGA_BI_MES_FOLDER = "17.06/17.06 - BI - MES"
_ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SENSITIVE_LOG_PATTERN = re.compile(
    r"(?i)\b(password|senha|token|authorization|api[_-]?key|secret)"
    r"(\s*[:=]\s*)([^\s,;]+)"
)
_BEARER_LOG_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_PROMAX_030206_UNIT_FILIAL_DEFAULTS = {
    "0640001": "1",
    "0640002": "2",
    "2210003": "3",
    "2210004": "4",
    "3480005": "5",
    "3610006": "6",
    "3610007": "7",
    "3610008": "8",
}


@dataclass(frozen=True)
class WorkerConfig:
    api_url: str
    token: str
    worker_id: str
    driver_dir: str
    python_executable: str
    lease_seconds: int = 120
    http_timeout_seconds: float = 10.0
    heartbeat_interval_seconds: float = 15.0
    control_interval_seconds: float = 5.0
    poll_interval_seconds: float = 5.0
    backoff_initial_seconds: float = 2.0
    backoff_max_seconds: float = 60.0
    boleto_import_timeout_seconds: float = 900.0
    job_timeout_seconds: float = 1500.0
    visual_lock_enabled: bool = True
    visual_lock_file: str = ""
    liga_bi_indicators_dir: str = ""

    @classmethod
    def from_env(cls) -> WorkerConfig:
        default_driver_dir = PROJECT_ROOT.parent / "promax-web-driver"
        configured_driver_dir = Path(
            os.environ.get("PROMAX_DRIVER_DIR") or default_driver_dir
        ).expanduser()
        default_python = configured_driver_dir / "venv" / "Scripts" / "python.exe"
        if not default_python.is_file():
            default_python = configured_driver_dir / ".venv" / "Scripts" / "python.exe"
        api_url = (
            os.environ.get("PROMAX_API_BASE_URL")
            or os.environ.get("PROMAX_API_URL")
            or os.environ.get("PROMAX_WORKER_API_URL")
            or "http://127.0.0.1:8080"
        )
        boleto_import_timeout_seconds = _env_float(
            "PROMAX_WORKER_BOLETO_IMPORT_TIMEOUT_SECONDS",
            900.0,
        )
        boleto_import_timeout_seconds = max(boleto_import_timeout_seconds, 900.0)
        lease_seconds = _env_int("PROMAX_WORKER_LEASE_SECONDS", 120)
        lease_seconds = max(lease_seconds, min(int(boleto_import_timeout_seconds) + 60, 3600))
        return cls(
            api_url=api_url,
            token=os.environ.get("PROMAX_WORKER_TOKEN", ""),
            worker_id=os.environ.get("PROMAX_WORKER_ID", socket.gethostname()),
            driver_dir=str(configured_driver_dir),
            python_executable=os.environ.get("PROMAX_PYTHON", str(default_python)),
            lease_seconds=lease_seconds,
            http_timeout_seconds=_env_float("PROMAX_WORKER_HTTP_TIMEOUT_SECONDS", 10.0),
            heartbeat_interval_seconds=_env_float("PROMAX_WORKER_HEARTBEAT_SECONDS", 15.0),
            control_interval_seconds=_env_float("PROMAX_WORKER_CONTROL_SECONDS", 5.0),
            poll_interval_seconds=_env_float("PROMAX_WORKER_POLL_SECONDS", 5.0),
            backoff_initial_seconds=_env_float("PROMAX_WORKER_BACKOFF_INITIAL_SECONDS", 2.0),
            backoff_max_seconds=_env_float("PROMAX_WORKER_BACKOFF_MAX_SECONDS", 60.0),
            boleto_import_timeout_seconds=boleto_import_timeout_seconds,
            job_timeout_seconds=_env_float("PROMAX_WORKER_JOB_TIMEOUT_SECONDS", 1500.0),
            visual_lock_enabled=_env_bool("PROMAX_VISUAL_LOCK_ENABLED", True),
            visual_lock_file=os.environ.get("PROMAX_VISUAL_LOCK_FILE", ""),
            liga_bi_indicators_dir=os.environ.get("PROMAX_LIGA_BI_INDICATORS_DIR", ""),
        )

    def validate(self) -> None:
        if self.lease_seconds < 15 or self.lease_seconds > 3600:
            raise ValueError("PROMAX_WORKER_LEASE_SECONDS must be between 15 and 3600.")
        if self.boleto_import_timeout_seconds <= 0:
            raise ValueError("PROMAX_WORKER_BOLETO_IMPORT_TIMEOUT_SECONDS must be positive.")
        if self.boleto_import_timeout_seconds > self.lease_seconds:
            raise ValueError(
                "PROMAX_WORKER_BOLETO_IMPORT_TIMEOUT_SECONDS must not exceed the active job lease."
            )
        if self.job_timeout_seconds <= 0:
            raise ValueError("PROMAX_WORKER_JOB_TIMEOUT_SECONDS must be positive.")
        if self.poll_interval_seconds <= 0:
            raise ValueError("PROMAX_WORKER_POLL_SECONDS must be positive.")
        if self.backoff_initial_seconds <= 0:
            raise ValueError("PROMAX_WORKER_BACKOFF_INITIAL_SECONDS must be positive.")
        if self.backoff_max_seconds < self.backoff_initial_seconds:
            raise ValueError(
                "PROMAX_WORKER_BACKOFF_MAX_SECONDS must be at least the initial backoff."
            )


class VisualAutomationLock(Protocol):
    def acquire(self, metadata: Mapping[str, Any] | None = None) -> bool:
        ...

    def release(self) -> None:
        ...


class PromaxVisualAutomationLock:
    def __init__(self, *, path: str = "", enabled: bool = True) -> None:
        self.enabled = bool(enabled)
        self.path = _resolve_lock_path(path, filename="promax_visual.lock")
        self._handle: BinaryIO | None = None

    def acquire(self, metadata: Mapping[str, Any] | None = None) -> bool:
        if not self.enabled:
            return True
        if self._handle is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        if not _try_lock_first_byte(handle):
            handle.close()
            return False
        self._handle = handle
        self._write_metadata(metadata)
        return True

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            handle.seek(0)
            _unlock_first_byte(handle)
        finally:
            handle.close()

    def _write_metadata(self, metadata: Mapping[str, Any] | None) -> None:
        if self._handle is None:
            return
        payload = {
            "locked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **dict(metadata or {}),
        }
        text = (str(payload) + "\n").encode("utf-8", errors="replace")
        self._handle.seek(0)
        self._handle.truncate()
        self._handle.write(text or b"0")
        self._handle.flush()
        self._handle.seek(0)


class PromaxWorker:
    def __init__(
        self,
        *,
        config: WorkerConfig,
        client: PromaxClient,
        runner: PromaxRunner,
        catalog_provider: Callable[[], Mapping[str, Any]] | None = None,
        visual_lock: VisualAutomationLock | None = None,
        stop_event: threading.Event | None = None,
        logger: logging.Logger = LOGGER,
    ) -> None:
        config.validate()
        self.config = config
        self.client = client
        self.runner = runner
        self.catalog_provider = catalog_provider
        self.visual_lock = visual_lock or PromaxVisualAutomationLock(
            path=config.visual_lock_file,
            enabled=config.visual_lock_enabled,
        )
        self.stop_event = stop_event or threading.Event()
        self.logger = logger
        self._pending_logs: deque[tuple[str, str, str, str, dict[str, Any]]] = deque(maxlen=2000)
        self._next_log_retry_at = 0.0
        self._last_worker_heartbeat = 0.0
        self._last_visual_lock_wait_log = 0.0
        self._pending_partial_results: dict[str, list[tuple[str, PromaxRunResult]]] = {}

    def run_forever(self) -> None:
        backoff = self.config.backoff_initial_seconds
        while not self.stop_event.is_set():
            if not self._acquire_visual_lock_for_claim():
                self.stop_event.wait(self.config.poll_interval_seconds)
                continue
            try:
                self._heartbeat_worker(force=False)
                job = self.client.claim()
                backoff = self.config.backoff_initial_seconds
            except PromaxApiUnavailable as exc:
                self._release_visual_lock()
                self.logger.warning("Promax API indisponivel: %s", exc)
                self.stop_event.wait(backoff)
                backoff = min(backoff * 2, self.config.backoff_max_seconds)
                continue
            except PromaxClientError as exc:
                self._release_visual_lock()
                self.logger.error("Falha permanente na API do worker: %s", exc)
                self.stop_event.wait(self.config.backoff_max_seconds)
                continue
            except Exception:
                self._release_visual_lock()
                raise

            if job is None:
                self._release_visual_lock()
                self.stop_event.wait(self.config.poll_interval_seconds)
                continue
            try:
                self._run_claimed_job(job)
            finally:
                self._release_visual_lock()

    def run_once(self) -> bool:
        if not self._acquire_visual_lock_for_claim():
            return False
        self._heartbeat_worker(force=True)
        try:
            job = self.client.claim()
            if job is None:
                return False
            self._run_claimed_job(job)
            return True
        finally:
            self._release_visual_lock()

    def _acquire_visual_lock_for_claim(self) -> bool:
        metadata = {
            "worker_id": self.config.worker_id,
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "phase": "claim",
        }
        try:
            acquired = self.visual_lock.acquire(metadata)
        except OSError as exc:
            self.logger.warning("Nao consegui criar trava local Promax; worker aguardara: %s", exc)
            return False
        if acquired:
            return True
        now = time.monotonic()
        if now - self._last_visual_lock_wait_log >= 60:
            self.logger.info("Automacao Promax visual ja esta em uso nesta maquina; aguardando liberar.")
            self._heartbeat_visual_lock_wait()
            self._last_visual_lock_wait_log = now
        return False

    def _release_visual_lock(self) -> None:
        try:
            self.visual_lock.release()
        except OSError as exc:
            self.logger.warning("Falha ao liberar trava local Promax: %s", exc)

    def _heartbeat_visual_lock_wait(self) -> None:
        lock_path = getattr(self.visual_lock, "path", "")
        try:
            self._heartbeat_worker(
                force=True,
                extra_details={
                    "visual_lock": {
                        "state": "busy",
                        "path": str(lock_path) if lock_path else "",
                    }
                },
            )
        except PromaxClientError as exc:
            self.logger.debug("Heartbeat de espera da trava visual rejeitado: %s", exc)

    def _run_claimed_job(self, job: Mapping[str, Any]) -> None:
        job_id = _job_id(job)
        lease_token = _job_lease_token(job)
        self._pending_partial_results[job_id] = []
        self.logger.info("Executando job Promax %s.", job_id)
        try:
            result = self.runner.run(
                job,
                on_line=lambda stream, line: self._send_log(
                    job_id,
                    lease_token,
                    line,
                    "error" if stream == "stderr" else "info",
                    {"stream": stream},
                ),
                on_event=lambda event: self._handle_partial_result_event(job, job_id, lease_token, event),
                heartbeat=lambda: self._heartbeat_active_job(job_id, lease_token),
                cancel_requested=lambda: self._control_requested(job_id, "cancel_requested"),
                stop_requested=lambda: self.stop_event.is_set(),
            )
        except (OSError, RuntimeError, ValueError, PromaxRunnerConfigurationError) as exc:
            self.logger.exception("Falha ao executar job Promax %s.", job_id)
            result = PromaxRunResult(
                status="failed",
                return_code=-1,
                child_pid=0,
                error=str(exc),
                message=f"Falha ao iniciar a execucao Promax: {exc}",
            )

        final_level = (
            "error"
            if result.status == "failed"
            else "warning"
            if result.status == "partial_success"
            else "info"
        )
        self._send_log(
            job_id,
            lease_token,
            f"Resultado final: {result.message or result.status}",
            final_level,
            {
                "event": "job_result",
                "status": result.status,
                "return_code": result.return_code,
            },
        )
        final_result = self._finish_with_retry(job, job_id, lease_token, result)
        self._pending_partial_results.pop(job_id, None)
        self.logger.info("Job Promax %s finalizado com status %s.", job_id, final_result.status)

    def _heartbeat_active_job(self, job_id: str, lease_token: str) -> None:
        try:
            self._flush_logs()
            self.client.heartbeat_job(job_id, lease_token)
        except PromaxApiUnavailable as exc:
            self.logger.warning("Heartbeat temporariamente indisponivel para job %s: %s", job_id, exc)
        except PromaxClientError as exc:
            self.logger.error("Heartbeat rejeitado para job %s: %s", job_id, exc)

    def _start_finalization_keepalive(self, job_id: str, lease_token: str) -> Callable[[], None]:
        stop_event = threading.Event()
        interval = max(1.0, min(float(self.config.heartbeat_interval_seconds), float(self.config.lease_seconds) / 3.0))

        def keepalive() -> None:
            while not stop_event.wait(interval):
                try:
                    self.client.heartbeat_job(job_id, lease_token)
                except PromaxApiUnavailable as exc:
                    self.logger.warning("Heartbeat de finalizacao temporariamente indisponivel para job %s: %s", job_id, exc)
                except PromaxClientError as exc:
                    self.logger.error("Heartbeat de finalizacao rejeitado para job %s: %s", job_id, exc)

        thread = threading.Thread(
            target=keepalive,
            name=f"promax-finalization-keepalive-{job_id}",
            daemon=True,
        )
        thread.start()

        def stop() -> None:
            stop_event.set()
            thread.join(timeout=1.0)

        return stop

    def _heartbeat_worker(self, *, force: bool, extra_details: Mapping[str, Any] | None = None) -> None:
        now = time.monotonic()
        if not force and now - self._last_worker_heartbeat < self.config.heartbeat_interval_seconds:
            return
        details: dict[str, Any] = dict(extra_details or {})
        if self.catalog_provider is not None:
            try:
                details["catalog"] = dict(self.catalog_provider())
            except (OSError, SyntaxError, ValueError) as exc:
                self.logger.warning("Catalogo dinamico Promax indisponivel: %s", exc)
        self.client.heartbeat(status="idle", details=details)
        self._last_worker_heartbeat = now

    def _control_requested(self, job_id: str, key: str) -> bool:
        try:
            payload = self.client.control(job_id)
        except PromaxApiUnavailable as exc:
            self.logger.warning("Controle temporariamente indisponivel para job %s: %s", job_id, exc)
            return False
        except PromaxClientError as exc:
            self.logger.error("Controle rejeitado para job %s: %s", job_id, exc)
            return False
        return _control_flag(payload, key=key, job_id=job_id)

    def _send_log(
        self,
        job_id: str,
        lease_token: str,
        message: str,
        level: str,
        data: Mapping[str, Any],
    ) -> None:
        clean_message = redact_log_message(str(message or "").strip())
        if not clean_message:
            return
        for offset in range(0, len(clean_message), 8000):
            self._send_log_entry(
                job_id,
                lease_token,
                clean_message[offset : offset + 8000],
                level,
                data,
            )

    def _send_log_entry(
        self,
        job_id: str,
        lease_token: str,
        message: str,
        level: str,
        data: Mapping[str, Any],
    ) -> None:
        clean_message = str(message)
        if not clean_message:
            return
        entry = (job_id, lease_token, clean_message, level, dict(data))
        if self._pending_logs and time.monotonic() < self._next_log_retry_at:
            self._pending_logs.append(entry)
            return
        try:
            self._flush_logs()
            self.client.log(job_id, lease_token, clean_message, level=level, data=data)
        except PromaxApiUnavailable:
            self._pending_logs.append(entry)
            self._next_log_retry_at = time.monotonic() + self.config.backoff_initial_seconds
        except PromaxClientError as exc:
            self.logger.error("Log rejeitado para job %s: %s", job_id, exc)

    def _flush_logs(self) -> None:
        while self._pending_logs:
            job_id, lease_token, message, level, data = self._pending_logs[0]
            try:
                self.client.log(job_id, lease_token, message, level=level, data=data)
            except PromaxApiUnavailable:
                raise
            except PromaxClientError as exc:
                self.logger.error("Log pendente rejeitado para job %s: %s", job_id, exc)
            self._pending_logs.popleft()
        self._next_log_retry_at = 0.0

    def _finish_with_retry(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> PromaxRunResult:
        backoff = self.config.backoff_initial_seconds
        post_import_attempted = False
        sync_completed = False
        final_result = result
        stop_keepalive = self._start_finalization_keepalive(job_id, lease_token)
        try:
            while True:
                try:
                    self._flush_logs()
                    if not post_import_attempted:
                        # A Liga Entrega precisa receber os arquivos do job mesmo
                        # quando alguma importacao legada (031120/03114902 etc.)
                        # falhar. Essas importacoes sao complementares e nao
                        # podem bloquear os cards da Liga.
                        self._import_liga_bi_indicators_if_needed(job, job_id, lease_token, result)
                        self._upload_liga_entrega_reports_if_needed(job, job_id, lease_token, result)
                        self._import_030206_boletos_if_needed(job, job_id, lease_token, result)
                        self._import_020304_estoque_if_needed(job, job_id, lease_token, result)
                        self._import_031120_relatorio_if_needed(job, job_id, lease_token, result)
                        self._import_03114902_relatorio_if_needed(job, job_id, lease_token, result)
                        self._import_120601_inadimplencia_if_needed(job, job_id, lease_token, result)
                        self._import_020220_comodatos_if_needed(job, job_id, lease_token, result)
                        self._import_030237_giro_if_needed(job, job_id, lease_token, result)
                        self._import_0105070402_dclientes_if_needed(job, job_id, lease_token, result)
                        self._import_0112_dmateriais_if_needed(job, job_id, lease_token, result)
                        self._import_031702_documentacao_if_needed(job, job_id, lease_token, result)
                        self._import_0120_colaboradores_if_needed(job, job_id, lease_token, result)
                        self._import_030111_critica_if_needed(job, job_id, lease_token, result)
                        self._import_cora_critica_if_needed(job, job_id, lease_token, result)
                        post_import_attempted = True
                    if not sync_completed:
                        self._sync_pending_partial_results(job, job_id, lease_token)
                        self._sync_financeiro_fechamento_if_needed(
                            job,
                            job_id,
                            lease_token,
                            result,
                            raise_on_failure=True,
                        )
                        sync_completed = True
                    self.client.finish(
                        job_id,
                        lease_token,
                        status=final_result.status,
                        result={
                            **dict(final_result.details or {}),
                            "return_code": final_result.return_code,
                            "child_pid": final_result.child_pid or None,
                            "message": final_result.message or "",
                        },
                        error=final_result.error,
                    )
                    return final_result
                except PromaxApiUnavailable as exc:
                    self.logger.warning("API indisponivel ao finalizar job %s: %s", job_id, exc)
                    time.sleep(backoff)
                    backoff = min(backoff * 2, self.config.backoff_max_seconds)
                except PromaxApiError as exc:
                    if exc.status_code == 409:
                        self.logger.warning("Lease perdida ao finalizar job %s; encerrando a tentativa.", job_id)
                        return final_result
                    self.logger.error("Sincronizacao/finalizacao rejeitada para job %s: %s", job_id, exc)
                    if sync_completed:
                        return final_result
                    original_status = normalize_status(result.status)
                    final_status = "partial_success" if original_status == "success" else original_status
                    final_result = PromaxRunResult(
                        status=final_status,
                        return_code=result.return_code,
                        child_pid=result.child_pid,
                        cancelled=result.cancelled,
                        stopped=result.stopped,
                        error=result.error if final_status == "failed" else None,
                        message=(
                            f"{result.message or 'Execucao concluida.'} "
                            f"Falha ao sincronizar/finalizar: {exc}"
                        ),
                        details=dict(result.details or {}),
                    )
                except (PromaxClientError, ValueError) as exc:
                    self.logger.error("Sincronizacao/finalizacao rejeitada para job %s: %s", job_id, exc)
                    if sync_completed:
                        return final_result
                    original_status = normalize_status(result.status)
                    final_status = "partial_success" if original_status == "success" else original_status
                    final_result = PromaxRunResult(
                        status=final_status,
                        return_code=result.return_code,
                        child_pid=result.child_pid,
                        cancelled=result.cancelled,
                        stopped=result.stopped,
                        error=result.error if final_status == "failed" else None,
                        message=(
                            "Fechamento concluido, mas a sincronizacao com o painel ficou pendente."
                            if final_status == "partial_success"
                            else (result.message or "Execucao Promax falhou e possui sincronizacao pendente.")
                        ),
                        details={**dict(result.details or {}), "sync_error": str(exc)},
                    )
                    self.logger.warning(
                        "Job Promax %s sera finalizado como %s por falha de sincronizacao.",
                        job_id,
                        final_result.status,
                    )
                    sync_completed = True
        finally:
            stop_keepalive()

    def _run_started_at_for_auto_import(
        self,
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
        *,
        routine_id: str,
        event_prefix: str,
    ) -> float | None:
        run_started_at_epoch = _promax_run_started_at_epoch(result.details)
        if run_started_at_epoch is not None:
            return run_started_at_epoch
        self._send_log(
            job_id,
            lease_token,
            (
                f"Importacao automatica {routine_id} ignorada: o resultado do driver nao "
                "informou o inicio da execucao para validar os arquivos atuais."
            ),
            "warning",
            {"event": f"{event_prefix}_missing_run_start"},
        )
        return None

    def _import_030206_boletos_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if not _routine_selected(payload, "030206_BOT"):
            return
        if payload.get("publish", True) is False:
            return

        requested_units = _string_list(payload.get("units"))
        unit_filial_map = _promax_030206_unit_filial_map()
        source_dir = _promax_030206_publication_dir(result.details)
        if source_dir is None:
            self._send_log(
                job_id,
                lease_token,
                (
                    "Importacao automatica 030206 ignorada: o driver nao informou "
                    "a pasta publicada em metadata.publication_mapping."
                ),
                "warning",
                {"event": "promax_030206_auto_import_missing_publication_mapping"},
            )
            return
        if not source_dir.is_dir():
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica 030206 ignorada: pasta nao encontrada {source_dir}",
                "warning",
                {"event": "promax_030206_auto_import_missing_dir", "source_dir": str(source_dir)},
            )
            return
        run_started_at_epoch = self._run_started_at_for_auto_import(
            job_id,
            lease_token,
            result,
            routine_id="030206_BOT",
            event_prefix="promax_030206_auto_import",
        )
        if run_started_at_epoch is None:
            return
        no_content_units = _promax_no_content_units(result.details)
        units = requested_units or [
            match.group(1)
            for pdf_path in source_dir.glob("03,02,06_*.pdf")
            if (
                _arquivo_pertence_execucao_atual(pdf_path, run_started_at_epoch)
                and (match := re.fullmatch(r"03,02,06_([A-Za-z0-9_.-]+)\.pdf", pdf_path.name))
            )
        ]

        imported = 0
        missing: list[str] = []
        failed: list[str] = []
        skipped_no_content: list[str] = []
        seen_pdf_hashes: dict[str, str] = {}
        for unit in units:
            filial = unit_filial_map.get(unit)
            if not filial:
                continue
            if unit in no_content_units:
                skipped_no_content.append(unit)
                continue
            pdf_path = source_dir / f"03,02,06_{unit}.pdf"
            if not pdf_path.is_file() or not _arquivo_pertence_execucao_atual(pdf_path, run_started_at_epoch):
                missing.append(unit)
                continue
            try:
                pdf_bytes = pdf_path.read_bytes()
                pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()
                previous_unit = seen_pdf_hashes.get(pdf_hash)
                if previous_unit and previous_unit != unit:
                    failed.append(unit)
                    self._send_log(
                        job_id,
                        lease_token,
                        (
                            "Importacao automatica 030206 bloqueada: "
                            f"{pdf_path.name} e igual ao PDF da unidade {previous_unit}."
                        ),
                        "error",
                        {
                            "event": "promax_030206_auto_import_duplicate_pdf",
                            "unit": unit,
                            "filial": filial,
                            "previous_unit": previous_unit,
                            "sha256": pdf_hash,
                        },
                    )
                    continue
                seen_pdf_hashes[pdf_hash] = unit
                self._heartbeat_active_job(job_id, lease_token)
                response = self.client.import_boleto_pdf(
                    job_id=job_id,
                    lease_token=lease_token,
                    filial=filial,
                    filename=pdf_path.name,
                    pdf_bytes=pdf_bytes,
                    reference_date=_current_reference_date(),
                )
                self._heartbeat_active_job(job_id, lease_token)
                result_payload = response.get("result") if isinstance(response, Mapping) else None
                imported += 1
                self._send_log(
                    job_id,
                    lease_token,
                    (
                        "Boletos 030206 importados automaticamente para filial "
                        f"{filial}: {pdf_path.name}"
                    ),
                    "info",
                    {
                        "event": "promax_030206_auto_import_uploaded",
                        "filial": filial,
                        "unit": unit,
                        "filename": pdf_path.name,
                        "result": result_payload if isinstance(result_payload, Mapping) else {},
                    },
                )
            except (OSError, PromaxClientError, ValueError) as exc:
                failed.append(unit)
                self._send_log(
                    job_id,
                    lease_token,
                    f"Falha na importacao automatica 030206 da unidade {unit}: {exc}",
                    "error",
                    {"event": "promax_030206_auto_import_failed", "unit": unit, "filial": filial},
                )

        if missing:
            self._send_log(
                job_id,
                lease_token,
                "Importacao automatica 030206 sem PDF para unidade(s): " + ", ".join(missing),
                "warning",
                {"event": "promax_030206_auto_import_missing_files", "units": missing},
            )
        self._send_log(
            job_id,
            lease_token,
            f"Importacao automatica 030206 finalizada: {imported} arquivo(s), {len(failed)} falha(s).",
            "info" if not failed else "warning",
            {
                "event": "promax_030206_auto_import_summary",
                "imported": imported,
                "failed_units": failed,
                "missing_units": missing,
                "no_content_units": skipped_no_content,
            },
        )

    def _import_020304_estoque_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if payload.get("publish", True) is False:
            return

        requested_units = _string_list(payload.get("units"))
        unit_filial_map = _promax_020304_unit_filial_map()
        source_dir = _promax_publication_dir(result.details, "020304 bot")
        if not _routine_selected(payload, "020304_BOT") and source_dir is None:
            return
        if source_dir is None:
            self._send_log(
                job_id,
                lease_token,
                (
                    "Importacao automatica 020304_BOT ignorada: o driver nao informou "
                    "a pasta publicada em metadata.publication_mapping."
                ),
                "warning",
                {"event": "promax_020304_auto_import_missing_publication_mapping"},
            )
            return
        if not source_dir.is_dir():
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica 020304_BOT ignorada: pasta nao encontrada {source_dir}",
                "warning",
                {"event": "promax_020304_auto_import_missing_dir", "source_dir": str(source_dir)},
            )
            return
        run_started_at_epoch = self._run_started_at_for_auto_import(
            job_id,
            lease_token,
            result,
            routine_id="020304_BOT",
            event_prefix="promax_020304_auto_import",
        )
        if run_started_at_epoch is None:
            return
        no_content_units = _promax_no_content_units(result.details)

        if requested_units:
            units = requested_units
        else:
            units = _discover_promax_units_from_files(
                source_dir,
                unit_filial_map=unit_filial_map,
                suffix=".csv",
                min_mtime_epoch=run_started_at_epoch,
            )

        imported = 0
        missing: list[str] = []
        failed: list[str] = []
        skipped_no_content: list[str] = []
        for unit in units:
            filial = unit_filial_map.get(unit)
            if not filial:
                continue
            if unit in no_content_units:
                skipped_no_content.append(unit)
                continue
            csv_path = _find_promax_020304_csv(
                source_dir,
                unit,
                min_mtime_epoch=run_started_at_epoch,
            )
            if csv_path is None:
                missing.append(unit)
                continue
            try:
                self._heartbeat_active_job(job_id, lease_token)
                response = self.client.import_estoque_020304_csv(
                    job_id=job_id,
                    lease_token=lease_token,
                    filial=filial,
                    filename=csv_path.name,
                    csv_bytes=csv_path.read_bytes(),
                    reference_date=_current_reference_date(),
                )
                self._heartbeat_active_job(job_id, lease_token)
                result_payload = response.get("result") if isinstance(response, Mapping) else None
                imported += 1
                self._send_log(
                    job_id,
                    lease_token,
                    f"Estoque 020304_BOT importado automaticamente para filial {filial}: {csv_path.name}",
                    "info",
                    {
                        "event": "promax_020304_auto_import_uploaded",
                        "filial": filial,
                        "unit": unit,
                        "filename": csv_path.name,
                        "result": result_payload if isinstance(result_payload, Mapping) else {},
                    },
                )
            except (OSError, PromaxClientError, ValueError) as exc:
                failed.append(unit)
                self._send_log(
                    job_id,
                    lease_token,
                    f"Falha na importacao automatica 020304_BOT da unidade {unit}: {exc}",
                    "error",
                    {"event": "promax_020304_auto_import_failed", "unit": unit, "filial": filial},
                )

        if missing:
            self._send_log(
                job_id,
                lease_token,
                "Importacao automatica 020304_BOT sem CSV para unidade(s): " + ", ".join(missing),
                "warning",
                {"event": "promax_020304_auto_import_missing_files", "units": missing},
            )
        self._send_log(
            job_id,
            lease_token,
            f"Importacao automatica 020304_BOT finalizada: {imported} arquivo(s), {len(failed)} falha(s).",
            "info" if not failed else "warning",
            {
                "event": "promax_020304_auto_import_summary",
                "imported": imported,
                "failed_units": failed,
                "missing_units": missing,
                "no_content_units": skipped_no_content,
            },
        )

    def _import_031120_relatorio_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if payload.get("publish", True) is False:
            return

        requested_units = _string_list(payload.get("units"))
        unit_filial_map = _promax_020304_unit_filial_map()
        source_dir = _promax_publication_dir(result.details, "031120 bot")
        if not _routine_selected(payload, "031120_BOT") and source_dir is None:
            return
        if source_dir is None:
            self._send_log(
                job_id,
                lease_token,
                (
                    "Importacao automatica 031120_BOT ignorada: o driver nao informou "
                    "a pasta publicada em metadata.publication_mapping."
                ),
                "warning",
                {"event": "promax_031120_auto_import_missing_publication_mapping"},
            )
            return
        if not source_dir.is_dir():
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica 031120_BOT ignorada: pasta nao encontrada {source_dir}",
                "warning",
                {"event": "promax_031120_auto_import_missing_dir", "source_dir": str(source_dir)},
            )
            return
        run_started_at_epoch = self._run_started_at_for_auto_import(
            job_id,
            lease_token,
            result,
            routine_id="031120_BOT",
            event_prefix="promax_031120_auto_import",
        )
        if run_started_at_epoch is None:
            return
        no_content_units = _promax_no_content_units(result.details)

        units = requested_units or _discover_promax_units_from_files(
            source_dir,
            unit_filial_map=unit_filial_map,
            suffix=".csv",
            min_mtime_epoch=run_started_at_epoch,
        )

        imported = 0
        missing: list[str] = []
        failed: list[str] = []
        skipped_no_content: list[str] = []
        for unit in units:
            filial = unit_filial_map.get(unit)
            if not filial:
                continue
            if unit in no_content_units:
                skipped_no_content.append(unit)
                continue
            csv_path = _find_promax_csv_by_unit(
                source_dir,
                unit,
                preferred_tokens=("031120", "31120"),
                min_mtime_epoch=run_started_at_epoch,
            )
            if csv_path is None:
                missing.append(unit)
                continue
            try:
                self._heartbeat_active_job(job_id, lease_token)
                response = self.client.import_relatorio_031120_csv(
                    job_id=job_id,
                    lease_token=lease_token,
                    filial=filial,
                    filename=csv_path.name,
                    csv_bytes=csv_path.read_bytes(),
                    reference_date=_current_reference_date(),
                )
                self._heartbeat_active_job(job_id, lease_token)
                result_payload = response.get("result") if isinstance(response, Mapping) else None
                imported += 1
                self._send_log(
                    job_id,
                    lease_token,
                    f"Relatorio 031120_BOT importado automaticamente para filial {filial}: {csv_path.name}",
                    "info",
                    {
                        "event": "promax_031120_auto_import_uploaded",
                        "filial": filial,
                        "unit": unit,
                        "filename": csv_path.name,
                        "result": result_payload if isinstance(result_payload, Mapping) else {},
                    },
                )
            except (OSError, PromaxClientError, ValueError) as exc:
                failed.append(unit)
                self._send_log(
                    job_id,
                    lease_token,
                    f"Falha na importacao automatica 031120_BOT da unidade {unit}: {exc}",
                    "error",
                    {"event": "promax_031120_auto_import_failed", "unit": unit, "filial": filial},
                )

        if missing:
            self._send_log(
                job_id,
                lease_token,
                "Importacao automatica 031120_BOT sem CSV para unidade(s): " + ", ".join(missing),
                "warning",
                {"event": "promax_031120_auto_import_missing_files", "units": missing},
            )
        self._send_log(
            job_id,
            lease_token,
            f"Importacao automatica 031120_BOT finalizada: {imported} arquivo(s), {len(failed)} falha(s).",
            "info" if not failed else "warning",
            {
                "event": "promax_031120_auto_import_summary",
                "imported": imported,
                "failed_units": failed,
                "missing_units": missing,
                "no_content_units": skipped_no_content,
            },
        )

    def _import_03114902_relatorio_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if payload.get("publish", True) is False:
            return

        source_dir = _promax_publication_dir(result.details, "03114902 bot")
        if not _routine_selected(payload, "03114902_BOT") and source_dir is None:
            return
        if source_dir is None:
            self._send_log(
                job_id,
                lease_token,
                (
                    "Importacao automatica 03114902_BOT ignorada: o driver nao informou "
                    "a pasta publicada em metadata.publication_mapping."
                ),
                "warning",
                {"event": "promax_03114902_auto_import_missing_publication_mapping"},
            )
            return
        if not source_dir.is_dir():
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica 03114902_BOT ignorada: pasta nao encontrada {source_dir}",
                "warning",
                {"event": "promax_03114902_auto_import_missing_dir", "source_dir": str(source_dir)},
            )
            return
        run_started_at_epoch = self._run_started_at_for_auto_import(
            job_id,
            lease_token,
            result,
            routine_id="03114902_BOT",
            event_prefix="promax_03114902_auto_import",
        )
        if run_started_at_epoch is None:
            return

        csv_path = _find_first_csv_by_tokens(
            source_dir,
            preferred_tokens=("03114902", "3114902", "geo"),
            min_mtime_epoch=run_started_at_epoch,
        )
        if csv_path is None:
            self._send_log(
                job_id,
                lease_token,
                "Importacao automatica 03114902_BOT sem CSV na pasta publicada.",
                "warning",
                {"event": "promax_03114902_auto_import_missing_file"},
            )
            return

        try:
            self._heartbeat_active_job(job_id, lease_token)
            response = self.client.import_relatorio_03114902_csv(
                job_id=job_id,
                lease_token=lease_token,
                filial="*",
                filename=csv_path.name,
                csv_bytes=csv_path.read_bytes(),
                reference_date=_current_reference_date(),
            )
            self._heartbeat_active_job(job_id, lease_token)
            result_payload = response.get("result") if isinstance(response, Mapping) else None
            self._send_log(
                job_id,
                lease_token,
                f"Relatorio 03114902_BOT importado automaticamente: {csv_path.name}",
                "info",
                {
                    "event": "promax_03114902_auto_import_uploaded",
                    "filename": csv_path.name,
                    "result": result_payload if isinstance(result_payload, Mapping) else {},
                },
            )
            imported = 1
            failed = []
        except (OSError, PromaxClientError, ValueError) as exc:
            imported = 0
            failed = [csv_path.name]
            self._send_log(
                job_id,
                lease_token,
                f"Falha na importacao automatica 03114902_BOT: {exc}",
                "error",
                {"event": "promax_03114902_auto_import_failed", "filename": csv_path.name},
            )
        self._send_log(
            job_id,
            lease_token,
            f"Importacao automatica 03114902_BOT finalizada: {imported} arquivo(s), {len(failed)} falha(s).",
            "info" if not failed else "warning",
            {
                "event": "promax_03114902_auto_import_summary",
                "imported": imported,
                "failed_units": failed,
                "missing_units": [],
            },
        )

    def _import_120601_inadimplencia_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if not _routine_selected(payload, "120601_BOT"):
            return
        if payload.get("publish", True) is False:
            return

        source_dir = _promax_publication_dir(result.details, "120601 bot")
        if source_dir is None:
            self._send_log(
                job_id,
                lease_token,
                (
                    "Importacao automatica 120601_BOT ignorada: o driver nao informou "
                    "a pasta publicada em metadata.publication_mapping."
                ),
                "warning",
                {"event": "promax_120601_auto_import_missing_publication_mapping"},
            )
            return
        if not source_dir.is_dir():
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica 120601_BOT ignorada: pasta nao encontrada {source_dir}",
                "warning",
                {"event": "promax_120601_auto_import_missing_dir", "source_dir": str(source_dir)},
            )
            return
        run_started_at_epoch = self._run_started_at_for_auto_import(
            job_id,
            lease_token,
            result,
            routine_id="120601_BOT",
            event_prefix="promax_120601_auto_import",
        )
        if run_started_at_epoch is None:
            return
        no_content_units = _promax_no_content_units(result.details)

        csv_paths = sorted(
            path
            for path in source_dir.glob("*.csv")
            if (
                path.is_file()
                and not path.name.startswith(".")
                and _arquivo_pertence_execucao_atual(path, run_started_at_epoch)
                and not _arquivo_de_unidade_sem_conteudo(path, no_content_units)
            )
        )
        if not csv_paths:
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica 120601_BOT ignorada: nenhum CSV encontrado em {source_dir}",
                "warning",
                {"event": "promax_120601_auto_import_no_files", "source_dir": str(source_dir)},
            )
            return

        try:
            self._heartbeat_active_job(job_id, lease_token)
            response = self.client.import_inadimplencia_csvs(
                job_id=job_id,
                lease_token=lease_token,
                files={path.name: path.read_bytes() for path in csv_paths},
                reference_date=_current_reference_date(),
            )
            self._heartbeat_active_job(job_id, lease_token)
            result_payload = response.get("result") if isinstance(response, Mapping) else None
            rows = result_payload.get("rows") if isinstance(result_payload, Mapping) else None
            batch_id = result_payload.get("batch_id") if isinstance(result_payload, Mapping) else None
            self._send_log(
                job_id,
                lease_token,
                (
                    "Inadimplencia 120601_BOT importada automaticamente: "
                    f"{len(csv_paths)} arquivo(s), {rows or 0} linha(s)."
                ),
                "info",
                {
                    "event": "promax_120601_auto_import_success",
                    "file_count": len(csv_paths),
                    "files": [path.name for path in csv_paths],
                    "rows": rows,
                    "batch_id": batch_id,
                },
            )
        except (OSError, PromaxClientError, ValueError) as exc:
            self._send_log(
                job_id,
                lease_token,
                f"Falha na importacao automatica 120601_BOT: {exc}",
                "error",
                {"event": "promax_120601_auto_import_failed", "file_count": len(csv_paths)},
            )

    def _import_020220_comodatos_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        self._import_csv_folder_if_needed(
            job,
            job_id,
            lease_token,
            result,
            routine_id="020220_BOT",
            folder_name="020220 bot",
            label="Comodatos 020220_BOT",
            event_prefix="promax_020220_auto_import",
            importer=lambda files, reference_date: self.client.import_comodatos_csvs(
                job_id=job_id,
                lease_token=lease_token,
                files=files,
                reference_date=reference_date,
            ),
        )

    def _import_030237_giro_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        payload = job.get("payload")
        if not isinstance(payload, Mapping) or str(payload.get("category") or "").strip().lower() != "bot_zap":
            return

        def importar(files: Mapping[str, bytes], reference_date: str | None) -> Mapping[str, Any]:
            # Um CSV por requisição: cada filial tem dezenas de MB e todas juntas
            # passariam do tamanho razoável de uma chamada.
            total = {"rows": 0, "arquivos": 0, "ignorados": 0}
            for nome, conteudo in files.items():
                resposta = self.client.import_030237_csvs(
                    job_id=job_id,
                    lease_token=lease_token,
                    files={nome: conteudo},
                    reference_date=reference_date,
                )
                self._heartbeat_active_job(job_id, lease_token)
                parcial = resposta.get("result") if isinstance(resposta, Mapping) else {}
                for chave in total:
                    total[chave] += int((parcial or {}).get(chave) or 0)
            return {"result": total}

        self._import_csv_folder_if_needed(
            job,
            job_id,
            lease_token,
            result,
            routine_id="030237_GIRO",
            folder_name="030237 bot",
            label="Compras 030237 com itens",
            event_prefix="promax_030237_auto_import",
            importer=importar,
        )

    def _import_0105070402_dclientes_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        def import_dclientes(files: Mapping[str, bytes], reference_date: str | None) -> dict[str, Any]:
            filename, file_bytes = next(iter(files.items()))
            return self.client.import_dclientes_csv(
                job_id=job_id,
                lease_token=lease_token,
                filename=filename,
                csv_bytes=file_bytes,
                reference_date=reference_date,
            )

        self._import_csv_folder_if_needed(
            job,
            job_id,
            lease_token,
            result,
            routine_id="0105070402_BOT",
            folder_name="0105070402 bot",
            label="dClientes 0105070402_BOT",
            event_prefix="promax_0105070402_auto_import",
            importer=import_dclientes,
            single_latest_file=True,
        )

    def _import_0112_dmateriais_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        def import_dmateriais(files: Mapping[str, bytes], reference_date: str | None) -> dict[str, Any]:
            filename, file_bytes = next(iter(files.items()))
            return self.client.import_dmateriais_csv(
                job_id=job_id,
                lease_token=lease_token,
                filename=filename,
                csv_bytes=file_bytes,
                reference_date=reference_date,
            )

        self._import_csv_folder_if_needed(
            job,
            job_id,
            lease_token,
            result,
            routine_id="0112_BOT",
            folder_name="0112 bot",
            label="dMateriais 0112_BOT",
            event_prefix="promax_0112_auto_import",
            importer=import_dmateriais,
            single_latest_file=True,
        )

    def _import_0120_colaboradores_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        # Motoristas (01.20.01.47) e ajudantes (01.20.01.48) alimentam o cadastro
        # de colaboradores; cada CSV traz a operacao no nome do arquivo.
        for routine_id, folder_name, label in (
            ("01200147_BOT", "01200147 bot", "Motoristas 01200147_BOT"),
            ("01200148_BOT", "01200148 bot", "Ajudantes 01200148_BOT"),
        ):
            self._import_csv_folder_if_needed(
                job,
                job_id,
                lease_token,
                result,
                routine_id=routine_id,
                folder_name=folder_name,
                label=label,
                event_prefix=f"promax_{routine_id[:8]}_auto_import",
                importer=lambda files, reference_date: self.client.import_colaboradores_csvs(
                    job_id=job_id,
                    lease_token=lease_token,
                    files=files,
                    reference_date=reference_date,
                ),
            )

    def _import_031702_documentacao_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        self._import_csv_folder_if_needed(
            job,
            job_id,
            lease_token,
            result,
            routine_id="031702_BOT",
            folder_name="031702 bot",
            label="Documentacao 031702_BOT",
            event_prefix="promax_031702_auto_import",
            importer=lambda files, reference_date: self.client.import_documentacao_csvs(
                job_id=job_id,
                lease_token=lease_token,
                files=files,
                reference_date=reference_date,
            ),
        )

    def _import_030111_critica_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if payload.get("publish", True) is False:
            return

        requested_units = _string_list(payload.get("units"))
        unit_filial_map = _promax_020304_unit_filial_map()
        source_dir = _promax_publication_dir(result.details, "030111 bot")
        if not _routine_selected(payload, "030111_BOT") and source_dir is None:
            return
        if source_dir is None:
            self._send_log(
                job_id,
                lease_token,
                (
                    "Importacao automatica 030111_BOT ignorada: o driver nao informou "
                    "a pasta publicada em metadata.publication_mapping."
                ),
                "warning",
                {"event": "promax_030111_auto_import_missing_publication_mapping"},
            )
            return
        if not source_dir.is_dir():
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica 030111_BOT ignorada: pasta nao encontrada {source_dir}",
                "warning",
                {"event": "promax_030111_auto_import_missing_dir", "source_dir": str(source_dir)},
            )
            return

        no_content_units = _promax_no_content_units(result.details)
        run_started_at_epoch = self._run_started_at_for_auto_import(
            job_id,
            lease_token,
            result,
            routine_id="030111_BOT",
            event_prefix="promax_030111_auto_import",
        )
        if run_started_at_epoch is None:
            return
        units = requested_units or _discover_promax_units_from_files(
            source_dir,
            unit_filial_map=unit_filial_map,
            suffix=".csv",
            min_mtime_epoch=run_started_at_epoch,
        )

        imported = 0
        missing: list[str] = []
        failed: list[str] = []
        skipped_no_content: list[str] = []
        for unit in units:
            filial = unit_filial_map.get(unit)
            if not filial:
                continue
            if unit in no_content_units:
                skipped_no_content.append(unit)
                continue
            csv_path = _find_promax_csv_by_unit(
                source_dir,
                unit,
                preferred_tokens=("030111", "30111", "critica"),
                min_mtime_epoch=run_started_at_epoch,
            )
            if csv_path is None:
                missing.append(unit)
                continue
            try:
                reference_date = _current_reference_date()
                self._heartbeat_active_job(job_id, lease_token)
                response = self.client.import_critica_csvs(
                    job_id=job_id,
                    lease_token=lease_token,
                    files={csv_path.name: csv_path.read_bytes()},
                    reference_date=reference_date,
                )
                self._heartbeat_active_job(job_id, lease_token)
                result_payload = response.get("result") if isinstance(response, Mapping) else None
                imported += 1
                self._send_log(
                    job_id,
                    lease_token,
                    f"Critica 030111_BOT importada automaticamente para filial {filial}: {csv_path.name}",
                    "info",
                    {
                        "event": "promax_030111_auto_import_uploaded",
                        "filial": filial,
                        "unit": unit,
                        "filename": csv_path.name,
                        "result": result_payload if isinstance(result_payload, Mapping) else {},
                    },
                )
            except (OSError, PromaxClientError, ValueError) as exc:
                failed.append(unit)
                self._send_log(
                    job_id,
                    lease_token,
                    f"Falha na importacao automatica 030111_BOT da unidade {unit}: {exc}",
                    "error",
                    {"event": "promax_030111_auto_import_failed", "unit": unit, "filial": filial},
                )

        if missing:
            self._send_log(
                job_id,
                lease_token,
                "Importacao automatica 030111_BOT sem CSV para unidade(s): " + ", ".join(missing),
                "warning",
                {"event": "promax_030111_auto_import_missing_files", "units": missing},
            )
        if skipped_no_content:
            self._send_log(
                job_id,
                lease_token,
                "Importacao automatica 030111_BOT ignorada por falta de conteudo na execucao atual: "
                + ", ".join(skipped_no_content),
                "info",
                {"event": "promax_030111_auto_import_no_content", "units": skipped_no_content},
            )
        self._send_log(
            job_id,
            lease_token,
            f"Importacao automatica 030111_BOT finalizada: {imported} arquivo(s), {len(failed)} falha(s).",
            "info" if not failed else "warning",
            {
                "event": "promax_030111_auto_import_summary",
                "imported": imported,
                "failed_units": failed,
                "missing_units": missing,
                "no_content_units": skipped_no_content,
            },
        )

    def _import_liga_bi_indicators_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
        if not _routine_selected(payload, "1706_BI_INDICADORES") or payload.get("publish", True) is False:
            return
        # A Liga usa somente a competência mensal; categorias antigas de
        # fechamento continuam aceitas, mas não criam uma segunda série.
        period = "atual"
        reference_date = _current_reference_date()
        competencia = reference_date[:7]
        source_dir = Path(self.config.liga_bi_indicators_dir).expanduser()
        if not self.config.liga_bi_indicators_dir.strip() or not source_dir.is_dir():
            self._send_log(job_id, lease_token, "Importação automática 17.06 ignorada: configure PROMAX_LIGA_BI_INDICATORS_DIR no worker.", "warning", {"event": "promax_liga_bi_indicators_missing_dir"})
            return
        run_started_at_epoch = self._run_started_at_for_auto_import(
            job_id,
            lease_token,
            result,
            routine_id="1706_BI_INDICADORES",
            event_prefix="promax_liga_bi_indicators",
        )
        if run_started_at_epoch is None:
            return
        files = [
            source_dir / name
            for name in ("PATOS_SET.csv", "SUME_SET.csv")
            if (source_dir / name).is_file()
            and _arquivo_pertence_execucao_atual(source_dir / name, run_started_at_epoch)
        ]
        if not files:
            self._send_log(job_id, lease_token, f"Importação automática 17.06 aguardando CSV novo em {source_dir}; lote anterior não será reutilizado.", "warning", {"event": "promax_liga_bi_indicators_no_current_files", "source_dir": str(source_dir)})
            return
        try:
            self._heartbeat_active_job(job_id, lease_token)
            response = self.client.import_liga_entrega_files(
                job_id=job_id, lease_token=lease_token, routine="1706_BI_INDICADORES",
                files={path.name: path.read_bytes() for path in files}, reference_date=reference_date, competencia=competencia, period=period,
            )
            self._heartbeat_active_job(job_id, lease_token)
            self._send_log(job_id, lease_token, f"Indicadores BI 17.06 importados automaticamente: {len(files)} arquivo(s).", "info", {"event": "promax_liga_bi_indicators_done", "source_dir": str(source_dir), "result": response.get("result", {}) if isinstance(response, Mapping) else {}})
        except (OSError, PromaxClientError) as exc:
            self._send_log(job_id, lease_token, f"Falha na importação automática 17.06: {exc}", "error", {"event": "promax_liga_bi_indicators_failed"})

    def _upload_liga_entrega_reports_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if payload.get("publish", True) is False:
            return
        period = "atual"
        reference_date = _current_reference_date()
        competencia = reference_date[:7]

        specs = (
            ("030805_LIGA", "03.08.05"),
            # O driver grava a 17.06 já higienizada em 17.06/17.06 - BI - MES
            # (<OPERACAO>_<MES>.csv). Drivers antigos deixam o .inf na pasta
            # 17.06; esse caso continua aceito pelo fallback abaixo.
            ("1706_BI_INDICADORES", LIGA_BI_MES_FOLDER),
            ("030224_RESUMO_LIGA", "03.02.24/Resumo"),
            ("030224_MOTORISTA_LIGA", "03.02.24/Motorista"),
            ("030224_AJUDANTE_LIGA", "03.02.24/Ajudante"),
            ("031120_BOT", "03.11.20"),
            ("031129_LIGA", "03.11.29"),
            ("03114902_BOT", "03.11.49.02"),
            ("03114902_MENSAL_LIGA", "03.11.49.02 Mensal"),
            ("030237", "03.02.37 - Entregas"),
        )
        selected_specs = [spec for spec in specs if _routine_selected(payload, spec[0])]
        if not selected_specs:
            if _routine_selected(payload, "1706_BI_INDICADORES"):
                return
            self._send_log(
                job_id,
                lease_token,
                "Upload automatico Liga Entrega ignorado: nenhuma rotina homologada foi selecionada no job.",
                "info",
                {
                    "event": "promax_liga_entrega_upload_no_selected_routines",
                    "routines": _payload_routines(payload),
                },
            )
            return

        for routine_id, relative_folder in selected_specs:
            source_dir = _promax_liga_entrega_publication_dir(result.details, relative_folder)
            if routine_id == "1706_BI_INDICADORES" and not _tem_arquivo_novo_17_06(source_dir, result):
                legado = _promax_liga_entrega_publication_dir(result.details, "17.06")
                if legado is not None and _tem_arquivo_novo_17_06(legado, result):
                    source_dir = legado
            if source_dir is None:
                self._send_log(
                    job_id,
                    lease_token,
                    f"Upload automatico Liga Entrega ignorado para {routine_id}: pasta publicada nao localizada para {relative_folder}",
                    "warning",
                    {
                        "event": "promax_liga_entrega_upload_missing_publication_dir",
                        "routine": routine_id,
                        "relative_folder": relative_folder,
                    },
                )
                continue
            if not source_dir.is_dir():
                self._send_log(
                    job_id,
                    lease_token,
                    f"Upload automatico Liga Entrega ignorado para {routine_id}: pasta nao encontrada {source_dir}",
                    "warning",
                    {"event": "promax_liga_entrega_upload_missing_dir", "routine": routine_id, "source_dir": str(source_dir)},
                )
                continue

            run_started_at_epoch = self._run_started_at_for_auto_import(
                job_id,
                lease_token,
                result,
                routine_id=routine_id,
                event_prefix="promax_liga_entrega_upload",
            )
            if run_started_at_epoch is None:
                continue
            files = sorted(
                path
                for path in source_dir.iterdir()
                if (
                    path.is_file()
                    and not path.name.startswith(".")
                    and (
                        path.suffix.lower() in {".csv", ".txt", ".xlsx"}
                        or (routine_id == "1706_BI_INDICADORES" and path.suffix.lower() == ".inf")
                    )
                    and _arquivo_pertence_execucao_atual(path, run_started_at_epoch)
                )
            )
            if not files:
                self._send_log(
                    job_id,
                    lease_token,
                    f"Upload automatico Liga Entrega sem arquivo novo para {routine_id} em {source_dir}",
                    "warning",
                    {"event": "promax_liga_entrega_upload_no_files", "routine": routine_id, "source_dir": str(source_dir)},
                )
                continue

            try:
                self._heartbeat_active_job(job_id, lease_token)
                upload_files = {path.name: path.read_bytes() for path in files}
                if routine_id == "1706_BI_INDICADORES":
                    upload_files = {
                        _normalize_liga_bi_filename(path.name): path.read_bytes()
                        for path in files
                    }
                response = self.client.import_liga_entrega_files(
                    job_id=job_id,
                    lease_token=lease_token,
                    routine=routine_id,
                    files=upload_files,
                    reference_date=reference_date,
                    competencia=competencia,
                    period=period,
                )
                self._heartbeat_active_job(job_id, lease_token)
                result_payload = response.get("result") if isinstance(response, Mapping) else None
                self._send_log(
                    job_id,
                    lease_token,
                    f"Upload automatico Liga Entrega enviado para {routine_id}: {len(files)} arquivo(s).",
                    "info",
                    {
                        "event": "promax_liga_entrega_upload_done",
                        "routine": routine_id,
                        "file_count": len(files),
                        "files": [path.name for path in files],
                        "result": result_payload if isinstance(result_payload, Mapping) else {},
                    },
                )
            except (OSError, PromaxClientError, ValueError) as exc:
                self._send_log(
                    job_id,
                    lease_token,
                    f"Falha no upload automatico Liga Entrega para {routine_id}: {exc}",
                    "error",
                    {"event": "promax_liga_entrega_upload_failed", "routine": routine_id, "file_count": len(files)},
                )

    def _sync_financeiro_fechamento_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
        *,
        sync_scope: str = "all",
        allow_failed_with_payload: bool = False,
        raise_on_failure: bool = False,
    ) -> bool:
        normalized_result_status = normalize_status(result.status)
        if normalized_result_status not in {"success", "partial_success"} and not allow_failed_with_payload:
            return True
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        operation = str(payload.get("operation") or job.get("job_type") or "").strip().lower().replace("-", "_")
        if operation not in {"fechamento_mapa", "mapa_fechamento"}:
            return True
        mapa = str(payload.get("mapa") or payload.get("map") or "").strip()
        filial = str(payload.get("filial") or "").strip()
        data = str(payload.get("data") or payload.get("start_date") or "").strip()
        if not mapa or not filial or not data:
            self._send_log(
                job_id,
                lease_token,
                "Fechamento Promax nao sincronizado com o caixa: payload sem mapa, filial ou data.",
                "warning",
                {
                    "event": "promax_financeiro_fechamento_sync_missing_payload",
                    "mapa": mapa,
                    "filial": filial,
                    "data": data,
                },
            )
            if raise_on_failure:
                raise ValueError("Payload de fechamento sem mapa, filial ou data.")
            return False
        try:
            self._heartbeat_active_job(job_id, lease_token)
            response = self.client.sync_financeiro_fechamento_mapa(
                job_id=job_id,
                lease_token=lease_token,
                data=data,
                filial=filial,
                mapa=mapa,
                result={
                    **dict(result.details or {}),
                    "message": result.message or "",
                    "return_code": result.return_code,
                    "child_pid": result.child_pid or None,
                },
                sync_scope=sync_scope,
            )
            self._heartbeat_active_job(job_id, lease_token)
            if sync_scope == "03030702" and not bool(response.get("dados_fechamento_found")):
                raise ValueError("A API nao reconheceu os dados estruturados da 03030702.")
            if sync_scope in {"prestacao", "030322"} and not bool(response.get("dados_030322_found")):
                raise ValueError("A API nao reconheceu os dados estruturados da 030322.")
            if sync_scope == "030302" and not isinstance(response.get("conferencia"), Mapping):
                raise ValueError(str(response.get("conferencia_error") or "A API nao confirmou a conferencia da 030302."))
            metrics = response.get("metrics") if isinstance(response, Mapping) else {}
            if sync_scope in {"all", "financeiro", "03030702"}:
                self._send_log(
                    job_id,
                    lease_token,
                    (
                        f"Mapa financeiro {mapa} sincronizado pelo fechamento Promax. "
                        f"Total Promax: {metrics.get('total_promax', 0) if isinstance(metrics, Mapping) else 0}; "
                        f"Credito em conta: {metrics.get('credito_conta', 0) if isinstance(metrics, Mapping) else 0}; "
                        f"Boletos rota: {metrics.get('boletos_rota', 0) if isinstance(metrics, Mapping) else 0}."
                    ),
                    "info",
                    {
                        "event": "promax_financeiro_fechamento_sync_done",
                        "mapa": mapa,
                        "filial": filial,
                        "data": data,
                        "sync_scope": sync_scope,
                        "response": dict(response) if isinstance(response, Mapping) else {},
                    },
                )
            elif sync_scope == "030303":
                self._send_log(
                    job_id,
                    lease_token,
                    f"Dados da 030303 do mapa {mapa} sincronizados com o caixa financeiro.",
                    "info",
                    {
                        "event": "promax_financeiro_030303_sync_done",
                        "mapa": mapa,
                        "filial": filial,
                        "data": data,
                        "sync_scope": sync_scope,
                        "response": dict(response) if isinstance(response, Mapping) else {},
                    },
                )
            elif sync_scope in {"prestacao", "030322"}:
                self._send_log(
                    job_id,
                    lease_token,
                    f"Prestacao 030322 do mapa {mapa} sincronizada com o caixa financeiro.",
                    "info",
                    {
                        "event": "promax_financeiro_prestacao_sync_done",
                        "mapa": mapa,
                        "filial": filial,
                        "data": data,
                        "sync_scope": sync_scope,
                    },
                )
            if isinstance(response, Mapping):
                conferencia = response.get("conferencia")
                conferencia_error = str(response.get("conferencia_error") or "").strip()
                if isinstance(conferencia, Mapping):
                    itens = int(conferencia.get("itens") or 0)
                    gravados = int(conferencia.get("itens_gravados") or 0)
                    extraidos = int(conferencia.get("itens_extraidos_030302") or 0)
                    extraidos_030322 = int(conferencia.get("itens_extraidos_030322") or 0)
                    fonte_itens = str(conferencia.get("fonte_itens") or "-")
                    conferidos = int(conferencia.get("conferidos") or 0)
                    level = "info" if itens > 0 else "warning"
                    self._send_log(
                        job_id,
                        lease_token,
                        (
                            f"Conferencia do mapa {mapa} sincronizada: "
                            f"{itens} item(ns) esperado(s) no banco, "
                            f"{gravados} item(ns) gravado(s) nesta sincronizacao, "
                            f"{extraidos} item(ns) extraido(s) da 030302, "
                            f"{extraidos_030322} item(ns) extraido(s) da 030322, "
                            f"fonte usada: {fonte_itens}, "
                            f"{conferidos} ja conferido(s)."
                        ),
                        level,
                        {
                            "event": "promax_conferencia_fechamento_sync_done",
                            "mapa": mapa,
                            "filial": filial,
                            "data": data,
                            "conferencia": dict(conferencia),
                        },
                    )
                elif conferencia_error:
                    self._send_log(
                        job_id,
                        lease_token,
                        f"Falha ao sincronizar conferencia do mapa {mapa}: {conferencia_error}",
                        "error",
                        {
                            "event": "promax_conferencia_fechamento_sync_failed",
                            "mapa": mapa,
                            "filial": filial,
                            "data": data,
                            "error": conferencia_error,
                        },
                    )
                else:
                    self._send_log(
                        job_id,
                        lease_token,
                        f"Conferencia do mapa {mapa} nao retornou diagnostico de sincronizacao.",
                        "warning",
                        {
                            "event": "promax_conferencia_fechamento_sync_missing_response",
                            "mapa": mapa,
                            "filial": filial,
                            "data": data,
                        },
                    )
            return True
        except (PromaxClientError, ValueError) as exc:
            self._send_log(
                job_id,
                lease_token,
                f"Falha ao sincronizar fechamento Promax com o caixa financeiro: {exc}",
                "error",
                {"event": "promax_financeiro_fechamento_sync_failed", "mapa": mapa, "filial": filial},
            )
            if raise_on_failure:
                raise
            return False

    def _sync_pending_partial_results(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
    ) -> None:
        pending = self._pending_partial_results.get(job_id) or []
        while pending:
            sync_scope, partial_result = pending[0]
            self._sync_financeiro_fechamento_if_needed(
                job,
                job_id,
                lease_token,
                partial_result,
                sync_scope=sync_scope,
                allow_failed_with_payload=True,
                raise_on_failure=True,
            )
            pending.pop(0)

    def _handle_partial_result_event(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        event: Mapping[str, Any],
    ) -> None:
        event_name = str(event.get("event") or "").strip()
        if event_name != "promax_partial_result":
            return
        job_type = str(job.get("job_type") or "").strip().lower()
        operation = str((job.get("payload") or {}).get("operation") or "").strip().lower() if isinstance(job.get("payload"), Mapping) else ""
        if job_type == "digitacao_030104" or operation == "digitacao_030104":
            pedido = str(event.get("pedido") or "").strip()
            mapa = str(event.get("mapa") or "").strip()
            referencia = str(event.get("ref") or "").strip()
            descricao = "Pedido salvo no Promax"
            if pedido:
                descricao += f": {pedido}"
            if mapa:
                descricao += f" (mapa {mapa})"
            self._send_log(
                job_id,
                lease_token,
                descricao,
                "info",
                {
                    "event": "promax_pedido_partial_saved",
                    "pedido": pedido,
                    "mapa": mapa,
                    "ref": referencia,
                },
            )
            return
        scope = str(event.get("sync_scope") or event.get("routine") or "").strip().lower()
        scope_aliases = {
            "030302": "030302",
            "fisico": "030302",
            "conferencia": "030302",
            "03030702": "03030702",
            "financeiro": "03030702",
            "030322": "030322",
            "prestacao": "030322",
            "030303": "030303",
        }
        sync_scope = scope_aliases.get(scope, scope or "all")
        partial_result = PromaxRunResult(
            status="partial_success",
            return_code=0,
            child_pid=0,
            message=str(event.get("message") or "Resultado parcial Promax recebido."),
            details={
                key: value
                for key, value in dict(event).items()
                if key not in {"event", "sync_scope"}
            },
        )
        pending = self._pending_partial_results.setdefault(job_id, [])
        pending.append((sync_scope, partial_result))
        self._send_log(
            job_id,
            lease_token,
            f"Sincronizando resultado parcial do fechamento Promax: {sync_scope}.",
            "info",
            {"event": "promax_financeiro_partial_sync_started", "sync_scope": sync_scope},
        )
        sincronizou = self._sync_financeiro_fechamento_if_needed(
            job,
            job_id,
            lease_token,
            partial_result,
            sync_scope=sync_scope,
            allow_failed_with_payload=True,
        )
        if sincronizou:
            try:
                pending.remove((sync_scope, partial_result))
            except ValueError:
                pass

    def _import_cora_critica_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
    ) -> None:
        if normalize_status(result.status) != "success":
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if str(payload.get("site") or job.get("site") or "").strip().lower() != "cora":
            return
        operation = str(payload.get("operation") or job.get("job_type") or "").strip().lower()
        if operation not in {"critica", "consulta_critica"}:
            return
        raw_files = (result.details or {}).get("downloaded_files")
        if not isinstance(raw_files, Sequence) or isinstance(raw_files, (str, bytes, bytearray)):
            raise ValueError("O driver Cora não informou os arquivos baixados da Critica.")
        files: dict[str, bytes] = {}
        for raw_path in raw_files:
            path = Path(str(raw_path or "")).expanduser()
            if not path.is_file():
                raise OSError(f"Arquivo de Critica do Cora não encontrado: {path}")
            files[path.name] = path.read_bytes()
        if not files:
            raise ValueError("O driver Cora não baixou nenhum arquivo de Critica.")
        response = self.client.import_critica_csvs(
            job_id=job_id,
            lease_token=lease_token,
            files=files,
            reference_date=str(payload.get("reference_date") or _current_reference_date()),
        )
        self._send_log(
            job_id,
            lease_token,
            f"Critica do Cora enviada ao servidor: {len(files)} arquivo(s).",
            "info",
            {"event": "cora_critica_auto_import_uploaded", "files": list(files), "result": response},
        )

    def _import_csv_folder_if_needed(
        self,
        job: Mapping[str, Any],
        job_id: str,
        lease_token: str,
        result: PromaxRunResult,
        *,
        routine_id: str,
        folder_name: str,
        label: str,
        event_prefix: str,
        importer: Callable[[Mapping[str, bytes], str | None], Mapping[str, Any]],
        single_latest_file: bool = False,
    ) -> None:
        if normalize_status(result.status) not in {"success", "partial_success"}:
            return
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        if not _routine_selected(payload, routine_id):
            return
        if payload.get("publish", True) is False:
            return

        source_dir = _promax_publication_dir(result.details, folder_name)
        if source_dir is None:
            self._send_log(
                job_id,
                lease_token,
                (
                    f"Importacao automatica {routine_id} ignorada: o driver nao informou "
                    "a pasta publicada em metadata.publication_mapping."
                ),
                "warning",
                {"event": f"{event_prefix}_missing_publication_mapping"},
            )
            return
        if not source_dir.is_dir():
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica {routine_id} ignorada: pasta nao encontrada {source_dir}",
                "warning",
                {"event": f"{event_prefix}_missing_dir", "source_dir": str(source_dir)},
            )
            return
        run_started_at_epoch = self._run_started_at_for_auto_import(
            job_id,
            lease_token,
            result,
            routine_id=routine_id,
            event_prefix=event_prefix,
        )
        if run_started_at_epoch is None:
            return
        no_content_units = _promax_no_content_units(result.details)

        csv_paths = sorted(
            (
                path
                for path in source_dir.glob("*.csv")
                if (
                    path.is_file()
                    and not path.name.startswith(".")
                    and _arquivo_pertence_execucao_atual(path, run_started_at_epoch)
                    and not _arquivo_de_unidade_sem_conteudo(path, no_content_units)
                )
            ),
            key=lambda path: (path.stat().st_mtime, path.name),
        )
        if single_latest_file and csv_paths:
            csv_paths = [csv_paths[-1]]
        if not csv_paths:
            self._send_log(
                job_id,
                lease_token,
                f"Importacao automatica {routine_id} ignorada: nenhum CSV encontrado em {source_dir}",
                "warning",
                {"event": f"{event_prefix}_no_files", "source_dir": str(source_dir)},
            )
            return

        try:
            reference_date = _current_reference_date()
            self._heartbeat_active_job(job_id, lease_token)
            response = importer({path.name: path.read_bytes() for path in csv_paths}, reference_date)
            self._heartbeat_active_job(job_id, lease_token)
            result_payload = response.get("result") if isinstance(response, Mapping) else None
            rows = result_payload.get("rows") if isinstance(result_payload, Mapping) else None
            batch_id = result_payload.get("batch_id") if isinstance(result_payload, Mapping) else None
            self._send_log(
                job_id,
                lease_token,
                f"{label} importado automaticamente: {len(csv_paths)} arquivo(s), {rows or 0} linha(s).",
                "info",
                {
                    "event": f"{event_prefix}_success",
                    "file_count": len(csv_paths),
                    "files": [path.name for path in csv_paths],
                    "rows": rows,
                    "batch_id": batch_id,
                },
            )
        except (OSError, PromaxClientError, ValueError) as exc:
            self._send_log(
                job_id,
                lease_token,
                f"Falha na importacao automatica {routine_id}: {exc}",
                "error",
                {"event": f"{event_prefix}_failed", "file_count": len(csv_paths)},
            )


def build_worker(config: WorkerConfig) -> PromaxWorker:
    config.validate()
    client = PromaxClient(
        base_url=config.api_url,
        token=config.token,
        worker_id=config.worker_id,
        lease_seconds=config.lease_seconds,
        timeout_seconds=config.http_timeout_seconds,
        boleto_import_timeout_seconds=config.boleto_import_timeout_seconds,
    )
    runner_config = PromaxRunnerConfig.from_values(
        driver_dir=config.driver_dir,
        python_executable=config.python_executable,
        heartbeat_interval_seconds=config.heartbeat_interval_seconds,
        control_interval_seconds=config.control_interval_seconds,
        max_runtime_seconds=config.job_timeout_seconds,
    )
    return PromaxWorker(
        config=config,
        client=client,
        runner=PromaxRunner(runner_config),
        catalog_provider=lambda: _catalog_with_bi_indicators(discover_report_catalog(config.driver_dir)),
    )


def _string_list(value: Any) -> list[str]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        return []
    normalized: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in normalized:
            normalized.append(text)
    return normalized


def _catalog_with_bi_indicators(catalog: Mapping[str, Any]) -> dict[str, Any]:
    """Acrescenta a coleta local do BI ao catálogo descoberto no Web Driver."""
    result = dict(catalog)
    raw_categories = catalog.get("categories")
    categories = dict(raw_categories) if isinstance(raw_categories, Mapping) else {}
    liga = dict(categories.get("liga_entrega") or {})
    routines = list(liga.get("routines") or [])
    if not any(str(item.get("id") if isinstance(item, Mapping) else item) == "1706_BI_INDICADORES" for item in routines):
        routines.append({"id": "1706_BI_INDICADORES", "name": "17.06 - Indicadores BI (importação automática)"})
    liga.setdefault("key", "liga_entrega")
    liga.setdefault("name", "Liga Entrega")
    liga.setdefault("section", "Entrega")
    liga["routines"] = routines
    liga.setdefault("units", [])
    categories["liga_entrega"] = liga
    result["categories"] = categories
    return result


def _current_reference_date() -> str:
    return datetime.now(PROMAX_LOCAL_TIMEZONE).date().isoformat()


def _closed_reference_date() -> str:
    today = datetime.now(PROMAX_LOCAL_TIMEZONE).date()
    return (today.replace(day=1) - timedelta(days=1)).isoformat()


def _routine_selected(payload: Mapping[str, Any], routine_id: str) -> bool:
    routines = _payload_routines(payload)
    if not routines:
        return False

    target = _normalize_routine_id(routine_id)
    target_base = target.removesuffix("_BOT")
    accepted = {target}
    if target_base:
        accepted.add(target_base)
        accepted.add(f"{target_base}_BOT")

    return any(_normalize_routine_id(routine) in accepted for routine in routines)


def _payload_routines(payload: Mapping[str, Any]) -> list[str]:
    routines = _string_list_or_scalar(payload.get("routines"))
    groups = payload.get("groups")
    if isinstance(groups, Sequence) and not isinstance(groups, (str, bytes, bytearray)):
        for group in groups:
            if isinstance(group, Mapping):
                for routine in _string_list_or_scalar(group.get("routines")):
                    if routine not in routines:
                        routines.append(routine)
    return routines


def _string_list_or_scalar(value: Any) -> list[str]:
    if isinstance(value, (str, bytes, bytearray)):
        text = str(value or "").strip()
        return [text] if text else []
    return _string_list(value)


def _normalize_routine_id(value: Any) -> str:
    return str(value or "").strip().upper().replace("-", "_").replace(" ", "_")


def _promax_030206_unit_filial_map() -> dict[str, str]:
    mapping = dict(_PROMAX_030206_UNIT_FILIAL_DEFAULTS)
    raw_value = os.environ.get("PROMAX_030206_UNIT_FILIAL_MAP", "")
    for chunk in raw_value.split(","):
        if ":" not in chunk:
            continue
        unit, filial = (part.strip() for part in chunk.split(":", 1))
        if unit and filial:
            mapping[unit] = filial
    return mapping


def _promax_020304_unit_filial_map() -> dict[str, str]:
    mapping = dict(_PROMAX_030206_UNIT_FILIAL_DEFAULTS)
    for env_name in ("PROMAX_UNIT_FILIAL_MAP", "PROMAX_020304_UNIT_FILIAL_MAP"):
        raw_value = os.environ.get(env_name, "")
        for chunk in raw_value.split(","):
            if ":" not in chunk:
                continue
            unit, filial = (part.strip() for part in chunk.split(":", 1))
            if unit and filial:
                mapping[unit] = filial
    return mapping


def _promax_030206_publication_dir(result_details: Mapping[str, Any] | None) -> Path | None:
    return _promax_publication_dir(result_details, "030206 bot")


def _discover_promax_units_from_files(
    source_dir: Path,
    *,
    unit_filial_map: Mapping[str, str],
    suffix: str,
    min_mtime_epoch: float | None = None,
) -> list[str]:
    units: list[str] = []
    seen: set[str] = set()
    suffix_text = str(suffix or "").casefold()
    for path in sorted(source_dir.iterdir(), key=lambda item: item.name):
        if (
            not path.is_file()
            or path.name.startswith(".")
            or path.suffix.casefold() != suffix_text
            or not _arquivo_pertence_execucao_atual(path, min_mtime_epoch)
        ):
            continue
        name = path.name
        for unit in unit_filial_map:
            if unit in name and unit not in seen:
                seen.add(unit)
                units.append(unit)
                break
    return units


def _find_promax_020304_csv(
    source_dir: Path,
    unit: str,
    *,
    min_mtime_epoch: float | None = None,
) -> Path | None:
    return _find_promax_csv_by_unit(
        source_dir,
        unit,
        preferred_tokens=("020304", "20304", "estoque"),
        min_mtime_epoch=min_mtime_epoch,
    )


def _find_promax_csv_by_unit(
    source_dir: Path,
    unit: str,
    *,
    preferred_tokens: Sequence[str] = (),
    min_mtime_epoch: float | None = None,
) -> Path | None:
    unit_text = str(unit or "").strip()
    if not unit_text:
        return None
    tokens = tuple(str(token or "").casefold() for token in preferred_tokens if str(token or "").strip())
    candidates = [
        path
        for path in source_dir.glob("*.csv")
        if (
            path.is_file()
            and not path.name.startswith(".")
            and unit_text in path.name
            and _arquivo_pertence_execucao_atual(path, min_mtime_epoch)
        )
    ]
    if not candidates:
        return None
    return sorted(
        candidates,
        key=lambda path: (
            _promax_filename_score(path.name, preferred_tokens=tokens),
            path.stat().st_mtime,
            path.name,
        ),
    )[-1]


def _find_first_csv_by_tokens(
    source_dir: Path,
    *,
    preferred_tokens: Sequence[str] = (),
    min_mtime_epoch: float | None = None,
) -> Path | None:
    tokens = tuple(str(token or "").casefold() for token in preferred_tokens if str(token or "").strip())
    candidates = [
        path
        for path in source_dir.glob("*.csv")
        if (
            path.is_file()
            and not path.name.startswith(".")
            and _arquivo_pertence_execucao_atual(path, min_mtime_epoch)
        )
    ]
    if not candidates:
        return None
    return sorted(
        candidates,
        key=lambda path: (
            _promax_filename_score(path.name, preferred_tokens=tokens),
            path.stat().st_mtime,
            path.name,
        ),
    )[-1]


def _promax_filename_score(name: str, *, preferred_tokens: Sequence[str] = ()) -> int:
    normalized = str(name or "").casefold().replace(".", "").replace(",", "").replace("_", "")
    if any(token and token in normalized for token in preferred_tokens):
        return 3
    return 1


def _promax_no_content_units(result_details: Mapping[str, Any] | None) -> set[str]:
    if not isinstance(result_details, Mapping):
        return set()
    raw_units = result_details.get("no_content_units")
    units: set[str] = set()
    if isinstance(raw_units, Sequence) and not isinstance(raw_units, (str, bytes, bytearray)):
        for item in raw_units:
            unit = str(item or "").strip()
            if unit:
                units.add(unit)
    return units


def _promax_run_started_at_epoch(result_details: Mapping[str, Any] | None) -> float | None:
    if not isinstance(result_details, Mapping):
        return None
    raw_value = result_details.get("run_started_at_epoch")
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _arquivo_pertence_execucao_atual(path: Path, min_mtime_epoch: float | None) -> bool:
    if min_mtime_epoch is None:
        return True
    try:
        return path.stat().st_mtime >= min_mtime_epoch
    except OSError:
        return False


def _tem_arquivo_novo_17_06(source_dir: Path | None, result: PromaxRunResult) -> bool:
    """A pasta tem .inf/.csv da 17.06 gravado nesta execução?"""
    if source_dir is None or not source_dir.is_dir():
        return False
    details = result.details if isinstance(result.details, Mapping) else {}
    try:
        inicio = float(details.get("run_started_at_epoch") or 0)
    except (TypeError, ValueError):
        inicio = 0.0
    return any(
        path.is_file()
        and path.suffix.lower() in {".csv", ".inf"}
        and _arquivo_pertence_execucao_atual(path, inicio or None)
        for path in source_dir.iterdir()
    )


def _normalize_liga_bi_filename(name: str) -> str:
    """Map the Promax 17.06 .inf export to the API's accepted CSV name."""
    raw_name = Path(str(name or "")).name
    match = re.fullmatch(r"17\.06_([A-Z]+)_(\d{4})_(\d{2})\.inf", raw_name, re.IGNORECASE)
    if match:
        return f"{match.group(1).upper()}_{match.group(2)}_{match.group(3)}.csv"
    if re.fullmatch(r"(PATOS|SUME)_SET\.csv", raw_name, re.IGNORECASE):
        return f"{raw_name.split('_', 1)[0].upper()}_SET.csv"
    return Path(raw_name).with_suffix(".csv").name


def _arquivo_de_unidade_sem_conteudo(path: Path, no_content_units: set[str]) -> bool:
    return any(unit in path.name for unit in no_content_units)


def _promax_publication_dir(result_details: Mapping[str, Any] | None, folder_name: str) -> Path | None:
    metadata = result_details.get("metadata") if isinstance(result_details, Mapping) else None
    publication_mapping = metadata.get("publication_mapping") if isinstance(metadata, Mapping) else None
    if isinstance(publication_mapping, Mapping):
        for source, destination in publication_mapping.items():
            source_text = str(source or "")
            if Path(source_text).name.casefold() == folder_name.casefold():
                destination_text = str(destination or "").strip()
                if destination_text:
                    return Path(destination_text)
    return None


def _promax_publication_dir_by_relative(result_details: Mapping[str, Any] | None, relative_folder: str) -> Path | None:
    metadata = result_details.get("metadata") if isinstance(result_details, Mapping) else None
    publication_mapping = metadata.get("publication_mapping") if isinstance(metadata, Mapping) else None
    if not isinstance(publication_mapping, Mapping):
        return None
    wanted_parts = _normalized_path_parts(relative_folder)
    if not wanted_parts:
        return None
    for source, destination in publication_mapping.items():
        source_parts = _normalized_path_parts(str(source or ""))
        destination_parts = _normalized_path_parts(str(destination or ""))
        matches_source = len(source_parts) >= len(wanted_parts) and source_parts[-len(wanted_parts):] == wanted_parts
        matches_destination = len(destination_parts) >= len(wanted_parts) and destination_parts[-len(wanted_parts):] == wanted_parts
        if matches_source or matches_destination:
            destination_text = str(destination or "").strip()
            if destination_text:
                return Path(destination_text)
    return None


def _promax_liga_entrega_publication_dir(
    result_details: Mapping[str, Any] | None,
    relative_folder: str,
) -> Path | None:
    mapped_dir = _promax_publication_dir_by_relative(result_details, relative_folder)
    if mapped_dir is not None and mapped_dir.is_dir():
        return mapped_dir

    aliases = _promax_liga_entrega_folder_aliases(relative_folder)
    for root in _promax_liga_entrega_reports_roots():
        for alias in aliases:
            candidate = root.joinpath(*alias.replace("\\", "/").split("/"))
            if candidate.is_dir():
                return candidate
    return None


def _promax_liga_entrega_folder_aliases(relative_folder: str) -> tuple[str, ...]:
    normalized = str(relative_folder or "").replace("\\", "/").strip("/")
    aliases: list[str] = [normalized] if normalized else []
    # O renomeador do Promax usa 031149 para a rotina 03.11.49.02.
    if normalized.casefold() == "03.11.49.02":
        aliases.append("031149")
    return tuple(dict.fromkeys(aliases))


def _promax_liga_entrega_reports_roots() -> tuple[Path, ...]:
    configured_roots: list[Path] = []
    for env_name in (
        "PROMAX_LIGA_ENTREGA_REPORTS_ROOT",
        "PROMAX_ENTREGA_REPORTS_ROOT",
        "LIGA_ENTREGA_REPORTS_ROOT",
    ):
        raw_value = os.environ.get(env_name, "")
        for chunk in raw_value.split(os.pathsep):
            text = chunk.strip().strip('"')
            if text:
                configured_roots.append(Path(text))

    year = datetime.now(PROMAX_LOCAL_TIMEZONE).date().year
    default_roots = [
        # A automacao ainda conserva a copia local antes/depois da publicacao.
        # Ela e a ultima alternativa quando o mapa de publicacao nao traz a
        # pasta (por exemplo, quando o renomeador troca 031149 por 03.11.49.02).
        PROJECT_ROOT.parent / "Relatorios",
        Path("M:/REVENDA") / f"SDPO {year}" / "DPO" / "PILAR ENTREGA" / "RELATORIOS",
        Path(r"\\dc01n\publico_patos\REVENDA")
        / f"SDPO {year}"
        / "DPO"
        / "PILAR ENTREGA"
        / "RELATORIOS",
    ]

    roots: list[Path] = []
    seen: set[str] = set()
    for root in [*configured_roots, *default_roots]:
        key = str(root).casefold()
        if key and key not in seen:
            roots.append(root)
            seen.add(key)
    return tuple(roots)


def _normalized_path_parts(value: str) -> tuple[str, ...]:
    text = str(value or "").replace("\\", "/")
    return tuple(part.casefold() for part in text.split("/") if part and part not in {".", ".."})


def load_project_env(project_root: Path = PROJECT_ROOT) -> Path | None:
    configured_path = os.environ.get("BOT_ENV_FILE", ".env").strip() or ".env"
    env_path = Path(configured_path).expanduser()
    if not env_path.is_absolute():
        env_path = project_root / env_path
    if not env_path.is_file():
        return None

    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.lower().startswith("export "):
            line = line[7:].lstrip()
        name, value = line.split("=", 1)
        name = name.strip()
        if not _ENV_NAME_PATTERN.fullmatch(name):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ.setdefault(name, value)
    return env_path


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("PROMAX_WORKER_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    load_project_env()
    instance_lock = acquire_single_instance_lock()
    if instance_lock is None:
        LOGGER.info("Outro worker Promax ja esta em execucao.")
        return 0
    try:
        worker = build_worker(WorkerConfig.from_env())
    except (OSError, ValueError) as exc:
        LOGGER.error("Configuracao invalida do worker Promax: %s", exc)
        return 2

    try:
        worker.run_forever()
    except KeyboardInterrupt:
        LOGGER.info("Worker Promax interrompido.")
    return 0


def acquire_single_instance_lock() -> BinaryIO | None:
    configured_path = os.environ.get("PROMAX_WORKER_LOCK_FILE", "").strip()
    lock_path = _resolve_lock_path(configured_path, filename="promax_worker.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    if not _try_lock_first_byte(handle):
        handle.close()
        return None
    return handle


def _resolve_lock_path(configured_path: str, *, filename: str) -> Path:
    if configured_path.strip():
        return Path(configured_path).expanduser()
    candidates: list[Path] = []
    for env_name in ("PROGRAMDATA", "LOCALAPPDATA"):
        base = os.environ.get(env_name, "").strip()
        if base:
            candidates.append(Path(base) / "bot_api" / "locks" / filename)
    candidates.append(Path(tempfile.gettempdir()) / f"bot_api_{filename}")
    for candidate in candidates:
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            return candidate
        except OSError:
            continue
    return Path(tempfile.gettempdir()) / f"bot_api_{filename}"


def _try_lock_first_byte(handle: BinaryIO) -> bool:
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError):
        return False
    return True


def _unlock_first_byte(handle: BinaryIO) -> None:
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _job_id(job: Mapping[str, Any]) -> str:
    value = job.get("job_id") or job.get("id")
    job_id = str(value or "").strip()
    if not job_id:
        raise ValueError("Claimed Promax job does not contain job_id.")
    return job_id


def _job_profile(job: Mapping[str, Any]) -> str:
    candidates: list[object] = [
        job.get("profile"),
        job.get("perfil"),
        job.get("profile_path"),
        job.get("perfil_path"),
        job.get("category"),
    ]
    payload = job.get("payload")
    if isinstance(payload, Mapping):
        candidates.extend(
            [
                payload.get("profile"),
                payload.get("perfil"),
                payload.get("profile_path"),
                payload.get("perfil_path"),
                payload.get("category"),
            ]
        )
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value
    raise ValueError("Claimed Promax job does not contain a profile.")


def _job_lease_token(job: Mapping[str, Any]) -> str:
    lease_token = str(job.get("lease_token") or "").strip()
    if not lease_token:
        raise ValueError("Claimed Promax job does not contain lease_token.")
    return lease_token


def _control_flag(payload: Mapping[str, Any], *, key: str, job_id: str) -> bool:
    if key == "cancel_requested":
        stop_job_ids = payload.get("stop_job_ids")
        if isinstance(stop_job_ids, (list, tuple, set, frozenset)):
            if job_id in {str(value or "").strip() for value in stop_job_ids}:
                return True

    candidates: list[Mapping[str, Any]] = [payload]
    nested_control = payload.get("control")
    if isinstance(nested_control, Mapping):
        candidates.append(nested_control)
        stop_job_ids = nested_control.get("stop_job_ids")
        if key == "cancel_requested" and isinstance(
            stop_job_ids,
            (list, tuple, set, frozenset),
        ):
            if job_id in {str(value or "").strip() for value in stop_job_ids}:
                return True
    active_job = payload.get("job") or payload.get("active_job")
    if isinstance(active_job, Mapping):
        candidates.append(active_job)

    for candidate in candidates:
        candidate_job_id = str(candidate.get("job_id") or candidate.get("id") or "").strip()
        if candidate_job_id and candidate_job_id != job_id:
            continue
        if candidate.get(key) is True:
            return True
    return False


def _env_int(name: str, default: int) -> int:
    raw_value = os.environ.get(name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        return int(raw_value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer.") from exc


def _env_float(name: str, default: float) -> float:
    raw_value = os.environ.get(name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        return float(raw_value)
    except ValueError as exc:
        raise ValueError(f"{name} must be numeric.") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw_value = os.environ.get(name)
    if raw_value is None or not raw_value.strip():
        return default
    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "sim", "on"}:
        return True
    if normalized in {"0", "false", "no", "nao", "não", "off"}:
        return False
    raise ValueError(f"{name} must be boolean.")


def redact_log_message(message: str) -> str:
    redacted = _BEARER_LOG_PATTERN.sub("Bearer [REDACTED]", str(message or ""))
    return _SENSITIVE_LOG_PATTERN.sub(r"\1\2[REDACTED]", redacted)


if __name__ == "__main__":
    raise SystemExit(main())
