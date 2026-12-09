from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from datetime import date
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

from .promax_client import normalize_status


LineCallback = Callable[[str, str], None]
EventCallback = Callable[[Mapping[str, Any]], None]
TickCallback = Callable[[], None]
ControlCallback = Callable[[], bool]
_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class PromaxRunnerConfigurationError(ValueError):
    """Invalid local Promax driver configuration."""


@dataclass(frozen=True)
class PromaxRunnerConfig:
    driver_dir: Path
    python_executable: Path
    heartbeat_interval_seconds: float = 15.0
    control_interval_seconds: float = 5.0
    max_runtime_seconds: float = 900.0

    @classmethod
    def from_values(
        cls,
        *,
        driver_dir: str | os.PathLike[str],
        python_executable: str | os.PathLike[str],
        heartbeat_interval_seconds: float = 15.0,
        control_interval_seconds: float = 5.0,
        max_runtime_seconds: float = 900.0,
    ) -> PromaxRunnerConfig:
        driver_path = Path(driver_dir).expanduser().resolve()
        python_path = Path(python_executable).expanduser().resolve()
        config = cls(
            driver_dir=driver_path,
            python_executable=python_path,
            heartbeat_interval_seconds=float(heartbeat_interval_seconds),
            control_interval_seconds=float(control_interval_seconds),
            max_runtime_seconds=float(max_runtime_seconds),
        )
        config.validate()
        return config

    @property
    def cli_path(self) -> Path:
        return self.driver_dir / "cli.py"

    def validate(self) -> None:
        if not self.driver_dir.is_dir():
            raise PromaxRunnerConfigurationError(
                f"PROMAX_DRIVER_DIR is not a directory: {self.driver_dir}"
            )
        if not self.cli_path.is_file():
            raise PromaxRunnerConfigurationError(f"Promax cli.py was not found: {self.cli_path}")
        if not self.python_executable.is_file():
            raise PromaxRunnerConfigurationError(
                f"PROMAX_PYTHON is not a file: {self.python_executable}"
            )
        if self.heartbeat_interval_seconds <= 0:
            raise PromaxRunnerConfigurationError("Heartbeat interval must be positive.")
        if self.control_interval_seconds <= 0:
            raise PromaxRunnerConfigurationError("Control interval must be positive.")
        if self.max_runtime_seconds <= 0:
            raise PromaxRunnerConfigurationError("Maximum runtime must be positive.")


@dataclass(frozen=True)
class PromaxRunResult:
    status: str
    return_code: int
    child_pid: int
    cancelled: bool = False
    stopped: bool = False
    error: str | None = None
    message: str | None = None
    details: dict[str, Any] | None = None


