"""Motorista de cada mapa aberto na PayIp: a lista para conferir e o envio."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.monitoramento_service import MonitoramentoIndisponivel
from bot_api.services.panel_escopo import exigir_filial, exigir_permissao, filiais_liberadas

PERMISSAO = "monitoramento_motoristas"
MAX_MAPAS = 500


class MapaDoMotorista(BaseModel):
    filial: str = Field(max_length=8)
    mapa: str = Field(pattern=r"^\d{1,12}$")
    codigo: str = Field(pattern=r"^\d{1,12}$")


class EnvioDeMotoristas(BaseModel):
    itens: list[MapaDoMotorista] = Field(min_length=1, max_length=MAX_MAPAS)


def create_admin_monitoramento_motoristas_router(
    *,
    service: Any,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    record_admin_panel_action: Callable[..., None] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/admin/monitoramento/motoristas")

    def contexto(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        require_admin_panel_feature(context, "monitoramento")
        exigir_permissao(context, PERMISSAO, "Seu usuário não pode definir motorista na PayIp. Peça a permissão Motoristas na PayIp.")
        return context

    @router.get("")
    def lista(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        return {"ok": True, **_tentar(lambda: service.lista(filiais_liberadas(context)))}

    @router.post("")
    def enviar(request: Request, envio: EnvioDeMotoristas, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        pares: dict[str, dict[str, str]] = {}
        for item in envio.itens:
            mapas = pares.setdefault(exigir_filial(context, item.filial), {})
            mapa, codigo = normalize_numeric_code(item.mapa), normalize_numeric_code(item.codigo)
            if mapa in mapas:
                raise HTTPException(status_code=422, detail=f"O mapa {mapa} está repetido.")
            mapas[mapa] = codigo
        por = str(context.get("display_name") or context.get("username") or "painel")[:120]
        resultado = _tentar(lambda: service.enviar(pares, por=por))
        certos = sum(r["ok"] for r in resultado)
        if record_admin_panel_action:
            record_admin_panel_action(
                request=request, context=context, module="monitoramento", action="motoristas_payip",
                metadata={"enviados": certos, "com_erro": len(resultado) - certos, "mapas": [f"{r['filial']}/{r['mapa']}:{r['codigo']}" for r in resultado][:100]},
            )
        return {"ok": True, "enviados": certos, "com_erro": len(resultado) - certos, "itens": resultado}

    return router


def _tentar(chamada: Callable[[], Any]) -> Any:
    try:
        return chamada()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except MonitoramentoIndisponivel as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
