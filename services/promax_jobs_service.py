from __future__ import annotations

from calendar import monthrange
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from threading import RLock
from typing import Any, Iterator, Literal, Mapping, Sequence, TypedDict, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bot_api.db import get_connection_pool
from bot_api.services.pedido_horario_bloqueio import validar_janela
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool


DEFAULT_SCHEMA = "promax"
DEFAULT_CONCURRENCY_KEY = "promax"
DEFAULT_TIMEZONE = "America/Fortaleza"
# Emissão fiscal: nunca dois jobs em paralelo (nem em bots diferentes), nunca
# retry automático e falha sempre marcada para revisão humana.
EXCLUSIVE_FISCAL_JOB_TYPES: tuple[str, ...] = ("emissao_nota_fiscal_diversas",)

JobStatus = Literal[
    "pending",
    "running",
    "success",
    "partial_success",
    "failed",
    "cancel_requested",
    "cancelled",
]
ScheduleType = Literal["daily", "weekly", "monthly"]

JOB_STATUSES: tuple[JobStatus, ...] = (
    "pending",
    "running",
    "success",
    "partial_success",
    "failed",
    "cancel_requested",
    "cancelled",
)
ACTIVE_JOB_STATUSES: tuple[JobStatus, ...] = ("running", "cancel_requested")
TERMINAL_JOB_STATUSES: tuple[JobStatus, ...] = (
    "success",
    "partial_success",
    "failed",
    "cancelled",
)
WORKER_TERMINAL_STATUSES: tuple[JobStatus, ...] = TERMINAL_JOB_STATUSES
SCHEDULE_TYPES: tuple[ScheduleType, ...] = ("daily", "weekly", "monthly")
LOG_LEVELS = ("debug", "info", "warning", "error")

JOBS_TABLE = "jobs"
JOB_LOGS_TABLE = "job_logs"
SCHEDULES_TABLE = "schedules"
WORKER_HEARTBEATS_TABLE = "worker_heartbeats"
QUEUE_STATE_TABLE = "queue_state"
WORKER_ASSIGNMENTS_TABLE = "worker_assignments"
WORKER_CREDENTIALS_TABLE = "worker_credentials"
PEDIDO_DIGITACAO_CONFIG_TABLE = "pedido_digitacao_config"


class JobRecord(TypedDict):
    id: str
    job_type: str
    payload: dict[str, Any]
    status: JobStatus
    priority: int
    concurrency_key: str
    idempotency_key: str | None
    source_schedule_id: str | None
    triggered_by_job_id: str | None
    scheduled_for: str | None
    available_at: str
    attempt_count: int
    lease_token: str | None
    leased_by: str | None
    lease_expires_at: str | None
    heartbeat_at: str | None
    cancel_requested_at: str | None
    cancel_requested_by: str | None
    cancel_reason: str
    result: dict[str, Any] | None
    error: str
    failure_reason: str
    needs_review: bool
    created_by: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    updated_at: str


class JobLogRecord(TypedDict):
    id: int
    job_id: str
    level: str
    message: str
    data: dict[str, Any]
    worker_id: str | None
    lease_token: str | None
    created_at: str


class JobDetails(TypedDict):
    job: JobRecord
    logs: list[JobLogRecord]


class ScheduleRecord(TypedDict):
    id: str
    name: str
    job_type: str
    payload: dict[str, Any]
    schedule_type: ScheduleType
    timezone: str
    time_of_day: str
    weekday: int | None
    day_of_month: int | None
    trigger_after_schedule_id: str | None
    enabled: bool
    next_run_at: str
    last_enqueued_for: str | None
    created_by: str
    created_at: str
    updated_at: str


class QueueStateRecord(TypedDict):
    paused: bool
    pause_reason: str
    paused_by: str | None
    paused_at: str | None
    revision: int
    updated_at: str


class HeartbeatResult(TypedDict):
    job_id: str
    status: JobStatus
    cancel_requested: bool
    lease_expires_at: str
    heartbeat_at: str


@dataclass(frozen=True)
class ScheduleDefinition:
    schedule_type: ScheduleType
    time_of_day: time
    timezone: str
    weekday: int | None = None
    day_of_month: int | None = None


class LeaseLostError(RuntimeError):
    """Raised when a worker tries to mutate a job without its current lease."""


class _Unset:
    pass


_UNSET = _Unset()