class PromaxRunner:
    def __init__(
        self,
        config: PromaxRunnerConfig,
        *,
        popen_factory: Callable[..., Any] = subprocess.Popen,
        monotonic: Callable[[], float] = time.monotonic,
        wall_time: Callable[[], float] = time.time,
        taskkill_runner: Callable[..., Any] = subprocess.run,
        platform: str = os.name,
    ) -> None:
        config.validate()
        self.config = config
        self._popen_factory = popen_factory
        self._monotonic = monotonic
        self._wall_time = wall_time
        self._taskkill_runner = taskkill_runner
        self._platform = platform

    def build_command(self, job: Mapping[str, Any]) -> list[str]:
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            payload = job
        site = str(payload.get("site") or job.get("site") or "promax").strip().lower()
        if site == "cora":
            return self._build_cora_command(job, payload)
        if site != "promax":
            raise ValueError(f"Unsupported worker site: {site!r}.")
        job_type = str(job.get("job_type") or "").strip()
        operation = str(payload.get("operation") or "").strip()
        job_id = str(job.get("id") or job.get("job_id") or "").strip()
        normalized_job_kind = _normalize_job_kind(operation or job_type)
        if normalized_job_kind == "digitacao_030104":
            if job_type != "digitacao_030104" or operation != "digitacao_030104":
                raise ValueError("Invalid Promax order entry job.")
            digitacao = payload.get("digitacao")
            if not isinstance(digitacao, Mapping):
                raise ValueError("Promax order entry requires payload.digitacao.")
            if not job_id or not _IDENTIFIER_PATTERN.fullmatch(job_id):
                raise ValueError("Promax order entry requires a valid job id.")
            input_dir = self.config.driver_dir / "data" / "job_inputs"
            input_dir.mkdir(parents=True, exist_ok=True)
            input_path = input_dir / f"digitacao_030104_{job_id}.json"
            input_path.write_text(json.dumps(dict(digitacao), ensure_ascii=False), encoding="utf-8")
            command = [str(self.config.python_executable), str(self.config.cli_path), "digitacao-030104", "--arquivo", str(input_path), "--job-id", job_id]
            unidade_payload = str(payload.get("unidade") or "").strip()
            unidade_digitacao = str(digitacao.get("unidade") or "").strip()
            if unidade_payload and unidade_digitacao and unidade_payload != unidade_digitacao:
                raise ValueError("Promax order entry has conflicting unit values.")
            unidade = unidade_payload or unidade_digitacao
            if unidade:
                command.extend(["--unidade", unidade])
            if payload.get("salvar") is False:
                command.append("--nao-salvar")
            return command
        if normalized_job_kind in {"lancamento_grade", "lancamento_grade_020304"}:
            if job_type != normalized_job_kind or operation != normalized_job_kind:
                raise ValueError("Invalid Promax grade launch job.")
            lancamento = payload.get("lancamento")
            if not isinstance(lancamento, Mapping):
                raise ValueError("Promax grade launch requires payload.lancamento.")
            if not job_id or not _IDENTIFIER_PATTERN.fullmatch(job_id):
                raise ValueError("Promax grade launch requires a valid job id.")
            input_dir = self.config.driver_dir / "data" / "job_inputs"
            input_dir.mkdir(parents=True, exist_ok=True)
            input_path = input_dir / f"{normalized_job_kind}_{job_id}.json"
            input_path.write_text(json.dumps(dict(lancamento), ensure_ascii=False), encoding="utf-8")
            command = [
                str(self.config.python_executable),
                str(self.config.cli_path),
                "lancamento-grade-020304" if normalized_job_kind == "lancamento_grade_020304" else "lancamento-grade",
                "--arquivo",
                str(input_path),
                "--job-id",
                job_id,
            ]
            unidade = str(payload.get("unidade") or payload.get("unit") or "").strip()
            if unidade:
                command.extend(["--unidade", unidade])
            return command
        if normalized_job_kind == "emissao_nota_fiscal_diversas":
            return self._build_nota_fiscal_diversas_command(job_type, operation, job_id, payload)
        if job_type == "reprocess_publication" or operation == "reprocess_publication":
            if job_type != "reprocess_publication" or operation != "reprocess_publication":
                raise ValueError("Invalid Promax publication reprocessing job.")
            command = [
                str(self.config.python_executable),
                str(self.config.cli_path),
                "reprocessar-publicacao",
            ]
            if job_id:
                command.extend(["--job-id", job_id])
            return command

        if normalized_job_kind in {"fechamento_mapa", "mapa_fechamento"}:
            mapa = str(payload.get("mapa") or payload.get("map") or "").strip()
            if not mapa:
                raise ValueError("Promax fechamento-mapa job requires payload.mapa.")
            command = [
                str(self.config.python_executable),
                str(self.config.cli_path),
                "fechamento-mapa",
                "--mapa",
                mapa,
            ]
            ponto_apoio = str(payload.get("ponto_apoio") or payload.get("pontoApoio") or "").strip()
            if ponto_apoio and ponto_apoio != "0":
                command.extend(["--ponto-apoio", ponto_apoio])
            km_inicial = str(payload.get("km_inicial") or payload.get("kmInicial") or "").strip()
            km_prev = str(payload.get("km_prev") or payload.get("kmPrev") or payload.get("km_previsto") or payload.get("kmPrevisto") or "").strip()
            km_atual = str(
                payload.get("km_atual")
                or payload.get("kmAtual")
                or payload.get("km")
                or payload.get("km_fallback_atual")
                or payload.get("kmFallbackAtual")
                or ""
            ).strip()
            if not km_atual and km_inicial.isdigit() and km_prev.isdigit():
                km_atual = str(int(km_inicial) + int(km_prev))
            if km_atual:
                command.extend(["--km-atual", km_atual])
            if km_inicial:
                command.extend(["--km-inicial", km_inicial])
            if km_prev:
                command.extend(["--km-prev", km_prev])
            data_fechamento = str(
                payload.get("data_rotina")
                or payload.get("dataRotina")
                or payload.get("promax_date")
                or payload.get("data")
                or payload.get("caixa_date")
                or payload.get("caixaDate")
                or payload.get("start_date")
                or payload.get("startDate")
                or ""
            ).strip()
            if data_fechamento:
                date.fromisoformat(data_fechamento)
                command.extend(["--data", data_fechamento])
            unidade = str(payload.get("unit") or payload.get("unidade") or "").strip()
            units = _identifier_list(payload.get("units"), field_name="units")
            if not unidade and units:
                unidade = units[0]
            if unidade:
                command.extend(["--unidade", unidade])
            modo = str(payload.get("modo") or payload.get("mode") or "").strip().lower()
            if modo:
                if modo not in {"completo", "fisico", "financeiro", "prestacao", "030303", "030322"}:
                    raise ValueError("Promax fechamento-mapa modo must be completo, fisico, financeiro, 030303 or prestacao.")
                command.extend(["--modo", modo])
            if payload.get("save") is False or payload.get("salvar") is False:
                command.append("--nao-salvar")
            if payload.get("sessoes_separadas") is True or payload.get("separate_sessions") is True:
                command.append("--sessoes-separadas")
            if payload.get("fechar_ao_falhar") is True or payload.get("close_on_failure") is True:
                command.append("--fechar-ao-falhar")
            if job_id:
                command.extend(["--job-id", job_id])
            return command

        is_fechamento_reports_job = _is_botzapfechamento_job(payload, job_type, operation)
        clean_profile = (
            "botzapfechamento"
            if is_fechamento_reports_job
            else str(
                payload.get("profile")
                or payload.get("perfil")
                or payload.get("category")
                or job.get("job_type")
                or ""
            ).strip()
        )
        if not _IDENTIFIER_PATTERN.fullmatch(clean_profile):
            raise ValueError(f"Invalid Promax profile identifier: {clean_profile!r}.")

        entrypoint_command = "fechamento" if is_fechamento_reports_job else "relatorios"
        command = [
            str(self.config.python_executable),
            str(self.config.cli_path),
            entrypoint_command,
            "--perfil",
            clean_profile,
        ]
        send_dates = payload.get("send_dates", False)
        if not isinstance(send_dates, bool):
            raise ValueError("Promax send_dates flag must be boolean.")
        if send_dates:
            for field, option in (("start_date", "--data-inicial"), ("end_date", "--data-final")):
                raw_value = str(payload.get(field) or "").strip()
                if raw_value:
                    date.fromisoformat(raw_value)
                    command.extend([option, raw_value])

        routines = _payload_routines_for_profile(payload, clean_profile)
        if routines:
            command.extend(["--rotinas", *routines])

        units = _identifier_list(payload.get("units"), field_name="units")
        for unit in units:
            command.extend(["--unidade", unit])

        publish = payload.get("publish", True)
        if not isinstance(publish, bool):
            raise ValueError("Promax publish flag must be boolean.")
        command.append("--publicar" if publish else "--somente-baixar")

        if job_id:
            command.extend(["--job-id", job_id])

        download_workers = payload.get("download_workers")
        if download_workers is not None:
            normalized_workers = int(download_workers)
            if not 1 <= normalized_workers <= 8:
                raise ValueError("Promax download_workers must be between 1 and 8.")
            command.extend(["--download-workers", str(normalized_workers)])
        return command

    def _build_nota_fiscal_diversas_command(
        self,
        job_type: str,
        operation: str,
        job_id: str,
        payload: Mapping[str, Any],
    ) -> list[str]:
        """Grava a nota em data/job_inputs e chama o comando do driver.

        O conteúdo vai por arquivo, não pela linha de comando, para que o log
        "Comando Promax: ..." mostre apenas caminho, job e unidade.
        """
        if job_type != "emissao_nota_fiscal_diversas" or operation != "emissao_nota_fiscal_diversas":
            raise ValueError("Invalid Promax fiscal note job.")
        nota = payload.get("nota")
        if not isinstance(nota, Mapping):
            raise ValueError("Promax fiscal note job requires payload.nota.")
        if not job_id or not _IDENTIFIER_PATTERN.fullmatch(job_id):
            raise ValueError("Promax fiscal note job requires a valid job id.")
        unidade_payload = str(payload.get("unidade") or "").strip()
        unidade_nota = str(nota.get("unidade") or "").strip()
        if unidade_payload and unidade_nota and unidade_payload != unidade_nota:
            raise ValueError("Promax fiscal note job has conflicting unit values.")
        unidade = unidade_payload or unidade_nota
        if not unidade.isdigit():
            raise ValueError("Promax fiscal note job requires a numeric unit.")
        input_dir = self.config.driver_dir / "data" / "job_inputs"
        input_dir.mkdir(parents=True, exist_ok=True)
        input_path = input_dir / f"emissao_nota_fiscal_diversas_{job_id}.json"
        input_path.write_text(json.dumps(dict(nota), ensure_ascii=False), encoding="utf-8")
        return [
            str(self.config.python_executable),
            str(self.config.cli_path),
            "nota-fiscal-diversas",
            "--arquivo",
            str(input_path),
            "--job-id",
            job_id,
            "--unidade",
            unidade,
        ]

    def _build_cora_command(self, job: Mapping[str, Any], payload: Mapping[str, Any]) -> list[str]:
        operation = str(payload.get("operation") or job.get("job_type") or "").strip()
        if not _IDENTIFIER_PATTERN.fullmatch(operation):
            raise ValueError("Cora job requires a valid operation identifier.")
        cli_path = self.config.driver_dir / "cora-web-driver" / "cli.py"
        if not cli_path.is_file():
            raise PromaxRunnerConfigurationError(f"Cora cli.py was not found: {cli_path}")
        command = [
            str(self.config.python_executable),
            str(cli_path),
            "executar", "--operacao", operation,
        ]
        job_id = str(job.get("id") or job.get("job_id") or "").strip()
        if job_id:
            command.extend(["--job-id", job_id])
        return command

    def run(
        self,
        job: Mapping[str, Any],
        *,
        on_line: LineCallback,
        on_event: EventCallback | None = None,
        heartbeat: TickCallback,
        cancel_requested: ControlCallback,
        stop_requested: ControlCallback | None = None,
    ) -> PromaxRunResult:
        command = self.build_command(job)
        payload = job.get("payload")
        site = str((payload.get("site") if isinstance(payload, Mapping) else job.get("site")) or "promax").strip().lower()
        on_line("stdout", f"Comando {site.capitalize()}: {subprocess.list2cmdline(command)}")
        environment = os.environ.copy()
        credentials = job.get("promax_credentials")
        if isinstance(credentials, Mapping):
            username = str(credentials.get("username") or "").strip()
            password = str(credentials.get("password") or "")
            if username and password:
                # The driver already reads these names.  They are passed only
                # to this child process and never rendered in the command/log.
                environment["PROMAX_RUNTIME_USER"] = username
                environment["PROMAX_RUNTIME_PASS"] = password
        if site == "cora":
            cora_credentials = job.get("cora_credentials")
            if isinstance(cora_credentials, Mapping):
                username = str(cora_credentials.get("username") or "").strip()
                password = str(cora_credentials.get("password") or "")
                if username and password:
                    environment["CORA_RUNTIME_USER"] = username
                    environment["CORA_RUNTIME_PASS"] = password
        run_started_at_epoch = self._wall_time()
        process = self._popen_factory(
            command,
            cwd=str(self.config.driver_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            shell=False,
            env=environment,
        )
        if process.stdout is None or process.stderr is None:
            raise RuntimeError("Promax subprocess did not expose stdout and stderr.")

        output_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        readers = (
            _start_reader("stdout", process.stdout, output_queue),
            _start_reader("stderr", process.stderr, output_queue),
        )
        open_streams = len(readers)
        child_pid = int(process.pid)
        cancelled = False
        stopped = False
        termination_requested = False
        timed_out = False
        last_stderr = ""
        result_message = ""
        result_details: dict[str, Any] = {}
        now = self._monotonic()
        deadline = now + self.config.max_runtime_seconds
        next_heartbeat = now
        next_control = now

        while process.poll() is None or open_streams:
            now = self._monotonic()
            if process.poll() is None and now >= deadline and not termination_requested:
                termination_requested = True
                timed_out = True
                on_line(
                    "stderr",
                    f"Tempo limite de {int(self.config.max_runtime_seconds)}s excedido; encerrando processo Promax.",
                )
                terminate_process_tree(
                    child_pid,
                    platform=self._platform,
                    run=self._taskkill_runner,
                )
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except Exception:
                        pass
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        on_line(
                            "stderr",
                            "Subprocesso Promax nao encerrou apos o timeout; o job sera finalizado como falha.",
                        )
                        break
            if process.poll() is None and now >= next_heartbeat:
                heartbeat()
                next_heartbeat = now + self.config.heartbeat_interval_seconds

            if process.poll() is None and now >= next_control:
                should_stop = bool(stop_requested and stop_requested())
                should_cancel = bool(cancel_requested())
                if (should_stop or should_cancel) and not termination_requested:
                    termination_requested = True
                    stopped = should_stop
                    cancelled = should_cancel and not should_stop
                    on_line(
                        "stderr",
                        "Cancelamento detectado; encerrando processo Promax em execucao.",
                    )
                    terminate_process_tree(
                        child_pid,
                        platform=self._platform,
                        run=self._taskkill_runner,
                    )
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        try:
                            process.kill()
                        except Exception:
                            pass
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            on_line(
                                "stderr",
                                "Subprocesso Promax nao encerrou apos taskkill/process.kill; finalizando job como cancelado.",
                            )
                            break
                next_control = now + self.config.control_interval_seconds

            try:
                stream, line = output_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                open_streams -= 1
                continue
            if stream == "stderr":
                last_stderr = line
            result_event = _parse_job_event(line) if stream == "stdout" else None
            if result_event is not None:
                if str(result_event.get("event") or "").endswith("_partial_result"):
                    if on_event is not None:
                        on_event(result_event)
                    continue
                result_message = str(result_event.get("message") or "").strip()
                result_details = {
                    key: value
                    for key, value in result_event.items()
                    if key not in {"event", "message"}
                }
                if result_message:
                    on_line("stdout", f"Resumo final: {result_message}")
                continue
            on_line(stream, line)

        for reader in readers:
            reader.join(timeout=1)
        polled_return_code = process.poll()
        if polled_return_code is None and termination_requested:
            return_code = 1
        else:
            return_code = int(process.wait())
        if timed_out:
            status = "failed"
        elif stopped:
            status = "stopped"
        elif cancelled:
            status = "cancelled"
        elif return_code == 0:
            status = "success"
        elif return_code == 10:
            status = "partial_success"
        else:
            status = "failed"
        error = None
        if status == "failed":
            error = (
                (f"Execucao Promax excedeu o tempo limite de {int(self.config.max_runtime_seconds)} segundos." if timed_out else "")
                or last_stderr
                or result_message
                or f"Promax process exited with code {return_code}."
            )
        if not result_message:
            result_message = {
                "success": "Execucao Promax concluida com sucesso.",
                "partial_success": "Execucao Promax concluida com pendencias; consulte os logs.",
                "cancelled": "Execucao Promax cancelada.",
                "stopped": "Worker Promax interrompido.",
                "failed": error or "Execucao Promax falhou.",
            }[status]
        return PromaxRunResult(
            status=normalize_status(status),
            return_code=return_code,
            child_pid=child_pid,
            cancelled=cancelled,
            stopped=stopped,
            error=error,
            message=result_message,
            details={
                **result_details,
                "run_started_at_epoch": run_started_at_epoch,
            },
        )


def terminate_process_tree(
    pid: int,
    *,
    platform: str = os.name,
    run: Callable[..., Any] = subprocess.run,
) -> None:
    clean_pid = int(pid)
    if clean_pid <= 0:
        raise ValueError("Subprocess PID must be positive.")
    if platform != "nt":
        raise RuntimeError("Promax process-tree cancellation is supported only on Windows.")
    run(
        ["taskkill", "/PID", str(clean_pid), "/T", "/F"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        shell=False,
    )


def _start_reader(
    stream_name: str,
    stream: TextIO,
    output_queue: queue.Queue[tuple[str, str | None]],
) -> threading.Thread:
    def read_lines() -> None:
        try:
            for raw_line in iter(stream.readline, ""):
                output_queue.put((stream_name, raw_line.rstrip("\r\n")))
        finally:
            stream.close()
            output_queue.put((stream_name, None))

    thread = threading.Thread(
        target=read_lines,
        name=f"promax-{stream_name}-reader",
        daemon=True,
    )
    thread.start()
    return thread


def _parse_job_event(line: str) -> dict[str, Any] | None:
    clean_line = str(line or "").strip()
    if not clean_line.startswith("{"):
        return None
    try:
        payload = json.loads(clean_line)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get("event") not in {"promax_job_result", "promax_partial_result", "cora_job_result", "cora_partial_result"}:
        return None
    return payload


def _normalize_job_kind(value: object) -> str:
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _is_botzapfechamento_job(payload: Mapping[str, Any], job_type: object, operation: object) -> bool:
    direct_values = (
        job_type,
        operation,
        payload.get("category"),
        payload.get("profile"),
        payload.get("perfil"),
    )
    if any(str(value or "").strip().lower() == "botzapfechamento" for value in direct_values):
        return True

    groups = payload.get("groups")
    if not isinstance(groups, Sequence) or isinstance(groups, (str, bytes, bytearray)):
        return False
    return any(
        isinstance(group, Mapping)
        and str(group.get("category") or "").strip().lower() == "botzapfechamento"
        for group in groups
    )


def _identifier_list(value: object, *, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError(f"Promax {field_name} must be a list.")
    normalized: list[str] = []
    for raw_item in value:
        item = str(raw_item or "").strip()
        if not _IDENTIFIER_PATTERN.fullmatch(item):
            raise ValueError(f"Promax {field_name} contains an invalid identifier.")
        if item not in normalized:
            normalized.append(item)
    return normalized


def _payload_routines_for_profile(payload: Mapping[str, Any], profile: str) -> list[str]:
    routines = _identifier_list(payload.get("routines"), field_name="routines")
    if routines:
        return routines

    groups = payload.get("groups")
    if groups is None:
        return []
    if not isinstance(groups, Sequence) or isinstance(groups, (str, bytes, bytearray)):
        raise ValueError("Promax groups must be a list.")

    selected: list[str] = []
    clean_profile = str(profile or "").strip()
    for index, group in enumerate(groups, start=1):
        if not isinstance(group, Mapping):
            raise ValueError("Promax groups must contain objects.")
        category = str(group.get("category") or "").strip()
        if category and category != clean_profile:
            continue
        for routine in _identifier_list(group.get("routines"), field_name=f"groups[{index}].routines"):
            if routine not in selected:
                selected.append(routine)
    return selected
