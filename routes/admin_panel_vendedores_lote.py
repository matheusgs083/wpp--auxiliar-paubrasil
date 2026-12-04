"""Criação em lote dos usuários de vendedor (só admin): prévia pelos setores do dSetores e criação."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from bot_api.services.vendedores_lote_service import LIMITE_POR_VEZ, TELAS_DO_VENDEDOR, VendedoresLoteService


class CriarVendedoresPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    carteiras: list[str] = Field(min_length=1, max_length=LIMITE_POR_VEZ)
    senha_revenda: bool = False
    resetar_existentes: bool = False


def create_admin_panel_vendedores_lote_router(
    *,
    service: VendedoresLoteService,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    record_admin_panel_action: Callable[..., None] | None = None,
) -> APIRouter:
    router = APIRouter()

    def so_admin(request: Request, authorization: str | None, x_api_token: str | None, x_admin_token: str | None) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if not context.get("is_admin"):
            raise HTTPException(status_code=403, detail="Apenas administrador pode gerenciar usuarios do painel.")
        return context

    @router.get("/api/admin/panel/users/vendedores-lote")
    def previa(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        so_admin(request, authorization, x_api_token, x_admin_token)
        try:
            setores = service.previa()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="O banco de relatórios não está disponível agora.") from exc
        return {"ok": True, "telas": list(TELAS_DO_VENDEDOR), "setores": setores}

    @router.post("/api/admin/panel/users/vendedores-lote")
    def criar(
        request: Request,
        payload: CriarVendedoresPayload,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = so_admin(request, authorization, x_api_token, x_admin_token)
        try:
            resultado = service.criar(payload.carteiras, payload.senha_revenda, payload.resetar_existentes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="O banco de relatórios não está disponível agora.") from exc
        if record_admin_panel_action:
            record_admin_panel_action(
                request=request,
                context=context,
                module="usuarios",
                action="criar_vendedores_lote",
                target_type="usuario",
                target_id=f"{len(resultado['criados'])} criado(s), {len(resultado['resetados'])} redefinido(s)",
                metadata={"logins": [c["login"] for c in [*resultado["criados"], *resultado["resetados"]]], "ignorados": len(resultado["ignorados"]), "senha_revenda": payload.senha_revenda, "resetar_existentes": payload.resetar_existentes},
            )
        return {"ok": True, **resultado}

    return router
