"""API externa para solicitar e consultar Nota Fiscal Diversas.

``POST /api/external/promax/notas-diversas`` só registra o pedido na fila
Promax e responde 202; quem emite é o worker. ``GET .../{job_id}`` devolve o
status e, quando concluída, NF, série e mapa. A aba Armazém > Emitir Notas
lê ``GET /api/admin/promax/notas-diversas`` e não tem botão de emissão.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from bot_api.services import notas_diversas_service as notas


_JOB_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_EXTERNAL_PATH = "/api/external/promax/notas-diversas"
_INDISPONIVEL = "Serviço de notas temporariamente indisponível. Tente novamente em alguns minutos."
logger = logging.getLogger(__name__)


async def _read_limited_body(request: Request) -> bytes:
    """Lê o corpo parando em 4 KB, sem carregar um corpo grande na memória."""
    limite = notas.MAX_BODY_BYTES
    declarado = request.headers.get("content-length", "")
    if declarado.isdigit() and int(declarado) > limite:
        raise notas.NotaDiversasError("Corpo da requisição excede 4 KB.", status_code=413)
    corpo = bytearray()
    async for pedaco in request.stream():
        corpo.extend(pedaco)
        if len(corpo) > limite:
            raise notas.NotaDiversasError("Corpo da requisição excede 4 KB.", status_code=413)
    return bytes(corpo)


def _validation_detail(exc: ValidationError) -> list[dict[str, Any]]:
    # Sem "input": o valor enviado não volta na resposta nem vai para log.
    return [
        {"campo": ".".join(str(part) for part in error.get("loc", ())), "erro": str(error.get("msg") or "")}
        for error in exc.errors()
    ]


def create_external_notas_diversas_router(
    *,
    service: Any,
    api_keys: Mapping[str, str],
    record_security_event: Callable[..., None],
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    limites: notas.NotasLimites | None = None,
) -> APIRouter:
    router = APIRouter()
    limites = limites or notas.NotasLimites()

    def audit(request: Request, event_type: str, decision: str, reason: str = "", **extra: Any) -> None:
        record_security_event(
            request,
            channel="api_externa_notas",
            event_type=event_type,
            decision=decision,
            reason=reason,
            **extra,
        )

    def require_consumer(request: Request, authorization: str | None) -> str:
        if not api_keys:
            audit(request, "notas_diversas_auth", "denied", "api_keys_not_configured")
            raise HTTPException(status_code=503, detail="Integração de notas não configurada.")
        consumer = notas.consumer_for_token(notas.bearer_token(authorization), api_keys)
        if consumer is None:
            audit(request, "notas_diversas_auth", "denied", "invalid_bearer")
            raise HTTPException(
                status_code=401,
                detail="Credencial inválida.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return consumer

    @router.post(_EXTERNAL_PATH, status_code=202)
    async def solicitar_nota_diversas(
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        # Autentica antes de ler o corpo: quem não tem chave não recebe
        # detalhes de validação.
        consumer = require_consumer(request, authorization)
        try:
            payload = notas.parse_request_body(await _read_limited_body(request))
            job, replay = notas.enqueue_nota(
                service,
                request=payload,
                consumer=consumer,
                idempotency_header=idempotency_key,
                limites=limites,
            )
        except ValidationError as exc:
            audit(request, "notas_diversas_solicitacao", "denied", "payload_invalido", consumer=consumer)
            raise HTTPException(status_code=422, detail=_validation_detail(exc)) from exc
        except notas.NotaDiversasError as exc:
            audit(request, "notas_diversas_solicitacao", "denied", f"status={exc.status_code}", consumer=consumer)
            raise HTTPException(status_code=exc.status_code, detail=str(exc), headers=exc.headers) from exc
        except Exception as exc:  # noqa: BLE001 - banco/fila fora: o solicitante deve tentar de novo
            logger.exception("Falha ao registrar pedido de nota diversas.")
            audit(request, "notas_diversas_solicitacao", "error", type(exc).__name__, consumer=consumer)
            raise HTTPException(status_code=503, detail=_INDISPONIVEL, headers={"Retry-After": "60"}) from exc
        job_id = str(job.get("id") or "")
        audit(
            request,
            "notas_diversas_solicitacao",
            "allowed",
            f"job_id={job_id};replay={str(replay).lower()}",
            consumer=consumer,
        )
        body = {
            "ok": True,
            "reenvio": replay,
            "consulta": f"{_EXTERNAL_PATH}/{job_id}",
            **notas.public_view(job),
        }
        return JSONResponse(body, status_code=200 if replay else 202)

    @router.get(_EXTERNAL_PATH + "/{job_id}")
    def consultar_nota_diversas(
        request: Request,
        job_id: str = Path(max_length=64),
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        consumer = require_consumer(request, authorization)
        try:
            job = service.get_job(job_id) if _JOB_ID_RE.fullmatch(job_id) else None
        except Exception as exc:  # noqa: BLE001
            logger.exception("Falha ao consultar pedido de nota diversas.")
            audit(request, "notas_diversas_consulta", "error", type(exc).__name__, consumer=consumer)
            raise HTTPException(status_code=503, detail=_INDISPONIVEL, headers={"Retry-After": "30"}) from exc
        payload = job.get("payload") if isinstance(job, Mapping) and isinstance(job.get("payload"), Mapping) else {}
        # Job de outro consumidor responde como inexistente, sem revelar que existe.
        if (
            not isinstance(job, Mapping)
            or str(job.get("job_type") or "") != notas.JOB_TYPE
            or str(payload.get("external_client") or "") != consumer
        ):
            audit(request, "notas_diversas_consulta", "denied", f"job_id={job_id}", consumer=consumer)
            raise HTTPException(status_code=404, detail="Solicitação não encontrada.")
        audit(request, "notas_diversas_consulta", "allowed", f"job_id={job_id}", consumer=consumer)
        return {"ok": True, **notas.public_view(job)}

    @router.get("/api/admin/promax/notas-diversas")
    def listar_notas_diversas_painel(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_admin_panel_auth(
            request=request,
            authorization=authorization,
            x_api_token=x_api_token,
            x_admin_token=x_admin_token,
        )
        try:
            require_admin_panel_feature(context, "promax")
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
            require_admin_panel_feature(context, "armazem")
        jobs = service.list_jobs(job_types=[notas.JOB_TYPE], limit=limit)
        record_security_event(
            request,
            channel="api",
            event_type="admin_notas_diversas_list",
            decision="allowed",
            reason=f"items={len(jobs)}",
        )
        return {"ok": True, "notas": [notas.panel_view(job) for job in jobs]}

    return router