def validate_schedule_definition(
    *,
    schedule_type: str,
    time_of_day: str | time,
    timezone_name: str = DEFAULT_TIMEZONE,
    weekday: int | None = None,
    day_of_month: int | None = None,
) -> ScheduleDefinition:
    normalized_type = str(schedule_type or "").strip().lower()
    if normalized_type not in SCHEDULE_TYPES:
        raise ValueError("schedule_type deve ser daily, weekly ou monthly.")

    parsed_time = _parse_time(time_of_day)
    normalized_timezone = str(timezone_name or "").strip()
    if not normalized_timezone:
        raise ValueError("timezone e obrigatorio.")
    try:
        ZoneInfo(normalized_timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Timezone invalido: {normalized_timezone}.") from exc

    if normalized_type == "daily":
        if weekday is not None or day_of_month is not None:
            raise ValueError("Agenda daily nao aceita weekday ou day_of_month.")
    elif normalized_type == "weekly":
        if isinstance(weekday, bool) or not isinstance(weekday, int) or not 0 <= weekday <= 6:
            raise ValueError("Agenda weekly exige weekday entre 0 (segunda) e 6 (domingo).")
        if day_of_month is not None:
            raise ValueError("Agenda weekly nao aceita day_of_month.")
    else:
        if isinstance(day_of_month, bool) or not isinstance(day_of_month, int) or not 1 <= day_of_month <= 31:
            raise ValueError("Agenda monthly exige day_of_month entre 1 e 31.")
        if weekday is not None:
            raise ValueError("Agenda monthly nao aceita weekday.")

    return ScheduleDefinition(
        schedule_type=cast(ScheduleType, normalized_type),
        time_of_day=parsed_time,
        timezone=normalized_timezone,
        weekday=weekday,
        day_of_month=day_of_month,
    )


def calculate_next_run(
    definition: ScheduleDefinition,
    *,
    after: datetime,
) -> datetime:
    """Return the first scheduled instant strictly after ``after`` in UTC."""
    after_utc = _aware_utc(after, field_name="after")
    timezone = ZoneInfo(definition.timezone)
    local_after = after_utc.astimezone(timezone)

    if definition.schedule_type == "daily":
        candidate_date = local_after.date()
        candidate = _local_datetime(candidate_date, definition.time_of_day, timezone)
        if candidate <= local_after:
            candidate = _local_datetime(candidate_date + timedelta(days=1), definition.time_of_day, timezone)
        return candidate.astimezone(UTC)

    if definition.schedule_type == "weekly":
        assert definition.weekday is not None
        days_ahead = (definition.weekday - local_after.weekday()) % 7
        candidate_date = local_after.date() + timedelta(days=days_ahead)
        candidate = _local_datetime(candidate_date, definition.time_of_day, timezone)
        if candidate <= local_after:
            candidate = _local_datetime(candidate_date + timedelta(days=7), definition.time_of_day, timezone)
        return candidate.astimezone(UTC)

    assert definition.day_of_month is not None
    year = local_after.year
    month = local_after.month
    candidate_date = _monthly_date(year, month, definition.day_of_month)
    candidate = _local_datetime(candidate_date, definition.time_of_day, timezone)
    if candidate <= local_after:
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
        candidate_date = _monthly_date(year, month, definition.day_of_month)
        candidate = _local_datetime(candidate_date, definition.time_of_day, timezone)
    return candidate.astimezone(UTC)


class PromaxJobsService:
    def __init__(
        self,
        database_url: str,
        *,
        schema: str = DEFAULT_SCHEMA,
        connect_timeout_seconds: float = 3.0,
        max_concurrent_jobs: int = 1,
        credential_encryption_secret: str = "",
        pool: ConnectionPool[Any] | None = None,
    ) -> None:
        self.database_url = str(database_url or "").strip()
        self.schema = _normalize_schema(schema)
        self.connect_timeout_seconds = max(float(connect_timeout_seconds), 1.0)
        self.max_concurrent_jobs = max(1, int(max_concurrent_jobs))
        # This secret is deliberately not persisted with the credentials.  The
        # panel session secret is stable across container restarts and keeps the
        # Promax password unreadable in PostgreSQL backups.
        self.credential_encryption_secret = str(credential_encryption_secret or "").strip()
        self._pool = pool
        self._pool_lock = RLock()
        self._schema_lock = RLock()
        self._schema_ready = False

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            self._ensure_schema(conn)

    def enqueue_job(
        self,
        *,
        job_type: str,
        payload: Mapping[str, Any] | None = None,
        priority: int = 0,
        concurrency_key: str = DEFAULT_CONCURRENCY_KEY,
        idempotency_key: str | None = None,
        available_at: datetime | None = None,
        source_schedule_id: str | UUID | None = None,
        scheduled_for: datetime | None = None,
        created_by: str = "",
    ) -> JobRecord:
        jobs = self.enqueue_jobs(
            items=[
                {
                    "job_type": job_type,
                    "payload": payload,
                    "priority": priority,
                    "concurrency_key": concurrency_key,
                    "idempotency_key": idempotency_key,
                    "available_at": available_at,
                    "source_schedule_id": source_schedule_id,
                    "scheduled_for": scheduled_for,
                }
            ],
            created_by=created_by,
        )
        return jobs[0]

    def enqueue_jobs(
        self,
        *,
        items: Sequence[Mapping[str, Any]],
        created_by: str = "",
        available_at: datetime | None = None,
    ) -> list[JobRecord]:
        if not 1 <= len(items) <= 50:
            raise ValueError("items deve conter entre 1 e 50 jobs.")

        base_available_at = _aware_utc(
            available_at or datetime.now(UTC),
            field_name="available_at",
        )
        prepared: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            if not isinstance(item, Mapping):
                raise ValueError("Cada item do lote deve ser um objeto.")
            payload = item.get("payload")
            if payload is not None and not isinstance(payload, Mapping):
                raise ValueError("payload deve ser um objeto.")
            clean_job_type = _required_text(
                item.get("job_type"),
                field_name="job_type",
                max_length=120,
            )
            item_available_at = item.get("available_at")
            normalized_available_at = (
                _aware_utc(item_available_at, field_name="available_at")
                if item_available_at is not None
                else base_available_at + timedelta(microseconds=index)
            )
            scheduled_for = item.get("scheduled_for")
            prepared.append(
                {
                    "id": str(uuid4()),
                    "job_type": clean_job_type,
                    "payload": self._apply_worker_assignment(clean_job_type, dict(payload or {})),
                    "priority": int(item.get("priority", 0)),
                    "concurrency_key": _required_text(
                        item.get("concurrency_key", DEFAULT_CONCURRENCY_KEY),
                        field_name="concurrency_key",
                        max_length=120,
                    ),
                    "idempotency_key": _optional_text(
                        item.get("idempotency_key"),
                        max_length=300,
                    ),
                    "source_schedule_id": _uuid_text(
                        item.get("source_schedule_id"),
                        field_name="source_schedule_id",
                        allow_none=True,
                    ),
                    "scheduled_for": (
                        _aware_utc(scheduled_for, field_name="scheduled_for")
                        if scheduled_for is not None
                        else None
                    ),
                    "available_at": normalized_available_at,
                    "created_by": str(item.get("created_by", created_by) or "").strip(),
                }
            )

        rows: list[Mapping[str, Any]] = []
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                for index, item in enumerate(prepared):
                    cur.execute(
                        sql.SQL(
                            """
                            INSERT INTO {schema}.{jobs} (
                                id, job_type, payload, status, priority, concurrency_key,
                                idempotency_key, source_schedule_id, scheduled_for,
                                available_at, created_by
                            )
                            VALUES (
                                %s, %s, %s, 'pending', %s, %s,
                                %s, %s, %s, %s, %s
                            )
                            ON CONFLICT (idempotency_key) DO NOTHING
                            RETURNING *
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            jobs=sql.Identifier(JOBS_TABLE),
                        ),
                        (
                            item["id"],
                            item["job_type"],
                            Jsonb(item["payload"]),
                            item["priority"],
                            item["concurrency_key"],
                            item["idempotency_key"],
                            item["source_schedule_id"],
                            item["scheduled_for"],
                            item["available_at"],
                            item["created_by"],
                        ),
                    )
                    row = cur.fetchone()
                    if row is None and item["idempotency_key"] is not None:
                        cur.execute(
                            sql.SQL(
                                "SELECT * FROM {schema}.{jobs} WHERE idempotency_key = %s"
                            ).format(
                                schema=sql.Identifier(self.schema),
                                jobs=sql.Identifier(JOBS_TABLE),
                            ),
                            (item["idempotency_key"],),
                        )
                        row = cur.fetchone()
                    if row is None:
                        raise RuntimeError("Nao foi possivel enfileirar o job Promax.")
                    rows.append(row)
                    if str(row["id"]) == item["id"]:
                        self._append_log_cursor(
                            cur,
                            job_id=item["id"],
                            level="info",
                            message="Job enfileirado.",
                            data={
                                "created_by": item["created_by"],
                                "batch_position": index + 1,
                                "batch_size": len(prepared),
                            },
                        )
        return [_job_record(row) for row in rows]

    def list_worker_assignments(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        SELECT scope_type, category, routine, target_worker_id, updated_by, updated_at
                        FROM {schema}.{worker_assignments}
                        ORDER BY scope_type, category, routine
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        worker_assignments=sql.Identifier(WORKER_ASSIGNMENTS_TABLE),
                    )
                )
                rows = cur.fetchall()
        return [_worker_assignment_record(row) for row in rows]

    def list_worker_credentials(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(sql.SQL("SELECT worker_id, username_ciphertext, updated_by, updated_at FROM {schema}.{table} ORDER BY worker_id").format(schema=sql.Identifier(self.schema), table=sql.Identifier(WORKER_CREDENTIALS_TABLE)))
                rows = cur.fetchall()
        return [{"worker_id": str(row["worker_id"]), "username": self._decrypt_credential(str(row["username_ciphertext"])), "password_configured": True, "updated_by": str(row.get("updated_by") or ""), "updated_at": _iso(row.get("updated_at"))} for row in rows]

    def set_worker_credentials(self, *, worker_id: str, username: str, password: str, updated_by: str = "") -> dict[str, Any]:
        clean_worker_id = _required_text(worker_id, field_name="worker_id", max_length=160)
        clean_username = _required_text(username, field_name="username", max_length=300)
        clean_password = _required_text(password, field_name="password", max_length=500)
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(sql.SQL("""
                    INSERT INTO {schema}.{table} (worker_id, username_ciphertext, password_ciphertext, updated_by)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (worker_id) DO UPDATE SET username_ciphertext = EXCLUDED.username_ciphertext,
                        password_ciphertext = EXCLUDED.password_ciphertext, updated_by = EXCLUDED.updated_by, updated_at = NOW()
                    RETURNING worker_id, username_ciphertext, updated_by, updated_at
                """).format(schema=sql.Identifier(self.schema), table=sql.Identifier(WORKER_CREDENTIALS_TABLE)), (clean_worker_id, self._encrypt_credential(clean_username), self._encrypt_credential(clean_password), str(updated_by or "").strip()))
                row = cur.fetchone()
        assert row is not None
        return {"worker_id": str(row["worker_id"]), "username": self._decrypt_credential(str(row["username_ciphertext"])), "password_configured": True, "updated_by": str(row.get("updated_by") or ""), "updated_at": _iso(row.get("updated_at"))}

    def worker_credentials(self, worker_id: str) -> dict[str, str] | None:
        clean_worker_id = _required_text(worker_id, field_name="worker_id", max_length=160)
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(sql.SQL("SELECT username_ciphertext, password_ciphertext FROM {schema}.{table} WHERE worker_id = %s").format(schema=sql.Identifier(self.schema), table=sql.Identifier(WORKER_CREDENTIALS_TABLE)), (clean_worker_id,))
                row = cur.fetchone()
        if row is None:
            return None
        return {"username": self._decrypt_credential(str(row["username_ciphertext"])), "password": self._decrypt_credential(str(row["password_ciphertext"]))}

    def _credential_fernet(self) -> Any:
        if not self.credential_encryption_secret:
            raise RuntimeError("ADMIN_PANEL_SESSION_SECRET is required to store Promax credentials.")
        try:
            from cryptography.fernet import Fernet
            import base64
            import hashlib
        except ImportError as exc:
            raise RuntimeError("cryptography is required to store Promax credentials.") from exc
        key = base64.urlsafe_b64encode(hashlib.sha256(self.credential_encryption_secret.encode("utf-8")).digest())
        return Fernet(key)

    def _encrypt_credential(self, value: str) -> str:
        return self._credential_fernet().encrypt(value.encode("utf-8")).decode("ascii")

    def _decrypt_credential(self, value: str) -> str:
        try:
            return self._credential_fernet().decrypt(value.encode("ascii")).decode("utf-8")
        except Exception as exc:
            raise RuntimeError("Nao foi possivel descriptografar as credenciais Promax.") from exc

    def replace_worker_assignments(
        self,
        assignments: Sequence[Mapping[str, Any]],
        *,
        updated_by: str = "",
    ) -> list[dict[str, Any]]:
        if len(assignments) > 300:
            raise ValueError("assignments excede o limite.")
        prepared: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for assignment in assignments:
            if not isinstance(assignment, Mapping):
                raise ValueError("assignment deve ser um objeto.")
            scope_type = str(assignment.get("scope_type") or "category").strip().lower()
            if scope_type not in {"category", "routine"}:
                raise ValueError("scope_type deve ser category ou routine.")
            category = _required_text(assignment.get("category"), field_name="category", max_length=120)
            routine = str(assignment.get("routine") or "").strip() if scope_type == "routine" else ""
            if scope_type == "routine":
                routine = _required_text(routine, field_name="routine", max_length=120)
            target_worker_id = _required_text(
                assignment.get("target_worker_id"),
                field_name="target_worker_id",
                max_length=160,
            )
            key = (scope_type, category, routine)
            if key in seen:
                raise ValueError("assignments contem regra duplicada.")
            seen.add(key)
            prepared.append(
                {
                    "scope_type": scope_type,
                    "category": category,
                    "routine": routine,
                    "target_worker_id": target_worker_id,
                }
            )

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL("DELETE FROM {schema}.{worker_assignments}").format(
                        schema=sql.Identifier(self.schema),
                        worker_assignments=sql.Identifier(WORKER_ASSIGNMENTS_TABLE),
                    )
                )
                for item in prepared:
                    cur.execute(
                        sql.SQL(
                            """
                            INSERT INTO {schema}.{worker_assignments} (
                                scope_type, category, routine, target_worker_id, updated_by
                            )
                            VALUES (%s, %s, %s, %s, %s)
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            worker_assignments=sql.Identifier(WORKER_ASSIGNMENTS_TABLE),
                        ),
                        (
                            item["scope_type"],
                            item["category"],
                            item["routine"],
                            item["target_worker_id"],
                            str(updated_by or "").strip(),
                        ),
                    )
        return self.list_worker_assignments()

    def claim_next_job(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 120,
        concurrency_key: str = DEFAULT_CONCURRENCY_KEY,
    ) -> JobRecord | None:
        clean_worker_id = _required_text(worker_id, field_name="worker_id", max_length=160)
        clean_concurrency_key = _required_text(
            concurrency_key,
            field_name="concurrency_key",
            max_length=120,
        )
        normalized_lease_seconds = _lease_seconds(lease_seconds)
        lease_token = str(uuid4())

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        WITH candidate AS (
                            SELECT j.id
                            FROM {schema}.{queue_state} AS q
                            JOIN {schema}.{jobs} AS j
                              ON j.status = 'pending'
                             AND j.available_at <= NOW()
                             AND j.concurrency_key = %s
                             AND COALESCE(NULLIF(BTRIM(j.payload->>'target_worker_id'), ''), %s) = %s
                             WHERE q.singleton = TRUE
                              AND q.paused = FALSE
                              AND (
                                  SELECT COUNT(*)
                                  FROM {schema}.{jobs} AS active_job
                                  WHERE active_job.concurrency_key = j.concurrency_key
                                    AND (
                                        active_job.status IN ('running', 'cancel_requested')
                                        OR (active_job.status = 'cancelled' AND active_job.lease_expires_at > NOW())
                                    )
                              ) < %s
                              AND (
                                  j.job_type <> ALL(%s)
                                  OR NOT EXISTS (
                                      SELECT 1
                                      FROM {schema}.{jobs} AS fiscal_job
                                      WHERE fiscal_job.job_type = j.job_type
                                        AND fiscal_job.id <> j.id
                                        AND (
                                            fiscal_job.status IN ('running', 'cancel_requested')
                                            OR (fiscal_job.status = 'cancelled' AND fiscal_job.lease_expires_at > NOW())
                                        )
                                  )
                              )
                            ORDER BY j.priority DESC, j.available_at, j.created_at, j.id
                            FOR UPDATE OF q, j SKIP LOCKED
                            LIMIT 1
                        )
                        UPDATE {schema}.{jobs} AS j
                        SET
                            status = 'running',
                            lease_token = %s,
                            leased_by = %s,
                            lease_expires_at = NOW() + (%s * INTERVAL '1 second'),
                            heartbeat_at = NOW(),
                            started_at = COALESCE(j.started_at, NOW()),
                            attempt_count = j.attempt_count + 1,
                            updated_at = NOW()
                        FROM candidate
                        WHERE j.id = candidate.id
                        RETURNING j.*
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        queue_state=sql.Identifier(QUEUE_STATE_TABLE),
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    (
                        clean_concurrency_key,
                        clean_worker_id,
                        clean_worker_id,
                        self.max_concurrent_jobs,
                        list(EXCLUSIVE_FISCAL_JOB_TYPES),
                        lease_token,
                        clean_worker_id,
                        normalized_lease_seconds,
                    ),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                self._upsert_worker_cursor(
                    cur,
                    worker_id=clean_worker_id,
                    current_job_id=str(row["id"]),
                    lease_token=lease_token,
                    metadata={},
                )
                self._append_log_cursor(
                    cur,
                    job_id=str(row["id"]),
                    level="info",
                    message="Job reivindicado pelo worker.",
                    data={
                        "lease_seconds": normalized_lease_seconds,
                        "max_concurrent_jobs": self.max_concurrent_jobs,
                    },
                    worker_id=clean_worker_id,
                    lease_token=lease_token,
                )
        return _job_record(row)

    def heartbeat_job(
        self,
        *,
        job_id: str | UUID,
        lease_token: str | UUID,
        worker_id: str,
        lease_seconds: int = 120,
        worker_metadata: Mapping[str, Any] | None = None,
    ) -> HeartbeatResult:
        normalized_job_id = _uuid_text(job_id, field_name="job_id")
        normalized_lease_token = _uuid_text(lease_token, field_name="lease_token")
        clean_worker_id = _required_text(worker_id, field_name="worker_id", max_length=160)
        normalized_lease_seconds = _lease_seconds(lease_seconds)

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        UPDATE {schema}.{jobs}
                        SET
                            heartbeat_at = NOW(),
                            lease_expires_at = NOW() + (%s * INTERVAL '1 second'),
                            updated_at = NOW()
                        WHERE id = %s
                          AND lease_token = %s
                          AND leased_by = %s
                          AND status IN ('running', 'cancel_requested')
                          AND lease_expires_at > NOW()
                        RETURNING id, status, lease_expires_at, heartbeat_at
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    (
                        normalized_lease_seconds,
                        normalized_job_id,
                        normalized_lease_token,
                        clean_worker_id,
                    ),
                )
                row = cur.fetchone()
                if row is None:
                    raise LeaseLostError(f"Lease invalido ou expirado para o job {normalized_job_id}.")
                self._upsert_worker_cursor(
                    cur,
                    worker_id=clean_worker_id,
                    current_job_id=normalized_job_id,
                    lease_token=normalized_lease_token,
                    metadata=dict(worker_metadata or {}),
                )
        status = cast(JobStatus, str(row["status"]))
        return {
            "job_id": str(row["id"]),
            "status": status,
            "cancel_requested": status == "cancel_requested",
            "lease_expires_at": _iso_required(row["lease_expires_at"]),
            "heartbeat_at": _iso_required(row["heartbeat_at"]),
        }

    def finish_job(
        self,
        *,
        job_id: str | UUID,
        lease_token: str | UUID,
        worker_id: str,
        status: JobStatus,
        result: Mapping[str, Any] | None = None,
        error: str = "",
    ) -> JobRecord:
        normalized_job_id = _uuid_text(job_id, field_name="job_id")
        normalized_lease_token = _uuid_text(lease_token, field_name="lease_token")
        clean_worker_id = _required_text(worker_id, field_name="worker_id", max_length=160)
        normalized_status = _job_status(status)
        if normalized_status not in WORKER_TERMINAL_STATUSES:
            raise ValueError("status final deve ser success, partial_success, failed ou cancelled.")

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        UPDATE {schema}.{jobs}
                        SET
                            status = CASE WHEN status = 'cancelled' THEN 'cancelled' ELSE %s END,
                            result = %s,
                            error = %s,
                            needs_review = CASE
                                WHEN job_type = ANY(%s) AND %s <> 'success' THEN TRUE
                                ELSE needs_review
                            END,
                            finished_at = NOW(),
                            lease_token = NULL,
                            leased_by = NULL,
                            lease_expires_at = NULL,
                            heartbeat_at = NULL,
                            idempotency_key = CASE
                                WHEN job_type = 'fechamento_mapa' THEN NULL
                                ELSE idempotency_key
                            END,
                            updated_at = NOW()
                        WHERE id = %s
                          AND lease_token = %s
                          AND leased_by = %s
                          AND status IN ('running', 'cancel_requested', 'cancelled')
                          AND lease_expires_at > NOW()
                        RETURNING *
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    (
                        normalized_status,
                        Jsonb(dict(result)) if result is not None else None,
                        str(error or ""),
                        list(EXCLUSIVE_FISCAL_JOB_TYPES),
                        normalized_status,
                        normalized_job_id,
                        normalized_lease_token,
                        clean_worker_id,
                    ),
                )
                row = cur.fetchone()
                if row is None:
                    raise LeaseLostError(f"Lease invalido ou expirado para o job {normalized_job_id}.")
                cur.execute(
                    sql.SQL(
                        """
                        UPDATE {schema}.{worker_heartbeats}
                        SET current_job_id = NULL, lease_token = NULL, heartbeat_at = NOW()
                        WHERE worker_id = %s
                          AND current_job_id = %s
                          AND lease_token = %s
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        worker_heartbeats=sql.Identifier(WORKER_HEARTBEATS_TABLE),
                    ),
                    (clean_worker_id, normalized_job_id, normalized_lease_token),
                )
                self._append_log_cursor(
                    cur,
                    job_id=normalized_job_id,
                    level="error" if normalized_status == "failed" else "info",
                    message=f"Job finalizado como {normalized_status}.",
                    data={"error": str(error or "")} if error else {},
                    worker_id=clean_worker_id,
                    lease_token=normalized_lease_token,
                )
        return _job_record(row)

    def append_job_log(
        self,
        *,
        job_id: str | UUID,
        level: str,
        message: str,
        data: Mapping[str, Any] | None = None,
        worker_id: str | None = None,
        lease_token: str | UUID | None = None,
    ) -> JobLogRecord | None:
        normalized_job_id = _uuid_text(job_id, field_name="job_id")
        normalized_level = str(level or "").strip().lower()
        if normalized_level not in LOG_LEVELS:
            raise ValueError(f"level deve ser um de: {', '.join(LOG_LEVELS)}.")
        clean_message = _required_text(message, field_name="message", max_length=10_000)
        normalized_worker_id = _optional_text(worker_id, max_length=160)
        normalized_lease_token = _uuid_text(lease_token, field_name="lease_token", allow_none=True)
        if normalized_lease_token is not None and normalized_worker_id is None:
            raise ValueError("worker_id e obrigatorio quando lease_token for informado.")

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                if normalized_lease_token is None:
                    cur.execute(
                        sql.SQL(
                            """
                            INSERT INTO {schema}.{job_logs} (
                                job_id, level, message, data, worker_id, lease_token
                            )
                            SELECT id, %s, %s, %s, %s, NULL
                            FROM {schema}.{jobs}
                            WHERE id = %s
                            RETURNING *
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            job_logs=sql.Identifier(JOB_LOGS_TABLE),
                            jobs=sql.Identifier(JOBS_TABLE),
                        ),
                        (
                            normalized_level,
                            clean_message,
                            Jsonb(dict(data or {})),
                            normalized_worker_id,
                            normalized_job_id,
                        ),
                    )
                else:
                    cur.execute(
                        sql.SQL(
                            """
                            INSERT INTO {schema}.{job_logs} (
                                job_id, level, message, data, worker_id, lease_token
                            )
                            SELECT id, %s, %s, %s, %s, %s
                            FROM {schema}.{jobs}
                            WHERE id = %s
                              AND status IN ('running', 'cancel_requested')
                              AND leased_by = %s
                              AND lease_token = %s
                              AND lease_expires_at > NOW()
                            RETURNING *
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            job_logs=sql.Identifier(JOB_LOGS_TABLE),
                            jobs=sql.Identifier(JOBS_TABLE),
                        ),
                        (
                            normalized_level,
                            clean_message,
                            Jsonb(dict(data or {})),
                            normalized_worker_id,
                            normalized_lease_token,
                            normalized_job_id,
                            normalized_worker_id,
                            normalized_lease_token,
                        ),
                    )
                row = cur.fetchone()
                if row is None and normalized_lease_token is not None:
                    raise LeaseLostError(f"Lease invalido ou expirado para o job {normalized_job_id}.")
        return _job_log_record(row) if row else None

    def cancel_job(
        self,
        job_id: str | UUID,
        *,
        requested_by: str = "",
        reason: str = "",
    ) -> JobRecord | None:
        normalized_job_id = _uuid_text(job_id, field_name="job_id")
        clean_requested_by = str(requested_by or "").strip()
        clean_reason = str(reason or "").strip()

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        "SELECT * FROM {schema}.{jobs} WHERE id = %s FOR UPDATE"
                    ).format(
                        schema=sql.Identifier(self.schema),
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    (normalized_job_id,),
                )
                current = cur.fetchone()
                if current is None:
                    return None
                current_status = str(current["status"])
                if current_status == "pending":
                    cur.execute(
                        sql.SQL(
                            """
                            UPDATE {schema}.{jobs}
                            SET
                                status = 'cancelled',
                                cancel_requested_at = NOW(),
                                cancel_requested_by = %s,
                                cancel_reason = %s,
                                finished_at = NOW(),
                                idempotency_key = CASE
                                    WHEN job_type = 'fechamento_mapa' THEN NULL
                                    ELSE idempotency_key
                                END,
                                updated_at = NOW()
                            WHERE id = %s
                            RETURNING *
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            jobs=sql.Identifier(JOBS_TABLE),
                        ),
                        (clean_requested_by, clean_reason, normalized_job_id),
                    )
                    row = cur.fetchone()
                    log_message = "Job pendente cancelado."
                elif current_status == "running":
                    cur.execute(
                        sql.SQL(
                            """
                            UPDATE {schema}.{jobs}
                            SET
                                status = 'cancelled',
                                cancel_requested_at = NOW(),
                                cancel_requested_by = %s,
                                cancel_reason = %s,
                                finished_at = NOW(),
                                updated_at = NOW()
                            WHERE id = %s
                            RETURNING *
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            jobs=sql.Identifier(JOBS_TABLE),
                        ),
                        (clean_requested_by, clean_reason, normalized_job_id),
                    )
                    row = cur.fetchone()
                    log_message = "Job em execucao cancelado pelo painel; o worker recebera o sinal de parada se ainda estiver ativo."
                else:
                    return _job_record(current)
                self._append_log_cursor(
                    cur,
                    job_id=normalized_job_id,
                    level="warning",
                    message=log_message,
                    data={"requested_by": clean_requested_by, "reason": clean_reason},
                )
                self._skip_cancelled_schedule_occurrence_cursor(cur, job=current)
                self._cancel_dependent_jobs_cursor(
                    cur,
                    root_job_id=normalized_job_id,
                    requested_by=clean_requested_by,
                    reason=clean_reason or "Cadeia cancelada pelo cancelamento do job pai.",
                )
        return _job_record(row)

    def _skip_cancelled_schedule_occurrence_cursor(self, cur: Any, *, job: Mapping[str, Any]) -> None:
        schedule_id = job.get("source_schedule_id")
        if schedule_id is None or job.get("triggered_by_job_id") is not None:
            return
        scheduled_for = job.get("scheduled_for")
        if scheduled_for is None:
            return

        normalized_scheduled_for = _aware_utc(scheduled_for, field_name="scheduled_for")
        now = datetime.now(UTC)
        cur.execute(
            sql.SQL(
                """
                SELECT *
                FROM {schema}.{schedules}
                WHERE id = %s
                  AND enabled = TRUE
                  AND trigger_after_schedule_id IS NULL
                FOR UPDATE
                """
            ).format(
                schema=sql.Identifier(self.schema),
                schedules=sql.Identifier(SCHEDULES_TABLE),
            ),
            (str(schedule_id),),
        )
        schedule = cur.fetchone()
        if schedule is None:
            return

        current_next_run_at = _aware_utc(schedule["next_run_at"], field_name="next_run_at")
        if current_next_run_at > now and current_next_run_at > normalized_scheduled_for:
            return

        definition = _schedule_definition_from_row(schedule)
        next_run_at = calculate_next_run(
            definition,
            after=max(now, normalized_scheduled_for),
        )
        cur.execute(
            sql.SQL(
                """
                UPDATE {schema}.{schedules}
                SET
                    last_enqueued_for = %s,
                    next_run_at = %s,
                    updated_at = NOW()
                WHERE id = %s
                """
            ).format(
                schema=sql.Identifier(self.schema),
                schedules=sql.Identifier(SCHEDULES_TABLE),
            ),
            (normalized_scheduled_for, next_run_at, str(schedule_id)),
        )

    def _cancel_dependent_jobs_cursor(
        self,
        cur: Any,
        *,
        root_job_id: str,
        requested_by: str,
        reason: str,
    ) -> None:
        cur.execute(
            sql.SQL(
                """
                WITH RECURSIVE dependent_jobs AS (
                    SELECT child.id
                    FROM {schema}.{jobs} AS child
                    WHERE child.triggered_by_job_id = %s
                      AND child.status IN ('pending', 'running', 'cancel_requested')

                    UNION ALL

                    SELECT grandchild.id
                    FROM {schema}.{jobs} AS grandchild
                    JOIN dependent_jobs AS parent ON parent.id = grandchild.triggered_by_job_id
                    WHERE grandchild.status IN ('pending', 'running', 'cancel_requested')
                )
                UPDATE {schema}.{jobs} AS job
                SET
                    status = CASE
                        WHEN job.status = 'pending' THEN 'cancelled'
                        ELSE 'cancel_requested'
                    END,
                    cancel_requested_at = NOW(),
                    cancel_requested_by = %s,
                    cancel_reason = %s,
                    finished_at = CASE
                        WHEN job.status = 'pending' THEN NOW()
                        ELSE job.finished_at
                    END,
                    idempotency_key = CASE
                        WHEN job.status = 'pending' AND job.job_type = 'fechamento_mapa' THEN NULL
                        ELSE job.idempotency_key
                    END,
                    updated_at = NOW()
                FROM dependent_jobs
                WHERE job.id = dependent_jobs.id
                  AND job.status IN ('pending', 'running', 'cancel_requested')
                RETURNING job.id, job.status
                """
            ).format(
                schema=sql.Identifier(self.schema),
                jobs=sql.Identifier(JOBS_TABLE),
            ),
            (root_job_id, requested_by, reason),
        )
        for dependent in cur.fetchall():
            status = str(dependent.get("status") or "")
            self._append_log_cursor(
                cur,
                job_id=str(dependent["id"]),
                level="warning",
                message=(
                    "Job dependente cancelado pelo cancelamento do job pai."
                    if status == "cancelled"
                    else "Cancelamento solicitado por cancelamento do job pai."
                ),
                data={
                    "root_job_id": root_job_id,
                    "requested_by": requested_by,
                    "reason": reason,
                },
            )

    def clear_pending_jobs(
        self,
        *,
        requested_by: str = "",
        reason: str = "Fila pendente limpa.",
        concurrency_key: str | None = None,
    ) -> int:
        clean_key = _optional_text(concurrency_key, max_length=120)
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                query = sql.SQL(
                    """
                    UPDATE {schema}.{jobs}
                    SET
                        status = 'cancelled',
                        cancel_requested_at = NOW(),
                        cancel_requested_by = %s,
                        cancel_reason = %s,
                        finished_at = NOW(),
                        idempotency_key = CASE
                            WHEN job_type = 'fechamento_mapa' THEN NULL
                            ELSE idempotency_key
                        END,
                        updated_at = NOW()
                    WHERE status = 'pending'
                    """
                ).format(
                    schema=sql.Identifier(self.schema),
                    jobs=sql.Identifier(JOBS_TABLE),
                )
                params: list[Any] = [str(requested_by or "").strip(), str(reason or "").strip()]
                if clean_key is not None:
                    query += sql.SQL(" AND concurrency_key = %s")
                    params.append(clean_key)
                query += sql.SQL(" RETURNING *")
                cur.execute(query, params)
                rows = cur.fetchall()
                for row in rows:
                    self._append_log_cursor(
                        cur,
                        job_id=str(row["id"]),
                        level="warning",
                        message="Job pendente cancelado durante limpeza da fila.",
                        data={
                            "requested_by": str(requested_by or "").strip(),
                            "reason": str(reason or "").strip(),
                        },
                    )
                    self._skip_cancelled_schedule_occurrence_cursor(cur, job=row)
        return len(rows)

    def pause_queue(self, *, reason: str = "", paused_by: str = "") -> QueueStateRecord:
        return self._set_queue_paused(paused=True, reason=reason, actor=paused_by)

    def resume_queue(self, *, resumed_by: str = "") -> QueueStateRecord:
        return self._set_queue_paused(paused=False, reason="", actor=resumed_by)

    def get_queue_state(self) -> QueueStateRecord:
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        "SELECT * FROM {schema}.{queue_state} WHERE singleton = TRUE"
                    ).format(
                        schema=sql.Identifier(self.schema),
                        queue_state=sql.Identifier(QUEUE_STATE_TABLE),
                    )
                )
                row = cur.fetchone()
        if row is None:
            raise RuntimeError("Estado da fila Promax nao encontrado.")
        return _queue_state_record(row)

    def list_jobs(
        self,
        *,
        statuses: Sequence[JobStatus] | None = None,
        job_types: Sequence[str] | None = None,
        created_from: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
        omit_result_catalog: bool = False,
    ) -> list[JobRecord]:
        normalized_statuses = [_job_status(status) for status in statuses] if statuses else []
        normalized_job_types = [
            _required_text(job_type, field_name="job_type", max_length=120) for job_type in job_types or ()
        ]
        normalized_created_from = (
            _aware_utc(created_from, field_name="created_from")
            if created_from is not None
            else None
        )
        normalized_created_before = (
            _aware_utc(created_before, field_name="created_before")
            if created_before is not None
            else None
        )
        if (
            normalized_created_from is not None
            and normalized_created_before is not None
            and normalized_created_before <= normalized_created_from
        ):
            raise ValueError("created_before must be after created_from")
        safe_limit = _bounded_limit(limit, maximum=500)
        safe_offset = max(int(offset), 0)
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                # Cada digitação repete a lista de condições da unidade (~10 KB). Quem
                # lê muitos jobs dispensa; a segunda coluna "result" prevalece no dict.
                columns = sql.SQL("*, result #- '{metadata,catalogo}' AS result" if omit_result_catalog else "*")
                query = sql.SQL("SELECT {columns} FROM {schema}.{jobs}").format(
                    columns=columns,
                    schema=sql.Identifier(self.schema),
                    jobs=sql.Identifier(JOBS_TABLE),
                )
                conditions: list[sql.Composed] = []
                params: list[Any] = []
                if normalized_statuses:
                    conditions.append(sql.SQL("status = ANY(%s)"))
                    params.append(normalized_statuses)
                if normalized_job_types:
                    conditions.append(sql.SQL("job_type = ANY(%s)"))
                    params.append(normalized_job_types)
                if normalized_created_from is not None:
                    conditions.append(sql.SQL("created_at >= %s"))
                    params.append(normalized_created_from)
                if normalized_created_before is not None:
                    conditions.append(sql.SQL("created_at < %s"))
                    params.append(normalized_created_before)
                if conditions:
                    query += sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions)
                query += sql.SQL(" ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s")
                params.extend((safe_limit, safe_offset))
                cur.execute(query, params)
                rows = cur.fetchall()
        return [_job_record(row) for row in rows]

    def get_pedido_digitacao_config(self) -> dict[str, Any]:
        """Configuration shared by the order-entry panel and its audit view."""
        with self._connect() as conn:
            self._ensure_schema(conn)
            self._ensure_pedido_digitacao_config(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL("SELECT motivos, motivos_bonificacao, max_caixas_por_produto, limites_por_produto, horario_abertura, horario_bloqueio, liberar_todos_inadimplentes, updated_by, updated_at FROM {schema}.{table} WHERE id = TRUE").format(
                        schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE)
                    )
                )
                row = cur.fetchone()
        motivos = row.get("motivos") if row else []
        motivos_bonificacao = row.get("motivos_bonificacao") if row else []
        limites = row.get("limites_por_produto") if row and isinstance(row.get("limites_por_produto"), Mapping) else {}
        return {
            "motivos": [str(item).strip() for item in motivos if str(item).strip()],
            "motivos_bonificacao": [str(item).strip() for item in motivos_bonificacao if str(item).strip()] or ["Bonificação comercial"],
            "max_caixas_por_produto": int(row.get("max_caixas_por_produto") or 99_999) if row else 99_999,
            "limites_por_produto": _pedido_product_limits(limites),
            "horario_bloqueio": str(row.get("horario_bloqueio") or "") if row else "",
            "horario_abertura": str(row.get("horario_abertura") or "") if row else "",
            "liberar_todos_inadimplentes": bool(row.get("liberar_todos_inadimplentes")) if row else False,
            "updated_by": str(row.get("updated_by") or "") if row else "",
            "updated_at": _iso(row.get("updated_at")) if row else None,
        }

    def update_pedido_digitacao_config(
        self,
        *,
        motivos: Sequence[str],
        motivos_bonificacao: Sequence[str] = ("Bonificação comercial",),
        max_caixas_por_produto: int,
        limites_por_produto: Sequence[Mapping[str, Any]] = (),
        horario_bloqueio: str = "",
        horario_abertura: str = "",
        liberar_todos_inadimplentes: bool | None = None,
        updated_by: str,
    ) -> dict[str, Any]:
        cleaned_motivos = list(dict.fromkeys(str(item).strip() for item in motivos if str(item).strip()))
        if not cleaned_motivos:
            raise ValueError("Informe ao menos um motivo de digitação.")
        if len(cleaned_motivos) > 20 or any(len(item) > 80 for item in cleaned_motivos):
            raise ValueError("Motivos inválidos.")
        cleaned_motivos_bonificacao = list(dict.fromkeys(str(item).strip() for item in motivos_bonificacao if str(item).strip()))
        if not cleaned_motivos_bonificacao:
            raise ValueError("Informe ao menos um motivo de bonificação.")
        if len(cleaned_motivos_bonificacao) > 20 or any(len(item) > 80 for item in cleaned_motivos_bonificacao):
            raise ValueError("Motivos de bonificação inválidos.")
        limit = int(max_caixas_por_produto)
        if limit < 1 or limit > 99_999:
            raise ValueError("O limite por produto deve estar entre 1 e 99.999 caixas.")
        cleaned_limits = _pedido_product_limits_to_mapping(limites_por_produto)
        cleaned_abertura, cleaned_horario = validar_janela(horario_abertura, horario_bloqueio)
        with self._connect() as conn:
            self._ensure_schema(conn)
            self._ensure_pedido_digitacao_config(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        INSERT INTO {schema}.{table} (id, motivos, motivos_bonificacao, max_caixas_por_produto, limites_por_produto, horario_abertura, horario_bloqueio, updated_by, liberar_todos_inadimplentes, updated_at)
                        VALUES (TRUE, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, FALSE), NOW())
                        ON CONFLICT (id) DO UPDATE SET
                            motivos = EXCLUDED.motivos,
                            motivos_bonificacao = EXCLUDED.motivos_bonificacao,
                            max_caixas_por_produto = EXCLUDED.max_caixas_por_produto,
                            limites_por_produto = EXCLUDED.limites_por_produto,
                            horario_abertura = EXCLUDED.horario_abertura,
                            horario_bloqueio = EXCLUDED.horario_bloqueio,
                            liberar_todos_inadimplentes = COALESCE(%s, {table}.liberar_todos_inadimplentes),
                            updated_by = EXCLUDED.updated_by,
                            updated_at = NOW()
                        RETURNING motivos, motivos_bonificacao, max_caixas_por_produto, limites_por_produto, horario_abertura, horario_bloqueio, liberar_todos_inadimplentes, updated_by, updated_at
                        """
                    ).format(schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE)),
                    (Jsonb(cleaned_motivos), Jsonb(cleaned_motivos_bonificacao), limit, Jsonb(cleaned_limits), cleaned_abertura, cleaned_horario, str(updated_by or "").strip(), liberar_todos_inadimplentes, liberar_todos_inadimplentes),
                )
                row = cur.fetchone()
            conn.commit()
        return {
            "motivos": [str(item).strip() for item in (row.get("motivos") or []) if str(item).strip()],
            "motivos_bonificacao": [str(item).strip() for item in (row.get("motivos_bonificacao") or []) if str(item).strip()],
            "max_caixas_por_produto": int(row["max_caixas_por_produto"]),
            "limites_por_produto": _pedido_product_limits(row.get("limites_por_produto") if isinstance(row.get("limites_por_produto"), Mapping) else {}),
            "horario_bloqueio": str(row.get("horario_bloqueio") or ""),
            "horario_abertura": str(row.get("horario_abertura") or ""),
            "liberar_todos_inadimplentes": bool(row.get("liberar_todos_inadimplentes")),
            "updated_by": str(row.get("updated_by") or ""),
            "updated_at": _iso(row.get("updated_at")),
        }

    def _ensure_pedido_digitacao_config(self, conn: Any) -> None:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {schema}.{table} (
                        id BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),
                        motivos JSONB NOT NULL DEFAULT '["Fora de rota", "Sem data liberada"]'::jsonb,
                        motivos_bonificacao JSONB NOT NULL DEFAULT '["Bonificação comercial"]'::jsonb,
                        max_caixas_por_produto INTEGER NOT NULL DEFAULT 99999 CHECK (max_caixas_por_produto BETWEEN 1 AND 99999),
                        limites_por_produto JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                        updated_by TEXT NOT NULL DEFAULT '',
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                ).format(schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE))
            )
            cur.execute(
                sql.SQL("ALTER TABLE {schema}.{table} ADD COLUMN IF NOT EXISTS limites_por_produto JSONB NOT NULL DEFAULT '{{}}'::jsonb").format(
                    schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE)
                )
            )
            cur.execute(sql.SQL("ALTER TABLE {schema}.{table} ADD COLUMN IF NOT EXISTS motivos_bonificacao JSONB NOT NULL DEFAULT '[\"Bonificação comercial\"]'::jsonb").format(schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE)))
            # Vazio = sem bloqueio; senão "HH:MM" no fuso de Patos.
            cur.execute(
                sql.SQL("ALTER TABLE {schema}.{table} ADD COLUMN IF NOT EXISTS horario_bloqueio TEXT NOT NULL DEFAULT ''").format(
                    schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE)
                )
            )
            cur.execute(sql.SQL("ALTER TABLE {schema}.{table} ADD COLUMN IF NOT EXISTS horario_abertura TEXT NOT NULL DEFAULT ''").format(schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE)))
            cur.execute(sql.SQL("ALTER TABLE {schema}.{table} ADD COLUMN IF NOT EXISTS liberar_todos_inadimplentes BOOLEAN NOT NULL DEFAULT FALSE").format(schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE)))
            cur.execute(
                sql.SQL(
                    "INSERT INTO {schema}.{table} (id) VALUES (TRUE) ON CONFLICT (id) DO NOTHING"
                ).format(schema=sql.Identifier(self.schema), table=sql.Identifier(PEDIDO_DIGITACAO_CONFIG_TABLE))
            )

    def get_job(self, job_id: str | UUID) -> JobRecord | None:
        normalized_job_id = _uuid_text(job_id, field_name="job_id")
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL("SELECT * FROM {schema}.{jobs} WHERE id = %s").format(
                        schema=sql.Identifier(self.schema),
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    (normalized_job_id,),
                )
                row = cur.fetchone()
        return _job_record(row) if row else None

    def get_job_details(
        self,
        job_id: str | UUID,
        *,
        log_limit: int = 500,
    ) -> JobDetails | None:
        normalized_job_id = _uuid_text(job_id, field_name="job_id")
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL("SELECT * FROM {schema}.{jobs} WHERE id = %s").format(
                        schema=sql.Identifier(self.schema),
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    (normalized_job_id,),
                )
                job = cur.fetchone()
                if job is None:
                    return None
                cur.execute(
                    sql.SQL(
                        """
                        SELECT *
                        FROM {schema}.{job_logs}
                        WHERE job_id = %s
                        ORDER BY id
                        LIMIT %s
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        job_logs=sql.Identifier(JOB_LOGS_TABLE),
                    ),
                    (normalized_job_id, _bounded_limit(log_limit, maximum=5_000)),
                )
                logs = cur.fetchall()
        return {
            "job": _job_record(job),
            "logs": [_job_log_record(row) for row in logs],
        }

    def list_job_logs(
        self,
        job_id: str | UUID,
        *,
        limit: int = 500,
        after_id: int = 0,
    ) -> list[JobLogRecord]:
        normalized_job_id = _uuid_text(job_id, field_name="job_id")
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        SELECT *
                        FROM {schema}.{job_logs}
                        WHERE job_id = %s
                          AND id > %s
                        ORDER BY id
                        LIMIT %s
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        job_logs=sql.Identifier(JOB_LOGS_TABLE),
                    ),
                    (normalized_job_id, max(int(after_id), 0), _bounded_limit(limit, maximum=5_000)),
                )
                rows = cur.fetchall()
        return [_job_log_record(row) for row in rows]

    def create_schedule(
        self,
        *,
        name: str,
        job_type: str,
        payload: Mapping[str, Any] | None = None,
        schedule_type: str,
        time_of_day: str | time,
        timezone_name: str = DEFAULT_TIMEZONE,
        weekday: int | None = None,
        day_of_month: int | None = None,
        trigger_after_schedule_id: str | UUID | None = None,
        enabled: bool = True,
        created_by: str = "",
        now: datetime | None = None,
    ) -> ScheduleRecord:
        schedules = self.create_schedule_chain(
            items=(
                {
                    "name": name,
                    "job_type": job_type,
                    "payload": dict(payload or {}),
                },
            ),
            schedule_type=schedule_type,
            time_of_day=time_of_day,
            timezone_name=timezone_name,
            weekday=weekday,
            day_of_month=day_of_month,
            trigger_after_schedule_id=trigger_after_schedule_id,
            enabled=enabled,
            created_by=created_by,
            now=now,
        )
        return schedules[0]

    def create_schedule_chain(
        self,
        *,
        items: Sequence[Mapping[str, Any]],
        schedule_type: str,
        time_of_day: str | time,
        timezone_name: str = DEFAULT_TIMEZONE,
        weekday: int | None = None,
        day_of_month: int | None = None,
        trigger_after_schedule_id: str | UUID | None = None,
        enabled: bool = True,
        created_by: str = "",
        now: datetime | None = None,
    ) -> list[ScheduleRecord]:
        if not items:
            raise ValueError("A cadeia de agendas exige pelo menos um grupo.")
        if len(items) > 50:
            raise ValueError("A cadeia de agendas aceita no maximo 50 grupos.")

        prepared_items: list[tuple[str, str, dict[str, Any]]] = []
        for index, item in enumerate(items, start=1):
            prepared_items.append(
                (
                    _required_text(item.get("name"), field_name=f"items[{index}].name", max_length=160),
                    _required_text(
                        item.get("job_type"),
                        field_name=f"items[{index}].job_type",
                        max_length=120,
                    ),
                    dict(item.get("payload") or {}),
                )
            )

        definition = validate_schedule_definition(
            schedule_type=schedule_type,
            time_of_day=time_of_day,
            timezone_name=timezone_name,
            weekday=weekday,
            day_of_month=day_of_month,
        )
        normalized_trigger_id = _uuid_text(
            trigger_after_schedule_id,
            field_name="trigger_after_schedule_id",
            allow_none=True,
        )
        normalized_now = _aware_utc(now or datetime.now(UTC), field_name="now")
        next_run_at = calculate_next_run(definition, after=normalized_now)
        actor = str(created_by or "").strip()
        rows: list[Mapping[str, Any]] = []

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                if normalized_trigger_id is not None:
                    self._validate_schedule_trigger_cursor(
                        cur,
                        schedule_id=None,
                        trigger_after_schedule_id=normalized_trigger_id,
                    )

                previous_schedule_id = normalized_trigger_id
                for clean_name, clean_job_type, clean_payload in prepared_items:
                    schedule_id = str(uuid4())
                    cur.execute(
                        sql.SQL(
                            """
                            INSERT INTO {schema}.{schedules} (
                                id, name, job_type, payload, schedule_type, timezone,
                                time_of_day, weekday, day_of_month, trigger_after_schedule_id,
                                enabled, next_run_at, created_by
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s,
                                %s, %s, %s
                            )
                            RETURNING *
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            schedules=sql.Identifier(SCHEDULES_TABLE),
                        ),
                        (
                            schedule_id,
                            clean_name,
                            clean_job_type,
                            Jsonb(clean_payload),
                            definition.schedule_type,
                            definition.timezone,
                            definition.time_of_day,
                            definition.weekday,
                            definition.day_of_month,
                            previous_schedule_id,
                            bool(enabled),
                            next_run_at,
                            actor,
                        ),
                    )
                    row = cur.fetchone()
                    if row is None:
                        raise RuntimeError("Nao foi possivel criar a cadeia de agendas Promax.")
                    rows.append(row)
                    previous_schedule_id = schedule_id
        return [_schedule_record(row) for row in rows]

    def update_schedule(
        self,
        schedule_id: str | UUID,
        *,
        name: str | None = None,
        job_type: str | None = None,
        payload: Mapping[str, Any] | None = None,
        schedule_type: str | None = None,
        time_of_day: str | time | None = None,
        timezone_name: str | None = None,
        weekday: int | None | object = _UNSET,
        day_of_month: int | None | object = _UNSET,
        trigger_after_schedule_id: str | UUID | None | object = _UNSET,
        enabled: bool | None = None,
        now: datetime | None = None,
    ) -> ScheduleRecord | None:
        normalized_schedule_id = _uuid_text(schedule_id, field_name="schedule_id")
        normalized_now = _aware_utc(now or datetime.now(UTC), field_name="now")

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        "SELECT * FROM {schema}.{schedules} WHERE id = %s FOR UPDATE"
                    ).format(
                        schema=sql.Identifier(self.schema),
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    ),
                    (normalized_schedule_id,),
                )
                current = cur.fetchone()
                if current is None:
                    return None

                merged_weekday = current["weekday"] if weekday is _UNSET else weekday
                merged_day_of_month = current["day_of_month"] if day_of_month is _UNSET else day_of_month
                definition = validate_schedule_definition(
                    schedule_type=schedule_type if schedule_type is not None else str(current["schedule_type"]),
                    time_of_day=time_of_day if time_of_day is not None else current["time_of_day"],
                    timezone_name=timezone_name if timezone_name is not None else str(current["timezone"]),
                    weekday=cast(int | None, merged_weekday),
                    day_of_month=cast(int | None, merged_day_of_month),
                )
                clean_name = (
                    _required_text(name, field_name="name", max_length=160)
                    if name is not None
                    else str(current["name"])
                )
                clean_job_type = (
                    _required_text(job_type, field_name="job_type", max_length=120)
                    if job_type is not None
                    else str(current["job_type"])
                )
                merged_enabled = bool(current["enabled"]) if enabled is None else bool(enabled)
                merged_trigger_id = (
                    current.get("trigger_after_schedule_id")
                    if trigger_after_schedule_id is _UNSET
                    else _uuid_text(
                        trigger_after_schedule_id,
                        field_name="trigger_after_schedule_id",
                        allow_none=True,
                    )
                )
                normalized_trigger_id = (
                    str(merged_trigger_id) if merged_trigger_id is not None else None
                )
                self._validate_schedule_trigger_cursor(
                    cur,
                    schedule_id=normalized_schedule_id,
                    trigger_after_schedule_id=normalized_trigger_id,
                )
                recurrence_changed = any(
                    (
                        definition.schedule_type != str(current["schedule_type"]),
                        definition.time_of_day != current["time_of_day"],
                        definition.timezone != str(current["timezone"]),
                        definition.weekday != current["weekday"],
                        definition.day_of_month != current["day_of_month"],
                    )
                )
                trigger_changed = normalized_trigger_id != (
                    str(current["trigger_after_schedule_id"])
                    if current.get("trigger_after_schedule_id") is not None
                    else None
                )
                reenabled = merged_enabled and not bool(current["enabled"])
                next_run_at = (
                    calculate_next_run(definition, after=normalized_now)
                    if recurrence_changed or reenabled or trigger_changed
                    else current["next_run_at"]
                )

                cur.execute(
                    sql.SQL(
                        """
                        UPDATE {schema}.{schedules}
                        SET
                            name = %s,
                            job_type = %s,
                            payload = %s,
                            schedule_type = %s,
                            timezone = %s,
                            time_of_day = %s,
                            weekday = %s,
                            day_of_month = %s,
                            trigger_after_schedule_id = %s,
                            enabled = %s,
                            next_run_at = %s,
                            updated_at = NOW()
                        WHERE id = %s
                        RETURNING *
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    ),
                    (
                        clean_name,
                        clean_job_type,
                        Jsonb(dict(payload)) if payload is not None else Jsonb(dict(current["payload"] or {})),
                        definition.schedule_type,
                        definition.timezone,
                        definition.time_of_day,
                        definition.weekday,
                        definition.day_of_month,
                        normalized_trigger_id,
                        merged_enabled,
                        next_run_at,
                        normalized_schedule_id,
                    ),
                )
                row = cur.fetchone()
        return _schedule_record(row) if row else None

    def _validate_schedule_trigger_cursor(
        self,
        cur: Any,
        *,
        schedule_id: str | None,
        trigger_after_schedule_id: str | None,
    ) -> None:
        if trigger_after_schedule_id is None:
            return
        if schedule_id is not None and trigger_after_schedule_id == schedule_id:
            raise ValueError("Uma agenda nao pode depender dela mesma.")

        cur.execute(
            sql.SQL(
                "SELECT id FROM {schema}.{schedules} WHERE id = %s"
            ).format(
                schema=sql.Identifier(self.schema),
                schedules=sql.Identifier(SCHEDULES_TABLE),
            ),
            (trigger_after_schedule_id,),
        )
        if cur.fetchone() is None:
            raise ValueError("Agenda usada como gatilho nao foi encontrada.")
        if schedule_id is None:
            return

        cur.execute(
            sql.SQL(
                """
                WITH RECURSIVE dependency_chain AS (
                    SELECT id, trigger_after_schedule_id
                    FROM {schema}.{schedules}
                    WHERE id = %s
                    UNION ALL
                    SELECT parent.id, parent.trigger_after_schedule_id
                    FROM {schema}.{schedules} AS parent
                    JOIN dependency_chain AS child
                      ON parent.id = child.trigger_after_schedule_id
                )
                SELECT id
                FROM dependency_chain
                WHERE id = %s
                LIMIT 1
                """
            ).format(
                schema=sql.Identifier(self.schema),
                schedules=sql.Identifier(SCHEDULES_TABLE),
            ),
            (trigger_after_schedule_id, schedule_id),
        )
        if cur.fetchone() is not None:
            raise ValueError("O gatilho criaria um ciclo entre as agendas.")

    def delete_schedule(self, schedule_id: str | UUID) -> bool:
        normalized_schedule_id = _uuid_text(schedule_id, field_name="schedule_id")
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        SELECT id, name
                        FROM {schema}.{schedules}
                        WHERE trigger_after_schedule_id = %s
                        ORDER BY name
                        LIMIT 1
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    ),
                    (normalized_schedule_id,),
                )
                dependent = cur.fetchone()
                if dependent is not None:
                    raise ValueError(
                        "Exclua primeiro a agenda dependente "
                        f"{str(dependent.get('name') or '').strip() or dependent.get('id')}."
                    )
                cur.execute(
                    sql.SQL(
                        "DELETE FROM {schema}.{schedules} WHERE id = %s RETURNING id"
                    ).format(
                        schema=sql.Identifier(self.schema),
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    ),
                    (normalized_schedule_id,),
                )
                row = cur.fetchone()
        return row is not None

    def get_schedule(self, schedule_id: str | UUID) -> ScheduleRecord | None:
        normalized_schedule_id = _uuid_text(schedule_id, field_name="schedule_id")
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL("SELECT * FROM {schema}.{schedules} WHERE id = %s").format(
                        schema=sql.Identifier(self.schema),
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    ),
                    (normalized_schedule_id,),
                )
                row = cur.fetchone()
        return _schedule_record(row) if row else None

    def enqueue_schedule_now(
        self,
        schedule_id: str | UUID,
        *,
        requested_by: str = "",
        now: datetime | None = None,
    ) -> JobRecord | None:
        normalized_schedule_id = _uuid_text(schedule_id, field_name="schedule_id")
        normalized_now = _aware_utc(now or datetime.now(UTC), field_name="now")
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL("SELECT * FROM {schema}.{schedules} WHERE id = %s").format(
                        schema=sql.Identifier(self.schema),
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    ),
                    (normalized_schedule_id,),
                )
                schedule = cur.fetchone()
        if schedule is None:
            return None

        return self.enqueue_job(
            job_type=str(schedule["job_type"]),
            payload=dict(schedule["payload"] or {}),
            priority=20,
            idempotency_key=(
                "manual-schedule:"
                f"{normalized_schedule_id}:"
                f"{normalized_now.isoformat(timespec='seconds')}"
            ),
            source_schedule_id=normalized_schedule_id,
            scheduled_for=normalized_now,
            created_by=str(requested_by or "").strip(),
        )

    def list_schedules(self, *, include_disabled: bool = True) -> list[ScheduleRecord]:
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                query = sql.SQL("SELECT * FROM {schema}.{schedules}").format(
                    schema=sql.Identifier(self.schema),
                    schedules=sql.Identifier(SCHEDULES_TABLE),
                )
                if not include_disabled:
                    query += sql.SQL(" WHERE enabled = TRUE")
                query += sql.SQL(" ORDER BY name, id")
                cur.execute(query)
                rows = cur.fetchall()
        return [_schedule_record(row) for row in rows]

    def enqueue_due_schedules(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
    ) -> list[JobRecord]:
        normalized_now = _aware_utc(now or datetime.now(UTC), field_name="now")
        safe_limit = _bounded_limit(limit, maximum=500)
        enqueued: list[JobRecord] = []

        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                timed_due_query = sql.SQL(
                    """
                    SELECT *
                    FROM {schema}.{schedules} AS due
                    WHERE due.enabled = TRUE
                      AND due.trigger_after_schedule_id IS NULL
                      AND due.next_run_at <= %s
                      AND NOT EXISTS (
                          SELECT 1
                          FROM {schema}.{jobs} AS open_job
                          WHERE open_job.source_schedule_id = due.id
                            AND open_job.status IN ('pending', 'running', 'cancel_requested')
                      )
                    ORDER BY due.next_run_at, due.id
                    FOR UPDATE OF due SKIP LOCKED
                    LIMIT %s
                    """
                ).format(
                    schema=sql.Identifier(self.schema),
                    schedules=sql.Identifier(SCHEDULES_TABLE),
                    jobs=sql.Identifier(JOBS_TABLE),
                )
                cur.execute(timed_due_query, (normalized_now, safe_limit))
                due_schedules = cur.fetchall()
                for schedule in due_schedules:
                    scheduled_for = _aware_utc(schedule["next_run_at"], field_name="next_run_at")
                    enqueued.append(
                        self._enqueue_schedule_job_cursor(
                            cur,
                            schedule=schedule,
                            scheduled_for=scheduled_for,
                            available_at=normalized_now,
                            triggered_by_job_id=None,
                        )
                    )

                remaining = safe_limit - len(enqueued)
                if remaining > 0:
                    cur.execute(
                        sql.SQL(
                            """
                            SELECT
                                child.*,
                                parent_job.id AS trigger_job_id,
                                parent_job.finished_at AS trigger_finished_at
                            FROM {schema}.{schedules} AS child
                            JOIN LATERAL (
                                SELECT parent.id, parent.finished_at
                                FROM {schema}.{jobs} AS parent
                                WHERE parent.source_schedule_id = child.trigger_after_schedule_id
                                  AND parent.status IN ('success', 'partial_success', 'failed')
                                  AND parent.finished_at IS NOT NULL
                                  AND NOT EXISTS (
                                      SELECT 1
                                      FROM {schema}.{jobs} AS triggered
                                      WHERE triggered.source_schedule_id = child.id
                                        AND triggered.triggered_by_job_id = parent.id
                                  )
                                ORDER BY parent.finished_at, parent.id
                                LIMIT 1
                            ) AS parent_job ON TRUE
                            WHERE child.enabled = TRUE
                              AND child.trigger_after_schedule_id IS NOT NULL
                              AND NOT EXISTS (
                                  SELECT 1
                                  FROM {schema}.{jobs} AS open_child_job
                                  WHERE open_child_job.source_schedule_id = child.id
                                    AND open_child_job.status IN ('pending', 'running', 'cancel_requested')
                              )
                            ORDER BY parent_job.finished_at, child.id
                            FOR UPDATE OF child SKIP LOCKED
                            LIMIT %s
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            schedules=sql.Identifier(SCHEDULES_TABLE),
                            jobs=sql.Identifier(JOBS_TABLE),
                        ),
                        (remaining,),
                    )
                    triggered_schedules = cur.fetchall()
                    for schedule in triggered_schedules:
                        scheduled_for = _aware_utc(
                            schedule["trigger_finished_at"],
                            field_name="trigger_finished_at",
                        )
                        enqueued.append(
                            self._enqueue_schedule_job_cursor(
                                cur,
                                schedule=schedule,
                                scheduled_for=scheduled_for,
                                available_at=normalized_now,
                                triggered_by_job_id=str(schedule["trigger_job_id"]),
                            )
                        )
        return enqueued

    def _enqueue_schedule_job_cursor(
        self,
        cur: Any,
        *,
        schedule: Mapping[str, Any],
        scheduled_for: datetime,
        available_at: datetime,
        triggered_by_job_id: str | None,
    ) -> JobRecord:
        schedule_id = str(schedule["id"])
        job_type = str(schedule["job_type"])
        payload = self._apply_worker_assignment(job_type, dict(schedule["payload"] or {}), cur=cur)
        # Keep scheduled Cora jobs on the dedicated site even when the
        # schedule was created before the site/operation fields were added to
        # the scheduler payload.
        if job_type == "cora_critica":
            payload.update({"site": "cora", "operation": "critica"})
        idempotency_key = (
            _schedule_trigger_idempotency_key(schedule_id, triggered_by_job_id)
            if triggered_by_job_id is not None
            else _schedule_idempotency_key(schedule_id, scheduled_for)
        )
        job_id = str(uuid4())
        cur.execute(
            sql.SQL(
                """
                INSERT INTO {schema}.{jobs} (
                    id, job_type, payload, status, priority, concurrency_key,
                    idempotency_key, source_schedule_id, triggered_by_job_id,
                    scheduled_for, available_at, created_by
                )
                VALUES (
                    %s, %s, %s, 'pending', 0, %s,
                    %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING *
                """
            ).format(
                schema=sql.Identifier(self.schema),
                jobs=sql.Identifier(JOBS_TABLE),
            ),
            (
                job_id,
                job_type,
                Jsonb(payload),
                DEFAULT_CONCURRENCY_KEY,
                idempotency_key,
                schedule_id,
                triggered_by_job_id,
                scheduled_for,
                available_at,
                f"schedule:{schedule_id}",
            ),
        )
        job = cur.fetchone()
        inserted = job is not None
        if job is None:
            cur.execute(
                sql.SQL(
                    "SELECT * FROM {schema}.{jobs} WHERE idempotency_key = %s"
                ).format(
                    schema=sql.Identifier(self.schema),
                    jobs=sql.Identifier(JOBS_TABLE),
                ),
                (idempotency_key,),
            )
            job = cur.fetchone()
        if job is None:
            raise RuntimeError(f"Job da agenda {schedule_id} nao foi encontrado apos enqueue.")

        if triggered_by_job_id is None:
            definition = _schedule_definition_from_row(schedule)
            next_run_at = calculate_next_run(
                definition,
                after=max(available_at, scheduled_for),
            )
        else:
            next_run_at = schedule["next_run_at"]

        cur.execute(
            sql.SQL(
                """
                UPDATE {schema}.{schedules}
                SET
                    last_enqueued_for = %s,
                    next_run_at = %s,
                    updated_at = NOW()
                WHERE id = %s
                """
            ).format(
                schema=sql.Identifier(self.schema),
                schedules=sql.Identifier(SCHEDULES_TABLE),
            ),
            (scheduled_for, next_run_at, schedule_id),
        )
        if inserted:
            self._append_log_cursor(
                cur,
                job_id=job_id,
                level="info",
                message=(
                    "Job criado por gatilho de agenda."
                    if triggered_by_job_id is not None
                    else "Job criado por agenda."
                ),
                data={
                    "schedule_id": schedule_id,
                    "scheduled_for": scheduled_for.isoformat(),
                    "triggered_by_job_id": triggered_by_job_id,
                },
            )
        return _job_record(job)

    def _apply_worker_assignment(
        self,
        job_type: str,
        payload: dict[str, Any],
        *,
        cur: Any | None = None,
    ) -> dict[str, Any]:
        if str(payload.get("target_worker_id") or "").strip():
            return payload
        target_worker_id = self._resolve_worker_assignment(job_type, payload, cur=cur)
        if target_worker_id:
            payload["target_worker_id"] = target_worker_id
        return payload

    def _resolve_worker_assignment(
        self,
        job_type: str,
        payload: Mapping[str, Any],
        *,
        cur: Any | None = None,
    ) -> str:
        category = str(payload.get("category") or job_type or "").strip()
        routines = payload.get("routines")
        routine_values = [str(item or "").strip() for item in routines] if isinstance(routines, Sequence) and not isinstance(routines, (str, bytes)) else []
        routine_values = [item for item in routine_values if item]

        def query(cursor: Any) -> list[Mapping[str, Any]]:
            if not routine_values:
                cursor.execute(
                    sql.SQL(
                        """
                        SELECT scope_type, routine, target_worker_id
                        FROM {schema}.{worker_assignments}
                        WHERE category = %s
                          AND scope_type = 'category'
                        ORDER BY routine
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        worker_assignments=sql.Identifier(WORKER_ASSIGNMENTS_TABLE),
                    ),
                    (category,),
                )
                return cursor.fetchall()
            cursor.execute(
                sql.SQL(
                    """
                    SELECT scope_type, routine, target_worker_id
                    FROM {schema}.{worker_assignments}
                    WHERE category = %s
                      AND (
                        scope_type = 'category'
                        OR (scope_type = 'routine' AND routine = ANY(%s))
                      )
                    ORDER BY CASE WHEN scope_type = 'routine' THEN 0 ELSE 1 END, routine
                    """
                ).format(
                    schema=sql.Identifier(self.schema),
                    worker_assignments=sql.Identifier(WORKER_ASSIGNMENTS_TABLE),
                ),
                (category, routine_values),
            )
            return cursor.fetchall()

        if not category:
            return ""
        if cur is not None:
            rows = query(cur)
        else:
            with self._connect() as conn:
                self._ensure_schema(conn)
                with conn.cursor(row_factory=dict_row) as local_cur:
                    rows = query(local_cur)
        if not rows:
            return ""
        routine_targets = {
            str(row.get("target_worker_id") or "").strip()
            for row in rows
            if str(row.get("scope_type") or "") == "routine"
            and str(row.get("target_worker_id") or "").strip()
        }
        if len(routine_targets) == 1:
            return next(iter(routine_targets))
        if len(routine_targets) > 1:
            return ""
        for row in rows:
            if str(row.get("scope_type") or "") == "category":
                return str(row.get("target_worker_id") or "").strip()
        return ""

    def reap_expired_leases(self, *, limit: int = 100) -> int:
        safe_limit = _bounded_limit(limit, maximum=1_000)
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        WITH expired AS (
                            SELECT id, lease_token, leased_by
                            FROM {schema}.{jobs}
                            WHERE status IN ('running', 'cancel_requested')
                              AND lease_expires_at <= NOW()
                            ORDER BY lease_expires_at, id
                            FOR UPDATE SKIP LOCKED
                            LIMIT %s
                        )
                        UPDATE {schema}.{jobs} AS j
                        SET
                            status = 'failed',
                            needs_review = TRUE,
                            failure_reason = 'lease_expired',
                            error = CASE
                                WHEN j.error = '' THEN 'Lease expirado; job nao sera reexecutado automaticamente.'
                                ELSE j.error
                            END,
                            finished_at = NOW(),
                            lease_token = NULL,
                            leased_by = NULL,
                            lease_expires_at = NULL,
                            heartbeat_at = NULL,
                            idempotency_key = CASE
                                WHEN j.job_type = 'fechamento_mapa' THEN NULL
                                ELSE j.idempotency_key
                            END,
                            updated_at = NOW()
                        FROM expired
                        WHERE j.id = expired.id
                          AND j.lease_token = expired.lease_token
                          AND j.status IN ('running', 'cancel_requested')
                          AND j.lease_expires_at <= NOW()
                        RETURNING j.id, expired.leased_by AS leased_by, expired.lease_token
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    (safe_limit,),
                )
                expired_rows = cur.fetchall()
                for row in expired_rows:
                    self._append_log_cursor(
                        cur,
                        job_id=str(row["id"]),
                        level="error",
                        message="Lease expirado; job encerrado sem reexecucao automatica.",
                        data={},
                        worker_id=str(row["leased_by"] or "") or None,
                        lease_token=str(row["lease_token"]) if row["lease_token"] else None,
                    )
                    cur.execute(
                        sql.SQL(
                            """
                            UPDATE {schema}.{worker_heartbeats}
                            SET current_job_id = NULL, lease_token = NULL
                            WHERE current_job_id = %s
                              AND lease_token = %s
                            """
                        ).format(
                            schema=sql.Identifier(self.schema),
                            worker_heartbeats=sql.Identifier(WORKER_HEARTBEATS_TABLE),
                        ),
                        (str(row["id"]), str(row["lease_token"])),
                    )
        return len(expired_rows)

    def register_worker_heartbeat(
        self,
        *,
        worker_id: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        clean_worker_id = _required_text(worker_id, field_name="worker_id", max_length=160)
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                self._touch_worker_cursor(
                    cur,
                    worker_id=clean_worker_id,
                    metadata=dict(metadata or {}),
                )

    def list_worker_heartbeats(
        self,
        *,
        online_within_seconds: int = 90,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        normalized_online_seconds = max(15, min(int(online_within_seconds), 3600))
        normalized_limit = max(1, min(int(limit), 500))
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        SELECT
                            worker_id,
                            current_job_id,
                            metadata,
                            started_at,
                            heartbeat_at,
                            heartbeat_at >= NOW() - (%s * INTERVAL '1 second') AS online
                        FROM {schema}.{worker_heartbeats}
                        ORDER BY heartbeat_at DESC, worker_id
                        LIMIT %s
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        worker_heartbeats=sql.Identifier(WORKER_HEARTBEATS_TABLE),
                    ),
                    (normalized_online_seconds, normalized_limit),
                )
                rows = cur.fetchall()
        return [
            {
                "worker_id": str(row["worker_id"]),
                "current_job_id": (
                    str(row["current_job_id"]) if row["current_job_id"] is not None else None
                ),
                "metadata": dict(row["metadata"] or {}),
                "started_at": _iso_required(row["started_at"]),
                "heartbeat_at": _iso_required(row["heartbeat_at"]),
                "online": bool(row["online"]),
            }
            for row in rows
        ]

    def _set_queue_paused(self, *, paused: bool, reason: str, actor: str) -> QueueStateRecord:
        with self._connect() as conn:
            self._ensure_schema(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        UPDATE {schema}.{queue_state}
                        SET
                            paused = %s,
                            pause_reason = %s,
                            paused_by = %s,
                            paused_at = CASE WHEN %s THEN NOW() ELSE NULL END,
                            revision = revision + 1,
                            updated_at = NOW()
                        WHERE singleton = TRUE
                        RETURNING *
                        """
                    ).format(
                        schema=sql.Identifier(self.schema),
                        queue_state=sql.Identifier(QUEUE_STATE_TABLE),
                    ),
                    (
                        paused,
                        str(reason or "").strip() if paused else "",
                        str(actor or "").strip() or None,
                        paused,
                    ),
                )
                row = cur.fetchone()
        if row is None:
            raise RuntimeError("Estado da fila Promax nao encontrado.")
        return _queue_state_record(row)

    def _ensure_schema(self, conn: Any) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            schema = sql.Identifier(self.schema)
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '10s'")
                cur.execute("SET LOCAL statement_timeout = '60s'")
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"promax_jobs_schema:{self.schema}",),
                )
                cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema))
                cur.execute(
                    sql.SQL(
                        """
                        CREATE TABLE IF NOT EXISTS {schema}.{queue_state} (
                            singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
                            paused BOOLEAN NOT NULL DEFAULT FALSE,
                            pause_reason TEXT NOT NULL DEFAULT '',
                            paused_by TEXT,
                            paused_at TIMESTAMPTZ,
                            revision BIGINT NOT NULL DEFAULT 0,
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    ).format(
                        schema=schema,
                        queue_state=sql.Identifier(QUEUE_STATE_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        INSERT INTO {schema}.{queue_state} (singleton)
                        VALUES (TRUE)
                        ON CONFLICT (singleton) DO NOTHING
                        """
                    ).format(
                        schema=schema,
                        queue_state=sql.Identifier(QUEUE_STATE_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        CREATE TABLE IF NOT EXISTS {schema}.{schedules} (
                            id UUID PRIMARY KEY,
                            name VARCHAR(160) NOT NULL,
                            job_type VARCHAR(120) NOT NULL,
                            payload JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                            schedule_type VARCHAR(16) NOT NULL
                                CHECK (schedule_type IN ('daily', 'weekly', 'monthly')),
                            timezone VARCHAR(120) NOT NULL,
                            time_of_day TIME NOT NULL,
                            weekday SMALLINT,
                            day_of_month SMALLINT,
                            trigger_after_schedule_id UUID
                                REFERENCES {schema}.{schedules}(id) ON DELETE RESTRICT,
                            enabled BOOLEAN NOT NULL DEFAULT TRUE,
                            next_run_at TIMESTAMPTZ NOT NULL,
                            last_enqueued_for TIMESTAMPTZ,
                            created_by TEXT NOT NULL DEFAULT '',
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            CHECK (
                                (schedule_type = 'daily' AND weekday IS NULL AND day_of_month IS NULL)
                                OR (
                                    schedule_type = 'weekly'
                                    AND weekday BETWEEN 0 AND 6
                                    AND day_of_month IS NULL
                                )
                                OR (
                                    schedule_type = 'monthly'
                                    AND weekday IS NULL
                                    AND day_of_month BETWEEN 1 AND 31
                                )
                            )
                        )
                        """
                    ).format(
                        schema=schema,
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        CREATE TABLE IF NOT EXISTS {schema}.{worker_credentials} (
                            worker_id VARCHAR(160) PRIMARY KEY,
                            username_ciphertext TEXT NOT NULL,
                            password_ciphertext TEXT NOT NULL,
                            updated_by TEXT NOT NULL DEFAULT '',
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    ).format(
                        schema=schema,
                        worker_credentials=sql.Identifier(WORKER_CREDENTIALS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        CREATE TABLE IF NOT EXISTS {schema}.{jobs} (
                            id UUID PRIMARY KEY,
                            job_type VARCHAR(120) NOT NULL,
                            payload JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                            status VARCHAR(32) NOT NULL DEFAULT 'pending'
                                CHECK (
                                    status IN (
                                        'pending', 'running', 'success', 'partial_success',
                                        'failed', 'cancel_requested', 'cancelled'
                                    )
                                ),
                            priority INTEGER NOT NULL DEFAULT 0,
                            concurrency_key VARCHAR(120) NOT NULL DEFAULT 'promax',
                            idempotency_key VARCHAR(300) UNIQUE,
                            source_schedule_id UUID
                                REFERENCES {schema}.{schedules}(id) ON DELETE SET NULL,
                            triggered_by_job_id UUID
                                REFERENCES {schema}.{jobs}(id) ON DELETE RESTRICT,
                            scheduled_for TIMESTAMPTZ,
                            available_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
                            lease_token UUID,
                            leased_by VARCHAR(160),
                            lease_expires_at TIMESTAMPTZ,
                            heartbeat_at TIMESTAMPTZ,
                            cancel_requested_at TIMESTAMPTZ,
                            cancel_requested_by TEXT,
                            cancel_reason TEXT NOT NULL DEFAULT '',
                            result JSONB,
                            error TEXT NOT NULL DEFAULT '',
                            failure_reason VARCHAR(80) NOT NULL DEFAULT '',
                            needs_review BOOLEAN NOT NULL DEFAULT FALSE,
                            created_by TEXT NOT NULL DEFAULT '',
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            started_at TIMESTAMPTZ,
                            finished_at TIMESTAMPTZ,
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            CHECK (
                                status NOT IN ('running', 'cancel_requested')
                                OR (
                                    lease_token IS NOT NULL
                                    AND leased_by IS NOT NULL
                                    AND lease_expires_at IS NOT NULL
                                )
                            )
                        )
                        """
                    ).format(
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        CREATE TABLE IF NOT EXISTS {schema}.{job_logs} (
                            id BIGSERIAL PRIMARY KEY,
                            job_id UUID NOT NULL REFERENCES {schema}.{jobs}(id) ON DELETE RESTRICT,
                            level VARCHAR(16) NOT NULL
                                CHECK (level IN ('debug', 'info', 'warning', 'error')),
                            message TEXT NOT NULL,
                            data JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                            worker_id VARCHAR(160),
                            lease_token UUID,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    ).format(
                        schema=schema,
                        job_logs=sql.Identifier(JOB_LOGS_TABLE),
                        jobs=sql.Identifier(JOBS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        CREATE TABLE IF NOT EXISTS {schema}.{worker_heartbeats} (
                            worker_id VARCHAR(160) PRIMARY KEY,
                            current_job_id UUID REFERENCES {schema}.{jobs}(id) ON DELETE SET NULL,
                            lease_token UUID,
                            metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                            started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    ).format(
                        schema=schema,
                        worker_heartbeats=sql.Identifier(WORKER_HEARTBEATS_TABLE),
                        jobs=sql.Identifier(JOBS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        CREATE TABLE IF NOT EXISTS {schema}.{worker_assignments} (
                            scope_type VARCHAR(16) NOT NULL
                                CHECK (scope_type IN ('category', 'routine')),
                            category VARCHAR(120) NOT NULL,
                            routine VARCHAR(120) NOT NULL DEFAULT '',
                            target_worker_id VARCHAR(160) NOT NULL,
                            updated_by VARCHAR(160) NOT NULL DEFAULT '',
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            PRIMARY KEY (scope_type, category, routine)
                        )
                        """
                    ).format(
                        schema=schema,
                        worker_assignments=sql.Identifier(WORKER_ASSIGNMENTS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        "ALTER TABLE {schema}.{schedules} "
                        "ADD COLUMN IF NOT EXISTS trigger_after_schedule_id UUID"
                    ).format(
                        schema=schema,
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        "ALTER TABLE {schema}.{jobs} "
                        "ADD COLUMN IF NOT EXISTS triggered_by_job_id UUID"
                    ).format(
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        DO $$
                        BEGIN
                            IF NOT EXISTS (
                                SELECT 1
                                FROM pg_constraint
                                WHERE conname = 'schedules_trigger_after_schedule_id_fkey'
                                  AND conrelid = format(
                                      '%I.%I',
                                      {schema_name},
                                      {table_name}
                                  )::regclass
                            ) THEN
                                ALTER TABLE {schema}.{schedules}
                                ADD CONSTRAINT schedules_trigger_after_schedule_id_fkey
                                FOREIGN KEY (trigger_after_schedule_id)
                                REFERENCES {schema}.{schedules}(id)
                                ON DELETE RESTRICT;
                            END IF;
                        END
                        $$;
                        """
                    ).format(
                        schema_name=sql.Literal(self.schema),
                        table_name=sql.Literal(SCHEDULES_TABLE),
                        schema=schema,
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        DO $$
                        BEGIN
                            IF NOT EXISTS (
                                SELECT 1
                                FROM pg_constraint
                                WHERE conname = 'jobs_triggered_by_job_id_fkey'
                                  AND conrelid = format(
                                      '%I.%I',
                                      {schema_name},
                                      {table_name}
                                  )::regclass
                            ) THEN
                                ALTER TABLE {schema}.{jobs}
                                ADD CONSTRAINT jobs_triggered_by_job_id_fkey
                                FOREIGN KEY (triggered_by_job_id)
                                REFERENCES {schema}.{jobs}(id)
                                ON DELETE RESTRICT;
                            END IF;
                        END
                        $$;
                        """
                    ).format(
                        schema_name=sql.Literal(self.schema),
                        table_name=sql.Literal(JOBS_TABLE),
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        "ALTER TABLE {schema}.{jobs} "
                        "ADD COLUMN IF NOT EXISTS failure_reason VARCHAR(80) NOT NULL DEFAULT ''"
                    ).format(
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        "ALTER TABLE {schema}.{jobs} "
                        "ADD COLUMN IF NOT EXISTS needs_review BOOLEAN NOT NULL DEFAULT FALSE"
                    ).format(
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        "DROP INDEX IF EXISTS {schema}.{index}"
                    ).format(
                        schema=schema,
                        index=sql.Identifier("promax_jobs_schedule_occurrence_idx"),
                    )
                )
                cur.execute(
                    sql.SQL(
                        "DROP INDEX IF EXISTS {schema}.{index}"
                    ).format(
                        schema=schema,
                        index=sql.Identifier("promax_jobs_one_active_per_key_idx"),
                    )
                )
                statements = (
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{jobs} (concurrency_key)
                        WHERE status IN ('running', 'cancel_requested')
                        """
                    ).format(
                        index=sql.Identifier("promax_jobs_active_per_key_idx"),
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{jobs} (status, concurrency_key, priority DESC, available_at, created_at)
                        """
                    ).format(
                        index=sql.Identifier("promax_jobs_claim_idx"),
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{jobs} (created_at DESC, id DESC)
                        """
                    ).format(
                        index=sql.Identifier("promax_jobs_created_at_idx"),
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{jobs} (lease_expires_at)
                        WHERE status IN ('running', 'cancel_requested')
                        """
                    ).format(
                        index=sql.Identifier("promax_jobs_expired_lease_idx"),
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{job_logs} (job_id, id)
                        """
                    ).format(
                        index=sql.Identifier("promax_job_logs_job_idx"),
                        schema=schema,
                        job_logs=sql.Identifier(JOB_LOGS_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{schedules} (next_run_at)
                        WHERE enabled = TRUE AND trigger_after_schedule_id IS NULL
                        """
                    ).format(
                        index=sql.Identifier("promax_schedules_timed_due_idx"),
                        schema=schema,
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{schedules} (trigger_after_schedule_id)
                        WHERE enabled = TRUE AND trigger_after_schedule_id IS NOT NULL
                        """
                    ).format(
                        index=sql.Identifier("promax_schedules_trigger_idx"),
                        schema=schema,
                        schedules=sql.Identifier(SCHEDULES_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{worker_heartbeats} (heartbeat_at)
                        """
                    ).format(
                        index=sql.Identifier("promax_worker_heartbeats_at_idx"),
                        schema=schema,
                        worker_heartbeats=sql.Identifier(WORKER_HEARTBEATS_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE UNIQUE INDEX IF NOT EXISTS {index}
                        ON {schema}.{jobs} (source_schedule_id, scheduled_for)
                        WHERE source_schedule_id IS NOT NULL
                          AND scheduled_for IS NOT NULL
                          AND triggered_by_job_id IS NULL
                        """
                    ).format(
                        index=sql.Identifier("promax_jobs_schedule_occurrence_idx"),
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE UNIQUE INDEX IF NOT EXISTS {index}
                        ON {schema}.{jobs} (source_schedule_id, triggered_by_job_id)
                        WHERE source_schedule_id IS NOT NULL
                          AND triggered_by_job_id IS NOT NULL
                        """
                    ).format(
                        index=sql.Identifier("promax_jobs_schedule_trigger_idx"),
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                    sql.SQL(
                        """
                        CREATE INDEX IF NOT EXISTS {index}
                        ON {schema}.{jobs} (source_schedule_id, status)
                        WHERE source_schedule_id IS NOT NULL
                          AND status IN ('pending', 'running', 'cancel_requested')
                        """
                    ).format(
                        index=sql.Identifier("promax_jobs_open_schedule_idx"),
                        schema=schema,
                        jobs=sql.Identifier(JOBS_TABLE),
                    ),
                )
                for statement in statements:
                    cur.execute(statement)
                function_name = sql.Identifier("reject_job_log_mutation")
                trigger_name = sql.Identifier("promax_job_logs_append_only")
                cur.execute(
                    sql.SQL(
                        """
                        CREATE OR REPLACE FUNCTION {schema}.{function_name}()
                        RETURNS trigger
                        LANGUAGE plpgsql
                        AS $$
                        BEGIN
                            RAISE EXCEPTION 'job_logs is append-only';
                        END;
                        $$
                        """
                    ).format(
                        schema=schema,
                        function_name=function_name,
                    )
                )
                cur.execute(
                    sql.SQL(
                        "DROP TRIGGER IF EXISTS {trigger_name} "
                        "ON {schema}.{job_logs}"
                    ).format(
                        trigger_name=trigger_name,
                        schema=schema,
                        job_logs=sql.Identifier(JOB_LOGS_TABLE),
                    )
                )
                cur.execute(
                    sql.SQL(
                        """
                        CREATE TRIGGER {trigger_name}
                        BEFORE UPDATE OR DELETE ON {schema}.{job_logs}
                        FOR EACH ROW
                        EXECUTE FUNCTION {schema}.{function_name}()
                        """
                    ).format(
                        trigger_name=trigger_name,
                        schema=schema,
                        job_logs=sql.Identifier(JOB_LOGS_TABLE),
                        function_name=function_name,
                    )
                )
            conn.commit()
            self._schema_ready = True

    def _append_log_cursor(
        self,
        cur: Any,
        *,
        job_id: str,
        level: str,
        message: str,
        data: Mapping[str, Any],
        worker_id: str | None = None,
        lease_token: str | None = None,
    ) -> None:
        cur.execute(
            sql.SQL(
                """
                INSERT INTO {schema}.{job_logs} (
                    job_id, level, message, data, worker_id, lease_token
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """
            ).format(
                schema=sql.Identifier(self.schema),
                job_logs=sql.Identifier(JOB_LOGS_TABLE),
            ),
            (
                job_id,
                level,
                message,
                Jsonb(dict(data)),
                worker_id,
                lease_token,
            ),
        )

    def _upsert_worker_cursor(
        self,
        cur: Any,
        *,
        worker_id: str,
        current_job_id: str | None,
        lease_token: str | None,
        metadata: Mapping[str, Any],
    ) -> None:
        cur.execute(
            sql.SQL(
                """
                INSERT INTO {schema}.{worker_heartbeats} (
                    worker_id, current_job_id, lease_token, metadata
                )
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (worker_id) DO UPDATE
                SET
                    current_job_id = EXCLUDED.current_job_id,
                    lease_token = EXCLUDED.lease_token,
                    metadata = {worker_heartbeats}.metadata || EXCLUDED.metadata,
                    heartbeat_at = NOW()
                """
            ).format(
                schema=sql.Identifier(self.schema),
                worker_heartbeats=sql.Identifier(WORKER_HEARTBEATS_TABLE),
            ),
            (worker_id, current_job_id, lease_token, Jsonb(dict(metadata))),
        )

    def _touch_worker_cursor(
        self,
        cur: Any,
        *,
        worker_id: str,
        metadata: Mapping[str, Any],
    ) -> None:
        cur.execute(
            sql.SQL(
                """
                INSERT INTO {schema}.{worker_heartbeats} (
                    worker_id, metadata
                )
                VALUES (%s, %s)
                ON CONFLICT (worker_id) DO UPDATE
                SET
                    metadata = {worker_heartbeats}.metadata || EXCLUDED.metadata,
                    heartbeat_at = NOW()
                """
            ).format(
                schema=sql.Identifier(self.schema),
                worker_heartbeats=sql.Identifier(WORKER_HEARTBEATS_TABLE),
            ),
            (worker_id, Jsonb(dict(metadata))),
        )

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        if self._pool is None:
            with self._pool_lock:
                if self._pool is None:
                    self._pool = get_connection_pool(
                        self.database_url,
                        connect_timeout_seconds=self.connect_timeout_seconds,
                    )
        with self._pool.connection() as conn:
            yield conn


def _pedido_product_limits(values: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for product, raw in values.items():
        code = str(product).strip()
        source = raw if isinstance(raw, Mapping) else {}
        try:
            limit = int(source.get("limite") or 0)
        except (TypeError, ValueError):
            continue
        if code.isdigit() and 1 <= limit <= 99_999:
            rows.append({"produto": code, "descricao": str(source.get("descricao") or "").strip(), "limite": limit})
    return sorted(rows, key=lambda item: (item["descricao"] or item["produto"], item["produto"]))


def _pedido_product_limits_to_mapping(values: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    if len(values) > 100:
        raise ValueError("Informe no máximo 100 limites específicos por produto.")
    result: dict[str, dict[str, Any]] = {}
    for value in values:
        code = str(value.get("produto") or "").strip()
        description = str(value.get("descricao") or "").strip()
        try:
            limit = int(value.get("limite") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("Limite específico por produto inválido.") from exc
        if not code.isdigit() or not 1 <= limit <= 99_999:
            raise ValueError("Cada produto deve ter código numérico e limite entre 1 e 99.999 caixas.")
        result[code] = {"descricao": description[:180], "limite": limit}
    return result


def _parse_time(value: str | time) -> time:
    if isinstance(value, time):
        if value.tzinfo is not None:
            raise ValueError("time_of_day deve ser um horario local sem timezone.")
        return value.replace(microsecond=0)
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError("time_of_day e obrigatorio.")
    try:
        parsed = time.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError("time_of_day deve usar o formato HH:MM ou HH:MM:SS.") from exc
    if parsed.tzinfo is not None:
        raise ValueError("time_of_day deve ser um horario local sem timezone.")
    return parsed.replace(microsecond=0)


def _local_datetime(local_date: date, local_time: time, timezone: ZoneInfo) -> datetime:
    candidate = datetime.combine(local_date, local_time, tzinfo=timezone)
    round_trip = candidate.astimezone(UTC).astimezone(timezone)
    expected_wall_time = local_time.replace(tzinfo=None)
    if round_trip.date() != local_date or round_trip.time().replace(tzinfo=None) != expected_wall_time:
        return round_trip
    return candidate


def _monthly_date(year: int, month: int, requested_day: int) -> date:
    return date(year, month, min(requested_day, monthrange(year, month)[1]))


def _aware_utc(value: datetime, *, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} deve ser datetime.")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} deve possuir timezone.")
    return value.astimezone(UTC)


def _normalize_schema(value: str) -> str:
    normalized = str(value or "").strip() or DEFAULT_SCHEMA
    if "\x00" in normalized:
        raise ValueError("schema invalido.")
    return normalized


def _required_text(value: Any, *, field_name: str, max_length: int) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} e obrigatorio.")
    if len(normalized) > max_length:
        raise ValueError(f"{field_name} excede {max_length} caracteres.")
    return normalized


def _optional_text(value: Any, *, max_length: int) -> str | None:
    normalized = str(value or "").strip()
    if not normalized:
        return None
    if len(normalized) > max_length:
        raise ValueError(f"Valor excede {max_length} caracteres.")
    return normalized


def _uuid_text(value: Any, *, field_name: str, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"{field_name} deve ser um UUID valido.") from exc


def _lease_seconds(value: int) -> int:
    normalized = int(value)
    if not 1 <= normalized <= 86_400:
        raise ValueError("lease_seconds deve estar entre 1 e 86400.")
    return normalized


def _bounded_limit(value: int, *, maximum: int) -> int:
    normalized = int(value)
    if normalized < 1:
        raise ValueError("limit deve ser maior que zero.")
    return min(normalized, maximum)


def _job_status(value: str) -> JobStatus:
    normalized = str(value or "").strip().lower()
    if normalized not in JOB_STATUSES:
        raise ValueError(f"Status de job invalido: {value}.")
    return cast(JobStatus, normalized)


def _schedule_idempotency_key(schedule_id: str, scheduled_for: datetime) -> str:
    instant = _aware_utc(scheduled_for, field_name="scheduled_for")
    return f"schedule:{schedule_id}:{instant.isoformat(timespec='seconds')}"


def _schedule_trigger_idempotency_key(schedule_id: str, parent_job_id: str) -> str:
    normalized_schedule_id = _uuid_text(schedule_id, field_name="schedule_id")
    normalized_parent_job_id = _uuid_text(parent_job_id, field_name="parent_job_id")
    return f"schedule-trigger:{normalized_schedule_id}:{normalized_parent_job_id}"


def _schedule_definition_from_row(row: Mapping[str, Any]) -> ScheduleDefinition:
    return validate_schedule_definition(
        schedule_type=str(row["schedule_type"]),
        time_of_day=row["time_of_day"],
        timezone_name=str(row["timezone"]),
        weekday=row.get("weekday"),
        day_of_month=row.get("day_of_month"),
    )


def _job_record(row: Mapping[str, Any]) -> JobRecord:
    return {
        "id": str(row["id"]),
        "job_type": str(row["job_type"]),
        "payload": dict(row.get("payload") or {}),
        "status": _job_status(str(row["status"])),
        "priority": int(row.get("priority") or 0),
        "concurrency_key": str(row.get("concurrency_key") or ""),
        "idempotency_key": str(row["idempotency_key"]) if row.get("idempotency_key") else None,
        "source_schedule_id": str(row["source_schedule_id"]) if row.get("source_schedule_id") else None,
        "triggered_by_job_id": (
            str(row["triggered_by_job_id"]) if row.get("triggered_by_job_id") else None
        ),
        "scheduled_for": _iso(row.get("scheduled_for")),
        "available_at": _iso_required(row["available_at"]),
        "attempt_count": int(row.get("attempt_count") or 0),
        "lease_token": str(row["lease_token"]) if row.get("lease_token") else None,
        "leased_by": str(row["leased_by"]) if row.get("leased_by") else None,
        "lease_expires_at": _iso(row.get("lease_expires_at")),
        "heartbeat_at": _iso(row.get("heartbeat_at")),
        "cancel_requested_at": _iso(row.get("cancel_requested_at")),
        "cancel_requested_by": (
            str(row["cancel_requested_by"]) if row.get("cancel_requested_by") else None
        ),
        "cancel_reason": str(row.get("cancel_reason") or ""),
        "result": dict(row["result"]) if row.get("result") is not None else None,
        "error": str(row.get("error") or ""),
        "failure_reason": str(row.get("failure_reason") or ""),
        "needs_review": bool(row.get("needs_review")),
        "created_by": str(row.get("created_by") or ""),
        "created_at": _iso_required(row["created_at"]),
        "started_at": _iso(row.get("started_at")),
        "finished_at": _iso(row.get("finished_at")),
        "updated_at": _iso_required(row["updated_at"]),
    }


def _job_log_record(row: Mapping[str, Any]) -> JobLogRecord:
    return {
        "id": int(row["id"]),
        "job_id": str(row["job_id"]),
        "level": str(row["level"]),
        "message": str(row["message"]),
        "data": dict(row.get("data") or {}),
        "worker_id": str(row["worker_id"]) if row.get("worker_id") else None,
        "lease_token": str(row["lease_token"]) if row.get("lease_token") else None,
        "created_at": _iso_required(row["created_at"]),
    }


def _schedule_record(row: Mapping[str, Any]) -> ScheduleRecord:
    schedule_time = row["time_of_day"]
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "job_type": str(row["job_type"]),
        "payload": dict(row.get("payload") or {}),
        "schedule_type": cast(ScheduleType, str(row["schedule_type"])),
        "timezone": str(row["timezone"]),
        "time_of_day": (
            schedule_time.isoformat(timespec="seconds")
            if isinstance(schedule_time, time)
            else str(schedule_time)
        ),
        "weekday": int(row["weekday"]) if row.get("weekday") is not None else None,
        "day_of_month": int(row["day_of_month"]) if row.get("day_of_month") is not None else None,
        "trigger_after_schedule_id": (
            str(row["trigger_after_schedule_id"])
            if row.get("trigger_after_schedule_id")
            else None
        ),
        "enabled": bool(row["enabled"]),
        "next_run_at": _iso_required(row["next_run_at"]),
        "last_enqueued_for": _iso(row.get("last_enqueued_for")),
        "created_by": str(row.get("created_by") or ""),
        "created_at": _iso_required(row["created_at"]),
        "updated_at": _iso_required(row["updated_at"]),
    }


def _worker_assignment_record(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "scope_type": str(row.get("scope_type") or ""),
        "category": str(row.get("category") or ""),
        "routine": str(row.get("routine") or ""),
        "target_worker_id": str(row.get("target_worker_id") or ""),
        "updated_by": str(row.get("updated_by") or ""),
        "updated_at": _iso(row.get("updated_at")),
    }


def _queue_state_record(row: Mapping[str, Any]) -> QueueStateRecord:
    return {
        "paused": bool(row["paused"]),
        "pause_reason": str(row.get("pause_reason") or ""),
        "paused_by": str(row["paused_by"]) if row.get("paused_by") else None,
        "paused_at": _iso(row.get("paused_at")),
        "revision": int(row.get("revision") or 0),
        "updated_at": _iso_required(row["updated_at"]),
    }


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            value = value.astimezone(UTC)
        return value.isoformat()
    return str(value)


def _iso_required(value: Any) -> str:
    serialized = _iso(value)
    if serialized is None:
        raise ValueError("Timestamp obrigatorio ausente.")
    return serialized
