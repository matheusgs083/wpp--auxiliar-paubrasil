"""Documentos de Cobrança da PayIp em lote (aba PayIp), pela API oficial."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.payip_documentos_service import LoteInvalido, LoteOcupado

FEATURE_PAYIP = "payip"


class PedidoLoteDocumentos(BaseModel):
    filial: str
    mapa: str = ""
    notas: str = ""
    cliente: str = ""
    vencimento_de: str = ""
    vencimento_ate: str = ""
    criado_de: str = ""
    criado_ate: str = ""


def create_admin_payip_documentos_router(
    *,
    service: Any,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    checar_filial: Callable[[str, dict[str, Any] | None], None],
    record_security_event: Callable[..., None],
    record_admin_panel_action: Callable[..., None] | None = None,
) -> APIRouter:
    router = APIRouter()

    def autenticar(request: Request, authorization: str | None, x_api_token: str | None, x_admin_token: str | None) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        require_admin_panel_feature(context, FEATURE_PAYIP)
        return context

    def lote_do_usuario(lote_id: str, context: dict[str, Any]) -> dict[str, Any]:
        try:
            lote = service.situacao(lote_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Lote não encontrado (o servidor guarda só os últimos).") from exc
        checar_filial(lote["filial"], context)
        return lote

    @router.post("/api/admin/payip/documentos/lote", status_code=202)
    def iniciar_lote(
        request: Request,
        pedido: PedidoLoteDocumentos,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = autenticar(request, authorization, x_api_token, x_admin_token)
        filial = normalize_numeric_code(pedido.filial)
        if not filial:
            raise HTTPException(status_code=422, detail="Escolha a revenda.")
        checar_filial(filial, context)
        try:
            lote = service.iniciar(filial, pedido.model_dump(), usuario=str(context.get("username") or context.get("user") or ""))
        except LoteInvalido as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LoteOcupado as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_payip_documentos_lote", decision="allowed", reason=f"filial={filial};lote={lote['id']}")
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="payip", action="documentos_lote", target_type="filial", target_id=filial, metadata=lote["filtros"])
        return {"ok": True, "lote": lote}

    @router.get("/api/admin/payip/documentos/lote/{lote_id}")
    def situacao_lote(
        request: Request,
        lote_id: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = autenticar(request, authorization, x_api_token, x_admin_token)
        return {"ok": True, "lote": lote_do_usuario(lote_id, context)}

    @router.get("/api/admin/payip/documentos/lote/{lote_id}/pdf")
    def pdf_lote(
        request: Request,
        lote_id: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        context = autenticar(request, authorization, x_api_token, x_admin_token)
        lote_do_usuario(lote_id, context)
        try:
            conteudo, nome = service.pdf(lote_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="O PDF deste lote ainda não está pronto.") from exc
        record_security_event(request, channel="api", event_type="admin_payip_documentos_pdf", decision="allowed", reason=f"lote={lote_id}")
        return Response(
            content=conteudo,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "private, no-store"},
        )

    return router
